"""Windows QGIS 3.44.15 acceptance on private copies of CZT data."""

import argparse
import ctypes
import hashlib
import json
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FILES = {
    "dem": "raw/raster/czt_dem_wgs84.tif",
    "cover": "raw/raster/czt_worldcover_2021_wgs84.tif",
    "roads": "processed/vectors/osm_roads_major_proj.gpkg",
    "cities": "processed/vectors/czt_cities_proj.gpkg",
    "lsi": "results/lsi_integrated_200m.tif",
}


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root):
    return {
        p.relative_to(root).as_posix(): digest(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf8"
    )


def prepare(root):
    import xml.etree.ElementTree as ET

    from osgeo import gdal
    from qgis.core import Qgis

    check(Qgis.QGIS_VERSION_INT == 34415, Qgis.QGIS_VERSION)
    src = gdal.Open(str(root / "dem.tif"))
    w, h = src.RasterXSize, src.RasterYSize
    check(100_000_000 <= 10 * w * h <= 120_000_000, (w, h))
    xml = ET.fromstring(gdal.Translate("", src, format="VRT").GetMetadata("xml:VRT")[0])
    xml.set("rasterYSize", str(h * 10 + 1))
    band = xml.find("VRTRasterBand")
    template = band.find("SimpleSource")
    band.remove(template)
    for i in range(10):
        item = ET.fromstring(ET.tostring(template))
        item.find("DstRect").set("yOff", str(i * h))
        band.append(item)
    if band.find("NoDataValue") is None:
        ET.SubElement(band, "NoDataValue").text = "-9999"
    ET.ElementTree(xml).write(root / "large.vrt", encoding="utf8")
    save(root / "version.json", [Qgis.QGIS_VERSION, gdal.VersionInfo("--version")])


def raster(src, out):
    import numpy as np
    from osgeo import gdal

    a, b = [gdal.Open(str(p)) for p in (src, out)]
    w, h = a.RasterXSize, a.RasterYSize
    check(
        (w, h) == (b.RasterXSize, b.RasterYSize)
        and a.GetGeoTransform() == b.GetGeoTransform()
        and a.GetSpatialRef().IsSame(b.GetSpatialRef()),
        out,
    )
    x, y = a.GetRasterBand(1), b.GetRasterBand(1)
    nd, od = x.GetNoDataValue(), y.GetNoDataValue()

    def mask(z, v):
        return ~np.isfinite(z) | (z == v) if v is not None else ~np.isfinite(z)

    missing = 0
    lo, hi = float("inf"), -float("inf")
    for row in range(0, h, 128):
        u, v = [t.ReadAsArray(0, row, w, min(128, h - row)) for t in (x, y)]
        m = mask(u, nd)
        check(np.array_equal(m, mask(v, od)), (out, row, "mask"))
        missing += int(m.sum())
        valid = u[~m].astype("float64")
        if valid.size:
            lo = min(lo, float(valid.min()))
            hi = max(hi, float(valid.max()))
        check(
            np.array_equal((valid * 2).astype("float32"), v[~m]), (out, row, "values")
        )
    check(missing < w * h and (src.suffix != ".vrt" or missing >= w), missing)
    return {
        "size": [w, h],
        "missing": missing,
        "limits": [lo, hi],
        "nodata": [nd, od],
        "grid": a.GetGeoTransform(),
        "crs": a.GetSpatialRef().GetAuthorityCode(None),
    }


def vector(src, out):
    from osgeo import ogr, osr

    def signatures(path, transform):
        ds = ogr.Open(str(path))
        layer = ds.GetLayer()
        s = layer.GetSpatialRef()
        target = osr.SpatialReference()
        target.ImportFromEPSG(4326)
        target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        check(s.GetAuthorityCode(None) == ("4526" if transform else "4326"), s)
        ct = osr.CoordinateTransformation(s, target)

        def coords(g):
            if g.GetGeometryCount():
                return [coords(c) for c in g]
            return [(round(x, 7), round(y, 7)) for x, y, *_ in g.GetPoints()]

        hashes = []
        for f in layer:
            g = f.GetGeometryRef()
            check(g and not g.IsEmpty(), path)
            if transform:
                check(g.Transform(ct) == 0, path)
            hashes.append(hashlib.sha256(str(coords(g)).encode()).hexdigest())
        return sorted(hashes)

    expected = signatures(src, True)
    check(expected and expected == signatures(out, False), out)
    return {
        "features": len(expected),
        "geometry": hashlib.sha256("".join(expected).encode()).hexdigest(),
    }


def verify(root):
    from osgeo import gdal

    gdal.SetCacheMax(64 * 1024**2)
    results = {}
    for p in sorted(root.glob("out_*")):
        if p.suffix not in (".gpkg", ".tif"):
            continue
        key = p.stem.split("_")[1]
        src = root / (key + (".vrt" if key == "large" else p.suffix))
        results[p.name] = (vector if p.suffix == ".gpkg" else raster)(src, p)
        save(root / "checks.json", results)


def counters(proc):
    # PROCESS_MEMORY_COUNTERS_EX on Win64: two DWORDs then nine SIZE_T fields.
    buf = (ctypes.c_size_t * 10)()
    handles = ctypes.c_ulong()
    kernel = ctypes.WinDLL("kernel32")
    h = ctypes.c_void_p(int(proc._handle))
    check(
        kernel.K32GetProcessMemoryInfo(h, ctypes.byref(buf), ctypes.sizeof(buf)),
        "memory",
    )
    check(kernel.GetProcessHandleCount(h, ctypes.byref(handles)), "handles")
    check(buf[9] > 0, "private bytes")
    return round(buf[2] / 2**20, 3), round(buf[9] / 2**20, 3), handles.value


def measure(worker, action, params, record):
    from gismap_mcp.backends.base import BackendError

    proc = worker._process

    stop = threading.Event()
    samples = []

    def sample():
        while True:
            samples.append(counters(proc))
            if stop.wait(0.02):
                break

    t = threading.Thread(target=sample)
    t.start()
    start = time.perf_counter()
    try:
        record["response"] = worker.execute(action, params)
    except BackendError as e:
        record["error"] = [e.code, str(e)]
    finally:
        stop.set()
        t.join()
        record.update(
            pid=proc.pid,
            seconds=round(time.perf_counter() - start, 4),
            peak_MiB=max(x[0] for x in samples),
            peak_private=max(x[1] for x in samples),
            peak_handles=max(x[2] for x in samples),
            samples=len(samples),
        )
    check(worker._process is proc and proc.poll() is None, "worker restarted")


def validate(records, checks):
    check(len({r["pid"] for r in records}) == 1, "session")
    for key in [*FILES, "large"]:
        rows = [r for r in records if r["key"] == key]
        check(len(rows) == (1 if key == "large" else 3), key)
        check(
            len({r["hash"] for r in rows}) == 1
            if key not in ("roads", "cities")
            else True,
            key,
        )
        check(all(checks[r["file"]] == checks[rows[0]["file"]] for r in rows), key)


CYCLE = ("dem", "wc200", "roads", "cities", "lsi")
ROUNDS = 22


def sampled(rounds):
    check(rounds >= 4, "at least four rounds required")
    return {0, (rounds - 1) // 2, rounds - 1}


def slope(values):
    mid = (len(values) - 1) / 2
    return sum((i - mid) * v for i, v in enumerate(values)) / sum(
        (i - mid) ** 2 for i in range(len(values))
    )


def windows(values):
    summary = {}
    for name, part in (("21-40", values[20:40]), ("81-100", values[80:100])):
        summary[name] = {
            "median": statistics.median(part),
            "slope": slope(part),
            "max": max(part),
            "min": min(part),
        }
    summary["delta"] = summary["81-100"]["median"] - summary["21-40"]["median"]
    return summary


def grids(root):
    from osgeo import gdal

    info = {}
    for name in ("cover", "wc200", "lsi"):
        ds = gdal.Open(str(root / (name + ".tif")))
        info[name] = {
            "size": [ds.RasterXSize, ds.RasterYSize],
            "transform": ds.GetGeoTransform(),
            "epsg": ds.GetSpatialRef().GetAuthorityCode(None),
        }
    save(root / "grids.json", info)
    check(info["wc200"] == info["lsi"] and info["lsi"]["epsg"] == "4526", info)


def content_hash(path):
    if path.suffix != ".gpkg":
        return digest(path)
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        table, column = db.execute(
            "SELECT table_name,column_name FROM gpkg_geometry_columns"
        ).fetchone()

        def quote(value):
            return '"' + value.replace('"', '""') + '"'

        sql = f"SELECT {quote(column)} FROM {quote(table)}"
        hashes = sorted(hashlib.sha256(blob).digest() for (blob,) in db.execute(sql))
    db.close()
    return hashlib.sha256(b"".join(hashes)).hexdigest()


def summarize(rows, rounds=ROUNDS):
    check([r["key"] for r in rows] == list(CYCLE) * rounds, "sequence")
    check(len({r["pid"] for r in rows}) == 1, "session")
    for k in CYCLE:
        check(len({r["content"] for r in rows if r["key"] == k}) == 1, k)
    ends = [r["idle"] for r in rows if r["key"] == CYCLE[-1]]
    post = ends[2:]
    extra = {}
    if rounds >= 100:
        for field, peak in (
            ("idle", "peak_MiB"),
            ("private", "peak_private"),
            ("handles", "peak_handles"),
        ):
            values = [r[field] for r in rows if r["key"] == CYCLE[-1]]
            extra[field] = {
                "values": values,
                "windows": windows(values),
                "peak": max(r[peak] for r in rows),
            }
    return {
        "metrics": extra,
        "round_end_MiB": ends,
        "post_slope_MiB_per_round": slope(post),
        "peak": max(r["peak_MiB"] for r in rows),
        "seconds": sum(r["seconds"] for r in rows),
    }


def run(source, root, soak=False, rounds=ROUNDS):
    import gismap_mcp
    from gismap_mcp.backends.headless import HeadlessWorkerBackend
    from gismap_mcp.qgis_env import find_qgis

    save(
        root / "workspace.json",
        {
            "version": gismap_mcp.__version__,
            "module": gismap_mcp.__file__,
            "rounds": rounds if soak else None,
        },
    )
    retained = sampled(rounds)
    install = find_qgis()
    env = install.build_env()
    env.update(GISMAP_TURBO="1", GDAL_CACHEMAX="64", QT_QPA_PLATFORM="offscreen")

    def child(mode):
        subprocess.run(
            install.build_python_command(__file__, [mode, str(root)]),
            env=env,
            check=True,
            timeout=300,
        )

    paths = {}
    for key, rel in FILES.items():
        paths[key] = root / (key + Path(rel).suffix)
        shutil.copyfile(source / rel, paths[key])
    paths["large"] = root / "large.vrt"
    child("prepare")
    if soak:
        paths["wc200"] = root / "wc200.tif"
        shutil.copyfile(
            source / "processed/rasters/worldcover_200m.tif", paths["wc200"]
        )
        child("grids")
    initial = {k: digest(p) for k, p in paths.items()}
    records = []
    worker = HeadlessWorkerBackend(install, pool_size=1, timeout=180, env=env)
    try:
        jobs = CYCLE * rounds if soak else [*FILES, "invalid", *FILES, "large", *FILES]
        start = time.perf_counter()
        for i, key in enumerate(jobs):
            src = paths["dem" if key == "invalid" else key]
            out = root / f"out_{key}_{i}.{'gpkg' if src.suffix == '.gpkg' else 'tif'}"
            check(not out.exists(), out)
            action = "raster_calculator"
            params = {"layers": {"a": str(src)}, "expression": "a@1 * 2"}
            if key == "invalid":
                params["cell_size"] = -1
            if src.suffix == ".gpkg":
                action = "reproject_layer"
                params = {"input_path": str(src), "target_crs": "EPSG:4326"}
            params["output_path"] = str(out)
            row = {"key": key, "file": out.name, "action": action, "params": params}
            records.append(row)
            measure(worker, action, params, row)
            if soak:
                time.sleep(0.1)
                row["idle"], row["private"], row["handles"] = counters(worker._process)
                for field, peak in (
                    ("idle", "peak_MiB"),
                    ("private", "peak_private"),
                    ("handles", "peak_handles"),
                ):
                    row[peak] = max(row[field], row[peak])
            save(root / "runs.json", records)
            print(key, row["seconds"], row["peak_MiB"], row.get("error"), flush=True)
            if key == "invalid":
                check(
                    row.get("error", [""])[0] == "INVALID_PARAMETER"
                    and not out.exists(),
                    row,
                )
            else:
                check("error" not in row and out.stat().st_size, row)
                row["hash"] = digest(out)
                if soak:
                    row["content"] = (
                        content_hash(out) if out.suffix == ".gpkg" else row["hash"]
                    )
                    row["retained"] = i // len(CYCLE) in retained
                    if not row["retained"]:
                        out.unlink()
        if soak:
            save(
                root / "trend.json",
                {**summarize(records, rounds), "elapsed": time.perf_counter() - start},
            )
    finally:
        worker.close()
        save(root / "runs.json", records)
    child("verify")
    checks = json.loads((root / "checks.json").read_text(encoding="utf8"))
    if soak:
        records = [r for r in records if r["retained"]]
        check(len(records) == len(checks) == len(CYCLE) * len(retained), "sample size")
        for key in CYCLE:
            values = [checks[r["file"]] for r in records if r["key"] == key]
            check(all(v == values[0] for v in values), key)
    else:
        validate(records, checks)
    check(initial == {k: digest(p) for k, p in paths.items()}, "private inputs")
    for row in records:
        p = root / row["file"]
        check(digest(p) == row["hash"] if "hash" in row else not p.exists(), p)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--soak", action="store_true")
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    args = parser.parse_args()
    if args.rounds < 4 or (not args.soak and args.rounds != ROUNDS):
        parser.error("--rounds requires --soak and at least four rounds")
    source = args.source.resolve()
    base = args.output.resolve()
    check(
        sys.platform == "win32"
        and sys.maxsize > 2**32
        and not base.is_relative_to(source),
        "Windows x64, separate output required",
    )
    base.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=base, prefix="run_"))
    print(root, flush=True)
    before = snapshot(source)
    save(root / "before.json", before)
    try:
        run(source, root, args.soak, args.rounds)
    finally:
        after = snapshot(source)
        save(root / "after.json", after)
        check(before == after, "source changed")
    save(
        root / "pass.json",
        {
            "files": len(before),
            "bytes": sum(p.stat().st_size for p in root.iterdir() if p.is_file()),
        },
    )


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("prepare", "verify", "grids"):
        globals()[sys.argv[1]](Path(sys.argv[2]))
    else:
        main()
