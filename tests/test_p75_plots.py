"""Numerical and layout-geometry tests for Phase 7.5 scientific board plots."""

from __future__ import annotations


import numpy as np
import pytest

from gismap_mcp.qgis_worker.board import bars_label_width, reserve, validate
from gismap_mcp.qgis_worker.board_plots import PLOTS, prepare_plot, render_plot
from gismap_mcp.qgis_worker.plot_stats import (
    gaussian_kde_profile,
    linear_regression,
    normalize_hex_color,
)
from gismap_mcp.utils.presets import LayoutPreset


LABELS = {"title": "Study metrics", "xlabel": "Gradient", "ylabel": "Value (mm)"}


def _dummy_preset(width_mm: float = 180.0) -> LayoutPreset:
    return LayoutPreset(
        name="p75_test",
        label="P7.5 test",
        category="test",
        page={"width_mm": width_mm, "height_mm": 120.0, "orientation": "landscape"},
        margins_mm={"top": 4.0, "right": 4.0, "bottom": 4.0, "left": 4.0},
        dpi=300,
        columns=1,
        rows=1,
        map_gap_mm=3.0,
        map_cells=({"name": "map_1", "row": 0, "col": 0},),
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
        map={"automatic": True},
    )


def _capture_render(
    kind: str, spec: dict, width_mm: float = 52.0, height_mm: float = 48.0
):
    plot = prepare_plot(kind, spec)
    x0, y0 = 20.0, 30.0
    section = {
        "module": kind,
        "plot": plot,
        "x_mm": x0,
        "y_mm": y0,
        "width_mm": width_mm,
        "height_mm": height_mm,
    }
    lines = []
    polygons = []
    rects = []
    texts = []

    def text(value, dx, dy, wide, pt=None, bold=False, align="left", color="#000"):
        texts.append(
            {
                "value": value,
                "x": x0 + dx,
                "y": y0 + dy,
                "w": wide,
                "pt": pt,
                "align": align,
            }
        )

    def rect(name, rx, ry, rw, rh, color):
        assert rw > 0 and rh > 0
        rects.append(
            {"name": name, "x": x0 + rx, "y": y0 + ry, "w": rw, "h": rh, "color": color}
        )

    def line(layout, name, coords, color, width=0.3):
        lines.append({"name": name, "coords": coords, "color": color, "width": width})

    def polygon(layout, name, coords, color):
        polygons.append({"name": name, "coords": coords, "color": color})

    render_plot(None, section, text, rect, line, polygon)

    # Assert every geometric vertex stays inside the panel bounds
    for item in lines + polygons:
        for px_i, py_i in item["coords"]:
            assert x0 - 1e-6 <= px_i <= x0 + width_mm + 1e-6, (kind, item["name"], px_i)
            assert y0 - 1e-6 <= py_i <= y0 + height_mm + 1e-6, (
                kind,
                item["name"],
                py_i,
            )
    for item in rects:
        assert x0 - 1e-6 <= item["x"] and item["x"] + item["w"] <= x0 + width_mm + 1e-6
        assert y0 - 1e-6 <= item["y"] and item["y"] + item["h"] <= y0 + height_mm + 1e-6

    return plot, {"lines": lines, "polygons": polygons, "rects": rects, "texts": texts}


def test_scatter_linear_regression_exact_and_noisy():
    # Exact line y = 2.5x - 1.0
    x = [0.0, 2.0, 4.0, 6.0, 8.0]
    y = [2.5 * v - 1.0 for v in x]
    plot, drawn = _capture_render(
        "scatter",
        {**LABELS, "x": x, "y": y, "regression": "linear"},
        width_mm=80.0,
    )
    assert plot["regression"] == "linear"
    assert plot["slope"] == pytest.approx(2.5)
    assert plot["intercept"] == pytest.approx(-1.0)
    assert plot["r_squared"] == pytest.approx(1.0)
    assert plot["regression_line"] == [[0.0, -1.0], [8.0, 19.0]]
    assert any(item["name"] == "scatter-regression" for item in drawn["lines"])
    assert any("R²=1.00" in item["value"] for item in drawn["texts"])

    # Noisy data matches numpy.polyfit
    xn = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    yn = [2.1, 3.9, 6.2, 7.8, 10.5, 11.7]
    reg = linear_regression(xn, yn)
    expected_slope, expected_intercept = np.polyfit(xn, yn, 1)
    y_arr = np.asarray(yn)
    fitted = expected_slope * np.asarray(xn) + expected_intercept
    expected_r2 = 1.0 - np.sum((y_arr - fitted) ** 2) / np.sum(
        (y_arr - np.mean(y_arr)) ** 2
    )
    assert reg["slope"] == pytest.approx(expected_slope)
    assert reg["intercept"] == pytest.approx(expected_intercept)
    assert reg["r_squared"] == pytest.approx(expected_r2)

    # Constant y with varying x -> slope 0, R^2 1.0
    reg_const = linear_regression([1.0, 2.0, 3.0], [4.0, 4.0, 4.0])
    assert reg_const["slope"] == pytest.approx(0.0)
    assert reg_const["intercept"] == pytest.approx(4.0)
    assert reg_const["r_squared"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    "bad_spec",
    [
        {"x": [1.0, 2.0], "y": [3.0, 4.0], "regression": "poly"},
        {"x": [1.0], "y": [2.0], "regression": "linear"},
        {"x": [2.0, 2.0, 2.0], "y": [1.0, 2.0, 3.0], "regression": "linear"},
    ],
)
def test_scatter_linear_regression_rejects_invalid_or_degenerate_x(bad_spec):
    with pytest.raises(ValueError):
        prepare_plot("scatter", {**LABELS, **bad_spec})


def test_scatter_without_regression_preserves_existing_contract():
    plot = prepare_plot("scatter", {**LABELS, "x": [1, 2, 3], "y": [3, 1, 2]})
    assert "regression" not in plot
    assert "slope" not in plot
    assert "r_squared" not in plot


def test_violin_unit_invariance_and_narrow_peaks():
    from gismap_mcp.qgis_worker.plot_stats import gaussian_kde_profile, format_tick

    for method in ("silverman", "scott"):
        normal = gaussian_kde_profile([0, 1, 2], bandwidth=method)
        tiny = gaussian_kde_profile([0, 1e-13, 2e-13], bandwidth=method)
        assert not tiny["degenerate"]
        assert tiny["bandwidth"] * 1e13 == pytest.approx(normal["bandwidth"])
        assert tiny["density"] == pytest.approx(normal["density"])
    assert float(format_tick(1e-13)) > 0
    peaks = gaussian_kde_profile([0, 1] * 2500, bandwidth=1e-5)
    assert not peaks["degenerate"]
    assert peaks["density"][0] == peaks["density"][-1] == 1
    assert peaks["density"][24] == 0


def test_violin_kde_bandwidth_and_degenerate_cases():
    rng = np.random.default_rng(42)
    normal_samples = rng.normal(loc=10.0, scale=2.0, size=120).tolist()
    zero_iqr_samples = [0.0] * 20 + [5.0, 6.0]
    with_nonfinite = [1.0, 2.0, float("nan"), 3.0, float("inf"), 4.0, float("-inf")]
    single_sample = [7.5]
    constant_sample = [3.0, 3.0, 3.0, 3.0]

    spec = {
        **LABELS,
        "groups": {
            "Norm": normal_samples,
            "Spk": zero_iqr_samples,
            "NaNs": with_nonfinite,
            "One": single_sample,
            "Const": constant_sample,
        },
    }
    validate(
        {
            "modules": ["violin"],
            "placement": "bottom",
            "lang": "en",
            "plots": {"violin": spec},
        }
    )
    plot, drawn = _capture_render("violin", spec, width_mm=77.0, height_mm=48.0)

    v = plot["violins"]
    assert not v["Norm"]["degenerate"]
    assert v["Norm"]["bandwidth"] > 0.0
    assert v["Norm"]["bandwidth_method"] == "silverman"
    assert max(v["Norm"]["density"]) == pytest.approx(1.0)

    # Zero-IQR falls back cleanly to std rather than dividing by zero
    assert not v["Spk"]["degenerate"]
    assert v["Spk"]["bandwidth"] > 0.0
    assert v["Spk"]["bandwidth_method"] == "silverman_std_fallback"

    # Non-finite values are filtered and counted
    assert v["NaNs"]["dropped_nonfinite"] == 3
    assert v["NaNs"]["n"] == 4
    assert not v["NaNs"]["degenerate"]
    assert v["NaNs"]["bandwidth"] > 0.0

    # Insufficient sample (n=1) and constant sample handled cleanly
    assert v["One"]["degenerate"] is True
    assert v["One"]["degenerate_reason"] == "insufficient_samples"
    assert v["One"]["bandwidth"] == 0.0

    assert v["Const"]["degenerate"] is True
    assert v["Const"]["degenerate_reason"] == "constant"
    assert v["Const"]["bandwidth"] == 0.0

    # Both KDE violin bodies and degenerate markers are rendered (none hidden)
    poly_names = {p["name"] for p in drawn["polygons"]}
    assert "violin-body-1" in poly_names
    assert "violin-body-2" in poly_names
    assert "violin-body-3" in poly_names
    assert "deg-marker-4" in poly_names
    assert "deg-marker-5" in poly_names


def test_violin_scott_fixed_and_large_sample_bandwidths():
    samples = [1.0, 2.0, 2.5, 3.0, 3.5, 4.0, 6.0]
    scott = gaussian_kde_profile(samples, bandwidth="scott")
    expected_scott = 1.06 * float(np.std(samples, ddof=1)) * (len(samples) ** (-0.2))
    assert scott["bandwidth_method"] == "scott"
    assert scott["bandwidth"] == pytest.approx(expected_scott)

    fixed = gaussian_kde_profile(samples, bandwidth=0.75)
    assert fixed["bandwidth_method"] == "fixed"
    assert fixed["bandwidth"] == pytest.approx(0.75)

    # Large sample uses fine-binned Gaussian KDE cleanly
    rng = np.random.default_rng(7)
    big = gaussian_kde_profile(rng.normal(0.0, 1.0, size=6000).tolist())
    assert not big["degenerate"]
    assert big["bandwidth"] > 0.0
    assert max(big["density"]) == pytest.approx(1.0)


@pytest.mark.parametrize(
    "bad_violin",
    [
        {"groups": {"A": [float("nan"), float("inf")]}},
        {"groups": {"A": []}},
        {"groups": {"TooLongName": [1, 2, 3]}},
        {"groups": {"A": ["not-a-number", 2]}},
        {"groups": {"A": [1, 2, 3]}, "bandwidth": 0},
        {"groups": {"A": [1, 2, 3]}, "bandwidth": -0.5},
        {"groups": {"A": [1, 2, 3]}, "bandwidth": "epanechnikov"},
    ],
)
def test_violin_rejects_invalid_inputs(bad_violin):
    with pytest.raises(ValueError):
        prepare_plot("violin", {**LABELS, **bad_violin})


def test_histogram_colors_per_bin_and_light_outline():
    spec = {
        **LABELS,
        "edges": [0, 20, 40, 60, 80],
        "counts": [12, 28, 19, 7],
        "colors": ["#4077af", "#f3dea8", "#3c9e92", "#075a60"],
    }
    plot, drawn = _capture_render("histogram", spec, width_mm=52.0)
    assert plot["colors"] == ["#4077af", "#f3dea8", "#3c9e92", "#075a60"]
    assert [r["color"] for r in drawn["rects"]] == plot["colors"]
    # Light bin #f3dea8 gets an outline for paper visibility
    assert any(line["name"] == "histogram-bar-edge-1" for line in drawn["lines"])
    # Short #RGB notation is normalized
    assert normalize_hex_color("#AbC") == "#aabbcc"


@pytest.mark.parametrize(
    "bad_colors",
    [
        ["#112233"],  # wrong length
        ["#112233", "blue"],  # named color not hex
        ["#112233", "#12345"],  # 5-digit hex
        "#112233",  # not a list
    ],
)
def test_histogram_rejects_bad_colors(bad_colors):
    with pytest.raises(ValueError):
        prepare_plot(
            "histogram",
            {**LABELS, "edges": [0, 5, 10], "counts": [3, 4], "colors": bad_colors},
        )


@pytest.mark.parametrize("width_mm", [51.0, 77.0, 81.0])
def test_all_six_plot_kinds_render_inside_bounds_across_panel_widths(width_mm):
    specs = {
        "histogram": {
            **LABELS,
            "edges": [0, 25, 50, 75, 100],
            "counts": [4, 15, 22, 9],
            "colors": ["#d4d1ca", "#f3dea8", "#3c9e92", "#075a60"],
        },
        "box": {**LABELS, "groups": {"N": [1, 2, 3, 4, 8], "S": [2, 3, 4, 5, 6]}},
        "violin": {**LABELS, "groups": {"N": [1, 2, 2, 3, 5, 8], "S": [3, 3, 3]}},
        "scatter": {
            **LABELS,
            "x": [1, 2, 3, 4, 5],
            "y": [1.5, 2.8, 3.1, 4.9, 6.0],
            "regression": "linear",
        },
        "error": {
            **LABELS,
            "x": [1, 2, 3],
            "y": [10, 14, 12],
            "low": [8, 11, 10],
            "high": [12, 17, 15],
            "interval": "±1 SD",
        },
        "time": {
            **LABELS,
            "x": [2000, 2005, 2010, 2015, 2020],
            "y": [120, 132, 145, 151, 168],
            "low": [110, 121, 134, 140, 155],
            "high": [130, 143, 156, 162, 181],
            "interval": "95% CI",
        },
    }
    assert set(specs) == set(PLOTS)
    for kind, spec in specs.items():
        _capture_render(kind, spec, width_mm=width_mm, height_mm=48.0)


def test_board_reserve_accepts_89_120_180_and_bars_label_width_has_gutter():
    base_board = {
        "modules": ["bars", "violin"],
        "plots": {"violin": {**LABELS, "groups": {"A": [1, 2, 3, 4]}}},
    }
    for w in (89, 120, 180):
        stats = {"charts": ["board"], "board": {**base_board, "placement": "bottom"}}
        res = reserve(_dummy_preset(w), w, stats)
        assert res.width_mm == w

    stats_right = {"charts": ["board"], "board": {**base_board, "placement": "right"}}
    assert reserve(_dummy_preset(180), 180, stats_right).width_mm == 121
    with pytest.raises(ValueError):
        reserve(_dummy_preset(89), 89, stats_right)
    with pytest.raises(ValueError):
        reserve(_dummy_preset(120), 120, stats_right)

    classes = [{"label": "Permanent Water"}, {"label": "Very High"}]
    assert bars_label_width(classes, 52.0, True) <= 52.0 - 32.5 + 0.01
    assert bars_label_width(classes, 81.0, False) <= 24.0
