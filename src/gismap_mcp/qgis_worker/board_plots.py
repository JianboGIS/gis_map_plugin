"""Validated numerical inputs and editable native plot items for analysis boards."""

from __future__ import annotations

import itertools
import math

from .plot_stats import (
    estimate_text_mm,
    format_tick,
    format_x_tick,
    gaussian_kde_profile,
    hex_relative_luminance,
    linear_regression,
    normalize_hex_color,
)

PLOTS = ("histogram", "box", "violin", "scatter", "error", "time")


def _numbers(values, limit=256):
    if (
        not isinstance(values, list)
        or not 1 <= len(values) <= limit
        or not all(type(v) in (float, int) and math.isfinite(v) for v in values)
    ):
        raise ValueError(f"Provide a list of 1–{limit} finite numbers")
    return values


def _validate_group_names(groups):
    if (
        not isinstance(groups, dict)
        or not 1 <= len(groups) <= 5
        or not all(
            isinstance(k, str) and 1 <= len(k) <= 6 and k.strip() and k.isprintable()
            for k in groups
        )
    ):
        raise ValueError("Supply 1–5 labelled groups with short names")
    return groups


def prepare_plot(kind, spec):
    """Return all coordinates and statistics needed to reproduce a data panel."""
    if kind not in PLOTS or not isinstance(spec, dict):
        raise ValueError("Invalid board plot")
    labels = {"title", "xlabel", "ylabel"}
    if not all(
        isinstance(spec.get(k), str) and spec[k].strip() and spec[k].isprintable()
        for k in labels
    ):
        raise ValueError(
            "Each plot needs a title, xlabel and ylabel with applicable units"
        )
    allowed = {
        "histogram": {"edges", "counts", "colors"},
        "box": {"groups"},
        "violin": {"groups", "bandwidth"},
        "scatter": {"x", "y", "regression"},
        "error": {"x", "y", "low", "high", "interval"},
        "time": {"x", "y", "low", "high", "interval"},
    }[kind]
    if set(spec) - labels - allowed:
        raise ValueError("Unexpected plot settings")
    data = dict(spec)
    if kind == "histogram":
        edges = _numbers(data.get("edges"), 41)
        counts = _numbers(data.get("counts"), 40)
        if (
            len(edges) != len(counts) + 1
            or any(type(c) is not int or c < 0 for c in counts)
            or not max(counts)
            or edges != sorted(set(edges))
            or any(
                not math.isclose(b - a, edges[1] - edges[0])
                for a, b in itertools.pairwise(edges)
            )
        ):
            raise ValueError(
                "Use equally spaced edges and a nonnegative integer count per bin"
            )
        colors = data.get("colors")
        if colors is not None:
            if not isinstance(colors, list) or len(colors) != len(counts):
                raise ValueError(
                    "histogram.colors must provide one hex color per bin"
                )
            data["colors"] = [normalize_hex_color(c) for c in colors]
        elif "colors" in data:
            data.pop("colors")
        data.update(x=edges, y=counts)
        ymin, ymax = 0, max(counts)
    elif kind == "box":
        import numpy as np

        groups = _validate_group_names(data.pop("groups", None))
        boxes = {
            k: np.percentile(_numbers(v, 100000), [0, 25, 50, 75, 100]).tolist()
            for k, v in groups.items()
        }
        data.update(boxes=boxes, x=[0.5, len(boxes) + 0.5], whiskers="min-max")
        ymin, ymax = (
            min(row[0] for row in boxes.values()),
            max(row[-1] for row in boxes.values()),
        )
    elif kind == "violin":
        groups = _validate_group_names(data.pop("groups", None))
        bw_spec = data.get("bandwidth", "silverman")
        violins = {
            k: gaussian_kde_profile(v, bandwidth=bw_spec)
            for k, v in groups.items()
        }
        boxes = {k: prof["quartiles"] for k, prof in violins.items()}
        data.update(
            violins=violins,
            boxes=boxes,
            x=[0.5, len(violins) + 0.5],
            bandwidth=bw_spec,
        )
        ymin = min(row[0] for row in boxes.values())
        ymax = max(row[-1] for row in boxes.values())
    else:
        x, y = _numbers(data.get("x")), _numbers(data.get("y"))
        if len(x) != len(y) or (kind == "time" and (len(x) < 2 or sorted(set(x)) != x)):
            raise ValueError(
                "Match x and y lengths and use strictly increasing time values"
            )
        ymin, ymax = min(y), max(y)
        if kind == "scatter":
            regression = data.get("regression")
            if regression is not None:
                if regression != "linear":
                    raise ValueError("scatter.regression only supports 'linear'")
                reg = linear_regression(x, y)
                data.update(
                    regression="linear",
                    slope=reg["slope"],
                    intercept=reg["intercept"],
                    r_squared=reg["r_squared"],
                    regression_line=reg["line"],
                )
                ymin = min(ymin, reg["line"][0][1], reg["line"][1][1])
                ymax = max(ymax, reg["line"][0][1], reg["line"][1][1])
            elif "regression" in data:
                data.pop("regression")
        if kind == "error" or {"low", "high", "interval"}.intersection(data):
            lo, hi = _numbers(data.get("low")), _numbers(data.get("high"))
            if (
                not isinstance(data.get("interval"), str)
                or not data["interval"].strip()
                or len(lo) != len(y)
                or len(hi) != len(y)
                or any(not a <= b <= c for a, b, c in zip(lo, y, hi))
            ):
                raise ValueError(
                    "Define interval and supply absolute bounds low <= y <= high"
                )
            ymin, ymax = min(lo), max(hi)
    xmin, xmax = min(data["x"]), max(data["x"])
    if xmin == xmax:
        xmin, xmax = xmin - 1, xmax + 1
    if ymin == ymax:
        ymin, ymax = ymin - 1, ymax + 1
    data.update(bounds=[xmin, xmax, ymin, ymax])
    return data


def _subtitle_text(kind: str, data: dict, span: float, pt: float) -> str:
    ylabel = data["ylabel"]
    if kind == "box":
        desc = "min–max"
    elif kind == "violin":
        bw_spec = data.get("bandwidth", "silverman")
        profs = list(data["violins"].values())
        if all(p["degenerate"] for p in profs):
            desc = "KDE (degenerate)"
        elif isinstance(bw_spec, (int, float)):
            desc = f"KDE (h={bw_spec:.3g})"
        elif bw_spec == "scott":
            desc = "KDE (Scott)"
        else:
            desc = "KDE (Silverman)"
    elif kind == "scatter" and data.get("regression") == "linear":
        r2 = data["r_squared"]
        slope = data["slope"]
        intercept = data["intercept"]
        full = f"{ylabel} · y={slope:.3g}x{intercept:+.3g}, R²={r2:.2f}"
        if estimate_text_mm(full, pt) <= span - 1.0:
            return full
        desc = f"R²={r2:.2f}"
    else:
        desc = data.get("interval") or ""
    return f"{ylabel} · {desc}" if desc else ylabel


def _circle_points(cx: float, cy: float, radius: float, steps: int = 12):
    return [
        (
            cx + radius * math.cos(j * math.tau / steps),
            cy + radius * math.sin(j * math.tau / steps),
        )
        for j in range(steps)
    ]


def render_plot(layout, section, text, rule, line, polygon):
    """Draw at final print size. All coordinates below are millimetres."""
    data, kind = section["plot"], section["module"]
    x, y, span = section["x_mm"], section["y_mm"], section["width_mm"]
    height = section["height_mm"]
    xmin, xmax, ymin, ymax = data["bounds"]
    ink, fill = "#215c74", "#b7d9dc"
    accent_line = "#b5452a"
    axis_ink, muted = "#26414f", "#4a5d68"

    tick_pt = 6.3 if span < 54.0 else 6.7
    subtitle_pt = 6.3 if span < 54.0 else 6.7
    xlabel_pt = 6.5 if span < 54.0 else 6.9

    y_ticks = (ymin, (ymin + ymax) / 2.0, ymax)
    y_tick_strs = [format_tick(v) for v in y_ticks]
    max_ytick_w = max(estimate_text_mm(t, tick_pt) for t in y_tick_strs)
    left = round(max(10.5, min(15.5, max_ytick_w + 2.4)), 2)
    right = span - 4.0
    top = 11.8
    bottom = height - 10.4

    def px(v):
        return left + (v - xmin) / (xmax - xmin) * (right - left)

    def py(v):
        return bottom - (v - ymin) / (ymax - ymin) * (bottom - top)

    def path(name, points, color=ink, width=0.3):
        line(
            layout, kind + "-" + name, [(x + a, y + b) for a, b in points], color, width
        )

    subtitle = _subtitle_text(kind, data, span, subtitle_pt)
    text(subtitle, 0, 5.0, span, subtitle_pt, color=muted)

    for idx, (v, tick) in enumerate(zip(y_ticks, y_tick_strs)):
        ty = py(v)
        text(tick, 0, ty - 1.7, left - 1.3, tick_pt, align="right", color=axis_ink)
        path(f"ytick-{idx}", [(left - 0.8, ty), (left, ty)], axis_ink, 0.18)
        if idx > 0:
            path(f"grid-{idx}", [(left, ty), (right, ty)], "#d4e0e5", 0.15)

    if kind not in ("box", "violin"):
        x_ticks = (
            (xmin, (xmin + xmax) / 2.0, xmax)
            if (right - left) >= 28.0
            else (xmin, xmax)
        )
        slot_w = (right - left) / max(1, len(x_ticks))
        for idx, v in enumerate(x_ticks):
            tx = px(v)
            label = format_x_tick(v)
            box_w = min(max(8.0, estimate_text_mm(label, tick_pt) + 1.8), max(8.0, slot_w))
            path(f"xtick-{idx}", [(tx, bottom), (tx, bottom + 0.8)], axis_ink, 0.18)
            box_x = max(0.0, min(span - box_w, tx - box_w / 2.0))
            text(label, box_x, bottom + 1.1, box_w, tick_pt, align="center", color=axis_ink)

    text(
        data["xlabel"],
        left,
        bottom + 5.2,
        right - left,
        xlabel_pt,
        align="center",
        color=axis_ink,
    )

    if kind == "histogram":
        colors = data.get("colors")
        fill_ratio = 0.94 if colors else 0.90
        for i, count in enumerate(data["counts"]):
            if count:
                l, r = px(data["edges"][i]), px(data["edges"][i + 1])
                bar_w = (r - l) * fill_ratio
                bar_x = l + (r - l - bar_w) * 0.5
                bar_top = py(count)
                bar_h = bottom - bar_top
                bar_color = colors[i] if colors else ink
                rule(str(i), bar_x, bar_top, bar_w, bar_h, bar_color)
                if colors and hex_relative_luminance(bar_color) > 0.70:
                    path(
                        f"bar-edge-{i}",
                        [
                            (bar_x, bottom),
                            (bar_x, bar_top),
                            (bar_x + bar_w, bar_top),
                            (bar_x + bar_w, bottom),
                        ],
                        "#6b7e88",
                        0.14,
                    )
    elif kind == "box":
        delta = (right - left) / len(data["boxes"])
        cat_pt = 6.1 if delta < 9.0 else tick_pt
        for i, (label, values) in enumerate(data["boxes"].items(), 1):
            cx = px(i)
            w = min(delta * 0.26, 6.5)
            a, b, m, c, d = map(py, values)
            if a > b:
                path(f"whisker-lo-{i}", [(cx, a), (cx, b)], ink, 0.24)
            if c > d:
                path(f"whisker-hi-{i}", [(cx, c), (cx, d)], ink, 0.24)
            if math.isclose(b, c) and a > d:
                path(f"range-{i}", [(cx, a), (cx, d)], ink, 0.24)
            for cap_idx, v in enumerate((a, d)):
                path(f"cap-{i}-{cap_idx}", [(cx - 0.5 * w, v), (cx + 0.5 * w, v)], ink, 0.24)
            if b > c:
                rule("iqr" + str(i), cx - w, c, 2 * w, b - c, fill)
                path(
                    f"iqr-edge-{i}",
                    [
                        (cx - w, c),
                        (cx + w, c),
                        (cx + w, b),
                        (cx - w, b),
                        (cx - w, c),
                    ],
                    ink,
                    0.20,
                )
            path(f"median-{i}", [(cx - w, m), (cx + w, m)], ink, 0.48)
            text(label, cx - delta / 2.0, bottom + 1.1, delta, cat_pt, align="center", color=axis_ink)
    elif kind == "violin":
        delta = (right - left) / len(data["violins"])
        cat_pt = 6.1 if delta < 9.0 else tick_pt
        half_w = min(delta * 0.36, 9.0)
        for i, (label, prof) in enumerate(data["violins"].items(), 1):
            cx = px(i)
            a, b, m, c, d = map(py, prof["quartiles"])
            if not prof["degenerate"]:
                right_pts = [
                    (cx + half_w * dens, py(val))
                    for val, dens in zip(prof["grid"], prof["density"])
                ]
                left_pts = [
                    (cx - half_w * dens, py(val))
                    for val, dens in reversed(list(zip(prof["grid"], prof["density"])))
                ]
                outline_local = right_pts + left_pts
                polygon(
                    layout,
                    f"violin-body-{i}",
                    [(x + px_i, y + py_i) for px_i, py_i in outline_local],
                    fill,
                )
                path(f"violin-outline-{i}", [*outline_local, outline_local[0]], ink, 0.20)
                if a > d:
                    path(f"whisker-{i}", [(cx, a), (cx, d)], axis_ink, 0.20)
                iqr_w = max(0.55, min(1.15, half_w * 0.26))
                if b > c:
                    rule(f"iqr-{i}", cx - iqr_w, c, 2 * iqr_w, b - c, ink)
                med_r = max(0.42, min(0.68, iqr_w * 0.72))
                polygon(
                    layout,
                    f"median-dot-{i}",
                    _circle_points(x + cx, y + m, med_r, steps=10),
                    "#ffffff",
                )
                ring = _circle_points(cx, m, med_r, steps=10)
                path(f"median-ring-{i}", [*ring, ring[0]], ink, 0.20)
            else:
                bar_hw = max(1.2, half_w * 0.55)
                path(f"deg-bar-{i}", [(cx - bar_hw, m), (cx + bar_hw, m)], ink, 0.42)
                r = 0.72
                diamond = [(cx, m - r), (cx + r, m), (cx, m + r), (cx - r, m)]
                polygon(
                    layout,
                    f"deg-marker-{i}",
                    [(x + px_i, y + py_i) for px_i, py_i in diamond],
                    ink,
                )
            text(label, cx - delta / 2.0, bottom + 1.1, delta, cat_pt, align="center", color=axis_ink)
    else:
        points = [(px(a), py(b)) for a, b in zip(data["x"], data["y"])]
        if kind == "time":
            if "low" in data and data["low"] != data["high"]:
                lo_pts = [(px(a), py(b)) for a, b in zip(data["x"], data["low"])]
                hi_pts = [(px(a), py(b)) for a, b in zip(data["x"], data["high"])]
                band = [(x + px_i, y + py_i) for px_i, py_i in (*lo_pts, *reversed(hi_pts))]
                polygon(layout, "interval", band, fill)
                path("band-low", lo_pts, "#7fa6b3", 0.14)
                path("band-high", hi_pts, "#7fa6b3", 0.14)
            path("series", points, ink, 0.45)
            if len(points) <= 24:
                for i, (a, b) in enumerate(points):
                    polygon(
                        layout,
                        f"time-pt-{i}",
                        _circle_points(x + a, y + b, 0.45, steps=10),
                        ink,
                    )
        else:
            if kind == "scatter" and data.get("regression") == "linear" and "regression_line" in data:
                (rx0, ry0), (rx1, ry1) = data["regression_line"]
                path(
                    "regression",
                    [(px(rx0), py(ry0)), (px(rx1), py(ry1))],
                    accent_line,
                    0.42,
                )
            cap_w = min(0.95, max(0.55, (right - left) / max(len(points) * 5, 10)))
            for i, (a, b) in enumerate(points):
                if kind == "error":
                    lo, hi = py(data["low"][i]), py(data["high"][i])
                    if lo != hi:
                        path(f"interval-{i}", [(a, lo), (a, hi)], ink, 0.28)
                    for cap_idx, v in enumerate((lo, hi)):
                        path(f"cap-{i}-{cap_idx}", [(a - cap_w, v), (a + cap_w, v)], ink, 0.24)
                polygon(
                    layout,
                    kind + str(i),
                    _circle_points(x + a, y + b, 0.72, steps=12),
                    ink,
                )

    path("axis", [(left, top), (left, bottom), (right, bottom)], axis_ink, 0.22)
