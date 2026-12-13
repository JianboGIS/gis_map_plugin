"""Generate a demo M3 map for visual acceptance checking.

Usage (from the repository root):

    python scripts/render_m3_demo.py
    python scripts/render_m3_demo.py --dpi 600 --preset nature_single

The output directory defaults to ``%TEMP%/gismap_m3_demo`` so the repository
stays clean.  Pass ``--out-dir output_demo`` to keep an inspectable copy
(``output_demo/`` is git-ignored).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from gismap_mcp.backends.headless import HeadlessWorkerBackend  # noqa: E402
from gismap_mcp.qgis_env import find_qgis  # noqa: E402

CITIES = [
    ("\u5317\u4eac", 116.4074, 39.9042, 21.9, "\u534e\u5317"),
    ("\u4e0a\u6d77", 121.4737, 31.2304, 24.9, "\u534e\u4e1c"),
    ("\u5e7f\u5dde", 113.2644, 23.1291, 18.7, "\u534e\u5357"),
    ("\u6210\u90fd", 104.0665, 30.5723, 21.2, "\u897f\u5357"),
    ("\u897f\u5b89", 108.9398, 34.3416, 13.0, "\u897f\u5317"),
    ("\u54c8\u5c14\u6ee8", 126.6425, 45.7567, 10.0, "\u4e1c\u5317"),
    ("\u4e4c\u9c81\u6728\u9f50", 87.6168, 43.8256, 4.1, "\u897f\u5317"),
    ("\u62c9\u8428", 91.1322, 29.6604, 0.9, "\u897f\u5357"),
    ("\u6b66\u6c49", 114.3054, 30.5931, 13.7, "\u534e\u4e2d"),
    ("\u6606\u660e", 102.8329, 24.8801, 8.6, "\u897f\u5357"),
]

STYLE = {
    "renderer": "graduated",
    "field": "population_million",
    "mode": "jenks",
    "classes": 4,
    "palette": "brewer_ylgnbu",
    "labels": {
        "field": "name",
        "font_size": 8.0,
        "halo": True,
        "halo_size": 0.9,
        "placement": "around_point",
    },
}


def build_sample(path: Path) -> Path:
    features = [
        {
            "type": "Feature",
            "properties": {"name": name, "population_million": pop, "region": region},
            "geometry": {"type": "Point", "coordinates": [x, y]},
        }
        for name, x, y, pop, region in CITIES
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": features}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", default="standard_a4_landscape")
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--out-dir", default=None)
    parser.add_argument(
        "--formats", default="png,pdf,svg", help="comma separated export formats"
    )
    args = parser.parse_args(argv)

    out_dir = (
        Path(args.out_dir).expanduser().resolve()
        if args.out_dir
        else Path(tempfile.mkdtemp(prefix="gismap_m3_demo_"))
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    sample = build_sample(out_dir / "demo_cities.geojson")

    backend = HeadlessWorkerBackend(find_qgis(), timeout=900, startup_timeout=900)
    try:
        created = backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {
                        "path": str(sample),
                        "name": "\u4e2d\u56fd\u4e3b\u8981\u57ce\u5e02",
                        "style": STYLE,
                    }
                ],
                "project_path": str(out_dir / "map.qgz"),
                "preset": args.preset,
                "title": (
                    "中国主要城市人口专题图"
                ),
                "subtitle": (
                    "数据来源：示例数据（仅用于渲染验证）"
                ),
                "legend_title": "\u56fe\u4f8b",
            },
        )
        formats = [item.strip() for item in args.formats.split(",") if item.strip()]
        exported = backend.execute(
            "export_map",
            {
                "project_path": created["project_path"],
                "formats": formats,
                "dpi": args.dpi,
            },
        )
        stray = backend.stray_stdout()
    finally:
        backend.close()

    print(f"project : {created['project_path']}")
    print(f"template: {created['qpt_path']}")
    for entry in exported["exports"]:
        print(f"{entry['format']:5s}: {entry['path']} ({entry['size_bytes']} bytes)")
    for diag in exported["diagnostics"]:
        label = diag.get("format") or "image"
        print(f"check {label}: ok={diag.get('ok')} problems={diag.get('problems')}")
    print(f"layout items within page: {exported['layout_ok']}")
    print(f"stray stdout: {stray}")
    if created.get("compliance_notice"):
        print(f"compliance: {created['compliance_notice']['code']}")
    print(f"output directory: {out_dir}")
    return 0 if exported["ok"] and not stray else 1


if __name__ == "__main__":
    raise SystemExit(main())
