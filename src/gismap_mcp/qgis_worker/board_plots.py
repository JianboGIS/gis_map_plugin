"""Validated numerical inputs and editable native plot items for analysis boards."""

import itertools
import math

PLOTS = ("histogram", "box", "scatter", "error", "time")


def _numbers(values, limit=256):
    if (
        not isinstance(values, list)
        or not 1 <= len(values) <= limit
        or not all(type(v) in (float, int) and math.isfinite(v) for v in values)
    ):
        raise ValueError(f"Provide a list of 1–{limit} finite numbers")
    return values


def prepare_plot(kind, spec):
    """Return all coordinates needed to reproduce a data panel."""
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
        "histogram": {"edges", "counts"},
        "box": {"groups"},
        "scatter": {"x", "y"},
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
        data.update(x=edges, y=counts)
        ymin, ymax = 0, max(counts)
    elif kind == "box":
        import numpy as np

        groups = data.pop("groups", None)
        if (
            not isinstance(groups, dict)
            or not 1 <= len(groups) <= 5
            or not all(isinstance(k, str) and 1 <= len(k) <= 6 for k in groups)
        ):
            raise ValueError("Supply 1–5 labelled groups with short names")
        boxes = {
            k: np.percentile(_numbers(v, 100000), [0, 25, 50, 75, 100]).tolist()
            for k, v in groups.items()
        }
        data.update(boxes=boxes, x=[0.5, len(boxes) + 0.5], whiskers="min-max")
        ymin, ymax = (
            min(row[0] for row in boxes.values()),
            max(row[-1] for row in boxes.values()),
        )
    else:
        x, y = _numbers(data.get("x")), _numbers(data.get("y"))
        if len(x) != len(y) or (kind == "time" and (len(x) < 2 or sorted(set(x)) != x)):
            raise ValueError(
                "Match x and y lengths and use strictly increasing time values"
            )
        ymin, ymax = min(y), max(y)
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


def render_plot(layout, section, text, rule, line, polygon):
    """Draw at final print size. All coordinates below are millimetres."""
    data, kind = section["plot"], section["module"]
    x, y, span = section["x_mm"], section["y_mm"], section["width_mm"]
    left = 9.5 if span < 50.0 else 10.5
    right, top, bottom = span - 4.0, 11.5, section["height_mm"] - 10.0
    xmin, xmax, ymin, ymax = data["bounds"]
    ink, fill = "#215c74", "#b7d9dc"
    axis_ink, muted = "#26414f", "#4a5d68"

    def px(v):
        return left + (v - xmin) / (xmax - xmin) * (right - left)

    def py(v):
        return bottom - (v - ymin) / (ymax - ymin) * (bottom - top)

    def path(name, points, color=ink, width=0.3):
        line(
            layout, kind + "-" + name, [(x + a, y + b) for a, b in points], color, width
        )

    desc = data.get("interval") or ("min–max" if kind == "box" else "")
    text(data["ylabel"] + (" · " + desc if desc else ""), 0, 5.2, span, 6.8, color=muted)
    for idx, v in enumerate((ymin, (ymin + ymax) / 2, ymax)):
        tick = f"{v / 1000:.3g}k" if 1e4 <= abs(v) < 1e6 else f"{v:.3g}"
        text(tick, 0, py(v) - 1.7, left - 1.3, 6.8, align="right", color=axis_ink)
        path(f"ytick-{idx}", [(left - 0.8, py(v)), (left, py(v))], axis_ink, 0.18)
        if idx > 0:
            path(f"grid-{idx}", [(left, py(v)), (right, py(v))], "#d4e0e5", 0.15)
    if kind != "box":
        x_ticks = (
            (xmin, (xmin + xmax) / 2, xmax)
            if (right - left) >= 28
            else (xmin, xmax)
        )
        for idx, v in enumerate(x_ticks):
            tx = px(v)
            path(f"xtick-{idx}", [(tx, bottom), (tx, bottom + 0.8)], axis_ink, 0.18)
            box_x = max(0.0, min(span - 8.0, tx - 4.0))
            text(f"{v:.5g}", box_x, bottom + 1.2, 8.0, 6.8, align="center", color=axis_ink)
    text(data["xlabel"], left, bottom + 5.0, right - left, 6.9, align="center", color=axis_ink)
    if kind == "histogram":
        for i, count in enumerate(data["counts"]):
            if count:
                l, r = px(data["edges"][i]), px(data["edges"][i + 1])
                bar_w = (r - l) * 0.90
                bar_x = l + (r - l - bar_w) * 0.5
                rule(str(i), bar_x, py(count), bar_w, bottom - py(count), ink)
    elif kind == "box":
        delta = (right - left) / len(data["boxes"])
        for i, (label, values) in enumerate(data["boxes"].items(), 1):
            cx, w = px(i), delta * 0.26
            a, b, m, c, d = map(py, values)
            path("range", [(cx, a), (cx, d)])
            for v in (a, d):
                path("cap", [(cx - 0.5 * w, v), (cx + 0.5 * w, v)])
            if b > c:
                rule("iqr" + str(i), cx - w, c, 2 * w, b - c, fill)
            path("median", [(cx - w, m), (cx + w, m)], width=0.45)
            text(label, cx - delta / 2, bottom + 1.2, delta, 6.8, align="center", color=axis_ink)
    else:
        points = [(px(a), py(b)) for a, b in zip(data["x"], data["y"])]
        if kind == "time":
            if "low" in data and data["low"] != data["high"]:
                band = [
                    (x + px(a), y + py(b))
                    for bound in ("low", "high")
                    for a, b in list(zip(data["x"], data[bound]))[
                        :: 1 if bound == "low" else -1
                    ]
                ]
                polygon(layout, "interval", band, fill)
            path("series", points, width=0.45)
        else:
            for i, (a, b) in enumerate(points):
                if kind == "error":
                    lo, hi = py(data["low"][i]), py(data["high"][i])
                    if lo != hi:
                        path("interval", [(a, lo), (a, hi)])
                    for v in (lo, hi):
                        path("cap", [(a - 0.8, v), (a + 0.8, v)])
                polygon(
                    layout,
                    kind + str(i),
                    [
                        (
                            x + a + 0.75 * math.cos(j * math.tau / 12),
                            y + b + 0.75 * math.sin(j * math.tau / 12),
                        )
                        for j in range(12)
                    ],
                    ink,
                )
    path("axis", [(left, top), (left, bottom), (right, bottom)], axis_ink, 0.22)
