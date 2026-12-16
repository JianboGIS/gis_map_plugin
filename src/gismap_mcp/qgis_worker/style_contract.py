"""Validation shared by style_layer and layout renderers."""

import difflib
import math
from .styling_breaks import StylingError

_KEYS = set(
    """
renderer type labels opacity blend_mode band bands breaks casing_color
casing_mm categories classes color color_space colorbar colors discrete
extend field fields gamma label line_style lower_percentile marker_shape
max_value min_value mode palette pattern radius radius_unit size stretch
stroke_color stroke_width threshold unit_suffix upper_percentile
weight_field width x_cuts y_cuts metric legend_format palette_kind
matrix_legend tiny_feature_mm tiny_outline_mm
""".split()
)


def fail(key, expected):
    raise StylingError(
        f"style.{key}: {expected}",
        code="INVALID_PARAMETER",
        details={"path": "style." + key, "suggestion": expected},
    )


def validate(style, library, renderer):
    from .styling import resolve_palette

    for key in style:
        if key not in _KEYS:
            near = difflib.get_close_matches(str(key), sorted(_KEYS), n=1)
            fail(
                str(key),
                "try " + near[0] if near else "supported: " + ", ".join(sorted(_KEYS)),
            )
    if "tiny_outline_mm" in style or "tiny_feature_mm" in style:
        if renderer not in (
            "single",
            "single_symbol",
            "graduated",
            "graduation",
            "categorized",
            "category",
        ):
            fail(
                "tiny_feature_mm",
                "choose a single, graduated or categorized polygon style",
            )
    if "matrix_legend" in style and renderer != "bivariate":
        fail("matrix_legend", "use renderer=bivariate")
    if "legend_format" in style:
        if (
            renderer not in ("graduated", "graduation")
            or style["legend_format"] != "zh"
        ):
            fail("legend_format", "use zh with graduated")
    if "palette_kind" in style:
        if renderer not in (
            "graduated",
            "graduation",
            "pseudocolor",
            "singleband_pseudocolor",
        ):
            fail("palette_kind", "choose graduated or pseudocolor")
        if style["palette_kind"] != "diverging":
            fail("palette_kind", "use diverging or omit")
        if (
            not style.get("palette")
            or resolve_palette(style["palette"], library).kind != "diverging"
        ):
            fail("palette", "choose a diverging palette such as crameri_vik")
    if "breaks" in style and renderer in ("graduated", "graduation"):
        values = style["breaks"]
        if str(style.get("mode", "")).lower() not in ("custom", "manual"):
            fail("breaks", "set mode=custom to specify breaks")
        if (
            not isinstance(values, (tuple, list))
            or len(values) < 2
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
            or any(x >= y for x, y in zip(values, values[1:]))
        ):
            raise StylingError(
                "style.breaks must increase strictly",
                code="INVALID_BREAKS",
                details={"path": "style.breaks", "suggestion": [0, 1, 2]},
            )
    for key in ("tiny_feature_mm", "tiny_outline_mm"):
        if key in style:
            val = style[key]
            if (
                type(val) not in (int, float)
                or not math.isfinite(val)
                or not 0 < val <= 2
            ):
                fail(key, "use a positive size up to 2 mm")


def tiny_style(layer, style, renderer):
    """Only opt-in, projected metre polygons. The rule re-evaluates at print scale."""
    if "tiny_outline_mm" not in style and "tiny_feature_mm" not in style:
        return
    from qgis.core import QgsProperty, QgsSymbolLayer, QgsUnitTypes, QgsRenderContext

    if (
        int(layer.geometryType()) != 2
        or layer.crs().mapUnits() != QgsUnitTypes.DistanceMeters
        or renderer
        not in (
            "single",
            "single_symbol",
            "graduated",
            "graduation",
            "categorized",
            "category",
        )
    ):
        fail(
            "tiny_feature_mm",
            "use metre-based polygon single, graduated or categorized",
        )
    threshold = style.get("tiny_feature_mm", 0.10)
    layer.setCustomProperty("gismap/tiny_mm", threshold)
    if "tiny_outline_mm" not in style:
        return
    width = style["tiny_outline_mm"]
    cond = (
        "max(bounds_width($geometry),bounds_height($geometry))*1000 "
        f"< {threshold}*@map_scale"
    )
    for symbol in layer.renderer().symbols(QgsRenderContext()):
        fill = symbol.symbolLayer(0)
        fill.setDataDefinedProperty(
            QgsSymbolLayer.PropertyStrokeWidth,
            QgsProperty.fromExpression(
                f"if({cond},max({width},@symbol_original_value),@symbol_original_value)"
            ),
        )
        fill.setDataDefinedProperty(
            QgsSymbolLayer.PropertyStrokeStyle,
            QgsProperty.fromExpression(f"if({cond},'solid',@symbol_original_value)"),
        )


def tiny_report(item):
    result = []
    for layer in item.layers():
        mm = layer.customProperty("gismap/tiny_mm", None)
        if mm is None:
            continue
        threshold = float(mm) * item.scale() / 1000
        small = []
        count = 0
        for feature in layer.getFeatures():
            if not feature.hasGeometry():
                continue
            box = feature.geometry().boundingBox()
            if max(box.width(), box.height()) < threshold:
                count += 1
                if len(small) < 20:
                    small.append(feature.id())
        if count:
            result.append(
                dict(
                    layer=layer.name(),
                    count=count,
                    example_ids=small,
                    threshold_mm=mm,
                    warning="Small polygons at print scale",
                )
            )
    return result
