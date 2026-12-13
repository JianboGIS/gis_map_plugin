"""Compare rendered map corners with placement feedback from visual inspection."""
from __future__ import annotations


def inspect_print(created, exported):
    """Sample the exported PNG inside the neatline, excluding layout furniture."""
    import numpy as np
    from qgis.PyQt.QtGui import QImage

    layout = created["layout"]
    frame = layout["maps"][0]
    rect = frame["rect_mm"]
    path = next(
        (e.get("path") for e in exported["exports"] if e["format"] == "png"), None
    )
    if not path:
        return {"available": False}
    image = QImage(path)
    if image.isNull():
        return {"available": False}
    # Bound memory independently of the print DPI.
    image = image.scaledToWidth(1000).convertToFormat(QImage.Format_RGBA8888)
    sx = image.width() / layout["page"]["width_mm"]
    sy = image.height() / layout["page"]["height_mm"]
    pixels = np.frombuffer(
        image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8
    )
    pixels = pixels.reshape(image.height(), image.width(), 4)
    x, y, w, h = (rect[k] for k in ("x_mm", "y_mm", "width_mm", "height_mm"))
    crop = pixels[round(y*sy):round((y+h)*sy), round(x*sx):round((x+w)*sx)]
    if min(crop.shape[:2]) < 12:
        return {"available": False}
    ink = ((crop[:, :, :3].min(axis=2) < 245) & (crop[:, :, 3] > 32)).astype(float)
    positions = {}
    for key in ("scale_bar", "north_arrow", "legend"):
        item = frame.get(key, {})
        if not item.get("visible") or "x_mm" not in item:
            continue
        left, top = item["x_mm"] - x, item["y_mm"] - y
        width = item.get("width_mm", item.get("size_mm", 0))
        height = item.get("height_mm", item.get("size_mm", 0))
        ink[max(0, round((top-.4)*sy)):round((top+height+.4)*sy),
            max(0, round((left-.4)*sx)):round((left+width+.4)*sx)] = np.nan
        positions[key] = ("top" if top + height/2 < h/2 else "bottom") + (
            "-left" if left + width/2 < w/2 else "-right")
        if key == "north_arrow" and min(top, h-top-height) > .12*h:
            positions[key] = "middle-" + positions[key].split("-")[1]
    margin = max(1, round(min(sx, sy) * 1.8))
    ink = ink[margin:-margin, margin:-margin]
    rh, rw = max(1, round(ink.shape[0]*.3)), max(1, round(ink.shape[1]*.32))
    corners = {}
    for side, rows in (("top", ink[:rh]), ("bottom", ink[-rh:])):
        for edge, region in (("left", rows[:, :rw]), ("right", rows[:, -rw:])):
            if np.isfinite(region).any():
                corners[f"{side}-{edge}"] = round(1 - float(np.nanmean(region)), 4)
    return {"available": True, "clear_fraction": corners, "positions": positions,
            "legend_inside": "legend" in positions}


def suggest(observed, feedback):
    clear = observed.get("clear_fraction", {})
    upper = (
        "top-left"
        if clear.get("top-left", 0) > clear.get("top-right", 0) + 0.025
        else "top-right"
    )
    lower = observed.get("positions", {}).get("legend", "bottom-left")
    if lower not in ("bottom-left", "bottom-right"):
        lower = "bottom-left"
    return {"north_arrow": feedback.get("north_arrow", upper),
            "legend": feedback.get("legend", lower)}


def mismatches(observed, preferences):
    positions = observed.get("positions", {})
    return [
        key for key, expected in preferences.items() if positions.get(key) != expected
    ]
