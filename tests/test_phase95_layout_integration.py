"""Focused end-to-end integration acceptance: Phase 9.5 measured reference ->
paper.plan -> Phase 9.0 QGIS render."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw
import pytest

from gismap_mcp import paper, preferences, reference_style
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis


def _make_reference_plate(path: Path) -> Path:
    """Create a deterministic 2x2 plate with embedded 300 DPI, title, frames,
    and bottom-left legend."""
    width, height, dpi = 1200, 1600, 300
    image = Image.new("RGB", (width, height), "white")
    pen = ImageDraw.Draw(image)
    # Title text bar (~60 px tall at 300 DPI -> ~14.4..14.9 pt, clearly distinct
    # from default
    # 11.5 pt).
    pen.rectangle((120, 40, 620, 100), fill="black")
    left, right, top, bottom, gap = 80, 80, 160, 230, 40
    pane_w = (width - left - right - gap) // 2
    pane_h = (height - top - bottom - gap) // 2
    for row in range(2):
        for col in range(2):
            x0 = left + col * (pane_w + gap)
            y0 = top + row * (pane_h + gap)
            pen.rectangle((x0, y0, x0 + pane_w, y0 + pane_h), outline="black", width=5)
            pen.rectangle(
                (x0 + 8, y0 + 8, x0 + pane_w - 8, y0 + pane_h - 8), fill="#eef5f8"
            )
            pen.ellipse(
                (x0 + 60, y0 + 60, x0 + pane_w - 60, y0 + pane_h - 60), fill="#2c7fb8"
            )
    # Bordered light-interior bottom-left legend box with 3 text rows.
    pen.rectangle(
        (90, height - bottom + 10, 470, height - 30), outline="black", width=3
    )
    for idx in range(3):
        gy = height - bottom + 25 + idx * 30
        pen.rectangle((110, gy, 300, gy + 20), fill="black")
    image.save(path, dpi=(dpi, dpi))
    return path


def _make_synthetic_rasters(installation, out_dir: Path) -> list[Path]:
    """Generate 4 small local GeoTIFF scenario rasters in EPSG:32649."""
    paths = [out_dir / f"scenario_{i}.tif" for i in range(4)]
    script = """
import sys
import numpy as np
from osgeo import gdal, osr

crs = osr.SpatialReference()
crs.ImportFromEPSG(32649)
wkt = crs.ExportToWkt()
y, x = np.indices((40, 60), dtype=np.float32)
base = (x / 59.0) * 0.65 + (y / 39.0) * 0.35
for idx, target in enumerate(sys.argv[1:]):
    ds = gdal.GetDriverByName("GTiff").Create(target, 60, 40, 1, gdal.GDT_Float32)
    ds.SetProjection(wkt)
    ds.SetGeoTransform((500000.0, 1000.0, 0.0, 3040000.0, 0.0, -1000.0))
    arr = np.clip(base * (0.85 + 0.05 * idx), 0.0, 1.0).astype(np.float32)
    ds.GetRasterBand(1).WriteArray(arr)
    ds = None
"""
    subprocess.run(
        [str(installation.python_executable), "-c", script, *(str(p) for p in paths)],
        env=installation.build_env(),
        check=True,
        timeout=60,
    )
    return paths


@pytest.mark.integration
def test_phase95_measured_reference_through_paper_plan_into_phase90_qgis_render(
    tmp_path, monkeypatch
):
    """Render measured references, checking locks and final QGIS diagnostics."""
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")

    # Isolate preference DB so we never touch user files.
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "user_presets"))

    # 1. Offline Phase 9.5 measurement from synthetic reference plate.
    plate_path = _make_reference_plate(tmp_path / "ref_plate.png")
    profile = reference_style.learn([str(plate_path)])
    measured_ref = reference_style.reference_layout(profile)
    measured_typo = reference_style.typography_design(profile)
    measured_grid, grid_conf, _ = reference_style.grid_evidence(profile)

    assert measured_grid == [2, 2] and grid_conf >= 0.5
    assert "frame_mm" in measured_ref and 0.14 <= measured_ref["frame_mm"] <= 0.26
    assert "gap_mm" in measured_ref and 2.0 <= measured_ref["gap_mm"] <= 4.0
    assert "title_pt" in measured_typo and measured_typo["title_pt"] >= 13.0
    assert "legend_pt" in measured_typo and 6.0 <= measured_typo["legend_pt"] <= 10.0

    # 2. Local synthetic GIS inputs (4 comparable scenario rasters + boundary GeoJSON).
    rasters = _make_synthetic_rasters(installation, tmp_path)
    boundary = tmp_path / "boundary.geojson"
    boundary.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32649"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Basin"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [500000, 3000000],
                                    [560000, 3000000],
                                    [560000, 3040000],
                                    [500000, 3040000],
                                    [500000, 3000000],
                                ]
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def _build_layers(*, explicit_palette: str | None = None):
        specs = [
            {
                "role": "base",
                "path": str(boundary),
                "name": "Basin",
                "legend": False,
                "style": {
                    "renderer": "single",
                    "color": "transparent",
                    "stroke_color": "#2c3e50",
                    "stroke_width": 0.35,
                },
            }
        ]
        for idx, raster in enumerate(rasters):
            style = {"renderer": "pseudocolor", "min_value": 0.0, "max_value": 1.0}
            if explicit_palette is not None:
                style["palette"] = explicit_palette
            specs.append({
                "role": "scenario",
                "caption": f"S{idx + 1}",
                "name": "Index",
                "path": str(raster),
                "style": style,
            })
        return specs

    # 3. Case A: paper.plan with measured profile (no user overrides) -> measured
    # preferences
    # survive.
    plan_args_a = {
        "layers": _build_layers(),
        "project_path": str(tmp_path / "paper_a.qgz"),
        "lang": "en",
        "quality_loop": {
            "mode": "fast",
            "dpi": 120,
            "paper": {
                "request": "Compare 4 scenarios",
                "region": "Demo Basin",
                "metric": "Suitability",
                "figures": ["series"],
                "memory": False,
            },
        },
    }
    job_a = paper.plan(plan_args_a, profile)[0]
    job_a["project_path"] = str(tmp_path / "render_a.qgz")
    assert set(job_a["quality_loop"]) <= {
        "purpose", "dpi", "column", "visual_feedback", "reference_layout",
        "mode", "reuse", "compact", "paper_style", "print_width_mm", "design",
    }
    assert job_a["quality_loop"]["reference_layout"]["grid"] == [2, 2]
    assert (
        job_a["quality_loop"]["reference_layout"]["frame_mm"]
        == measured_ref["frame_mm"]
    )
    assert job_a["quality_loop"]["reference_layout"]["gap_mm"] == measured_ref["gap_mm"]
    assert job_a["quality_loop"]["design"]["title_pt"] == measured_typo["title_pt"]
    assert job_a["quality_loop"]["design"]["legend_pt"] == measured_typo["legend_pt"]

    # 4. Case B: conflicting explicit user lock (pinned title_pt=10.5 + explicit
    # palette="viridis").
    preferences.change("series", "set", {"title_pt": 10.5})
    plan_args_b = {
        "layers": _build_layers(explicit_palette="viridis"),
        "project_path": str(tmp_path / "paper_b.qgz"),
        "lang": "en",
        "quality_loop": {
            "mode": "fast",
            "dpi": 120,
            "paper": {
                "request": "Compare 4 scenarios",
                "region": "Demo Basin",
                "metric": "Suitability",
                "figures": ["series"],
                "memory": True,
            },
        },
    }
    job_b = paper.plan(plan_args_b, profile)[0]
    job_b["project_path"] = str(tmp_path / "render_b.qgz")
    assert job_b["quality_loop"]["design"]["title_pt"] == 10.5
    assert job_b["quality_loop"]["design"]["legend_pt"] == measured_typo["legend_pt"]
    assert (
        job_b["quality_loop"]["reference_layout"]["frame_mm"]
        == measured_ref["frame_mm"]
    )
    assert all(
        layer["style"]["palette"] == "viridis"
        for layer in job_b["layers"]
        if layer["style"].get("renderer") == "pseudocolor"
    )

    # 5. Execute both planned jobs in real headless QGIS (Phase 9.0 + Phase 8.5
    # pipeline).
    backend = HeadlessWorkerBackend(installation, timeout=300, startup_timeout=300)
    try:
        res_a = backend.execute("create_map_layout", job_a)
        res_b = backend.execute("create_map_layout", job_b)
        stray = backend.stray_stdout()
    finally:
        backend.close()

    # --- Verify Case A: measured preferences survived end-to-end ---
    assert res_a["ok"] is True, res_a
    assert res_a["quality_loop"]["preview_count"] == 0
    assert res_a["export"]["ok"] is True and res_a["export"]["layout_ok"] is True
    lr_a = res_a["export"]["layout_review"]
    assert lr_a["available"] is True
    assert lr_a["collision_count"] == 0
    assert lr_a["overflow"] == []
    assert lr_a["score"] == 100.0

    # Measured 2x2 grid survived into rendered map panels (2 rows x 2 columns).
    maps_a = res_a["layout"]["maps"]
    assert len(maps_a) == 4
    xs_a = {round(m["rect_mm"]["x_mm"], 1) for m in maps_a}
    ys_a = {round(m["rect_mm"]["y_mm"], 1) for m in maps_a}
    assert len(xs_a) == 2 and len(ys_a) == 2

    # Measured frame_mm and title_pt survived into real rendered QGIS items.
    assert res_a["layout"]["paper_style"]["frame_mm"] == [measured_ref["frame_mm"]]
    assert res_a["layout"]["typography"]["title_pt"] == pytest.approx(
        measured_typo["title_pt"], abs=0.05
    )
    assert res_a["layout"]["paper_style"]["title_pt"] == pytest.approx(
        measured_typo["title_pt"], abs=0.05
    )
    al_a = res_a["layout"]["adaptive_layout"]
    assert set(al_a["locked_options"]) >= {
        "grid",
        "map_gap_mm",
        "frame_mm",
        "title_pt",
        "legend_pt",
    }
    assert al_a["map_occupancy"] > 0.30 and al_a["frame_occupancy"] > 0.45

    # --- Verify Case B: explicit user lock won over conflicting measured preference ---
    assert res_b["ok"] is True, res_b
    assert res_b["quality_loop"]["preview_count"] == 0
    assert res_b["export"]["ok"] is True and res_b["export"]["layout_ok"] is True
    lr_b = res_b["export"]["layout_review"]
    assert lr_b["available"] is True
    assert lr_b["collision_count"] == 0
    assert lr_b["overflow"] == []
    assert lr_b["score"] == 100.0

    # Explicit user lock (title_pt=10.5) beat measured ~14.93 pt in final QGIS
    # typography!
    assert res_b["layout"]["typography"]["title_pt"] == pytest.approx(10.5, abs=0.05)
    assert res_b["layout"]["paper_style"]["title_pt"] == pytest.approx(10.5, abs=0.05)
    # Non-conflicting measured frame_mm still survived!
    assert res_b["layout"]["paper_style"]["frame_mm"] == [measured_ref["frame_mm"]]
    # Explicit user palette="viridis" survived on scenario layers!
    scenario_reports_b = [
        layer for layer in res_b["layers"] if layer["layer_type"] == "raster"
    ]
    assert len(scenario_reports_b) == 4
    assert all(
        layer["style"].get("palette") == "viridis" for layer in scenario_reports_b
    )
    assert stray == []
