from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import LayoutPreset



def _add_label(layout, text: str, rect: Mapping[str, float], size_pt: float, *,
               align: str = "left", bold: bool = False, color: str = "#1a1a1a",
               role: str | None = None):
    from . import layout as api

    from qgis.core import QgsLayoutItemLabel

    label = QgsLayoutItemLabel(layout)
    label.setText(str(text))
    label.setTextFormat(api._text_format(api.cjk_font(size_pt, bold=bold), color))
    label.setHAlign(api._alignment(align))
    from qgis.PyQt.QtCore import Qt

    label.setVAlign(int(Qt.AlignTop))
    if role:
        label.setCustomProperty("gismap/role", str(role))
    label.attemptMove(api._point(rect["x_mm"], rect["y_mm"]))
    label.attemptResize(api._size(rect["width_mm"], rect["height_mm"]))
    layout.addLayoutItem(label)
    return label


def _add_badge(layout, config, badge_rect, width, height):
    from qgis.core import QgsFillSymbol, QgsLayoutItemShape
    from . import layout as api

    background = api._qcolor(str(config.get("background_color") or "#FFFFFF"))
    try:
        background.setAlpha(int(config.get("background_alpha", 215)))
    except Exception:
        pass
    frame = api._qcolor(str(config.get("frame_color") or "#8A8A8A"))
    try:
        frame.setAlpha(int(config.get("frame_alpha", 150)))
    except Exception:
        pass

    badge = QgsLayoutItemShape(layout)
    badge.setShapeType(QgsLayoutItemShape.Rectangle)
    try:
        badge.setSymbol(
            QgsFillSymbol.createSimple(
                {
                    "color": "%d,%d,%d,%d"
                    % (
                        background.red(),
                        background.green(),
                        background.blue(),
                        background.alpha(),
                    ),
                    "outline_color": "%d,%d,%d,%d"
                    % (frame.red(), frame.green(), frame.blue(), frame.alpha()),
                    "outline_width": "0.15",
                }
            )
        )
    except Exception:
        pass
    badge.attemptMove(api._point(badge_rect["x_mm"], badge_rect["y_mm"]))
    badge.attemptResize(api._size(width, height))
    layout.addLayoutItem(badge)


def _add_panel_label(
    layout,
    preset: LayoutPreset,
    rect: Mapping[str, float],
    text: str,
    *,
    font_pt: float | None = None,
    style: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Render a bold sans-serif panel badge at the map cell's top-left.

    ISSUE-044: the badge is drawn as two items sharing the same tight rect - a
    translucent white rounded box (``QgsLayoutItemShape``) and a transparent,
    fully centred glyph label.  Splitting them lets the glyph be nudged to the
    optical centre (QGIS centres on the font ascent/descent box, which sits a
    fraction of a millimetre low) while the visible box stays put.  The result
    is a crisp, compact badge with the bold ``a``/``b`` dead-centre.
    """

    from . import layout as api

    from qgis.core import (
        QgsLayoutItemLabel,
        QgsLayoutSize,
        QgsUnitTypes,
    )
    from qgis.PyQt.QtCore import Qt

    config = dict(api.PANEL_LABEL_DEFAULTS)
    config.update(dict(style or {}))
    size_pt = float(font_pt if font_pt is not None else preset.panel_label_pt or 8.0)
    badge_rect = api.panel_label_rect(rect, text, font_pt=size_pt, style=config)
    width = float(badge_rect["width_mm"])
    height = float(badge_rect["height_mm"])

    _add_badge(layout, config, badge_rect, width, height)

    label = QgsLayoutItemLabel(layout)
    label.setText(str(text))
    label.setCustomProperty("gismap/role", "panel_label")
    family = str(config.get("font_family") or "").strip() or None
    label.setTextFormat(
        api._text_format(
            api.cjk_font(size_pt, bold=True, family=family),
            str(config.get("color") or "#111111"),
        )
    )
    label.setHAlign(int(Qt.AlignHCenter) | int(Qt.AlignVCenter))
    label.setVAlign(int(Qt.AlignVCenter))
    label.setMargin(0.0)
    try:
        label.setMarginX(0.0)
        label.setMarginY(0.0)
    except Exception:
        pass
    label.setBackgroundEnabled(False)
    label.setFrameEnabled(False)
    try:
        label.setFixedSize(
            QgsLayoutSize(width, height, QgsUnitTypes.LayoutMillimeters)
        )
    except Exception:
        pass
    # Optical centring: QGIS vertically centres the ascent/descent box, whose
    # visual middle is a little below the badge's geometric middle.
    optical_offset = float(config.get("optical_offset_mm", 0.22)) * (height / 4.4)
    label.attemptMove(
        api._point(badge_rect["x_mm"], float(badge_rect["y_mm"]) - optical_offset)
    )
    label.attemptResize(api._size(width, height))
    layout.addLayoutItem(label)
    return {
        "text": str(text),
        "font_pt": size_pt,
        "bold": True,
        "rect_mm": badge_rect,
        "background_alpha": int(config.get("background_alpha", 215)),
        "h_align": "center",
        "v_align": "center",
    }


def _alignment(name: str) -> int:
    # ISSUE-020: PyQt5 rejects a composite Qt.Alignment object in
    # QgsLayoutItemLabel.setHAlign(); the integer flag value is accepted.
    from qgis.PyQt.QtCore import Qt

    value = {
        "left": int(Qt.AlignLeft),
        "center": int(Qt.AlignHCenter),
        "right": int(Qt.AlignRight),
    }.get(str(name).lower(), int(Qt.AlignLeft))
    return value | int(Qt.AlignVCenter)

def fit_extent_to_aspect(
    extent: Sequence[float], width_mm: float, height_mm: float, padding: float = 0.03
) -> list[float]:
    """Expand a bbox so its aspect ratio matches the map frame (no distortion)."""

    min_x, min_y, max_x, max_y = (float(v) for v in extent[:4])
    if min_x > max_x:
        min_x, max_x = max_x, min_x
    if min_y > max_y:
        min_y, max_y = max_y, min_y
    width = max(max_x - min_x, 1e-9)
    height = max(max_y - min_y, 1e-9)
    target = max(float(width_mm), 1e-6) / max(float(height_mm), 1e-6)
    centre_x = (min_x + max_x) / 2.0
    centre_y = (min_y + max_y) / 2.0
    if width <= 1e-8 and height <= 1e-8:
        # ISSUE-032: a single-point layer has a zero-size extent.  Multiplication
        # by the aspect ratio never grows a zero, which produced a degenerate
        # map (and a 2.5e-10 degree graticule).  Fall back to a ~0.4 degree box.
        width = height = 0.4
    if width / height < target:
        width = height * target
    else:
        height = width / target
    width *= 1.0 + 2.0 * float(padding)
    height *= 1.0 + 2.0 * float(padding)
    return [
        centre_x - width / 2.0,
        centre_y - height / 2.0,
        centre_x + width / 2.0,
        centre_y + height / 2.0,
    ]



def _map_extent_for(
    rect: Mapping[str, float], preset: LayoutPreset, layer_extent, bbox
):
    """Compute a padded extent matching the map frame's aspect ratio."""

    # ISSUE-044: the default 3% halo left a visible white band inside the map
    # frame (and made the panel badge look like a white square on white).
    # Presets that must fill the frame edge-to-edge set extent_padding: 0.
    from . import layout as api

    try:
        padding = float(preset.map.get("extent_padding", 0.03))
    except Exception:
        padding = 0.03
    if bbox:
        base = [float(v) for v in bbox[:4]]
    elif layer_extent is not None and not layer_extent.isNull():
        base = [
            float(layer_extent.xMinimum()),
            float(layer_extent.yMinimum()),
            float(layer_extent.xMaximum()),
            float(layer_extent.yMaximum()),
        ]
    else:
        base = [0.0, 0.0, 1.0, 1.0]
    return api.fit_extent_to_aspect(
        base, rect["width_mm"], rect["height_mm"], padding=padding
    )


def _add_north_arrow(
    layout, map_item, preset: LayoutPreset, rect: Mapping[str, float]
) -> dict[str, Any]:
    from . import layout as api

    from qgis.core import QgsLayoutItemPicture

    config = preset.north_arrow if isinstance(preset.north_arrow, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    svg = api.north_arrow_svg(config.get("svg"))
    if not svg:
        return {"visible": False, "reason": "no bundled north arrow SVG"}
    size = float(config.get("size_mm", 9.0))
    margin = float(config.get("margin_mm", 2.0))
    anchor = str(config.get("anchor") or "top-right").lower()
    if anchor == "bottom-right":
        x = rect["x_mm"] + rect["width_mm"] - size - margin
        y = rect["y_mm"] + rect["height_mm"] - size - margin
    elif anchor == "top-left":
        x = rect["x_mm"] + margin
        y = rect["y_mm"] + margin
    else:
        x = rect["x_mm"] + rect["width_mm"] - size - margin
        y = rect["y_mm"] + margin
    picture = QgsLayoutItemPicture(layout)
    picture.setPicturePath(svg)
    picture.setCustomProperty("gismap/role", "north")
    # The default QgsLayoutItemPicture background is opaque dark grey, which
    # paints a large block over the map (ISSUE-023).
    picture.setBackgroundEnabled(False)
    picture.attemptMove(api._point(x, y))
    picture.attemptResize(api._size(size, size))
    layout.addLayoutItem(picture)
    return {
        "visible": True,
        "svg": svg,
        "x_mm": x,
        "y_mm": y,
        "size_mm": size,
        "_item": picture,
    }


def _layout_item_bounds(layout, preset: LayoutPreset) -> list[dict[str, Any]]:
    """Return on-page bounds for every layout item (PIT-008 diagnostics)."""

    from . import layout as api

    items: list[dict[str, Any]] = []
    try:
        layout_items = layout.items()
    except Exception:
        return items
    for item in layout_items:
        if not hasattr(item, "pagePositionWithUnits"):
            continue
        try:
            position = item.pagePositionWithUnits()
            size = item.sizeWithUnits()
            units = position.units()
            factor = 1.0
            layout_units = api._units()
            if units == layout_units.LayoutInches:
                factor = api.MM_PER_INCH
            elif units == layout_units.LayoutCentimeters:
                factor = 10.0
            elif units == layout_units.LayoutPoints:
                factor = api.MM_PER_INCH / 72.0
            elif units == layout_units.LayoutPixels:
                factor = api.MM_PER_INCH / float(layout.renderContext().dpi() or 96.0)
            x_mm = float(position.x()) * factor
            y_mm = float(position.y()) * factor
            width_mm = float(size.width()) * factor
            height_mm = float(size.height()) * factor
        except Exception:
            continue
        items.append(
            {
                "id": str(getattr(item, "id", lambda: "")() or ""),
                "type": type(item).__name__,
                "x_mm": round(x_mm, 2),
                "y_mm": round(y_mm, 2),
                "width_mm": round(width_mm, 2),
                "height_mm": round(height_mm, 2),
                "within_page": (
                    x_mm >= -0.6
                    and y_mm >= -0.6
                    and x_mm + width_mm <= preset.width_mm + 0.6
                    and y_mm + height_mm <= preset.height_mm + 0.6
                ),
            }
        )
    return items


def _map_occupancy(map_item, rect, label_boxes=None, *, protect_labels=False):
    import numpy as np
    from qgis.core import QgsMapRendererSequentialJob
    from qgis.PyQt.QtCore import QSizeF
    from qgis.PyQt.QtGui import QColor, QImage

    size = QSizeF(round(rect["width_mm"] * 3), round(rect["height_mm"] * 3))
    settings = map_item.mapSettings(map_item.extent(), size, 76.2, True)
    settings.setBackgroundColor(QColor(0, 0, 0, 0))
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    protected = []
    if label_boxes is not None or protect_labels:
        from qgis.PyQt.QtCore import QPointF
        results = job.takeLabelingResults()
        for label in results.allLabels() if results else ():
            points = [
                map_item.mapToScene(map_item.mapToItemCoords(QPointF(p.x(), p.y())))
                for p in label.cornerPoints
            ]
            if points:
                protected.append(
                    (
                        min(p.x() for p in points),
                        min(p.y() for p in points),
                        max(p.x() for p in points),
                        max(p.y() for p in points),
                    )
                )
        if label_boxes is not None:
            label_boxes.extend(protected)
    image = job.renderedImage().convertToFormat(QImage.Format_RGBA8888)
    if job.errors() or image.isNull():
        return None
    pixels = np.frombuffer(
        image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8
    )
    occupied = pixels.reshape(image.height(), image.width(), 4)[:, :, 3] > 0
    if protect_labels:
        for left, top, right, bottom in protected:
            x, y = rect["x_mm"], rect["y_mm"]
            occupied[max(0, int((top-y)*3)-6):max(0, math.ceil((bottom-y)*3)+6),
                     max(0, int((left-x)*3)-6):max(0, math.ceil((right-x)*3)+6)] = True
    return occupied if occupied.any() else None


def _position_series(items, reports, masks, columns):
    """Reserve one footprint in the union of all panels, in frame coordinates."""
    from . import layout as api

    import numpy as np

    for start in range(0, len(items), columns):
        api._align_comparison_ticks(
            items[start : start + columns], reports[start : start + columns]
        )
    for col in range(columns):
        api._align_comparison_ticks(
            items[col::columns], reports[col::columns], vertical=True
        )
    for index, item in enumerate(items):
        item.setCustomProperty("gismap/seriesIndex", index)
        item.setCustomProperty("gismap/seriesColumns", columns)
    union = None
    if all(m is not None for m in masks):
        h, w = (min(m.shape[i] for m in masks) for i in (0, 1))
        union = np.logical_or.reduce([m[:h, :w] for m in masks])
    for key in ("scale_bar", "north_arrow"):
        parts = [(r["rect_mm"], r[key], r[key].pop("_item", None)) for r in reports]
        if union is None or any(item is None for _, _, item in parts):
            continue
        sizes = [item.sizeWithUnits() for _, _, item in parts]
        rect, info, _ = parts[0]
        preferred = info["x_mm"] - rect["x_mm"], info["y_mm"] - rect["y_mm"]
        width, height = max(s.width() for s in sizes), max(s.height() for s in sizes)
        position = api._empty_position(union, width, height, preferred)
        if position is None:
            for item in items:
                item.setCustomProperty("gismap/noSpace/" + key, True)
            break
        for rect, info, item in parts:
            x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
            item.attemptMove(api._point(x, y))
            info.update(x_mm=x, y_mm=y, placement="shared")
    for report in reports:
        for key in ("scale_bar", "north_arrow"):
            report[key].pop("_item", None)


def _empty_position(mask, width, height, preferred, *, lower_left=False):
    """Find the nearest clear rectangle, including a 1 mm buffer on each side."""
    import numpy as np

    rows, cols = mask.shape
    width = math.ceil(width * 3) + 6
    height = math.ceil(height * 3) + 6
    if width + 6 > cols or height + 6 > rows:
        return None
    summed = np.pad(mask.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    counts = (summed[height:, width:] - summed[:-height, width:]
              - summed[height:, :-width] + summed[:-height, :-width])
    ys, xs = np.where(counts[3:-3, 3:-3] == 0)
    if lower_left:
        fits = (xs + 3 + width/2 < cols/2) & (ys + 3 + height/2 > rows/2)
        xs, ys = xs[fits], ys[fits]
    if not len(xs):
        return None
    distances = (xs + 6 - preferred[0] * 3) ** 2 + (ys + 6 - preferred[1] * 3) ** 2
    best = distances.argmin()
    left, top = int(xs[best]) + 3, int(ys[best]) + 3
    mask[top:top + height, left:left + width] = True
    return left / 3 + 1, top / 3 + 1


def _place_in_map(
    mask, rect, report, item, width, height, preferred, *, lower_left=False
):
    from . import layout as api

    position = api._empty_position(
        mask, width, height, preferred, lower_left=lower_left
    )
    if position is None:
        return False
    x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
    item.attemptMove(api._point(x, y))
    report.update(x_mm=x, y_mm=y, placement="inside")
    return True


def _legend_opening(
    mask, width, height, side=None, target=(0.20, 0.74), *, allow_upper=True
):
    """Find a roomy opening at 3 px/mm, after reserving labels and decorations."""
    import numpy as np

    rows, cols = mask.shape
    w, h = math.ceil(width*3), math.ceil(height*3)
    summed = np.pad(mask.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    # Prefer breathing room on every side to a closer but cramped placement.
    # Keep at least 2.67 mm (8 px) clearance on medium/wide maps so inset legends
    # never crowd point labels (e.g. S01); on narrow single-column frames (< 86 mm)
    # allow down to 1.67 mm (5 px) because protect_labels already pads labels by 2 mm.
    if side:
        pads = (42, 33, 24, 18, 12, 8, 6)
    elif cols < 260:
        pads = (42, 33, 24, 18, 12, 8, 5)
    else:
        pads = (42, 33, 24, 18, 12, 8)
    bands = [("lower", target)]
    if allow_upper and not side:
        bands.append(("upper", (.20, .24)))
    for band, band_target in bands:
        for pad in pads:
            a, b = w + 2*pad, h + 2*pad
            if a >= cols or b >= rows:
                continue
            occupied = (summed[b:, a:] - summed[:-b, a:]
                        - summed[b:, :-a] + summed[:-b, :-a])
            yy, xx = np.where(occupied == 0)
            if not len(xx):
                continue
            cx, cy = xx + a/2, yy + b/2
            if band == "lower":
                good = (cy > rows*.52) & ((cx < cols*.42) | (cx > cols*.58))
                if side:
                    good &= (cx > cols/2) if side == "bottom-right" else (cx < cols/2)
            else:
                good = (cy < rows*.48) & ((cx < cols*.42) | (cx > cols*.58))
            if not good.any():
                continue
            dx = np.minimum(cx, cols-cx)/cols - band_target[0]
            score = dx**2 + (cy/rows - band_target[1])**2
            i = int(np.argmin(np.where(good, score, np.inf)))
            x, y = int(xx[i]), int(yy[i])
            mask[y:y+b, x:x+a] = True
            v_edge = "bottom" if band == "lower" else "top"
            h_edge = "right" if cx[i] > cols/2 else "left"
            return dict(left=(x+pad)/3, top=(y+pad)/3, clearance_mm=round(pad/3, 2),
                        anchor=f"{v_edge}-{h_edge}")
    return None


def _adaptive_sizes(rect, fraction=.088):
    short = min(rect["width_mm"], rect["height_mm"])
    return round(min(17, max(7, short * fraction)), 2), round(
        min(6, max(3, short * 0.032)), 2
    )
