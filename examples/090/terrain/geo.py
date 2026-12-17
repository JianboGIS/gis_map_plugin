"""Local GDAL I/O in the QGIS Python interpreter."""

import json
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr, osr

from model import BOUNDS, CELL, CRS, HALO, HEIGHT, NODATA, WIDTH

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()

FILES = {
    "dem": "elev_ned_30m.tif",
    "land": "landclass96.tif",
    "roads": "roadsmajor.tif",
}


def srs(epsg=CRS):
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(epsg)
    crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return crs


def bounds(halo=0):
    dx = halo * CELL
    x0, y0, x1, y1 = BOUNDS
    return x0 - dx, y0 - dx, x1 + dx, y1 + dx


def transform(halo=0):
    x0, _, _, y1 = bounds(halo)
    return x0, CELL, 0, y1, 0, -CELL


def dimensions(halo=0):
    return HEIGHT + 2 * halo, WIDTH + 2 * halo


def read(path, *, grid=True):
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(1)
    values = band.ReadAsArray().astype("float64")
    if grid:
        crs = ds.GetSpatialRef()
        assert crs.IsSame(srs()) and crs.GetLinearUnits() == 1
        assert ds.GetGeoTransform() == transform() and values.shape == dimensions()
    values[band.GetMaskBand().ReadAsArray() == 0] = np.nan
    return values


def write_grid(path, array, *, projection=None, affine=None, unit=""):
    height, width = array.shape
    ds = gdal.GetDriverByName("GTiff").Create(
        str(path),
        width,
        height,
        1,
        gdal.GDT_Float32,
        options=["COMPRESS=DEFLATE"],
    )
    ds.SetGeoTransform(affine or transform())
    ds.SetSpatialRef(projection or srs())
    band = ds.GetRasterBand(1)
    band.SetUnitType(unit)
    band.SetNoDataValue(NODATA)
    band.WriteArray(np.where(np.isfinite(array), array, NODATA))
    ds.FlushCache()


def warp(data, out, name):
    halo = HALO if name == "roads" else 0
    roads = name == "roads"
    target = gdal.Warp(
        str(out / f"{name}.tif"),
        str(data / FILES[name]),
        dstSRS=f"EPSG:{CRS}",
        outputBounds=bounds(halo),
        xRes=CELL,
        yRes=CELL,
        errorThreshold=0,
        # Equal nominal cell sizes: use a fixed 2x2 bilinear kernel on both GDALs.
        warpOptions=["XSCALE=1", "YSCALE=1"] if name == "dem" else [],
        resampleAlg="bilinear" if name == "dem" else "near",
        srcNodata=NODATA,
        dstNodata=0 if roads else NODATA,
        outputType=gdal.GDT_Byte if roads else gdal.GDT_Float32,
        creationOptions=["COMPRESS=DEFLATE"],
    )
    if name == "dem":
        target.GetRasterBand(1).SetUnitType("m")
    target.FlushCache()


def create_zones(out):
    x0, y0, x1, y1 = BOUNDS
    mid = x0 + WIDTH // 2 * CELL
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(out / "zones.gpkg"))
    layer = ds.CreateLayer("zones", srs(), ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("zone", ogr.OFTString))
    for name, left, right in (("West", x0, mid), ("East", mid, x1)):
        ring = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in ((left, y0), (right, y0), (right, y1), (left, y1), (left, y0)):
            ring.AddPoint_2D(x, y)
        polygon = ogr.Geometry(ogr.wkbPolygon)
        polygon.AddGeometry(ring)
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField("zone", name)
        feature.SetGeometry(polygon)
        layer.CreateFeature(feature)


def write_json(path, value):
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def main():
    import sys

    from reference import build, validate

    mode, data, out, *rest = sys.argv[1:]
    if mode == "build":
        build(Path(data), Path(out))
    elif mode == "crop":
        out = Path(out)
        ds = gdal.Translate(
            str(out / "roads_distance.tif"),
            str(out / "roads_halo_distance.tif"),
            srcWin=(HALO, HALO, WIDTH, HEIGHT),
            creationOptions=["COMPRESS=DEFLATE"],
        )
        ds.FlushCache()
    elif mode == "validate":
        validate(Path(out), rest[0])
    else:
        raise ValueError(f"Unknown local I/O mode: {mode}")


if __name__ == "__main__":
    main()
