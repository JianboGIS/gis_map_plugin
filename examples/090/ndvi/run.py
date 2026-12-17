"""R05. Prepare once using public Sentinel-2 C1 COGs, then work offline."""

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

import numpy as np
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import find_qgis

HERE = Path(__file__).resolve().parent
ITEMS = {
    "jun": "S2B_T32TMR_20240627T103449_L2A",
    "sep": "S2B_T32TMR_20240915T102803_L2A",
}
CATALOG = (
    "https://earth-search.aws.element84.com/v1/collections/sentinel-2-c1-l2a/items/"
)
PREFIX = "https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/sentinel-2-c1-l2a/"


def worker_io(action, *paths):
    qgis = find_qgis()
    subprocess.run(
        [str(qgis.python_executable), str(HERE / "scene.py"), action, *map(str, paths)],
        env=qgis.build_env(),
        check=True,
        timeout=480,
    )


def verify(root):
    frozen = json.loads((HERE / "hashes.json").read_text(encoding="utf8"))
    for name, digest in frozen.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected input hash for {name}")


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    sources = {}
    for date, item in ITEMS.items():
        with urlopen(CATALOG + item, timeout=40) as response:
            data = json.load(response)
        if data["id"] != item:
            raise ValueError(item)
        sources[date] = {}
        for key in ("red", "nir", "scl"):
            asset = data["assets"][key]
            if not asset["href"].startswith(PREFIX) or item not in asset["href"]:
                raise ValueError("Unexpected asset location")
            if key != "scl":
                b = asset["raster:bands"][0]
                if (b["scale"], b["offset"], b["nodata"]) != (0.0001, -0.1, 0):
                    raise ValueError("Changed reflectance calibration")
            sources[date][key] = asset["href"]
    (root / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf8")
    worker_io("prepare", root)
    verify(root)


def reference(red, nir, quality):
    """Compute using integer DN differences and sums, independently of Float32 I/O."""
    a, b = red.astype(np.int32), nir.astype(np.int32)
    denom = b + a - 2000
    valid = (a > 0) & (b > 0) & (denom != 0) & (quality >= 4) & (quality <= 6)
    return np.divide(b - a, denom, where=valid, out=np.full(a.shape, np.nan))


def validate(root, out):
    expected = {}
    for date in ITEMS:
        red, nir, scl = (
            np.load(root / f"{date}_{k}.npy") for k in ("red", "nir", "scl")
        )
        expected[date] = reference(red, nir, np.kron(scl, np.ones((2, 2), dtype="u1")))
    expected["change"] = expected["sep"] - expected["jun"]
    checks = {}
    for name, ref in expected.items():
        actual = np.load(out / f"{name}.npy")
        good = np.isfinite(ref)
        if not good.any() or not np.array_equal(np.isnan(actual), ~good):
            raise ValueError(f"{name} mask mismatch")
        np.testing.assert_allclose(actual[good], ref[good], rtol=1e-5, atol=1e-5)
        checks[name] = {
            "valid": int(good.sum()),
            "mean": float(actual[good].mean()),
            "max_abs_error": float(np.abs(actual[good] - ref[good]).max()),
        }
    return checks


def run(root, out):
    from preview import render

    start = time.perf_counter()
    verify(root)
    out.mkdir(parents=True, exist_ok=False)
    worker_io("inputs", root, out)
    backend = HeadlessWorkerBackend(installation=find_qgis(), pool_size=1)
    algorithms = []
    response_bytes = 0
    try:
        for name in ("jun", "sep", "change"):
            if name == "change":
                inputs = {k: str(out / f"{k}.tif") for k in ITEMS}
                expression = '"sep@1" - "jun@1"'
            else:
                inputs = {k: str(out / f"{name}_{k}.tif") for k in ("red", "nir")}
                expression = '("nir@1" - "red@1") / ("nir@1" + "red@1")'
            response = backend.execute(
                "raster_calculator",
                {
                    "layers": inputs,
                    "expression": expression,
                    "output_path": str(out / f"{name}.tif"),
                },
            )
            algorithms.append(response["algorithm_used"])
            response_bytes += len(
                json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            )
    finally:
        backend.close()
    worker_io("extract", out)
    checks = validate(root, out)
    render(out)
    verify(root)
    report = {
        "cases": [
            {
                "id": "R05",
                "ok": True,
                "checks": checks,
                "preview": "R05.png",
                "items": ITEMS,
                "algorithms": algorithms,
                "calls": len(algorithms),
                "structured_bytes": response_bytes,
                "elapsed_s": time.perf_counter() - start,
            }
        ]
    }
    (out / "report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "run"])
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    data = args.data_dir.resolve()
    if args.action == "prepare":
        prepare(data)
    else:
        if not args.output_dir:
            parser.error("run needs --output-dir")
        run(data, args.output_dir.resolve())
