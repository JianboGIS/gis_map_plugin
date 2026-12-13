"""Multi-scale layout geometry and editable overview relationships."""
from dataclasses import replace
import math


def detail_grid(preset, count):
    from .layout import LayoutError

    if count not in range(1, 7):
        raise LayoutError("Choose 1 to 6 linked details", code="INVALID_PARAMETER")
    if count == 2:
        return preset
    colors = ["#a04024", "#365780", "#19745b", "#784895", "#99700f", "#27697e"]
    rows = min(count, 3)
    columns = 2 + math.ceil(count / rows)
    cells = [dict(name="overview", row=0, col=0, row_span=rows, col_span=2)]
    for i in range(count):
        cells.append(dict(name=f"detail_{i+1}", row=i % rows, col=2+i//rows,
                          row_span=2 if count == 5 and i == 4 else 1))
    if count == 4:
        rows = 2
        cells[0]["row_span"] = rows
        for i, cell in enumerate(cells[1:]):
            cell.update(row=i%2, col=2+i//2)
    page_w = float(preset.page.get("width_mm", 180))
    if page_w <= 130:
        target_h = 132 if count == 1 else 165
    else:
        target_h = 148 if count == 1 else 195
    return replace(
        preset, columns=columns, rows=rows, map_cells=tuple(cells),
        map={**preset.map, "detail_colors": colors[:count]},
        panel_labels=tuple(f"({chr(97+i)})" for i in range(count+1)),
        page={**preset.page, "height_mm": target_h},
    )


def add_locator(layout, layers, main, rect, mask, config):
    from .layout import (LayoutError, _point, _qcolor, _size, _empty_position,
                         _bbox_from_layers, fit_extent_to_aspect)
    from qgis.core import QgsLayoutItemMap, QgsLayoutMeasurement, QgsRectangle

    if not isinstance(config, dict) or set(config) - {"layers", "size_mm", "extent"}:
        raise LayoutError("Invalid locator options", code="INVALID_PARAMETER")
    indices = config.get("layers", list(range(len(layers))))
    size = config.get("size_mm", min(30, rect["width_mm"] * .25))
    if (not isinstance(indices, list) or not indices or any(
            type(i) is not int or not 0 <= i < len(layers) for i in indices)
            or type(size) not in (int, float) or not 12 <= size <= 55):
        raise LayoutError("Invalid locator layers or size_mm", code="INVALID_PARAMETER")
    context = [layers[i] for i in indices]
    box = config.get("extent", None)
    if box is None:
        box = _bbox_from_layers(context, target_crs=main.crs())
    if (not isinstance(box, (list, tuple)) or len(box) != 4 or
            not all(type(v) in (int, float) and math.isfinite(v) for v in box) or
            box[0] >= box[2] or box[1] >= box[3]):
        raise LayoutError("Invalid locator extent", code="INVALID_PARAMETER")
    region = QgsRectangle(*box)
    region.combineExtentWith(main.extent())
    bounds = [region.xMinimum(), region.yMinimum(), region.xMaximum(), region.yMaximum()]
    extent = fit_extent_to_aspect(bounds, size, size, padding=.10)
    position = _empty_position(mask, size, size, (rect["width_mm"]-size-3, 3)) if mask is not None else None
    if position is None:
        return {"visible": False, "reason": "no_clear_space"}
    x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
    inset = QgsLayoutItemMap(layout)
    inset.setId("Locator")
    inset.attemptMove(_point(x, y))
    inset.attemptResize(_size(size, size))
    layout.addLayoutItem(inset)
    inset.setKeepLayerSet(True)
    inset.setLayers(context)
    inset.setCrs(main.crs())
    inset.setExtent(QgsRectangle(*extent))
    inset.setBackgroundEnabled(True)
    inset.setBackgroundColor(_qcolor("#ffffff"))
    inset.setFrameEnabled(True)
    inset.setFrameStrokeColor(_qcolor("#2c3e50"))
    inset.setFrameStrokeWidth(QgsLayoutMeasurement(0.24))
    _link_detail(inset, main, "#a04024", "Study area", highlight_fill=True)
    if mask is not None:
        left, top = position
        mask[
            max(0, int(top * 3) - 3) : math.ceil((top + size) * 3) + 3,
            max(0, int(left * 3) - 3) : math.ceil((left + size) * 3) + 3,
        ] = True
    return dict(visible=True, x_mm=x, y_mm=y, size_mm=size, extent=extent, layers=indices)


def resolve_panel_extents(preset, rects, bbox, panel_extents):
    from .layout import LayoutError, _map_extent_for, fit_extent_to_aspect
    colors = preset.map.get("detail_colors")
    if panel_extents is None:
        panel_extents = [None] * len(rects)
    if not isinstance(panel_extents, (list, tuple)) or len(panel_extents) != len(rects):
        raise LayoutError("Supply one panel_extents entry per map", code="INVALID_PARAMETER")
    if colors and (len(colors) != len(rects) - 1 or any(box is None for box in panel_extents[1:])):
        raise LayoutError("Each linked detail needs an explicit extent in map CRS", code="INVALID_PARAMETER")
    extents = []
    for index, (rect, box) in enumerate(zip(rects, panel_extents)):
        if box is None:
            extent = _map_extent_for(rect, preset, None, bbox)
        else:
            if (not isinstance(box, (list, tuple)) or len(box) != 4
                    or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                raise LayoutError(f"Invalid panel_extents[{index}]", code="INVALID_PARAMETER")
            extent = fit_extent_to_aspect(box, rect["width_mm"], rect["height_mm"], padding=0)
        if colors and index:
            main = extents[0]
            if not (main[0] <= extent[0] and main[1] <= extent[1]
                    and main[2] >= extent[2] and main[3] >= extent[3]):
                raise LayoutError(f"Detail {index} extends outside overview after aspect fitting",
                                  code="INVALID_PARAMETER")
        extents.append(extent)
    return extents


def _leader_segment(source, target, obstacles, previous):
    """Choose a short straight leader clear of map furniture and earlier lines."""
    left, top, right, bottom = source
    end = target["x_mm"]
    if end <= right:
        return None

    def height(line, x):
        (x0, y0), (x1, y1) = line
        return y0 + (y1 - y0) * (x - x0) / (x1 - x0)

    def blocked(line):
        for x0, y0, x1, y1 in obstacles:
            lo, hi = max(right, x0 - 1), min(end, x1 + 1)
            if lo <= hi:
                low, high = sorted((height(line, lo), height(line, hi)))
                if low <= y1 + 1 and high >= y0 - 1:
                    return True
        for other in previous:
            lo, hi = max(right, other[0][0]), min(end, other[1][0])
            if lo < hi and ((height(line, lo) - height(other, lo)) *
                            (height(line, hi) - height(other, hi))) <= 0:
                return True
        return False

    candidates = []
    for start in (.5, .25, .75, .1, .9):
        for finish in (.5, .35, .65, .2, .8, .1, .9):
            line = [(right, top + (bottom - top) * start),
                    (end, target["y_mm"] + target["height_mm"] * finish)]
            if not blocked(line):
                penalty = abs(start - .5) * 5 + abs(finish - .5) * 10
                candidates.append((math.dist(*line) + penalty, line))
    return min(candidates)[1] if candidates else None


def _add_detail_leaders(layout, reports, colors, obstacles):
    from qgis.core import QgsLayoutItemPolyline, QgsLineSymbol
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    main = reports[0]
    r = main["rect_mm"]
    west, south, east, north = main["extent"]
    sx, sy = r["width_mm"] / (east - west), r["height_mm"] / (north - south)
    boxes = []
    for panel in reports[1:]:
        x0, y0, x1, y1 = panel["extent"]
        boxes.append((r["x_mm"] + (x0 - west) * sx, r["y_mm"] + (north - y1) * sy,
                      r["x_mm"] + (x1 - west) * sx, r["y_mm"] + (north - y0) * sy))
    for key in ("north_arrow", "scale_bar", "legend", "panel_label", "locator"):
        obj = main.get(key, {})
        if not obj or not obj.get("visible"):
            continue
        box_obj = obj.get("rect_mm") if isinstance(obj.get("rect_mm"), dict) else obj
        if "x_mm" in box_obj and "y_mm" in box_obj:
            x, y = box_obj["x_mm"], box_obj["y_mm"]
            obstacles.append((x, y, x + box_obj.get("width_mm", box_obj.get("size_mm", 0)),
                              y + box_obj.get("height_mm", box_obj.get("size_mm", 0))))
    previous = []
    for i, (panel, color) in enumerate(zip(reports[1:], colors)):
        line = _leader_segment(boxes[i], panel["rect_mm"], obstacles + boxes[:i] + boxes[i+1:], previous)
        if not line:
            panel["leader"] = {"visible": False, "reason": "no_clear_path"}
            continue
        previous.append(line)
        item = QgsLayoutItemPolyline(QPolygonF([QPointF(*p) for p in line]), layout)
        symbol = QgsLineSymbol.createSimple({"line_color": "#ffffff", "line_width": "0.68", "capstyle": "round"})
        stroke = QgsLineSymbol.createSimple({"line_color": color, "line_width": "0.28", "capstyle": "round"})
        symbol.appendSymbolLayer(stroke.symbolLayer(0).clone())
        item.setSymbol(symbol)
        item.setId("Leader " + panel["name"])
        layout.addLayoutItem(item)
        panel["leader"] = {"visible": True, "points_mm": line, "color": color}


def _link_detail(overview_map, detail, color, name, *, highlight_fill=False):
    from qgis.core import QgsFillSymbol, QgsLayoutItemMapOverview
    from qgis.PyQt.QtGui import QColor

    link = QgsLayoutItemMapOverview(name, overview_map)
    link.setLinkedMap(detail)
    if highlight_fill:
        fill = QColor(str(color))
        fill.setAlpha(45)
        symbol = QgsFillSymbol.createSimple({
            "color": f"{fill.red()},{fill.green()},{fill.blue()},{fill.alpha()}",
            "outline_color": color,
            "outline_width": "0.50",
            "outline_style": "solid",
            "joinstyle": "miter",
        })
    else:
        symbol = QgsFillSymbol.createSimple({
            "style": "no",
            "outline_color": "#ffffff",
            "outline_width": "0.95",
            "outline_style": "solid",
            "joinstyle": "miter",
        })
        inner = QgsFillSymbol.createSimple({
            "style": "no",
            "outline_color": color,
            "outline_width": "0.48",
            "outline_style": "solid",
            "joinstyle": "miter",
        })
        symbol.appendSymbolLayer(inner.symbolLayer(0).clone())
    link.setFrameSymbol(symbol)
    overview_map.overviews().addOverview(link)


