"""Parse analysis requests and validate goal-specific settings."""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker.analysis_parameters import (
    _BAND_RE,
    _BARE_NUMBER_RE,
    _DISTANCE_RE,
    _END_CAPS,
    _JOIN_STYLES,
    _JOIN_TYPES,
    _OPERATIONS,
    _PREDICATES,
    _RESAMPLING,
    _STAT_ALIASES,
    _STAT_ORDER,
    _UNSUPPORTED_DISTANCE_RE,
    MAX_BUFFER_METERS,
    MAX_INPUTS,
    SUPPORTED_GOALS,
    AnalysisPlanError,
    _as_bool,
    _as_int,
    _merge_settings,
    _same_value,
)


def _has(text: str, words: Sequence[str]) -> bool:
    for word in words:
        if word.isascii():
            pattern = r"(?<![a-z0-9_])" + re.escape(word) + r"(?![a-z0-9_])"
            if re.search(pattern, text):
                return True
        elif word in text:
            return True
    return False


def _goal_kind_from_text(text: str) -> str | None:
    lowered = text.lower()

    buffer_intent = _has(
        lowered,
        ("缓冲", "缓冲区", "buffer", "buffering", "proximity", "邻近", "周边", "外扩"),
    )
    clip_intent = _has(lowered, ("裁剪", "裁切", "clip", "cutout", "cut out"))
    overlay_intent = _has(
        lowered,
        (
            "叠加",
            "相交",
            "交集",
            "intersection",
            "intersect",
            "intersects",
            "union",
            "合并",
            "联合",
            "difference",
            "差集",
            "擦除",
            "erase",
        ),
    )
    zonal_intent = _has(
        lowered,
        (
            "分区统计",
            "区域统计",
            "分区",
            "zonal",
            "zonalstatistics",
            "统计",
            "均值",
            "平均值",
            "mean",
        ),
    )
    join_intent = _has(
        lowered,
        (
            "空间连接",
            "空间关联",
            "spatial join",
            "join attributes",
            "属性连接",
            "属性关联",
        ),
    )
    reproject_intent = _has(
        lowered, ("重投影", "投影变换", "换投影", "reproject", "reprojection")
    )

    if zonal_intent and (buffer_intent or clip_intent or overlay_intent or join_intent):
        raise AnalysisPlanError(
            "The request mixes zonal statistics with another operation; "
            "split it into separate calls or use a structured goal",
            code="AMBIGUOUS_GOAL",
            details={"supported_goals": list(SUPPORTED_GOALS)},
        )
    if join_intent and (buffer_intent or clip_intent or overlay_intent or zonal_intent):
        raise AnalysisPlanError(
            "The request mixes a spatial join with another operation; split it into "
            "separate calls or use a structured goal",
            code="AMBIGUOUS_GOAL",
            details={"supported_goals": list(SUPPORTED_GOALS)},
        )
    if buffer_intent and (clip_intent or overlay_intent):
        return "proximity_overlay" if overlay_intent else "proximity_clip"
    if overlay_intent:
        return "overlay"
    if zonal_intent:
        return "zonal_statistics"
    if join_intent:
        return "spatial_join"
    if buffer_intent:
        return "buffer"
    if clip_intent:
        return "clip"
    if reproject_intent:
        return "reproject"
    return None


def _canonical_goal_kind(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "zonal": "zonal_statistics",
        "zone_statistics": "zonal_statistics",
        "zonalstats": "zonal_statistics",
        "statistics": "zonal_statistics",
        "buffer_clip": "proximity_clip",
        "buffered_clip": "proximity_clip",
        "clip_buffer": "proximity_clip",
        "buffer_overlay": "proximity_overlay",
        "buffered_overlay": "proximity_overlay",
        "overlay_buffer": "proximity_overlay",
        "join": "spatial_join",
        "spatialjoin": "spatial_join",
        "reprojection": "reproject",
    }
    text = aliases.get(text, text)
    if text not in SUPPORTED_GOALS:
        raise AnalysisPlanError(
            f"Unsupported analysis goal {raw!r}",
            code="UNSUPPORTED_GOAL",
            details={"goal": raw, "supported": list(SUPPORTED_GOALS)},
        )
    return text


def _parse_distance(text: str) -> tuple[float | None, str | None, list[str]]:
    """Return (metres, unit, warnings) parsed from intent text."""

    warnings: list[str] = []
    matches = list(_DISTANCE_RE.finditer(text))
    if not matches:
        return None, None, warnings
    values: list[tuple[float, str]] = []
    for match in matches:
        value = float(match.group(1))
        unit = match.group(2).lower()
        if unit in {
            "公里",
            "千米",
            "km",
            "kilometer",
            "kilometers",
            "kilometre",
            "kilometres",
        }:
            values.append((value * 1000.0, "km"))
        else:
            values.append((value, "m"))
    distinct = {round(value, 6) for value, _ in values}
    if len(distinct) > 1:
        raise AnalysisPlanError(
            "The request names more than one buffer distance; state a single distance",
            code="AMBIGUOUS_DISTANCE",
            details={"distances_m": sorted(distinct)},
        )
    metres, unit = values[0]
    return metres, unit, warnings


def _parse_statistics(text: str) -> list[str] | None:
    lowered = text.lower()
    found: set[str] = set()
    for alias, canonical in _STAT_ALIASES.items():
        if alias.isascii():
            pattern = r"(?<![a-z0-9_])" + re.escape(alias) + r"(?![a-z0-9_])"
            if re.search(pattern, lowered):
                found.add(canonical)
        elif alias in lowered:
            found.add(canonical)
    if not found:
        return None
    return [name for name in _STAT_ORDER if name in found]


def _parse_band(text: str) -> int | None:
    match = _BAND_RE.search(text)
    if not match:
        return None
    for group in match.groups():
        if group:
            return int(group)
    return None


def _parse_operation(text: str) -> str | None:
    lowered = text.lower()
    if _has(lowered, ("difference", "差集", "擦除", "erase")):
        return "difference"
    if _has(lowered, ("union", "合并", "联合")):
        return "union"
    if _has(lowered, ("dissolve", "融合", "合并同类")):
        return "dissolve"
    if _has(lowered, ("intersection", "intersect", "相交", "交集")):
        return "intersection"
    return None


def _normalise_statistics(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [
            item.strip() for item in raw.replace(";", ",").split(",") if item.strip()
        ]
    elif isinstance(raw, (list, tuple)):
        items = [str(item).strip() for item in raw if str(item).strip()]
    else:
        raise AnalysisPlanError(
            "statistics must be a list or comma-separated string",
            code="INVALID_PARAMETER",
            details={"field": "statistics", "value": raw},
        )
    canonical: set[str] = set()
    for item in items:
        key = item.lower()
        if key not in _STAT_ALIASES:
            raise AnalysisPlanError(
                f"Unsupported zonal statistic {item!r}",
                code="INVALID_PARAMETER",
                details={
                    "field": "statistics",
                    "value": item,
                    "supported": _STAT_ORDER,
                },
            )
        canonical.add(_STAT_ALIASES[key])
    if not canonical:
        raise AnalysisPlanError(
            "statistics must not be empty",
            code="INVALID_PARAMETER",
            details={"field": "statistics"},
        )
    return [name for name in _STAT_ORDER if name in canonical]


def _normalise_string_list(raw: Any, field: str) -> list[str]:
    if isinstance(raw, str):
        items = [
            item.strip() for item in raw.replace(";", ",").split(",") if item.strip()
        ]
    elif isinstance(raw, (list, tuple)):
        items = [str(item).strip() for item in raw if str(item).strip()]
    else:
        raise AnalysisPlanError(
            f"{field} must be a list or comma-separated string",
            code="INVALID_PARAMETER",
            details={"field": field, "value": raw},
        )
    if not items:
        raise AnalysisPlanError(
            f"{field} must not be empty",
            code="INVALID_PARAMETER",
            details={"field": field},
        )
    return items


_COMMON_SETTINGS = {"crs", "zone_width", "easting_convention", "style", "upstream"}
_ALLOWED_SETTINGS_BY_GOAL = {
    "buffer": _COMMON_SETTINGS
    | {
        "distance_m",
        "distance_km",
        "segments",
        "dissolve",
        "end_cap_style",
        "join_style",
        "fix_geometries",
        "auto_fix_geometries",
        "feature_index",
    },
    "clip": _COMMON_SETTINGS
    | {"fix_geometries", "auto_fix_geometries", "feature_index", "mask_index"},
    "proximity_clip": _COMMON_SETTINGS
    | {
        "distance_m",
        "distance_km",
        "segments",
        "dissolve",
        "end_cap_style",
        "join_style",
        "fix_geometries",
        "auto_fix_geometries",
        "feature_index",
        "mask_index",
    },
    "overlay": _COMMON_SETTINGS
    | {
        "operation",
        "dissolve_fields",
        "fix_geometries",
        "auto_fix_geometries",
        "feature_index",
        "overlay_index",
    },
    "proximity_overlay": _COMMON_SETTINGS
    | {
        "distance_m",
        "distance_km",
        "segments",
        "dissolve",
        "end_cap_style",
        "join_style",
        "fix_geometries",
        "auto_fix_geometries",
        "feature_index",
        "overlay_index",
        "operation",
        "dissolve_fields",
    },
    "zonal_statistics": _COMMON_SETTINGS
    | {
        "statistics",
        "band",
        "column_prefix",
        "polygon_index",
        "raster_index",
        "resampling",
    },
    "spatial_join": _COMMON_SETTINGS
    | {
        "predicate",
        "join_type",
        "prefix",
        "fields_to_copy",
        "discard_nonmatching",
        "target_index",
        "join_index",
    },
    "reproject": _COMMON_SETTINGS | {"resampling", "feature_index"},
}


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise AnalysisPlanError(
            f"{field} must be a number",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value},
        )
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AnalysisPlanError(
            f"{field} must be a number",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value},
        ) from exc
    if not math.isfinite(number):
        raise AnalysisPlanError(
            f"{field} must be a finite number",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value},
        )
    return number


def _normalise_settings(
    settings: Mapping[str, Any], *, text: str, kind: str
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Validate explicit settings, filling documented defaults with notes."""

    warnings: list[str] = []
    assumptions: list[str] = []
    resolved: dict[str, Any] = {}

    allowed = _ALLOWED_SETTINGS_BY_GOAL[kind]
    inapplicable = sorted(str(key) for key in settings if str(key) not in allowed)
    if inapplicable:
        raise AnalysisPlanError(
            f"Option(s) {inapplicable} do not apply to the {kind} goal",
            code="OPTION_NOT_APPLICABLE",
            details={
                "goal_kind": kind,
                "options": inapplicable,
                "supported": sorted(allowed),
            },
        )
    if (
        settings.get("fix_geometries") is not None
        and settings.get("auto_fix_geometries") is not None
    ):
        if not _same_value(settings["fix_geometries"], settings["auto_fix_geometries"]):
            raise AnalysisPlanError(
                "fix_geometries and auto_fix_geometries disagree",
                code="CONFLICTING_SETTINGS",
                details={
                    "fix_geometries": settings["fix_geometries"],
                    "auto_fix_geometries": settings["auto_fix_geometries"],
                },
            )

    _resolve_distance(settings, text, warnings, resolved, kind)

    _resolve_statistics(settings, text, warnings, kind, assumptions, resolved)

    _resolve_operation(settings, text, warnings, kind, assumptions, resolved)

    _resolve_geometry(settings, resolved, kind, assumptions)

    _resolve_projection_and_styles(settings, resolved)

    _resolve_join_and_fields(settings, resolved, kind)

    # Role indexes -------------------------------------------------------------
    for key in (
        "feature_index",
        "mask_index",
        "raster_index",
        "polygon_index",
        "overlay_index",
        "target_index",
        "join_index",
    ):
        if settings.get(key) is not None:
            resolved[key] = _as_int(
                settings[key], key, minimum=0, maximum=MAX_INPUTS - 1
            )

    resolved["crs"] = settings.get("crs")
    resolved["_setting_sources"] = _setting_sources(settings, resolved, text, kind)
    _resolve_style_and_upstream(settings, resolved)
    return resolved, warnings, assumptions


def _setting_sources(
    settings: Mapping[str, Any],
    resolved: Mapping[str, Any],
    text: str,
    kind: str,
) -> dict[str, str]:
    sources: dict[str, str] = {
        "crs": (
            "user_declared"
            if settings.get("crs") is not None
            else "rule_recommended"
        )
    }
    if "distance_m" in resolved:
        sources["distance_m"] = "user_declared"
    if "resampling" in resolved:
        sources["resampling"] = (
            "user_declared"
            if settings.get("resampling") is not None
            else "rule_recommended"
        )
    if "fix_geometries" in resolved:
        has_explicit_fix = (
            settings.get("fix_geometries") is not None
            or settings.get("auto_fix_geometries") is not None
        )
        sources["fix_geometries"] = (
            "user_declared" if has_explicit_fix else "rule_recommended"
        )
    if "statistics" in resolved:
        has_stats = settings.get("statistics") is not None or bool(
            text and _parse_statistics(text)
        )
        sources["statistics"] = "user_declared" if has_stats else "rule_recommended"
    if "band" in resolved:
        has_band = settings.get("band") is not None or (
            text and _parse_band(text) is not None
        )
        sources["band"] = "user_declared" if has_band else "rule_recommended"
    if settings.get("style") is not None:
        sources["style"] = "user_declared"
    if settings.get("upstream") is not None:
        sources["upstream"] = "user_declared"
    return sources


def _resolve_style_and_upstream(
    settings: Mapping[str, Any], resolved: dict[str, Any]
) -> None:
    if settings.get("style") is not None:
        style = settings["style"]
        if not isinstance(style, Mapping):
            raise AnalysisPlanError(
                "style must be a JSON object",
                code="INVALID_PARAMETER",
                details={"field": "style"},
            )
        resolved["style"] = dict(style)
    if settings.get("upstream") is not None:
        upstream = settings["upstream"]
        if isinstance(upstream, Mapping):
            resolved["upstream"] = dict(upstream)
        elif (
            isinstance(upstream, Sequence)
            and not isinstance(upstream, (str, bytes))
            and all(isinstance(item, Mapping) for item in upstream)
        ):
            resolved["upstream"] = [dict(item) for item in upstream]
        else:
            raise AnalysisPlanError(
                "upstream must be a JSON object or list of objects",
                code="INVALID_PARAMETER",
                details={"field": "upstream"},
            )


def _normalise_intent(
    request: Any, goal: Any, options: Mapping[str, Any]
) -> tuple[str, str, dict[str, Any], list[str], list[str]]:
    settings = dict(options)
    text_parts: list[str] = []
    goal_kind: str | None = None

    if isinstance(request, str) and request.strip():
        text_parts.append(request.strip())
    if isinstance(goal, str) and goal.strip():
        text_parts.append(goal.strip())
    elif isinstance(goal, Mapping):
        raw_kind = goal.get("kind") or goal.get("action") or goal.get("goal_kind")
        if raw_kind is not None:
            goal_kind = str(raw_kind)
        for key in ("goal", "description", "request", "text"):
            value = goal.get(key)
            if isinstance(value, str) and value.strip():
                text_parts.append(value.strip())
                break
        meta_keys = {
            "kind",
            "action",
            "goal_kind",
            "goal",
            "description",
            "request",
            "text",
            "params",
        }
        inline = {key: value for key, value in goal.items() if key not in meta_keys}
        if inline:
            settings = _merge_settings(settings, inline, source="goal")
        params = goal.get("params")
        if params is not None:
            if not isinstance(params, Mapping):
                raise AnalysisPlanError(
                    "goal.params must be a JSON object",
                    code="INVALID_PARAMETER",
                    details={"field": "goal.params"},
                )
            settings = _merge_settings(settings, params, source="goal.params")

    text = " ".join(text_parts).strip()
    kind = _canonical_goal_kind(goal_kind)
    if kind is None:
        kind = _goal_kind_from_text(text)
    if kind is None:
        raise AnalysisPlanError(
            "The analysis goal is ambiguous; describe a supported operation or pass a "
            "structured goal",
            code="AMBIGUOUS_GOAL",
            details={
                "supported_goals": list(SUPPORTED_GOALS),
                "examples": [
                    "对点做 1000 米缓冲区并裁剪到研究区多边形",
                    "buffer points by 1 km and clip to the study polygon",
                    "统计每个多边形内的栅格均值",
                    "zonal statistics of mean raster value per polygon",
                    "intersection of two vector layers",
                ],
            },
        )
    return text, kind, settings, [], []


def _resolve_distance(settings, text, warnings, resolved, kind):
    # Distance -----------------------------------------------------------------
    explicit_m = settings.get("distance_m")
    explicit_km = settings.get("distance_km")
    if explicit_m is not None and explicit_km is not None:
        if not _same_value(
            _number(explicit_m, "distance_m"),
            _number(explicit_km, "distance_km") * 1000.0,
        ):
            raise AnalysisPlanError(
                "distance_m and distance_km disagree; pass a single distance",
                code="CONFLICTING_SETTINGS",
                details={"distance_m": explicit_m, "distance_km": explicit_km},
            )
    if explicit_m is not None:
        distance = _number(explicit_m, "distance_m")
    elif explicit_km is not None:
        distance = _number(explicit_km, "distance_km") * 1000.0
    else:
        distance, _source_unit, distance_warnings = _parse_distance(text)
        warnings.extend(distance_warnings)

    text_distance, _text_unit, _ = _parse_distance(text) if text else (None, None, [])
    if explicit_m is not None or explicit_km is not None:
        if text_distance is not None and abs(text_distance - distance) > 1e-9:
            warnings.append(
                "Explicit distance_m/distance_km overrides the distance named in the "
                "request text."
            )
    if distance is not None:
        if not math.isfinite(distance) or distance <= 0:
            raise AnalysisPlanError(
                "distance_m must be a positive finite number of metres",
                code="INVALID_PARAMETER",
                details={"distance_m": distance},
            )
        if distance > MAX_BUFFER_METERS:
            raise AnalysisPlanError(
                f"distance_m must be <= {MAX_BUFFER_METERS:g} metres "
                f"({MAX_BUFFER_METERS / 1000:g} km)",
                code="INVALID_PARAMETER",
                details={"distance_m": distance, "max_m": MAX_BUFFER_METERS},
            )
        resolved["distance_m"] = float(distance)
    elif kind in {"buffer", "proximity_clip", "proximity_overlay"}:
        if _UNSUPPORTED_DISTANCE_RE.search(text or ""):
            raise AnalysisPlanError(
                "Unsupported distance unit; state the buffer distance in metres or "
                "kilometres",
                code="UNSUPPORTED_UNIT",
                details={"text": text, "supported": ["m", "km", "米", "千米", "公里"]},
            )
        if _BARE_NUMBER_RE.search(text or ""):
            raise AnalysisPlanError(
                "The buffer distance has no unit; state metres or kilometres (e.g. "
                "'1000米' or '1 km')",
                code="AMBIGUOUS_UNIT",
                details={"text": text},
            )
        raise AnalysisPlanError(
            "A buffer distance is required; pass distance_m (metres) or distance_km "
            "(kilometres)",
            code="MISSING_PARAMETER",
            details={"field": "distance_m", "unit": "metres"},
        )


def _resolve_statistics(settings, text, warnings, kind, assumptions, resolved):
    # Statistics ---------------------------------------------------------------
    explicit_stats = settings.get("statistics")
    text_stats = _parse_statistics(text or "") if text else None
    if explicit_stats is not None:
        stats = _normalise_statistics(explicit_stats)
        if text_stats is not None and set(text_stats) != set(stats):
            warnings.append(
                "Explicit statistics override the statistics named in the request text."
            )
    elif kind == "zonal_statistics":
        stats = text_stats or ["mean"]
        if text_stats is None:
            assumptions.append("Zonal statistics defaulted to ['mean'].")
    else:
        stats = None
    if stats is not None:
        resolved["statistics"] = stats

    # Band ---------------------------------------------------------------------
    explicit_band = settings.get("band")
    text_band = _parse_band(text or "") if text else None
    if explicit_band is not None:
        resolved["band"] = _as_int(explicit_band, "band", minimum=1, maximum=100000)
        if text_band is not None and text_band != resolved["band"]:
            warnings.append(
                "Explicit band overrides the band named in the request text."
            )
    elif kind == "zonal_statistics":
        resolved["band"] = text_band or 1
        if text_band is None:
            assumptions.append("Raster band defaulted to 1.")


def _resolve_operation(settings, text, warnings, kind, assumptions, resolved):
    # Operation ----------------------------------------------------------------
    explicit_operation = settings.get("operation")
    text_operation = _parse_operation(text or "") if text else None
    if explicit_operation is not None:
        operation = str(explicit_operation).strip().lower()
        if operation not in _OPERATIONS:
            raise AnalysisPlanError(
                f"Unsupported overlay operation {explicit_operation!r}",
                code="INVALID_PARAMETER",
                details={"field": "operation", "supported": sorted(_OPERATIONS)},
            )
        if text_operation is not None and text_operation != operation:
            warnings.append(
                "Explicit operation overrides the operation named in the request text."
            )
    elif kind in {"overlay", "proximity_overlay"}:
        operation = text_operation or "intersection"
        if text_operation is None:
            assumptions.append("Overlay operation defaulted to 'intersection'.")
    else:
        operation = None
    if operation is not None:
        resolved["operation"] = operation


def _resolve_geometry(settings, resolved, kind, assumptions):
    # Buffer / repair defaults -------------------------------------------------
    if settings.get("segments") is not None:
        resolved["segments"] = _as_int(
            settings["segments"], "segments", minimum=1, maximum=100
        )
    elif kind in {"buffer", "proximity_clip", "proximity_overlay"}:
        resolved["segments"] = 5
        assumptions.append("Buffer segments defaulted to 5.")
    if settings.get("dissolve") is not None:
        resolved["dissolve"] = _as_bool(settings["dissolve"], "dissolve")
    elif kind in {"buffer", "proximity_clip", "proximity_overlay"}:
        resolved["dissolve"] = False
    if settings.get("fix_geometries") is not None:
        resolved["fix_geometries"] = _as_bool(
            settings["fix_geometries"], "fix_geometries"
        )
    elif settings.get("auto_fix_geometries") is not None:
        resolved["fix_geometries"] = _as_bool(
            settings["auto_fix_geometries"], "auto_fix_geometries"
        )
    else:
        resolved["fix_geometries"] = True

    if settings.get("column_prefix") is not None:
        prefix = str(settings["column_prefix"])
        if not prefix or "|" in prefix:
            raise AnalysisPlanError(
                "column_prefix must be a non-empty field-name prefix",
                code="INVALID_PARAMETER",
                details={"field": "column_prefix", "value": settings["column_prefix"]},
            )
        resolved["column_prefix"] = prefix
    elif kind == "zonal_statistics":
        resolved["column_prefix"] = "z_"


def _resolve_projection_and_styles(settings, resolved):
    if settings.get("zone_width") is not None:
        resolved["zone_width"] = _as_int(
            settings["zone_width"], "zone_width", minimum=3, maximum=6
        )
        if resolved["zone_width"] not in (3, 6):
            raise AnalysisPlanError(
                "zone_width must be 3 or 6",
                code="INVALID_PARAMETER",
                details={"field": "zone_width", "value": resolved["zone_width"]},
            )
    else:
        resolved["zone_width"] = 3
    if settings.get("easting_convention") is not None:
        convention = str(settings["easting_convention"]).strip().lower()
        if convention not in {"zone", "cm"}:
            raise AnalysisPlanError(
                "easting_convention must be 'zone' or 'cm'",
                code="INVALID_PARAMETER",
                details={"field": "easting_convention", "value": convention},
            )
        resolved["easting_convention"] = convention
    else:
        resolved["easting_convention"] = "zone"

    if settings.get("end_cap_style") is not None:
        value = str(settings["end_cap_style"]).strip().lower()
        if value not in _END_CAPS:
            raise AnalysisPlanError(
                f"Unsupported end_cap_style {value!r}",
                code="INVALID_PARAMETER",
                details={"field": "end_cap_style", "supported": sorted(_END_CAPS)},
            )
        resolved["end_cap_style"] = value
    if settings.get("join_style") is not None:
        value = str(settings["join_style"]).strip().lower()
        if value not in _JOIN_STYLES:
            raise AnalysisPlanError(
                f"Unsupported join_style {value!r}",
                code="INVALID_PARAMETER",
                details={"field": "join_style", "supported": sorted(_JOIN_STYLES)},
            )
        resolved["join_style"] = value


def _resolve_join_and_fields(settings, resolved, kind):
    # Join options -------------------------------------------------------------
    if settings.get("predicate") is not None:
        value = str(settings["predicate"]).strip().lower()
        if value not in _PREDICATES:
            raise AnalysisPlanError(
                f"Unsupported join predicate {value!r}",
                code="INVALID_PARAMETER",
                details={"field": "predicate", "supported": sorted(_PREDICATES)},
            )
        resolved["predicate"] = _PREDICATES[value]
    elif kind == "spatial_join":
        resolved["predicate"] = "intersects"
    if settings.get("join_type") is not None:
        value = str(settings["join_type"]).strip().lower()
        if value not in _JOIN_TYPES:
            raise AnalysisPlanError(
                f"Unsupported join_type {value!r}",
                code="INVALID_PARAMETER",
                details={"field": "join_type", "supported": sorted(_JOIN_TYPES)},
            )
        resolved["join_type"] = _JOIN_TYPES[value]
    elif kind == "spatial_join":
        resolved["join_type"] = "one_to_many"
    if settings.get("prefix") is not None:
        resolved["prefix"] = str(settings["prefix"])
    elif kind == "spatial_join":
        resolved["prefix"] = "joined_"
    if settings.get("fields_to_copy") is not None:
        resolved["fields_to_copy"] = _normalise_string_list(
            settings["fields_to_copy"], "fields_to_copy"
        )
    if settings.get("discard_nonmatching") is not None:
        resolved["discard_nonmatching"] = _as_bool(
            settings["discard_nonmatching"], "discard_nonmatching"
        )
    elif kind == "spatial_join":
        resolved["discard_nonmatching"] = False
    if settings.get("dissolve_fields") is not None:
        resolved["dissolve_fields"] = _normalise_string_list(
            settings["dissolve_fields"], "dissolve_fields"
        )
    if settings.get("resampling") is not None:
        value = str(settings["resampling"]).strip().lower()
        if value not in _RESAMPLING:
            raise AnalysisPlanError(
                f"Unsupported resampling method {value!r}",
                code="INVALID_PARAMETER",
                details={"field": "resampling", "supported": sorted(_RESAMPLING)},
            )
        resolved["resampling"] = value
    else:
        resolved["resampling"] = "nearest"
