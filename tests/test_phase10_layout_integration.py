"""Phase 10.0 real headless QGIS integration tests for scientific multi-panel +
chart layouts."""

from __future__ import annotations

from pathlib import Path

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

pytestmark = pytest.mark.integration

_UTM49N_PRJ = (
    'PROJCS["WGS_1984_UTM_Zone_49N",GEOGCS["GCS_WGS_1984",'
    'DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
    'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000],'
    'PARAMETER["False_Northing",0],PARAMETER["Central_Meridian",111],'
    'PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0],UNIT["Meter",1]]'
)


@pytest.fixture(scope="module")
def qgis_backend():
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(f"Local QGIS not available: {exc}")
    backend = HeadlessWorkerBackend(installation, timeout=300, startup_timeout=300)
    yield backend
    backend.close()


def _write_paletted_asc(
    path: Path,
    grid_rows: list[list[int]],
    *,
    xll: float = 500000.0,
    yll: float = 3000000.0,
) -> str:
    nrows = len(grid_rows)
    ncols = len(grid_rows[0])
    body = "\n".join(" ".join(str(v) for v in row) for row in grid_rows)
    path.write_text(
        f"ncols {ncols}\nnrows {nrows}\nxllcorner {xll}\nyllcorner {yll}\n"
        f"cellsize 500\nNODATA_value 255\n{body}\n",
        encoding="ascii",
    )
    path.with_suffix(".prj").write_text(_UTM49N_PRJ, encoding="ascii")
    return str(path)


def _write_continuous_asc(path: Path, offset: float = 0.0) -> str:
    rows = [
        " ".join(f"{10.0 + offset + x * 4.0 + y * 2.5:.1f}" for x in range(12))
        for y in range(10)
    ]
    path.write_text(
        "ncols 12\nnrows 10\nxllcorner 500000\nyllcorner 3000000\n"
        "cellsize 500\nNODATA_value -9999\n" + "\n".join(rows) + "\n",
        encoding="ascii",
    )
    path.with_suffix(".prj").write_text(_UTM49N_PRJ, encoding="ascii")
    return str(path)


_LAND_STYLE = {
    "renderer": "paletted",
    "classes": [
        {"value": 0, "label": "Water", "color": "#2b7bba"},
        {"value": 1, "label": "Forest", "color": "#3d9970"},
        {"value": 2, "label": "Urban", "color": "#d95f02"},
    ],
}


def _make_two_period_rasters(tmp_path: Path) -> tuple[str, str]:
    grid_2020 = [
        [0, 0, 1, 1, 1, 1, 1, 1],
        [0, 1, 1, 1, 1, 1, 2, 1],
        [1, 1, 1, 2, 2, 1, 1, 1],
        [1, 1, 2, 2, 1, 1, 1, 0],
        [1, 1, 1, 1, 1, 0, 0, 255],
    ]
    grid_2025 = [
        [0, 0, 1, 1, 1, 2, 2, 1],
        [0, 1, 1, 2, 2, 2, 2, 1],
        [1, 1, 2, 2, 2, 2, 1, 1],
        [1, 2, 2, 2, 2, 1, 1, 0],
        [1, 1, 1, 2, 1, 0, 0, 255],
    ]
    return (
        _write_paletted_asc(tmp_path / "lc_2020.asc", grid_2020),
        _write_paletted_asc(tmp_path / "lc_2025.asc", grid_2025),
    )


def test_double_column_multipanel_maps_plus_bottom_board(qgis_backend, tmp_path):
    r2020, r2025 = _make_two_period_rasters(tmp_path)
    out = tmp_path / "double_bottom.qgz"
    res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {"path": r2020, "name": "Land Cover 2020", "style": _LAND_STYLE},
                {"path": r2025, "name": "Land Cover 2025", "style": _LAND_STYLE},
            ],
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) 2020", "(b) 2025"],
            "title": "Land Cover Change and Urban Expansion (2020–2025)",
            "project_path": str(out),
            "lang": "en",
            "map_statistics": {
                "layer": 0,
                "values": [2],
                "label": "Urban",
                "charts": ["board"],
                "board": {
                    "placement": "bottom",
                    "modules": ["bars", "histogram"],
                    "lang": "en",
                    "plots": {
                        "histogram": {
                            "title": "Urban Patch Size Distribution",
                            "xlabel": "Patch area (ha)",
                            "ylabel": "Count",
                            "edges": [0, 25, 50, 75, 100],
                            "counts": [4, 7, 5, 2],
                            "colors": ["#fee8c8", "#fdbb84", "#e34a33", "#b30000"],
                        }
                    },
                },
            },
            "quality_loop": {
                "mode": "fast",
                "dpi": 150,
                "print_width_mm": 180,
                "paper_style": True,
            },
        },
    )
    assert res["ok"] is True, res
    assert Path(res["project_path"]).is_file()
    assert res["export"]["ok"] is True and res["export"]["layout_ok"] is True
    assert res["layout"]["all_items_within_page"] is True
    assert res["layout"]["page"]["width_mm"] == pytest.approx(180.0, abs=0.5)

    # Aligned 2-panel maps sharing extent and deduplicated shared legend
    maps = res["layout"]["maps"]
    assert len(maps) == 2
    assert maps[0]["extent"] == maps[1]["extent"]
    assert abs(maps[0]["rect_mm"]["y_mm"] - maps[1]["rect_mm"]["y_mm"]) < 0.2
    assert abs(maps[0]["rect_mm"]["height_mm"] - maps[1]["rect_mm"]["height_mm"]) < 0.2
    assert len(res["layout"]["legend"]["layers"]) == 1
    assert res["layout"]["legend"]["shared"] is True
    assert res["layout"]["panel_consistency"]["compatible"] is True

    # Continuous panel lettering (a), (b) -> (c), (d) and accurate statistical
    # attribution
    stats = res["layout"]["map_statistics"]
    assert [s["panel"] for s in stats["sections"]] == ["(c)", "(d)"]
    assert stats["scope"] == "single_panel"
    assert stats["attributed_panel_index"] == 0
    assert stats["attributed_panel"] == "(a) 2020"
    assert stats["attributed_layer"] == "Land Cover 2020"
    assert stats["sections"][0]["attributed_panel"] == "(a) 2020"
    assert len(stats["panel_summaries"]) == 2
    assert (
        stats["panel_summaries"][1]["selected_percent"]
        > stats["panel_summaries"][0]["selected_percent"]
    )

    # Phase 8.5 automatic layout review passes cleanly with zero overlap/overflow
    lr = res["export"]["layout_review"]
    assert lr["available"] is True
    assert lr["collision_count"] == 0, lr
    assert lr["overflow"] == [], lr
    assert lr["score"] == 100.0
    assert qgis_backend.stray_stdout() == []


def test_double_column_multipanel_maps_plus_right_board(qgis_backend, tmp_path):
    r2020, r2025 = _make_two_period_rasters(tmp_path)
    out = tmp_path / "double_right.qgz"
    res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {"path": r2020, "name": "Land Cover 2020", "style": _LAND_STYLE},
                {"path": r2025, "name": "Land Cover 2025", "style": _LAND_STYLE},
            ],
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) 2020", "(b) 2025"],
            "title": "Two-Period Land Cover with Side Analysis Rail",
            "project_path": str(out),
            "lang": "en",
            "map_statistics": {
                "layer": 1,
                "values": [2],
                "label": "Urban",
                "charts": ["board"],
                "board": {
                    "placement": "right",
                    "modules": ["bars", "summary"],
                    "lang": "en",
                },
            },
            "quality_loop": {
                "mode": "fast",
                "dpi": 150,
                "print_width_mm": 182,
                "paper_style": True,
            },
        },
    )
    assert res["ok"] is True, res
    assert res["export"]["ok"] is True and res["export"]["layout_ok"] is True
    assert res["layout"]["all_items_within_page"] is True
    assert res["layout"]["page"]["width_mm"] == pytest.approx(182.0, abs=0.5)
    assert len(res["layout"]["legend"]["layers"]) == 1

    # Attributed to panel (b) because layer=1
    stats = res["layout"]["map_statistics"]
    assert stats["attributed_panel_index"] == 1
    assert stats["attributed_panel"] == "(b) 2025"
    assert [s["panel"] for s in stats["sections"]] == ["(c)", "(d)"]

    # Board sits strictly to the right of maps; no collisions or overflow
    max_map_right = max(
        m["rect_mm"]["x_mm"] + m["rect_mm"]["width_mm"] for m in res["layout"]["maps"]
    )
    assert all(s["x_mm"] > max_map_right for s in stats["sections"])
    lr = res["export"]["layout_review"]
    assert lr["available"] is True
    assert lr["collision_count"] == 0, lr
    assert lr["overflow"] == [], lr
    assert lr["score"] == 100.0


def test_single_column_narrow_multipanel_plus_board(qgis_backend, tmp_path):
    r2020, r2025 = _make_two_period_rasters(tmp_path)
    out = tmp_path / "single_col_89mm.qgz"
    res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {"path": r2020, "name": "土地覆被 2020", "style": _LAND_STYLE},
                {"path": r2025, "name": "土地覆被 2025", "style": _LAND_STYLE},
            ],
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) 2020年", "(b) 2025年"],
            "title": "单栏双时期土地覆被变化与统计分析",
            "project_path": str(out),
            "lang": "zh",
            "map_statistics": {
                "layer": 0,
                "values": [2],
                "label": "建设用地",
                "charts": ["board"],
                "board": {
                    "placement": "bottom",
                    "modules": ["bars", "scatter"],
                    "lang": "zh",
                    "plots": {
                        "scatter": {
                            "title": "坡度与建设用地密度关系",
                            "xlabel": "坡度 (°)",
                            "ylabel": "密度 (%)",
                            "x": [2, 5, 8, 12, 16, 20],
                            "y": [42, 35, 28, 19, 11, 6],
                            "regression": "linear",
                        }
                    },
                },
            },
            "quality_loop": {
                "mode": "fast",
                "column": "single",
                "dpi": 150,
                "paper_style": True,
            },
        },
    )
    assert res["ok"] is True, res
    assert res["export"]["ok"] is True and res["export"]["layout_ok"] is True
    assert res["layout"]["all_items_within_page"] is True
    assert res["layout"]["page"]["width_mm"] == pytest.approx(89.0, abs=0.5)

    # Stacked vertically (2x1) so each panel stays readable at 89 mm width
    maps = res["layout"]["maps"]
    assert len(maps) == 2
    assert abs(maps[0]["rect_mm"]["x_mm"] - maps[1]["rect_mm"]["x_mm"]) < 0.2
    assert (
        maps[1]["rect_mm"]["y_mm"]
        > maps[0]["rect_mm"]["y_mm"] + maps[0]["rect_mm"]["height_mm"]
    )
    assert maps[0]["rect_mm"]["width_mm"] >= 65.0
    assert len(res["layout"]["legend"]["layers"]) == 1

    # Continuous panel letters (a), (b) -> (c), (d) and clean review85 score
    stats = res["layout"]["map_statistics"]
    assert [s["panel"] for s in stats["sections"]] == ["(c)", "(d)"]
    assert stats["sections"][1]["plot"]["r_squared"] > 0.95
    lr = res["export"]["layout_review"]
    assert lr["available"] is True
    assert lr["collision_count"] == 0, lr
    assert lr["overflow"] == [], lr
    assert lr["score"] == 100.0


def test_four_panel_reference_grid_locks_and_bars_row(qgis_backend, tmp_path):
    r0, r1 = _make_two_period_rasters(tmp_path)
    out = tmp_path / "quad_bars.qgz"
    res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {"path": r0, "name": "Land Cover S1", "style": _LAND_STYLE},
                {"path": r1, "name": "Land Cover S2", "style": _LAND_STYLE},
                {"path": r0, "name": "Land Cover S3", "style": _LAND_STYLE},
                {"path": r1, "name": "Land Cover S4", "style": _LAND_STYLE},
            ],
            "panel_layers": [[0], [1], [2], [3]],
            "panel_labels": ["(a) S1", "(b) S2", "(c) S3", "(d) S4"],
            "title": "Four-Scenario Comparison with Class Share Summary",
            "project_path": str(out),
            "lang": "en",
            "map_statistics": {
                "layer": 0,
                "values": [2],
                "label": "Urban",
                "charts": ["bars"],
            },
            "quality_loop": {
                "purpose": "series",
                "mode": "fast",
                "dpi": 150,
                "print_width_mm": 182,
                "reference_layout": {"grid": [2, 2], "gap_mm": 2.5, "frame_mm": 0.22},
                "design": {"title_pt": 11.5, "panel_pt": 8.5},
            },
        },
    )
    assert res["ok"] is True, res
    assert res["export"]["ok"] is True and res["export"]["layout_ok"] is True
    assert res["layout"]["all_items_within_page"] is True
    maps = res["layout"]["maps"]
    assert len(maps) == 4
    assert len({round(m["rect_mm"]["x_mm"], 1) for m in maps}) == 2
    assert len({round(m["rect_mm"]["y_mm"], 1) for m in maps}) == 2
    assert res["layout"]["typography"]["title_pt"] == pytest.approx(11.5, abs=0.05)
    assert res["layout"]["panel_pt"] == pytest.approx(8.5, abs=0.05)
    assert len(res["layout"]["legend"]["layers"]) == 1
    assert res["layout"]["map_statistics"]["attributed_panel"] == "(a) S1"
    lr = res["export"]["layout_review"]
    assert lr["available"] is True
    assert lr["collision_count"] == 0, lr
    assert lr["overflow"] == [], lr
    assert lr["score"] == 100.0


def test_shared_legend_conflict_checks_in_real_qgis(qgis_backend, tmp_path):
    r_a = _write_continuous_asc(tmp_path / "var_a.asc", offset=0.0)
    r_b = _write_continuous_asc(tmp_path / "var_b.asc", offset=5.0)
    same_style = {
        "renderer": "pseudocolor",
        "palette": "crameri_batlow",
        "min_value": 0,
        "max_value": 100,
    }

    # 1. Explicit unit conflict rejected even when min/max and palette match
    with pytest.raises(Exception, match="conflicting units|unit"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {"path": r_a, "name": "Temperature (°C)", "style": same_style},
                    {"path": r_b, "name": "Precipitation (mm)", "style": same_style},
                ],
                "panel_layers": [[0], [1]],
                "preset": "journal_series_2",
                "project_path": str(tmp_path / "unit_conflict.qgz"),
            },
        )

    # 2. Uncertain unit (declared on panel 0, omitted on panel 1) rejected
    with pytest.raises(Exception, match="unit"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {"path": r_a, "name": "Temperature 2020 (°C)", "style": same_style},
                    {"path": r_b, "name": "Temperature 2025", "style": same_style},
                ],
                "panel_layers": [[0], [1]],
                "preset": "journal_series_2",
                "project_path": str(tmp_path / "uncertain_unit.qgz"),
            },
        )

    # 3. Unrelated variables without units rejected
    with pytest.raises(Exception, match="unrelated variables"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {"path": r_a, "name": "Elevation", "style": same_style},
                    {"path": r_b, "name": "Population", "style": same_style},
                ],
                "panel_layers": [[0], [1]],
                "preset": "journal_series_2",
                "project_path": str(tmp_path / "var_conflict.qgz"),
            },
        )

    # 4. Range mismatch still rejected with preserved error wording
    with pytest.raises(Exception, match="matching raster"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {"path": r_a, "name": "Suitability 2020 (%)", "style": same_style},
                    {
                        "path": r_b,
                        "name": "Suitability 2025 (%)",
                        "style": {**same_style, "max_value": 80},
                    },
                ],
                "panel_layers": [[0], [1]],
                "preset": "journal_series_2",
                "project_path": str(tmp_path / "range_conflict.qgz"),
            },
        )


def test_misleading_multipanel_statistics_rejected_in_real_qgis(qgis_backend, tmp_path):
    r0, _ = _make_two_period_rasters(tmp_path)

    # 1. Shared layer across panels with differing extents -> rejected
    with pytest.raises(Exception, match="differing extents or CRS"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [{"path": r0, "name": "Land Cover", "style": _LAND_STYLE}],
                "panel_layers": [[0], [0]],
                "panel_extents": [
                    [500000, 3000000, 502000, 3001500],
                    [502000, 3001000, 504000, 3002500],
                ],
                "preset": "compare_2x1",
                "project_path": str(tmp_path / "diff_extents_stats.qgz"),
                "map_statistics": {"layer": 0, "values": [2], "charts": ["bars"]},
            },
        )

    # 2. Single-map-only donut/marginals rejected on multi-panel layout
    with pytest.raises(Exception, match="donut|marginals"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [{"path": r0, "name": "Land Cover", "style": _LAND_STYLE}],
                "panel_layers": [[0], [0]],
                "preset": "journal_series_2",
                "project_path": str(tmp_path / "bad_chart_kind.qgz"),
                "map_statistics": {"layer": 0, "values": [2], "charts": ["donut"]},
            },
        )

    # 3. Narrow 89 mm page with right-side board rejected cleanly
    with pytest.raises(Exception, match="Print width too small"):
        qgis_backend.execute(
            "create_map_layout",
            {
                "layers": [{"path": r0, "name": "Land Cover", "style": _LAND_STYLE}],
                "panel_layers": [[0], [0]],
                "project_path": str(tmp_path / "narrow_right_board.qgz"),
                "map_statistics": {
                    "layer": 0,
                    "values": [2],
                    "charts": ["board"],
                    "board": {"placement": "right", "modules": ["bars"]},
                },
                "quality_loop": {"mode": "fast", "column": "single", "dpi": 150},
            },
        )
