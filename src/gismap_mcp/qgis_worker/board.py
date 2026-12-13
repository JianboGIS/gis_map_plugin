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


def draw(layout, preset, rect, summary, config):
    from .layout import _add_label, _size, _text_format, cjk_font
    from .map_charts import _line, _polygon

    order = config["modules"]
    steps = config.get("steps", [])
    side = config["placement"] == "right"
    en = config.get("lang", summary["lang"]) == "en"
    classes = summary["classes"]
    ink = "#193847"
    accent = summary["accent"]
    width, height = preset.width_mm, preset.height_mm
    stack = not side and width < 55 * len(order) + 6
    gap = 3 if side or stack else 6
    x, y = (width + 1, rect["y_mm"]) if side else (6, height - 3)
    span = (
        RAIL - 7
        if side
        else width - 12
        if stack
        else (width - 12 - gap * (len(order) - 1)) / len(order)
    )
    ncols = 2 if span >= 73 and all(len(s) <= 12 for s in steps) else 1
    separate_bars = span < 65
    row = 8 if separate_bars else 6
    heights = {
        "summary": 30,
        "bars": 12 + row * len(classes),
        "workflow": 7 + row * ((len(steps) + ncols - 1) // ncols),
    }
    heights.update({k: 46 for k in PLOTS})
    if side:
        width += RAIL
        spare = (
            rect["height_mm"] - sum(heights[k] for k in order) - gap * (len(order) - 1)
        )
        if spare > 0:
            if "bars" in order:
                row = min(10, 8 + spare / len(classes))
                heights["bars"] = 12 + row * len(classes)
                spare -= (row - 8) * len(classes)
            flexible = [k for k in order if k in PLOTS or k == "summary"]
            for k in flexible:
                heights[k] += min(30, spare / len(flexible))
    if stack or side:
        bottom = y + sum(heights[k] for k in order) + gap * (len(order) - 1)
    else:
        bottom = y + max(heights[k] for k in order)
    height = max(height, bottom + 6)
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
            rule("axis", 0, base, span, 0.18, ink)
            text("W", 0, base + 0.6, 6)
            text("E", span - 6, base + 0.6, 6, align="right")
            note = "Peak" if en else "峰值"
            text(f"{note} {peak:.3g} km²", 6, base + 0.6, span - 12, align="center")
        elif key == "bars":
            label_width = span - 30 if separate_bars else min(23, span * 0.32)
            text("Class" if en else "类别", 0, 5, label_width)
            text("km²", span - 30, 5, 17, align="right")
            text("%", span - 13, 5, 13, align="right")
            rule("header", 0, 9.4, span, 0.18, "#99aab4")
            max_pct = max(c["percent"] for c in classes)
            for i, c in enumerate(classes):
                dy = 10.5 + row * i
                text(c["label"], 0, dy, label_width)
                length = (
                    (span if separate_bars else span - 29 - label_width)
                    * c["percent"]
                    / max_pct
                )
                if length:
                    if separate_bars:
                        rule(str(i), 0, dy + 4, length, 2.2, c["color"])
                    else:
                        rule(str(i), label_width, dy + 0.5, length, 2.5, c["color"])
                area = summary["area_km2"] * c["percent"] / 100
                text(f"{area:,.2f}", span - 29, dy, 16, align="right")
                text(f"{c['percent']:.2f}", span - 13, dy, 13, align="right")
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
