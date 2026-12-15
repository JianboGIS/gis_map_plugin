"""Structured metadata extraction for vector and raster layers.

Runs inside the PyQGIS worker.  All QGIS imports are function-local so the
module can be imported in the plain project virtualenv (unit tests, linting)
without PyQGIS/DLL side effects.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker import turbo
from gismap_mcp.qgis_worker.loader import load_layer
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError
from gismap_mcp.utils.crs import recommendation_for_layer

MAX_SAMPLE_ROWS = 5
MAX_COMPACT_FIELDS = 16
MAX_COMPACT_RECOMMENDED = 5
MAX_COMPACT_STYLES = 5
MAX_COMPACT_IGNORED = 8
MAX_COMPACT_WARNINGS = 6
FIELD_PROFILE_MODES = ("auto", "none", "sample", "full")
_SAMPLE_LEAK_KEYS = frozenset(
    {
        "sample",
        "samples",
        "sample_values",
        "example",
        "examples",
        "example_values",
        "top_values",
        "value_counts",
        "preview_values",
        "distinct_values",
        "raw_values",
    }
)


def normalize_field_profile(value: Any) -> str:
    """Validate and normalize the ``field_profile`` inspection mode."""

    if not isinstance(value, str):
        raise ProcessingError(
            "field_profile must be one of: auto, none, sample, full",
            code="INVALID_PARAMETER",
            details={
                "field": "field_profile",
                "supported": list(FIELD_PROFILE_MODES),
            },
        )
    normalized = value.strip().lower()
    if normalized not in FIELD_PROFILE_MODES:
        raise ProcessingError(
            f"Unsupported field_profile: {value!r}",
            code="INVALID_PARAMETER",
            details={
                "field": "field_profile",
                "supported": list(FIELD_PROFILE_MODES),
            },
        )
    return normalized


def normalize_inspect_request(value: Any) -> str:
    """Validate optional cartographic intent text for style suggestions."""

    if value is None:
        return ""
    if not isinstance(value, str):
        raise ProcessingError(
            "request must be a string",
            code="INVALID_PARAMETER",
            details={"field": "request"},
        )
    return value.strip()


def inspect_from_params(params: dict[str, Any]) -> dict[str, Any]:
    """Dispatch ``inspect_layer`` parameters consistently across worker & DAG."""

    path = params.get("path")
    if not path:
        raise ValueError("inspect_layer requires a 'path' parameter")
    raw_limit = params.get("sample_limit", MAX_SAMPLE_ROWS)
    sample_limit = MAX_SAMPLE_ROWS if raw_limit is None else int(raw_limit)
    field_profile = (
        params["field_profile"] if "field_profile" in params else "auto"
    )
    request = params.get("request", "")
    return inspect_dataset(
        str(path),
        sample_limit=sample_limit,
        include_invalid_geometry_count=bool(
            params.get("include_invalid_geometry_count", True)
        ),
        field_profile=field_profile,
        request=request,
    )


def inspect_dataset(
    path: str,
    *,
    sample_limit: int = MAX_SAMPLE_ROWS,
    include_invalid_geometry_count: bool = True,
    field_profile: str = "none",
    request: str = "",
) -> dict[str, Any]:
    """Open *path* read-only and return structured metadata.

    Direct internal callers default to ``field_profile="none"`` so non-cartography
    pipelines avoid duplicate semantic profiling. Public ``inspect_layer`` and
    workflow/batch entry points default to ``"auto"`` via
    :func:`inspect_from_params`.
    """

    profile_mode = normalize_field_profile(field_profile)
    request_text = normalize_inspect_request(request)
    loaded = load_layer(path)
    layer = loaded.layer
    sample_limit = max(0, min(int(sample_limit), MAX_SAMPLE_ROWS))

    if loaded.layer_type == "vector":
        metadata = _inspect_vector(
            layer, sample_limit, include_invalid_geometry_count, str(loaded.path)
        )
        if profile_mode != "none":
            metadata.update(
                _inspect_vector_semantics(
                    layer,
                    metadata.get("geometry_class") or "",
                    field_profile_mode=profile_mode,
                    request=request_text,
                    allow_samples=sample_limit > 0,
                )
            )
    else:
        metadata = _inspect_raster(layer)

    metadata.update(
        {
            "path": str(loaded.path),
            "name": layer.name(),
            "layer_type": loaded.layer_type,
            "source_uri": loaded.source_uri,
            "encoding": loaded.encoding,
        }
    )
    crs = metadata.get("crs") or {}
    recommendation = recommendation_for_layer(
        crs.get("authid"),
        crs.get("is_geographic"),
        metadata.get("bbox_list"),
    )
    metadata["recommended_cgcs2000"] = recommendation
    metadata.pop("bbox_list", None)
    return _json_safe(metadata)


def _inspect_vector(
    layer,
    sample_limit: int,
    include_invalid_count: bool,
    source_path: str | None = None,
) -> dict[str, Any]:
    from qgis.core import QgsWkbTypes

    provider = layer.dataProvider()
    fields = [
        {
            "name": field.name(),
            "type": field.typeName(),
            "type_id": int(field.type()),
            "length": field.length(),
            "precision": field.precision(),
            "alias": field.alias() or None,
        }
        for field in layer.fields()
    ]

    crs = layer.crs()
    bbox = layer.extent()
    bbox_list = [bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum()]
    crs_info = _crs_info(crs)

    geometry_name = QgsWkbTypes.displayString(layer.wkbType())
    geometry_type = QgsWkbTypes.geometryDisplayString(
        QgsWkbTypes.geometryType(layer.wkbType())
    )
    single_type = QgsWkbTypes.isSingleType(layer.wkbType())

    sample_rows = _sample_rows(layer, sample_limit)
    metadata: dict[str, Any] = {
        "geometry_type": geometry_name,
        "geometry_class": geometry_type,
        "has_z": QgsWkbTypes.hasZ(layer.wkbType()),
        "has_m": QgsWkbTypes.hasM(layer.wkbType()),
        "is_single_type": single_type,
        "feature_count": int(layer.featureCount()),
        "fields": fields,
        "field_count": len(fields),
        "sample_rows": sample_rows,
        "bbox": _bbox_dict(bbox, crs_info),
        "bbox_list": bbox_list,
        "crs": crs_info,
        "provider": provider.name() if provider else None,
        "encoding": provider.encoding() if provider else None,
        "invalid_geometry_count": (
            _count_invalid_geometries(layer, source_path)
            if include_invalid_count
            else None
        ),
    }
    return metadata


def _inspect_raster(layer) -> dict[str, Any]:
    provider = layer.dataProvider()
    width = int(layer.width())
    height = int(layer.height())
    band_count = int(layer.bandCount())
    crs = layer.crs()
    extent = layer.extent()
    bbox_list = [
        extent.xMinimum(),
        extent.yMinimum(),
        extent.xMaximum(),
        extent.yMaximum(),
    ]

    bands = []
    for index in range(1, band_count + 1):
        # IMPORTANT: QgsRasterRenderer.inputBand() takes no args in PyQGIS 3.44.
        # Statistics are optional: requesting them on an all-nodata raster makes
        # GDAL print "Failed to compute statistics" to stderr.  That is safe for
        # the protocol but noisy; we only request when a provider is available
        # and degrade to None without failing inspection.
        stats = None
        try:
            if provider is not None:
                flags = provider.bandStatistics(index)
                if flags is not None and _statistics_available(flags):
                    stats = {
                        "minimum": _finite_or_none(flags.minimumValue()),
                        "maximum": _finite_or_none(flags.maximumValue()),
                        "mean": _finite_or_none(flags.mean()),
                        "std_dev": _finite_or_none(flags.stdDev()),
                    }
        except Exception:
            stats = None
        bands.append(
            {
                "index": index,
                "data_type": _data_type_name(provider, index),
                "no_data_value": _band_nodata(provider, index),
                "statistics": stats,
            }
        )

    return {
        "band_count": band_count,
        "dimensions": {"width": width, "height": height},
        "bands": bands,
        "pixel_size": {
            "x": _finite_or_none(layer.rasterUnitsPerPixelX()),
            "y": _finite_or_none(layer.rasterUnitsPerPixelY()),
        },
        "bbox": _bbox_dict(extent, _crs_info(crs)),
        "bbox_list": bbox_list,
        "crs": _crs_info(crs),
        "provider": provider.name() if provider else None,
        "invalid_geometry_count": None,
        "sample_rows": [],
    }


def _crs_info(crs) -> dict[str, Any]:
    if crs is None or not crs.isValid():
        return {
            "authid": None,
            "description": None,
            "is_geographic": None,
            "wkt": None,
            "valid": False,
        }
    return {
        "authid": crs.authid() or None,
        "description": crs.description() or None,
        "is_geographic": bool(crs.isGeographic()),
        "wkt": crs.toWkt(),
        "valid": True,
    }


def _bbox_dict(extent, crs_info: dict[str, Any]) -> dict[str, Any]:
    return {
        "min_x": _finite_or_none(extent.xMinimum()),
        "min_y": _finite_or_none(extent.yMinimum()),
        "max_x": _finite_or_none(extent.xMaximum()),
        "max_y": _finite_or_none(extent.yMaximum()),
        "crs_authid": crs_info.get("authid"),
        "is_empty": bool(extent.isEmpty()),
    }


def _sample_rows(layer, limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    rows: list[dict[str, Any]] = []
    field_names = [field.name() for field in layer.fields()]
    for feature in layer.getFeatures():
        values = {}
        for name, value in zip(field_names, feature.attributes()):
            values[name] = _json_safe(value)
        rows.append({"fid": int(feature.id()), "attributes": values})
        if len(rows) >= limit:
            break
    return rows


def _count_invalid_geometries(layer, source_path: str | None = None) -> int:
    if source_path and Path(source_path).suffix.lower() != ".shp":
        fast = turbo.fast_invalid_geometry_count(source_path)
        if fast is not None:
            return fast
    try:

        count = 0
        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if geometry is None or geometry.isNull() or not geometry.isGeosValid():
                count += 1
        return count
    except Exception:
        return -1


def _statistics_available(stats) -> bool:
    """QgsRasterBandStats exposes elementCount, not count(), in QGIS 3.44."""

    for attribute in ("elementCount", "count"):
        value = getattr(stats, attribute, None)
        if value is None:
            continue
        try:
            value = value() if callable(value) else value
            return int(value) > 0
        except Exception:
            return False
    return False


def _data_type_name(provider, band: int) -> str | None:
    """Return the GDAL data type name for a raster band.

    QGIS 3.44's PyQGIS bindings do not expose QgsRaster.DataTypeString, and
    provider.dataType() returns an opaque enum-like object.  The GDAL Python
    bindings are the authoritative source and are already bundled with QGIS.
    """

    try:
        from osgeo import gdal

        dataset_path = provider.dataSourceUri().split("|", 1)[0] if provider else None
        if not dataset_path:
            return None
        gdal.UseExceptions()
        dataset = gdal.Open(dataset_path)
        if dataset is None:
            return None
        try:
            band_obj = dataset.GetRasterBand(int(band))
            return gdal.GetDataTypeName(band_obj.DataType) if band_obj else None
        finally:
            dataset = None
    except Exception:
        return None


def _band_nodata(provider, band: int) -> Any:
    try:
        value = provider.sourceNoDataValue(band) if provider else None
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        return value
    except Exception:
        return None


def _finite_or_none(value: Any) -> Any:
    try:
        if value is None:
            return None
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return None
        return number
    except (TypeError, ValueError):
        return None


def _json_safe(value: Any) -> Any:
    """Convert QGIS/Qt/Python values to strict JSON-compatible types."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}

    # QGIS date/time/datetime and NULL wrappers.
    for method in ("isoformat", "toString"):
        method_obj = getattr(value, method, None)
        if callable(method_obj):
            try:
                return str(method_obj())
            except Exception:
                pass
    if hasattr(value, "isNull") and callable(value.isNull):
        try:
            if value.isNull():
                return None
        except Exception:
            pass
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def _normalized_geometry(geometry_class: str) -> str:
    value = str(geometry_class or "").strip().lower()
    if "polygon" in value:
        return "polygon"
    if "line" in value:
        return "line"
    if "point" in value:
        return "point"
    return value or "unknown"


def _strip_sample_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): _strip_sample_keys(v)
            for k, v in value.items()
            if str(k) not in _SAMPLE_LEAK_KEYS
        }
    if isinstance(value, list):
        return [_strip_sample_keys(item) for item in value]
    return value


def _sanitize_profile(profile: Any, *, allow_samples: bool) -> dict[str, Any]:
    cleaned = _json_safe(dict(profile or {}))
    if not isinstance(cleaned, dict):
        cleaned = {}
    if not allow_samples:
        cleaned = _strip_sample_keys(cleaned)
    return cleaned


def _compact_field_entry(item: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": item.get("name"),
        "role": item.get("role"),
        "numeric": bool(item.get("numeric", False)),
        "eligible": bool(item.get("eligible", False)),
        "distinct": int(item.get("distinct", 0) or 0),
        "distinct_capped": bool(item.get("distinct_capped", False)),
        "null_count": int(item.get("null_count", 0) or 0),
        "unit": item.get("unit"),
        "min": item.get("min"),
        "max": item.get("max"),
    }
    reasons = item.get("reasons")
    if isinstance(reasons, list) and reasons:
        entry["reasons"] = [str(r) for r in reasons[:2]]
    warnings = item.get("warnings")
    if isinstance(warnings, list) and warnings:
        entry["warnings"] = [str(w) for w in warnings[:2]]
    return entry


def _select_compact_fields(
    raw_fields: list[dict[str, Any]],
    max_fields: int,
    priority_fields: list[str] | None,
) -> list[dict[str, Any]]:
    if len(raw_fields) <= max_fields:
        return raw_fields
    priority_rank = {name: idx for idx, name in enumerate(priority_fields or [])}
    high_priority = {
        "density",
        "ratio",
        "total",
        "change",
        "geographic_measure",
    }
    low_priority = {"identifier", "code", "constant", "empty", "sequence"}

    def _sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, int]:
        idx, item = pair
        name = str(item.get("name") or "")
        if name in priority_rank:
            return (0, priority_rank[name], idx)
        if item.get("eligible"):
            tier = 1 if item.get("role") in high_priority else 2
            return (tier, 0, idx)
        tier = 4 if item.get("role") in low_priority else 3
        return (tier, 0, idx)

    ranked = sorted(enumerate(raw_fields), key=_sort_key)[:max_fields]
    return [pair[1] for pair in sorted(ranked, key=lambda pair: pair[0])]


def _compact_field_profile(
    profile: Any,
    *,
    mode: str,
    allow_samples: bool,
    max_fields: int = MAX_COMPACT_FIELDS,
    priority_fields: list[str] | None = None,
) -> dict[str, Any]:
    sanitized = _sanitize_profile(profile, allow_samples=allow_samples)
    raw_fields = [
        item for item in (sanitized.get("fields") or []) if isinstance(item, dict)
    ]
    total_fields = len(raw_fields)
    selected = _select_compact_fields(raw_fields, max_fields, priority_fields)

    compact_fields = [_compact_field_entry(item) for item in selected]
    scan = str(sanitized.get("scan") or ("sample" if mode == "sample" else "full"))
    rows_scanned = int(sanitized.get("rows_scanned", 0) or 0)
    raw_fc = sanitized.get("feature_count")
    feature_count = int(raw_fc) if raw_fc is not None else None
    fc_display = str(feature_count) if feature_count is not None else "未知"
    sampling_raw = sanitized.get("sampling")
    sampling = sampling_raw if isinstance(sampling_raw, dict) else {}
    precision = str(
        sampling.get("precision") or ("exact" if scan == "full" else "sampled")
    )
    eligible_count = sum(1 for item in raw_fields if item.get("eligible"))
    truncated = total_fields > len(compact_fields)
    omitted = max(0, total_fields - len(compact_fields))
    summary = (
        f"扫描方式={scan}（precision={precision}），已扫描 {rows_scanned}/{fc_display}"
        f" 行，共 {total_fields} 个字段（可自动分级/制图字段 {eligible_count} 个）。"
    )
    if truncated:
        truncation_note = (
            f"字段过多已截断：仅返回 {len(compact_fields)}/{total_fields} 个字段概要"
            f"（省略 {omitted} 个），已优先保留首选样式相关字段；"
            "传入 field_profile='full' 查看全部字段与完整统计。"
        )
    else:
        truncation_note = (
            "紧凑概要模式已包含全部字段摘要；传入 field_profile='full' 查看完整统计。"
        )
    sampling_summary = {"precision": precision}
    if sampling.get("strategy") is not None:
        sampling_summary["strategy"] = sampling["strategy"]
    if sampling.get("distinct_cap") is not None:
        sampling_summary["distinct_cap"] = sampling["distinct_cap"]

    result: dict[str, Any] = {
        "mode": mode,
        "scan": scan,
        "precision": precision,
        "sampling": sampling_summary,
        "rows_scanned": rows_scanned,
        "feature_count": feature_count,
        "field_count": total_fields,
        "returned_field_count": len(compact_fields),
        "truncated": truncated,
        "omitted_field_count": omitted,
        "summary": summary,
        "truncation_note": truncation_note,
        "fields": compact_fields,
    }
    layer_warnings = sanitized.get("warnings")
    if isinstance(layer_warnings, list) and layer_warnings:
        result["warnings"] = list(dict.fromkeys(str(w) for w in layer_warnings))
    return result


def _sanitize_suggestions(suggestions: Any, *, allow_samples: bool) -> dict[str, Any]:
    cleaned = _json_safe(dict(suggestions or {}))
    if not isinstance(cleaned, dict):
        cleaned = {}
    if not allow_samples:
        cleaned = _strip_sample_keys(cleaned)
    return cleaned


def _priority_suggestion_fields(suggestions: dict[str, Any]) -> list[str]:
    ordered: list[str] = []

    def _add(name: Any) -> None:
        if isinstance(name, str) and name and name not in ordered:
            ordered.append(name)

    for entry in (suggestions.get("styles") or [])[:MAX_COMPACT_STYLES]:
        if not isinstance(entry, dict):
            continue
        _add(entry.get("field"))
        for fname in entry.get("fields") or []:
            _add(fname)
        style = entry.get("style")
        if isinstance(style, dict):
            _add(style.get("field"))
            _add(style.get("weight_field"))
            for fname in style.get("fields") or []:
                _add(fname)
    for rec in (suggestions.get("recommended_fields") or [])[:MAX_COMPACT_RECOMMENDED]:
        if isinstance(rec, dict):
            _add(rec.get("field"))
    return ordered


def _select_key_warnings(warnings: list[Any], limit: int) -> list[str]:
    deduped = list(dict.fromkeys(str(w) for w in warnings if w))
    if len(deduped) <= limit:
        return deduped
    critical_tokens = (
        "请求提及",
        "误差",
        "不确定",
        "热力图",
        "双变量",
        "几何",
        "未检出",
        "冲突",
        "抽样",
        "采样",
        "偏",
    )

    def _is_key(text: str) -> bool:
        return (not text.startswith("字段 '")) or any(
            tok in text for tok in critical_tokens
        )

    key_warns = [w for w in deduped if _is_key(w)]
    other_warns = [w for w in deduped if not _is_key(w)]
    return (key_warns + other_warns)[:limit]


def _compact_style_suggestions(
    suggestions: Any,
    *,
    mode: str,
    allow_samples: bool,
) -> dict[str, Any]:
    sanitized = _sanitize_suggestions(suggestions, allow_samples=allow_samples)
    raw_rec = list(sanitized.get("recommended_fields") or [])
    raw_styles = list(sanitized.get("styles") or [])
    raw_ign = list(sanitized.get("ignored_fields") or [])
    raw_warn = list(sanitized.get("warnings") or [])

    counts = {
        "recommended_fields": len(raw_rec),
        "styles": len(raw_styles),
        "ignored_fields": len(raw_ign),
        "warnings": len(raw_warn),
    }
    compact_rec = raw_rec[:MAX_COMPACT_RECOMMENDED]
    compact_styles = raw_styles[:MAX_COMPACT_STYLES]
    compact_ign = raw_ign[:MAX_COMPACT_IGNORED]
    compact_warn = _select_key_warnings(raw_warn, MAX_COMPACT_WARNINGS)

    returned_counts = {
        "recommended_fields": len(compact_rec),
        "styles": len(compact_styles),
        "ignored_fields": len(compact_ign),
        "warnings": len(compact_warn),
    }
    truncated = any(returned_counts[k] < counts[k] for k in counts)
    if truncated:
        parts = [
            f"{label} {returned_counts[key]}/{counts[key]}"
            for key, label in (
                ("recommended_fields", "推荐字段"),
                ("styles", "候选样式"),
                ("ignored_fields", "排除字段"),
                ("warnings", "警告"),
            )
            if returned_counts[key] < counts[key]
        ]
        truncation_note = (
            "建议已按紧凑上限截断（"
            + "、".join(parts)
            + "），已保留首选样式与关键风险；传入 field_profile='full' 查看全部建议。"
        )
    else:
        truncation_note = (
            "紧凑模式下建议条目未超上限，已保留完整建议；"
            "传入 field_profile='full' 可查看完整列表。"
        )

    result: dict[str, Any] = {
        "mode": mode,
        "truncated": truncated,
        "counts": counts,
        "returned_counts": returned_counts,
        "truncation_note": truncation_note,
        "recommended_fields": compact_rec,
        "ignored_fields": compact_ign,
        "warnings": compact_warn,
        "styles": compact_styles,
    }
    if "ranked_group" in sanitized:
        result["ranked_group"] = sanitized["ranked_group"]
    return result


def _inspect_vector_semantics(
    layer,
    geometry_class: str,
    *,
    field_profile_mode: str,
    request: str,
    allow_samples: bool,
) -> dict[str, Any]:
    from gismap_mcp.qgis_worker.field_semantics import profile_layer
    from gismap_mcp.qgis_worker.style_prediction import predict_styles

    raw_profile = profile_layer(layer, mode=field_profile_mode)
    geometry = _normalized_geometry(geometry_class)
    if geometry in ("polygon", "point", "line"):
        suggestions = predict_styles(raw_profile, geometry, request=request)
    else:
        suggestions = {
            "recommended_fields": [],
            "ignored_fields": [],
            "warnings": [
                f"当前图层几何类型 '{geometry}' 不支持空间符号样式预测。"
            ],
            "styles": [],
        }

    if field_profile_mode == "full":
        profile_out = _sanitize_profile(raw_profile, allow_samples=allow_samples)
        profile_out.setdefault("mode", "full")
        profile_out.setdefault("truncated", False)
        suggestions_out = _sanitize_suggestions(
            suggestions, allow_samples=allow_samples
        )
        suggestions_out.setdefault("mode", "full")
        suggestions_out.setdefault("truncated", False)
    else:
        priority_fields = _priority_suggestion_fields(
            suggestions if isinstance(suggestions, dict) else {}
        )
        profile_out = _compact_field_profile(
            raw_profile,
            mode=field_profile_mode,
            allow_samples=allow_samples,
            priority_fields=priority_fields,
        )
        suggestions_out = _compact_style_suggestions(
            suggestions,
            mode=field_profile_mode,
            allow_samples=allow_samples,
        )
    return {
        "field_profile": profile_out,
        "style_suggestions": suggestions_out,
    }
