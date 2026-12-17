"""Run the public examples in a new Linux container without network access."""

import argparse
import subprocess
from pathlib import Path


def mount(source, target, readonly=True):
    spec = f"type=bind,source={source.resolve(strict=True)},target={target}"
    return ["--mount", spec + (",readonly" if readonly else "")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--image", default="gismap-b05:local")
    args = parser.parse_args()
    if not args.wheel.match("gismap_mcp-*.whl"):
        parser.error("Expected a built GISMap wheel")
    mounts = mount(Path(__file__).parents[1], "/cases")
    mounts += mount(args.wheel, "/dist/" + args.wheel.name)
    for name in ("ndvi", "terrain", "vector"):
        mounts += mount(args.data / name / "data", f"/data/{name}/data")
    args.result.mkdir(parents=True, exist_ok=False)
    mounts += mount(args.result, "/results", readonly=False)
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "1000:1000",
            "--env",
            "HOME=/tmp",
            "--env",
            "GISMAP_QGIS_ROOT=/usr",
            *mounts,
            args.image,
            "sh",
            "-ec",
            "python -m pip install --no-index --no-deps "
            "--target /tmp/gismap /dist/*.whl "
            "&& PYTHONPATH=/tmp/gismap python /cases/verify.py "
            "/data /results/b05 --require-isolation",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
