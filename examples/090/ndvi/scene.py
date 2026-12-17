"""R05 raster I/O. Run with QGIS Python so GDAL and PROJ match the worker."""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()
gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")
gdal.SetConfigOption("GDAL_HTTP_TIMEOUT", "50")
gdal.SetConfigOption("GDAL_HTTP_MAX_RETRY", "2")
X, Y, SIZE = 5632, 8704, 512
GT = (399960 + 10 * X, 10, 0, 5100000 - 10 * Y, 0, -10)
CRS = osr.SpatialReference()
CRS.ImportFromEPSG(32632)
NODATA = -9999.0


def check(ok, message):
    if not ok:
        raise ValueError(message)


def prepare(root):
    catalog = json.loads((root / "sources.json").read_text(encoding="utf8"))
    hashes = {}
    for date, assets in catalog.items():
        for band, url in assets.items():
            f = 2 if band == "scl" else 1
            src = gdal.Open("/vsicurl/" + url)
            check(src.GetSpatialRef().IsSame(CRS), url)
            check(
                src.GetGeoTransform() == (399960, 10 * f, 0, 5100000, 0, -10 * f), url
            )
            a = src.GetRasterBand(1).ReadAsArray(X // f, Y // f, SIZE // f, SIZE // f)
            name = f"{date}_{band}.npy"
            path = root / name
            np.save(path, a, allow_pickle=False)
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            print(name, a.shape, a.min(), a.max(), flush=True)
    (root / "hashes.json").write_text(json.dumps(hashes, indent=2), encoding="utf8")


def corrected(red, nir, scl):
    # STAC scale 1e-4 and offset -0.1, applied once to the raw C1 DNs.
    good = np.isin(scl, [4, 5, 6]) & (red != 0) & (nir != 0)
    r = red.astype("float64") * 0.0001 - 0.1
    n = nir.astype("float64") * 0.0001 - 0.1
    return r, n, good & (np.abs(n + r) > 1e-12)


def make_inputs(root, out):
    for date in ("jun", "sep"):
        red, nir, scl = [
            np.load(root / f"{date}_{k}.npy") for k in ("red", "nir", "scl")
        ]
        r, n, good = corrected(red, nir, scl.repeat(2, 0).repeat(2, 1))
        for band, values in (("red", r), ("nir", n)):
            dst = gdal.GetDriverByName("GTiff").Create(
                str(out / f"{date}_{band}.tif"), SIZE, SIZE, 1, gdal.GDT_Float32
            )
            dst.SetSpatialRef(CRS)
            dst.SetGeoTransform(GT)
            b = dst.GetRasterBand(1)
            b.SetNoDataValue(NODATA)
            b.WriteArray(np.where(good, values, NODATA))
            b = dst = None


def extract(out):
    for name in ("jun", "sep", "change"):
        src = gdal.Open(str(out / f"{name}.tif"))
        check(src.GetGeoTransform() == GT and src.GetSpatialRef().IsSame(CRS), name)
        b = src.GetRasterBand(1)
        a = b.ReadAsArray().astype("float64")
        a[b.GetMaskBand().ReadAsArray() == 0] = np.nan
        np.save(out / f"{name}.npy", a)


if __name__ == "__main__":
    {"prepare": prepare, "inputs": make_inputs, "extract": extract}[sys.argv[1]](
        *map(Path, sys.argv[2:])
    )
