"""Benchmark one local create_map_layout JSON request in a new output directory."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from PIL import Image

from gismap_mcp.backends.headless import HeadlessWorkerBackend


def measure(worker, params, root, mode, repeats):
    loop = dict(params.get("quality_loop") or {})
    for key in ("mode", "compact", "reuse"):
        loop.pop(key, None)
    if mode != "legacy":
        loop.update(mode=mode, compact=True, reuse=True)
    job = dict(params, project_path=str(root / (mode + ".qgz")), quality_loop=loop)

    def invoke():
        start = perf_counter()
        result = worker.execute("create_map_layout", job)
        seconds = perf_counter() - start
        if not result.get("ok"):
            raise RuntimeError(result)
        return result, seconds

    first, elapsed = invoke()
    timing = []
    if first.get("reuse_status") == "miss":
        for _ in range(repeats):
            repeated, seconds = invoke()
            if repeated.get("reuse_status") != "hit":
                timing.clear()
                break
            timing.append(seconds)
    image = next(e["path"] for e in first["export"]["exports"] if e["format"] == "png")
    with Image.open(image) as im:
        digest = hashlib.sha256(im.convert("RGBA").tobytes()).hexdigest()
        size = im.size
    report = first["quality_loop"]
    return dict(
        first_s=elapsed,
        hits_s=timing,
        median_hit_s=median(timing) if timing else None,
        speedup_on_hit=elapsed / median(timing) if timing else None,
        response_bytes=len(json.dumps(first, ensure_ascii=False).encode()),
        previews=report["preview_count"],
        selected=report["selected"],
        review_required=first["review_required"],
        labels=report["final"]["labels"],
        pixels=size,
        rgba_sha256=digest,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("output", type=Path, help="A new directory")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    params = json.loads(args.request.read_text(encoding="utf-8-sig"))
    if any(
        isinstance(layer, dict) and layer.get("style_path")
        for layer in params["layers"]
    ):
        parser.error("Remove style output paths before benchmarking")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    worker = HeadlessWorkerBackend()
    results = {}
    try:
        worker.execute("check_environment", {})
        for mode in ("legacy", "standard", "fast", "publication"):
            row = measure(worker, params, root, mode, args.repeats)
            results[mode] = row
            row["same_pixels"] = (row["pixels"], row["rgba_sha256"]) == (
                results["legacy"]["pixels"], results["legacy"]["rgba_sha256"])
            (root / "benchmark.json").write_text(
                json.dumps(results, indent=2), encoding="utf8"
            )
            print(
                mode,
                round(row["first_s"], 3),
                row["median_hit_s"],
                row["same_pixels"],
                flush=True,
            )
    finally:
        worker.close()


if __name__ == "__main__":
    main()
