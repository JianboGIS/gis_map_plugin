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


def _locator_position(layout, rect, mask, size, config, auto, corner_order):
    from .adaptive_layout import corner_coordinates_mm, rank_locator_corners
    from .layout import _empty_position

    # Pad existing furniture boxes by ~2 mm (6 px at 3 px/mm) so the locator inset
    # keeps clear breathing room from north arrows, scale bars, badges, and legends.
    for left, top, right, bottom in _furniture(layout):
        x, y = rect["x_mm"], rect["y_mm"]
        mask[max(0, int((top-y)*3) - 6):max(0, math.ceil((bottom-y)*3) + 6),
             max(0, int((left-x)*3) - 6):max(0, math.ceil((right-x)*3) + 6)] = True
    sizes = [size]
    if auto and "size_mm" not in config:
        sizes.extend(s for s in (24, 18, 12) if s < size)
    corners = list(corner_order) if corner_order else rank_locator_corners()
    chosen_corner = corners[0]
    position = None
    for size in sizes:
        for corner in corners:
            target_pos = corner_coordinates_mm(
                rect, size, size, corner, margin_mm=3.0, bottom_clearance_mm=2.0
            )
            probe = mask.copy()
            cand = _empty_position(probe, size, size, target_pos)
            if cand is not None:
                # Accept if the free slot stays reasonably near this corner (or last
                # fallback).
                if (
                    math.dist(cand, target_pos)
                    <= max(18.0, min(rect["width_mm"], rect["height_mm"]) * 0.35)
                    or corner == corners[-1]
                ):
                    mask[:] = probe
                    position = cand
                    chosen_corner = corner
                    break
        if position is not None:
            break
    return position, chosen_corner, size, sizes


def _draw_locator(layout, main, context, extent, x, y, size, auto):
    from .layout import _point, _qcolor, _size
    from qgis.core import QgsLayoutItemMap, QgsLayoutMeasurement, QgsRectangle

    inset = QgsLayoutItemMap(layout)
    inset.setId("Locator")
    inset.setCustomProperty("gismap/role", "inset")
    inset.attemptMove(_point(x, y))
    inset.attemptResize(_size(size, size))
    layout.addLayoutItem(inset)
    inset.setKeepLayerSet(True)
    inset.setLayers(context)
    if auto:
        from qgis.core import QgsMapLayerStyle, QgsVectorLayer
        overrides = {}
        for layer in context:
            clone = layer.clone()
            if isinstance(clone, QgsVectorLayer):
                clone.setLabelsEnabled(False)
                clone.setOpacity(clone.opacity() * .55)
            elif clone.renderer():
                clone.renderer().setOpacity(clone.renderer().opacity() * .55)
            style = QgsMapLayerStyle()
            style.readFromLayer(clone)
            overrides[layer.id()] = style.xmlData()
        inset.setKeepLayerStyles(True)
        inset.setLayerStyleOverrides(overrides)
    inset.setCrs(main.crs())
    inset.setExtent(QgsRectangle(*extent))
    inset.setBackgroundEnabled(True)
    inset.setBackgroundColor(_qcolor("#ffffff"))
    inset.setFrameEnabled(True)
    inset.setFrameStrokeColor(_qcolor("#2c3e50"))
    inset.setFrameStrokeWidth(QgsLayoutMeasurement(0.24))
    _link_detail(inset, main, "#a04024", "Study area", highlight_fill=True)


def add_locator(layout, layers, main, rect, mask, config, *, corner_order=None):
    from .layout import LayoutError, _combined_extent, fit_extent_to_aspect
    from qgis.core import QgsRectangle

    if not isinstance(config, dict) or set(config) - {
        "layers",
        "size_mm",
        "extent",
        "auto",
    }:
        raise LayoutError("Invalid locator options", code="INVALID_PARAMETER")
    auto = config.get("auto", False)
    if type(auto) is not bool:
        raise LayoutError("locator.auto must be boolean", code="INVALID_PARAMETER")
    indices = config.get("layers", list(range(len(layers))))
    size = config.get("size_mm", max(12, min(30, rect["width_mm"] * .25)))
    if (not isinstance(indices, list) or not indices or any(
            type(i) is not int or not 0 <= i < len(layers) for i in indices)
            or type(size) not in (int, float) or not 12 <= size <= 55):
        raise LayoutError("Invalid locator layers or size_mm", code="INVALID_PARAMETER")
    context = [layers[i] for i in indices]
    box = config.get("extent", None)
    explicit = box is not None
    study = main.extent()
    if not main.crs().isValid() or any(not layer.crs().isValid() for layer in context):
        return dict(visible=False, reason="invalid_context_crs")
    from qgis.core import QgsCsException
    try:
        areas = [
            _combined_extent([layer], target_crs=main.crs(), strict=True)
            for layer in context
        ]
    except QgsCsException:
        return dict(visible=False, reason="context_transform_failed")
    areas = [area for area in areas if area and not area.isNull()]
    if not areas:
        return dict(visible=False, reason="empty_context")
    overlap = any(area.intersects(study) for area in areas)
    if not explicit:
        box = [min(a.xMinimum() for a in areas), min(a.yMinimum() for a in areas),
               max(a.xMaximum() for a in areas), max(a.yMaximum() for a in areas)]
    if (not isinstance(box, (list, tuple)) or len(box) != 4 or
            not all(type(v) in (int, float) and math.isfinite(v) for v in box) or
            box[0] >= box[2] or box[1] >= box[3]):
        raise LayoutError("Invalid locator extent", code="INVALID_PARAMETER")
    region = QgsRectangle(*box)
    if auto and not overlap:
        return dict(visible=False, reason="context_outside_main")
    if auto and explicit and not region.contains(study):
        raise LayoutError(
            "locator.extent must contain the main map frame", code="INVALID_PARAMETER"
        )
    region.combineExtentWith(study)
    if auto and not explicit:
        expanded = QgsRectangle(study)
        expanded.scale(1.8)
        region.combineExtentWith(expanded)
    bounds = [
        region.xMinimum(),
        region.yMinimum(),
        region.xMaximum(),
        region.yMaximum(),
    ]
    extent = fit_extent_to_aspect(bounds, size, size, padding=0 if explicit else .10)
    if mask is None:
        return dict(visible=False, reason="occupancy_unavailable")
    position, chosen_corner, size, sizes = _locator_position(
        layout, rect, mask, size, config, auto, corner_order
    )
    if position is None:
        return dict(visible=False, reason="no_clear_space", attempted_sizes_mm=sizes)
    if auto and min(study.width(), study.height()) * size / (extent[2]-extent[0]) < 1:
        return dict(visible=False, reason="main_frame_too_small")
    x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
    _draw_locator(layout, main, context, extent, x, y, size, auto)
    if mask is not None:
        left, top = position
        mask[
            max(0, int(top * 3) - 6) : math.ceil((top + size) * 3) + 6,
            max(0, int(left * 3) - 6) : math.ceil((left + size) * 3) + 6,
        ] = True
    return dict(visible=True, x_mm=x, y_mm=y, size_mm=size, corner=chosen_corner,
                extent=extent, layers=indices, auto=auto,
                source="explicit" if explicit else "layers",
                crs=main.crs().authid(), context_intersects=overlap)


def _furniture(layout):
    from qgis.core import QgsLayoutItem, QgsLayoutItemMap, QgsLayoutItemPage
    for item in layout.items():
        if (isinstance(item, QgsLayoutItem) and item.isVisible()
                and not isinstance(item, (QgsLayoutItemPage, QgsLayoutItemMap))):
            box = item.mapRectToScene(item.rect())
            yield box.left(), box.top(), box.right(), box.bottom()


def resolve_panel_extents(preset, rects, bbox, panel_extents):
    from .layout import LayoutError, _map_extent_for, fit_extent_to_aspect
    colors = preset.map.get("detail_colors")
    if panel_extents is None:
        panel_extents = [None] * len(rects)
    if not isinstance(panel_extents, (list, tuple)) or len(panel_extents) != len(rects):
        raise LayoutError(
            "Supply one panel_extents entry per map", code="INVALID_PARAMETER"
        )
    if colors and (
        len(colors) != len(rects) - 1 or any(box is None for box in panel_extents[1:])
    ):
        raise LayoutError(
            "Each linked detail needs an explicit extent in map CRS",
            code="INVALID_PARAMETER",
        )
    extents = []
    for index, (rect, box) in enumerate(zip(rects, panel_extents)):
        if box is None:
            extent = _map_extent_for(rect, preset, None, bbox)
        else:
            if (
                not isinstance(box, (list, tuple))
                or len(box) != 4
                or not all(
                    isinstance(value, (int, float)) and math.isfinite(value)
                    for value in box
                )
                or box[0] >= box[2]
                or box[1] >= box[3]
            ):
                raise LayoutError(
                    f"Invalid panel_extents[{index}]", code="INVALID_PARAMETER"
                )
            extent = fit_extent_to_aspect(
                box, rect["width_mm"], rect["height_mm"], padding=0
            )
        if colors and index:
            main = extents[0]
            if not (main[0] <= extent[0] and main[1] <= extent[1]
                    and main[2] >= extent[2] and main[3] >= extent[3]):
                raise LayoutError(
                    f"Detail {index} extends outside overview after aspect fitting",
                    code="INVALID_PARAMETER",
                )
        extents.append(extent)
    return extents


def _leader_segment(source, target, obstacles, previous, *, limits=None):
    """Route a leader clear of map furniture and earlier lines."""
    left, top, right, bottom = source
    end = target["x_mm"]
    if end <= right:
        return None

    def height(line, x):
        (x0, y0), (x1, y1) = line
        return y0 + (y1 - y0) * (x - x0) / (x1 - x0)

    def blocked(line):
        right, end = line[0][0], line[1][0]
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
    if candidates:
        return min(candidates)[1]

    # A short initial turn can clear a neighboring study rectangle.
    for turn in (right + 2, right + 4, right + 7):
        if turn >= end:
            continue
        for y in (top - 2, bottom + 2, top - 5, bottom + 5):
            if limits and not limits[0] <= y <= limits[1]:
                continue
            for finish in (.5, .2, .8):
                path = [(right, top if y < top else bottom), (turn, y),
                        (end, target["y_mm"] + target["height_mm"] * finish)]
                legs = list(zip(path, path[1:]))
                if not any(blocked(leg) for leg in legs):
                    candidates.append((sum(math.dist(*leg) for leg in legs), path))
    # Enter a second column through the horizontal gutter. Keep each leg
    # increasing in x so the same intersection test applies to prior legs.
    top_edge = target["y_mm"]
    bottom_edge = top_edge + target["height_mm"]
    for edge, sign in ((top_edge, -1), (bottom_edge, 1)):
        neighbors = [box for box in obstacles if right < box[0] < box[2] < end
                     and box[1] < bottom_edge and box[3] > top_edge]
        if not neighbors:
            continue
        near = min(box[0] for box in neighbors) - 1.5
        far = max(box[2] for box in neighbors) + 1.5
        if not right < near < far < end:
            continue
        for offset in (1.5, 2.5, 3.5, 5):
            y = edge + sign * offset
            if y < 1 or (limits and not limits[0] <= y <= limits[1]):
                continue
            for start in (.5, .1, .9):
                for bend in (near, right + 3, right + 6):
                    if bend > near:
                        continue
                    path = [(right, top + (bottom-top)*start), (bend, y), (far, y),
                            (end, edge - sign * 2)]
                    legs = list(zip(path, path[1:]))
                    if not any(blocked(leg) for leg in legs):
                        candidates.append((sum(math.dist(*leg) for leg in legs), path))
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
            obstacles.append(
                (
                    x,
                    y,
                    x + box_obj.get("width_mm", box_obj.get("size_mm", 0)),
                    y + box_obj.get("height_mm", box_obj.get("size_mm", 0)),
                )
            )
    obstacles.extend(_furniture(layout))
    frames = []
    for panel in reports[1:]:
        frame = panel["rect_mm"]
        x, y = frame["x_mm"], frame["y_mm"]
        frames.append((x, y, x + frame["width_mm"], y + frame["height_mm"]))
    previous = []
    for i, (panel, color) in enumerate(zip(reports[1:], colors)):
        line = _leader_segment(
            boxes[i],
            panel["rect_mm"],
            obstacles + boxes[:i] + boxes[i + 1 :] + frames[:i] + frames[i + 1 :],
            previous,
            limits=(r["y_mm"], r["y_mm"] + r["height_mm"]),
        )
        if not line:
            panel["leader"] = {"visible": False, "reason": "no_clear_path"}
            continue
        previous.extend(zip(line, line[1:]))
        item = QgsLayoutItemPolyline(QPolygonF([QPointF(*p) for p in line]), layout)
        symbol = QgsLineSymbol.createSimple(
            {"line_color": "#ffffff", "line_width": "0.68", "capstyle": "round"}
        )
        stroke = QgsLineSymbol.createSimple(
            {"line_color": color, "line_width": "0.28", "capstyle": "round"}
        )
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


