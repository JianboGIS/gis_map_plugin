"""Compact native 3x3 vector legend builder for bivariate rule-based layers.

Pure-Python geometry, rule-label parsing and interval formatting live at module
top level so unit tests can exercise them without PyQGIS.  All ``qgis.*``
imports remain function-local.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from .bivariate_spec import (
    extract_bivariate_spec as extract_bivariate_spec,
    format_bivariate_intervals as format_bivariate_intervals,
    parse_bivariate_filter_expressions as parse_bivariate_filter_expressions,
    parse_bivariate_rule_labels as parse_bivariate_rule_labels,
)
from .layout_geometry import estimate_text_width_mm

MIN_READABLE_PT = 6.0


def _wrap_axis_title(text: str, max_width_mm: float, font_pt: float) -> tuple[str, int]:
    clean = str(text or "").strip()
    if estimate_text_width_mm(clean, font_pt) <= max_width_mm:
        return clean, 1
    for sep in ("_", " ", "-"):
        if sep in clean:
            parts = clean.split(sep)
            mid = len(parts) // 2
            line1 = sep.join(parts[:mid]) + sep
            line2 = sep.join(parts[mid:])
            if (
                estimate_text_width_mm(line1, font_pt) <= max_width_mm * 1.05
                and estimate_text_width_mm(line2, font_pt) <= max_width_mm * 1.05
            ):
                return f"{line1}\n{line2}", 2
    half = max(1, len(clean) // 2)
    return f"{clean[:half]}\n{clean[half:]}", 2


def _layout_x_axis(
    x_labels: Sequence[str],
    x_widths: Sequence[float],
    *,
    grid_x: float,
    grid_y: float,
    grid_w: float,
    cell_w: float,
    cell_h: float,
    total_w: float,
    axis_pt: float,
    label_h: float,
    single_row_x: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    grid_bottom = grid_y + 3.0 * cell_h
    tick_specs: list[dict[str, Any]] = []
    x_label_boxes: list[dict[str, Any]] = []

    if single_row_x:
        row_y = round(grid_bottom + 1.4, 2)
        for col in range(3):
            cx = grid_x + (col + 0.5) * cell_w
            w = max(x_widths[col], cell_w)
            tick_specs.append(
                {
                    "x_mm": round(cx - 0.11, 2),
                    "y_mm": round(grid_bottom, 2),
                    "width_mm": 0.22,
                    "height_mm": 1.1,
                }
            )
            x_label_boxes.append(
                {
                    "text": x_labels[col],
                    "x_mm": round(cx - w / 2.0, 2),
                    "y_mm": row_y,
                    "width_mm": round(w, 2),
                    "height_mm": label_h,
                    "pt": axis_pt,
                }
            )
        return tick_specs, x_label_boxes, row_y + label_h + 1.0

    row_a_y = round(grid_bottom + 1.5, 2)
    row_b_y = round(row_a_y + label_h + 0.85, 2)
    for col in (0, 2):
        cx = grid_x + (col + 0.5) * cell_w
        w = max(x_widths[col], cell_w + 1.0)
        lx = max(0.2, min(total_w - 0.2 - w, cx - w / 2.0))
        tick_specs.append(
            {
                "x_mm": round(cx - 0.11, 2),
                "y_mm": round(grid_bottom, 2),
                "width_mm": 0.22,
                "height_mm": 1.2,
            }
        )
        x_label_boxes.append(
            {
                "text": x_labels[col],
                "x_mm": round(lx, 2),
                "y_mm": row_a_y,
                "width_mm": round(w, 2),
                "height_mm": label_h,
                "pt": axis_pt,
            }
        )
    mid_cx = grid_x + 1.5 * cell_w
    mid_w = max(x_widths[1] + 0.8, grid_w)
    mid_x = max(0.2, min(total_w - 0.2 - mid_w, mid_cx - mid_w / 2.0))
    tick_specs.append(
        {
            "x_mm": round(mid_cx - 0.11, 2),
            "y_mm": round(grid_bottom, 2),
            "width_mm": 0.22,
            "height_mm": round(row_b_y - grid_bottom - 0.25, 2),
        }
    )
    x_label_boxes.insert(
        1,
        {
            "text": x_labels[1],
            "x_mm": round(mid_x, 2),
            "y_mm": row_b_y,
            "width_mm": round(mid_w, 2),
            "height_mm": label_h,
            "pt": axis_pt,
        },
    )
    return tick_specs, x_label_boxes, row_b_y + label_h + 1.0


def _build_grid_cells_and_y_labels(
    colors: Sequence[Sequence[str]],
    y_labels: Sequence[str],
    *,
    grid_x: float,
    grid_y: float,
    cell_w: float,
    cell_h: float,
    y_label_w: float,
    outer_pad: float,
    axis_pt: float,
    label_h: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cells: list[dict[str, Any]] = []
    y_label_boxes: list[dict[str, Any]] = []
    # Row 2 (high Y) sits at top of matrix, row 0 (low Y) sits at bottom.
    for display_row, data_row in enumerate((2, 1, 0)):
        cy = round(grid_y + display_row * cell_h, 2)
        for col in range(3):
            cells.append(
                {
                    "row": data_row,
                    "col": col,
                    "color": str(colors[data_row][col]),
                    "x_mm": round(grid_x + col * cell_w, 2),
                    "y_mm": cy,
                    "width_mm": round(cell_w, 2),
                    "height_mm": round(cell_h, 2),
                }
            )
        ly = round(cy + (cell_h - label_h) / 2.0, 2)
        y_label_boxes.append(
            {
                "text": y_labels[data_row],
                "x_mm": round(outer_pad, 2),
                "y_mm": ly,
                "width_mm": round(y_label_w, 2),
                "height_mm": label_h,
                "pt": axis_pt,
            }
        )
    return cells, y_label_boxes


def _measure_matrix_box(
    x_field: str,
    y_field: str,
    x_labels: Sequence[str],
    y_labels: Sequence[str],
    *,
    legend_pt: float,
    max_width_mm: float | None,
) -> dict[str, Any]:
    base_pt = max(MIN_READABLE_PT, float(legend_pt))
    axis_pt = max(MIN_READABLE_PT, min(7.5, base_pt - 0.5))
    title_pt = max(6.5, min(8.5, base_pt))
    header_pt = max(7.0, min(9.5, base_pt + 0.5))

    y_title_raw = f"{y_field} ↑"
    x_title_raw = f"{x_field} →"
    y_label_w = max(estimate_text_width_mm(lbl, axis_pt) for lbl in y_labels) + 1.8
    x_widths = [estimate_text_width_mm(lbl, axis_pt) + 1.4 for lbl in x_labels]

    cell_w, cell_h, y_gap, outer_pad = 7.4, 5.4, 1.4, 1.0
    min_cell_w_for_outer = (x_widths[0] * 0.5 + x_widths[2] * 0.5 + 1.6) / 2.0
    cell_w = max(cell_w, min(10.0, min_cell_w_for_outer))
    right_overhang = max(0.0, x_widths[2] * 0.5 - cell_w * 0.5)
    grid_offset_x = outer_pad + y_label_w + y_gap
    grid_w = 3.0 * cell_w

    if max_width_mm is not None and max_width_mm > 24.0:
        avail_grid = float(max_width_mm) - grid_offset_x - right_overhang - outer_pad
        if avail_grid < grid_w:
            cell_w = max(5.6, avail_grid / 3.0)
            grid_w = 3.0 * cell_w
            right_overhang = max(0.0, x_widths[2] * 0.5 - cell_w * 0.5)

    single_row_x = (
        x_widths[0] * 0.5 + x_widths[1] * 0.5 + 1.2 <= cell_w
        and x_widths[1] * 0.5 + x_widths[2] * 0.5 + 1.2 <= cell_w
    )
    natural_w = max(
        grid_offset_x + grid_w + right_overhang + outer_pad,
        x_widths[1] + 2.0 * outer_pad,
        estimate_text_width_mm(y_title_raw, title_pt) + 2.0 * outer_pad,
        estimate_text_width_mm(x_title_raw, title_pt) + 2.0 * outer_pad,
    )
    total_w = (
        min(float(max_width_mm), natural_w)
        if (max_width_mm is not None and max_width_mm > 24.0)
        else natural_w
    )
    total_w = max(total_w, grid_offset_x + grid_w + right_overhang + outer_pad)
    return {
        "axis_pt": axis_pt,
        "title_pt": title_pt,
        "header_pt": header_pt,
        "y_title_raw": y_title_raw,
        "x_title_raw": x_title_raw,
        "y_label_w": y_label_w,
        "x_widths": x_widths,
        "cell_w": cell_w,
        "cell_h": cell_h,
        "outer_pad": outer_pad,
        "grid_offset_x": grid_offset_x,
        "grid_w": grid_w,
        "single_row_x": single_row_x,
        "total_w": total_w,
    }


def _make_text_box(
    text: str, x_mm: float, y_mm: float, width_mm: float, height_mm: float, pt: float
) -> dict[str, Any]:
    return {
        "text": text,
        "x_mm": round(x_mm, 2),
        "y_mm": round(y_mm, 2),
        "width_mm": round(width_mm, 2),
        "height_mm": round(height_mm, 2),
        "pt": pt,
    }


def plan_bivariate_matrix_layout(
    spec: Mapping[str, Any],
    *,
    legend_pt: float = 7.5,
    max_width_mm: float | None = None,
    header_title: str | None = None,
    number_format: str | None = None,
    precision: int | None = None,
) -> dict[str, Any]:
    """Compute collision-free millimeter geometry for a 3x3 bivariate matrix key."""

    x_field = str(spec.get("x_field") or "X")
    y_field = str(spec.get("y_field") or "Y")
    x_labels = format_bivariate_intervals(
        spec["x_cuts"], number_format=number_format, precision=precision
    )
    y_labels = format_bivariate_intervals(
        spec["y_cuts"], number_format=number_format, precision=precision
    )
    colors = spec.get("colors") or [["#E8E8E8"] * 3 for _ in range(3)]
    dims = _measure_matrix_box(
        x_field, y_field, x_labels, y_labels,
        legend_pt=legend_pt, max_width_mm=max_width_mm,
    )
    axis_pt, title_pt, header_pt = dims["axis_pt"], dims["title_pt"], dims["header_pt"]
    outer_pad, total_w = dims["outer_pad"], dims["total_w"]
    avail_title_w = max(18.0, total_w - 2.0 * outer_pad)
    y_title, y_lines = _wrap_axis_title(dims["y_title_raw"], avail_title_w, title_pt)
    x_title, x_lines = _wrap_axis_title(dims["x_title_raw"], avail_title_w, title_pt)

    cur_y = 0.6
    header_box = None
    if header_title and str(header_title).strip():
        h_h = round(max(4.0, header_pt * 0.52), 2)
        header_box = _make_text_box(
            str(header_title).strip(), outer_pad, cur_y, avail_title_w, h_h, header_pt
        )
        cur_y += h_h + 1.0

    y_title_h = round(max(3.8, y_lines * title_pt * 0.52), 2)
    y_title_box = _make_text_box(
        y_title, outer_pad, cur_y, avail_title_w, y_title_h, title_pt
    )
    grid_x = round(dims["grid_offset_x"], 2)
    grid_y = round(cur_y + y_title_h + 1.0, 2)
    label_h = round(max(3.3, axis_pt * 0.50), 2)
    cells, y_label_boxes = _build_grid_cells_and_y_labels(
        colors, y_labels, grid_x=grid_x, grid_y=grid_y, cell_w=dims["cell_w"],
        cell_h=dims["cell_h"], y_label_w=dims["y_label_w"], outer_pad=outer_pad,
        axis_pt=axis_pt, label_h=label_h,
    )
    tick_specs, x_label_boxes, cur_y = _layout_x_axis(
        x_labels, dims["x_widths"], grid_x=grid_x, grid_y=grid_y,
        grid_w=dims["grid_w"], cell_w=dims["cell_w"], cell_h=dims["cell_h"],
        total_w=total_w, axis_pt=axis_pt, label_h=label_h,
        single_row_x=dims["single_row_x"],
    )
    x_title_h = round(max(3.8, x_lines * title_pt * 0.52), 2)
    x_title_box = _make_text_box(
        x_title, outer_pad, cur_y, avail_title_w, x_title_h, title_pt
    )
    return {
        "width_mm": round(total_w, 2), "height_mm": round(cur_y + x_title_h + 0.8, 2),
        "axis_pt": axis_pt, "title_pt": title_pt,
        "staggered": not dims["single_row_x"],
        "header_box": header_box, "y_title_box": y_title_box,
        "x_title_box": x_title_box,
        "grid_box": {
            "x_mm": grid_x, "y_mm": grid_y,
            "width_mm": round(dims["grid_w"], 2),
            "height_mm": round(3.0 * dims["cell_h"], 2),
        },
        "cells": cells, "ticks": tick_specs, "y_labels": y_labels,
        "x_labels": x_labels, "y_label_boxes": y_label_boxes,
        "x_label_boxes": x_label_boxes,
    }


def estimate_bivariate_legend_profile(
    biv_specs: Sequence[Mapping[str, Any]],
    *,
    extra_entries: int = 0,
    extra_max_label_mm: float = 10.0,
    legend_pt: float = 7.5,
    header_title: str | None = None,
) -> dict[str, Any]:
    """Compute equivalent LegendProfile dimensions for adaptive legend placement."""

    plans = [
        plan_bivariate_matrix_layout(
            spec,
            legend_pt=legend_pt,
            header_title=header_title if (extra_entries == 0 and idx == 0) else None,
        )
        for idx, spec in enumerate(biv_specs)
    ]
    matrix_w = max((p["width_mm"] for p in plans), default=0.0)
    matrix_h = sum(p["height_mm"] for p in plans) + max(0, len(plans) - 1) * 2.0
    # adaptive_legend adds symbol_w (~4.2) + box_space*2 (~1.6) + pad (~4.5) = ~10.3 mm
    equivalent_max_label = max(extra_max_label_mm, max(10.0, matrix_w - 8.5))
    equivalent_entries = max(
        extra_entries + len(plans) * 6,
        extra_entries + math.ceil(matrix_h / 4.4),
    )
    return {
        "entry_count": int(equivalent_entries),
        "max_label_mm": round(equivalent_max_label, 2),
        "matrix_width_mm": round(matrix_w, 2),
        "matrix_height_mm": round(matrix_h, 2),
    }


def _make_rect_shape(
    layout,
    *,
    x_mm: float,
    y_mm: float,
    width_mm: float,
    height_mm: float,
    fill_color: str,
    outline_color: str | None = None,
    outline_width_mm: float = 0.16,
    z_value: float = 5.0,
    no_fill: bool = False,
):
    from qgis.core import QgsFillSymbol, QgsLayoutItemShape

    from . import layout as api

    shape = QgsLayoutItemShape(layout)
    shape.setShapeType(QgsLayoutItemShape.Rectangle)
    shape.setCustomProperty("gismap/role", "bivariate_legend")
    props: dict[str, str] = {
        "color": fill_color,
        "style": "no" if no_fill else "solid",
    }
    if outline_color:
        props["outline_color"] = outline_color
        props["outline_width"] = str(outline_width_mm)
        props["outline_style"] = "solid"
    else:
        props["outline_style"] = "no"
    try:
        shape.setSymbol(QgsFillSymbol.createSimple(props))
    except Exception:
        pass
    shape.setZValue(z_value)
    shape.attemptMove(api._point(x_mm, y_mm))
    shape.attemptResize(api._size(width_mm, height_mm))
    layout.addLayoutItem(shape)
    return shape


def _make_legend_label(
    layout,
    box: Mapping[str, Any],
    *,
    x_offset: float,
    y_offset: float,
    align: str = "left",
    bold: bool = False,
    item_id: str = "",
):
    from qgis.core import QgsLayoutItemLabel
    from qgis.PyQt.QtCore import Qt

    from . import layout as api

    label = QgsLayoutItemLabel(layout)
    if item_id:
        label.setId(item_id)
    label.setCustomProperty("gismap/role", "legend")
    label.setText(str(box["text"]))
    family = api._legend_font_family()
    pt = float(box["pt"])
    label.setTextFormat(
        api._text_format(api.cjk_font(pt, bold=bold, family=family), "#1a1a1a")
    )
    h_flag = {
        "left": int(Qt.AlignLeft),
        "center": int(Qt.AlignHCenter),
        "right": int(Qt.AlignRight),
    }.get(align, int(Qt.AlignLeft))
    label.setHAlign(h_flag | int(Qt.AlignVCenter))
    label.setVAlign(int(Qt.AlignVCenter))
    label.setMargin(0.0)
    try:
        label.setMarginX(0.0)
        label.setMarginY(0.0)
    except Exception:
        pass
    label.setBackgroundEnabled(False)
    label.setFrameEnabled(False)
    w = float(box["width_mm"])
    h = float(box["height_mm"])
    lx = x_offset + float(box["x_mm"])
    ly = y_offset + float(box["y_mm"])
    try:
        needed = label.sizeForText()
        nw = float(needed.width()) + 0.4
        nh = float(needed.height()) + 0.25
        if nw > w:
            if align == "right":
                lx -= nw - w
            elif align == "center":
                lx -= (nw - w) / 2.0
            w = nw
        if nh > h:
            h = nh
    except Exception:
        pass
    label.setZValue(6.0)
    label.attemptMove(api._point(lx, ly))
    label.attemptResize(api._size(w, h))
    layout.addLayoutItem(label)
    return label


def _render_matrix_items(
    layout, plan: Mapping[str, Any], x_mm: float, y_mm: float
) -> list[Any]:
    items: list[Any] = []
    if plan["header_box"] is not None:
        items.append(
            _make_legend_label(
                layout, plan["header_box"], x_offset=x_mm, y_offset=y_mm,
                align="left", bold=True, item_id="bivariate_legend_title",
            )
        )
    items.append(
        _make_legend_label(
            layout, plan["y_title_box"], x_offset=x_mm, y_offset=y_mm,
            align="left", bold=True, item_id="bivariate_y_axis",
        )
    )
    for cell in plan["cells"]:
        items.append(
            _make_rect_shape(
                layout, x_mm=x_mm + cell["x_mm"], y_mm=y_mm + cell["y_mm"],
                width_mm=cell["width_mm"], height_mm=cell["height_mm"],
                fill_color=cell["color"], outline_color="#ffffff",
                outline_width_mm=0.16, z_value=5.0,
            )
        )
    gbox = plan["grid_box"]
    items.append(
        _make_rect_shape(
            layout, x_mm=x_mm + gbox["x_mm"], y_mm=y_mm + gbox["y_mm"],
            width_mm=gbox["width_mm"], height_mm=gbox["height_mm"],
            fill_color="transparent", outline_color="#475569",
            outline_width_mm=0.22, z_value=5.5, no_fill=True,
        )
    )
    for tick in plan["ticks"]:
        items.append(
            _make_rect_shape(
                layout, x_mm=x_mm + tick["x_mm"], y_mm=y_mm + tick["y_mm"],
                width_mm=tick["width_mm"], height_mm=tick["height_mm"],
                fill_color="#475569", z_value=5.2,
            )
        )
    for idx, ybox in enumerate(plan["y_label_boxes"]):
        items.append(
            _make_legend_label(
                layout, ybox, x_offset=x_mm, y_offset=y_mm,
                align="right", item_id=f"bivariate_y_bin_{idx}",
            )
        )
    for idx, xbox in enumerate(plan["x_label_boxes"]):
        items.append(
            _make_legend_label(
                layout, xbox, x_offset=x_mm, y_offset=y_mm,
                align="center", item_id=f"bivariate_x_bin_{idx}",
            )
        )
    items.append(
        _make_legend_label(
            layout, plan["x_title_box"], x_offset=x_mm, y_offset=y_mm,
            align="center", bold=True, item_id="bivariate_x_axis",
        )
    )
    return items


def render_bivariate_legend(
    layout,
    spec: Mapping[str, Any],
    *,
    x_mm: float,
    y_mm: float,
    max_width_mm: float | None = None,
    legend_pt: float = 7.5,
    header_title: str | None = None,
    number_format: str | None = None,
    precision: int | None = None,
) -> dict[str, Any]:
    """Draw a native QGIS vector 3x3 matrix legend inside *layout*."""

    eff_fmt = number_format or spec.get("number_format")
    eff_prec = precision if precision is not None else spec.get("precision")
    plan = plan_bivariate_matrix_layout(
        spec,
        legend_pt=legend_pt,
        max_width_mm=max_width_mm,
        header_title=header_title,
        number_format=eff_fmt,
        precision=eff_prec,
    )
    items = _render_matrix_items(layout, plan, x_mm, y_mm)
    return {
        "items": items,
        "x_mm": round(x_mm, 2),
        "y_mm": round(y_mm, 2),
        "width_mm": plan["width_mm"],
        "height_mm": plan["height_mm"],
        "x_field": spec.get("x_field"),
        "y_field": spec.get("y_field"),
        "x_labels": plan["x_labels"],
        "y_labels": plan["y_labels"],
        "axis_pt": plan["axis_pt"],
        "title_pt": plan["title_pt"],
    }


def _place_other_layers_legend(
    layout,
    map_item,
    preset,
    other_rect: Mapping[str, float],
    config: Mapping[str, Any],
    *,
    visible_layers: Sequence[Any],
    other_layers: Sequence[Any],
    biv_ids: set[str],
    legend_title: str,
    legend_pt: float,
    label_overrides: Mapping[str, str] | None,
):
    from qgis.core import QgsLayoutItemLegend

    from . import layout as api
    from .layout_legend import _configure_columns, _place_legend

    other_config = {
        **dict(config),
        "explicit_columns": 1,
        "columns_auto": False,
        "horizontal_align": "left",
    }
    other_item = QgsLayoutItemLegend(layout)
    other_item.setLinkedMap(map_item)
    other_item.setCustomProperty("gismap/role", "legend")
    try:
        other_item.setBackgroundEnabled(bool(config.get("background", False)))
    except Exception:
        pass
    other_item.setLegendFilterByMapEnabled(bool(config.get("filter_by_map", True)))
    other_item.setAutoUpdateModel(False)
    other_item.setTitle(legend_title)
    _configure_columns(
        layout, other_item, preset, other_config, other_layers, other_rect
    )
    other_ids = {lyr.id() for lyr in other_layers if hasattr(lyr, "id")}
    excluded = {
        lyr.id()
        for lyr in visible_layers
        if hasattr(lyr, "id") and lyr.id() not in other_ids
    } | biv_ids
    removed = api.filter_legend_nodes(
        other_item,
        excluded_layer_ids=excluded or None,
        legend_pt=legend_pt,
        label_overrides=label_overrides,
        hide_layer_title=False,
        number_format=config.get("number_format"),
        precision=config.get("precision"),
    )
    fitted, _, other_w, other_h = _place_legend(
        layout, other_item, other_rect, preset, other_config
    )
    actual_w = max(float(fitted.get("content_width_mm") or 0.0) + 1.0, float(other_w))
    try:
        sz = other_item.sizeWithUnits()
        if sz is not None:
            actual_w = max(actual_w, float(sz.width()))
    except Exception:
        pass
    if actual_w > float(other_w) + 0.05:
        other_w = actual_w
        try:
            other_item.attemptResize(api._size(actual_w, other_h))
        except Exception:
            pass
    return other_item, round(actual_w, 2), round(other_h, 2), removed


def _shift_items_x(items: Sequence[Any], dx: float) -> None:
    if abs(dx) < 0.05:
        return
    from . import layout as api

    for item in items:
        try:
            pos = item.pagePositionWithUnits()
            item.attemptMove(api._point(float(pos.x()) + dx, float(pos.y())))
        except Exception:
            pass


def add_bivariate_legend_to_layout(
    layout,
    map_item,
    preset,
    rect: Mapping[str, float],
    config: Mapping[str, Any],
    *,
    visible_layers: Sequence[Any],
    shown_layers: Sequence[Any],
    biv_entries: Sequence[tuple[Any, dict[str, Any]]],
    legend_title: str,
    label_overrides: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build combined legend (non-bivariate layers + native 3x3 bivariate matrix)."""

    biv_layers = [lyr for lyr, _ in biv_entries]
    biv_ids = {lyr.id() for lyr in biv_layers if hasattr(lyr, "id")}
    other_layers = [lyr for lyr in shown_layers if lyr not in biv_layers]
    legend_pt = preset.font("legend_pt", 8.0)

    other_item, other_w, other_h, removed = None, 0.0, 0.0, []
    position = str(config.get("position") or "bottom").lower()
    side_by_side = bool(
        other_layers and position == "bottom" and float(rect["width_mm"]) >= 85.0
    )
    if other_layers:
        other_rect = dict(rect)
        if side_by_side:
            other_rect["width_mm"] = min(44.0, float(rect["width_mm"]) * 0.34)
        other_item, other_w, other_h, removed = _place_other_layers_legend(
            layout, map_item, preset, other_rect, config,
            visible_layers=visible_layers, other_layers=other_layers,
            biv_ids=biv_ids, legend_title=legend_title, legend_pt=legend_pt,
            label_overrides=label_overrides,
        )

    biv_gap = 6.0
    if side_by_side:
        biv_x = float(rect["x_mm"]) + other_w + biv_gap
        biv_y = float(rect["y_mm"])
        biv_max_w = max(28.0, float(rect["width_mm"]) - other_w - biv_gap)
    else:
        biv_x = float(rect["x_mm"])
        biv_y = float(rect["y_mm"]) + (other_h + 2.0 if other_layers else 0.0)
        biv_max_w = float(rect["width_mm"])

    biv_items: list[Any] = []
    biv_reports: list[dict[str, Any]] = []
    cur_y, max_biv_w = biv_y, 0.0
    for idx, (_lyr, spec) in enumerate(biv_entries):
        hdr = legend_title if (not other_layers and idx == 0) else None
        rendered = render_bivariate_legend(
            layout, spec, x_mm=biv_x, y_mm=cur_y, max_width_mm=biv_max_w,
            legend_pt=legend_pt, header_title=hdr,
            number_format=config.get("number_format"),
            precision=config.get("precision"),
        )
        biv_items.extend(rendered.pop("items"))
        biv_reports.append(rendered)
        max_biv_w = max(max_biv_w, float(rendered["width_mm"]))
        cur_y += float(rendered["height_mm"]) + 2.0

    biv_total_h = max(0.0, cur_y - biv_y - 2.0)
    if side_by_side:
        total_w = round(other_w + biv_gap + max_biv_w, 2)
        total_h = round(max(other_h, biv_total_h), 2)
    else:
        total_w = round(max(other_w, max_biv_w), 2)
        total_h = round((other_h + 2.0 if other_layers else 0.0) + biv_total_h, 2)

    all_items = ([other_item] if other_item is not None else []) + biv_items
    legend_x = float(rect["x_mm"])
    if (
        position == "bottom"
        and config.get("horizontal_align") == "center"
        and total_w + 1.0 < float(rect["width_mm"])
    ):
        shift_x = round((float(rect["width_mm"]) - total_w) / 2.0, 2)
        _shift_items_x(all_items, shift_x)
        legend_x = round(legend_x + shift_x, 2)

    primary_item = other_item if other_item is not None else biv_items[0]
    extra_items = biv_items if other_item is not None else biv_items[1:]
    return {
        "visible": True, "title": legend_title,
        "layers": [layer.name() for layer in shown_layers],
        "removed_hidden": removed, "_item": primary_item,
        "_extra_items": extra_items, "x_mm": legend_x,
        "y_mm": float(rect["y_mm"]), "width_mm": total_w, "height_mm": total_h,
        "content_height_mm": total_h, "content_width_mm": total_w,
        "clamped": False, "columns": 1, "split_layer": False,
        "legend_pt": biv_reports[0]["axis_pt"] if biv_reports else legend_pt,
        "bivariate_legend": biv_reports[0] if len(biv_reports) == 1 else biv_reports,
    }
