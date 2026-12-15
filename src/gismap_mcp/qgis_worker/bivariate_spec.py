"""Bivariate specification parsing, verifiable metadata and cut formatting.

Pure-Python parsers and formatters live here so unit tests run without PyQGIS;
PyQGIS ``layer.customProperty`` and ``renderer.rootRule()`` access stays local
to ``extract_bivariate_spec`` and ``save_bivariate_spec``.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping, Sequence

from .styling_breaks import format_chinese_numbers

_NUM_PAT = r"([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
_COL_PAT = r'(?:"((?:[^"]|"")+)"|([^\s<>=()]+))'
_BIN_LOW_RE = re.compile(rf"^(.+?)\s*(?:≤|<=)\s*{_NUM_PAT}$")
_BIN_MID_RE = re.compile(rf"^{_NUM_PAT}\s*<\s*(.+?)\s*(?:≤|<=)\s*{_NUM_PAT}$")
_BIN_HIGH_RE = re.compile(rf"^(.+?)\s*>\s*{_NUM_PAT}$")
_FL_LOW_RE = re.compile(rf"^\s*{_COL_PAT}\s*<=\s*{_NUM_PAT}\s*$")
_FL_MID_RE = re.compile(
    rf"^\s*{_COL_PAT}\s*>\s*{_NUM_PAT}\s+AND\s+{_COL_PAT}\s*<=\s*{_NUM_PAT}\s*$",
    re.IGNORECASE,
)
_FL_HIGH_RE = re.compile(rf"^\s*{_COL_PAT}\s*>\s*{_NUM_PAT}\s*$")


def _unquote_col(quoted: str | None, plain: str | None) -> str:
    return quoted.replace('""', '"') if quoted is not None else str(plain or "")


def _strip_parens(text: str) -> str:
    s = text.strip()
    while len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth, in_q, ok = 0, False, True
        for idx, ch in enumerate(s):
            if ch == '"':
                in_q = not in_q
            elif not in_q:
                depth += 1 if ch == "(" else (-1 if ch == ")" else 0)
                if depth == 0 and idx < len(s) - 1:
                    ok = False
                    break
        if not ok or depth != 0:
            break
        s = s[1:-1].strip()
    return s


def _parse_single_pred(pred: str) -> tuple[str, str, float, float | None] | None:
    s = _strip_parens(pred)
    if m := _FL_LOW_RE.match(s):
        return ("low", _unquote_col(m.group(1), m.group(2)), float(m.group(3)), None)
    if m := _FL_HIGH_RE.match(s):
        return ("high", _unquote_col(m.group(1), m.group(2)), float(m.group(3)), None)
    if m := _FL_MID_RE.match(s):
        f1 = _unquote_col(m.group(1), m.group(2))
        f2 = _unquote_col(m.group(4), m.group(5))
        if f1 and f1 == f2:
            return ("mid", f1, float(m.group(3)), float(m.group(6)))
    return None


def _split_filter_pair(expr: str) -> tuple[Any, Any] | None:
    s = _strip_parens(expr)
    depth, in_q, i, valid = 0, False, 0, []
    while i < len(s):
        ch = s[i]
        if ch == '"':
            in_q = not in_q
        elif not in_q:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and (m := re.match(r"\s+AND\s+", s[i:], re.IGNORECASE)):
                left = _parse_single_pred(s[:i])
                right = _parse_single_pred(s[i + m.end() :])
                if left is not None and right is not None:
                    valid.append((left, right))
                i += m.end()
                continue
        i += 1
    return valid[0] if len(valid) == 1 else None


def _check_axis_preds(
    bins: Sequence[tuple[str, str, float, float | None]],
) -> tuple[str, list[float]] | None:
    low, mid, high = bins
    if low[0] != "low" or mid[0] != "mid" or high[0] != "high":
        return None
    if not (low[1] and low[1] == mid[1] == high[1]):
        return None
    a0, a1, b1, b2 = low[2], mid[2], float(mid[3]), high[2]
    if not (
        all(math.isfinite(v) for v in (a0, a1, b1, b2))
        and math.isclose(a0, a1, rel_tol=1e-12, abs_tol=1e-12)
        and math.isclose(b1, b2, rel_tol=1e-12, abs_tol=1e-12)
        and a0 < b1
    ):
        return None
    return low[1], [a0, b1]


def parse_bivariate_filter_expressions(
    expressions: Sequence[str],
) -> dict[str, Any] | None:
    """Parse 9 row-major rule filter expressions into exact fields and cuts."""

    if len(expressions) != 9:
        return None
    pairs: list[tuple[Any, Any]] = []
    for raw in expressions:
        pair = _split_filter_pair(str(raw or ""))
        if pair is None:
            return None
        pairs.append(pair)
    x_bins = [pairs[0][0], pairs[1][0], pairs[2][0]]
    y_bins = [pairs[0][1], pairs[3][1], pairs[6][1]]
    if any([pairs[r * 3 + c][0] for c in range(3)] != x_bins for r in range(3)):
        return None
    if any(
        [pairs[row * 3 + col][1] for row in range(3)] != y_bins for col in range(3)
    ):
        return None
    parsed_x, parsed_y = _check_axis_preds(x_bins), _check_axis_preds(y_bins)
    if parsed_x is None or parsed_y is None:
        return None
    return {
        "x_field": parsed_x[0],
        "y_field": parsed_y[0],
        "x_cuts": parsed_x[1],
        "y_cuts": parsed_y[1],
    }


def _split_rule_label_pair(raw: str) -> tuple[str, str] | None:
    text = str(raw or "")
    parts = [part.strip() for part in text.split(",")]
    if len(parts) == 2:
        return (parts[0], parts[1]) if (parts[0] and parts[1]) else None
    if len(parts) > 2:
        matches: list[tuple[str, str]] = []
        for idx, ch in enumerate(text):
            if ch != ",":
                continue
            left, right = text[:idx].strip(), text[idx + 1 :].strip()
            left_ok = any(
                rx.match(left) for rx in (_BIN_LOW_RE, _BIN_MID_RE, _BIN_HIGH_RE)
            )
            right_ok = any(
                rx.match(right) for rx in (_BIN_LOW_RE, _BIN_MID_RE, _BIN_HIGH_RE)
            )
            if left_ok and right_ok:
                matches.append((left, right))
        if len(matches) == 1:
            return matches[0]
    return None


def _parse_axis_bins(bins: Sequence[str]) -> tuple[str, list[float]] | None:
    if len(bins) != 3:
        return None
    m0 = _BIN_LOW_RE.match(bins[0].strip())
    m1 = _BIN_MID_RE.match(bins[1].strip())
    m2 = _BIN_HIGH_RE.match(bins[2].strip())
    if not (m0 and m1 and m2):
        return None
    f0, a0 = m0.group(1).strip(), float(m0.group(2))
    a1, f1, b1 = float(m1.group(1)), m1.group(2).strip(), float(m1.group(3))
    f2, b2 = m2.group(1).strip(), float(m2.group(2))
    if not (f0 and f0 == f1 == f2):
        return None
    if not (
        math.isfinite(a0)
        and math.isfinite(a1)
        and math.isfinite(b1)
        and math.isfinite(b2)
        and math.isclose(a0, a1, rel_tol=1e-6, abs_tol=1e-9)
        and math.isclose(b1, b2, rel_tol=1e-6, abs_tol=1e-9)
        and a0 < b1
    ):
        return None
    return f0, [a0, b1]


def parse_bivariate_rule_labels(rule_labels: Sequence[str]) -> dict[str, Any] | None:
    """Parse 9 row-major bivariate rule labels into axis fields and cuts."""

    if len(rule_labels) != 9:
        return None
    pairs: list[tuple[str, str]] = []
    for raw in rule_labels:
        pair = _split_rule_label_pair(str(raw or ""))
        if pair is None:
            return None
        pairs.append(pair)

    x_bins = [pairs[0][0], pairs[1][0], pairs[2][0]]
    y_bins = [pairs[0][1], pairs[3][1], pairs[6][1]]
    if any([pairs[r * 3 + c][0] for c in range(3)] != x_bins for r in range(3)):
        return None
    if any(
        [pairs[row * 3 + col][1] for row in range(3)] != y_bins for col in range(3)
    ):
        return None

    parsed_x = _parse_axis_bins(x_bins)
    parsed_y = _parse_axis_bins(y_bins)
    if parsed_x is None or parsed_y is None:
        return None
    return {
        "x_field": parsed_x[0],
        "y_field": parsed_y[0],
        "x_cuts": parsed_x[1],
        "y_cuts": parsed_y[1],
    }


def _compact_decimal(value: float, decimals: int) -> str:
    if decimals <= 0:
        rounded = int(round(value))
        return "0" if rounded == 0 else str(rounded)
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", "-0.0", ""} else text


def format_cut_pair(
    low: float,
    high: float,
    *,
    number_format: str | None = None,
    precision: int | None = None,
) -> tuple[str, str]:
    """Format two ascending cutpoints with minimal non-colliding precision."""

    max_abs = max(abs(low), abs(high))
    if number_format == "zh" and max_abs >= 10_000.0:
        formatted, _ = format_chinese_numbers([low, high], precision=precision)
        if formatted[0] != formatted[1]:
            return formatted[0], formatted[1]

    if precision is not None:
        dec = max(0, min(10, int(precision)))
        return _compact_decimal(low, dec), _compact_decimal(high, dec)

    if max_abs >= 1e-4:
        start_dec = 0 if max_abs >= 1000.0 else (1 if max_abs >= 10.0 else 2)
        for dec in range(start_dec, 11):
            sa = _compact_decimal(low, dec)
            sb = _compact_decimal(high, dec)
            if sa != sb:
                return sa, sb
    return f"{low:.15g}", f"{high:.15g}"


def format_bivariate_intervals(
    cuts: Sequence[float],
    *,
    number_format: str | None = None,
    precision: int | None = None,
) -> list[str]:
    """Format two ascending cutpoints into three distinguishable interval labels."""

    sa, sb = format_cut_pair(
        float(cuts[0]),
        float(cuts[1]),
        number_format=number_format,
        precision=precision,
    )
    return [f"≤ {sa}", f"{sa}–{sb}", f"> {sb}"]


def save_bivariate_spec(
    layer: Any,
    fields: Sequence[str],
    cuts: Mapping[str, Sequence[float]],
) -> None:
    """Persist verifiable bivariate axis metadata on a QGIS layer."""

    if hasattr(layer, "setCustomProperty"):
        payload = {
            "version": 1,
            "fields": [str(fields[0]), str(fields[1])],
            "x_cuts": [float(v) for v in cuts["x_cuts"]],
            "y_cuts": [float(v) for v in cuts["y_cuts"]],
        }
        layer.setCustomProperty(
            "gismap/bivariate_spec", json.dumps(payload, ensure_ascii=False)
        )


def _verified_bivariate_meta(
    layer: Any,
    filter_parsed: Mapping[str, Any] | None,
    *,
    has_live_filters: bool,
) -> dict[str, Any] | None:
    if not hasattr(layer, "customProperty"):
        return None
    try:
        raw = str(layer.customProperty("gismap/bivariate_spec", "") or "").strip()
        if not raw:
            return None
        meta = json.loads(raw)
    except Exception:
        return None
    if not isinstance(meta, Mapping):
        return None
    fields = meta.get("fields")
    x_cuts, y_cuts = meta.get("x_cuts"), meta.get("y_cuts")
    if (
        not isinstance(fields, list)
        or len(fields) != 2
        or not all(isinstance(f, str) and f for f in fields)
        or not isinstance(x_cuts, list)
        or len(x_cuts) != 2
        or not isinstance(y_cuts, list)
        or len(y_cuts) != 2
    ):
        return None
    xc = [float(x_cuts[0]), float(x_cuts[1])]
    yc = [float(y_cuts[0]), float(y_cuts[1])]
    finite_ok = all(math.isfinite(v) for v in (*xc, *yc))
    if not (finite_ok and xc[0] < xc[1] and yc[0] < yc[1]):
        return None
    if has_live_filters:
        if filter_parsed is None:
            return None
        if fields != [filter_parsed["x_field"], filter_parsed["y_field"]]:
            return None
        pairs = (*zip(xc, filter_parsed["x_cuts"]), *zip(yc, filter_parsed["y_cuts"]))
        if not all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12) for a, b in pairs):
            return None
    return {"x_field": fields[0], "y_field": fields[1], "x_cuts": xc, "y_cuts": yc}


def extract_bivariate_spec(layer: Any) -> dict[str, Any] | None:
    """Return verified bivariate renderer spec for a 3x3 rule-based layer."""

    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if renderer is None or not hasattr(renderer, "rootRule"):
        return None
    try:
        root = renderer.rootRule()
        rules = list(root.children()) if root is not None else []
    except Exception:
        return None
    if len(rules) != 9:
        return None

    filter_exprs = [
        str(rule.filterExpression() or "") if hasattr(rule, "filterExpression") else ""
        for rule in rules
    ]
    has_filters = any(expr.strip() for expr in filter_exprs)
    filter_parsed = (
        parse_bivariate_filter_expressions(filter_exprs) if has_filters else None
    )
    meta_parsed = _verified_bivariate_meta(
        layer, filter_parsed, has_live_filters=has_filters
    )
    parsed = meta_parsed or filter_parsed
    if parsed is None:
        parsed = parse_bivariate_rule_labels(
            [str(rule.label() or "") for rule in rules]
        )
    if parsed is None:
        return None

    colors: list[list[str]] = [[""] * 3 for _ in range(3)]
    for idx, rule in enumerate(rules):
        row, col = divmod(idx, 3)
        color_hex = "#E8E8E8"
        try:
            symbol = rule.symbol()
            if symbol is not None and hasattr(symbol, "color"):
                color_hex = str(symbol.color().name() or "#E8E8E8")
        except Exception:
            pass
        colors[row][col] = color_hex

    number_format, precision = None, None
    if hasattr(layer, "customProperty"):
        try:
            raw_fmt = str(
                layer.customProperty("gismap/number_format", "") or ""
            ).strip()
            number_format = raw_fmt or None
            raw_prec = str(
                layer.customProperty("gismap/number_precision", "") or ""
            ).strip()
            if raw_prec.isdigit():
                precision = int(raw_prec)
        except Exception:
            pass

    return {
        **parsed,
        "colors": colors,
        "layer_name": layer.name() if hasattr(layer, "name") else "",
        "number_format": number_format,
        "precision": precision,
    }
