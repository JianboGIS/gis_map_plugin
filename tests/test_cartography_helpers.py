"""Unit tests for the pure cartography helpers (no QGIS runtime required)."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from gismap_mcp.qgis_worker import layout
from gismap_mcp.qgis_worker import styling
from gismap_mcp.utils.presets import load_presets


@pytest.mark.parametrize("count", [2, 3, 4, 6])
def test_series_picks_outer_coordinates(count):
    from gismap_mcp.qgis_worker.quality_loop import plan

    args = {
        "quality_loop": {"purpose": "series"},
        "layers": ["x.gpkg"],
        "panel_layers": [[0]] * count,
    }
    preset = load_presets(user_dir="").layout(plan(args)["preset"])
    assert preset.map_count == count and preset.map["shared_extent"]
    sides = [layout._grid_annotation_sides(preset, i, count) for i in range(count)]
    for edge in ("top", "bottom", "left", "right"):
        assert sum(edge in s for s in sides) == (
            preset.columns if edge in ("top", "bottom") else preset.rows
        )


def test_scaled_arrow_and_corner_choices():
    from gismap_mcp.qgis_worker.visual_review import suggest
    from gismap_mcp.qgis_worker.quality_loop import plan
    for width, height, expected in [(40, 60, 7), (130, 100, 8.8), (250, 300, 17)]:
        size, margin = layout._adaptive_sizes({"width_mm": width, "height_mm": height})
        assert size == expected and 3 <= margin <= 6
    right = {"legend": "bottom-right"}
    assert suggest({"positions": right}, {})["legend"] == "bottom-right"
    assert (
        plan({"quality_loop": {"visual_feedback": right}, "layers": ["x.gpkg"]})[
            "visual_feedback"
        ]
        == right
    )


def test_visual_feedback_respects_override_and_reports_missing_items():
    from gismap_mcp.qgis_worker.quality_loop import plan
    from gismap_mcp.qgis_worker.visual_review import mismatches, suggest
    sample = {"clear_fraction": {"top-left": .64, "top-right": .4},
              "positions": {"north_arrow": "top-left"}}
    assert mismatches(sample, suggest(sample, {})) == ["legend"]
    assert suggest(sample, {"north_arrow": "top-right"})["north_arrow"] == "top-right"
    assert mismatches({}, {"legend": "bottom-left"}) == ["legend"]
    for options in (
        {"visual_feedback": {"legend": "center"}},
        {"purpose": "comparison", "visual_feedback": {"north_arrow": "top-left"}},
    ):
        with pytest.raises(layout.LayoutError):
            plan({"quality_loop": options, "layers": ["x.gpkg"]})


def test_quality_loop_prioritizes_valid_clean_layouts():
    from gismap_mcp.qgis_worker.quality_loop import rank, plan, _repair
    rows = [
        dict(export_ok=False, labels=99, warnings={}, penalties={}),
        dict(
            export_ok=True,
            labels=20,
            warnings={"layout_overlap": 1},
            penalties={"warnings": 20},
        ),
        dict(export_ok=True, labels=18, warnings={}, penalties={"unused_page": 22}),
    ]
    assert rank(rows) is rows[2]
    assert rows[0]["score"] is None and rows[2]["penalties"]["lost_labels"] == 2
    with pytest.raises(layout.LayoutError):
        rank(rows[:1])
    args = {"quality_loop": {}, "layers": ["x.gpkg"], "panel_labels": "A,B,C"}
    assert plan(args)["preset"] == "journal_series_3"
    assert (
        plan(dict(args, panel_labels=[], map_statistics={"layer": 0}))["preset"]
        == "journal_statistics"
    )
    assert plan(dict(args, preset="custom"))["preset"] == "custom"
    with pytest.raises(layout.LayoutError):
        plan(dict(args, quality_loop={"dpi": -1}))
    title = "Regional comparison of terrain and water"
    repair = _repair([dict(warnings={"text_overflow": 1})], title)
    assert repair["wrap"].replace("\n", " ") == title


def test_detail_leader_avoids_labels_and_prior_segments():
    box = (0, 10, 10, 20)
    target = {"x_mm": 70, "y_mm": 5, "height_mm": 20}
    assert layout._leader_segment(box, target, [], []) == [(10, 15), (70, 15)]
    line = layout._leader_segment(box, target, [(25, 13, 35, 17)], [])
    assert line and line[0][1] != 15
    assert layout._leader_segment(box, target, [(25, 0, 35, 30)], []) is None
    assert layout._leader_segment(box, target, [], [[(10, 0), (70, 35)]]) is None


def test_auto_layout_selects_panel_geometry_and_preserves_styles():
    library = load_presets(user_dir="")
    preset, _ = layout._resolve_preset({"preset": "auto"}, library)
    assert preset.map_count == 1
    for ratio in (0.85, 1.8):
        fitted = layout._fit_auto_page(preset, {"title": "Map"}, [0, 0, ratio, 1])
        cell = layout.map_cell_rects(fitted)[0]
        assert cell["width_mm"] / cell["height_mm"] == pytest.approx(ratio, abs=.001)
    assert (
        layout._auto_preset_name({"layers": [{"panel": 1}]})
        == "cn_journal_compare_2x1_portrait"
    )
    assert layout._auto_preset_name({"panel_labels": "a,b,c,d"}) == "atlas_compare_2x2"
    assert (
        layout._auto_preset_name({"panel_extents": [None, [0, 0, 1, 1], [1, 1, 2, 2]]})
        == "atlas_detail_2"
    )
    with pytest.raises(layout.LayoutError):
        layout._auto_preset_name({"panel_layers": [[0], [1], [2]]})
    assert (
        layout._auto_style({"style": {"renderer": "graduated"}})["style"]["palette"]
        == "crameri_batlow"
    )
    explicit = {"style": {"renderer": "categorized", "palette": ["#cc2233", "#004455"]}}
    assert layout._auto_style(explicit) == explicit


# --- palettes / colors ------------------------------------------------------
def test_hex_to_rgb_accepts_short_and_long_forms():
    assert styling.hex_to_rgb("#FFF") == (255, 255, 255)
    assert styling.hex_to_rgb("#1f78b4") == (31, 120, 180)
    with pytest.raises(styling.StylingError) as excinfo:
        styling.hex_to_rgb("not-a-color")
    assert excinfo.value.code == "INVALID_COLOR"


def test_interpolate_palette_endpoints_and_monotonic():
    colors = styling.interpolate_palette(["#000000", "#FFFFFF"], 5)
    assert colors[0] == "#000000"
    assert colors[-1] == "#FFFFFF"
    assert colors == ["#000000", "#404040", "#808080", "#BFBFBF", "#FFFFFF"]


def test_interpolate_palette_rejects_bad_counts():
    with pytest.raises(styling.StylingError):
        styling.interpolate_palette(["#000000", "#FFFFFF"], 0)


def test_categorical_colors_cycles_without_interpolating():
    colors = styling.categorical_colors(["#111111", "#222222"], 5)
    assert colors == ["#111111", "#222222", "#111111", "#222222", "#111111"]


def test_resolve_palette_by_name_mapping_and_list():
    library = load_presets(user_dir="")
    assert styling.resolve_palette("viridis", library).name == "viridis"
    assert (
        styling.resolve_palette({"palette": "okabe_ito"}, library).name == "okabe_ito"
    )
    custom = styling.resolve_palette({"colors": ["#000000", "#FFFFFF"]}, library)
    assert custom.name == "custom"
    assert styling.resolve_palette(
        ["#000000", "#FFFFFF", "#123456"], library
    ).colors == (
        "#000000",
        "#FFFFFF",
        "#123456",
    )
    with pytest.raises(styling.StylingError) as excinfo:
        styling.resolve_palette("unknown-palette", library)
    assert excinfo.value.code == "UNKNOWN_PALETTE"


# --- classification --------------------------------------------------------
VALUES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 100]


def test_quantile_breaks_are_sorted_and_cover_range():
    breaks = styling.compute_breaks(VALUES, "quantile", 4)
    assert breaks == sorted(breaks)
    assert breaks[0] == 1.0
    assert breaks[-1] == 100.0
    assert len(breaks) == 5
    assert breaks[1] == pytest.approx(3.25)


def test_equal_interval_breaks_are_uniform():
    breaks = styling.compute_breaks(VALUES, "equal_interval", 4)
    assert breaks[0] == 1.0
    assert breaks[-1] == 100.0
    steps = [b - a for a, b in zip(breaks, breaks[1:])]
    assert max(steps) - min(steps) < 1e-9


def test_pretty_breaks_use_round_steps():
    breaks = styling.compute_breaks(VALUES, "pretty", 4)
    assert breaks[0] == 0.0
    assert breaks[-1] == 100.0
    assert all(value % 25 == 0 for value in breaks)


def test_jenks_breaks_separate_outlier():
    breaks = styling.compute_breaks(VALUES, "jenks", 2)
    assert breaks[0] == 1.0
    assert breaks[-1] == 100.0
    # The 100 outlier must be its own class boundary candidate.
    assert 100.0 in breaks
    assert breaks[-2] <= 9


@pytest.mark.parametrize("classes", [2, 3, 4, 5])
def test_jenks_breaks_are_monotonic(classes):
    breaks = styling.compute_breaks(VALUES, "jenks", classes)
    assert breaks == sorted(breaks)
    assert len(set(breaks)) == len(breaks)


def test_custom_breaks_are_validated():
    breaks = styling.compute_breaks(VALUES, "custom", 4, breaks=[0, 10, 20, 50])
    assert breaks == [0.0, 10.0, 20.0, 50.0]
    with pytest.raises(styling.StylingError) as excinfo:
        styling.compute_breaks(VALUES, "custom", 4)
    assert excinfo.value.code == "INVALID_BREAKS"


def test_unknown_classification_mode_is_rejected():
    with pytest.raises(styling.StylingError) as excinfo:
        styling.compute_breaks(VALUES, "fisher", 4)
    assert excinfo.value.code == "INVALID_CLASSIFICATION_MODE"
    assert set(excinfo.value.details["supported"]) == set(styling.GRADUATED_MODES)


def test_empty_values_raise_empty_classification():
    with pytest.raises(styling.StylingError) as excinfo:
        styling.compute_breaks([], "jenks", 4)
    assert excinfo.value.code == "EMPTY_CLASSIFICATION"


def test_break_labels_are_human_readable():
    labels = styling.break_labels([0, 12.5, 1000])
    assert labels == ["0 - 12.5", "12.5 - 1,000"]


# --- CJK font fallback -----------------------------------------------------
def test_resolve_font_family_uses_platform_chain_order():
    assert (
        styling.resolve_font_family(["SimSun", "Microsoft YaHei"], "win32")
        == "Microsoft YaHei"
    )
    assert styling.resolve_font_family(["SimSun"], "win32") == "SimSun"
    assert (
        styling.resolve_font_family(["Noto Sans CJK SC", "SimSun"], "linux")
        == "Noto Sans CJK SC"
    )
    assert (
        styling.resolve_font_family(["WenQuanYi Zen Hei", "Noto Sans CJK SC"], "linux")
        == "Noto Sans CJK SC"
    )
    assert styling.resolve_font_family(["PingFang SC"], "darwin") == "PingFang SC"
    assert (
        styling.resolve_font_family(["Hiragino Sans GB", "PingFang SC"], "darwin")
        == "PingFang SC"
    )


def test_resolve_font_family_returns_empty_when_no_cjk_installed():
    assert styling.resolve_font_family(["Arial", "Times New Roman"], "win32") == ""


def test_default_cjk_family_is_platform_aware():
    assert styling.default_cjk_family("win32") == "Microsoft YaHei"
    assert styling.default_cjk_family("darwin") == "PingFang SC"
    assert styling.default_cjk_family("linux") == "Noto Sans CJK SC"


def test_font_directories_match_each_platform(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    windows = styling.font_directories("win32")
    assert windows and all(path.name == "Fonts" for path in windows)

    darwin = styling.font_directories("darwin")
    assert Path("/System/Library/Fonts") in darwin
    assert Path("/System/Library/Fonts/Supplemental") in darwin
    assert Path("/Library/Fonts/Microsoft") in darwin
    assert home / "Library" / "Fonts" in darwin

    linux = styling.font_directories("linux")
    assert Path("/usr/share/fonts") in linux
    assert Path("/usr/local/share/fonts") in linux
    assert home / ".fonts" in linux
    assert home / ".local" / "share" / "fonts" in linux


def test_font_file_candidates_include_known_windows_fonts(tmp_path, monkeypatch):
    """Fake a Windows font directory instead of reading the host C:\\Windows."""

    windir = tmp_path / "Windows"
    fonts = windir / "Fonts"
    fonts.mkdir(parents=True)
    for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc", "unrelated.ttf"):
        (fonts / name).write_bytes(b"")

    monkeypatch.setenv("WINDIR", str(windir))
    names = {path.name.lower() for path in styling.font_file_candidates("win32")}
    assert {"msyh.ttc", "simhei.ttf", "simsun.ttc"}.issubset(names)
    assert "unrelated.ttf" not in names


def test_font_file_candidates_scan_nested_open_type_fonts(tmp_path):
    """Regression: ``rglob("*.tt[cf]")`` skipped ``.otf`` and uppercase files."""

    root = tmp_path / "fonts"
    nested = root / "truetype" / "noto"
    nested.mkdir(parents=True)
    (nested / "NotoSansCJKsc-Regular.otf").write_bytes(b"")
    (root / "wqy").mkdir(parents=True)
    (root / "wqy" / "wqy-zenhei.ttc").write_bytes(b"")
    (root / "SourceHanSansSC-Bold.OTF").write_bytes(b"")
    (root / "SimHei.ttf").write_bytes(b"")
    (root / "unrelated.otf").write_bytes(b"")
    (root / "notes.txt").write_bytes(b"")

    found = {
        path.name.lower()
        for path in styling.font_file_candidates("linux", directories=[root])
    }
    assert "notosanscjksc-regular.otf" in found
    assert "wqy-zenhei.ttc" in found
    assert "sourcehansanssc-bold.otf" in found
    assert "simhei.ttf" in found
    assert "unrelated.otf" not in found
    assert "notes.txt" not in found


def test_font_file_candidates_use_mocked_home_for_macos_and_linux(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    mac_fonts = home / "Library" / "Fonts"
    mac_fonts.mkdir(parents=True)
    (mac_fonts / "PingFang.ttc").write_bytes(b"")

    linux_fonts = home / ".local" / "share" / "fonts" / "sourcehan"
    linux_fonts.mkdir(parents=True)
    (linux_fonts / "SourceHanSansSC-Regular.otf").write_bytes(b"")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    mac_candidates = {path.name for path in styling.font_file_candidates("darwin")}
    assert "PingFang.ttc" in mac_candidates

    linux_candidates = {path.name for path in styling.font_file_candidates("linux")}
    assert "SourceHanSansSC-Regular.otf" in linux_candidates


def test_font_file_candidates_tolerate_missing_directories(tmp_path):
    missing = tmp_path / "does-not-exist"
    assert styling.font_file_candidates("linux", directories=[missing]) == []
    assert styling.font_file_candidates("darwin", directories=[missing]) == []


def test_fc_list_helper_swallows_missing_binary(monkeypatch):
    import subprocess
    import types

    monkeypatch.setattr(styling, "sys", types.SimpleNamespace(platform="linux"))

    def boom(*args, **kwargs):
        raise FileNotFoundError("fc-list")

    monkeypatch.setattr(subprocess, "run", boom)
    assert styling.fc_list_cjk_fonts() == {"families": [], "files": []}


def test_fc_list_helper_swallows_timeouts_and_parses_output(monkeypatch):
    import subprocess
    import types

    monkeypatch.setattr(styling, "sys", types.SimpleNamespace(platform="linux"))

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="fc-list", timeout=2)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert styling.fc_list_cjk_fonts() == {"families": [], "files": []}

    output = (
        "Noto Sans CJK SC,Noto Sans CJK TC|/usr/share/fonts/opentype/noto/"
        "NotoSansCJK-Regular.ttc\n"
        "WenQuanYi Zen Hei: file=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc\n"
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: types.SimpleNamespace(stdout=output)
    )
    discovered = styling.fc_list_cjk_fonts()
    assert "Noto Sans CJK SC" in discovered["families"]
    assert "WenQuanYi Zen Hei" in discovered["families"]
    assert any(path.endswith("NotoSansCJK-Regular.ttc") for path in discovered["files"])
    assert any(path.endswith("wqy-zenhei.ttc") for path in discovered["files"])


def test_legend_components_falls_back_to_qgs_legend_style(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    qgis_pkg = ModuleType("qgis")
    qgis_core = ModuleType("qgis.core")
    legacy_style = SimpleNamespace(Title="T", Group="G", Subgroup="S", SymbolLabel="L")
    qgis_core.Qgis = SimpleNamespace()  # QGIS <= 3.34 has no Qgis.LegendComponent
    qgis_core.QgsLegendStyle = legacy_style
    qgis_pkg.core = qgis_core
    monkeypatch.setitem(sys.modules, "qgis", qgis_pkg)
    monkeypatch.setitem(sys.modules, "qgis.core", qgis_core)

    assert layout._legend_components() is legacy_style

    modern = SimpleNamespace(Title="MT", Group="MG", Subgroup="MS", SymbolLabel="ML")
    qgis_core.Qgis = SimpleNamespace(LegendComponent=modern)
    assert layout._legend_components() is modern


# --- layout geometry -------------------------------------------------------
def test_mm_to_pixels_matches_dpi_math():
    assert layout.mm_to_pixels(89, 300) == 1051
    assert layout.mm_to_pixels(120, 600) == 2835
    assert layout.pixels_to_mm(1051, 300) == pytest.approx(89.0, abs=0.05)


def test_expected_pixel_size_for_nature_single():
    assert layout.expected_pixel_size(89, 120, 300) == (1051, 1417)
    assert layout.expected_pixel_size(89, 120, 600) == (2102, 2835)


@pytest.mark.parametrize(
    "box", [None, [1, 2, 3], [1, 2, 1, 4], [1, 2, math.inf, 4], [8, 1, 10, 9]]
)
def test_linked_details_reject_invalid_or_overflowing_extents(box):
    preset = load_presets(user_dir="").layout("atlas_detail_2")
    with pytest.raises(layout.LayoutError) as error:
        layout.resolve_panel_extents(
            preset,
            layout.map_cell_rects(preset),
            [0, 0, 10, 10],
            [None, box, [2, 2, 3, 3]],
        )
    assert error.value.code == "INVALID_PARAMETER"


def test_compare_presets_produce_expected_map_counts():
    library = load_presets(user_dir="")
    assert len(layout.map_cell_rects(library.layout("compare_2x1"))) == 2
    assert len(layout.map_cell_rects(library.layout("compare_2x2"))) == 4


def test_all_generated_rectangles_stay_within_page():
    library = load_presets(user_dir="")
    for name, preset in library.layouts.items():
        for rect in layout.map_cell_rects(preset):
            assert layout.rect_within_page(rect, preset), (name, rect)
        legend = layout.legend_rect(preset)
        if legend["width_mm"] > 0:
            assert layout.rect_within_page(legend, preset), (name, legend)
        title = layout.title_rect(preset)
        assert layout.rect_within_page(title, preset), (name, title)


def test_m4_multi_panel_presets_leave_room_for_panel_labels():
    library = load_presets(user_dir="")
    for name in (
        "elsevier_compare_2x1",
        "agu_compare_2x2",
        "cn_journal_compare_2x1",
    ):
        preset = library.layout(name)
        for rect in layout.map_cell_rects(preset):
            badge = layout.panel_label_rect(
                rect, "d", font_pt=preset.panel_label_pt
            )
            assert badge["width_mm"] < rect["width_mm"] * 0.5
            assert badge["height_mm"] < rect["height_mm"] * 0.3


def test_comparison_maps_do_not_overlap():
    preset = load_presets(user_dir="").layout("compare_2x1")
    left, right = layout.map_cell_rects(preset)
    assert left["x_mm"] + left["width_mm"] <= right["x_mm"]


def test_fit_extent_to_aspect_matches_frame_ratio():
    width_mm, height_mm = 100.0, 50.0
    extent = layout.fit_extent_to_aspect(
        [0, 0, 10, 10], width_mm, height_mm, padding=0.0
    )
    aspect = (extent[2] - extent[0]) / (extent[3] - extent[1])
    assert aspect == pytest.approx(width_mm / height_mm)
    # centre preserved
    assert (extent[0] + extent[2]) / 2 == pytest.approx(5.0)
    assert (extent[1] + extent[3]) / 2 == pytest.approx(5.0)


def test_fit_extent_handles_degenerate_point_extent():
    extent = layout.fit_extent_to_aspect([116.4, 39.9, 116.4, 39.9], 89, 120)
    assert extent[2] > extent[0]
    assert extent[3] > extent[1]
    assert all(math.isfinite(value) for value in extent)


def test_nice_interval_returns_round_values():
    assert layout.nice_interval(30, 6) == 5.0
    assert layout.nice_interval(1.2, 5) == 0.25
    assert layout.nice_interval(0, 5) == 1.0


def test_grid_dimensions_for_compare_presets():
    library = load_presets(user_dir="")
    assert layout.grid_dimensions(library.layout("compare_2x2")) == (2, 2)
    assert layout.grid_dimensions(library.layout("standard_a4_landscape")) == (1, 1)


def test_scale_bar_area_leaves_room_for_annotations():
    library = load_presets(user_dir="")
    preset = library.layout("nature_single")
    rect = layout.map_cell_rects(preset)[0]
    margin = preset.margins_mm
    # Outside-frame labels need a real gutter on all four sides.
    assert rect["x_mm"] > margin["left"]
    assert rect["y_mm"] > margin["top"]


# --- panel labels ---------------------------------------------------------
def test_resolve_panel_labels_from_preset_and_overrides():
    library = load_presets(user_dir="")
    preset = library.layout("agu_compare_2x2")
    assert layout.resolve_panel_labels(preset) == ("a", "b", "c", "d")
    assert layout.resolve_panel_labels(preset, ["A", "B", "C", "D"]) == (
        "A",
        "B",
        "C",
        "D",
    )
    assert layout.resolve_panel_labels(preset, "A;B,C") == ("A", "B", "C")
    assert layout.resolve_panel_labels(library.layout("elsevier_single")) == ()
    assert layout.resolve_panel_labels(
        library.layout("cn_journal_compare_2x1")
    ) == ("(a)", "(b)")


def test_resolve_panel_labels_truncates_to_map_count():
    preset = load_presets(user_dir="").layout("elsevier_compare_2x1")
    assert layout.resolve_panel_labels(preset, ["a", "b", "c"]) == ("a", "b")
    with pytest.raises(layout.LayoutError):
        layout.resolve_panel_labels(preset, object())


def test_panel_label_rect_stays_inside_cell_and_clear_of_north_arrow():
    library = load_presets(user_dir="")
    for name in (
        "elsevier_compare_2x1",
        "agu_compare_2x2",
        "cn_journal_compare_2x1",
    ):
        preset = library.layout(name)
        for rect in layout.map_cell_rects(preset):
            badge = layout.panel_label_rect(rect, "a", font_pt=preset.panel_label_pt)
            assert badge["x_mm"] > rect["x_mm"]
            assert badge["y_mm"] > rect["y_mm"]
            assert badge["x_mm"] + badge["width_mm"] < rect["x_mm"] + rect["width_mm"]
            assert badge["y_mm"] + badge["height_mm"] < rect["y_mm"] + rect["height_mm"]
            right_gap = (
                rect["width_mm"] - (badge["x_mm"] - rect["x_mm"]) - badge["width_mm"]
            )
            assert right_gap > rect["width_mm"] * 0.45


def test_panel_label_rect_handles_long_and_cjk_labels():
    rect = {"x_mm": 10.0, "y_mm": 20.0, "width_mm": 60.0, "height_mm": 40.0}
    for text in ("a", "A", "(a)", "\u5c40\u90e8", "panel"):
        badge = layout.panel_label_rect(rect, text, font_pt=9.0)
        assert badge["width_mm"] > 0
        assert badge["width_mm"] <= 60.0 * 0.45 + 1e-6
        assert badge["height_mm"] > 0


# --- ISSUE-044: per-panel layers, legend, badge, aspect --------------------
def test_resolve_panel_layer_indices_from_layer_panel_keys():
    specs = [
        {"path": "batlow.geojson", "name": "Batlow", "panel": 0},
        {"path": "vik.geojson", "name": "Vik", "panel": 1},
    ]
    assert layout.resolve_panel_layer_indices(specs, panel_count=2) == [[0], [1]]


def test_resolve_panel_layer_indices_accepts_labels_and_shared_layers():
    specs = [
        {"path": "basemap.geojson", "name": "Basemap"},
        {"path": "a.geojson", "name": "Panel A", "panel": "a"},
        {"path": "b.geojson", "name": "Panel B", "panel": ["b"]},
    ]
    assert layout.resolve_panel_layer_indices(
        specs, panel_count=2, panel_labels=("a", "b")
    ) == [[0, 1], [0, 2]]


def test_resolve_panel_layer_indices_explicit_panel_layers_is_exact():
    specs = [
        {"path": "shared.geojson", "name": "Shared"},
        {"path": "one.geojson", "name": "One"},
        {"path": "two.geojson", "name": "Two"},
    ]
    # Explicit lists are exact: the shared layer appears in neither panel.
    assert layout.resolve_panel_layer_indices(
        specs, panel_count=2, panel_layers=[[1], ["two"]]
    ) == [[1], [2]]


def test_resolve_panel_layer_indices_defaults_to_no_assignment():
    specs = [{"path": "a.geojson"}, {"path": "b.geojson"}]
    assert layout.resolve_panel_layer_indices(specs, panel_count=2) == []


def test_resolve_panel_layer_indices_rejects_unknown_panels_and_layers():
    specs = [{"path": "a.geojson", "name": "A"}]
    with pytest.raises(layout.LayoutError) as excinfo:
        layout.resolve_panel_layer_indices(
            [{"path": "a.geojson", "panel": 3}], panel_count=2
        )
    assert excinfo.value.code == "INVALID_PANEL_LAYER"
    with pytest.raises(layout.LayoutError):
        layout.resolve_panel_layer_indices(
            specs, panel_count=2, panel_layers=[["missing"]]
        )
    with pytest.raises(layout.LayoutError):
        layout.resolve_panel_layer_indices(
            specs, panel_count=1, panel_layers=[[0], [0]]
        )


def test_elsevier_compare_preset_keeps_layers_in_one_column_each():
    preset = load_presets(user_dir="").layout("elsevier_compare_2x1")
    assert preset.legend["split_layer"] is False
    # Two layers of six classes -> two columns, 46 mm is enough at the compact
    # symbol size so nothing is clipped.
    assert int(preset.legend["columns"]) == 2
    assert float(preset.legend["min_height_mm"]) >= 42
    assert float(preset.legend["symbol_height_mm"]) <= 3.2


def test_dense_bottom_legends_do_not_split_layers():
    library = load_presets(user_dir="")
    for name in (
        "elsevier_double",
        "elsevier_compare_2x1",
        "cn_journal_double",
    ):
        preset = library.layout(name)
        legend = preset.legend
        assert legend["position"] == "bottom", name
        assert legend["split_layer"] is False, name
        # One column per layer means columns == number of legend layers (2).
        assert int(legend["columns"]) == 2, name
        rect = layout.legend_rect(preset)
        assert rect["height_mm"] >= 36, name
        assert layout.rect_within_page(rect, preset), name


def test_panel_badge_is_compact_and_centred_in_the_frame_corner():
    preset = load_presets(user_dir="").layout("elsevier_compare_2x1")
    for rect in layout.map_cell_rects(preset):
        badge = layout.panel_label_rect(rect, "a", font_pt=preset.panel_label_pt)
        assert badge["width_mm"] <= 4.6
        assert badge["height_mm"] <= 4.8
        # Inside the frame with a small, deliberate inset.
        assert badge["x_mm"] - rect["x_mm"] <= 2.2
        assert badge["y_mm"] - rect["y_mm"] <= 2.2


def test_m4_geographic_extent_fills_the_map_frame():
    library = load_presets(user_dir="")
    for name in (
        "elsevier_double",
        "elsevier_compare_2x1",
        "cn_journal_double",
    ):
        preset = library.layout(name)
        # Data spans 75-135 E / 20-53 N -> 60 x 33 deg (1.818:1).
        data_aspect = 60.0 / 33.0
        for rect in layout.map_cell_rects(preset):
            frame_aspect = rect["width_mm"] / rect["height_mm"]
            assert abs(frame_aspect - data_aspect) < 0.06, (name, frame_aspect)
        assert preset.map.get("extent_padding") == 0.0, name


def test_scale_bar_presets_are_compact():
    library = load_presets(user_dir="")
    for name in (
        "elsevier_double",
        "elsevier_compare_2x1",
        "cn_journal_double",
    ):
        scale = library.layout(name).scale_bar
        assert float(scale["height_mm"]) <= 2.2, name
        assert float(scale["label_bar_space_mm"]) <= 1.1, name
        assert float(scale["box_content_space_mm"]) <= 0.5, name
        assert int(scale["background_alpha"]) <= 215, name


# --- compliance + exports --------------------------------------------------
def test_visible_footer_rect_is_inside_the_page():
    library = load_presets(user_dir="")
    preset = library.layout("cn_journal_double")
    assert preset.footer.get("visible") is True
    rect = layout.footer_rect(preset)
    assert rect["height_mm"] > 0
    assert layout.rect_within_page(rect, preset)


def test_presets_without_visible_footer_return_zero_height():
    preset = load_presets(user_dir="").layout("elsevier_double")
    assert layout.footer_rect(preset)["height_mm"] == 0.0


def test_compliance_notice_for_china_bbox():
    notice = layout.compliance_notice([73, 3.5, 135.5, 53.8])
    assert notice is not None
    assert notice["code"] == "CHINA_MAP_COMPLIANCE"
    assert notice["severity"] == "info"
    assert "\u5ba1\u56fe\u53f7" in notice["message"]
    assert len(notice["requirements"]) >= 3


def test_compliance_notice_absent_outside_china():
    assert layout.compliance_notice([-120, 30, -100, 45]) is None
    assert layout.compliance_notice(None) is None


def test_bbox_intersects_china_handles_partial_and_invalid():
    assert layout.bbox_intersects_china([120, 20, 130, 30])
    assert layout.bbox_intersects_china([100, 30, 110, 40])
    assert not layout.bbox_intersects_china([0, 0, 10, 10])
    assert not layout.bbox_intersects_china([10, 10, 0, 0])


def test_normalize_formats_accepts_tif_alias_and_dedupes():
    assert layout.normalize_formats(["PNG", "tif", "pdf", "svg", "png"]) == [
        "png",
        "tiff",
        "pdf",
        "svg",
    ]
    assert layout.normalize_formats("png,pdf") == ["png", "pdf"]
    with pytest.raises(layout.LayoutError) as excinfo:
        layout.normalize_formats(["jpeg"])
    assert excinfo.value.code == "UNSUPPORTED_EXPORT_FORMAT"


def test_format_suffix_maps_tiff_to_tif():
    assert layout.format_suffix("tiff") == ".tif"
    assert layout.format_suffix("png") == ".png"


def test_layer_label_cleans_technical_names():
    assert layout.layer_label("roads_2023") == "Roads 2023"
    assert layout.layer_label("CITIES.shp") == "Cities"
    assert layout.layer_label("\u5317\u4eac\u5e02_POI") == "\u5317\u4eac\u5e02 POI"
    assert layout.layer_label("") == ""


def test_safe_filename_strips_illegal_characters():
    assert layout.safe_filename("a/b:c*?.png") == "a_b_c_.png"
    assert layout.safe_filename("") == "map"


def test_style_layer_module_has_no_module_level_qgis_imports():
    source = Path(styling.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("qgis")
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("qgis")


def test_layout_module_has_no_module_level_qgis_imports():
    source = Path(layout.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("qgis")
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("qgis")


def test_styling_and_layout_modules_never_print_to_stdout():
    for module in (styling, layout):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "sys.stdout" not in source
        assert "print(" not in source


def test_styling_error_is_structured():
    error = styling.StylingError("boom", code="INVALID_BAND", details={"band": 9})
    assert error.code == "INVALID_BAND"
    assert error.details == {"band": 9}


def test_blank_image_thresholds_are_documented_constants():
    # inspect_png() itself needs PyQGIS, but its acceptance thresholds are pure
    # data and must stay conservative enough to catch an all-white page.
    assert layout.MIN_IMAGE_UNIQUE_COLORS >= 3
    assert 0 < layout.MIN_INK_FRACTION < 0.01
    assert layout.EXPORT_FORMATS == ("png", "tiff", "pdf", "svg")
    assert layout.IMAGE_FORMATS == ("png", "tiff")


def test_map_extent_for_preserves_projected_metre_coordinates():
    preset = load_presets(user_dir="").layout("cn_journal_double")
    rect = layout.map_cell_rects(preset)[0]
    proj_bbox = [38292554.0, 2881630.0, 38525100.0, 3172365.0]
    fitted = layout._map_extent_for(rect, preset, None, proj_bbox)
    assert fitted[0] <= proj_bbox[0] < proj_bbox[2] <= fitted[2]
    assert fitted[1] <= proj_bbox[1] < proj_bbox[3] <= fitted[3]
    assert fitted[0] > 30_000_000.0


def test_normalize_paletted_classes_supports_list_and_mapping():
    palette = ("#0284C7", "#CBD5E1", "#1E3A8A")
    from_list = styling.normalize_paletted_classes(
        [
            {"value": 0, "color": "#0284C7", "label": "Water"},
            {"value": 1, "label": "Low"},
        ],
        palette,
    )
    assert from_list[0] == {"value": 0, "color": "#0284C7", "label": "Water"}
    assert from_list[1]["value"] == 1 and from_list[1]["label"] == "Low"
    assert from_list[1]["color"].startswith("#")

    from_dict = styling.normalize_paletted_classes({"0": "Zero", "2": "Two"}, palette)
    assert [item["value"] for item in from_dict] == [0, 2]
    assert [item["label"] for item in from_dict] == ["Zero", "Two"]

    with pytest.raises(styling.StylingError):
        styling.normalize_paletted_classes([], palette)
