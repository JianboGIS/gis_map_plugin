"""Offline reference checks and three-scenario QGIS publication on local CZT data."""

from pathlib import Path
import argparse
import asyncio
import json
import tempfile

from gismap_mcp.gallery import search
from gismap_mcp.reference_index import descriptors
from gismap_mcp.server import create_server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gallery", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    root = Path("output_demo/p8").resolve()
    root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=root))
    print(out, flush=True)
    entries = json.loads((args.gallery / "catalog.json").read_text("utf8"))
    files = [args.gallery / e["file"] for e in entries if e["category"] == "gis"]
    layouts, _ = descriptors(files, cache=False)
    audit = {}
    matches = search(args.gallery, "", example=args.reference, audit=audit, cache=False)
    report = dict(
        gallery={p.stem: d["grid"] for p, d in zip(files, layouts)},
        example=args.reference.name,
        audit=audit,
        matches=[m for m, _ in matches],
    )
    (out / "retrieval.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    names = [
        ("ecological", "Ecological"),
        ("integrated", "Integrated"),
        ("urban", "Urban"),
    ]
    layers = [
        dict(
            path=str((args.data / f"lsi_{stem}_200m.tif").resolve()),
            name="Suitability index",
            role="scenario",
            caption=label,
            style=dict(
                renderer="pseudocolor",
                palette="crameri_batlow",
                min_value=0,
                max_value=100,
            ),
        )
        for stem, label in names
    ]
    request = dict(
        layers=layers,
        project_path=str(out / "czt.qgz"),
        lang="en",
        quality_loop=dict(
            mode="fast",
            dpi=300,
            paper=dict(
                request="Compare suitability scenarios",
                figures=["series"],
                memory=False,
                metric="Leisure suitability",
                references=[str(args.reference.resolve())],
                print=dict(width_mm=180, dpi=300),
            ),
        ),
    )
    server = create_server()
    try:
        _, result = asyncio.run(server.call_tool("create_map_layout", request))
    finally:
        server._gismap_manager.close()
    print(result)
    folder = Path(result["folder"])
    plan = json.loads((folder / "plan.json").read_text("utf8"))
    assert plan["jobs"][0]["quality_loop"]["reference_layout"]["grid"] == [1, 3]
    assert all(
        layer["style"]["palette"] == "crameri_batlow"
        for layer in plan["jobs"][0]["layers"]
    )
    assert Path(result["archive"]).is_file()


if __name__ == "__main__":
    main()
