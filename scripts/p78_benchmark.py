"""Offline Windows QGIS benchmark."""

import argparse
import asyncio
import json
import os
import platform
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from statistics import median

import numpy as np
from p72_benchmark import HeadlessWorkerBackend, source, write_json
from PIL import Image

from gismap_mcp.server import create_server

ROOT = Path(__file__).resolve().parents[1] / "output_demo" / "p78"


def size(x):
    return len(json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode())


def contract():
    return {
        t.name: {
            "chars": len(t.description or ""),
            "definition": t.model_dump(mode="json", exclude_none=True),
            "bytes": size(t.model_dump(mode="json", exclude_none=True)),
        }
        for t in asyncio.run(create_server().list_tools())
    }


def worker(pool):
    return closing(
        HeadlessWorkerBackend(
            pool_size=pool, runner=Path(__file__).with_name("p78_runner.py")
        )
    )


def timed(fn, *args):
    start = time.perf_counter()
    result = fn(*args)
    return result, time.perf_counter() - start


def raster(w, d, n):
    src = d / "grid.tif"
    out = d / "calc.tif"
    version = w.execute("bench_make", {"n": n, "path": str(src)})
    r, s = timed(
        w.execute,
        "raster_calculator",
        {
            "layers": {"A": str(src)},
            "expression": '"A@1" * 2 + 1',
            "output_path": str(out),
        },
    )
    return dict(
        **version,
        seconds=s,
        peak_bytes=r.get("_peak"),
        algorithm=r.get("algorithm_id") or (r.get("algorithm") or {}).get("id"),
        output_bytes=out.stat().st_size,
        **w.execute("bench_check", {"n": n, "path": str(out)}),
    )


def job(d, mode):
    d.mkdir()
    return {
        "project_path": str(d / "map.qgz"),
        "layers": [source(d, "admin")],
        "preset": "auto",
        "title": "Synthetic regions",
        "lang": "en",
        "quality_loop": {
            "mode": mode,
            "dpi": 150,
            "print_width_mm": 120,
            "paper_style": True,
            "reuse": True,
        },
    }


def render(w, j):
    r, s = timed(w.execute, "create_map_layout", j)
    calls = r.pop("_calls")
    if not r.get("ok"):
        raise RuntimeError(str(r)[:500])
    p = Path(j["project_path"])
    snapshot = p.parent / f"snapshot_{time.time_ns()}.png"
    snapshot.write_bytes(p.with_suffix(".png").read_bytes())
    return {
        "seconds": s,
        "calls": calls,
        "renders": len(calls),
        "render_bytes": sum(b for _, b in calls),
        "reply_bytes": size(r),
        "project_bytes": p.stat().st_size,
        "png": str(snapshot),
        "cache": r.get("reuse_status"),
    }


def diff(a, b):
    with Image.open(a) as x, Image.open(b) as y:
        if x.size != y.size:
            return {"shape_changed": True}
        delta = np.abs(
            np.asarray(x.convert("RGB"), dtype=np.int16) - np.asarray(y.convert("RGB"))
        )
        return {
            "mae": float(delta.mean()),
            "changed": int((delta != 0).any(axis=2).sum()),
        }


def run(d, args):
    rows = {}

    def record(k, r):
        print(k, r, flush=True)
        rows.setdefault(k, []).append(r)

    for i in range(-1, args.repeat):
        folder = d / str(i)
        folder.mkdir()
        with worker(1) as w:
            record("raster", raster(w, folder, args.n))
    for pool in [1, 2]:
        with worker(pool) as w, ThreadPoolExecutor(2) as ex:
            for i in range(-1, args.repeat):
                jobs = [job(d / f"pool{pool}_{i}_{k}", "fast") for k in range(2)]
                pair, s = timed(
                    lambda jobs=jobs: list(ex.map(lambda item: render(w, item), jobs))
                )
                record(f"pool{pool}", {"seconds": s, "pair": pair})
                if pool == 1:
                    for mode in ["fast", "curated"]:
                        j = job(d / f"{mode}_{i}", mode)
                        record(mode, render(w, j))
                        if mode == "fast":
                            record("hot", render(w, j))
                            p = Path(j["layers"][0]["path"])
                            data = json.loads(p.read_text("utf8"))
                            data["features"][0]["properties"]["score"] = 22
                            write_json(p, data)
                            record("invalidated", render(w, j))
    return rows


def summarize(report, baseline=None):
    rows = report["rows"]
    measured = {k: v[1:] for k, v in rows.items()}
    report["medians"] = {
        k: {
            field: median(r[field] for r in samples)
            for field in samples[0]
            if all(type(r[field]) in (int, float) for r in samples)
        }
        for k, samples in measured.items()
    }
    report["images"] = {
        key: [diff(a["png"], b["png"]) for a, b in zip(measured["fast"], measured[key])]
        for key in ("hot", "invalidated", "curated")
    }
    report["images"]["pools"] = [
        diff(x["png"], y["png"])
        for a, b in zip(measured["pool1"], measured["pool2"])
        for x, y in zip(a["pair"], b["pair"])
    ]
    if baseline:
        if report["n"] != baseline["n"]:
            raise ValueError("Raster sizes differ")
        report["baseline_head"] = baseline["head"]
        report["seconds_ratio"] = {
            k: v["seconds"] / baseline["medians"][k]["seconds"]
            for k, v in report["medians"].items()
        }
        for k in ("fast", "curated"):
            ref = baseline["rows"][k][1]["png"]
            report["images"]["baseline_" + k] = (
                [diff(ref, r["png"]) for r in measured[k]]
                if Path(ref).exists()
                else None
            )
        report["tools_changed"] = report["tools"] != baseline["tools"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--n", type=int, default=3072)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if min(args.n, args.repeat) < 1:
        parser.error("Positive sizes and repetitions required")
    ROOT.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(dir=ROOT))
    os.environ.update(TMP=str(d), TEMP=str(d), GISMAP_CACHE_DIR=str(d / "cache"))
    print(d, flush=True)
    report = {
        "head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
        "platform": platform.platform(),
        "cpu": platform.processor(),
        "python": platform.python_version(),
        "tools": contract(),
        "n": args.n,
        "rows": run(d, args),
    }
    summarize(
        report, json.loads(args.baseline.read_text("utf8")) if args.baseline else None
    )
    write_json(d / "report.json", report)


if __name__ == "__main__":
    main()
