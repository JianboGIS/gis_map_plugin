"""Unit tests for the externalized cartography preset loader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gismap_mcp.utils import presets
from gismap_mcp.utils.presets import (
    PresetError,
    layout_preset,
    load_presets,
    palette_colors,
)


BUILTIN_LAYOUTS = {
    "journal_compact",
    "journal_study_area",
    "journal_detail_pair",
    "journal_series_2",
    "journal_series_3",
    "journal_series_4",
    "journal_series_6",
    "journal_statistics",
    "atlas_detail_2",
    "atlas_compare_2x2",
    "standard_a4_landscape",
    "standard_a4_portrait",
    "compare_2x1",
    "compare_2x2",
    "nature_single",
    "nature_1_5col",
    "nature_double",
    "science_single",
    "science_double",
    "ieee_single",
    "ieee_double",
    "elsevier_single",
    "elsevier_1_5col",
    "elsevier_double",
    "elsevier_compare_2x1",
    "elsevier_compare_2x1_portrait",
    "agu_single",
    "agu_double",
    "agu_compare_2x2",
    "cn_journal_single",
    "cn_journal_double",
    "cn_journal_double_portrait",
    "cn_journal_compare_2x1",
    "cn_journal_compare_2x1_portrait",
}

CRAMERI_PALETTES = {
    "crameri_batlow",
    "crameri_roma",
    "crameri_vik",
    "crameri_lajolla",
    "crameri_oslo",
    "crameri_bamako",
}


def test_builtin_palettes_include_publication_ramps():
    library = load_presets(user_dir="")
    expected = {
        "viridis",
        "cividis",
        "plasma",
        "magma",
        "brewer_ylgnbu",
        "brewer_ylorrd",
        "brewer_rdbu",
        "brewer_set2",
        "okabe_ito",
        "terrain_dem",
    }
    assert expected.issubset(library.palettes)
    for name in expected:
        palette = library.palette(name)
        assert len(palette.colors) >= 5
        assert all(color.startswith("#") for color in palette.colors)
        assert palette.source == "builtin"


def test_builtin_layout_presets_cover_generic_and_academic():
    library = load_presets(user_dir="")
    assert BUILTIN_LAYOUTS == set(library.layouts)
    assert library.layout("compare_2x1").map_count == 2
    assert library.layout("compare_2x2").map_count == 4


@pytest.mark.parametrize(
    "name,width_mm,height_mm",
    [
        ("nature_single", 89.0, 120.0),
        ("nature_1_5col", 120.0, 150.0),
        ("nature_double", 183.0, 150.0),
        ("science_single", 55.0, 75.0),
        ("science_double", 120.0, 150.0),
        ("ieee_single", 88.9, 70.0),
        ("ieee_double", 181.9, 120.0),
    ],
)
def test_academic_presets_have_expected_column_widths(name, width_mm, height_mm):
    preset = load_presets(user_dir="").layout(name)
    assert preset.width_mm == pytest.approx(width_mm)
    assert preset.height_mm == pytest.approx(height_mm)
    assert preset.category == "academic"


def test_each_preset_specifies_fonts_margins_dpi_and_elements():
    library = load_presets(user_dir="")
    for name, preset in library.layouts.items():
        assert preset.dpi >= 300, name
        for key in ("title_pt", "legend_pt", "label_pt", "grid_pt"):
            assert preset.fonts.get(key, 0) > 0, (name, key)
        assert set(preset.margins_mm) == {"top", "right", "bottom", "left"}
        payload = preset.as_dict()
        for element in ("title", "legend", "north_arrow", "scale_bar", "grid"):
            assert isinstance(payload[element], dict) and payload[element], (
                name,
                element,
            )


def test_nature_single_supports_300_and_600_dpi():
    preset = layout_preset("nature_single", load_presets(user_dir=""))
    assert 300 in preset.dpi_options
    assert 600 in preset.dpi_options


def test_crameri_scientific_colour_maps_and_lulc_palette():
    library = load_presets(user_dir="")
    for name in CRAMERI_PALETTES:
        palette = library.palette(name)
        assert palette.source == "builtin"
        assert palette.colorblind_friendly is True
        assert len(palette.colors) >= 9
        assert all(
            len(color) == 7 and color.startswith("#") for color in palette.colors
        )
    assert library.palette("crameri_batlow").kind == "sequential"
    assert library.palette("crameri_roma").kind == "diverging"
    assert library.palette("crameri_vik").kind == "diverging"
    assert library.palette("crameri_lajolla").kind == "sequential"
    assert library.palette("crameri_oslo").kind == "sequential"
    assert library.palette("crameri_bamako").kind == "sequential"
    lulc = library.palette("lulc_standard")
    assert lulc.kind in {"qualitative", "categorical"}
    assert len(lulc.colors) >= 8


def test_all_fourteen_original_palettes_are_intact():
    library = load_presets(user_dir="")
    original = {
        "viridis": "#440154",
        "cividis": "#00224e",
        "plasma": "#0d0887",
        "magma": "#000004",
        "inferno": "#000004",
        "brewer_ylgnbu": "#ffffd9",
        "brewer_ylorrd": "#ffffcc",
        "brewer_rdbu": "#67001f",
        "brewer_set2": "#66c2a5",
        "brewer_paired": "#a6cee3",
        "okabe_ito": "#000000",
        "terrain_dem": "#006837",
        "greys": "#ffffff",
        "brewer_spectral": "#9e0142",
    }
    for name, first in original.items():
        palette = library.palette(name)
        assert palette.source == "builtin"
        assert palette.colors[0].lower() == first.lower(), name


@pytest.mark.parametrize(
    "name,width_mm,dpi_options,title_pt",
    [
        ("elsevier_single", 90.0, (300, 500), 9.0),
        ("elsevier_1_5col", 140.0, (300, 500), 9.0),
        ("elsevier_double", 190.0, (300, 500), 9.0),
        ("elsevier_compare_2x1", 190.0, (300, 500), 9.0),
        ("agu_single", 95.0, (300, 600), 9.0),
        ("agu_double", 190.0, (300, 600), 9.0),
        ("agu_compare_2x2", 190.0, (300, 600), 9.0),
        ("cn_journal_single", 80.0, (300, 600), 8.0),
        ("cn_journal_double", 165.0, (300, 600), 9.0),
        ("cn_journal_compare_2x1", 165.0, (300, 600), 9.0),
    ],
)
def test_m4_journal_presets_have_exact_widths_and_dpi(
    name, width_mm, dpi_options, title_pt
):
    preset = load_presets(user_dir="").layout(name)
    assert preset.width_mm == pytest.approx(width_mm)
    assert preset.dpi_options == dpi_options
    assert preset.fonts["title_pt"] == pytest.approx(title_pt)
    assert preset.fonts["legend_pt"] > 0


def test_m4_journal_categories_and_panel_labels():
    library = load_presets(user_dir="")
    assert library.layout("elsevier_single").category == "elsevier"
    assert library.layout("agu_compare_2x2").category == "agu"
    assert library.layout("cn_journal_double").category == "china"
    assert library.layout("elsevier_compare_2x1").panel_labels == ("a", "b")
    assert library.layout("agu_compare_2x2").panel_labels == ("a", "b", "c", "d")
    assert library.layout("cn_journal_compare_2x1").panel_labels == ("(a)", "(b)")
    assert library.layout("agu_compare_2x2").map_count == 4
    assert library.layout("elsevier_compare_2x1").map_count == 2
    assert library.layout("cn_journal_compare_2x1").map_count == 2


def test_panel_label_override_is_normalised_in_layout_json(tmp_path):
    (tmp_path / "layout_presets.json").write_text(
        json.dumps(
            {
                "presets": {
                    "custom_2x1": {
                        "label": "Custom two panel",
                        "category": "custom",
                        "page": {"width_mm": 190, "height_mm": 100},
                        "margins_mm": 4,
                        "dpi": 300,
                        "fonts": {
                            "title_pt": 9,
                            "legend_pt": 7,
                            "label_pt": 7,
                            "grid_pt": 5,
                        },
                        "columns": 2,
                        "rows": 1,
                        "panel_labels": ["A", "B"],
                        "panel_label_pt": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    preset = load_presets(user_dir=tmp_path).layout("custom_2x1")
    assert preset.panel_labels == ("A", "B")
    assert preset.panel_label_pt == 10.0


def test_user_palette_overrides_same_name_and_adds_new(tmp_path):
    (tmp_path / "palettes.json").write_text(
        json.dumps(
            {
                "palettes": {
                    "viridis": {"colors": ["#000000", "#FFFFFF"], "label": "Mine"},
                    "corporate": {"colors": ["#123456", "#ABCDEF"]},
                }
            }
        ),
        encoding="utf-8",
    )
    library = load_presets(user_dir=tmp_path)
    assert library.palette("viridis").source == "user"
    assert library.palette("viridis").colors == ("#000000", "#FFFFFF")
    assert library.palette("corporate").source == "user"
    # Built-ins that are not overridden are still merged in.
    assert library.palette("okabe_ito").source == "builtin"


def test_user_layout_override_and_extra_layout(tmp_path):
    (tmp_path / "layout_presets.json").write_text(
        json.dumps(
            {
                "presets": {
                    "nature_single": {
                        "label": "My Nature",
                        "category": "academic",
                        "page": {"width_mm": 90, "height_mm": 120},
                        "margins_mm": {"top": 1, "right": 1, "bottom": 1, "left": 1},
                        "dpi": 600,
                        "fonts": {
                            "title_pt": 9,
                            "legend_pt": 6,
                            "label_pt": 6,
                            "grid_pt": 5,
                        },
                        "columns": 1,
                        "rows": 1,
                    },
                    "lab_poster": {
                        "label": "Lab poster",
                        "category": "custom",
                        "page": {"width_mm": 400, "height_mm": 300},
                        "margins_mm": 10,
                        "dpi": 300,
                        "fonts": {
                            "title_pt": 28,
                            "legend_pt": 12,
                            "label_pt": 12,
                            "grid_pt": 10,
                        },
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    library = load_presets(user_dir=tmp_path)
    preset = library.layout("nature_single")
    assert preset.source == "user"
    assert preset.width_mm == 90
    assert preset.dpi == 600
    assert library.layout("lab_poster").category == "custom"
    assert library.layout("standard_a4_landscape").source == "builtin"


def test_env_var_presets_dir_is_used(tmp_path, monkeypatch):
    (tmp_path / "palettes.json").write_text(
        json.dumps({"palettes": {"envpalette": {"colors": ["#111111", "#222222"]}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv(presets.ENV_PRESETS_DIR, str(tmp_path))
    library = load_presets()
    assert library.user_dir == tmp_path
    assert "envpalette" in library.palettes


def test_missing_user_dir_is_not_an_error(tmp_path):
    library = load_presets(user_dir=tmp_path / "does-not-exist")
    assert library.user_dir is None
    assert set(library.layouts) == BUILTIN_LAYOUTS


def test_custom_qpt_templates_are_discovered(tmp_path):
    (tmp_path / "lab_poster.qpt").write_text("<Layout/>", encoding="utf-8")
    library = load_presets(user_dir=tmp_path)
    resolved = library.qpt("lab_poster.qpt")
    assert resolved == (tmp_path / "lab_poster.qpt").resolve()
    assert library.qpt("lab_poster") == resolved


def test_unknown_names_raise_structured_errors(tmp_path):
    library = load_presets(user_dir=tmp_path)
    with pytest.raises(PresetError) as palette_error:
        library.palette("not-a-palette")
    assert palette_error.value.code == "UNKNOWN_PALETTE"
    assert "viridis" in palette_error.value.details["available"]

    with pytest.raises(PresetError) as layout_error:
        library.layout("not-a-layout")
    assert layout_error.value.code == "UNKNOWN_LAYOUT_PRESET"

    with pytest.raises(PresetError) as qpt_error:
        library.qpt("not-a-template")
    assert qpt_error.value.code == "UNKNOWN_QPT_TEMPLATE"


def test_invalid_palette_json_is_rejected(tmp_path):
    (tmp_path / "palettes.json").write_text(
        json.dumps({"palettes": {"broken": {"colors": ["#FFFFFF"]}}}), encoding="utf-8"
    )
    with pytest.raises(PresetError) as excinfo:
        load_presets(user_dir=tmp_path)
    assert excinfo.value.code == "PRESET_JSON_ERROR"


def test_invalid_layout_json_is_rejected(tmp_path):
    (tmp_path / "layout_presets.json").write_text(
        json.dumps({"presets": {"broken": {"page": {"width_mm": 0, "height_mm": 10}}}}),
        encoding="utf-8",
    )
    with pytest.raises(PresetError) as excinfo:
        load_presets(user_dir=tmp_path)
    assert excinfo.value.code == "PRESET_JSON_ERROR"


def test_palette_colors_helper():
    colors = palette_colors("okabe_ito", load_presets(user_dir=""))
    assert colors[0] == "#000000"
    assert len(colors) >= 8


def test_builtin_templates_ship_json_files():
    templates = Path(presets.PACKAGE_TEMPLATES_DIR)
    assert (templates / "palettes.json").is_file()
    assert (templates / "layout_presets.json").is_file()
    assert (templates / "crs_zones.json").is_file()


def test_grid_annotation_expressions_use_real_degree_sign():
    library = load_presets(user_dir="")
    for name, preset in library.layouts.items():
        expression = preset.grid.get("annotation_expression", "")
        if preset.grid.get("annotation_format") == "custom" and expression:
            assert "\u00b0" in expression, (name, expression)
            assert "?" not in expression, (name, expression)


def test_preset_json_files_are_utf8_without_ascii_escapes():
    templates = Path(presets.PACKAGE_TEMPLATES_DIR)
    for name in ("palettes.json", "layout_presets.json"):
        raw = (templates / name).read_bytes()
        assert b"\\u" not in raw, f"{name} contains escaped unicode"
        raw.decode("utf-8")


def test_preset_loader_has_no_pyqgis_imports():
    import ast

    source = Path(presets.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("qgis")
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("qgis")
