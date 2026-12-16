from __future__ import annotations

import math
from dataclasses import replace
from typing import Mapping

from . import layout as api


def _map_frame(plan, index, rect):
    from qgis.core import QgsLayoutItemMap, QgsRectangle

    map_item = QgsLayoutItemMap(plan.layout)
    map_item.setCustomProperty("gismap/role", "map")
    map_item.attemptMove(api._point(rect["x_mm"], rect["y_mm"]))
    map_item.attemptResize(api._size(rect["width_mm"], rect["height_mm"]))
    plan.layout.addLayoutItem(map_item)
    if plan.panel_layer_indices is not None and index < len(plan.panel_layer_indices):
        # ISSUE-044: per-panel layer isolation.  setLayers() alone is not
        # enough because QgsLayoutItemMap otherwise re-syncs from the
        # project's visible layers at export time; setKeepLayerSet(True)
        # freezes the per-panel set.
        panel_layers = [
            plan.layers[layer_index]
            for layer_index in plan.panel_layer_indices[index]
            if 0 <= layer_index < len(plan.layers)
        ]
        map_item.setKeepLayerSet(True)
        map_item.setLayers(panel_layers if panel_layers else plan.visible_layers)
    else:
        map_item.setLayers(plan.visible_layers if plan.visible_layers else plan.layers)
        map_item.setKeepLayerSet(True)
    # Panels keep a shared extent in the map CRS (never WGS84 degrees when
    # layers are projected, see ISSUE-057); set CRS before extent so scale
    # bar and frame transforms match the project coordinate system.
    if plan.layers and plan.layers[0].crs().isValid():
        map_item.setCrs(plan.layers[0].crs())
    extent = plan.extents[index]
    map_item.setExtent(
        QgsRectangle(extent[0], extent[1], extent[2], extent[3])
    )
    detail = bool(plan.detail_colors and index)
    frame_color = plan.detail_colors[index - 1] if detail else "#333333"
    if detail or (plan.below and not plan.preset.grid.get("visible", True)):
        from qgis.core import QgsLayoutMeasurement

        map_item.setFrameEnabled(True)
        map_item.setFrameStrokeColor(api._qcolor(frame_color))
        map_item.setFrameStrokeWidth(
            QgsLayoutMeasurement(
                0.45 if detail else plan.preset.map.get("reference_pen_mm", 0.16)
            )
        )
        grid_report = {"enabled": False}
    else:
        grid_report = api._add_grid(
            map_item,
            plan.preset,
            extent,
            annotation_sides=api._grid_annotation_sides(
                plan.preset, index, len(plan.map_rects)
            ),
            panel_index=index,
        )
    if detail:
        api._link_detail(plan.map_items[0], map_item, frame_color, rect["name"])
        grid_report["overview_color"] = frame_color
    return map_item, extent, detail, frame_color, grid_report


def _furniture(plan, index, rect, map_item, detail):
    plan.adaptive = bool(
        plan.preset.map.get("adaptive_furniture") and len(plan.map_rects) == 1
    )
    furniture = plan.preset
    if plan.adaptive:
        size, margin = api._adaptive_sizes(
            rect, plan.preset.north_arrow.get("fraction", 0.088)
        )
        furniture = replace(
            plan.preset,
            north_arrow={
                **plan.preset.north_arrow,
                "size_mm": size,
                "margin_mm": margin,
            },
            scale_bar={
                "max_fraction": 0.38 if rect["width_mm"] < 80 else 0.26,
                **plan.preset.scale_bar,
            },
        )
    north = (
        {"visible": False}
        if detail
        else api._add_north_arrow(plan.layout, map_item, furniture, rect)
    )
    scale = api._add_scale_bar(plan.layout, map_item, furniture, rect)
    mask = (
        api._map_occupancy(
            map_item,
            rect,
            plan.leader_obstacles if index == 0 else None,
            protect_labels=True,
        )
        if plan.smart or plan.below or plan.adaptive
        else None
    )
    arrow, bar = north.get("_item"), scale.get("_item")
    locked_set = set((plan.adaptive_plan or {}).get("locked_options") or ())
    if arrow is not None and bar is not None:
        arrow_box = arrow.mapRectToScene(arrow.rect())
        bar_box = bar.mapRectToScene(bar.rect())
        # Also detect near-touching collisions (< 1.4 mm) when adaptive planning is
        # active.
        near_overlap = bool(
            plan.adaptive_plan and plan.adaptive_plan.get("applied")
        ) and arrow_box.adjusted(-0.7, -0.7, 0.7, 0.7).intersects(
            bar_box.adjusted(-0.7, -0.7, 0.7, 0.7)
        )
        if arrow_box.intersects(bar_box) or near_overlap:
            moved = False
            if (
                plan.adaptive_plan
                and plan.adaptive_plan.get("applied")
                and "north_arrow" not in locked_set
            ):
                bar_tuple = (
                    bar_box.left(),
                    bar_box.top(),
                    bar_box.width(),
                    bar_box.height(),
                )
                resolved = api.resolve_corner_collision(
                    (arrow_box.width(), arrow_box.height()),
                    rect,
                    [bar_tuple],
                    ("top-right", "top-left", "bottom-right", "bottom-left"),
                    margin_mm=float(furniture.north_arrow.get("margin_mm", 2.0)),
                )
                if resolved is not None:
                    new_corner, nx, ny = resolved
                    plan.adjustments.append({
                        "action": "move_north_arrow",
                        "panel": index,
                        "from_y_mm": north["y_mm"],
                        "to_y_mm": ny,
                        "corner": new_corner,
                    })
                    north["x_mm"], north["y_mm"] = nx, ny
                    arrow.attemptMove(api._point(nx, ny))
                    moved = True
            if not moved:
                top = bar_box.top() - arrow_box.height() - 2
                if top >= rect["y_mm"] + 2:
                    plan.adjustments.append(
                        {
                            "action": "move_north_arrow",
                            "panel": index,
                            "from_y_mm": north["y_mm"],
                            "to_y_mm": top,
                        }
                    )
                    north["y_mm"] = top
                    arrow.attemptMove(api._point(north["x_mm"], top))
    return north, scale, mask


def _statistics(plan, map_item, extent, rect, mask):
    from . import map_charts

    if plan.charts and len(plan.map_rects) == 1:
        if plan.layers[plan.source] not in map_item.layers():
            raise api.LayoutError(
                "Statistics layer is hidden", code="INVALID_PARAMETER"
            )
        try:
            plan.summary = map_charts.raster_summary(
                plan.layers[plan.source],
                plan.map_statistics,
                extent,
                map_item.crs(),
                plan.statistics_source,
            )
            if "profile" in plan.charts:
                plan.summary["profile"] = map_charts.elevation_profile(
                    plan.layers,
                    plan.map_statistics.get("profile"),
                    extent,
                    map_item.crs(),
                )
                map_charts.mark_profile(
                    plan.layout, plan.summary["profile"], rect, extent, mask
                )
        except (ValueError, RuntimeError) as exc:
            raise api.LayoutError(str(exc), code="INVALID_PARAMETER") from exc
        if "marginals" in plan.charts:
            map_charts.marginals(plan.layout, plan.summary, rect)
        plan.summary["charts"] = plan.charts
        plan.summary["scope"] = "single_panel"
        plan.summary["attributed_panel_index"] = 0
        plan.summary["attributed_panel"] = (
            plan.panel_texts[0] if plan.panel_texts else "(a)"
        )
        plan.summary["attributed_layer"] = plan.layers[plan.source].name()
        plan.summary["attributed_extent"] = [round(float(v), 7) for v in extent[:4]]
        plan.summary["attributed_crs"] = map_item.crs().authid()


def _position(plan, index, rect, extent, mask, scale, north):
    if plan.detail_colors and not index and mask is not None:
        rows, cols = mask.shape
        for left, bottom, right, top in plan.extents[1:]:
            x0 = int(cols * (left - extent[0]) / (extent[2] - extent[0]))
            x1 = math.ceil(cols * (right - extent[0]) / (extent[2] - extent[0]))
            y0 = int(rows * (extent[3] - top) / (extent[3] - extent[1]))
            y1 = math.ceil(rows * (extent[3] - bottom) / (extent[3] - extent[1]))
            mask[y0:y1, x0:x1] = True
    for decoration in (scale, north):
        if plan.series:
            continue
        item = decoration.pop("_item", None)
        if item is None or mask is None:
            if plan.adaptive and item is not None:
                decoration["placement"] = "unverified"
            continue
        size = item.sizeWithUnits()
        preferred = (
            decoration["x_mm"] - rect["x_mm"],
            decoration["y_mm"] - rect["y_mm"],
        )
        if plan.adaptive and decoration is scale and item.unitsPerSegment() > 0:
            # Test shorter round segments before moving the bar into the map centre.
            original = item.unitsPerSegment()
            # On a narrow column shrinking the bar can merge its numeric labels.
            for candidate in api.scale_segment_candidates(
                original, narrow=rect["width_mm"] < 80
            ):
                item.setUnitsPerSegment(candidate)
                minimum = item.minimumSize()
                item.attemptResize(api._size(minimum.width(), minimum.height()))
                s = item.sizeWithUnits()
                if s.width() < 11 * scale["segments"] or s.height() <= 0:
                    break
                probe = mask.copy()
                position = api._empty_position(probe, s.width(), s.height(), preferred)
                if position and math.dist(position, preferred) <= 6:
                    size = s
                    scale.update(width_mm=s.width(), height_mm=s.height(),
                                 segment_divisor=original / candidate)
                    break
            if "segment_divisor" not in scale:
                item.setUnitsPerSegment(original)
                item.attemptResize(size)
            scale["units_per_segment"] = float(item.unitsPerSegment())
        if not api._place_in_map(
            mask, rect, decoration, item, size.width(), size.height(), preferred
        ):
            decoration["placement"] = "preset"
            left, top = preferred
            mask[
                max(0, int(top * 3) - 3) : math.ceil((top + size.height()) * 3) + 3,
                max(0, int(left * 3) - 3) : math.ceil((left + size.width()) * 3) + 3,
            ] = True
    plan.masks.append(mask)


def _caption(plan, index, rect, mask, frame_color, grid_report):
    panel_report = {"visible": False}
    if "board" in plan.charts and not plan.panel_texts:
        panel_report = {
            "visible": True,
            **api._add_panel_label(
                plan.layout,
                plan.preset,
                rect,
                "(a)",
                font_pt=plan.preset.panel_label_pt or 8.5,
                style={"frame_alpha": 0, "background_alpha": 230},
            ),
        }
        plan.panel_reports.append(panel_report)
    elif (plan.smart or plan.below) and index < len(plan.panel_texts):
        stacked_top = (
            plan.preset.map.get("automatic")
            and plan.preset.rows == 2
            and plan.preset.columns == 1
            and index == 0
        )
        gap = (
            1.4
            if stacked_top
            else (
                float(plan.preset.grid.get("annotation_margin_mm", 4))
                if grid_report["enabled"]
                else 1.1
            )
        )
        if plan.series and index // plan.preset.columns < plan.preset.rows - 1:
            gap = (float(plan.preset.map_gap_mm) / 2)
        caption = dict(
            rect,
            y_mm=rect["y_mm"] + rect["height_mm"] + gap,
            height_mm=plan.caption_space,
        )
        api._add_label(
            plan.layout,
            plan.panel_texts[index],
            caption,
            plan.preset.panel_label_pt,
            align="center",
            bold=True,
            color=frame_color,
            role="panel_label",
        )
        panel_report = {"visible": True, "bold": True, "text": plan.panel_texts[index],
                        "rect_mm": caption, "placement": "below"}
        plan.panel_reports.append(panel_report)
    elif index < len(plan.panel_texts):
        panel_report = {
            "visible": True,
            **api._add_panel_label(
                plan.layout,
                plan.preset,
                rect,
                plan.panel_texts[index],
                font_pt=plan.preset.panel_label_pt,
                style=plan.preset.panel_label_style,
            ),
        }
        plan.panel_reports.append(panel_report)
    if (
        mask is not None
        and panel_report.get("visible")
        and panel_report.get("placement") != "below"
    ):
        pbox = panel_report.get("rect_mm")
        if isinstance(pbox, Mapping):
            pl = float(pbox["x_mm"]) - float(rect["x_mm"])
            pt_y = float(pbox["y_mm"]) - float(rect["y_mm"])
            pw = float(pbox["width_mm"])
            ph = float(pbox["height_mm"])
            mask[max(0, int(pt_y * 3) - 6):max(0, math.ceil((pt_y + ph) * 3) + 6),
                 max(0, int(pl * 3) - 6):max(0, math.ceil((pl + pw) * 3) + 6)] = True
    return panel_report


def add_panel(plan, index, rect):
    map_item, extent, detail, frame_color, grid_report = _map_frame(plan, index, rect)
    north, scale, mask = _furniture(plan, index, rect, map_item, detail)
    if plan.charts and len(plan.map_rects) == 1:
        _statistics(plan, map_item, extent, rect, mask)
    _position(plan, index, rect, extent, mask, scale, north)
    panel_report = _caption(plan, index, rect, mask, frame_color, grid_report)
    from .style_contract import tiny_report

    small = tiny_report(map_item)
    plan.map_items.append(map_item)
    plan.map_reports.append(
        {
            "name": rect["name"],
            "rect_mm": dict(rect),
            "extent": [round(v, 7) for v in extent],
            **({"small_polygons": small} if small else {}),
            "layer_names": [
                layer.name()
                for layer in (
                    map_item.layers() if hasattr(map_item, "layers") else []
                )
            ],
            "grid": grid_report,
            "north_arrow": north,
            "scale_bar": scale,
            "panel_label": panel_report,
        }
    )
