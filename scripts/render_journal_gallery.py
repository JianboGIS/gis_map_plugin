"""Render a multi-journal publication demo gallery with the real QGIS worker.

Generates three maps (PNG + PDF + .qgz + .qpt) into ``--out-dir`` (default: a
temporary directory):

1. ``elsevier_double_dem_cities`` - 190 mm Elsevier double-column DEM
   (``crameri_batlow``) with a graduated city layer, bilingual labels and the
   full cartographic furniture.
2. ``elsevier_compare_2x1`` - 190 mm two-panel comparison with ``a``/``b``
   panel badges, ``crameri_batlow`` versus ``crameri_vik``.
3. ``cn_journal_double`` - 165 mm Chinese core-journal thematic map with a
   Chinese title, subtitle, graduated polygons/points, halo labels and a
   map-review compliance footer.

The script never writes into the repository unless an explicit ``--out-dir`` is
given, and it prints a summary to stdout (this is a developer script, not the
MCP server, so stdout is fine here).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from gismap_mcp.backends.headless import HeadlessWorkerBackend  # noqa: E402
from gismap_mcp.qgis_env import find_qgis  # noqa: E402

CITIES = [
    ("\u5317\u4eac", "Beijing", 116.4074, 39.9042, 21.9),
    ("\u4e0a\u6d77", "Shanghai", 121.4737, 31.2304, 24.9),
    ("\u5e7f\u5dde", "Guangzhou", 113.2644, 23.1291, 18.7),
    ("\u6210\u90fd", "Chengdu", 104.0665, 30.5723, 21.2),
    ("\u897f\u5b89", "Xi'an", 108.9398, 34.3416, 13.0),
    ("\u54c8\u5c14\u6ee8", "Harbin", 126.6425, 45.7567, 10.0),
    ("\u4e4c\u9c81\u6728\u9f50", "Urumqi", 87.6168, 43.8256, 4.1),
    ("\u62c9\u8428", "Lhasa", 91.1322, 29.6604, 0.9),
    ("\u6b66\u6c49", "Wuhan", 114.3054, 30.5931, 13.7),
    ("\u6606\u660e", "Kunming", 102.8329, 24.8801, 8.6),
    ("\u91cd\u5e86", "Chongqing", 106.5516, 29.5630, 32.1),
    ("\u5929\u6d25", "Tianjin", 117.2000, 39.1333, 13.6),
]


def write_points(path: Path) -> Path:
    features = [
        {
            "type": "Feature",
            "properties": {
                "name_cn": cn,
                "name_en": en,
                "population_million": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
        }
        for cn, en, lon, lat, pop in CITIES
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def write_grid_polygons(path: Path, *, shift: float = 0.0) -> Path:
    """Create a coarse 3-degree polygon grid spanning China with a smooth field."""

    features = []
    index = 0
    for lon in range(75, 135, 3):
        for lat in range(20, 53, 3):
            value = (
                1800.0
                + 1200.0 * math.sin(math.radians(lon - 100 + shift))
                + 900.0 * math.cos(math.radians(lat * 2 + shift))
            )
            index += 1
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "cell_id": index,
                        "elevation_class": round(value, 1),
                        "zone_name": f"{lon}E-{lat}N",
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [lon, lat],
                                [lon + 3, lat],
                                [lon + 3, lat + 3],
                                [lon, lat + 3],
                                [lon, lat],
                            ]
                        ],
                    },
                }
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def build_dem(dem_path: Path, install) -> bool:
    """Rasterise the polygon field into a small GeoTIFF using gdal_rasterize."""

    import subprocess

    polygons = write_grid_polygons(dem_path.with_name("dem_source.geojson"))
    rasterize = Path(install.root) / "bin" / "gdal_rasterize.exe"
    if not rasterize.is_file():
        return False
    result = subprocess.run(
        [
            str(rasterize),
            "-a",
            "elevation_class",
            "-tr",
            "0.1",
            "0.1",
            "-a_srs",
            "EPSG:4326",
            # Match the polygon grid bounds exactly (75-135 E, 20-53 N) so the
            # raster has no nodata bands inside the frame; a 73/18/135/54 box
            # left white strips above and below the data (ISSUE-044).
            "-te",
            "75",
            "20",
            "135",
            "53",
            str(polygons),
            str(dem_path),
        ],
        env=install.build_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    return dem_path.is_file() and result.returncode == 0


def style_specs() -> dict[str, dict]:
    return {
        "dem": {
            "renderer": "singleband_pseudocolor",
            "palette": "crameri_batlow",
            "stretch": "minmax",
            "classes": 10,
        },
        "cities": {
            "renderer": "graduated",
            "field": "population_million",
            "mode": "jenks",
            "classes": 5,
            "palette": "brewer_ylorrd",
            "labels": {
                "field": "name_cn",
                "font_size": 7.0,
                "halo": True,
                "halo_size": 0.8,
                "placement": "around_point",
            },
        },
        "grid_batlow": {
            "renderer": "graduated",
            "field": "elevation_class",
            "mode": "equal_interval",
            "classes": 7,
            "palette": "crameri_batlow",
        },
        "grid_vik": {
            "renderer": "graduated",
            "field": "elevation_class",
            "mode": "equal_interval",
            "classes": 7,
            "palette": "crameri_vik",
        },
    }


DEMO_SPECS = [
    {
        "name": "elsevier_double_dem_cities",
        "preset": "elsevier_double",
        "title": "\u4e2d\u56fd\u4e3b\u8981\u57ce\u5e02\u4e0e\u5730\u5f62\u63d0\u53d6",
        "subtitle": "Elevation and urban population | Crameri Batlow | 190 mm Elsevier",
        "footer": "QGISMap demo | EPSG:4326 display | sample data",
        "legend_title": "Legend",
        "dpi": 300,
    },
    {
        "name": "elsevier_compare_2x1",
        "preset": "elsevier_compare_2x1",
        "title": "Terrain comparison with Crameri palettes",
        "subtitle": "Batlow versus Vik on identical class breaks | 190 mm",
        "footer": "QGISMap demo | two-panel comparison",
        "legend_title": "Terrain classes",
        "panel_labels": ["a", "b"],
        "dpi": 300,
    },
    {
        "name": "cn_journal_double",
        "preset": "cn_journal_double",
        "title": "\u4e2d\u56fd\u5730\u5f62\u4e0e\u57ce\u5e02\u4eba\u53e3\u4e13\u9898\u56fe",
        "subtitle": "\u6570\u636e\u6765\u6e90\uff1a\u793a\u4f8b\u683c\u7f51\u4e0e\u57ce\u5e02\u70b9\uff08\u4ec5\u7528\u4e8e\u6e32\u67d3\u9a8c\u8bc1\uff09",
        "footer": "\u5ba1\u56fe\u53f7\uff1aGS(2026)0000\u53f7 | \u5e95\u56fe\uff1a\u793a\u4f8b\u6570\u636e\uff0c\u6b63\u5f0f\u53d1\u5e03\u9700\u4f7f\u7528\u6807\u51c6\u5730\u56fe",
        "legend_title": "\u56fe\u4f8b",
        "dpi": 300,
    },
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=None, help="output directory (default: a temp dir)")
    parser.add_argument("--dpi", type=int, default=None, help="override the preset DPI")
    parser.add_argument("--only", default=None, help="render one demo by name")
    args = parser.parse_args(argv)

    out_dir = (
        Path(args.out_dir).expanduser().resolve()
        if args.out_dir
        else Path(tempfile.mkdtemp(prefix="gismap_gallery_"))
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    install = find_qgis()
    backend = HeadlessWorkerBackend(install, timeout=1800, startup_timeout=1800)
    outputs = []
    try:
        points = write_points(out_dir / "data" / "cities.geojson")
        grid_a = write_grid_polygons(out_dir / "data" / "grid_a.geojson", shift=0.0)
        grid_b = write_grid_polygons(out_dir / "data" / "grid_b.geojson", shift=18.0)
        dem = out_dir / "data" / "dem.tif"
        have_dem = build_dem(dem, install)
        styles = style_specs()

        for spec in DEMO_SPECS:
            if args.only and spec["name"] != args.only:
                continue
            if spec["name"] == "elsevier_double_dem_cities":
                layers = []
                if have_dem:
                    layers.append(
                        {
                            "path": str(dem),
                            "name": "Elevation (m)",
                            "style": styles["dem"],
                        }
                    )
                else:
                    layers.append(
                        {
                            "path": str(grid_a),
                            "name": "Elevation (m)",
                            "style": styles["grid_batlow"],
                        }
                    )
                layers.append(
                    {
                        "path": str(points),
                        "name": "\u4e2d\u56fd\u4e3b\u8981\u57ce\u5e02",
                        "style": styles["cities"],
                    }
                )
            elif spec["name"] == "elsevier_compare_2x1":
                # ISSUE-044: each panel must render its own layer.  Panel a is
                # Batlow, panel b is Vik; without explicit panel assignment
                # both map items would draw the same top layer.
                layers = [
                    {
                        "path": str(grid_a),
                        "name": "Batlow",
                        "style": styles["grid_batlow"],
                        "panel": 0,
                    },
                    {
                        "path": str(grid_b),
                        "name": "Vik",
                        "style": styles["grid_vik"],
                        "panel": 1,
                    },
                ]
            else:
                layers = [
                    {
                        "path": str(grid_b),
                        "name": "\u5730\u5f62\u5206\u7ea7",
                        "style": styles["grid_batlow"],
                    },
                    {
                        "path": str(points),
                        "name": "\u57ce\u5e02\u70b9",
                        "style": styles["cities"],
                    },
                ]
            params = {
                "layers": layers,
                "project_path": str(out_dir / spec["name"] / f"{spec['name']}.qgz"),
                "preset": spec["preset"],
                "title": spec["title"],
                "subtitle": spec["subtitle"],
                "footer": spec["footer"],
                "legend_title": spec["legend_title"],
            }
            if spec.get("panel_labels"):
                params["panel_labels"] = spec["panel_labels"]
            if spec["name"] == "elsevier_compare_2x1":
                # Explicit, exact panel assignment (layer index 0 -> a,
                # layer index 1 -> b) in addition to the per-layer "panel"
                # keys above.
                params["panel_layers"] = [[0], [1]]
            created = backend.execute("create_map_layout", params)
            exported = backend.execute(
                "export_map",
                {
                    "project_path": created["project_path"],
                    "formats": ["png", "pdf"],
                    "dpi": args.dpi or spec["dpi"],
                    "filename": spec["name"],
                },
            )
            outputs.append((spec, created, exported))
    finally:
        stray = backend.stray_stdout()
        backend.close()

    for spec, created, exported in outputs:
        png = next(
            (item["path"] for item in exported["exports"] if item["format"] == "png"), ""
        )
        print(f"[{spec['name']}]")
        print(f"  project : {created['project_path']}")
        print(f"  template: {created['qpt_path']}")
        print(f"  png     : {png}")
        print(f"  ok      : {exported['ok']}  layout_ok={exported['layout_ok']}")
        for diag in exported["diagnostics"]:
            print(
                f"  check {diag.get('format'):5s}: ok={diag.get('ok')} "
                f"problems={diag.get('problems')}"
            )
        if created.get("compliance_notice"):
            print(f"  compliance: {created['compliance_notice']['code']}")
    print(f"output directory: {out_dir}")
    print(f"stray stdout: {stray}")
    failures = [spec['name'] for spec, _, exported in outputs if not exported.get("ok")]
    if stray or failures:
        print(f"FAILED: {failures or 'stdout contamination'}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
