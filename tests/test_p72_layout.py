"""Unit tests for Phase 7.2 publication layout geometry, graticule, legends and
typography."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from gismap_mcp.qgis_worker.layout import _legend_opening
from gismap_mcp.qgis_worker.layout_furniture import (
    _grid_annotation_sides,
    annotation_precision,
    choose_grid_intervals,
)
from gismap_mcp.qgis_worker.layout_geometry import (
    auto_legend_columns,
    choose_auto_layout_shape,
    fit_auto_cell_height,
    responsive_typography,
)
from gismap_mcp.qgis_worker.multiscale import detail_grid
from gismap_mcp.utils.presets import LayoutPreset


def _preset(
    width_mm: float,
    height_mm: float,
    *,
    rows: int = 1,
    columns: int = 1,
    automatic: bool = True,
) -> LayoutPreset:
    cells = tuple(
        {"name": f"map_{i + 1}", "row": i // columns, "col": i % columns}
        for i in range(rows * columns)
    )
    return LayoutPreset(
        name="p72_test",
        label="P7.2 test",
        category="test",
        page={"width_mm": width_mm, "height_mm": height_mm, "orientation": "portrait"},
        margins_mm={"top": 4.0, "right": 4.0, "bottom": 4.0, "left": 4.0},
        dpi=300,
        columns=columns,
        rows=rows,
        map_gap_mm=3.0,
        map_cells=cells,
        title={"visible": True, "height_mm": 8.0},
        subtitle={"visible": False},
        footer={"visible": False},
        legend={
            "visible": True,
            "position": "bottom",
            "width_mm": 30.0,
            "min_height_mm": 18.0,
        },
        grid={"visible": True, "annotations": True},
        scale_bar={"visible": True},
        north_arrow={"visible": True},
        fonts={"title_pt": 11.0, "legend_pt": 7.5},
        map={"automatic": automatic},
    )


def test_auto_layout_handles_elongated_areas_and_respects_overrides():
    # Wide corridor 2-panel comparison stacks vertically
    wide_compare = choose_auto_layout_shape(3.2, 180.0, 2)
    assert wide_compare["stack_vertical"] is True

    # Explicit grid disables automatic vertical stacking
    explicit_grid = choose_auto_layout_shape(3.2, 180.0, 2, explicit_grid=True)
    assert explicit_grid["stack_vertical"] is False

    # Tall corridor on 120mm/180mm without board uses right-side legend
    tall_120 = choose_auto_layout_shape(0.32, 120.0, 1)
    assert tall_120["legend_position"] == "right"
    assert 28.0 <= tall_120["legend_width_mm"] <= 42.0

    # Explicit legend position or analysis board preserves caller choice
    tall_explicit = choose_auto_layout_shape(
        0.32, 180.0, 1, explicit_legend_pos="bottom-left"
    )
    assert tall_explicit["legend_position"] == "bottom-left"
    tall_board = choose_auto_layout_shape(0.32, 180.0, 1, has_board=True)
    assert tall_board["legend_position"] is None


def test_fit_auto_cell_height_reduces_whitespace_for_wide_corridors():
    # Wide 3.3:1 corridor on 89 mm and 120 mm should not be forced to 70 mm tall
    h_89 = fit_auto_cell_height(73.8, 3.3, 89.0, map_count=1)
    h_120 = fit_auto_cell_height(104.0, 3.3, 120.0, map_count=1)
    assert 34.0 <= h_89 < 42.0
    assert 34.0 <= h_120 < 42.0

    # Tall study area with board on 89 mm stays capped for balance
    h_board = fit_auto_cell_height(73.8, 0.5, 89.0, map_count=1, has_board=True)
    assert h_board <= 89.0 * 1.05 + 0.01


def test_auto_legend_columns_balances_horizontal_strips_and_respects_explicit():
    assert auto_legend_columns(6, 172.0, 14.0, position="bottom") == 3
    assert auto_legend_columns(4, 81.0, 12.0, position="bottom") == 2
    assert auto_legend_columns(6, 36.0, 14.0, position="right") == 1
    assert (
        auto_legend_columns(6, 172.0, 14.0, position="bottom", explicit_columns=1) == 1
    )
    assert (
        auto_legend_columns(6, 172.0, 14.0, position="bottom", explicit_columns=4) == 4
    )


def test_choose_grid_intervals_adapts_density_and_elongated_axes():
    # Wide corridor: 3.3 deg E-W x 0.9 deg N-S
    ix, iy = choose_grid_intervals(3.3, 0.9, frame_width_mm=164.0, frame_height_mm=50.0)
    assert ix >= iy
    assert 2 <= 3.3 / ix <= 6.5
    assert 1.5 <= 0.9 / iy <= 6.5

    # Tall corridor: 0.9 deg E-W x 3.2 deg N-S
    tx, ty = choose_grid_intervals(0.9, 3.2, frame_width_mm=90.0, frame_height_mm=180.0)
    assert tx <= ty
    assert 1.5 <= 0.9 / tx <= 6.5
    assert 2 <= 3.2 / ty <= 6.5

    # Explicit intervals are strictly honoured
    assert choose_grid_intervals(3.3, 0.9, 120.0, 80.0, explicit_interval=0.5) == (
        0.5,
        0.5,
    )
    assert choose_grid_intervals(
        3.3, 0.9, 120.0, 80.0, explicit_x=1.0, explicit_y=0.25
    ) == (
        1.0,
        0.25,
    )
    assert annotation_precision(0.25) == 2


def test_responsive_typography_scales_for_89_120_180_and_preserves_explicit():
    t89_zh = responsive_typography(89.0, "zh")
    t120_zh = responsive_typography(120.0, "zh")
    t180_en = responsive_typography(180.0, "en")

    assert t89_zh["title_pt"] < t120_zh["title_pt"] < t180_en["title_pt"]
    assert (
        t89_zh["panel_label_pt"] < t120_zh["panel_label_pt"] < t180_en["panel_label_pt"]
    )
    for table in (t89_zh, t120_zh, t180_en):
        assert all(v >= 6.0 for v in table.values())
        assert table["title_pt"] / table["legend_pt"] >= 1.3

    custom = responsive_typography(
        89.0, "en", explicit_fonts={"title_pt": 13.0, "panel_pt": 10.0}
    )
    assert custom["title_pt"] == 13.0
    assert custom["panel_label_pt"] == 10.0


def test_legend_opening_avoids_protected_region_and_falls_back_to_upper():
    # 120 mm x 90 mm map at 3 px/mm -> 360 cols x 270 rows
    mask = np.zeros((270, 360), dtype=bool)
    # Block the entire lower half (data + point labels)
    mask[130:, :] = True
    opening = _legend_opening(
        mask, width=24.0, height=20.0, side=None, allow_upper=True
    )
    assert opening is not None
    assert opening["anchor"].startswith("top-")
    assert opening["clearance_mm"] >= 2.5

    # When side is explicitly pinned to bottom-left, never jump to upper corners
    mask2 = np.zeros((270, 360), dtype=bool)
    mask2[130:, :] = True
    assert _legend_opening(mask2, width=24.0, height=20.0, side="bottom-left") is None


def test_stacked_2x1_grid_annotation_sides_avoid_gutter_collision():
    stacked = _preset(180.0, 180.0, rows=2, columns=1, automatic=True)
    assert set(_grid_annotation_sides(stacked, 0, 2)) == {"left", "right", "top"}
    assert set(_grid_annotation_sides(stacked, 1, 2)) == {"left", "right", "bottom"}


def test_detail_grid_scales_height_for_120mm_vs_180mm():
    p120 = _preset(120.0, 140.0)
    p180 = _preset(180.0, 140.0)
    g120 = detail_grid(p120, 3)
    g180 = detail_grid(p180, 3)
    assert g120.page["height_mm"] < g180.page["height_mm"]


def test_layout_presets_have_print_safe_frame_strokes():
    presets_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "gismap_mcp"
        / "templates"
        / "layout_presets.json"
    )
    data = json.loads(presets_path.read_text(encoding="utf-8"))
    for name, cfg in data["presets"].items():
        pen = cfg.get("grid", {}).get("frame_pen_mm")
        if pen is not None:
            assert float(pen) >= 0.15, f"{name} has thin frame_pen_mm={pen}"
