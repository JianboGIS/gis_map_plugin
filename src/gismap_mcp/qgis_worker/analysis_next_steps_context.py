"""Context normalization and capability probing for ``suggested_next_steps``.

Pure Python at module import time; PyQGIS is only probed inside
``probe_runtime_capabilities`` and ``_resolve_context_inputs``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.crs import is_geographic_authid, is_inside_china, normalize_authid

_ID_FIELD_NAMES = frozenset(
    {
        "fid",
        "id",
        "gid",
        "objectid",
        "join_fid",
        "adcode",
        "code",
        "shape_length",
        "shape_area",
        "shape_leng",
        "编号",
        "序号",
        "编码",
    }
)
_NUMERIC_TYPES = frozenset(
    {
        "int",
        "integer",
        "integer64",
        "int32",
        "int64",
        "real",
        "double",
        "float",
        "float32",
        "float64",
        "numeric",
        "number",
        "decimal",
    }
)
_USABLE_FIELD_ROLES = frozenset(
    {"total", "density", "rate", "ratio", "continuous", "numeric", "measurement"}
)
_NON_USABLE_FIELD_ROLES = frozenset({"identifier", "empty", "constant", "numeric_text"})
_DEFAULT_CORE_PROVIDERS = ("gdal", "native", "qgis")


def probe_runtime_capabilities() -> dict[str, Any]:
    """Inspect live QGIS Processing registry if initialized; safe outside QGIS."""
    try:
        from qgis.core import QgsApplication

        registry = QgsApplication.processingRegistry()
    except Exception:
        registry = None

    if registry is None:
        return {
            "providers": list(_DEFAULT_CORE_PROVIDERS),
            "algorithms": None,
            "registry_verified": False,
            "source": "offline_core_fallback",
        }
    algorithms = sorted(
        {
            str(algo.id()).strip()
            for algo in registry.algorithms()
            if algo is not None and algo.id()
        }
    )
    providers = sorted(
        {
            str(algo.provider().id()).strip().lower()
            for algo in registry.algorithms()
            if algo is not None
            and algo.provider() is not None
            and algo.provider().id()
        }
    )
    return {
        "providers": providers,
        "algorithms": algorithms,
        "registry_verified": True,
        "source": "qgis_processing_registry",
    }


def resolve_capabilities(
    installed_providers: Sequence[str] | None,
    installed_algorithms: Sequence[str] | set[str] | None,
    registry_verified: bool | None,
) -> dict[str, Any]:
    """Normalize explicit caller capabilities or fall back to runtime probing."""
    if installed_providers is None and installed_algorithms is None:
        return probe_runtime_capabilities()
    providers = sorted(
        {str(p).strip().lower() for p in (installed_providers or []) if str(p).strip()}
    )
    algos = (
        sorted({str(a).strip() for a in installed_algorithms if str(a).strip()})
        if installed_algorithms is not None
        else None
    )
    verified = (
        bool(registry_verified)
        if registry_verified is not None
        else (algos is not None)
    )
    return {
        "providers": providers,
        "algorithms": algos,
        "registry_verified": verified,
        "source": "caller_capabilities",
    }


def _geometry_category(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if "polygon" in text:
        return "polygon"
    if "point" in text:
        return "point"
    if "line" in text or "curve" in text:
        return "line"
    return "unknown"


def _parse_crs_info(raw_crs: Any) -> dict[str, Any]:
    if isinstance(raw_crs, Mapping):
        authid = normalize_authid(raw_crs.get("authid") or raw_crs.get("description"))
        is_geo = raw_crs.get("is_geographic")
        is_meters = raw_crs.get("is_meters")
        valid = raw_crs.get("valid")
        units = str(raw_crs.get("map_units") or raw_crs.get("units") or "").lower()
    elif isinstance(raw_crs, str):
        authid = normalize_authid(raw_crs)
        is_geo, is_meters, valid, units = None, None, bool(authid), ""
    else:
        authid, is_geo, is_meters, valid, units = "", None, None, False, ""

    if authid and is_geo is None:
        is_geo = is_geographic_authid(authid)
    if valid is None:
        valid = bool(authid)
    if is_geo is True:
        is_meters = False
    elif is_meters is None and valid and is_geo is False:
        is_meters = not any(tok in units for tok in ("degree", "foot", "feet", "mile"))
    return {
        "authid": authid or None,
        "valid": bool(valid and authid),
        "is_geographic": is_geo,
        "is_meters": is_meters,
    }


def _inspect_fields_usability(
    fields: Any,
    *,
    fields_profiled: Any = None,
    previous_step: str | None = None,
) -> tuple[bool, bool, list[str]]:
    if not isinstance(fields, Sequence) or isinstance(fields, (str, bytes)):
        fields = []
    usable: list[str] = []
    saw_field = False
    for entry in fields:
        if isinstance(entry, Mapping):
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            saw_field = True
            role = str(entry.get("role") or "").strip().lower()
            raw_type = entry.get("type") or entry.get("type_name") or ""
            ftype = str(raw_type).strip().lower()
            auto_num = entry.get("auto_numeric")
            if auto_num is True or role in _USABLE_FIELD_ROLES:
                usable.append(name)
            elif auto_num is False or role in _NON_USABLE_FIELD_ROLES:
                continue
            elif ftype in _NUMERIC_TYPES and name.lower() not in _ID_FIELD_NAMES:
                usable.append(name)
            elif not ftype and not role and name.lower() not in _ID_FIELD_NAMES:
                usable.append(name)
        elif isinstance(entry, str) and entry.strip():
            name = entry.strip()
            saw_field = True
            if name.lower() not in _ID_FIELD_NAMES and not name.lower().endswith("_id"):
                usable.append(name)

    if fields_profiled is False:
        return False, True, usable
    if previous_step in {
        "zonal_statistics",
        "native:zonalstatisticsfb",
        "spatial_join",
    }:
        return True, False, usable
    if not saw_field:
        return False, True, usable
    return bool(usable), not bool(usable), usable


def normalise_single_input(
    raw: Any, *, previous_step: str | None = None
) -> dict[str, Any] | None:
    """Normalize a raw dataset descriptor or file path into context features."""
    if isinstance(raw, str):
        suffix = Path(raw).suffix.lower()
        is_ras = suffix in {".tif", ".tiff", ".img", ".vrt"}
        return {
            "name": Path(raw).stem,
            "layer_type": "raster" if is_ras else "vector",
            "geometry_category": "unknown",
            "crs": _parse_crs_info(None),
            "invalid_geometry_count": None,
            "band_count": None,
            "bbox_lonlat": None,
            "has_usable_numeric": False,
            "needs_field_inspection": True,
            "usable_fields": [],
            "data_semantics": "",
        }
    if not isinstance(raw, Mapping):
        return None
    layer_type = str(raw.get("layer_type") or "").strip().lower()
    if layer_type not in {"vector", "raster"}:
        layer_type = "raster" if raw.get("band_count") is not None else "vector"
    geom = _geometry_category(
        raw.get("geometry_category")
        or raw.get("geometry_class")
        or raw.get("geometry_type")
    )
    crs = _parse_crs_info(raw.get("crs") or raw.get("crs_authid"))
    bbox = raw.get("bbox_lonlat")
    valid_bbox = (
        isinstance(bbox, (list, tuple))
        and len(bbox) == 4
        and all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in bbox)
    )
    bbox_lonlat = list(bbox) if valid_bbox else None
    usable_num, needs_insp, usable_fields = (False, False, [])
    if layer_type == "vector":
        usable_num, needs_insp, usable_fields = _inspect_fields_usability(
            raw.get("fields"),
            fields_profiled=raw.get("fields_profiled"),
            previous_step=previous_step,
        )
    invalid = raw.get("invalid_geometry_count")
    try:
        invalid_count = int(invalid) if invalid is not None else None
    except (TypeError, ValueError):
        invalid_count = None
    return {
        "name": str(raw.get("name") or "layer"),
        "layer_type": layer_type,
        "geometry_category": geom,
        "crs": crs,
        "invalid_geometry_count": invalid_count,
        "band_count": raw.get("band_count"),
        "bbox_lonlat": bbox_lonlat,
        "has_usable_numeric": usable_num,
        "needs_field_inspection": needs_insp,
        "usable_fields": usable_fields,
        "data_semantics": str(raw.get("data_semantics") or "").lower(),
    }


def normalise_step_name(previous_step: str | Mapping[str, Any] | None) -> str | None:
    """Extract a canonical lowercase action/algorithm identifier."""
    if isinstance(previous_step, Mapping):
        raw = (
            previous_step.get("algorithm_id")
            or previous_step.get("action")
            or previous_step.get("tool")
            or previous_step.get("id")
        )
        return str(raw).strip().lower() if raw else None
    if isinstance(previous_step, str) and previous_step.strip():
        return previous_step.strip().lower()
    return None


def summarize_context(
    *,
    items: Sequence[Mapping[str, Any]],
    previous_step: str | None,
    target_crs: str | None,
    has_layout_project: bool,
) -> dict[str, Any]:
    """Aggregate CRS, geometry, field, and project flags across inputs."""
    input_types = {item["layer_type"] for item in items}
    geometries = {
        item["geometry_category"]
        for item in items
        if item["layer_type"] == "vector" and item["geometry_category"] != "unknown"
    }
    authids = {item["crs"]["authid"] for item in items if item["crs"]["authid"]}
    any_missing_crs = (
        any(not item["crs"]["valid"] for item in items) if items else False
    )
    any_geographic = any(item["crs"]["is_geographic"] is True for item in items)
    any_non_metric = any(
        item["crs"]["is_geographic"] is True or item["crs"]["is_meters"] is False
        for item in items
    )
    if target_crs and is_geographic_authid(target_crs):
        any_geographic = True
        any_non_metric = True

    norm_target = normalize_authid(target_crs) if target_crs else ""
    crs_mismatch = len(authids) > 1 or (
        bool(norm_target) and any(auth != norm_target for auth in authids)
    )
    all_metric = bool(items) and not any_missing_crs and not any_non_metric
    any_invalid = any((item.get("invalid_geometry_count") or 0) > 0 for item in items)
    vector_items = [item for item in items if item["layer_type"] == "vector"]
    has_usable_numeric = any(item["has_usable_numeric"] for item in vector_items)
    needs_field_inspection = (
        bool(vector_items)
        and any(item["needs_field_inspection"] for item in vector_items)
        and not has_usable_numeric
    )
    in_china = any(
        item["bbox_lonlat"] is not None and is_inside_china(item["bbox_lonlat"])
        for item in items
    )
    return {
        "input_count": len(items),
        "input_types": input_types,
        "has_raster": "raster" in input_types,
        "has_vector": "vector" in input_types,
        "has_polygon": "polygon" in geometries
        or ("vector" in input_types and not geometries),
        "geometries": geometries,
        "authids": sorted(authids),
        "any_missing_crs": any_missing_crs,
        "any_geographic": any_geographic,
        "any_non_metric": any_non_metric,
        "all_projected_metric": all_metric,
        "crs_mismatch": crs_mismatch,
        "any_invalid_geometry": any_invalid,
        "has_usable_numeric": has_usable_numeric,
        "needs_field_inspection": needs_field_inspection,
        "has_project_file": bool(
            has_layout_project or previous_step == "create_map_layout"
        ),
        "in_china": in_china,
    }


def resolve_context_inputs(raw_inputs: Any) -> list[Any]:
    """Read-only inspect file paths in search context without modifying disk."""
    if not isinstance(raw_inputs, (list, tuple)):
        return []
    resolved: list[Any] = []
    for entry in raw_inputs:
        if isinstance(entry, Mapping):
            if "layer_type" in entry or "crs" in entry or "band_count" in entry:
                resolved.append(dict(entry))
                continue
            path = entry.get("path")
        elif isinstance(entry, str):
            path = entry
        else:
            continue
        if isinstance(path, str) and path.strip() and Path(path).is_file():
            try:
                from .inspect import inspect_dataset

                resolved.append(
                    inspect_dataset(
                        path, sample_limit=0, include_invalid_geometry_count=False
                    )
                )
                continue
            except Exception:
                pass
        resolved.append(entry)
    return resolved


def post_plan_inputs(
    plan: Mapping[str, Any], inspected: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Derive post-execution input metadata for follow-up plan suggestions."""
    target_crs = str(plan.get("crs") or "")
    goal_kind = str(plan.get("goal_kind") or "")
    projected_crs = {
        "authid": target_crs,
        "valid": bool(target_crs),
        "is_geographic": False,
        "is_meters": True,
    }
    if goal_kind == "reproject":
        return [
            {
                "name": item.get("name"),
                "layer_type": item.get("layer_type"),
                "geometry_category": item.get("geometry_category"),
                "crs": projected_crs,
                "invalid_geometry_count": item.get("invalid_geometry_count"),
                "band_count": item.get("band_count"),
                "bbox_lonlat": item.get("bbox_lonlat"),
                "fields": item.get("fields") or [],
            }
            for item in inspected
        ]
    if goal_kind == "zonal_statistics":
        settings = plan.get("settings") or {}
        prefix = str(settings.get("column_prefix") or "z_")
        stats = list(settings.get("statistics") or ["mean"])
        fields = [
            {
                "name": f"{prefix}{s}",
                "type": "double",
                "role": "numeric",
                "auto_numeric": True,
            }
            for s in stats
        ]
        return [
            {
                "name": "zonal_output",
                "layer_type": "vector",
                "geometry_category": "polygon",
                "crs": projected_crs,
                "invalid_geometry_count": 0,
                "fields": fields,
                "bbox_lonlat": next(
                    (i.get("bbox_lonlat") for i in inspected if i.get("bbox_lonlat")),
                    None,
                ),
            }
        ]
    primary_out = str(plan.get("primary_output") or "")
    out_type = "raster" if primary_out.lower().endswith(".tif") else "vector"
    geom = (
        "polygon"
        if goal_kind == "buffer"
        else next(
            (
                item.get("geometry_category")
                for item in inspected
                if item.get("layer_type") == "vector"
            ),
            "unknown",
        )
    )
    fields = next(
        (
            item.get("fields") or []
            for item in inspected
            if item.get("layer_type") == "vector"
        ),
        [],
    )
    return [
        {
            "name": "analysis_output",
            "layer_type": out_type,
            "geometry_category": geom,
            "crs": projected_crs,
            "invalid_geometry_count": 0,
            "fields": fields,
            "bbox_lonlat": next(
                (i.get("bbox_lonlat") for i in inspected if i.get("bbox_lonlat")),
                None,
            ),
        }
    ]
