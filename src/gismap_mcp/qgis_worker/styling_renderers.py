"""Vector symbols and raster renderer construction."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import PresetLibrary


def _symbol_for(
    layer,
    color: str,
    *,
    stroke: str | None = None,
    size: float | None = None,
    stroke_width: float | None = None,
    line_style: str | None = None,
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

    index = layer.fields().indexOf(field)
    if index < 0:
        raise styling.StylingError(
            f"Field '{field}' does not exist in layer '{layer.name()}'",
            code="UNKNOWN_FIELD",
            details={
                "path": "style.field",
                "available": [f.name() for f in layer.fields()],
            },
        )
    values = styling._finite(feature[index] for feature in layer.getFeatures())
    if not values:
        raise styling.StylingError(
            f"Field '{field}' has no numeric values",
            code="EMPTY_CLASSIFICATION",
            details={"field": field},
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
    )
    report = {"renderer": "single", "color": str(color)}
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
        )
        categories.append(QgsRendererCategory(value, symbol, value))
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, categories))
    return {
        "renderer": "categorized",
        "field": field,
        "categories": [{"value": value, "color": color} for value, color in entries],
    }


def _apply_graduated(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsGraduatedSymbolRenderer, QgsRendererRange

    from . import styling

    field = str(style.get("field") or "").strip()
    if not field:
        raise styling.StylingError(
            "graduated styling requires a field", code="INVALID_PARAMETER"
        )
    values = styling._field_values(layer, field)
    mode = str(style.get("mode") or "jenks").strip().lower()
    classes = max(2, min(int(style.get("classes") or styling.DEFAULT_CLASSES), 32))
    breaks = styling.compute_breaks(values, mode, classes, breaks=style.get("breaks"))
    palette = styling.resolve_palette(
        style.get("palette") or styling.DEFAULT_PALETTE, library
    )
    colors = styling._ordered_colors(
        palette,
        max(1, len(breaks) - 1),
        space=str(style.get("color_space", "cielab")).lower(),
        discrete=True,
    )
    labels = styling.break_labels(breaks)
    if style.get("legend_format") == "zh":
        from .styling_breaks import chinese_labels

        labels = chinese_labels(breaks, str(style.get("unit_suffix", "")))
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
        )
        ranges.append(
            QgsRendererRange(
                float(breaks[index]), float(breaks[index + 1]), symbol, labels[index]
            )
        )
    renderer = QgsGraduatedSymbolRenderer(field, ranges)
    layer.setRenderer(renderer)
    return {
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


def _apply_heatmap(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsHeatmapRenderer

    from . import styling

    if int(layer.geometryType()) != 0:
        raise styling.StylingError(
            "heatmap renderer requires a point layer",
            code="WRONG_LAYER_TYPE",
            details={
                "path": "style.renderer",
                "geometry_type": int(layer.geometryType()),
                "suggestion": "Use heatmap with point features only.",
            },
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
    palette = styling.resolve_palette(style.get("palette") or "terrain_dem", library)
    classes = max(2, min(int(style.get("classes") or 10), 32))
    discrete = bool(style.get("discrete", False))
    gamma = style.get("gamma")
    if stretch == "log" and (discrete or gamma is not None):
        raise styling.StylingError(
            "Log stretch requires a continuous ramp without gamma",
            code="INVALID_PARAMETER",
        )
    if gamma is not None and (
        discrete
        or isinstance(gamma, bool)
        or not isinstance(gamma, (int, float))
        or not math.isfinite(gamma)
        or not 0.1 <= gamma <= 10
    ):
        raise styling.StylingError(
            "gamma requires a continuous ramp and a number from 0.1 to 10",
            code="INVALID_PARAMETER",
        )
    space = str(style.get("color_space", "cielab")).lower()
    # QGIS discrete items are upper bounds. Continuous items include both
    # endpoints, so N intervals need N+1 distinct samples.
    colors = styling._ordered_colors(
        palette, classes if discrete else classes + 1, space, discrete=discrete
    )
    shader = QgsColorRampShader(float(minimum), float(maximum))
    shader.setColorRampType(
        QgsColorRampShader.Discrete if discrete else QgsColorRampShader.Interpolated
    )
    step = (maximum - minimum) / classes
    custom_labels = style.get("labels")
    items = []
    for index, color in enumerate(colors):
        val = minimum + step * (index + int(discrete))
        if stretch == "log" and 0 < index < classes:
            val = math.exp(
                math.log(minimum)
                + (math.log(maximum) - math.log(minimum)) * index / classes
            )
        if gamma is not None:
            # Invert the display transfer function to locate stops in source units.
            val = minimum + (maximum - minimum) * (index / classes) ** (1 / gamma)
        if index == len(colors) - 1:
            val = maximum
        text = f"{val:.6g}" if stretch == "log" else styling.format_number(val)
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
    shader.setColorRampItemList(items)
    extend, orientation = _configure_colorbar(
        style, stretch, discrete, items, shader, colors
    )
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(shader)
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), band, raster_shader
    )
    renderer.setClassificationMin(minimum)
    renderer.setClassificationMax(maximum)
    layer.setRenderer(renderer)
    return {
        "renderer": "singleband_pseudocolor",
        "band": band,
        "minimum": minimum,
        "maximum": maximum,
        "stretch": stretch,
        "gamma": gamma,
        "color_space": space,
        "colorbar": orientation,
        "extend": extend,
        "palette": palette.name,
        "classes": classes,
        "discrete": discrete,
    }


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
            "bivariate requires two numeric polygon fields", code="INVALID_PARAMETER",
            details={"path":"style.fields","suggestion":"Choose two polygon metrics."},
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
        axes.append([
            (f"{col} <= {a}", f"{name} ≤ {a:g}"),
            (f"{col} > {a} AND {col} <= {b}", f"{a:g} < {name} ≤ {b:g}"),
            (f"{col} > {b}", f"{name} > {b:g}"),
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
    result = {"renderer": "bivariate", "fields": list(fields), "colors": matrix, **cuts}
    legend = style.get("matrix_legend", False)
    if legend is not False:
        import json
        from .style_contract import fail

        cfg = {} if legend is True else legend
        keys = {"x_label", "y_label", "x_unit", "y_unit", "missing"}
        if (
            not isinstance(cfg, Mapping)
            or set(cfg) - keys
            or any(not isinstance(val, str) or not val.strip() for val in cfg.values())
        ):
            fail(
                "matrix_legend", "use true or text options: " + ", ".join(sorted(keys))
            )
        layer.setCustomProperty("gismap/matrix", json.dumps({**result, **cfg}))
    return result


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
