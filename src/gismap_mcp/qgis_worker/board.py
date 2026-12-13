"""Compose native QGIS graphics alongside a live map, in print millimetres."""

from dataclasses import replace

from .board_plots import PLOTS, prepare_plot, render_plot

RAIL = 59


def validate(board):
    if not isinstance(board, dict) or set(board) - {
        "placement",
        "modules",
        "steps",
        "lang",
        "plots",
    }:
        raise ValueError("Invalid analysis board")
    order = board.get("modules")
    if (
        not isinstance(order, list)
        or not order
        or any(k not in ("summary", "bars", "workflow", *PLOTS) for k in order)
        or len(set(order)) != len(order)
    ):
        raise ValueError(
            "Choose unique board modules from summary, bars, workflow, histogram, scatter, box, error, time"
        )
    if board.get("placement") not in ("right", "bottom"):
        raise ValueError("Choose right or bottom for the analysis board")
    steps = board.get("steps", [])
    if "workflow" in order and (
        not isinstance(steps, list)
        or not 2 <= len(steps) <= 5
        or any(
            not isinstance(s, str)
            or not s.strip()
            or len(s) > 18
            or not s.isprintable()
            for s in steps
        )
    ):
        raise ValueError("Provide 2–5 workflow steps, each at most 18 characters")
    if board.get("lang", "zh") not in ("en", "zh"):
        raise ValueError("Choose zh or en for board.lang")
    plots = board.get("plots", {})
    if not isinstance(plots, dict) or set(plots) != set(order).intersection(PLOTS):
        raise ValueError(
            "Provide one board.plots configuration for each statistical plot"
        )
    for kind, spec in plots.items():
        prepare_plot(kind, spec)
    return board


def reserve(preset, width, stats):
    board = stats.get("board") if isinstance(stats, dict) else None
    if board is not None:
        validate(board)
        if stats.get("charts") != ["board"] or preset.map_count != 1:
            raise ValueError("An analysis board needs charts=['board'] and one map")
        width = width or 180
        if board["placement"] == "right":
            width -= RAIL
        if width < 85:
            raise ValueError("Print width too small for selected board modules")
    elif width and isinstance(stats, dict) and "marginals" in stats.get("charts", []):
        width -= 26
    if not width:
        return preset
    if width < 80 or width / preset.columns < 48:
        raise ValueError("Print width too small for this preset")
    return replace(preset, page=dict(preset.page, width_mm=width))


def _estimate_label_width_mm(label: str) -> float:
    width = 0.0
    for ch in str(label):
        width += 2.55 if ord(ch) > 127 else 1.35
    return width


def bars_label_width(classes, span: float, separate_bars: bool) -> float:
    """Compute a balanced class-label column width in millimetres."""
    if separate_bars:
        return max(16.0, span - 30.0)
    widest = max((_estimate_label_width_mm(c.get("label", "")) for c in classes), default=12.0)
    return round(max(15.0, min(24.0, span * 0.34, widest + 2.4)), 2)


def _polish_layout_legends(layout) -> None:
    """Replace QGIS's default 0-mm cosmetic raster swatch pen with a 0.15 mm stroke."""
    try:
        from qgis.core import QgsLayoutItemLegend
        from qgis.PyQt.QtGui import QColor
    except Exception:
        return
    if layout is None or not hasattr(layout, "items"):
        return
    border = QColor("#5f6c72")
    for item in layout.items():
        if not isinstance(item, QgsLayoutItemLegend):
            continue
        for setter, value in (
            ("setDrawRasterStroke", True),
            ("setRasterStrokeWidth", 0.15),
            ("setRasterStrokeColor", border),
        ):
            method = getattr(item, setter, None)
            if method is not None:
                try:
                    method(value)
                except Exception:
                    pass
        try:
            item.refresh()
        except Exception:
            pass


def draw(layout, preset, rect, summary, config):
    from .layout import _add_label, _size, _text_format, cjk_font
    from .map_charts import _line, _polygon

    _polish_layout_legends(layout)
    order = config["modules"]
    steps = config.get("steps", [])
    side = config["placement"] == "right"
    en = config.get("lang", summary["lang"]) == "en"
    classes = summary["classes"]
    ink = "#193847"
    muted = "#4a5d68"
    track = "#edf2f5"
    accent = summary["accent"]
    width, height = preset.width_mm, preset.height_mm
    stack = not side and width < 55 * len(order) + 6
    gap = 5.0 if side else (3.5 if stack else 6.0)
    x, y = (width + 1, rect["y_mm"]) if side else (6, height - 3.5)
    span = (
        RAIL - 7
        if side
        else width - 12
        if stack
        else (width - 12 - gap * (len(order) - 1)) / len(order)
    )
    ncols = 2 if span >= 73 and all(len(s) <= 12 for s in steps) else 1
    separate_bars = span < 65
    row = 7.4 if separate_bars else 5.5
    heights = {
        "summary": 30.0,
        "bars": (11.5 if separate_bars else 10.5) + row * len(classes),
        "workflow": 7.0 + row * ((len(steps) + ncols - 1) // ncols),
    }
    heights.update({k: 46.0 for k in PLOTS})
    if side:
        width += RAIL
        spare = (
            rect["height_mm"] - sum(heights[k] for k in order) - gap * (len(order) - 1)
        )
        if spare > 0:
            if "bars" in order and classes:
                target_row = min(8.0, row + spare / (len(classes) * 2.5))
                delta = (target_row - row) * len(classes)
                row = target_row
                heights["bars"] = 11.5 + row * len(classes)
                spare = max(0.0, spare - delta)
            flexible = [k for k in order if k in PLOTS or k == "summary"]
            if flexible and spare > 0:
                per = min(34.0, spare / len(flexible))
                for k in flexible:
                    heights[k] += per
    if stack or side:
        bottom = y + sum(heights[k] for k in order) + gap * (len(order) - 1)
    else:
        bottom = y + max(heights[k] for k in order)
    bottom_margin = 5.5 if side else 4.5
    height = max(height, bottom + bottom_margin)
    if height > 400:
        raise ValueError("Too many classes or modules for this board")
    layout.pageCollection().pages()[0].setPageSize(_size(width, height))
    sections = []

    def text(value, dx, dy, wide, pt=7, bold=False, align="left", color=ink):
        item = _add_label(
            layout,
            value,
            {"x_mm": x + dx, "y_mm": y + dy, "width_mm": wide, "height_mm": 5},
            pt,
            align=align,
            color=color,
            bold=bold,
        )
        if en:
            item.setTextFormat(
                _text_format(cjk_font(pt, bold=bold, family="Arial"), color)
            )
        item.setId(f"board-{key}-{dx}-{dy}")

    def rule(name, dx, dy, length, thick, color):
        a, b = x + dx, y + dy
        _polygon(
            layout,
            "board-" + key + "-" + name,
            [(a, b), (a + length, b), (a + length, b + thick), (a, b + thick)],
            color,
        )

    headings = {
        "summary": summary["label"] + (" distribution" if en else "空间分布"),
        "bars": "Area by class" if en else "分类面积与占比",
        "workflow": "Methods" if en else "分析流程",
    }
    for index, key in enumerate(order):
        high = heights[key]
        panel = f"({chr(98 + index)})"
        section = {
            "module": key,
            "panel": panel,
            "x_mm": x,
            "y_mm": y,
            "width_mm": span,
            "height_mm": high,
        }
        sections.append(section)
        heading = headings[key] if key in headings else config["plots"][key]["title"]
        text(f"{panel}  {heading}", 0, 0, span, 8.5, True)
        if key == "summary":
            series = summary["west_to_east_km2"]
            peak = max(series)
            text(
                f"{summary['selected_km2']:,.2f} km²  ({summary['selected_percent']:.2f}%)",
                0,
                5,
                span,
            )
            base = high - 5
            if peak > 0:
                pts = [(x, y + base)]
                for i, val in enumerate(series):
                    py = y + base - (base - 11) * val / peak
                    pts.extend(
                        [
                            (x + span * i / len(series), py),
                            (x + span * (i + 1) / len(series), py),
                        ]
                    )
                _polygon(layout, "Eastings", [*pts, (x + span, y + base)], accent)
            rule("axis", 0, base, span, 0.2, ink)
            text("W", 0, base + 0.6, 6)
            text("E", span - 6, base + 0.6, 6, align="right")
            note = "Peak" if en else "峰值"
            text(f"{note} {peak:.3g} km²", 6, base + 0.6, span - 12, align="center")
        elif key == "bars":
            label_width = bars_label_width(classes, span, separate_bars)
            bar_max = span if separate_bars else max(10.0, span - 30.0 - label_width)
            text("Class" if en else "类别", 0, 5.0, label_width, 6.8, color=muted)
            text("km²", span - 30, 5.0, 17, 6.8, align="right", color=muted)
            text("%", span - 13, 5.0, 13, 6.8, align="right", color=muted)
            rule("header", 0, 9.2, span, 0.2, "#99aab4")
            max_pct = max(c["percent"] for c in classes)
            for i, c in enumerate(classes):
                dy = 10.2 + row * i
                text(c["label"], 0, dy, label_width)
                length = bar_max * c["percent"] / max_pct if max_pct > 0 else 0.0
                if separate_bars:
                    rule(f"track-{i}", 0, dy + 3.9, bar_max, 2.2, track)
                    if length > 0:
                        rule(str(i), 0, dy + 3.9, length, 2.2, c["color"])
                else:
                    rule(f"track-{i}", label_width, dy + 0.7, bar_max, 2.4, track)
                    if length > 0:
                        rule(str(i), label_width, dy + 0.7, length, 2.4, c["color"])
                area = summary["area_km2"] * c["percent"] / 100
                text(f"{area:,.2f}", span - 29, dy, 16, align="right")
                text(f"{c['percent']:.2f}", span - 13, dy, 13, align="right")
            rule("footer", 0, 10.2 + row * len(classes) + 0.4, span, 0.16, "#c8d5da")
        elif key == "workflow":
            for i, label in enumerate(steps):
                dx, dy = (i % ncols) * span / ncols, 6 + 6 * (i // ncols)
                text(f"{i + 1:02}", dx, dy, 5, bold=True, color="#326473")
                text(label, dx + 6, dy, span / ncols - 6)
        else:
            plot = prepare_plot(key, config["plots"][key])
            section["plot"] = plot
            render_plot(layout, section, text, rule, _line, _polygon)
        if side or stack:
            y += high + gap
        else:
            x += span + gap
    summary["sections"] = sections
    return replace(
        preset,
        page=dict(
            preset.page,
            width_mm=width,
            height_mm=height,
            orientation="portrait" if height > width else "landscape",
        ),
    )
