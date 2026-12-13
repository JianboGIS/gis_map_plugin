"""Graticules and scale bars for QGIS print layouts."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker.styling import cjk_font
from gismap_mcp.utils.presets import LayoutPreset


def nice_interval(span: float, target_divisions: int = 5) -> float:
    """Choose a 1/2/2.5/5 x 10^k grid interval for a map span."""

    span = abs(float(span))
    divisions = max(1, int(target_divisions))
    if span <= 0:
        return 1.0
    raw = span / divisions
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiplier in (1.0, 2.0, 2.5, 5.0, 10.0):
        candidate = multiplier * magnitude
        if candidate >= raw:
            return float(candidate)
    return float(10 * magnitude)


def annotation_precision(interval: float) -> int:
    """Minimum decimal places that preserve the spacing of adjacent labels."""
    for places in range(9):
        if math.isclose(
            interval, round(interval, places), abs_tol=1e-12, rel_tol=1e-12
        ):
            return places
    return 8


def choose_grid_intervals(
    span_x: float,
    span_y: float,
    frame_width_mm: float = 100.0,
    frame_height_mm: float = 100.0,
    *,
    explicit_interval: float | None = None,
    explicit_x: float | None = None,
    explicit_y: float | None = None,
) -> tuple[float, float]:
    """Choose readable X/Y graticule intervals adapted to frame size and aspect ratio.

    Respects explicit user intervals.  For near-square study areas X and Y share
    a uniform interval; for elongated areas each axis picks its own nice step so
    neither axis collapses to zero ticks or crowds its labels.
    """
    if explicit_x is not None and explicit_y is not None:
        return float(explicit_x), float(explicit_y)
    if explicit_interval is not None:
        val = float(explicit_interval)
        return (
            float(explicit_x) if explicit_x is not None else val,
            float(explicit_y) if explicit_y is not None else val,
        )
    sx = abs(float(span_x))
    sy = abs(float(span_y))
    fw = max(20.0, float(frame_width_mm))
    fh = max(20.0, float(frame_height_mm))
    spacing_x = 22.0 if fw <= 85.0 else (26.0 if fw <= 125.0 else 32.0)
    spacing_y = 20.0 if fh <= 70.0 else (25.0 if fh <= 115.0 else 30.0)
    target_x = max(2, min(6, int(round(fw / spacing_x))))
    target_y = max(2, min(6, int(round(fh / spacing_y))))
    ix = nice_interval(sx, target_x)
    iy = nice_interval(sy, target_y)
    # Prevent >7 ticks or <1.6 ticks when rounding lands near a boundary.
    if sx > 0 and sx / ix < 1.6 and target_x < 8:
        ix = nice_interval(sx, target_x + 2)
    if sy > 0 and sy / iy < 1.6 and target_y < 8:
        iy = nice_interval(sy, target_y + 2)
    if explicit_x is not None:
        ix = float(explicit_x)
    if explicit_y is not None:
        iy = float(explicit_y)
    if explicit_x is None and explicit_y is None and ix > 0 and iy > 0:
        ratio = max(ix, iy) / min(ix, iy)
        if ratio <= 1.5:
            lo, hi = min(ix, iy), max(ix, iy)
            # Prefer a shared uniform grid when both axes stay comfortably populated.
            if sx / lo <= 6.5 and sy / lo <= 6.5 and sx / lo >= 1.8 and sy / lo >= 1.8:
                ix = iy = lo
            elif sx / hi >= 1.8 and sy / hi >= 1.8:
                ix = iy = hi
    return float(ix), float(iy)


def scale_segment_limit(limit: float) -> float:
    """Largest standard segment that fits the available map distance."""
    magnitude = 10 ** math.floor(math.log10(limit))
    for multiplier in (5.0, 2.5, 2.0, 1.0):
        value = multiplier * magnitude
        if value <= limit or math.isclose(value, limit, rel_tol=1e-12):
            return value
    return magnitude * 0.5


def scale_segment_candidates(original: float, *, narrow: bool) -> list[float]:
    """Try decreasing standard segments while retaining at least ¼ of the width."""
    candidates = [original]
    if not narrow and math.isfinite(original) and original > 0:
        candidate = scale_segment_limit(original * .99)
        while candidate >= original * .25 and candidate > 0:
            candidates.append(candidate)
            candidate = scale_segment_limit(candidate * .99)
    return candidates


def _grid_intervals(map_item, extent, grid_config):
    from qgis.core import QgsCoordinateReferenceSystem

    grid_extent = extent
    try:
        map_crs = map_item.crs()
        if map_crs.isValid() and map_crs.authid() != "EPSG:4326":
            from qgis.core import QgsCoordinateTransform, QgsProject, QgsRectangle

            transform = QgsCoordinateTransform(
                map_crs,
                QgsCoordinateReferenceSystem("EPSG:4326"),
                QgsProject.instance(),
            )
            transformed = transform.transformBoundingBox(
                QgsRectangle(
                    float(extent[0]),
                    float(extent[1]),
                    float(extent[2]),
                    float(extent[3]),
                )
            )
            if not transformed.isNull():
                grid_extent = [
                    float(transformed.xMinimum()),
                    float(transformed.yMinimum()),
                    float(transformed.xMaximum()),
                    float(transformed.yMaximum()),
                ]
    except Exception:
        grid_extent = extent
    span_x = abs(float(grid_extent[2]) - float(grid_extent[0]))
    span_y = abs(float(grid_extent[3]) - float(grid_extent[1]))
    frame_w, frame_h = 100.0, 100.0
    try:
        sz = map_item.sizeWithUnits()
        if sz is not None and sz.width() > 0 and sz.height() > 0:
            frame_w, frame_h = float(sz.width()), float(sz.height())
    except Exception:
        pass
    raw_interval = grid_config.get("interval_deg")
    raw_x = grid_config.get("interval_x_deg")
    raw_y = grid_config.get("interval_y_deg")
    interval_x, interval_y = choose_grid_intervals(
        span_x,
        span_y,
        frame_w,
        frame_h,
        explicit_interval=None
        if raw_interval in (None, "auto")
        else float(raw_interval),
        explicit_x=None if raw_x in (None, "auto") else float(raw_x),
        explicit_y=None if raw_y in (None, "auto") else float(raw_y),
    )
    return grid_extent, interval_x, interval_y


def _grid_annotations(
    grid, preset, grid_config, grid_extent, interval_x, interval_y, panel_index
):
    from qgis.core import QgsLayoutItemMapGrid, QgsTextFormat

    span_x = abs(float(grid_extent[2]) - float(grid_extent[0]))
    grid.setAnnotationEnabled(bool(grid_config.get("annotations", True)))
    fmt_name = str(grid_config.get("annotation_format") or "degree_minute").lower()
    formats = {
        "degree_minute": QgsLayoutItemMapGrid.DegreeMinute,
        "degree_minute_second": QgsLayoutItemMapGrid.DegreeMinuteSecond,
        "decimal": QgsLayoutItemMapGrid.DecimalWithSuffix,
    }
    grid.setAnnotationFormat(
        formats.get(fmt_name, QgsLayoutItemMapGrid.DecimalWithSuffix)
    )
    custom_expression = str(grid_config.get("annotation_expression") or "").strip()
    unit = (
        1
        if custom_expression
        else {"degree_minute": 60, "degree_minute_second": 3600}.get(fmt_name, 1)
    )
    decimals = max(
        annotation_precision(interval_x * unit),
        annotation_precision(interval_y * unit),
    )
    if custom_expression:
        if decimals:
            custom_expression = custom_expression.replace(
                "format_number(@grid_number, 0)",
                f"format_number(@grid_number, {decimals})",
            ).replace(
                "format_number(abs(@grid_number), 0)",
                f"format_number(abs(@grid_number), {decimals})",
            )
        # In tight multi-column grids (< 8 mm gutter), suppress a right-corner
        # longitude label on non-final columns when ticks sit near both ends
        # of the extent so adjacent labels (e.g. 111.04°E | 111.00°E) never collide.
        if (
            panel_index is not None
            and preset.columns > 1
            and float(preset.map_gap_mm or 0.0) < 8.0
            and (panel_index % preset.columns) < (preset.columns - 1)
            and span_x > 0
            and interval_x > 0
        ):
            gx_min = min(float(grid_extent[0]), float(grid_extent[2]))
            gx_max = max(float(grid_extent[0]), float(grid_extent[2]))
            first_tick = math.ceil(gx_min / interval_x - 1e-9) * interval_x
            last_tick = math.floor(gx_max / interval_x + 1e-9) * interval_x
            edge_tol = span_x * 0.14
            if (first_tick - gx_min) <= edge_tol and (
                gx_max - last_tick
            ) <= edge_tol:
                cutoff = gx_max - edge_tol
                custom_expression = (
                        f"if(@grid_axis = 'x' and @grid_number >= "
                        f"{cutoff:.9f}, '', {custom_expression})"
                    )
        try:
            grid.setAnnotationFormat(QgsLayoutItemMapGrid.CustomFormat)
            grid.setAnnotationExpression(custom_expression)
        except Exception:
            pass
    grid.setAnnotationPrecision(decimals)
    # ISSUE-028: annotations only render when a text format is set.  Without
    # setAnnotationTextFormat() the grid frame and crosses appear but every
    # coordinate label silently disappears.
    annotation_format = QgsTextFormat.fromQFont(
        cjk_font(preset.font("grid_pt", 6.0))
    )
    annotation_format.setSize(preset.font("grid_pt", 6.0))
    try:
        grid.setAnnotationTextFormat(annotation_format)
    except Exception:
        grid.setAnnotationFont(cjk_font(preset.font("grid_pt", 6.0)))
    return fmt_name, decimals


def _grid_sides(grid, annotation_sides):
    from qgis.core import QgsLayoutItemMapGrid

    # ISSUE-026: adjacent comparison maps would print duplicate longitude
    # labels in the 4 mm gutter ("50\u00b060").  Presets therefore choose which
    # sides carry annotations; hidden sides are switched off explicitly.
    sides = {
        QgsLayoutItemMapGrid.Top: "top",
        QgsLayoutItemMapGrid.Bottom: "bottom",
        QgsLayoutItemMapGrid.Left: "left",
        QgsLayoutItemMapGrid.Right: "right",
    }
    enabled = [str(value).lower() for value in (annotation_sides or [])]
    for side, name in sides.items():
        if enabled and name not in enabled:
            grid.setAnnotationDisplay(QgsLayoutItemMapGrid.HideAll, side)
            continue
        grid.setAnnotationPosition(QgsLayoutItemMapGrid.OutsideMapFrame, side)
        # ISSUE-029: AllProperties is a data-defined property flag, not a
        # DisplayMode.  It silently maps to LatitudeOnly, which hides every
        # longitude label on the top/bottom edges.  ShowAll is required.
        grid.setAnnotationDisplay(QgsLayoutItemMapGrid.ShowAll, side)
        grid.setAnnotationDirection(
            QgsLayoutItemMapGrid.Vertical
            if name in ("left", "right")
            else QgsLayoutItemMapGrid.Horizontal,
            side,
        )


def _add_grid(
    map_item,
    preset: LayoutPreset,
    extent: Sequence[float],
    *,
    annotation_sides: Sequence[str] | None = None,
    panel_index: int | None = None,
) -> dict[str, Any]:
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsLayoutItemMapGrid,
    )

    grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
    try:
        grid = map_item.grid()
        if grid is None:
            return {"enabled": False, "reason": "no grid stack"}
        grid.setEnabled(bool(grid_config.get("visible", True)))
        if not grid_config.get("visible", True):
            return {"enabled": False}
        grid.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        grid_extent, interval_x, interval_y = _grid_intervals(
            map_item, extent, grid_config
        )
        grid.setIntervalX(interval_x)
        grid.setIntervalY(interval_y)
        try:
            grid.setCrossLength(float(grid_config.get("cross_length_mm", 1.6)))
        except Exception:
            pass
        style_name = str(grid_config.get("style") or "cross").lower()
        grid.setStyle(
            QgsLayoutItemMapGrid.Cross
            if style_name == "cross"
            else QgsLayoutItemMapGrid.Solid
        )
        frame_name = str(grid_config.get("frame") or "zebra").lower()
        frame = {
            "zebra": QgsLayoutItemMapGrid.Zebra,
            "line": QgsLayoutItemMapGrid.LineBorder,
            "none": QgsLayoutItemMapGrid.NoFrame,
        }.get(frame_name, QgsLayoutItemMapGrid.Zebra)
        frame_pen_mm = max(0.15, float(grid_config.get("frame_pen_mm", 0.20)))
        if frame_name == "interior_ticks":
            from qgis.core import QgsLayoutMeasurement

            grid.setStyle(QgsLayoutItemMapGrid.FrameAnnotationsOnly)
            frame = QgsLayoutItemMapGrid.InteriorTicks
            map_item.setFrameEnabled(True)
            map_item.setFrameStrokeWidth(QgsLayoutMeasurement(frame_pen_mm))
        grid.setFrameStyle(frame)
        try:
            grid.setFrameWidth(float(grid_config.get("frame_width_mm", 0.5)))
            grid.setFramePenSize(frame_pen_mm)
            if hasattr(grid, "setAnnotationFrameDistance"):
                grid.setAnnotationFrameDistance(
                    float(grid_config.get("annotation_distance_mm", 1.0))
                )
        except Exception:
            pass
        fmt_name, decimals = _grid_annotations(
            grid, preset, grid_config, grid_extent, interval_x, interval_y, panel_index
        )
        _grid_sides(grid, annotation_sides)
        return {
            "enabled": True,
            "annotation_precision": decimals,
            "interval_deg": interval_x,
            "interval_x_deg": interval_x,
            "interval_y_deg": interval_y,
            "style": style_name,
            "frame": frame_name,
            "annotation_format": fmt_name,
        }
    except Exception as exc:  # diagnose rather than fail the whole layout
        return {"enabled": False, "error": f"{type(exc).__name__}: {exc}"}


def _align_comparison_ticks(items, reports, *, vertical=False):
    """Project at the central meridian/parallel only for facing edges."""
    if len(items) < 2:
        return
    a = reports[0]
    step_key = "interval_x_deg" if vertical else "interval_y_deg"
    a_step = a["grid"].get(step_key, a["grid"].get("interval_deg"))
    if any(r["grid"].get("frame") != "interior_ticks" or a["extent"] != r["extent"]
           or items[0].crs() != item.crs()
           or any(a["rect_mm"][key] != r["rect_mm"][key]
                  for key in ("x_mm" if vertical else "y_mm", "height_mm", "width_mm"))
           or a_step != r["grid"].get(step_key, r["grid"].get("interval_deg"))
           for item, r in zip(items, reports)):
        return
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsProject,
        QgsLayoutItemMapGrid as Grid,
        QgsCsException,
    )

    crs = items[0].crs()
    if crs.isGeographic() or not crs.isValid():
        return
    geo = QgsCoordinateReferenceSystem("EPSG:4326")
    extent = items[0].extent()
    step = a_step
    if step <= 0:
        return
    try:
        to_geo = QgsCoordinateTransform(crs, geo, QgsProject.instance())
        to_map = QgsCoordinateTransform(geo, crs, QgsProject.instance())
        center = to_geo.transform(extent.center())
        reference = center.y() if vertical else center.x()
        bounds = to_geo.transformBoundingBox(extent)
        def limits(box):
            return (
                (box.xMinimum(), box.xMaximum())
                if vertical
                else (box.yMinimum(), box.yMaximum())
            )

        low, high = limits(bounds)
        start, end = math.ceil(low / step), math.floor(high / step)
        low, high = limits(extent)
        if end - start > 100:
            return
        ticks = []
        for n in range(start, end + 1):
            pos = (to_map.transform(n * step, reference).x() if vertical
                   else to_map.transform(reference, n * step).y())
            if low < pos < high:
                ticks.append((n * step, pos))
    except QgsCsException:
        return
    if not ticks:
        return
    # A separate native grid per parallel preserves non-uniform projected spacing
    # and keeps ticks attached to the map when a layout is moved in QGIS.
    for index, (item, report) in enumerate(zip(items, reports)):
        original = item.grid()
        sides = Grid.FrameSideFlags()
        after, before = (
            (Grid.FrameBottom, Grid.FrameTop)
            if vertical
            else (Grid.FrameRight, Grid.FrameLeft)
        )
        for side, inner in ((after, index < len(items) - 1), (before, index > 0)):
            if inner:
                original.setFrameSideFlag(side, False)
                sides |= side
        for degree, pos in ticks:
            grid = Grid(f"Shared {degree:g}° @ {reference:.5f}°", item)
            grid.setCrs(crs)
            grid.setEnabled(True)
            grid.setStyle(Grid.FrameAnnotationsOnly)
            grid.setFrameStyle(Grid.InteriorTicks)
            grid.setFrameSideFlags(sides)
            grid.setFrameWidth(original.frameWidth())
            grid.setFramePenSize(original.framePenSize())
            grid.setAnnotationEnabled(False)
            period = 2 * (high - low)
            grid.setIntervalX(period if vertical else 0)
            grid.setIntervalY(0 if vertical else period)
            if vertical:
                grid.setOffsetX(pos % period)
            else:
                grid.setOffsetY(pos % period)
            item.grids().addGrid(grid)
        degrees = [deg for deg, _ in ticks]
        if vertical:
            report["grid"].update(
                reference_latitude=reference, shared_longitudes=degrees
            )
        else:
            report["grid"].update(
                reference_longitude=reference, shared_latitudes=degrees
            )


def Qt_AlignHCenter() -> int:
    from qgis.PyQt.QtCore import Qt

    return int(Qt.AlignHCenter)


def _set_scale_spacing(bar, scale_height, label_gap, box_space):
    for setter, value in (
        ("setHeight", scale_height),
        ("setLabelBarSpace", label_gap),
        ("setBoxContentSpace", box_space),
    ):
        method = getattr(bar, setter, None)
        if method is None:
            continue
        try:
            method(float(value))
        except Exception:
            pass


def _style_scale_bar(bar, config):
    from .layout import _qcolor

    # A translucent white backing keeps the bar and its labels legible over
    # graticule crosses and dark rasters (ISSUE-023/038).  Alpha 210 is enough
    # for contrast without hiding map data.
    bar.setBackgroundEnabled(bool(config.get("background", True)))
    background = _qcolor(str(config.get("background_color") or "#ffffff"))
    try:
        background.setAlpha(int(config.get("background_alpha", 210)))
    except Exception:
        pass
    bar.setBackgroundColor(background)
    # ISSUE-023: the default "Single Box" style paints its bar with opaque black
    # fill boxes; set explicit white/dark colours for publication output.
    fill_color = _qcolor(str(config.get("fill_color") or "#ffffff"))
    line_color = _qcolor(str(config.get("line_color") or "#222222"))
    for setter, value in (
        ("setFillColor", fill_color),
        (
            "setFillColor2",
            _qcolor(config["alternate_fill_color"])
            if config.get("alternate_fill_color")
            else fill_color,
        ),
        ("setLineColor", line_color),
        ("setLineWidth", max(0.15, float(config.get("line_width_mm", 0.22)))),
        ("setTextColor", line_color),
    ):
        method = getattr(bar, setter, None)
        if method is None:
            continue
        try:
            method(value)
        except Exception:
            pass
    try:
        bar.setAlignment(Qt_AlignHCenter())
    except Exception:
        pass


def _configure_scale_segments(bar, config, rect, map_item, units, segments, narrow):
    from qgis.core import QgsUnitTypes

    # ISSUE-027: attemptResize() is ignored by QgsLayoutItemScaleBar because its
    # width is derived from segment count x segment size.  Resizing anyway
    # produced overlapping "0 250 500 km" labels.  Choose a nice round segment
    # size from the map scale instead and let the item auto-size.
    scale = 0.0
    try:
        scale = float(map_item.scale())
    except Exception:
        scale = 0.0
    target_width_mm = max(
        16.0, min(40.0, rect["width_mm"] * (0.30 if narrow else 0.28))
    )
    units_are_km = units == QgsUnitTypes.DistanceKilometers
    if scale > 0 and units_are_km and not config.get("units"):
        est_km = (target_width_mm * scale / 1000.0) / 1000.0
        if nice_interval(est_km, max(1, segments)) < 1.0:
            units = QgsUnitTypes.DistanceMeters
            units_are_km = False
            bar.setUnits(units)
    # ISSUE-030: applyDefaultSize() resets unitsPerSegment and the segment
    # count, so it must run *before* any explicit sizing, otherwise the labels
    # collapse to "0 100200 km".
    bar.applyDefaultSize(units)
    max_fraction = float(config.get("max_fraction") or (0.38 if narrow else 0.32))
    limit = 0.0
    if scale > 0:
        metres = target_width_mm * scale / 1000.0
        if units_are_km:
            value = nice_interval(metres / 1000.0, max(1, segments))
        else:
            value = nice_interval(metres, max(1, segments))
        try:
            limit = rect["width_mm"] * max_fraction * scale / 1000.0
            if units_are_km:
                limit /= 1000.0
            if value * segments > limit > 0:
                value = scale_segment_limit(limit / segments)
            bar.setUnitsPerSegment(float(value))
        except Exception:
            pass
    try:
        bar.setNumberOfSegments(segments)
        bar.setNumberOfSegmentsLeft(0)
    except Exception:
        pass
    try:
        bar.setMinimumBarWidth(8.0)
        bar.setMaximumBarWidth(60.0)
    except Exception:
        pass
    return target_width_mm, limit


def _fit_scale_bar(bar, config, rect, segments, target_width_mm, limit):
    from .layout import _size

    # ISSUE-044: QgsLayoutItemScaleBar keeps a fixed default box (e.g.
    # 35 x 13.8 mm) and paints its translucent background over the whole box,
    # even though the bar + labels only need ~25 x 6 mm.  Shrink the item to
    # its true minimum box so the white backing hugs the scale bar.
    try:
        minimum = bar.minimumSize()
        if minimum is not None and minimum.width() > 0 and minimum.height() > 0:
            bar.attemptResize(
                _size(float(minimum.width()), float(minimum.height()))
            )
    except Exception:
        pass
    actual = bar.sizeWithUnits()
    width = float(actual.width()) if actual is not None else target_width_mm
    height = (
        float(actual.height())
        if actual is not None
        else float(config.get("height_mm", 6.0))
    )
    if width <= 0 or width > rect["width_mm"] * 0.9:
        width = min(rect["width_mm"] * 0.5, 30.0)
    # If the chosen segments leave less than ~11 mm per label pair, fall back to
    # a single segment so "0 / total km" stays legible.
    if width / max(1, segments) < 11.0 and segments > 1:
        try:
            current_seg = float(bar.unitsPerSegment())
            bar.setNumberOfSegments(1)
            bar.setNumberOfSegmentsLeft(0)
            if current_seg > 0 and (limit <= 0 or current_seg * 2 <= limit * 1.05):
                bar.setUnitsPerSegment(scale_segment_limit(current_seg * 2))
            segments = 1
            actual = bar.sizeWithUnits()
            if actual is not None and actual.width() > 0:
                width = float(actual.width())
                height = float(actual.height())
        except Exception:
            pass
    try:
        minimum = bar.minimumSize()
        if minimum is not None and minimum.width() > 0 and minimum.height() > 0:
            bar.attemptResize(
                _size(float(minimum.width()), float(minimum.height()))
            )
            actual = bar.sizeWithUnits()
            if actual is not None:
                width = float(actual.width())
                height = float(actual.height())
    except Exception:
        pass
    return width, height, segments


def _add_scale_bar(
    layout, map_item, preset: LayoutPreset, rect: Mapping[str, float]
) -> dict[str, Any]:
    from qgis.core import QgsLayoutItemScaleBar, QgsUnitTypes
    from .layout import _point

    config = preset.scale_bar if isinstance(preset.scale_bar, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    bar = QgsLayoutItemScaleBar(layout)
    bar.setLinkedMap(map_item)
    bar.setCustomProperty("gismap/role", "scale")
    try:
        units = bar.guessUnits()
    except Exception:
        units = QgsUnitTypes.DistanceKilometers
    bar.setUnits(units)
    segments = max(1, min(int(config.get("segments", 2)), 5))
    bar.setNumberOfSegments(segments)
    bar.applyDefaultSize(units)
    bar.setStyle(str(config.get("style") or "Single Box"))
    bar.setFont(cjk_font(preset.font("scale_bar_pt", 7.0)))
    # ISSUE-044: compact, publication-grade scale bar.  The default bar is
    # ~3 mm tall with 3 mm label gap and 1 mm box padding; at 300 DPI its white
    # backing covered a quarter of a small comparison panel.  A shorter bar,
    # tight label gap and tight box padding keep the backing minimal.
    narrow = float(rect["width_mm"]) < 85.0
    scale_height = float(config.get("height_mm", 1.6 if narrow else 1.8))
    label_gap = float(config.get("label_bar_space_mm", 0.85 if narrow else 1.0))
    box_space = float(config.get("box_content_space_mm", 0.35 if narrow else 0.4))
    _set_scale_spacing(bar, scale_height, label_gap, box_space)
    _style_scale_bar(bar, config)
    target_width_mm, limit = _configure_scale_segments(
        bar, config, rect, map_item, units, segments, narrow
    )
    # Re-apply the compact geometry after applyDefaultSize(), which otherwise
    # restores the tall default bar/label spacing.
    _set_scale_spacing(bar, scale_height, label_gap, box_space)
    width, height, segments = _fit_scale_bar(
        bar, config, rect, segments, target_width_mm, limit
    )
    anchor = str(config.get("anchor") or "bottom-left").lower()
    margin = float(config.get("margin_mm", 2.0))
    # Keep the bar clear of the bottom graticule row / crossed ticks.
    default_clearance = min(3.0, max(1.5, float(rect["height_mm"]) * 0.06))
    bottom_clearance = float(config.get("bottom_clearance_mm", default_clearance))
    if anchor == "bottom-right":
        x = rect["x_mm"] + rect["width_mm"] - width - margin
        y = rect["y_mm"] + rect["height_mm"] - height - margin - bottom_clearance
    elif anchor == "top-right":
        x = rect["x_mm"] + rect["width_mm"] - width - margin
        y = rect["y_mm"] + margin
    elif anchor == "top-left":
        x = rect["x_mm"] + margin
        y = rect["y_mm"] + margin
    else:
        x = rect["x_mm"] + margin
        y = rect["y_mm"] + rect["height_mm"] - height - margin - bottom_clearance
    bar.attemptMove(_point(x, y))
    layout.addLayoutItem(bar)
    return {
        "visible": True,
        "anchor": anchor,
        "units": str(bar.unitLabel() or ""),
        "units_per_segment": float(bar.unitsPerSegment()),
        "_item": bar,
        "segments": segments,
        "x_mm": x,
        "y_mm": y,
        "width_mm": round(width, 2),
        "height_mm": round(height, 2),
    }


def _grid_annotation_sides(
    preset: LayoutPreset, index: int, map_count: int
) -> list[str]:
    grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
    configured = grid_config.get("annotation_sides")
    if preset.map.get("shared_extent"):
        row, col = divmod(index, preset.columns)
        return [
            name
            for name, outer in (
                ("top", row == 0),
                ("bottom", row == preset.rows - 1),
                ("left", col == 0),
                ("right", col == preset.columns - 1),
            )
            if outer
        ]
    if preset.map.get("automatic") and map_count == 2:
        if preset.rows == 2 and preset.columns == 1:
            return ["left", "right"] + (["top"] if index == 0 else ["bottom"])
        return ["top", "bottom"] + (
            ["left"] if index == 0 else ["right"] if index == map_count - 1 else []
        )
    if isinstance(configured, list) and configured:
        return [str(value) for value in configured]
    if map_count > 1:
        # Keep comparison grids readable: no duplicated left/right labels in
        # the narrow gutter between maps.
        return ["top", "bottom"]
    return ["top", "bottom", "left", "right"]
