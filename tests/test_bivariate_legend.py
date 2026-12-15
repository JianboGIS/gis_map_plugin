"""Pure-Python unit tests for bivariate spec parsing, cut precision and 3x3 layout."""

from __future__ import annotations

import json

from gismap_mcp.qgis_worker import adaptive_metrics, bivariate_legend, bivariate_spec


def _rects_overlap(a: dict[str, float], b: dict[str, float], tol: float = 0.05) -> bool:
    ax0, ay0 = a["x_mm"], a["y_mm"]
    ax1, ay1 = ax0 + a["width_mm"], ay0 + a["height_mm"]
    bx0, by0 = b["x_mm"], b["y_mm"]
    bx1, by1 = bx0 + b["width_mm"], by0 + b["height_mm"]
    return (
        min(ax1, bx1) - max(ax0, bx0) > tol
        and min(ay1, by1) - max(ay0, by0) > tol
    )


def _quote(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def _build_biv_filters(
    x_field: str, y_field: str, xc: list[float], yc: list[float]
) -> list[str]:
    qx, qy = _quote(x_field), _quote(y_field)
    xs = [
        f"{qx} <= {xc[0]}",
        f"{qx} > {xc[0]} AND {qx} <= {xc[1]}",
        f"{qx} > {xc[1]}",
    ]
    ys = [
        f"{qy} <= {yc[0]}",
        f"{qy} > {yc[0]} AND {qy} <= {yc[1]}",
        f"{qy} > {yc[1]}",
    ]
    return [f"({xp}) AND ({yp})" for yp in ys for xp in xs]


class _FakeColor:
    def __init__(self, hex_color: str) -> None:
        self._hex = hex_color

    def name(self) -> str:
        return self._hex


class _FakeSymbol:
    def __init__(self, hex_color: str) -> None:
        self._color = _FakeColor(hex_color)

    def color(self) -> _FakeColor:
        return self._color


class _FakeRule:
    def __init__(self, label: str, filt: str, color: str) -> None:
        self._label = label
        self._filter = filt
        self._symbol = _FakeSymbol(color)

    def label(self) -> str:
        return self._label

    def filterExpression(self) -> str:
        return self._filter

    def symbol(self) -> _FakeSymbol:
        return self._symbol


class _FakeRoot:
    def __init__(self, rules: list[_FakeRule]) -> None:
        self._rules = rules

    def children(self) -> list[_FakeRule]:
        return self._rules


class _FakeRenderer:
    def __init__(self, rules: list[_FakeRule]) -> None:
        self._root = _FakeRoot(rules)

    def rootRule(self) -> _FakeRoot:
        return self._root


class _FakeLayer:
    def __init__(
        self,
        name: str,
        rules: list[_FakeRule],
        props: dict[str, str] | None = None,
    ) -> None:
        self._name = name
        self._renderer = _FakeRenderer(rules)
        self._props = dict(props or {})

    def name(self) -> str:
        return self._name

    def renderer(self) -> _FakeRenderer:
        return self._renderer

    def customProperty(self, key: str, default: str = "") -> str:
        return self._props.get(key, default)


def test_format_cut_pair_preserves_nearby_large_cuts_without_fake_precision() -> None:
    assert bivariate_spec.format_cut_pair(1_000_000.0, 1_000_001.0) == (
        "1000000",
        "1000001",
    )
    assert bivariate_spec.format_cut_pair(1_000_000.12, 1_000_000.18) == (
        "1000000.1",
        "1000000.2",
    )
    assert bivariate_spec.format_cut_pair(1_000_000.0001, 1_000_000.0002) == (
        "1000000.0001",
        "1000000.0002",
    )
    assert bivariate_spec.format_cut_pair(968.0, 1842.0) == ("968", "1842")
    assert bivariate_spec.format_cut_pair(3.0, 5.0) == ("3", "5")
    zh_pair = bivariate_spec.format_cut_pair(
        1_000_000.0, 1_000_001.0, number_format="zh"
    )
    assert zh_pair[0] != zh_pair[1]


def test_parse_bivariate_filter_expressions_commas_quotes_and_precision() -> None:
    exprs = _build_biv_filters(
        'pop, "total" density',
        "gdp, growth %",
        [1_000_000.0, 1_000_001.0],
        [0.0001, 0.0002],
    )
    parsed = bivariate_spec.parse_bivariate_filter_expressions(exprs)
    assert parsed is not None
    assert parsed["x_field"] == 'pop, "total" density'
    assert parsed["y_field"] == "gdp, growth %"
    assert parsed["x_cuts"] == [1_000_000.0, 1_000_001.0]
    assert parsed["y_cuts"] == [0.0001, 0.0002]


def test_parse_bivariate_rule_labels_legacy_and_comma_field_compatibility() -> None:
    labels = [
        f"{x}, {y}"
        for y in ("gdp, rate ≤ 2", "2 < gdp, rate ≤ 5", "gdp, rate > 5")
        for x in (
            "pop, density ≤ 1000000",
            "1000000 < pop, density ≤ 1000001",
            "pop, density > 1000001",
        )
    ]
    parsed = bivariate_spec.parse_bivariate_rule_labels(labels)
    assert parsed is not None
    assert parsed["x_field"] == "pop, density"
    assert parsed["y_field"] == "gdp, rate"
    assert parsed["x_cuts"] == [1_000_000.0, 1_000_001.0]
    assert parsed["y_cuts"] == [2.0, 5.0]


def test_extract_bivariate_spec_verifies_metadata_and_rejects_stale_metadata() -> None:
    colors = [["#111111", "#222222", "#333333"]] * 3
    live_filters = _build_biv_filters(
        "pop, dens", "gdp, rate", [1_000_000.0, 1_000_001.0], [2.5, 4.5]
    )
    stale_labels = [
        "x ≤ 10, y ≤ 1" for _ in range(9)
    ]  # broken legacy labels shouldn't defeat live filters
    rules = [
        _FakeRule(stale_labels[i], live_filters[i], colors[i // 3][i % 3])
        for i in range(9)
    ]

    valid_meta = json.dumps(
        {
            "version": 1,
            "fields": ["pop, dens", "gdp, rate"],
            "x_cuts": [1_000_000.0, 1_000_001.0],
            "y_cuts": [2.5, 4.5],
        }
    )
    layer_ok = _FakeLayer("Biv", rules, {"gismap/bivariate_spec": valid_meta})
    spec_ok = bivariate_spec.extract_bivariate_spec(layer_ok)
    assert spec_ok is not None
    assert spec_ok["x_field"] == "pop, dens"
    assert spec_ok["x_cuts"] == [1_000_000.0, 1_000_001.0]

    # Stale metadata points to old fields/cuts after user edited live rule filters:
    stale_meta = json.dumps(
        {
            "version": 1,
            "fields": ["old_x", "old_y"],
            "x_cuts": [1.0, 2.0],
            "y_cuts": [3.0, 4.0],
        }
    )
    layer_edited = _FakeLayer("Biv", rules, {"gismap/bivariate_spec": stale_meta})
    spec_live = bivariate_spec.extract_bivariate_spec(layer_edited)
    assert spec_live is not None
    assert spec_live["x_field"] == "pop, dens"
    assert spec_live["y_field"] == "gdp, rate"
    assert spec_live["x_cuts"] == [1_000_000.0, 1_000_001.0]

    # Legacy 9-rule renderer without metadata or filter expressions still parses labels:
    legacy_labels = [
        f"{x}, {y}"
        for y in ("risk ≤ 1", "1 < risk ≤ 2", "risk > 2")
        for x in ("income ≤ 3", "3 < income ≤ 5", "income > 5")
    ]
    legacy_rules = [_FakeRule(legacy_labels[i], "", "#cccccc") for i in range(9)]
    legacy_layer = _FakeLayer("Legacy", legacy_rules)
    spec_legacy = bivariate_spec.extract_bivariate_spec(legacy_layer)
    assert spec_legacy is not None
    assert spec_legacy["x_field"] == "income"
    assert spec_legacy["x_cuts"] == [3.0, 5.0]


def test_plan_bivariate_matrix_layout_zero_text_collisions_and_readable_pt() -> None:
    spec = {
        "x_field": "pop_density",
        "y_field": "gdp_growth_pct",
        "x_cuts": [1_000_000.0, 1_000_001.0],
        "y_cuts": [3.1, 6.4],
        "colors": [
            ["#E8E8E8", "#ACD6CF", "#5AC8B7"],
            ["#D4B3D4", "#A0A4C1", "#5698B9"],
            ["#BC80BD", "#856DB0", "#3B4994"],
        ],
    }
    plan = bivariate_legend.plan_bivariate_matrix_layout(
        spec, max_width_mm=65.0, legend_pt=7.5, header_title="Legend"
    )
    assert plan["axis_pt"] >= bivariate_legend.MIN_READABLE_PT
    assert plan["title_pt"] >= bivariate_legend.MIN_READABLE_PT
    assert len(set(plan["x_labels"])) == 3
    assert len(set(plan["y_labels"])) == 3
    assert "1000000" in plan["x_labels"][0]
    assert "1000001" in plan["x_labels"][1]

    boxes: list[dict[str, float]] = [
        plan["y_title_box"],
        plan["x_title_box"],
        *plan["y_label_boxes"],
        *plan["x_label_boxes"],
    ]
    if plan["header_box"] is not None:
        boxes.append(plan["header_box"])
    for idx, box in enumerate(boxes):
        assert not _rects_overlap(box, plan["grid_box"]), f"label {idx} hits grid"
        for jdx in range(idx + 1, len(boxes)):
            assert not _rects_overlap(box, boxes[jdx]), f"boxes {idx} and {jdx} overlap"


def test_adaptive_metrics_accounts_for_bivariate_and_rule_based_legends() -> None:
    from gismap_mcp.qgis_worker import layout_legend

    layers = [
        {
            "path": "poly.geojson",
            "style": {"renderer": "bivariate", "fields": ["a", "b"]},
        },
        {"path": "boundary.geojson", "role": "boundary"},
    ]
    profile = adaptive_metrics.estimate_legend_profile_from_specs(layers)
    assert profile.entry_count >= 7
    assert profile.max_label_mm >= 30.0
    assert profile.non_wrapping is True
    assert profile.min_height_mm >= 36.0
    box_w, box_h = adaptive_metrics.estimate_legend_box_mm(
        profile, position="bottom", available_width_mm=80.0, columns=2
    )
    assert box_w > 36.0
    assert box_h >= 36.0

    sig_rules = [
        _FakeRule(lbl, "", "#dddddd")
        for lbl in ("p < 0.001", "p < 0.01", "p < 0.05", "p < 0.1", "Not significant")
    ]
    sig_labels = layout_legend._rule_based_labels(_FakeRenderer(sig_rules))
    assert len(sig_labels) == 5
