"""Real QGIS integration tests for Phase 7.5 scientific composite plot boards.

Verifies 89 mm, 120 mm, and 180 mm publication layouts with:
- scatter linear regression (slope, intercept, r_squared, fitted line)
- violin KDE plots (explicit bandwidth, non-finite, single-sample, constant, zero-IQR)
- colorbar-coupled histograms (per-bin hex colors)
- box, error, time (confidence band / area change), bars, and summary panels
- editable .qgz/.qpt projects, 150-300 DPI PNGs, and vector PDFs
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_env import QGISEnvironmentError, QGISInstallation, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration

CLASSES = [
    {"value": 0, "label": "Water", "color": "#4077af"},
    {"value": 1, "label": "Wetland", "color": "#80b1d3"},
    {"value": 2, "label": "Cropland", "color": "#f3dea8"},
    {"value": 3, "label": "Forest", "color": "#3c9e92"},
    {"value": 4, "label": "Core Forest", "color": "#075a60"},
]

CLASSES_ZH = [
    {"value": 0, "label": "永久水域", "color": "#4077af"},
    {"value": 1, "label": "湿地滩涂", "color": "#80b1d3"},
    {"value": 2, "label": "农田耕地", "color": "#f3dea8"},
    {"value": 3, "label": "乔木林地", "color": "#3c9e92"},
    {"value": 4, "label": "核心林区", "color": "#075a60"},
]


def _create_equal_area_raster(install: QGISInstallation, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    script = """
import sys
import numpy as np
from osgeo import gdal, osr

ds = gdal.GetDriverByName("GTiff").Create(sys.argv[1], 180, 140, 1, gdal.GDT_Byte)
crs = osr.SpatialReference()
crs.ImportFromEPSG(6933)
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform((10800000.0, 200.0, 0.0, 3550000.0, 0.0, -200.0))
y, x = np.indices((140, 180))
dist = np.hypot((x - 90) / 55.0, (y - 70) / 45.0)
arr = np.full((140, 180), 2, dtype=np.uint8)
arr[dist < 1.15] = 3
arr[dist < 0.62] = 4
arr[(x < 35) & (y > 40)] = 0
arr[(x >= 35) & (x < 52) & (y > 35)] = 1
band = ds.GetRasterBand(1)
band.SetNoDataValue(255)
band.WriteArray(arr)
ds.FlushCache()
ds = None
"""
    subprocess.run(
        [str(install.python_executable), "-c", script, str(dest)],
        env=install.build_env(),
        check=True,
        timeout=60,
    )
    return dest


def _sample_plots() -> dict[str, dict]:
    rng = np.random.default_rng(75)
    return {
        "histogram": {
            "title": "Suitability index",
            "xlabel": "Index score",
            "ylabel": "Pixels",
            "edges": [0, 20, 40, 60, 80, 100],
            "counts": [18, 34, 62, 48, 25],
            "colors": ["#4077af", "#80b1d3", "#f3dea8", "#3c9e92", "#075a60"],
        },
        "violin": {
            "title": "Canopy height",
            "xlabel": "Zone",
            "ylabel": "Height (m)",
            "groups": {
                "Core": rng.normal(24.0, 3.2, 80).tolist(),
                "Edge": [12.0] * 18 + [18.0, 20.0],
                "NaN": [8.0, 10.0, float("nan"), 12.5, float("inf"), 15.0],
                "One": [14.0],
                "Flat": [6.0, 6.0, 6.0, 6.0],
            },
        },
        "scatter": {
            "title": "NDVI vs Biomass",
            "xlabel": "NDVI",
            "ylabel": "AGB (Mg/ha)",
            "x": [0.22, 0.31, 0.42, 0.51, 0.63, 0.72, 0.81, 0.88],
            "y": [28.0, 44.0, 61.0, 79.0, 102.0, 118.0, 134.0, 149.0],
            "regression": "linear",
        },
        "box": {
            "title": "Soil organic carbon",
            "xlabel": "Class",
            "ylabel": "SOC (g/kg)",
            "groups": {
                "Crop": [9.2, 11.4, 12.8, 14.1, 16.5],
                "Wet": [18.0, 22.5, 25.0, 28.4, 33.1],
                "For": [15.4, 19.2, 22.8, 26.0, 31.0],
                "Core": [24.0, 28.5, 32.1, 36.2, 41.8],
            },
        },
        "error": {
            "title": "Elevation transect",
            "xlabel": "Distance (km)",
            "ylabel": "Slope (deg)",
            "x": [2, 6, 10, 14, 18],
            "y": [4.2, 8.6, 14.5, 11.2, 6.8],
            "low": [2.8, 6.5, 11.8, 8.9, 5.1],
            "high": [5.6, 10.7, 17.2, 13.5, 8.5],
            "interval": "±1 SD",
        },
        "time": {
            "title": "Forest area change",
            "xlabel": "Year",
            "ylabel": "Area (km²)",
            "x": [2000, 2005, 2010, 2015, 2020, 2025],
            "y": [210.0, 224.0, 241.0, 258.0, 276.0, 292.0],
            "low": [198.0, 211.0, 227.0, 242.0, 260.0, 274.0],
            "high": [222.0, 237.0, 255.0, 274.0, 292.0, 310.0],
            "interval": "95% CI",
        },
    }


def run_acceptance_suite(
    dest: Path,
    install: QGISInstallation | None = None,
    worker: HeadlessWorkerBackend | None = None,
    dpi: int = 150,
) -> dict[str, dict]:
    """Render 89, 120, and 180 mm scientific composite figures and verify outputs."""
    install = install or find_qgis()
    dest.mkdir(parents=True, exist_ok=True)
    raster = _create_equal_area_raster(install, dest / "landcover_eqarea.tif")
    plots = _sample_plots()

    cases = [
        {
            "stem": "p75_89mm_bottom_zh",
            "width": 89,
            "lang": "zh",
            "title": "研究区林地分布与统计特征",
            "classes": CLASSES_ZH,
            "board": {
                "placement": "bottom",
                "lang": "zh",
                "modules": ["bars", "histogram", "violin"],
                "plots": {
                    "histogram": {
                        **plots["histogram"],
                        "title": "适宜性色带直方图",
                        "xlabel": "适宜性指数",
                        "ylabel": "像元数",
                    },
                    "violin": {
                        **plots["violin"],
                        "title": "冠层高度核密度",
                        "xlabel": "分区",
                        "ylabel": "高度 (m)",
                    },
                },
            },
        },
        {
            "stem": "p75_120mm_bottom_en",
            "width": 120,
            "lang": "en",
            "title": "Forest Dynamics and Regression Analysis",
            "classes": CLASSES,
            "board": {
                "placement": "bottom",
                "lang": "en",
                "modules": ["scatter", "time", "error"],
                "plots": {
                    "scatter": plots["scatter"],
                    "time": plots["time"],
                    "error": plots["error"],
                },
            },
        },
        {
            "stem": "p75_180mm_right_en",
            "width": 180,
            "lang": "en",
            "title": "Land-Cover Composition, Palette Histogram and Biomass Fit",
            "classes": CLASSES,
            "board": {
                "placement": "right",
                "lang": "en",
                "modules": ["summary", "bars", "histogram", "scatter"],
                "plots": {
                    "histogram": plots["histogram"],
                    "scatter": plots["scatter"],
                },
            },
        },
        {
            "stem": "p75_180mm_bottom_grid_en",
            "width": 180,
            "lang": "en",
            "title": "Multi-Panel Statistical Synthesis (2x2 Board)",
            "classes": CLASSES,
            "board": {
                "placement": "bottom",
                "lang": "en",
                "modules": ["box", "violin", "error", "time"],
                "plots": {
                    "box": plots["box"],
                    "violin": plots["violin"],
                    "error": plots["error"],
                    "time": plots["time"],
                },
            },
        },
    ]

    owns_worker = worker is None
    if worker is None:
        worker = HeadlessWorkerBackend(install, timeout=300, startup_timeout=300)
    results: dict[str, dict] = {}
    try:
        server = create_server(backend_factory=lambda: worker)
        tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
        for case in cases:
            stem = case["stem"]
            project = dest / f"{stem}.qgz"
            res = tools["create_map_layout"](
                project_path=str(project),
                preset="auto",
                title=case["title"],
                layers=[
                    {
                        "path": str(raster.resolve()),
                        "name": "土地覆被" if case["lang"] == "zh" else "Land cover",
                        "style": {"renderer": "paletted", "classes": case["classes"]},
                    }
                ],
                lang=case["lang"],
                legend_title="类别" if case["lang"] == "zh" else "Class",
                quality_loop={
                    "mode": "fast",
                    "print_width_mm": case["width"],
                    "dpi": dpi,
                    "paper_style": True,
                },
                map_statistics={
                    "layer": 0,
                    "values": [3, 4],
                    "label": "林地" if case["lang"] == "zh" else "Forest",
                    "charts": ["board"],
                    "board": case["board"],
                    "lang": case["lang"],
                },
            )
            assert res["ok"], (stem, res)
            assert project.exists() and project.stat().st_size > 1000
            qpt_path = res.get("layout", {}).get("template_path") or res.get(
                "template_path"
            )
            if qpt_path:
                assert Path(qpt_path).exists()
            with ZipFile(project) as zf:
                qgs_names = [n for n in zf.namelist() if n.endswith(".qgs")]
                assert qgs_names, f"No .qgs inside {project}"

            # Export PDF and PNG alongside the editable .qgz project
            pdf_res = tools["export_map"](
                project_path=res["project_path"],
                output_dir=str(dest),
                filename=stem,
                formats=["png", "pdf"],
                dpi=dpi,
            )
            assert pdf_res["ok"], (stem, pdf_res)
            png_path = dest / f"{stem}.png"
            pdf_path = dest / f"{stem}.pdf"
            assert png_path.exists() and png_path.stat().st_size > 5000
            assert pdf_path.exists() and pdf_path.stat().st_size > 5000

            with Image.open(png_path) as im:
                px_w, px_h = im.size
                arr = np.asarray(im.convert("RGB"))
                # Verify image is not blank white
                assert float(np.mean(arr < 245)) > 0.05

            pdf_info = inspect_pdf(pdf_path)
            assert pdf_info.get("fonts"), (stem, pdf_info)
            assert not pdf_info["missing_fonts"], (stem, pdf_info)
            assert not pdf_info["zero_width_strokes"], (stem, pdf_info)
            assert not pdf_info["thin_strokes"], (stem, pdf_info)
            assert pdf_info["vector_paths"] > 0, (stem, pdf_info)
            page_w_mm = res["layout"]["page"]["width_mm"]
            assert abs(page_w_mm - case["width"]) <= 1.5, (stem, res["layout"]["page"])

            stats = res["layout"]["map_statistics"]
            assert "area_warning" not in stats
            results[stem] = {
                "width_mm": case["width"],
                "page": res["layout"]["page"],
                "png": str(png_path),
                "pdf": str(pdf_path),
                "qgz": str(project),
                "qpt": str(qpt_path) if qpt_path else None,
                "png_px": [px_w, px_h],
                "pdf_info": pdf_info,
                "sections": stats["sections"],
            }
    finally:
        if owns_worker:
            worker.close()
    (dest / "acceptance_summary.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return results


@pytest.fixture(scope="module")
def qgis_install():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def headless_worker(qgis_install):
    worker = HeadlessWorkerBackend(qgis_install, timeout=300, startup_timeout=300)
    yield worker
    worker.close()


def test_p75_real_qgis_render_89_120_180(qgis_install, headless_worker, tmp_path):
    results = run_acceptance_suite(
        tmp_path / "p75_render", qgis_install, headless_worker, dpi=120
    )
    assert set(results) == {
        "p75_89mm_bottom_zh",
        "p75_120mm_bottom_en",
        "p75_180mm_right_en",
        "p75_180mm_bottom_grid_en",
    }

    # Verify scatter regression statistics propagated into layout metadata
    s120 = {s["module"]: s for s in results["p75_120mm_bottom_en"]["sections"]}
    assert s120["scatter"]["plot"]["regression"] == "linear"
    assert s120["scatter"]["plot"]["r_squared"] > 0.99
    assert s120["scatter"]["plot"]["slope"] > 150.0

    # Verify violin KDE and degenerate metadata propagated
    s89 = {s["module"]: s for s in results["p75_89mm_bottom_zh"]["sections"]}
    violins = s89["violin"]["plot"]["violins"]
    assert violins["Core"]["bandwidth_method"] == "silverman"
    assert violins["Edge"]["bandwidth_method"] == "silverman_std_fallback"
    assert violins["NaN"]["dropped_nonfinite"] == 2
    assert violins["One"]["degenerate_reason"] == "insufficient_samples"
    assert violins["Flat"]["degenerate_reason"] == "constant"
    assert s89["histogram"]["plot"]["colors"] == [c["color"] for c in CLASSES]


if __name__ == "__main__":
    out_dir = Path("output_demo/p75/plots_neon").resolve()
    summary = run_acceptance_suite(out_dir, dpi=200)
    for stem, info in summary.items():
        print(
            f"{stem}: page={info['page']} png={info['png_px']} "
            f"vectors={info['pdf_info']['vector_paths']} "
            f"fonts={len(info['pdf_info']['fonts'])} "
            f"min_stroke_mm={info['pdf_info']['minimum_stroke_mm']}"
        )
