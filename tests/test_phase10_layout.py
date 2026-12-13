"""Phase 10.0 unit tests for multi-panel scientific layout, compatibility checks,
and statistical attribution."""

from __future__ import annotations

import pytest

from gismap_mcp.qgis_worker import (
    board,
    layout_geometry,
    map_charts,
    quality_loop,
    render_plan,
    series_style,
)
from gismap_mcp.utils.presets import load_presets


# ---------------------------------------------------------------------------
# 1. Shared-legend compatibility, unit & variable conflict checks (pure)
# ---------------------------------------------------------------------------


def test_extract_layer_unit_and_variable_stem():
    assert series_style.extract_layer_unit("Temperature (°C)") == "°c"
    assert series_style.extract_layer_unit("2020年气温（℃）") == "°c"
    assert series_style.extract_layer_unit("Precipitation [mm/yr]") == "mm/yr"
    assert series_style.extract_layer_unit("降水量（毫米）") == "mm"
    assert series_style.extract_layer_unit("Area / km²") == "km²"
    assert series_style.extract_layer_unit("Date 0") is None

    # Same variable across years/scenarios normalizes identically
    assert series_style.normalize_variable_stem("Date 0") == ""
    assert series_style.normalize_variable_stem("Date 1") == ""
    assert series_style.normalize_variable_stem("NDVI 2020") == "ndvi"
    assert series_style.normalize_variable_stem("NDVI 2025") == "ndvi"
    assert series_style.normalize_variable_stem("2020年温度（℃）") == "温度"
    assert series_style.normalize_variable_stem("2025年温度（℃）") == "温度"
    assert series_style.normalize_variable_stem("SSP1-2.6") == ""
    assert series_style.normalize_variable_stem("SSP5-8.5") == ""

    # Distinct variables stay distinct
    assert series_style.normalize_variable_stem(
        "Temperature (°C)"
    ) != series_style.normalize_variable_stem("Precipitation (mm)")
    assert series_style.normalize_variable_stem(
        "Elevation"
    ) != series_style.normalize_variable_stem("Population")

    # Shared legend label strips temporal/scenario suffixes while keeping units
    assert (
        series_style.shared_legend_label(["Land Cover 2020", "Land Cover 2025"])
        == "Land Cover"
    )
    assert (
        series_style.shared_legend_label(["土地覆被 2020", "土地覆被 2025"])
        == "土地覆被"
    )
    assert (
        series_style.shared_legend_label(
            ["Suitability 2020 (%)", "Suitability 2025 (%)"]
        )
        == "Suitability (%)"
    )
    assert series_style.shared_legend_label(["Date 0", "Date 1"]) is None


def test_check_slot_compatibility_passes_matching_series():
    sig = (("INTERPOLATED", False, 0.0, 100.0), ((0.0, 1, "0"), (100.0, 2, "100")))
    entries = [
        {
            "panel": 0,
            "name": "Suitability 2020 (%)",
            "renderer_kind": "pseudocolor",
            "signature": sig,
        },
        {
            "panel": 1,
            "name": "Suitability 2025 (%)",
            "renderer_kind": "pseudocolor",
            "signature": sig,
        },
    ]
    assert series_style.check_slot_compatibility(entries) == []

    # Pure date labels without units remain compatible (preserves existing series tests)
    date_entries = [
        {
            "panel": 0,
            "name": "Date 0",
            "renderer_kind": "pseudocolor",
            "signature": sig,
        },
        {
            "panel": 1,
            "name": "Date 1",
            "renderer_kind": "pseudocolor",
            "signature": sig,
        },
    ]
    assert series_style.check_slot_compatibility(date_entries) == []


def test_check_slot_compatibility_rejects_conflicts_strictly():
    sig_a = (("INTERPOLATED", False, 0.0, 100.0), ((0.0, 1, "0"), (100.0, 2, "100")))
    sig_b = (("INTERPOLATED", False, 0.0, 80.0), ((0.0, 1, "0"), (80.0, 2, "80")))

    # Range/break mismatch
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Date 0",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
            {
                "panel": 1,
                "name": "Date 1",
                "renderer_kind": "pseudocolor",
                "signature": sig_b,
            },
        ]
    )
    assert any(c["code"] == "raster_style_mismatch" for c in conflicts)

    # Explicit unit conflict even when numeric breaks match
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Temperature (°C)",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
            {
                "panel": 1,
                "name": "Precipitation (mm)",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
        ]
    )
    codes = {c["code"] for c in conflicts}
    assert "unit_mismatch" in codes
    assert "variable_mismatch" in codes

    # Uncertain unit (one panel declares unit, another omits unit)
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Temperature 2020 (°C)",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
            {
                "panel": 1,
                "name": "Temperature 2025",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
        ]
    )
    assert any(c["code"] == "uncertain_unit" for c in conflicts)

    # Unrelated variables without units
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Elevation",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
            {
                "panel": 1,
                "name": "Population",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
        ]
    )
    assert any(c["code"] == "variable_mismatch" for c in conflicts)

    # Renderer type mismatch
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Index",
                "renderer_kind": "pseudocolor",
                "signature": sig_a,
            },
            {
                "panel": 1,
                "name": "Index",
                "renderer_kind": "paletted",
                "signature": ("paletted", ()),
            },
        ]
    )
    assert any(c["code"] == "renderer_mismatch" for c in conflicts)

    # Vector attribute field conflict vs temporal field variants
    vec_sig = (
        "graduated",
        ((0.0, 50.0, "0-50", 1, True), (50.0, 100.0, "50-100", 2, True)),
    )
    conflicts = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "Scenario A",
                "renderer_kind": "graduated",
                "signature": vec_sig,
                "field": "temp_c",
            },
            {
                "panel": 1,
                "name": "Scenario B",
                "renderer_kind": "graduated",
                "signature": vec_sig,
                "field": "pop_cnt",
            },
        ]
    )
    assert any(c["code"] == "field_mismatch" for c in conflicts)

    # Temporal variants of the same vector variable stem are allowed
    ok = series_style.check_slot_compatibility(
        [
            {
                "panel": 0,
                "name": "NDVI 2020",
                "renderer_kind": "graduated",
                "signature": vec_sig,
                "field": "ndvi_2020",
            },
            {
                "panel": 1,
                "name": "NDVI 2025",
                "renderer_kind": "graduated",
                "signature": vec_sig,
                "field": "ndvi_2025",
            },
        ]
    )
    assert ok == []


# ---------------------------------------------------------------------------
# 2. Panel lettering & single/double-column grid geometry (pure)
# ---------------------------------------------------------------------------


def test_panel_letter_continuity_and_short_tokens():
    assert layout_geometry.panel_letter_for_index(2, ["(a) 2020", "(b) 2025"]) == "(c)"
    assert layout_geometry.panel_letter_for_index(4, ["(A) S1", "(B) S2"]) == "(E)"
    assert layout_geometry.panel_letter_for_index(2, ["a", "b"]) == "c"
    assert layout_geometry.panel_letter_for_index(2, ["A", "B"]) == "C"
    assert layout_geometry.panel_letter_for_index(1, ()) == "(b)"

    assert layout_geometry.short_panel_token("(a) 2020 Scenario", 0) == "(a)"
    assert layout_geometry.short_panel_token("（b）2025", 1) == "(b)"
    assert layout_geometry.short_panel_token("A. Baseline", 0) == "A"
    assert layout_geometry.short_panel_token("", 2) == "(c)"


def test_multi_panel_grid_for_width_respects_locks():
    # Narrow single-column stacks 2 -> 2x1, 3 -> 3x1, 4 -> 2x2, 6 -> 3x2
    assert layout_geometry.multi_panel_grid_for_width(
        2, 89, current_rows=1, current_cols=2
    ) == (
        2,
        1,
    )
    assert layout_geometry.multi_panel_grid_for_width(
        3, 89, current_rows=1, current_cols=3
    ) == (
        3,
        1,
    )
    assert layout_geometry.multi_panel_grid_for_width(
        4, 89, current_rows=2, current_cols=2
    ) == (
        2,
        2,
    )
    assert layout_geometry.multi_panel_grid_for_width(
        6, 89, current_rows=2, current_cols=3
    ) == (
        3,
        2,
    )

    # Double-column preserves standard horizontal grid
    assert layout_geometry.multi_panel_grid_for_width(
        2, 180, current_rows=1, current_cols=2
    ) == (
        1,
        2,
    )
    assert layout_geometry.multi_panel_grid_for_width(
        3, 182, current_rows=1, current_cols=3
    ) == (
        1,
        3,
    )

    # Locked grid is never overwritten
    assert layout_geometry.multi_panel_grid_for_width(
        2, 89, current_rows=1, current_cols=2, grid_locked=True
    ) == (1, 2)


# ---------------------------------------------------------------------------
# 3. Statistical attribution & misleading comparison rejection (pure)
# ---------------------------------------------------------------------------


class _DummyLayer:
    def __init__(self, name: str):
        self._name = name

    def name(self) -> str:
        return self._name


def test_resolve_statistics_attribution_single_and_shared_and_rejects_ambiguous():
    l0 = _DummyLayer("Land 2020")
    l1 = _DummyLayer("Land 2025")
    shared = _DummyLayer("Common Classes")
    ext_a = [500000.0, 3000000.0, 501000.0, 3001000.0]
    ext_b = [600000.0, 3100000.0, 601000.0, 3101000.0]

    # Single-panel attribution
    attr = map_charts.resolve_statistics_attribution(
        0,
        [l0, l1],
        [[l0], [l1]],
        [ext_a, ext_a],
        ["EPSG:32649", "EPSG:32649"],
        ["(a) 2020", "(b) 2025"],
    )
    assert attr["scope"] == "single_panel"
    assert attr["attributed_panel_index"] == 0
    assert attr["attributed_panel"] == "(a) 2020"
    assert attr["attributed_layer"] == "Land 2020"

    # Shared layer on identical extent & CRS -> clean shared_extent_panels attribution
    attr_shared = map_charts.resolve_statistics_attribution(
        0,
        [shared],
        [[shared], [shared]],
        [ext_a, ext_a],
        ["EPSG:32649", "EPSG:32649"],
        ["(a) 2020", "(b) 2025"],
    )
    assert attr_shared["scope"] == "shared_extent_panels"
    assert attr_shared["attributed_panel_indices"] == [0, 1]

    # Shared layer across DIFFERING extents -> rejected as misleading
    with pytest.raises(ValueError, match="differing extents or CRS"):
        map_charts.resolve_statistics_attribution(
            0,
            [shared],
            [[shared], [shared]],
            [ext_a, ext_b],
            ["EPSG:32649", "EPSG:32649"],
            ["(a) Site A", "(b) Site B"],
        )

    # Hidden / unassigned layer -> rejected
    with pytest.raises(ValueError, match="hidden or not assigned"):
        map_charts.resolve_statistics_attribution(
            1,
            [l0, l1],
            [[l0], [l0]],
            [ext_a, ext_a],
            ["EPSG:32649", "EPSG:32649"],
        )


# ---------------------------------------------------------------------------
# 4. Planning, single/double column sizing & board reservation (pure)
# ---------------------------------------------------------------------------


def test_quality_loop_plan_supports_multipanel_with_board_and_single_double_columns():
    board_cfg = {"placement": "bottom", "modules": ["bars", "summary"]}
    base_layers = [{"path": "a.tif"}, {"path": "b.tif"}]

    # Auto purpose with 2 panels + map_statistics routes to series + journal_series_2
    decision = quality_loop.plan(
        {
            "layers": base_layers,
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) 2020", "(b) 2025"],
            "map_statistics": {
                "layer": 0,
                "values": [1],
                "charts": ["board"],
                "board": board_cfg,
            },
            "quality_loop": {"mode": "fast", "dpi": 150, "print_width_mm": 180},
        }
    )
    assert decision["purpose"] == "series"
    assert decision["preset"] == "journal_series_2"

    # Single-column multi-panel series is accepted
    single_dec = quality_loop.plan(
        {
            "layers": base_layers,
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) 2020", "(b) 2025"],
            "map_statistics": {
                "layer": 0,
                "values": [1],
                "charts": ["board"],
                "board": board_cfg,
            },
            "quality_loop": {"mode": "fast", "column": "single", "dpi": 150},
        }
    )
    assert single_dec["column"] == "single"
    assert single_dec["preset"] == "journal_series_2"

    # Reference grid [2, 1] accepted for 2-panel series
    grid_dec = quality_loop.plan(
        {
            "layers": base_layers,
            "panel_layers": [[0], [1]],
            "quality_loop": {
                "purpose": "series",
                "reference_layout": {"grid": [2, 1], "gap_mm": 2.5, "frame_mm": 0.2},
            },
        }
    )
    assert grid_dec["preset"] == "journal_series_2"

    # Unknown quality_loop key still rejected strictly
    with pytest.raises(quality_loop.LayoutError):
        quality_loop.plan(
            {
                "layers": base_layers,
                "panel_layers": [[0], [1]],
                "quality_loop": {"mode": "fast", "invented_key": True},
            }
        )


def test_configure_preset_narrow_multipanel_and_right_board_legend_switching():
    lib = load_presets(user_dir="")
    series2 = lib.layout("journal_series_2")
    bottom_board = {"placement": "bottom", "modules": ["bars"]}
    right_board = {"placement": "right", "modules": ["bars"]}

    # Narrow single-column 89 mm + bottom board: auto-stacks 2x1 and moves legend to
    # bottom
    params_narrow = {
        "layers": ["a.tif", "b.tif"],
        "panel_layers": [[0], [1]],
        "_print_width": 89,
        "map_statistics": {
            "layer": 0,
            "values": [1],
            "charts": ["board"],
            "board": bottom_board,
        },
    }
    configured, _, _ = render_plan.configure_preset(params_narrow, series2)
    assert configured.rows == 2 and configured.columns == 1
    assert configured.width_mm == pytest.approx(89.0)
    assert configured.legend["position"] == "bottom"

    # Narrow 89 mm + RIGHT board is rejected (insufficient print width)
    params_narrow_right = {
        **params_narrow,
        "map_statistics": {
            "layer": 0,
            "values": [1],
            "charts": ["board"],
            "board": right_board,
        },
    }
    with pytest.raises(render_plan.LayoutError, match="Print width too small"):
        render_plan.configure_preset(params_narrow_right, series2)

    # Double-column 182 mm + RIGHT board reserves rail cleanly and puts shared
    # legend at bottom
    params_wide_right = {
        "layers": ["a.tif", "b.tif"],
        "panel_layers": [[0], [1]],
        "_print_width": 182,
        "map_statistics": {
            "layer": 0,
            "values": [1],
            "charts": ["board"],
            "board": right_board,
        },
    }
    configured_wide, _, _ = render_plan.configure_preset(params_wide_right, series2)
    assert configured_wide.width_mm == pytest.approx(182 - board.RAIL)
    assert configured_wide.columns == 2
    assert configured_wide.legend["position"] == "bottom"

    # Locked reference_layout.grid=[1, 2] is never overwritten on narrow width
    params_locked = {
        **params_narrow,
        "_reference_layout": {"grid": [1, 2], "gap_mm": 2.5, "frame_mm": 0.22},
    }
    configured_locked, _, _ = render_plan.configure_preset(params_locked, series2)
    assert configured_locked.rows == 1 and configured_locked.columns == 2
    assert configured_locked.map_gap_mm == 2.5
