"""Projected raster summaries and editable QGIS layout graphics."""

from __future__ import annotations

import math


def _area_metadata(crs):
    """Check the projection method, including custom CRSs without EPSG IDs."""
    projection = crs.projectionAcronym().lower()
    if crs.authid().upper() in {
        "EPSG:3857",
        "EPSG:3395",
        "ESRI:102100",
    } or projection in {
        "merc",
        "webmerc",
    }:
        raise ValueError(
            "Mercator distorts map_statistics areas. Reproject the raster and map "
            "to an equal-area CRS in metres using nearest-neighbour resampling."
        )
    metadata = {
        "area_method": "projected_cell_area",
        "area_crs": crs.authid() or projection,
    }
    if projection not in {"aea", "laea", "cea", "eqearth", "moll", "sinu"}:
        metadata["area_warning"] = (
            "Areas and percentages use projected pixel sizes and may be distorted. "
            "For area comparisons use an equal-area CRS."
        )
    return metadata


def summarize(band, transform, extent, classes, selected, *, crs):
    """Bin pixel centres into map-aligned strips, keeping native cell areas."""
    import numpy as np

    area_metadata = _area_metadata(crs)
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
    accent = classes[selected[0]].get("color") if len(selected) == 1 else None
    return {
        **area_metadata,
        "accent": accent or "#28678b",
        "valid_cells": total,
        "area_km2": total * area,
        "selected_km2": chosen * area,
        "selected_percent": 100 * chosen / total,
        "classes": [
            dict(classes[key], value=key, cells=count, percent=100 * count / total)
            for key, count in counts.items()
        ],
        "west_to_east_km2": (columns * area).tolist(),
        "north_to_south_km2": (rows * area).tolist(),
    }


def raster_summary(layer, config, extent, crs, source_path=None):
    from osgeo import gdal
    from qgis.core import QgsPalettedRasterRenderer, QgsUnitTypes

    renderer = layer.renderer()
    if not isinstance(renderer, QgsPalettedRasterRenderer):
        raise ValueError("Choose a paletted raster for map_statistics.layer")
    if (
        layer.crs() != crs
        or crs.isGeographic()
        or crs.mapUnits() != QgsUnitTypes.DistanceMeters
    ):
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
    summary = summarize(
        dataset.GetRasterBand(renderer.band()),
        dataset.GetGeoTransform(),
        extent,
        classes,
        selected,
        crs=crs,
    )
    summary["label"] = str(config.get("label") or " + ".join(str(v) for v in selected))
    summary["values"] = selected
    summary["lang"] = config.get("lang", "zh")
    if summary["lang"] not in ("zh", "en"):
        raise ValueError("Choose zh or en for map_statistics.lang")
    return summary


def transect(config, extent):
    points = config.get("line")
    samples = config.get("samples", 301)
    if type(samples) is not int or not 10 <= samples <= 1000:
        raise ValueError("profile.samples must be 10–1000")
    if not isinstance(points, list) or len(points) != 2 or any(
            not isinstance(p, list) or len(p) != 2 or
            not all(type(v) in (int, float) and math.isfinite(v) for v in p)
            or not (extent[0] <= p[0] <= extent[2] and extent[1] <= p[1] <= extent[3])
            for p in points) or points[0] == points[1]:
        raise ValueError(
            "profile.line needs two distinct map CRS points inside the frame"
        )
    a, b = points
    return [[v + (w-v)*i/(samples-1) for v, w in zip(a, b)] for i in range(samples)]


def elevation_profile(layers, config, extent, crs):
    from qgis.core import QgsPointXY, QgsRasterLayer
    index = config.get("layer") if isinstance(config, dict) else None
    if type(index) is not int or not 0 <= index < len(layers):
        raise ValueError("profile.layer must identify a DEM in the layer list")
    dem = layers[index]
    if not isinstance(dem, QgsRasterLayer) or dem.crs() != crs:
        raise ValueError(
            "DEM must use the projected raster CRS and elevation in metres"
        )
    points = transect(config, extent)
    data = dem.dataProvider()
    values = []
    for p in points:
        value, ok = data.sample(QgsPointXY(*p), 1)
        values.append(
            float(value)
            if ok
            and math.isfinite(value)
            and not (
                data.sourceHasNoDataValue(1) and value == data.sourceNoDataValue(1)
            )
            else None
        )
    if not any(a is not None and b is not None for a, b in zip(values, values[1:])):
        raise ValueError("No continuous DEM samples along A–B")
    return dict(line=config["line"], distance_km=math.dist(*config["line"])/1000,
                elevations_m=values, missing=values.count(None), layer=index)


def _line(layout, name, points, color, width=.28, halo=False):
    from qgis.core import QgsLayoutItemPolyline, QgsLineSymbol
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF
    item = QgsLayoutItemPolyline(QPolygonF([QPointF(*p) for p in points]), layout)
    pen = QgsLineSymbol.createSimple({"line_color": color, "line_width": str(width)})
    if halo:
        outline = QgsLineSymbol.createSimple(
            {"line_color": "#ffffff", "line_width": str(width + 0.55)}
        )
        outline.appendSymbolLayer(pen.symbolLayer(0).clone())
        pen = outline
    item.setSymbol(pen)
    item.setId(name)
    layout.addLayoutItem(item)


def mark_profile(layout, profile, rect, extent, mask):
    west, south, east, north = extent
    w, h = rect["width_mm"], rect["height_mm"]
    xy = [
        ((x - west) * w / (east - west), (north - y) * h / (north - south))
        for x, y in profile["line"]
    ]
    points = [(rect["x_mm"]+x, rect["y_mm"]+y) for x, y in xy]
    _line(layout, "A–B", points, "#953e25", .38, True)
    for label, (px, py), (x, y) in zip("AB", points, xy):
        from .layout import _add_label
        from qgis.PyQt.QtGui import QColor
        left, top = min(w-5, max(0, x-2.5)), min(h-4, max(0, y-2))
        item = _add_label(
            layout,
            label,
            dict(x_mm=px - x + left, y_mm=py - y + top, width_mm=5, height_mm=4),
            7.3,
            align="center",
            bold=True,
            color="#953e25",
        )
        item.setBackgroundColor(QColor("#ffffff"))
        item.setBackgroundEnabled(True)
    if mask is not None:
        for i in range(math.ceil(math.dist(*xy)*3)+1):
            f = i/max(1, math.ceil(math.dist(*xy)*3))
            x, y = [round(3*(a+(b-a)*f)) for a, b in zip(*xy)]
            mask[max(0,y-7):y+8, max(0,x-8):x+9] = True


def resolve_statistics_attribution(
    source_index: int,
    layers,
    panel_layer_lists,
    extents,
    panel_crs_ids,
    panel_texts=(),
):
    """Determine unambiguous panel attribution for ``map_statistics.layer``.

    Pure helper (no QGIS imports) so multi-panel statistical attribution and
    rejection of misleading cross-extent aggregations can be unit-tested directly.
    """
    if not isinstance(source_index, int) or not 0 <= source_index < len(layers):
        raise ValueError("Invalid statistics layer index")
    target_layer = layers[source_index]
    containing = [
        idx
        for idx, panel_layers in enumerate(panel_layer_lists)
        if target_layer in panel_layers
    ]
    if not containing:
        raise ValueError("Statistics layer is hidden or not assigned to any map panel")

    def _extent_close(a, b) -> bool:
        return (
            len(a) == 4
            and len(b) == 4
            and all(
                math.isclose(float(x), float(y), rel_tol=1e-6, abs_tol=1e-6)
                for x, y in zip(a, b)
            )
        )

    def _label_for(idx: int) -> str:
        if idx < len(panel_texts) and str(panel_texts[idx]).strip():
            return str(panel_texts[idx]).strip()
        return f"({chr(97 + (idx % 26))})"

    layer_name = (
        target_layer.name() if hasattr(target_layer, "name") else str(target_layer)
    )
    if len(containing) == 1:
        idx = containing[0]
        return {
            "scope": "single_panel",
            "target_panel_index": idx,
            "attributed_panel_index": idx,
            "attributed_panel": _label_for(idx),
            "attributed_layer": layer_name,
            "attributed_extent": [round(float(v), 7) for v in extents[idx][:4]],
            "attributed_crs": panel_crs_ids[idx],
        }

    ref_idx = containing[0]
    ref_ext = extents[ref_idx]
    ref_crs = panel_crs_ids[ref_idx]
    for idx in containing[1:]:
        if not _extent_close(ref_ext, extents[idx]) or panel_crs_ids[idx] != ref_crs:
            raise ValueError(
                "Cannot attribute map_statistics unambiguously across panels with "
                "differing "
                "extents or CRS; assign map_statistics.layer to a single panel or use "
                "a shared extent"
            )
    return {
        "scope": "shared_extent_panels",
        "target_panel_index": ref_idx,
        "attributed_panel_indices": list(containing),
        "attributed_panels": [_label_for(i) for i in containing],
        "attributed_layer": layer_name,
        "attributed_extent": [round(float(v), 7) for v in ref_ext[:4]],
        "attributed_crs": ref_crs,
    }


def analysis_row(
    layout,
    summary,
    width,
    y,
    height,
    large=False,
    *,
    start_panel_index=0,
    panel_labels=(),
):
    from .layout_geometry import panel_letter_for_index, short_panel_token

    english = summary["lang"] == "en"
    charts = summary["charts"]
    both = "bars" in charts and "profile" in charts
    split = width*.43 if both else width-6
    if large:
        height -= 4
    font = 7.8 if large else 6.8
    _line(layout, "Analysis divider", [(6,y),(width-6,y)], "#a8bac4", .18)
    panel_offset = 0
    attr_suffix = ""
    if start_panel_index > 1 and summary.get("scope") == "single_panel":
        attr_token = short_panel_token(
            summary.get("attributed_panel"),
            int(summary.get("attributed_panel_index", 0)),
        )
        attr_suffix = f" · {attr_token}"
    if "bars" in charts:
        prefix = (
            f"{panel_letter_for_index(start_panel_index + panel_offset, panel_labels)} "
            " "
            if start_panel_index > 1
            else ""
        )
        panel_offset += 1
        bars_title = (
            f"{prefix}{'Area share (%)' if english else '各分区面积占比（%）'}"
            f"{attr_suffix}"
        )
        _text(layout, bars_title, 5, y+2, split-5, 8, bold=True)
        classes = summary["classes"]
        step = (height - 10) / max(1, len(classes))
        maximum = max((c["percent"] for c in classes), default=0.0)
        for i, c in enumerate(classes):
            cy = y + 8 + (i + 0.5) * step
            right = 32 + ((split - 46) * c["percent"] / maximum if maximum > 0 else 0.0)
            _text(layout, c["label"], 4, cy - 1.7, 27, font, align="right")
            if right > 32:
                _polygon(
                    layout,
                    f"Class {c['value']}",
                    [
                        (32, cy - 1.3),
                        (right, cy - 1.3),
                        (right, cy + 1.3),
                        (32, cy + 1.3),
                    ],
                    c["color"],
                )
            _text(
                layout,
                f"{c['percent']:.2f}",
                right + 0.6,
                cy - 1.7,
                11,
                font,
                align="left",
            )
    if "profile" in charts:
        profile = summary["profile"]
        values = profile["elevations_m"]
        valid = [v for v in values if v is not None]
        lo = math.floor(min(valid)/100)*100
        hi = max(lo+100, math.ceil(max(valid)/100)*100)
        x, end = (split+14 if both else 16), width-10
        prefix = (
            f"{panel_letter_for_index(start_panel_index + panel_offset, panel_labels)} "
            " "
            if start_panel_index > 1
            else ""
        )
        prof_title = (
            f"{prefix}{'A–B elevation (m)' if english else 'A–B 地形剖面（海拔 / m）'}"
        )
        _text(layout, prof_title, x, y+2, end-x, 8, bold=True)
        bottom = y+height-9
        for f in (0, .5, 1):
            py = bottom-(height-20)*f
            _line(layout, f"Elevation {f}", [(x,py),(end,py)], "#b5c7cc", .13)
            _text(layout, f"{lo+(hi-lo)*f:g}", x-12, py-1.7, 11, font)
        run = []
        for i, v in enumerate(values+[None]):
            if v is not None:
                run.append(
                    (
                        x + (end - x) * i / (len(values) - 1),
                        bottom - (height - 20) * (v - lo) / (hi - lo),
                    )
                )
            else:
                if len(run)>1:
                    _line(layout, f"Terrain {i}", run, "#953e25", .34)
                run = []
        _text(layout, "A  0", x-5, bottom+1, 10, font)
        _text(
            layout,
            "Distance (km)" if english else "距离 / km",
            (x + end) / 2 - 13,
            bottom + 1,
            26,
            font,
        )
        _text(layout, f"{profile['distance_km']:.1f}  B", end-10, bottom+1, 17, font)
        if large:
            for f in (.25, .75):
                px = x+(end-x)*f
                _line(
                    layout,
                    f"Distance {f}",
                    [(px, bottom), (px, bottom + 0.8)],
                    "#637c88",
                    0.2,
                )
                _text(
                    layout,
                    f"{profile['distance_km'] * f:.1f}",
                    px - 7,
                    bottom + 1,
                    14,
                    font,
                )


def _polygon(layout, name, points, color, outline_color=None, outline_width=0.14):
    from qgis.core import QgsLayoutItemPolygon, QgsFillSymbol
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    item = QgsLayoutItemPolygon(QPolygonF([QPointF(x, y) for x, y in points]), layout)
    props = {"color": color, "outline_style": "no"}
    if outline_color:
        props = {
            "color": color,
            "outline_color": outline_color,
            "outline_width": str(outline_width),
            "outline_style": "solid",
        }
    item.setSymbol(QgsFillSymbol.createSimple(props))
    item.setId(name)
    layout.addLayoutItem(item)


def _text(
    layout, text, x, y, width, size=7, color="#26394d", bold=False, align="center"
):
    from .layout import _add_label

    rect = {"x_mm": x, "y_mm": y, "width_mm": width, "height_mm": 5}
    _add_label(layout, text, rect, size, align=align, color=color, bold=bold)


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
        points = [
            (cx + radius * math.cos(theta), cy + radius * math.sin(theta))
            for radius, arc in ((11.5, angles), (7, reversed(angles)))
            for theta in arc
        ]
        _polygon(layout, "Class " + str(entry["value"]), points, entry["color"])
        middle = angle + span / 2
        labels.append(
            (entry["percent"], cx + 16 * math.cos(middle), cy + 15 * math.sin(middle))
        )
        angle += span
    placed = []
    for percent, tx, ty in sorted(labels, reverse=True):
        if all(abs(tx - px) >= 7.5 or abs(ty - py) >= 3.2 for px, py in placed):
            _text(layout, f"{percent:.1f}%", tx - 5, ty - 1.6, 10, 6.5)
            placed.append((tx, ty))
    _text(layout, summary["label"], cx - 9, cy - 3.8, 18, 6.6)
    _text(
        layout,
        f"{summary['selected_percent']:.1f}%",
        cx - 9,
        cy - 0.4,
        18,
        8,
        bold=True,
    )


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
            points.extend(
                [(index / len(values), level), ((index + 1) / len(values), level)]
            )
        points.append((1, 0))
        if across:
            coords = [(left + width * pos, top - 6 - level) for pos, level in points]
        else:
            coords = [(left - 6 - level, top + height * pos) for pos, level in points]
        if any(values):
            _polygon(
                layout,
                "Eastings" if across else "Northings",
                coords,
                summary.get("accent", "#28678b"),
            )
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
