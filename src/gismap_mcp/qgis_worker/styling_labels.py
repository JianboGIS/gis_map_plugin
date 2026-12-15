"""Geographic label selection, placement and text settings."""

from __future__ import annotations

import math
from typing import Any, Mapping


def _geographic_labels(layer, labels):
    from . import styling

    role = labels["role"]
    if not isinstance(role, str) or role not in styling._GEOGRAPHIC_LABELS:
        raise styling.StylingError(
            "Unknown geographic label role", code="INVALID_PARAMETER"
        )
    placement = {0: "around_point", 1: "curved", 2: "horizontal"}.get(
        int(layer.geometryType())
    )
    resolved = {"placement": placement, **styling._GEOGRAPHIC_LABELS[role], **labels}
    if not resolved.get("field") and not resolved.get("expression"):
        fields = {name.casefold(): name for name in layer.fields().names()}
        for candidate in (
            "name:zh",
            "name_zh",
            "中文名",
            "名称",
            "地名",
            "name",
            role + "_name",
        ):
            if candidate in fields:
                resolved["field"] = fields[candidate]
                break
        else:
            raise styling.StylingError(
                "Specify a label field for this layer", code="UNKNOWN_FIELD"
            )
    return resolved


def _ranked_label_ids(layer, labels, field):
    from qgis.core import NULL, QgsFeatureRequest

    from . import styling

    limit = labels["limit"]
    if type(limit) is not int or limit < 1 or not field or labels.get("expression"):
        raise styling.StylingError(
            "A positive label limit requires a name field", code="INVALID_PARAMETER"
        )
    rank = labels.get("rank_field")
    if rank and (not isinstance(rank, str) or layer.fields().indexOf(rank) < 0):
        raise styling.StylingError(f"Unknown rank field: {rank}", code="UNKNOWN_FIELD")
    request = QgsFeatureRequest()
    if labels.get("filter"):
        request.setFilterExpression(str(labels["filter"]))
    group = labels.get("group_field")
    if group is not None and (
        not isinstance(group, str) or layer.fields().indexOf(group) < 0
    ):
        raise styling.StylingError(
            f"Unknown group field: {group}", code="UNKNOWN_FIELD"
        )
    best = {}
    for feature in layer.getFeatures(request):
        if not feature.hasGeometry() or feature[field] == NULL:
            continue
        name = str(feature[field]).strip()
        if not name:
            continue
        if rank:
            try:
                score = float(feature[rank])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(score):
                continue
        else:
            geometry = feature.geometry()
            score = (
                geometry.area() if int(layer.geometryType()) == 2 else geometry.length()
            )
        key = (-score, feature.id())
        identity = (str(feature[group]) if group else "", name)
        if identity not in best or key < best[identity]:
            best[identity] = key
    # Each parent receives its first choice before a second is considered.
    counts = {}
    candidates = []
    for (parent, _), key in sorted(best.items(), key=lambda pair: pair[1]):
        position = counts.get(parent, 0)
        candidates.append((position, key))
        counts[parent] = position + 1
    return [fid for _, (_, fid) in sorted(candidates)[:limit]]


def _spread_point_order(layer):
    """Prefer the side away from the nearest city, with alternatives for PAL."""
    from qgis.core import QgsFeatureRequest, QgsSpatialIndex

    request = QgsFeatureRequest().setNoAttributes()
    index = QgsSpatialIndex(layer.getFeatures(request))
    points = {
        f.id(): f.geometry().centroid().asPoint()
        for f in layer.getFeatures(request)
        if f.hasGeometry() and not f.geometry().isEmpty()
    }
    orders = {}
    for fid, point in points.items():
        other = next(
            (
                points[i]
                for i in index.nearestNeighbor(point, 2)
                if i != fid and i in points
            ),
            None,
        )
        if other is None:
            continue
        dx, dy = point.x() - other.x(), point.y() - other.y()
        if abs(dx) >= abs(dy):
            order = "L,TL,BL,T,B,TR,BR,R" if dx < 0 else "R,TR,BR,T,B,TL,BL,L"
        else:
            order = "TR,TL,T,R,L,BR,BL,B" if dy >= 0 else "BR,BL,B,R,L,TR,TL,T"
        orders.setdefault(order, []).append(str(fid))
    if not orders:
        return None
    cases = " ".join(
        f"WHEN $id IN ({','.join(ids)}) THEN '{order}'" for order, ids in orders.items()
    )
    return f"CASE {cases} ELSE 'TR,TL,BR,BL,R,L' END"


def apply_labeling(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Enable labels with CJK fallback, halo, filters and placement control."""

    from qgis.core import (
        QgsPalLayerSettings,
        QgsUnitTypes,
        QgsVectorLayerSimpleLabeling,
    )

    from . import styling

    labels, spread, field, expression = _label_source(layer, style)
    settings = QgsPalLayerSettings()
    if labels.get("role"):
        settings.displayAll = False
        settings.minFeatureSize = float(labels.get("min_feature_mm", 0))
        if int(layer.geometryType()) == 0:
            settings.dist = float(labels.get("distance_mm", 1.2))
            settings.distUnits = QgsUnitTypes.RenderMillimeters
    if labels.get("group_field") is not None and labels.get("limit") is None:
        raise styling.StylingError(
            "group_field requires a label limit", code="INVALID_PARAMETER"
        )
    line_options = _line_placement(layer, labels, settings)
    if expression:
        settings.fieldName = str(expression)
        settings.isExpression = True
    else:
        if layer.fields().indexOf(field) < 0:
            raise styling.StylingError(
                f"Label field '{field}' does not exist",
                code="UNKNOWN_FIELD",
                details={"available": [f.name() for f in layer.fields()]},
            )
        settings.fieldName = field
        settings.isExpression = False
    font, size, italic, halo_enabled, halo_alpha_value, letter_spacing = _label_format(
        labels, style, settings
    )

    placement_requested, filter_text, priority = _label_placement(
        layer, labels, settings, field, spread
    )

    min_scale, max_scale, is_obstacle, obstacle_factor = _label_visibility(
        labels, settings
    )
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)

    report: dict[str, Any] = {
        "enabled": True,
        "field": field or None,
        "expression": str(expression) if expression else None,
        "font_family": font.family(),
        "font_size_pt": size,
        "bold": bool(labels.get("bold", False)),
        "italic": italic,
        "halo": halo_enabled,
        "placement": placement_requested,
        "is_obstacle": is_obstacle,
        "obstacle_factor": obstacle_factor,
        "scale_visibility": bool(min_scale is not None or max_scale is not None),
    }
    if halo_alpha_value is not None:
        report["halo_alpha"] = halo_alpha_value
    if letter_spacing is not None:
        report["letter_spacing"] = letter_spacing
    if labels.get("role"):
        report["role"] = labels["role"]
        report["min_feature_mm"] = settings.minFeatureSize
    if labels.get("group_field"):
        report["group_field"] = labels["group_field"]
    if spread:
        report["spread_points"] = True
    report.update(line_options)
    if filter_text is not None:
        report["filter"] = filter_text
    if priority is not None:
        report["priority"] = priority
    if min_scale is not None:
        report["min_scale"] = min_scale
    if max_scale is not None:
        report["max_scale"] = max_scale
    report["options"] = {
        key: report[key]
        for key in (
            "italic",
            "letter_spacing",
            "filter",
            "priority",
            "min_scale",
            "max_scale",
            "halo_alpha",
            "is_obstacle",
            "obstacle_factor",
        )
        if key in report
    }
    return report


def _line_placement(layer, labels, settings):
    from qgis.core import QgsPalLayerSettings, QgsUnitTypes

    from . import styling

    configure_line = (
        labels.get("role") in ("river", "tributary")
        or "line_side" in labels
        or "repeat_mm" in labels
    )
    if configure_line:
        from qgis.core import Qgis

        if int(layer.geometryType()) != 1:
            raise styling.StylingError(
                "River and line label settings require line geometry",
                code="INVALID_PARAMETER",
            )
        line = settings.lineSettings()
        line.setMergeLines(bool(labels.get("merge_lines", True)))
        side = labels.get("line_side", "on")
        flags = {
            "on": QgsPalLayerSettings.OnLine,
            "above": QgsPalLayerSettings.AboveLine,
            "below": QgsPalLayerSettings.BelowLine,
            "either": QgsPalLayerSettings.AboveLine | QgsPalLayerSettings.BelowLine,
        }
        if str(side) not in flags:
            raise styling.StylingError(
                "line_side must be on, above, below or either", code="INVALID_PARAMETER"
            )
        line.setPlacementFlags(Qgis.LabelLinePlacementFlags(flags[side]))
        settings.setLineSettings(line)
        distance = labels.get("distance_mm", 0 if side == "on" else .65)
        repeat = labels.get("repeat_mm", 0)
        if any(
            type(v) not in (int, float) or not math.isfinite(v) or v < 0
            for v in (distance, repeat)
        ):
            raise styling.StylingError(
                "Line distances must be non-negative millimeters",
                code="INVALID_PARAMETER",
            )
        settings.dist = distance
        settings.distUnits = QgsUnitTypes.RenderMillimeters
        settings.repeatDistance = repeat
        settings.repeatDistanceUnit = QgsUnitTypes.RenderMillimeters
        return dict(line_side=side, distance_mm=distance, repeat_mm=repeat)
    return {}


def _label_format(labels, style, settings):
    from qgis.core import QgsTextBufferSettings, QgsTextFormat, QgsUnitTypes

    from . import styling

    size = float(labels.get("font_size") or style.get("font_size") or 8.0)
    italic = bool(labels.get("italic", False))
    font = styling.cjk_font(
        size, bold=bool(labels.get("bold", False)), family=labels.get("font_family")
    )
    if italic:
        try:
            font.setItalic(True)
        except Exception:
            pass
    text_format = QgsTextFormat.fromQFont(font)
    text_format.setSize(size)
    text_format.setSizeUnit(QgsUnitTypes.RenderPoints)
    text_format.setColor(styling._qcolor(labels.get("color") or "#1a1a1a"))

    letter_spacing: float | None = None
    if labels.get("letter_spacing") is not None:
        try:
            letter_spacing = float(labels["letter_spacing"])
        except (TypeError, ValueError) as exc:
            raise styling.StylingError(
                f"letter_spacing must be a number: {labels['letter_spacing']!r}",
                code="INVALID_PARAMETER",
            ) from exc
        if not math.isfinite(letter_spacing):
            raise styling.StylingError(
                "letter_spacing must be finite", code="INVALID_PARAMETER"
            )
        spacing_setter = getattr(text_format, "setFontLetterSpacing", None)
        applied = False
        if callable(spacing_setter):
            try:
                spacing_setter(letter_spacing)
                applied = True
            except Exception:
                applied = False
        if not applied:
            try:
                from qgis.PyQt.QtGui import QFont

                font.setLetterSpacing(QFont.AbsoluteSpacing, letter_spacing)
                font_setter = getattr(text_format, "setFont", None)
                if callable(font_setter):
                    font_setter(font)
            except Exception:
                pass

    halo_enabled = bool(labels.get("halo", True))
    halo_alpha_value: int | None = None
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(halo_enabled)
    buffer.setSize(float(labels.get("halo_size") or 0.8))
    buffer_color = styling._qcolor(labels.get("halo_color") or "#ffffff")
    if labels.get("halo_alpha") is not None:
        halo_alpha_value = styling._normalize_halo_alpha(labels["halo_alpha"])
        try:
            buffer_color.setAlpha(halo_alpha_value)
        except Exception:
            pass
    buffer.setColor(buffer_color)
    text_format.setBuffer(buffer)
    settings.setFormat(text_format)
    return font, size, italic, halo_enabled, halo_alpha_value, letter_spacing


def _label_placement(layer, labels, settings, field, spread):
    from qgis.core import QgsPalLayerSettings, QgsProperty

    from . import styling

    placement_requested = (
        str(labels.get("placement") or "around_point").strip().lower()
    )
    placement_name = styling._LABEL_PLACEMENT.get(
        placement_requested.replace("-", "_").replace(" ", "_")
    )
    if placement_name and hasattr(QgsPalLayerSettings, placement_name):
        settings.placement = getattr(QgsPalLayerSettings, placement_name)

    def _set_data_defined(enum_name: str, prop) -> bool:
        enum_value = getattr(QgsPalLayerSettings, enum_name, None)
        if enum_value is None:
            return False
        try:
            properties = settings.dataDefinedProperties()
            if properties is None:
                return False
            properties.setProperty(enum_value, prop)
        except Exception:
            return False
        return True

    if spread:
        order = styling._spread_point_order(layer)
        if order and not _set_data_defined(
            "PredefinedPositionOrder", QgsProperty.fromExpression(order)
        ):
            raise styling.StylingError(
                "Cannot apply point position priorities", code="UNSUPPORTED_FEATURE"
            )

    filter_text: str | None = None
    if labels.get("limit") is not None:
        ids = styling._ranked_label_ids(layer, labels, field)
        filter_text = "$id IN (" + ",".join(map(str, ids)) + ")" if ids else "FALSE"
    elif labels.get("filter") not in (None, ""):
        filter_text = str(labels.get("filter"))
    if filter_text:
        if not _set_data_defined("Show", QgsProperty.fromExpression(filter_text)):
            raise styling.StylingError(
                "This QGIS build does not support label filter expressions",
                code="UNSUPPORTED_FEATURE",
                details={"filter": filter_text},
            )

    priority: float | None = None
    if labels.get("priority") is not None:
        try:
            priority = float(labels["priority"])
        except (TypeError, ValueError) as exc:
            raise styling.StylingError(
                f"priority must be a number: {labels['priority']!r}",
                code="INVALID_PARAMETER",
            ) from exc
        if not math.isfinite(priority) or not 0.0 <= priority <= 10.0:
            raise styling.StylingError(
                "priority must be between 0 and 10",
                code="INVALID_PARAMETER",
                details={"value": labels["priority"]},
            )
        settings.priority = int(priority)
        _set_data_defined("Priority", QgsProperty.fromValue(priority))
    return placement_requested, filter_text, priority


def _label_visibility(labels, settings):
    from . import styling

    def _scale_denominator(name: str) -> float | None:
        raw = labels.get(name)
        if raw is None or raw == "":
            return None
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise styling.StylingError(
                f"{name} must be a number: {raw!r}", code="INVALID_PARAMETER"
            ) from exc
        if not math.isfinite(number) or number <= 0.0:
            raise styling.StylingError(
                f"{name} must be a positive scale denominator",
                code="INVALID_PARAMETER",
                details={"value": raw},
            )
        return number

    min_scale = _scale_denominator("min_scale")
    max_scale = _scale_denominator("max_scale")
    if min_scale is not None or max_scale is not None:
        settings.scaleVisibility = True
        if min_scale is not None:
            settings.minimumScale = min_scale
        if max_scale is not None:
            settings.maximumScale = max_scale

    obstacle_factor = 0.2
    if labels.get("obstacle_factor") is not None:
        try:
            obstacle_factor = float(labels["obstacle_factor"])
        except (TypeError, ValueError) as exc:
            raise styling.StylingError(
                f"obstacle_factor must be a number: {labels['obstacle_factor']!r}",
                code="INVALID_PARAMETER",
            ) from exc
    is_obstacle = bool(labels.get("is_obstacle", False))
    try:
        obstacle = settings.obstacleSettings()
        obstacle.setFactor(obstacle_factor)
        obstacle.setIsObstacle(is_obstacle)
        obstacle_setter = getattr(settings, "setObstacleSettings", None)
        if callable(obstacle_setter):
            obstacle_setter(obstacle)
    except Exception:
        pass

    return min_scale, max_scale, is_obstacle, obstacle_factor


def _label_source(layer, style):
    from . import styling

    if not style.get("renderer") and not style.get("type"):
        styling.validate_style_spec(style, layer=layer, layer_type="vector")
    labels = style.get("labels")
    if not isinstance(labels, Mapping):
        labels = {}
    if labels.get("role"):
        labels = styling._geographic_labels(layer, labels)
    spread = labels.get("spread_points", False)
    if spread:
        if int(layer.geometryType()) != 0:
            raise styling.StylingError(
                "spread_points requires point geometry", code="INVALID_PARAMETER"
            )
        labels = {**labels, "placement": "ordered_points"}
    field = str(labels.get("field") or style.get("label_field") or "").strip()
    expression = labels.get("expression")
    if not field and not expression:
        raise styling.StylingError(
            "labels require a field or expression", code="INVALID_PARAMETER"
        )
    return labels, spread, field, expression
