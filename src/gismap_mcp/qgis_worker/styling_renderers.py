"""Vector symbols and raster renderer construction."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import PresetLibrary


def _apply_tiny_polygon_stroke(
    layer,
    symbol,
    tiny_cfg: Mapping[str, Any],
    *,
    base_stroke: str | None,
    base_stroke_width: float | None,
) -> None:
    """Apply scale-aware physical-mm stroke only to tiny polygons."""
    from qgis.core import QgsProperty, QgsSymbolLayer, QgsUnitTypes

    from .styling_validation import tiny_polygon_stroke_expressions

    if not symbol.symbolLayerCount():
        return
    symbol_layer = symbol.symbolLayer(0)
    setter = getattr(symbol_layer, "setStrokeWidthUnit", None)
    if callable(setter):
        setter(QgsUnitTypes.RenderMillimeters)

    eff_stroke = base_stroke
    if eff_stroke is None and hasattr(symbol_layer, "strokeColor"):
        sc = symbol_layer.strokeColor()
        eff_stroke = sc.name(sc.HexArgb) if sc.alpha() < 255 else sc.name()
    eff_width = base_stroke_width
    if eff_width is None and hasattr(symbol_layer, "strokeWidth"):
        eff_width = float(symbol_layer.strokeWidth())

    crs = layer.crs()
    is_geo = bool(crs.isValid() and crs.isGeographic())
    unit_scale = QgsUnitTypes.fromUnitToUnitFactor
    factor = 1.0 if is_geo else unit_scale(crs.mapUnits(), QgsUnitTypes.DistanceMeters)
    exprs = tiny_polygon_stroke_expressions(
        tiny_cfg, is_geographic=is_geo, unit_factor_to_meters=float(factor),
        base_stroke=eff_stroke, base_stroke_width=eff_width,
    )
    to_prop = QgsProperty.fromExpression
    symbol_layer.setDataDefinedProperty(
        QgsSymbolLayer.PropertyStrokeWidth, to_prop(exprs["width_expr"])
    )
    if exprs["color_expr"] is not None:
        symbol_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyStrokeColor, to_prop(exprs["color_expr"])
        )


def _symbol_for(
    layer,
    color: str,
    *,
    stroke: str | None = None,
    size: float | None = None,
    stroke_width: float | None = None,
    line_style: str | None = None,
    tiny_polygon_stroke: Mapping[str, Any] | None = None,
):
    from qgis.core import QgsSymbol

    from . import styling

    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
    if symbol is None:
        raise styling.StylingError(
            "Could not create a default symbol for this geometry type",
            code="SYMBOL_ERROR",
        )
    symbol.setColor(styling._qcolor(color))
    if size is not None:
        for setter in ("setWidth", "setSize"):
            method = getattr(symbol, setter, None)
            if method is None:
                continue
            try:
                method(float(size))
                break
            except Exception:
                continue
    if symbol.symbolLayerCount():
        symbol_layer = symbol.symbolLayer(0)
        resolved_stroke_width = float(stroke_width) if stroke_width is not None else 0.2
        for setter, value in (
            ("setStrokeColor", stroke or "#333333"),
            ("setStrokeWidth", resolved_stroke_width),
            ("setWidth", float(stroke_width) if stroke_width is not None else size),
        ):
            if value is None:
                continue
            method = getattr(symbol_layer, setter, None)
            if method is None:
                continue
            try:
                method(
                    styling._qcolor(value) if setter.endswith("Color") else float(value)
                )
            except Exception:
                pass
        if line_style is not None:
            styling._apply_line_style(symbol, line_style)
        if tiny_polygon_stroke and int(layer.geometryType()) == 2:
            _apply_tiny_polygon_stroke(
                layer,
                symbol,
                tiny_polygon_stroke,
                base_stroke=stroke,
                base_stroke_width=stroke_width,
            )
    elif line_style is not None:
        # Validate the name even for symbols with no configurable layers.
        styling._qt_pen_style(line_style)
    return symbol


def _apply_line_style(symbol, line_style: str) -> None:
    """Apply a Qt dash pattern to polygon outlines or line symbols."""

    from . import styling

    pen_style = styling._qt_pen_style(line_style)
    if pen_style is None:
        return
    for index in range(symbol.symbolLayerCount()):
        symbol_layer = symbol.symbolLayer(index)
        for setter_name in ("setStrokeStyle", "setPenStyle"):
            setter = getattr(symbol_layer, setter_name, None)
            if setter is None:
                continue
            try:
                setter(pen_style)
                break
            except Exception:
                continue


# normalize_paletted_classes lives in styling_breaks.py.


def _field_values(layer, field: str) -> list[float]:
    from . import styling
    from .styling_validation import _suggest

    index = layer.fields().indexOf(field)
    if index < 0:
        available = [f.name() for f in layer.fields()]
        suggestions = _suggest(field, available)
        hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
        raise styling.StylingError(
            f"Field '{field}' does not exist in layer '{layer.name()}'.{hint}",
            code="UNKNOWN_FIELD",
            details={
                "field": field,
                "available": available,
                "suggestions": suggestions,
            },
        )
    values = styling._finite(feature[index] for feature in layer.getFeatures())
    if not values:
        numeric_fields = [f.name() for f in layer.fields() if f.isNumeric()]
        raise styling.StylingError(
            f"Field '{field}' has no numeric values",
            code="EMPTY_CLASSIFICATION",
            details={"field": field, "numeric_fields": numeric_fields},
        )
    return values


def _gradient_ramp(colors: Sequence[str]):
    from qgis.core import QgsGradientColorRamp, QgsGradientStop

    from . import styling

    sampled = styling.interpolate_palette(colors, max(2, len(colors)))
    ramp = QgsGradientColorRamp(
        styling._qcolor(sampled[0]), styling._qcolor(sampled[-1])
    )
    if len(sampled) > 2:
        stops = [
            QgsGradientStop(index / (len(sampled) - 1), styling._qcolor(color))
            for index, color in enumerate(sampled[1:-1], start=1)
        ]
        ramp.setStops(stops)
    return ramp

# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------
def _apply_single(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsSingleSymbolRenderer

    from . import styling

    validation = styling.validate_style_spec(
        style, library=library, layer=layer, layer_type="vector"
    )
    color = style.get("color")
    if not color:
        palette = styling.resolve_palette(
            style.get("palette") or styling.DEFAULT_PALETTE, library
        )
        color = palette.colors[0]
    stroke_width = style.get("stroke_width", style.get("width"))
    symbol = styling._symbol_for(
        layer,
        str(color),
        stroke=style.get("stroke_color"),
        size=style.get("size"),
        stroke_width=stroke_width,
        line_style=style.get("line_style"),
        tiny_polygon_stroke=validation.tiny_polygon_stroke,
    )
    report: dict[str, Any] = {"renderer": "single", "color": str(color)}
    if validation.tiny_polygon_stroke is not None:
        report["tiny_polygon_stroke"] = dict(validation.tiny_polygon_stroke)
    if validation.warnings:
        report["warnings"] = list(validation.warnings)
    labels = style.get("labels")
    shape = style.get("marker_shape")
    if (
        shape is None
        and isinstance(labels, Mapping)
        and labels.get("role") == "peak"
        and int(layer.geometryType()) == 0
    ):
        shape = "triangle"
    if shape is not None:
        from qgis.core import QgsSimpleMarkerSymbolLayer

        names = {
            "triangle": QgsSimpleMarkerSymbolLayer.Triangle,
            "circle": QgsSimpleMarkerSymbolLayer.Circle,
            "square": QgsSimpleMarkerSymbolLayer.Square,
            "diamond": QgsSimpleMarkerSymbolLayer.Diamond,
        }
        if int(layer.geometryType()) != 0 or str(shape) not in names:
            raise styling.StylingError(
                "marker_shape needs points and triangle, circle, square or diamond",
                code="INVALID_PARAMETER",
            )
        symbol.symbolLayer(0).setShape(names[shape])
        report["marker_shape"] = shape
    if "casing_mm" in style:
        casing = style["casing_mm"]
        if (int(layer.geometryType()) != 1 or type(casing) not in (int, float)
                or not math.isfinite(casing) or casing <= 0):
            raise styling.StylingError(
                "casing_mm requires a positive line casing width",
                code="INVALID_PARAMETER",
            )
        inner = symbol.symbolLayer(0).clone()
        outer = symbol.symbolLayer(0)
        outer.setColor(styling._qcolor(style.get("casing_color", "#ffffff")))
        outer.setWidth(inner.width() + 2 * casing)
        symbol.appendSymbolLayer(inner)
        report["casing_mm"] = casing
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return report


def _apply_categorized(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRendererCategory

    from . import styling

    validation = styling.validate_style_spec(
        style, library=library, layer=layer, layer_type="vector"
    )
    field = str(style.get("field") or "").strip()
    if not field:
        raise styling.StylingError(
            "categorized styling requires a field", code="INVALID_PARAMETER"
        )
    index = layer.fields().indexOf(field)
    if index < 0:
        raise styling.StylingError(
            f"Field '{field}' does not exist in layer '{layer.name()}'",
            code="UNKNOWN_FIELD",
            details={"available": [f.name() for f in layer.fields()]},
        )
    explicit = style.get("categories")
    entries: list[tuple[str, str]] = []
    if isinstance(explicit, Mapping):
        entries = [(str(key), str(value)) for key, value in explicit.items()]
    elif isinstance(explicit, list):
        for item in explicit:
            if not isinstance(item, Mapping) or item.get("color") is None:
                continue
            entries.append((str(item.get("value")), str(item["color"])))
    else:
        values = sorted({str(v) for v in layer.uniqueValues(index) if v is not None})
        if not values:
            raise styling.StylingError(
                f"Field '{field}' has no distinct values",
                code="EMPTY_CLASSIFICATION",
                details={"field": field},
            )
        palette = styling.resolve_palette(
            style.get("palette") or styling.DEFAULT_PALETTE, library
        )
        entries = list(
            zip(values, styling.categorical_colors(palette.colors, len(values)))
        )
    stroke_width = style.get("stroke_width", style.get("width"))
    categories = []
    for value, color in entries:
        symbol = styling._symbol_for(
            layer,
            color,
            stroke=style.get("stroke_color"),
            size=style.get("size"),
            stroke_width=stroke_width,
            line_style=style.get("line_style"),
            tiny_polygon_stroke=validation.tiny_polygon_stroke,
        )
        categories.append(QgsRendererCategory(value, symbol, value))
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, categories))
    report: dict[str, Any] = {
        "renderer": "categorized",
        "field": field,
        "categories": [{"value": value, "color": color} for value, color in entries],
    }
    if validation.tiny_polygon_stroke is not None:
        report["tiny_polygon_stroke"] = dict(validation.tiny_polygon_stroke)
    if validation.warnings:
        report["warnings"] = list(validation.warnings)
    return report


def _build_graduated_ranges(
    layer,
    breaks: Sequence[float],
    colors: Sequence[str],
    labels: Sequence[str],
    style: Mapping[str, Any],
    tiny_polygon_stroke: Mapping[str, Any] | None,
) -> list[Any]:
    from qgis.core import QgsRendererRange

    from . import styling

    stroke_width = style.get("stroke_width", style.get("width"))
    ranges = []
    for index in range(len(breaks) - 1):
        symbol = styling._symbol_for(
            layer,
            colors[index],
            stroke=style.get("stroke_color"),
            size=style.get("size"),
            stroke_width=stroke_width,
            line_style=style.get("line_style"),
            tiny_polygon_stroke=tiny_polygon_stroke,
        )
        ranges.append(
            QgsRendererRange(
                float(breaks[index]), float(breaks[index + 1]), symbol, labels[index]
            )
        )
    return ranges


def _apply_graduated(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsGraduatedSymbolRenderer

    from . import styling

    field = str(style.get("field") or "").strip()
    if not field:
        raise styling.StylingError(
            "graduated styling requires a field", code="INVALID_PARAMETER"
        )
    values = styling._field_values(layer, field)
    validation = styling.validate_style_spec(
        style,
        library=library,
        layer=layer,
        layer_type="vector",
        data_range=(min(values), max(values)),
    )
    default_mode = "custom" if style.get("breaks") is not None else "jenks"
    mode = str(style.get("mode") or default_mode).strip().lower()
    classes = max(2, min(int(style.get("classes") or styling.DEFAULT_CLASSES), 32))
    breaks = styling.compute_breaks(values, mode, classes, breaks=style.get("breaks"))
    if (
        validation.semantics in ("diverging", "ratio")
        and validation.center is not None
        and mode not in ("custom", "manual")
    ):
        breaks = styling.centered_breaks(breaks, validation.center)
    pal_spec = style.get("palette")
    if pal_spec in (None, "auto"):
        pal_spec = (
            "crameri_vik"
            if validation.semantics in ("diverging", "ratio")
            else styling.DEFAULT_PALETTE
        )
    palette = styling.resolve_palette(pal_spec, library)
    space = str(style.get("color_space", "cielab")).lower()
    if validation.semantics in ("diverging", "ratio") and validation.center is not None:
        colors = styling.centered_palette_colors(
            palette, breaks, validation.center, space=space
        )
    else:
        colors = styling._ordered_colors(
            palette, max(1, len(breaks) - 1), space=space, discrete=True
        )
    labels = styling.break_labels(
        breaks,
        number_format=validation.number_format,
        precision=style.get("precision"),
    )
    ranges = _build_graduated_ranges(
        layer, breaks, colors, labels, style, validation.tiny_polygon_stroke
    )
    layer.setRenderer(QgsGraduatedSymbolRenderer(field, ranges))
    if validation.number_format != "default":
        layer.setCustomProperty("gismap/number_format", validation.number_format)
    if style.get("precision") is not None:
        layer.setCustomProperty("gismap/number_precision", str(style["precision"]))
    report: dict[str, Any] = {
        "renderer": "graduated",
        "field": field,
        "mode": mode,
        "classes": len(ranges),
        "breaks": [float(b) for b in breaks],
        "labels": labels,
        "palette": palette.name,
        "colors": list(colors),
        "colorblind_friendly": bool(palette.colorblind_friendly),
    }
    for key, val in (
        ("number_format",
         None if validation.number_format == "default" else validation.number_format),
        ("semantics", validation.semantics), ("center", validation.center),
        ("tiny_polygon_stroke", dict(validation.tiny_polygon_stroke or {}) or None),
        ("warnings", list(validation.warnings) or None),
    ):
        if val is not None:
            report[key] = val
    return report


def _apply_heatmap(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsHeatmapRenderer

    from . import styling

    if int(layer.geometryType()) != 0:
        raise styling.StylingError(
            "heatmap renderer requires a point layer",
            code="WRONG_LAYER_TYPE",
            details={"geometry_type": int(layer.geometryType())},
        )
    renderer = QgsHeatmapRenderer()
    palette = styling.resolve_palette(style.get("palette") or "inferno", library)
    space = str(style.get("color_space", "rgb")).lower()
    closed = (
        palette.kind.lower() in ("cyclic", "circular")
        and palette.colors[0] != palette.colors[-1]
    )
    segments = max(1, len(palette.colors) - 1 + int(closed))
    samples = segments * (1 if space == "rgb" else math.ceil(32 / segments)) + 1
    renderer.setColorRamp(
        styling._gradient_ramp(styling._ordered_colors(palette, samples, space))
    )
    if style.get("radius") is not None:
        renderer.setRadius(float(style["radius"]))
    if style.get("weight_field"):
        renderer.setWeightExpression(str(style["weight_field"]))
    try:
        from qgis.core import QgsUnitTypes

        mapping = {
            "millimeters": QgsUnitTypes.RenderMillimeters,
            "mm": QgsUnitTypes.RenderMillimeters,
            "pixels": QgsUnitTypes.RenderPixels,
            "map_units": QgsUnitTypes.RenderMapUnits,
            "points": QgsUnitTypes.RenderPoints,
        }
        unit = str(style.get("radius_unit") or "millimeters").lower()
        renderer.setRadiusUnit(mapping.get(unit, QgsUnitTypes.RenderMillimeters))
    except Exception:
        pass
    if style.get("max_value") is not None:
        try:
            renderer.setMaximumValue(float(style["max_value"]))
        except Exception:
            pass
    layer.setRenderer(renderer)
    return {
        "renderer": "heatmap",
        "palette": palette.name,
        "radius": float(renderer.radius()),
        "weight_field": style.get("weight_field"),
    }


def _pseudocolor_stops_and_colors(
    palette,
    classes: int,
    discrete: bool,
    stretch: str,
    gamma: float | None,
    minimum: float,
    maximum: float,
    space: str,
    center: float | None,
) -> tuple[list[float], list[str]]:
    from . import styling

    if (
        center is not None
        and minimum < center < maximum
        and not discrete
        and stretch != "log"
        and gamma is None
    ):
        low_frac = (center - minimum) / (maximum - minimum)
        low_steps = max(1, min(classes - 1, round(classes * low_frac)))
        high_steps = classes - low_steps
        k = max(8, classes)
        full = styling.interpolate_palette(palette.colors, 2 * k + 1, space=space)
        lower_ramp = full[: k + 1]
        upper_ramp = full[k:]
        low_vals = [
            minimum + (center - minimum) * i / low_steps for i in range(low_steps)
        ] + [float(center)]
        high_vals = [
            center + (maximum - center) * i / high_steps
            for i in range(1, high_steps + 1)
        ]
        high_vals[-1] = float(maximum)
        low_colors = styling.interpolate_palette(lower_ramp, low_steps + 1, space=space)
        high_colors = styling.interpolate_palette(
            upper_ramp, high_steps + 1, space=space
        )[1:]
        return [*low_vals, *high_vals], [*low_colors, *high_colors]

    step = (maximum - minimum) / classes
    vals: list[float] = []
    count = classes if discrete else classes + 1
    for index in range(count):
        val = minimum + step * (index + int(discrete))
        if stretch == "log" and 0 < index < classes:
            val = math.exp(
                math.log(minimum)
                + (math.log(maximum) - math.log(minimum)) * index / classes
            )
        if gamma is not None:
            val = minimum + (maximum - minimum) * (index / classes) ** (1 / gamma)
        if index == count - 1:
            val = maximum
        vals.append(float(val))

    if center is not None and discrete:
        colors = styling.centered_palette_colors(
            palette, [float(minimum), *vals], center, space=space
        )
    elif center is not None and (maximum <= center or minimum >= center):
        k = max(8, classes)
        full = styling.interpolate_palette(palette.colors, 2 * k + 1, space=space)
        ramp = full[: k + 1] if maximum <= center else full[k:]
        colors = styling.interpolate_palette(ramp, count, space=space)
    else:
        colors = styling._ordered_colors(palette, count, space, discrete=discrete)
    return vals, colors


def _build_pseudocolor_items(
    vals: Sequence[float],
    colors: Sequence[str],
    formatted_texts: Sequence[str],
    custom_labels: Any,
) -> list[Any]:
    from qgis.core import QgsColorRampShader

    from . import styling

    items = []
    for index, (val, color, text) in enumerate(zip(vals, colors, formatted_texts)):
        if isinstance(custom_labels, Mapping):
            text = str(custom_labels.get(str(index), custom_labels.get(index, text)))
        elif (
            isinstance(custom_labels, Sequence)
            and not isinstance(custom_labels, (str, bytes))
            and index < len(custom_labels)
        ):
            text = str(custom_labels[index])
        items.append(
            QgsColorRampShader.ColorRampItem(val, styling._qcolor(color), text)
        )
    return items


def _apply_raster_pseudocolor(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import (
        QgsColorRampShader,
        QgsRasterShader,
        QgsSingleBandPseudoColorRenderer,
    )

    from . import styling

    band, stretch, minimum, maximum = _pseudocolor_range(layer, style)
    validation = styling.validate_style_spec(
        style,
        library=library,
        layer=layer,
        layer_type="raster",
        data_range=(minimum, maximum),
    )
    pal_spec = style.get("palette")
    if pal_spec in (None, "auto"):
        pal_spec = (
            "crameri_vik"
            if validation.semantics in ("diverging", "ratio")
            else "terrain_dem"
        )
    palette = styling.resolve_palette(pal_spec, library)
    classes = max(2, min(int(style.get("classes") or 10), 32))
    discrete = bool(style.get("discrete", False))
    gamma = style.get("gamma")
    space = str(style.get("color_space", "cielab")).lower()
    vals, colors = _pseudocolor_stops_and_colors(
        palette, classes, discrete, stretch, gamma, minimum, maximum, space,
        validation.center if validation.semantics in ("diverging", "ratio") else None,
    )
    formatted_texts = styling.format_numbers(
        vals,
        number_format=validation.number_format,
        precision=style.get("precision"),
        log_fallback=(stretch == "log"),
    )
    shader = QgsColorRampShader(float(minimum), float(maximum))
    shader.setColorRampType(
        QgsColorRampShader.Discrete if discrete else QgsColorRampShader.Interpolated
    )
    items = _build_pseudocolor_items(vals, colors, formatted_texts, style.get("labels"))
    shader.setColorRampItemList(items)
    extend, orientation = _configure_colorbar(
        style, stretch, discrete, items, shader, colors
    )
    if (
        orientation is None
        and not discrete
        and validation.number_format == "zh"
        and len(items) >= 2
        and hasattr(shader, "legendSettings")
        and hasattr(shader, "setLegendSettings")
    ):
        sh_settings = shader.legendSettings()
        if sh_settings is not None:
            sh_settings.setMinimumLabel(items[0].label)
            sh_settings.setMaximumLabel(items[-1].label)
            shader.setLegendSettings(sh_settings)
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(shader)
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), band, raster_shader
    )
    renderer.setClassificationMin(minimum)
    renderer.setClassificationMax(maximum)
    layer.setRenderer(renderer)
    if validation.number_format != "default":
        layer.setCustomProperty("gismap/number_format", validation.number_format)
    if style.get("precision") is not None:
        layer.setCustomProperty("gismap/number_precision", str(style["precision"]))
    report: dict[str, Any] = {
        "renderer": "singleband_pseudocolor", "band": band,
        "minimum": minimum, "maximum": maximum, "stretch": stretch,
        "gamma": gamma, "color_space": space, "colorbar": orientation,
        "extend": extend, "palette": palette.name,
        "classes": classes, "discrete": discrete,
    }
    for key, val in (
        ("number_format",
         None if validation.number_format == "default" else validation.number_format),
        ("semantics", validation.semantics), ("center", validation.center),
        ("warnings", list(validation.warnings) or None),
    ):
        if val is not None:
            report[key] = val
    return report


def _apply_raster_paletted(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsPalettedRasterRenderer

    from . import styling

    band = int(style.get("band") or 1)
    if band < 1 or band > layer.bandCount():
        raise styling.StylingError(
            f"Band {band} is out of range (layer has {layer.bandCount()} bands)",
            code="INVALID_BAND",
        )
    palette = styling.resolve_palette(style.get("palette") or "okabe_ito", library)
    normalized = styling.normalize_paletted_classes(
        style.get("classes"), palette.colors
    )
    qgs_classes = [
        QgsPalettedRasterRenderer.Class(
            entry["value"], styling._qcolor(entry["color"]), entry["label"]
        )
        for entry in normalized
    ]
    renderer = QgsPalettedRasterRenderer(layer.dataProvider(), band, qgs_classes)
    layer.setRenderer(renderer)
    return {
        "renderer": "paletted",
        "band": band,
        "palette": palette.name,
        "classes": normalized,
    }


def _apply_multiband_rgb(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Map three ordered bands to RGB, including non-byte satellite imagery."""
    from qgis.core import QgsContrastEnhancement, QgsMultiBandColorRenderer

    from . import styling

    bands = style.get("bands", [1, 2, 3])
    if (
        not isinstance(bands, (tuple, list))
        or len(bands) != 3
        or any(type(i) is not int or not 1 <= i <= layer.bandCount() for i in bands)
    ):
        raise styling.StylingError(
            "bands must contain three valid 1-based indices", code="INVALID_BAND"
        )
    stretch = style.get("stretch", "minmax")
    if stretch not in ("none", "minmax", "percentile"):
        raise styling.StylingError(
            "stretch must be none, minmax or percentile", code="INVALID_PARAMETER"
        )
    provider = layer.dataProvider()
    renderer = QgsMultiBandColorRenderer(provider, *bands)
    ranges = []
    for channel, band in zip(("Red", "Green", "Blue"), bands):
        if stretch == "none":
            continue
        if stretch == "percentile":
            low, high = provider.cumulativeCut(band, 0.02, 0.98)
        else:
            stats = provider.bandStatistics(band)
            low, high = stats.minimumValue, stats.maximumValue
        if not (math.isfinite(low) and math.isfinite(high) and low <= high):
            raise styling.StylingError(
                "RGB band has invalid statistics", code="RASTER_STATISTICS_ERROR"
            )
        ranges.append([low, high])
        if low == high:
            continue
        enhancement = QgsContrastEnhancement(provider.dataType(band))
        enhancement.setMinimumValue(low)
        enhancement.setMaximumValue(high)
        enhancement.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum)
        getattr(renderer, f"set{channel}ContrastEnhancement")(enhancement)
    layer.setRenderer(renderer)
    return {
        "renderer": "multiband_rgb",
        "bands": list(bands),
        "stretch": stretch,
        "ranges": ranges,
    }


def _apply_bivariate(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """A 3×3 polygon key with independent boundaries on the two variables."""
    from qgis.core import QgsExpression, QgsFillSymbol, QgsRuleBasedRenderer

    from . import styling

    fields = style.get("fields")
    if (int(layer.geometryType()) != 2 or not isinstance(fields, (list, tuple))
            or len(fields) != 2 or fields[0] == fields[1]
            or any(not isinstance(name, str) or layer.fields().indexFromName(name) < 0
                   or not layer.fields().field(name).isNumeric() for name in fields)):
        raise styling.StylingError(
            "bivariate requires two numeric polygon fields", code="INVALID_PARAMETER"
        )
    matrix = style.get("colors", [
        ["#E8E8E8", "#ACD6CF", "#5AC8B7"],
        ["#D4B3D4", "#A0A4C1", "#5698B9"],
        ["#BC80BD", "#856DB0", "#3B4994"],
    ])
    if (
        not isinstance(matrix, (list, tuple))
        or len(matrix) != 3
        or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in matrix)
    ):
        raise styling.StylingError(
            "colors must be a 3×3 matrix", code="INVALID_PARAMETER"
        )
    from .bivariate_spec import format_cut_pair, save_bivariate_spec

    axes = []
    cuts = {}
    for key, name in zip(("x_cuts", "y_cuts"), fields):
        pair = style.get(key)
        if pair is None:
            pair = styling.quantile_breaks(styling._field_values(layer, name), 3)[1:-1]
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(type(v) in (int, float) and math.isfinite(v) for v in pair)
                or not pair[0] < pair[1]):
            raise styling.StylingError(
                f"Provide two increasing numeric {key} for {name}",
                code="INVALID_BREAKS",
            )
        cuts[key] = list(pair)
        a, b = pair
        col = QgsExpression.quotedColumnRef(name)
        sa, sb = format_cut_pair(float(a), float(b))
        axes.append([
            (f"{col} <= {a}", f"{name} ≤ {sa}"),
            (f"{col} > {a} AND {col} <= {b}", f"{sa} < {name} ≤ {sb}"),
            (f"{col} > {b}", f"{name} > {sb}"),
        ])
    root = QgsRuleBasedRenderer.Rule(None)
    for row, (y_predicate, y_label) in enumerate(axes[1]):
        for col, (x_predicate, x_label) in enumerate(axes[0]):
            color = styling._qcolor(str(matrix[row][col]))
            symbol = QgsFillSymbol.createSimple(
                {"color": color.name(), "outline_style": "no"}
            )
            symbol.setColor(color)
            rule = QgsRuleBasedRenderer.Rule(symbol)
            rule.setFilterExpression(f"({x_predicate}) AND ({y_predicate})")
            rule.setLabel(f"{x_label}, {y_label}")
            root.appendChild(rule)
    layer.setRenderer(QgsRuleBasedRenderer(root))
    save_bivariate_spec(layer, fields, cuts)
    return {"renderer": "bivariate", "fields": list(fields), "colors": matrix, **cuts}


def _apply_significance(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay an editable pattern on polygons passing a supplied p-value test."""
    from qgis.core import QgsExpression, QgsFillSymbol, QgsRuleBasedRenderer

    from . import styling

    field = str(style.get("field") or "")
    if (int(layer.geometryType()) != 2 or layer.fields().indexFromName(field) < 0
            or not layer.fields().field(field).isNumeric()):
        raise styling.StylingError(
            "significance requires a polygon layer and p-value field",
            code="INVALID_PARAMETER",
        )
    threshold = style.get("threshold", 0.05)
    if type(threshold) not in (float, int) or not 0 < threshold <= 1:
        raise styling.StylingError(
            "threshold must be in (0, 1]", code="INVALID_PARAMETER"
        )
    patterns = {"hatch": "b_diagonal", "cross": "diagonal_x", "dots": "dense7"}
    pattern = str(style.get("pattern", "hatch"))
    if pattern not in patterns:
        raise styling.StylingError(
            "pattern must be hatch, cross or dots", code="INVALID_PARAMETER"
        )
    color = styling._qcolor(str(style.get("color", "#333333")))
    symbol = QgsFillSymbol.createSimple({
        "color": color.name(), "style": patterns[pattern], "outline_style": "no",
    })
    symbol.setColor(color)
    column = QgsExpression.quotedColumnRef(field)
    expression = f"{column} >= 0 AND {column} < {threshold}"
    root = QgsRuleBasedRenderer.Rule(None)
    rule = QgsRuleBasedRenderer.Rule(symbol)
    rule.setFilterExpression(expression)
    rule.setLabel(str(style.get("label") or f"p < {threshold}"))
    root.appendChild(rule)
    layer.setRenderer(QgsRuleBasedRenderer(root))
    return {
        "renderer": "significance",
        "field": field,
        "threshold": threshold,
        "pattern": pattern,
    }


def _pseudocolor_range(layer, style):
    from . import styling

    band = int(style.get("band") or 1)
    if band < 1 or band > layer.bandCount():
        raise styling.StylingError(
            f"Band {band} is out of range (layer has {layer.bandCount()} bands)",
            code="INVALID_BAND",
        )
    provider = layer.dataProvider()
    stretch = str(style.get("stretch") or "minmax").strip().lower()
    minimum: float | None = None
    maximum: float | None = None
    if style.get("min_value") is not None and style.get("max_value") is not None:
        minimum = float(style["min_value"])
        maximum = float(style["max_value"])
    elif stretch in {"quantile", "cumulative_cut", "percentile"}:
        try:
            minimum, maximum = provider.cumulativeCut(
                band,
                float(style.get("lower_percentile", 0.02)),
                float(style.get("upper_percentile", 0.98)),
            )
        except Exception:
            minimum = maximum = None
    if minimum is None or maximum is None or not (
        math.isfinite(minimum) and math.isfinite(maximum)
    ):
        stats = provider.bandStatistics(band)
        minimum, maximum = float(stats.minimumValue), float(stats.maximumValue)
    if not (math.isfinite(minimum) and math.isfinite(maximum)):
        raise styling.StylingError(
            "Raster band has no usable min/max statistics",
            code="RASTER_STATISTICS_ERROR",
            details={"band": band},
        )
    if minimum > maximum or (stretch == "log" and not 0 < minimum < maximum):
        raise styling.StylingError(
            "Require min_value < max_value and a positive minimum for log stretch",
            code="INVALID_PARAMETER",
        )
    if minimum == maximum:
        # A constant raster produces a degenerate shader (GDAL error 5); widen
        # the range slightly so QGIS still renders a valid uniform image.
        minimum -= 0.5
        maximum += 0.5
    return band, stretch, minimum, maximum


def _configure_colorbar(style, stretch, discrete, items, shader, colors):
    from . import styling

    extend = style.get("extend", "neither")
    if extend not in ("neither", "min", "max", "both"):
        raise styling.StylingError(
            "extend must be neither, min, max or both", code="INVALID_PARAMETER"
        )
    orientation = style.get("colorbar")
    if orientation is None and (extend != "neither" or stretch == "log"):
        orientation = "vertical"
    if orientation is not None:
        if discrete or orientation not in ("horizontal", "vertical"):
            raise styling.StylingError(
                "colorbar requires horizontal or vertical and a continuous ramp",
                code="INVALID_PARAMETER",
            )
        from qgis.core import QgsColorRampLegendNodeSettings
        from qgis.PyQt.QtCore import Qt

        settings = QgsColorRampLegendNodeSettings()
        settings.setUseContinuousLegend(True)
        settings.setOrientation(
            Qt.Horizontal if orientation == "horizontal" else Qt.Vertical
        )
        settings.setDirection(QgsColorRampLegendNodeSettings.MinimumToMaximum)
        low_arrow, high_arrow = (
            ("← ", " →") if orientation == "horizontal" else ("↓ ", " ↑")
        )
        low = (low_arrow if extend in ("min", "both") else "") + items[0].label
        high = items[-1].label + (high_arrow if extend in ("max", "both") else "")
        settings.setMinimumLabel(low)
        settings.setMaximumLabel(high)
        settings.setSuffix(str(style.get("unit_suffix", "")))
        shader.setLegendSettings(settings)
        # The log legend axis represents equal ratios. Its source ramp is
        # uniformly sampled even though the raster shader uses geometric stops.
        shader.setSourceColorRamp(
            styling._gradient_ramp(colors)
            if stretch == "log"
            else shader.createColorRamp()
        )
    return extend, orientation
