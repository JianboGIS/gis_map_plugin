"""Compose native QGIS graphics alongside a live map, in print millimetres."""

from dataclasses import dataclass, replace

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
        allowed_names = ", ".join(("summary", "bars", "workflow", *PLOTS))
        raise ValueError(
            f"Choose unique board modules from {allowed_names}"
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
        if stats.get("charts") != ["board"] or preset.map_count < 1:
            raise ValueError(
                "An analysis board needs charts=['board'] and at least one map"
            )
        width = width or (preset.width_mm if preset.map_count > 1 else 180)
        if board["placement"] == "right":
            width -= RAIL
        if width < 85:
            raise ValueError("Print width too small for selected board modules")
        if (
            preset.map_count > 1
            and board["placement"] == "right"
            and width / preset.columns < 40
        ):
            raise ValueError(
                "Print width too small for multi-panel maps beside a right analysis "
                "board"
            )
    elif width and isinstance(stats, dict) and "marginals" in stats.get("charts", []):
        width -= 26
    if not width:
        return preset
    if preset.map_count > 1:
        min_col = (
            40.0
            if (preset.columns <= 2 and preset.legend.get("position") != "right")
            else 42.0
        )
        if width < 80 or width / preset.columns < min_col:
            raise ValueError("Print width too small for this preset")
    elif width < 80 or width / preset.columns < 48:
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
        return round(max(16.0, span - 32.5), 2)
    widest = max(
        (_estimate_label_width_mm(c.get("label", "")) for c in classes), default=12.0
    )
    return round(max(15.0, min(24.0, span * 0.32, widest + 2.4)), 2)


@dataclass(frozen=True)
class _BoardGrid:
    width: float
    height: float
    span: float
    heights: dict
    row_heights: list
    grid_cols: int
    gap: float
    row_gap: float
    x0: float
    y0: float
    row: float
    ncols: int
    separate_bars: bool


def _board_grid(
    layout, preset, rect, order, steps, classes, side, start_panel_index,
    anchor_y_mm, top_y_mm, grid_height_mm, footer_reserve_mm,
):
    from .layout import _size
    from .map_charts import _line

    width, height = preset.width_mm, preset.height_mm
    compact_page = width <= 95.0
    side_top = float(top_y_mm) if top_y_mm is not None else float(rect["y_mm"])
    side_height = (
        float(grid_height_mm)
        if grid_height_mm is not None
        else float(rect["height_mm"])
    )
    bottom_start = float(anchor_y_mm) if anchor_y_mm is not None else (height - 3.5)
    margin_x = 4.0 if (start_panel_index > 1 and compact_page) else 6.0
    if side:
        grid_cols = 1
        gap = 5.0
        row_gap = 5.0
        x0, y0 = width + 1, side_top
        span = RAIL - 7
    elif width >= 55 * len(order) + margin_x:
        grid_cols = len(order)
        gap = 6.0
        row_gap = 4.5
        x0, y0 = margin_x, bottom_start
        span = (width - 2.0 * margin_x - gap * (grid_cols - 1)) / grid_cols
    elif width >= 116.0 and len(order) >= 3:
        grid_cols = 2
        gap = 5.5
        row_gap = 4.5
        x0, y0 = margin_x, bottom_start
        span = (width - 2.0 * margin_x - gap) / 2.0
    else:
        grid_cols = 1
        gap = 3.5
        row_gap = 3.5
        x0, y0 = margin_x, bottom_start
        span = width - 2.0 * margin_x
    ncols = 2 if span >= 73 and all(len(s) <= 12 for s in steps) else 1
    separate_bars = span < 65
    row = 7.4 if separate_bars else 5.5
    heights = {
        "summary": 31.0,
        "bars": (11.5 if separate_bars else 10.5) + row * len(classes),
        "workflow": 7.0 + row * ((len(steps) + ncols - 1) // ncols),
    }
    heights.update({k: 48.0 for k in PLOTS})
    if side:
        width += RAIL
        spare = (
            side_height - sum(heights[k] for k in order) - row_gap * (len(order) - 1)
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
    rows_order = [order[i : i + grid_cols] for i in range(0, len(order), grid_cols)]
    row_heights = [max(heights[k] for k in row_keys) for row_keys in rows_order]
    bottom = y0 + sum(row_heights) + row_gap * max(0, len(row_heights) - 1)
    bottom_margin = (5.5 if side else 4.5) + max(0.0, float(footer_reserve_mm))
    height = max(height, bottom + bottom_margin)
    if height > 420:
        raise ValueError("Too many classes or modules for this board")
    layout.pageCollection().pages()[0].setPageSize(_size(width, height))
    if not side and start_panel_index > 1:
        div_y = max(2.0, y0 - 2.2)
        _line(
            layout,
            "board-divider",
            [(x0, div_y), (width - margin_x, div_y)],
            "#b8c8d0",
            0.16,
        )
    return _BoardGrid(
        width, height, span, heights, row_heights, grid_cols, gap, row_gap,
        x0, y0, row, ncols, separate_bars,
    )


def _section_tools(layout, section, body_pt, en, ink):
    from .layout import _add_label, _text_format, cjk_font
    from .map_charts import _polygon

    x, y, key = section["x_mm"], section["y_mm"], section["module"]

    def text(value, dx, dy, wide, pt=None, bold=False, align="left", color=ink):
        size_pt = body_pt if pt is None else pt
        item = _add_label(
            layout,
            value,
            {"x_mm": x + dx, "y_mm": y + dy, "width_mm": wide, "height_mm": 5},
            size_pt,
            align=align,
            color=color,
            bold=bold,
        )
        if en:
            item.setTextFormat(
                _text_format(cjk_font(size_pt, bold=bold, family="Arial"), color)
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

    return text, rule


def _draw_summary(layout, section, summary, text, rule, body_pt, en, ink):
    from .map_charts import _polygon

    x, y = section["x_mm"], section["y_mm"]
    high, span = section["height_mm"], section["width_mm"]
    accent = summary["accent"]
    series = summary["west_to_east_km2"]
    peak = max(series)
    text(
        f"{summary['selected_km2']:,.2f} km²  ({summary['selected_percent']:.2f}%)",
        0,
        5,
        span,
    )
    base = high - 5.4
    if peak > 0:
        pts = [(x, y + base)]
        for i, val in enumerate(series):
            py = y + base - (base - 11.2) * val / peak
            pts.extend(
                [
                    (x + span * i / len(series), py),
                    (x + span * (i + 1) / len(series), py),
                ]
            )
        _polygon(layout, "Eastings", [*pts, (x + span, y + base)], accent)
    rule("axis", 0, base, span, 0.2, ink)
    foot_pt = 6.3 if span < 56.0 else body_pt
    text("W", 0, base + 0.7, 5, foot_pt)
    text("E", span - 5, base + 0.7, 5, foot_pt, align="right")
    note = "Peak" if en else "峰值"
    text(f"{note} {peak:.3g} km²", 5, base + 0.7, span - 10, foot_pt, align="center")


def _draw_class_bars(grid, summary, text, rule, header_pt, en):
    span, row, separate_bars = grid.span, grid.row, grid.separate_bars
    classes = summary["classes"]
    muted = "#4a5d68"
    track = "#edf2f5"
    label_width = bars_label_width(classes, span, separate_bars)
    bar_x0 = 0.0 if separate_bars else label_width + 1.0
    bar_max = span if separate_bars else max(10.0, span - 33.5 - label_width)
    text("Class" if en else "类别", 0, 5.0, label_width, header_pt, color=muted)
    text("km²", span - 31.5, 5.0, 17.5, header_pt, align="right", color=muted)
    text("%", span - 12.5, 5.0, 12.5, header_pt, align="right", color=muted)
    rule("header", 0, 9.2, span, 0.2, "#99aab4")
    max_pct = max((c["percent"] for c in classes), default=0.0)
    for i, c in enumerate(classes):
        dy = 10.2 + row * i
        text(c["label"], 0, dy, label_width)
        length = bar_max * c["percent"] / max_pct if max_pct > 0 else 0.0
        if separate_bars:
            rule(f"track-{i}", 0, dy + 3.9, bar_max, 2.2, track)
            if length > 0:
                rule(str(i), 0, dy + 3.9, length, 2.2, c["color"])
        else:
            rule(f"track-{i}", bar_x0, dy + 0.7, bar_max, 2.4, track)
            if length > 0:
                rule(str(i), bar_x0, dy + 0.7, length, 2.4, c["color"])
        area = summary["area_km2"] * c["percent"] / 100
        text(f"{area:,.2f}", span - 31.5, dy, 17.5, align="right")
        text(f"{c['percent']:.2f}", span - 12.5, dy, 12.5, align="right")
    rule("footer", 0, 10.2 + row * len(classes) + 0.4, span, 0.16, "#c8d5da")


def draw(
    layout,
    preset,
    rect,
    summary,
    config,
    *,
    start_panel_index: int = 1,
    panel_labels=(),
    anchor_y_mm: float | None = None,
    top_y_mm: float | None = None,
    grid_height_mm: float | None = None,
    footer_reserve_mm: float = 0.0,
):
    from .layout_geometry import panel_letter_for_index, short_panel_token
    from .map_charts import _line, _polygon

    order = config["modules"]
    steps = config.get("steps", [])
    side = config["placement"] == "right"
    en = config.get("lang", summary["lang"]) == "en"
    classes = summary["classes"]
    ink = "#193847"
    compact_page = preset.width_mm <= 95.0
    heading_pt = float(preset.panel_label_pt or (8.0 if compact_page else 8.5))
    body_pt = (6.8 if en else 6.6) if compact_page else 7.0
    header_pt = 6.4 if compact_page else 6.8
    grid = _board_grid(
        layout, preset, rect, order, steps, classes, side, start_panel_index,
        anchor_y_mm, top_y_mm, grid_height_mm, footer_reserve_mm,
    )
    span, ncols = grid.span, grid.ncols
    width, height = grid.width, grid.height
    sections = []

    attr_suffix = ""
    if start_panel_index > 1 and summary.get("scope") == "single_panel":
        attr_token = short_panel_token(
            summary.get("attributed_panel"),
            int(summary.get("attributed_panel_index", 0)),
        )
        attr_suffix = f" · {attr_token}"
    headings = {
        "summary": summary["label"]
        + (" distribution" if en else "空间分布")
        + attr_suffix,
        "bars": ("Area by class" if en else "分类面积与占比") + attr_suffix,
        "workflow": "Methods" if en else "分析流程",
    }
    for index, key in enumerate(order):
        row_idx, col_idx = divmod(index, grid.grid_cols)
        x = grid.x0 + col_idx * (span + grid.gap)
        y = grid.y0 + sum(grid.row_heights[:row_idx]) + grid.row_gap * row_idx
        high = (
            grid.row_heights[row_idx]
            if grid.grid_cols > 1 and key in PLOTS
            else grid.heights[key]
        )
        panel = panel_letter_for_index(start_panel_index + index, panel_labels)
        section = {
            "module": key,
            "panel": panel,
            "x_mm": x,
            "y_mm": y,
            "width_mm": span,
            "height_mm": high,
        }
        if key in ("summary", "bars") and summary.get("attributed_layer"):
            section["attributed_layer"] = summary["attributed_layer"]
            if "attributed_panel" in summary:
                section["attributed_panel"] = summary["attributed_panel"]
            elif "attributed_panels" in summary:
                section["attributed_panels"] = list(summary["attributed_panels"])
        sections.append(section)
        heading = headings[key] if key in headings else config["plots"][key]["title"]
        text, rule = _section_tools(layout, section, body_pt, en, ink)
        text(f"{panel}  {heading}", 0, 0, span, heading_pt, True)
        if key == "summary":
            _draw_summary(layout, section, summary, text, rule, body_pt, en, ink)
        elif key == "bars":
            _draw_class_bars(grid, summary, text, rule, header_pt, en)
        elif key == "workflow":
            for i, label in enumerate(steps):
                dx, dy = (i % ncols) * span / ncols, 6 + 6 * (i // ncols)
                text(f"{i + 1:02}", dx, dy, 5, bold=True, color="#326473")
                text(label, dx + 6, dy, span / ncols - 6)
        else:
            plot = prepare_plot(key, config["plots"][key])
            section["plot"] = plot
            render_plot(layout, section, text, rule, _line, _polygon)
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
