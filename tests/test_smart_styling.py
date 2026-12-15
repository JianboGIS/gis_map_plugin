"""Unit tests for smart styling validation, Chinese legend formatting,
and tiny-polygon strokes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gismap_mcp.backends.base import QGISBackend
from gismap_mcp.qgis_worker import styling, styling_breaks, styling_validation
from gismap_mcp.server import create_server
from gismap_mcp.utils.presets import load_presets


class _FakeBackend(QGISBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def execute(self, action: str, params: dict) -> dict:
        self.calls.append((action, params))
        if action == "style_layer":
            return {"input_path": params["input_path"], "style": params["style"]}
        if action == "create_map_layout":
            return {"project_path": params["project_path"]}
        return {}

    def close(self) -> None:
        pass


def _tool(server, name: str):
    return server._tool_manager._tools[name]


def _geojson(tmp_path: Path, name: str = "demo.geojson") -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"pop": 10000},
                        "geometry": {"type": "Point", "coordinates": [116.4, 39.9]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# Unified validation & typo suggestions
# ---------------------------------------------------------------------------
def test_misspelled_parameters_give_actionable_suggestions():
    lib = load_presets(user_dir="")
    with pytest.raises(styling.StylingError) as excinfo:
        styling_validation.validate_style_spec(
            {"renderer": "graduated", "field": "pop", "pallete": "viridis"},
            library=lib,
        )
    assert excinfo.value.code == "UNKNOWN_PARAMETER"
    assert "palette" in str(excinfo.value)
    assert "palette" in excinfo.value.details["suggestions"]

    with pytest.raises(styling.StylingError) as excinfo2:
        styling_validation.validate_style_spec(
            {"renderer": "single", "labels": {"field": "name", "haloo": True}},
            library=lib,
        )
    assert excinfo2.value.code == "UNKNOWN_PARAMETER"
    assert "halo" in excinfo2.value.details["suggestions"]

    with pytest.raises(styling.StylingError) as excinfo3:
        styling_validation.validate_style_spec(
            {"renderer": "graduated", "field": "pop", "palette": "virdis"},
            library=lib,
        )
    assert excinfo3.value.code == "UNKNOWN_PALETTE"
    assert "viridis" in excinfo3.value.details["suggestions"]

    with pytest.raises(styling.StylingError) as excinfo4:
        styling_validation.validate_style_spec(
            {"renderer": "graduated", "field": "pop", "color_space": "lab"},
            library=lib,
        )
    assert excinfo4.value.code == "INVALID_PARAMETER"
    assert "cielab" in excinfo4.value.details["suggestions"]


@pytest.mark.parametrize(
    "bad_style,expected_code",
    [
        (
            {"renderer": "graduated", "field": "pop", "classes": True},
            "INVALID_PARAMETER",
        ),
        ({"renderer": "graduated", "field": "pop", "classes": 1}, "INVALID_PARAMETER"),
        ({"renderer": "graduated", "field": "pop", "classes": 99}, "INVALID_PARAMETER"),
        ({"renderer": "single", "stroke_width": -0.5}, "INVALID_PARAMETER"),
        ({"renderer": "single", "size": 0}, "INVALID_PARAMETER"),
        ({"renderer": "single", "opacity": float("nan")}, "INVALID_PARAMETER"),
        ({"renderer": "pseudocolor", "min_value": 10}, "INVALID_PARAMETER"),
        (
            {"renderer": "pseudocolor", "min_value": 50, "max_value": 10},
            "INVALID_PARAMETER",
        ),
        (
            {
                "renderer": "pseudocolor",
                "stretch": "log",
                "min_value": 0,
                "max_value": 10,
            },
            "INVALID_PARAMETER",
        ),
        (
            {
                "renderer": "graduated",
                "field": "pop",
                "mode": "custom",
                "breaks": [10, 5],
            },
            "INVALID_BREAKS",
        ),
        (
            {
                "renderer": "graduated",
                "field": "pop",
                "mode": "jenks",
                "breaks": [0, 5, 10],
            },
            "INVALID_PARAMETER",
        ),
        ({"renderer": "graduated"}, "INVALID_PARAMETER"),
        ({"renderer": "bivariate", "fields": ["a", "a"]}, "INVALID_PARAMETER"),
        ({"renderer": "paletted"}, "INVALID_PARAMETER"),
    ],
)
def test_illegal_values_and_missing_required_fields_are_rejected(
    bad_style, expected_code
):
    lib = load_presets(user_dir="")
    with pytest.raises(styling.StylingError) as excinfo:
        styling_validation.validate_style_spec(bad_style, library=lib)
    assert excinfo.value.code == expected_code


# ---------------------------------------------------------------------------
# Diverging / ratio semantics & overridable risk warnings
# ---------------------------------------------------------------------------
def test_diverging_and_ratio_conflict_and_center_validation():
    lib = load_presets(user_dir="")
    with pytest.raises(styling.StylingError) as excinfo:
        styling_validation.validate_style_spec(
            {
                "renderer": "graduated",
                "field": "diff",
                "semantics": "diverging",
                "palette": "viridis",
            },
            library=lib,
        )
    assert excinfo.value.code == "PALETTE_SEMANTIC_CONFLICT"
    assert "crameri_vik" in excinfo.value.details["suggested_palettes"]

    with pytest.raises(styling.StylingError) as excinfo2:
        styling_validation.validate_style_spec(
            {
                "renderer": "pseudocolor",
                "semantics": "ratio",
                "palette": "crameri_batlow",
            },
            library=lib,
        )
    assert excinfo2.value.code == "PALETTE_SEMANTIC_CONFLICT"

    with pytest.raises(styling.StylingError) as excinfo3:
        styling_validation.validate_style_spec(
            {
                "renderer": "pseudocolor",
                "semantics": "ratio",
                "palette": "brewer_rdbu",
                "center": 0,
            },
            library=lib,
        )
    assert excinfo3.value.code == "INVALID_CENTER"

    ok = styling_validation.validate_style_spec(
        {
            "renderer": "pseudocolor",
            "semantics": "ratio",
            "palette": "brewer_rdbu",
            "min_value": 0.2,
            "max_value": 3.0,
        },
        library=lib,
    )
    assert ok.semantics == "ratio"
    assert ok.center == 1.0
    assert ok.warnings == []

    custom = styling_validation.validate_style_spec(
        {
            "renderer": "graduated",
            "field": "idx",
            "semantics": "diverging",
            "center": 50,
            "palette": "crameri_roma",
            "breaks": [10, 30, 50, 70, 90],
        },
        library=lib,
    )
    assert custom.center == 50.0
    assert custom.warnings == []


def test_uncertain_risk_warnings_can_be_overridden_or_enforced_strict():
    lib = load_presets(user_dir="")
    base_style = {
        "renderer": "pseudocolor",
        "semantics": "diverging",
        "center": 0,
        "palette": "crameri_vik",
        "min_value": 10,
        "max_value": 80,
    }
    res = styling_validation.validate_style_spec(base_style, library=lib)
    codes = [w["code"] for w in res.warnings]
    assert "CENTER_OUTSIDE_RANGE" in codes

    with pytest.raises(styling.StylingError) as strict_exc:
        styling_validation.validate_style_spec(
            {**base_style, "strict": True}, library=lib
        )
    assert strict_exc.value.code == "STYLING_WARNING_AS_ERROR"

    overridden = styling_validation.validate_style_spec(
        {**base_style, "strict": True, "override_warnings": ["CENTER_OUTSIDE_RANGE"]},
        library=lib,
    )
    assert overridden.warnings == []
    assert overridden.overridden_warnings == ["CENTER_OUTSIDE_RANGE"]

    overridden_all = styling_validation.validate_style_spec(
        {**base_style, "strict": True, "override_warnings": True},
        library=lib,
    )
    assert overridden_all.warnings == []


def test_centered_palette_colors_split_around_center():
    lib = load_presets(user_dir="")
    pal = lib.palette("brewer_rdbu")
    breaks = [-10.0, -5.0, 0.0, 20.0, 40.0, 60.0]
    colors = styling_breaks.centered_palette_colors(pal, breaks, 0.0, space="cielab")
    assert len(colors) == 5
    # Low classes stay on the red anchor side; high classes stay on the blue side.
    assert colors[0] == "#67001F"
    assert colors[-1] == "#053061"
    assert colors[1] != colors[2]


# ---------------------------------------------------------------------------
# Chinese legend number formatting (万 / 亿)
# ---------------------------------------------------------------------------
def test_chinese_legend_formatting_unified_scale_and_no_duplicates():
    # Backward compatibility by default
    assert styling_breaks.break_labels([0, 12.5, 1000]) == ["0 - 12.5", "12.5 - 1,000"]

    # Unified 万 magnitude even when smallest non-zero break is < 10,000
    orig = [0.0, 5000.0, 15000.0, 80000.0]
    labels_wan = styling_breaks.break_labels(orig, number_format="zh")
    assert labels_wan == ["0 - 0.5万", "0.5万 - 1.5万", "1.5万 - 8万"]
    assert orig == [0.0, 5000.0, 15000.0, 80000.0]

    # Unified 亿 magnitude across tens of millions and hundreds of millions
    labels_yi = styling_breaks.break_labels(
        [0, 50_000_000, 120_000_000, 300_000_000], number_format="zh"
    )
    assert labels_yi == ["0 - 0.5亿", "0.5亿 - 1.2亿", "1.2亿 - 3亿"]

    # Adaptive precision avoids duplicate class labels on close breaks
    close_breaks = [10_000.0, 10_040.0, 10_080.0, 12_000.0]
    close_labels = styling_breaks.break_labels(close_breaks, number_format="zh")
    assert len(set(close_labels)) == len(close_labels)
    assert close_labels == ["1万 - 1.004万", "1.004万 - 1.008万", "1.008万 - 1.2万"]

    # Signed values and zero normalization
    signed, meta = styling_breaks.format_chinese_numbers(
        [-25_000.0, -0.0, 25_000.0, 100_000.0]
    )
    assert signed == ["-2.5万", "0", "2.5万", "10万"]
    assert meta["unit"] == "万"


# ---------------------------------------------------------------------------
# Tiny polygon stroke validation & expression generation
# ---------------------------------------------------------------------------
def test_tiny_polygon_stroke_config_and_expressions():
    with pytest.raises(styling.StylingError):
        styling_validation.normalize_tiny_polygon_stroke(
            {"min_size_mm": 0.5, "min_area_mm2": 1.0}
        )
    with pytest.raises(styling.StylingError):
        styling_validation.normalize_tiny_polygon_stroke({"unknown_opt": 1})

    cfg = styling_validation.normalize_tiny_polygon_stroke(
        {"min_size_mm": 0.8, "stroke_width_mm": 0.45, "stroke_color": "#01665e"},
        base_stroke_width=0.15,
        base_stroke_color="#666666",
    )
    assert cfg is not None
    exprs = styling_validation.tiny_polygon_stroke_expressions(
        cfg,
        is_geographic=False,
        unit_factor_to_meters=1.0,
        base_stroke="#666666",
        base_stroke_width=0.15,
    )
    assert "@map_scale" in exprs["width_expr"]
    assert "0.45" in exprs["width_expr"]
    assert "0.15" in exprs["width_expr"]
    assert "#01665e" in (exprs["color_expr"] or "")


# ---------------------------------------------------------------------------
# Unified MCP entry point parity (style_layer & create_map_layout)
# ---------------------------------------------------------------------------
def test_mcp_entrypoints_validate_both_style_layer_and_layout_styles(tmp_path):
    backend = _FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    src = _geojson(tmp_path)

    bad_typo = _tool(server, "style_layer").fn(
        input_path=str(src),
        style={"renderer": "graduated", "field": "pop", "pallete": "viridis"},
    )
    assert bad_typo["ok"] is False
    assert bad_typo["error"]["code"] == "UNKNOWN_PARAMETER"
    assert "palette" in bad_typo["error"]["details"]["suggestions"]
    assert backend.calls == []

    bad_layout = _tool(server, "create_map_layout").fn(
        layers=[
            {
                "path": str(src),
                "style": {
                    "renderer": "graduated",
                    "field": "pop",
                    "semantics": "diverging",
                    "palette": "viridis",
                },
            }
        ],
        project_path=str(tmp_path / "out.qgz"),
    )
    assert bad_layout["ok"] is False
    assert bad_layout["error"]["code"] == "PALETTE_SEMANTIC_CONFLICT"
    assert bad_layout["error"]["details"]["layer_index"] == 0
    assert backend.calls == []

    valid_layout = _tool(server, "create_map_layout").fn(
        layers=[
            {
                "path": str(src),
                "style": {
                    "renderer": "graduated",
                    "field": "pop",
                    "palette": "auto",
                    "number_format": "zh",
                },
            }
        ],
        project_path=str(tmp_path / "ok.qgz"),
        preset="auto",
    )
    assert valid_layout["ok"] is True
    assert len(backend.calls) == 1
