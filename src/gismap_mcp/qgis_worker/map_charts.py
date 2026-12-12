"""Projected raster summaries and editable QGIS layout graphics."""

from __future__ import annotations

import math


def summarize(band, transform, extent, classes, selected):
    """Bin pixel centres into map-aligned strips, keeping native cell areas."""
    import numpy as np

    west, dx, skew_x, north, skew_y, dy = transform
    if skew_x or skew_y or dx <= 0 or dy >= 0:
        raise ValueError("Statistics require a north-up raster")
    xmin, ymin, xmax, ymax = extent
    bins = 100
    columns = np.zeros(bins, dtype=np.int64)
    rows = np.zeros(bins, dtype=np.int64)
    counts = {value: 0 for value in classes}
    left = max(0, math.floor((xmin - west) / dx))
    right = min(band.XSize, math.ceil((xmax - west) / dx))
    top = max(0, math.floor((ymax - north) / dy))
    bottom = min(band.YSize, math.ceil((ymin - north) / dy))
    nodata = band.GetNoDataValue()
    mask = band.GetMaskBand()
    for y in range(top, bottom, 512):
        for x in range(left, right, 512):
            window = x, y, min(512, right - x), min(512, bottom - y)
            data = band.ReadAsArray(*window)
            valid = np.isfinite(data) & (mask.ReadAsArray(*window) != 0)
            if nodata is not None:
                valid &= data != nodata
            xs = west + (x + np.arange(window[2]) + .5) * dx
            ys = north + (y + np.arange(window[3]) + .5) * dy
            valid &= (xs >= xmin) & (xs < xmax)
            valid &= ((ys > ymin) & (ys <= ymax))[:, None]
            values, sizes = np.unique(data[valid], return_counts=True)
            for value, size in zip(values, sizes):
                if value not in counts:
                    raise ValueError(f"Missing palette entry for raster value {value}")
                counts[value] += int(size)
            matched = valid & np.isin(data, selected)
            xbins = np.floor((xs - xmin) * bins / (xmax - xmin)).astype(int)
            ybins = np.floor((ymax - ys) * bins / (ymax - ymin)).astype(int)
            np.add.at(columns, xbins.clip(0, bins - 1), matched.sum(axis=0))
            np.add.at(rows, ybins.clip(0, bins - 1), matched.sum(axis=1))
    total = sum(counts.values())
    if not total:
        raise ValueError("No valid cells in the map extent")
    area = -dx * dy / 1e6
    chosen = sum(counts[value] for value in set(selected))
    return {
        "valid_cells": total, "area_km2": total * area, "selected_km2": chosen * area,
        "selected_percent": 100 * chosen / total,
        "classes": [dict(classes[key], value=key, cells=count, percent=100 * count / total)
                    for key, count in counts.items()],
        "west_to_east_km2": (columns * area).tolist(),
        "north_to_south_km2": (rows * area).tolist(),
    }


def raster_summary(layer, config, extent, crs, source_path=None):
    from osgeo import gdal
    from qgis.core import QgsPalettedRasterRenderer, QgsUnitTypes

    renderer = layer.renderer()
    if not isinstance(renderer, QgsPalettedRasterRenderer):
        raise ValueError("Choose a paletted raster for map_statistics.layer")
    if layer.crs() != crs or crs.isGeographic() or crs.mapUnits() != QgsUnitTypes.DistanceMeters:
        raise ValueError("Use a shared projected map and raster CRS with metre units")
    classes = {entry.value: {"color": entry.color.name(), "label": entry.label}
               for entry in renderer.classes()}
    selected = config.get("values")
    if not isinstance(selected, list) or not selected or not all(
        isinstance(value, (float, int)) and value in classes for value in selected
    ):
        raise ValueError("values must list existing raster class codes")
    dataset = gdal.Open(source_path or layer.source().split("|")[0])
    if dataset is None:
        raise ValueError("Cannot open the source raster for map statistics")
    summary = summarize(dataset.GetRasterBand(renderer.band()), dataset.GetGeoTransform(),
                        extent, classes, selected)
    summary["label"] = str(config.get("label") or " + ".join(str(v) for v in selected))
    summary["values"] = selected
    return summary


def _polygon(layout, name, points, color):
    from qgis.core import QgsLayoutItemPolygon, QgsFillSymbol
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    item = QgsLayoutItemPolygon(QPolygonF([QPointF(x, y) for x, y in points]), layout)
    item.setSymbol(QgsFillSymbol.createSimple({"color": color, "outline_style": "no"}))
    item.setId(name)
    layout.addLayoutItem(item)


def _text(layout, text, x, y, width, size=7, color="#26394d", bold=False):
    from .layout import _add_label

    rect = {"x_mm": x, "y_mm": y, "width_mm": width, "height_mm": 5}
    _add_label(layout, text, rect, size, align="center", color=color, bold=bold)


def donut(layout, summary, x, y):
    cx, cy = x + 20, y + 17.5
    angle = -math.pi / 2
    labels = []
    for entry in summary["classes"]:
        if not entry["cells"]:
            continue
        span = math.tau * entry["percent"] / 100
        steps = max(2, math.ceil(span * 40))
        angles = [angle + span * index / steps for index in range(steps + 1)]
        points = [(cx + radius * math.cos(theta), cy + radius * math.sin(theta))
                  for radius, arc in ((11.5, angles), (7, reversed(angles))) for theta in arc]
        _polygon(layout, "Class " + str(entry["value"]), points, entry["color"])
        middle = angle + span / 2
        labels.append((entry["percent"], cx + 16 * math.cos(middle), cy + 15 * math.sin(middle)))
        angle += span
    placed = []
    for percent, tx, ty in sorted(labels, reverse=True):
        if all(abs(tx - px) >= 7.5 or abs(ty - py) >= 3.2 for px, py in placed):
            _text(layout, f"{percent:.1f}%", tx - 5, ty - 1.6, 10, 6.5)
            placed.append((tx, ty))
    _text(layout, summary["label"], cx - 9, cy - 3.8, 18, 6.6)
    _text(layout, f"{summary['selected_percent']:.1f}%", cx - 9, cy - .4, 18, 8, bold=True)


def marginals(layout, summary, rect):
    left, top = rect["x_mm"], rect["y_mm"]
    width, height = rect["width_mm"], rect["height_mm"]
    horizontal, vertical = summary["west_to_east_km2"], summary["north_to_south_km2"]
    peak = max(max(horizontal), max(vertical))
    step = 10 ** math.floor(math.log10(peak)) if peak else 1
    limit = max(1, math.ceil(peak / step)) * step
    depth = 18
    for across, values in ((True, horizontal), (False, vertical)):
        points = [(0, 0)]
        for index, value in enumerate(values):
            level = depth * value / limit
            points.extend([(index / len(values), level), ((index + 1) / len(values), level)])
        points.append((1, 0))
        if across:
            coords = [(left + width * pos, top - 6 - level) for pos, level in points]
        else:
            coords = [(left - 6 - level, top + height * pos) for pos, level in points]
        if any(values):
            _polygon(layout, "Eastings" if across else "Northings", coords, "#28678b")
    _text(layout, summary["label"], left - 30, top - 27, 19, 8, bold=True)
    _text(layout, "km²", left - 30, top - 22, 19)
    for fraction in (0, .5, 1):
        label = f"{limit * fraction:g}"
        if not fraction:
            # Both marginal profiles share the origin at (left - 6, top - 6).
            _text(layout, label, left - 11, top - 8.5, 10, 6)
            continue
        _text(layout, label, left - 10, top - 7.5 - fraction * depth, 10, 6)
        _text(layout, label, left - 11 - fraction * depth, top - 5, 10, 6)
        if fraction:
            pos = top - 6 - fraction * depth
            _polygon(layout, f"Y guide {fraction}", [(left, pos), (left+width, pos),
                     (left+width, pos+.1), (left, pos+.1)], "#b2c5d0")
            pos = left - 6 - fraction * depth
            _polygon(layout, f"X guide {fraction}", [(pos, top), (pos, top+height),
                     (pos+.1, top+height), (pos+.1, top)], "#b2c5d0")
