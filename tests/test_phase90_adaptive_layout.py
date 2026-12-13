"""Phase 9.0 unit tests for adaptive layout planning and cartographic aesthetics."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from gismap_mcp import preferences
from gismap_mcp.qgis_worker import (
    adaptive_layout,
    cartography_review,
    quality_loop,
    render_budget,
    render_plan,
)
from gismap_mcp.qgis_worker.adaptive_layout import (
    LegendProfile,
    boxes_overlap_mm,
    compute_map_occupancy,
    estimate_legend_profile_from_specs,
    extent_aspect_ratio,
    plan_adaptive_layout,
    plan_furniture_sizing,
    plan_legend_placement,
    plan_title_typography,
    rank_locator_corners,
    resolve_corner_collision,
    smart_wrap_title,
)
from gismap_mcp.server import create_server
from gismap_mcp.utils.presets import load_presets


# ---------------------------------------------------------------------------
# 1. Pure hygiene: zero top-level QGIS imports, zero print() calls, 17 tools
# ---------------------------------------------------------------------------


def test_adaptive_layout_module_is_pure_and_stdout_clean():
    mod_path = Path(adaptive_layout.__file__)
    tree = ast.parse(mod_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("qgis")
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("qgis")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "print"
    server = create_server()
    assert len(server._tool_manager.list_tools()) == 17


# ---------------------------------------------------------------------------
# 2. Geographic extent aspect, map occupancy & orientation adaptation
# ---------------------------------------------------------------------------


def test_portrait_vs_landscape_occupancy_and_side_legend_selection():
    lib = load_presets()
    portrait_bbox = [0.0, 0.0, 42.0, 100.0]  # R = 0.42
    wide_bbox = [0.0, 0.0, 280.0, 100.0]     # R = 2.80

    # A. Automatic preset adapts page orientation and side legend for tall portrait
    # geography.
    auto_base = lib.layout("cn_journal_double_portrait")
    adapted_tall, rep_tall = plan_adaptive_layout(
        auto_base,
        bbox=portrait_bbox,
        title="南北向狭长流域分区",
        legend_profile=LegendProfile(entry_count=6, layer_count=1, max_label_mm=16.0),
        automatic=True,
        allow_page_resize=True,
    )
    assert rep_tall["applied"] is True
    assert adapted_tall.legend["position"] == "right"
    assert adapted_tall.legend["external_only"] is True
    assert rep_tall["page_orientation"] == "portrait"
    assert (
        rep_tall["map_occupancy"] > rep_tall["before_occupancy"]["effective_occupancy"]
    )

    # B. Fixed-page A4 landscape with wide 2.8:1 corridor switches wide 72mm right
    # legend
    # to a compact multi-column bottom legend, preserving page dimensions while boosting
    # occupancy.
    a4_land = lib.layout("standard_a4_landscape")
    adapted_wide, rep_wide = plan_adaptive_layout(
        a4_land,
        bbox=wide_bbox,
        title="East-West Basin Corridor",
        legend_profile=LegendProfile(entry_count=6, layer_count=1, max_label_mm=15.0),
        automatic=False,
        allow_page_resize=False,
        allow_legend_position_switch=True,
    )
    assert adapted_wide.width_mm == a4_land.width_mm == 297.0
    assert adapted_wide.height_mm == a4_land.height_mm == 210.0
    assert adapted_wide.legend["position"] == "bottom"
    assert adapted_wide.legend["columns"] >= 2
    assert (
        rep_wide["map_occupancy"]
        > rep_wide["before_occupancy"]["effective_occupancy"] * 1.15
    )
    assert (
        rep_wide["aspect_match_ratio"]
        > rep_wide["before_occupancy"]["aspect_match_ratio"]
    )

    # C. Wide 2-panel comparison stacks vertically (2x1) in automatic mode, boosting
    # aspect match.
    compare_base = lib.layout("cn_journal_compare_2x1_portrait")
    adapted_2p, rep_2p = plan_adaptive_layout(
        compare_base,
        bbox=wide_bbox,
        title="双情景对比",
        legend_profile=LegendProfile(entry_count=5, layer_count=1, max_label_mm=14.0),
        automatic=True,
        allow_page_resize=True,
    )
    assert rep_2p["stacked_vertical"] is True
    assert adapted_2p.rows == 2 and adapted_2p.columns == 1
    assert rep_2p["aspect_match_ratio"] > 0.85


def test_sparse_moderate_portrait_keeps_interior_legend_opportunity():
    lib = load_presets()
    preset = lib.layout("cn_journal_double_portrait")
    # R = 0.769 with 2 entries (sparse) should keep bottom & external_only=False so
    # smart_layout can tuck the legend inside an empty corner.
    plan_sparse = plan_legend_placement(
        preset,
        extent_aspect=0.769,
        profile=LegendProfile(entry_count=2, layer_count=1, max_label_mm=12.0),
        automatic=True,
    )
    assert plan_sparse["position"] == "bottom"
    assert plan_sparse["external_only"] is False

    # Same R = 0.769 with 10 entries (dense) switches to right side legend for clean
    # occupancy.
    plan_dense = plan_legend_placement(
        preset,
        extent_aspect=0.769,
        profile=LegendProfile(entry_count=10, layer_count=2, max_label_mm=16.0),
        automatic=True,
    )
    assert plan_dense["position"] == "right"
    assert plan_dense["external_only"] is True


def test_crowded_legend_on_narrow_page_selects_external_multicolumn():
    lib = load_presets()
    narrow = lib.layout("journal_compact")  # 89 mm wide
    dense_profile = LegendProfile(
        entry_count=10, layer_count=2, max_label_mm=12.0, legend_pt=7.0
    )
    adapted, report = plan_adaptive_layout(
        narrow,
        bbox=[0.0, 0.0, 1.4, 1.0],
        title="Narrow Crowded Legend Test",
        legend_profile=dense_profile,
        automatic=False,
        allow_page_resize=False,
    )
    assert adapted.width_mm == 89.0 and adapted.height_mm == narrow.height_mm
    assert adapted.legend["position"] == "bottom"
    assert adapted.legend["columns"] >= 2
    assert adapted.legend["external_only"] is True
    assert report["legend_plan"]["dense"] is True


# ---------------------------------------------------------------------------
# 3. Title typography, wrapping & visual hierarchy
# ---------------------------------------------------------------------------


def test_title_typography_wraps_long_cjk_and_english_titles_and_preserves_hierarchy():
    # Narrow 89 mm page (~85 mm usable width) with a long CJK title.
    long_zh = "2020—2025年长株潭城市群土地利用类型与生态适宜性空间分布特征图"
    plan_zh = plan_title_typography(
        long_zh,
        available_width_mm=85.0,
        base_title_pt=9.5,
        body_pt=7.0,
        current_height_mm=8.0,
        page_width_mm=89.0,
    )
    assert plan_zh["applied"] is True
    assert plan_zh["wrapped"] is True
    assert "\n" in plan_zh["text"]
    assert plan_zh["lines"] == 2
    assert plan_zh["height_mm"] > 8.0
    assert plan_zh["title_body_ratio"] >= 1.22

    # Long English title wraps cleanly on whitespace without splitting words.
    long_en = (
        "Regional comparison of terrain elevation and urban water distributions "
        "across sample districts"
    )
    wrapped_en = smart_wrap_title(long_en, available_width_mm=85.0, font_pt=9.5)
    assert "\n" in wrapped_en
    lines = wrapped_en.splitlines()
    assert len(lines) == 2
    assert " ".join(lines) == long_en

    # Locked title_pt is never modified even if title is long.
    locked_plan = plan_title_typography(
        long_zh,
        available_width_mm=85.0,
        base_title_pt=13.0,
        body_pt=7.0,
        current_height_mm=8.0,
        page_width_mm=89.0,
        title_pt_locked=True,
    )
    assert locked_plan["title_pt"] == 13.0
    assert locked_plan["locked"] is True
    assert locked_plan["height_mm"] > 10.0

    # Short title preserves paper_style font size untouched.
    short_plan = plan_title_typography(
        "Composition",
        available_width_mm=157.0,
        base_title_pt=11.5,
        body_pt=8.0,
        current_height_mm=8.0,
        page_width_mm=165.0,
        preserve_fitted_pt=True,
    )
    assert short_plan["wrapped"] is False
    assert short_plan["title_pt"] == 11.5


# ---------------------------------------------------------------------------
# 4. Proportional furniture sizing & inset / corner avoidance
# ---------------------------------------------------------------------------


def test_furniture_sizing_and_inset_corner_avoidance():
    lib = load_presets()
    small_preset = lib.layout("nature_single")
    small_rect = [{"x_mm": 8.0, "y_mm": 16.0, "width_mm": 72.0, "height_mm": 52.0}]
    fplan = plan_furniture_sizing(
        small_rect,
        small_preset,
        has_locator=True,
        has_inside_panel_label=True,
    )
    # North arrow scales proportionally to short side (52 mm * 0.088 ~ 4.6 ->
    # clamped to 5.5 mm).
    assert 5.5 <= fplan["north_size_mm"] <= 7.0
    assert fplan["north_anchor"] == "top-right"
    assert fplan["scale_anchor"] == "bottom-left"
    # Locator corner order avoids top-left (badge), top-right (north), bottom-left
    # (scale) ->
    # bottom-right first!
    assert fplan["locator_corner_order"][0] == "bottom-right"

    # rank_locator_corners respects arbitrary occupied corners.
    assert (
        rank_locator_corners(
            north_anchor="top-right",
            scale_anchor="bottom-left",
            legend_anchor="bottom-right",
        )[0]
        == "top-left"
    )

    # resolve_corner_collision moves an item out of an occupied corner.
    rect = {"x_mm": 10.0, "y_mm": 10.0, "width_mm": 80.0, "height_mm": 60.0}
    scale_obs = (12.0, 58.0, 28.0, 6.0)
    resolved = resolve_corner_collision(
        (8.0, 8.0),
        rect,
        [scale_obs],
        ("bottom-left", "top-right", "top-left"),
        margin_mm=2.0,
    )
    assert resolved is not None
    corner, nx, ny = resolved
    assert corner == "top-right"
    assert not boxes_overlap_mm((nx, ny, 8.0, 8.0), scale_obs, clearance_mm=1.5)


# ---------------------------------------------------------------------------
# 5. Lock precedence, reference_layout, strict schemas, static & ranked safety
# ---------------------------------------------------------------------------


def test_explicit_locks_and_reference_layout_win_over_adaptive_inference():
    lib = load_presets()
    # 1. Locked grid & gap_mm from reference_layout prevent vertical stacking on
    # wide 2-panel
    # extent.
    compare = lib.layout("cn_journal_compare_2x1_portrait")
    params_ref = {
        "layers": ["a.tif", "b.tif"],
        "preset": "auto",
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a)", "(b)"],
        "_reference_layout": {
            "grid": [1, 2],
            "gap_mm": 2.5,
            "legend_mm": 26.0,
            "frame_mm": 0.22,
        },
    }
    adapted, rep = render_plan.plan_adaptive_for_render(
        compare,
        params_ref,
        bbox=[0.0, 0.0, 300.0, 100.0],
        automatic=True,
    )
    assert rep["stacked_vertical"] is False
    assert adapted.rows == 1 and adapted.columns == 2
    assert "grid" in rep["locked_options"]
    assert "map_gap_mm" in rep["locked_options"]
    assert "legend_width_mm" in rep["locked_options"]

    # 2. Locked design keys (north_arrow, legend, legend_columns, title_pt,
    # scale_fraction,
    # arrow_fraction).
    single = lib.layout("cn_journal_double_portrait")
    params_locked = {
        "layers": ["a.tif"],
        "preset": "auto",
        "title": (
            "A very long title that should never alter the explicitly locked font "
            "size on this page"
        ),
        "_design": {
            "north_arrow": "top-left",
            "legend": "bottom-right",
            "legend_columns": 1,
            "title_pt": 13.0,
            "scale_fraction": 0.35,
            "arrow_fraction": 0.11,
        },
    }
    configured, _, _ = render_plan.configure_preset(params_locked, single)
    adapted2, rep2 = render_plan.plan_adaptive_for_render(
        configured,
        params_locked,
        bbox=[0.0, 0.0, 40.0, 100.0],  # tall portrait, normally wants right legend!
        automatic=True,
        legend_profile=LegendProfile(entry_count=10, layer_count=1, max_label_mm=16.0),
    )
    assert adapted2.legend["position"] == "bottom"
    assert adapted2.legend["columns"] == 1
    assert adapted2.north_arrow["anchor"] == "top-left"
    assert adapted2.fonts["title_pt"] == 13.0
    assert adapted2.scale_bar["max_fraction"] == 0.35
    assert adapted2.north_arrow["fraction"] == 0.11

    # 3. Ranked and static user presets stay completely untouched.
    static_preset = lib.layout("standard_a4_landscape")
    out_static, rep_static = render_plan.plan_adaptive_for_render(
        static_preset,
        {"layers": ["a.tif"], "preset": "standard_a4_landscape"},
        bbox=[0.0, 0.0, 300.0, 100.0],
        automatic=False,
    )
    assert out_static is static_preset
    assert rep_static["applied"] is False
    assert rep_static["reason"] == "static_preset_preserved"

    out_ranked, rep_ranked = render_plan.plan_adaptive_for_render(
        single,
        {"layers": ["a.tif"], "map_statistics": {"ranked": {"layer": 0}}},
        bbox=[0.0, 0.0, 100.0, 100.0],
        automatic=True,
    )
    assert out_ranked is single
    assert rep_ranked["applied"] is False
    assert rep_ranked["reason"] == "ranked_fixed_layout"


def test_strict_schemas_reject_invented_keys():
    # quality_loop rejects invented adaptive keys
    with pytest.raises(quality_loop.LayoutError):
        quality_loop.plan(
            {"layers": ["a.tif"], "quality_loop": {"adaptive_layout": True}}
        )
    with pytest.raises(quality_loop.LayoutError):
        quality_loop.plan(
            {
                "layers": ["a.tif"],
                "quality_loop": {
                    "reference_layout": {"frame_mm": 0.2, "adaptive_mode": "auto"}
                },
            }
        )
    # preferences rejects invented keys
    with pytest.raises(ValueError):
        preferences.validate("terrain", {"adaptive_occupancy": 0.8})


# ---------------------------------------------------------------------------
# 6. Phase 8.5 fallback & render_budget compact integration
# ---------------------------------------------------------------------------


def test_phase85_step2_legend_overflow_proposes_side_legend_unless_locked():
    items = [
        {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 14.0, 150.0, 90.0]},
        {"id": "legend:0", "kind": "legend", "bbox_mm": [10.0, 110.0, 150.0, 40.0]},
    ]
    lr = cartography_review.assess_collected_layout(items, [170.0, 140.0])
    assert lr["overflow"] == ["legend:0"]
    row = {"layout_review": lr}

    prop_unlocked = quality_loop.propose_review85_repair(
        row, {"title": "Map"}, locked=set(), step=2
    )
    assert prop_unlocked is not None
    assert prop_unlocked["actions"].get("legend_position") == "right"

    lib = load_presets()
    preset = lib.layout("cn_journal_double_portrait")
    adj = quality_loop.adjust(preset, prop_unlocked)
    assert adj.legend["position"] == "right"
    assert adj.legend["external_only"] is True

    # Locked legend prevents switching to right.
    prop_locked = quality_loop.propose_review85_repair(
        row, {"title": "Map"}, locked={"legend"}, step=2
    )
    assert prop_locked is not None
    assert "legend_position" not in prop_locked["actions"]


def test_render_budget_compact_surfaces_adaptive_layout_compatibly():
    base_result = {
        "ok": True,
        "project_path": "a.qgz",
        "export": {
            "ok": True,
            "layout_ok": True,
            "raster_checks_ok": True,
            "review_required": False,
            "dpi": 150,
            "exports": [],
        },
        "quality_loop": {
            "plan": {"dpi": 150},
            "mode": "fast",
            "preview_count": 0,
            "selected": "baseline",
            "final": {
                "labels": 4,
                "lost_labels": 0,
                "warnings": {},
                "unmet_preferences": [],
                "export_ok": True,
                "layout_problems": [],
                "print_quality": {"flags": []},
                "adaptive_layout": {
                    "applied": True,
                    "mode": "automatic",
                    "map_occupancy": 0.642,
                    "frame_occupancy": 0.681,
                    "aspect_match_ratio": 0.943,
                    "adjustments": ["legend_right_1col", "fit_page_height"],
                },
            },
        },
    }
    brief = render_budget._brief(base_result)
    assert brief["quality_loop"]["final"]["adaptive_layout"]["applied"] is True
    assert brief["quality_loop"]["final"]["adaptive_layout"]["map_occupancy"] == 0.642

    # Helper math sanity
    assert extent_aspect_ratio([0, 0, 200, 100]) == 2.0
    occ = compute_map_occupancy(
        [{"width_mm": 100.0, "height_mm": 50.0}], 120.0, 80.0, 2.0
    )
    assert occ["aspect_match_ratio"] == 1.0
    assert occ["effective_occupancy"] == occ["frame_occupancy"]
    prof = estimate_legend_profile_from_specs(
        [
            {
                "path": "a.tif",
                "name": "Elevation",
                "style": {
                    "renderer": "paletted",
                    "classes": [
                        {"value": 1, "label": "Very Low Elevation"},
                        {"value": 2, "label": "High Elevation"},
                    ],
                },
            }
        ]
    )
    assert prof.entry_count == 2 and prof.layer_count == 1
