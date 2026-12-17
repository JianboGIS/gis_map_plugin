"""Pure goal-based planner for the ``gismap:analysis`` worker action.

The planner is deliberately free of PyQGIS imports.  It consumes the metadata
produced by :func:`gismap_mcp.qgis_worker.inspect.inspect_dataset`, turns a
Chinese/English intent (or a structured goal) into a bounded, explicitly
validated pipeline, and returns plain JSON-safe data.  The worker-side engine
executes that plan and hands the same object to ``analysis_delivery``.

Safety rules implemented here (mirrored by the engine):

* every input must be an absolute local path (never a URI or memory layer);
* analysis outputs and optional recipe bundles use separate fresh directories;
* the target CRS must be projected and metre-based, chosen with a recorded
  reason (explicit setting, shared CRS, or an extent-based recommendation);
* ambiguous roles, missing units, unknown options and unsupported goals are
  refused instead of guessed;
* invalid geometries are repaired on copies only, with a warning and a
  post-repair check.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker import analysis_intent as _analysis_intent
from gismap_mcp.qgis_worker import analysis_parameters as _analysis_parameters
from gismap_mcp.qgis_worker import analysis_roles as _analysis_roles
from gismap_mcp.qgis_worker.analysis_decisions import build_planned_decisions
from gismap_mcp.qgis_worker.analysis_next_steps import build_plan_next_steps
from gismap_mcp.qgis_worker.analysis_intent import (
    _normalise_intent,
    _normalise_settings,
)
from gismap_mcp.qgis_worker.analysis_parameters import (
    _GOAL_LABELS,
    _PUBLIC_KEYS,
    DEFAULT_MAX_STEPS,
    MAX_INPUTS,
    MAX_STEPS,
    SUPPORTED_GOALS,
    AnalysisPlanError,
    _as_int,
    _execution_flags,
    _geometry_category,
    _public_options,
)
from gismap_mcp.qgis_worker.analysis_roles import _resolve_roles
from gismap_mcp.qgis_worker.processing_inputs import recommend_projected_crs
from gismap_mcp.utils.crs import is_geographic_authid, normalize_authid

# Preserve existing imports from this module.
_ALLOWED_SETTINGS_BY_GOAL = _analysis_intent._ALLOWED_SETTINGS_BY_GOAL
_COMMON_SETTINGS = _analysis_intent._COMMON_SETTINGS
_canonical_goal_kind = _analysis_intent._canonical_goal_kind
_goal_kind_from_text = _analysis_intent._goal_kind_from_text
_has = _analysis_intent._has
_normalise_statistics = _analysis_intent._normalise_statistics
_normalise_string_list = _analysis_intent._normalise_string_list
_number = _analysis_intent._number
_parse_band = _analysis_intent._parse_band
_parse_distance = _analysis_intent._parse_distance
_parse_operation = _analysis_intent._parse_operation
_parse_statistics = _analysis_intent._parse_statistics
_BAND_RE = _analysis_parameters._BAND_RE
_BARE_NUMBER_RE = _analysis_parameters._BARE_NUMBER_RE
_DISTANCE_RE = _analysis_parameters._DISTANCE_RE
_END_CAPS = _analysis_parameters._END_CAPS
_JOIN_STYLES = _analysis_parameters._JOIN_STYLES
_JOIN_TYPES = _analysis_parameters._JOIN_TYPES
_OPERATIONS = _analysis_parameters._OPERATIONS
_PREDICATES = _analysis_parameters._PREDICATES
_RESAMPLING = _analysis_parameters._RESAMPLING
_ROLE_HINTS = _analysis_parameters._ROLE_HINTS
_SETTING_KEYS = _analysis_parameters._SETTING_KEYS
_STAT_ALIASES = _analysis_parameters._STAT_ALIASES
_STAT_ORDER = _analysis_parameters._STAT_ORDER
_UNSUPPORTED_DISTANCE_RE = _analysis_parameters._UNSUPPORTED_DISTANCE_RE
ANALYSIS_ALGO_ID = _analysis_parameters.ANALYSIS_ALGO_ID
ANALYSIS_DISPLAY_NAME = _analysis_parameters.ANALYSIS_DISPLAY_NAME
MAX_BUFFER_METERS = _analysis_parameters.MAX_BUFFER_METERS
_as_bool = _analysis_parameters._as_bool
_is_bool = _analysis_parameters._is_bool
_is_uri = _analysis_parameters._is_uri
_merge_settings = _analysis_parameters._merge_settings
_same_value = _analysis_parameters._same_value
validate_analysis_paths = _analysis_parameters.validate_analysis_paths
validate_public_paths = _analysis_parameters.validate_public_paths
validate_input_paths = _analysis_parameters.validate_input_paths
validate_output_dir = _analysis_parameters.validate_output_dir
_assign_role = _analysis_roles._assign_role
_require_all_used = _analysis_roles._require_all_used
_role_value = _analysis_roles._role_value


def normalize_public_params(params: Mapping[str, Any]) -> dict[str, Any]:
    """Validate top-level ``gismap:analysis`` parameters without touching disk."""

    if not isinstance(params, Mapping):
        raise AnalysisPlanError(
            "gismap:analysis parameters must be a JSON object", code="INVALID_PARAMETER"
        )
    unknown = sorted(str(key) for key in params if str(key) not in _PUBLIC_KEYS)
    if unknown:
        raise AnalysisPlanError(
            f"Unknown gismap:analysis parameter(s): {unknown}",
            code="UNKNOWN_PARAMETER",
            details={
                "unknown": unknown,
                "supported": sorted(_PUBLIC_KEYS - {"output_path"}),
            },
        )
    if "output_path" in params:
        raise AnalysisPlanError(
            "gismap:analysis uses output_dir; do not pass output_path",
            code="INVALID_PARAMETER", details={"field": "output_path"},
        )

    request = params.get("request")
    goal = params.get("goal")
    if isinstance(request, Mapping):
        if goal is not None:
            raise AnalysisPlanError(
                "Provide either a structured goal object or request text, not both "
                "objects",
                code="CONFLICTING_SETTINGS",
            )
        goal = request
        request = None
    if request is not None and not isinstance(request, str):
        raise AnalysisPlanError(
            "request must be a text string",
            code="INVALID_PARAMETER",
            details={"field": "request"},
        )
    if isinstance(request, str) and not request.strip():
        request = None
    if goal is not None and not isinstance(goal, (str, Mapping)):
        raise AnalysisPlanError(
            "goal must be a text string or an object",
            code="INVALID_PARAMETER",
            details={"field": "goal"},
        )
    if isinstance(goal, str) and not goal.strip():
        goal = None
    if request is None and goal is None:
        raise AnalysisPlanError(
            "Provide a Chinese/English 'request' or a structured 'goal'",
            code="MISSING_PARAMETER",
            details={"supported_goals": list(SUPPORTED_GOALS)},
        )

    execute, make_map = _execution_flags(params)

    max_steps = DEFAULT_MAX_STEPS
    if "max_steps" in params:
        max_steps = _as_int(
            params["max_steps"], "max_steps", minimum=1, maximum=MAX_STEPS
        )

    options = _public_options(params)

    return {
        "request": request, "goal": goal,
        "inputs_raw": params.get("inputs"), "output_dir_raw": params.get("output_dir"),
        "recipe_dir": params.get("recipe_dir"),
        "recipe_input_root": params.get("recipe_input_root"),
        "execute": execute, "make_map": make_map,
        "max_steps": max_steps, "options": options,
    }


# ---------------------------------------------------------------------------
# Input metadata
# ---------------------------------------------------------------------------


def _normalise_input_meta(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise AnalysisPlanError(
            f"inputs[{index}] metadata must be an object",
            code="INVALID_INPUT_METADATA",
        )
    path = raw.get("path")
    if not isinstance(path, str) or not path or not Path(path).is_absolute():
        raise AnalysisPlanError(
            f"inputs[{index}] metadata has no absolute path",
            code="INVALID_INPUT_METADATA",
            details={"index": index, "path": path},
        )
    layer_type = str(raw.get("layer_type") or "").strip().lower()
    if layer_type not in {"vector", "raster"}:
        raise AnalysisPlanError(
            f"inputs[{index}] has unsupported layer_type {layer_type!r}",
            code="UNSUPPORTED_INPUT_TYPE",
            details={"index": index, "layer_type": layer_type},
        )
    geometry = str(raw.get("geometry_class") or raw.get("geometry_type") or "").lower()
    crs = raw.get("crs") if isinstance(raw.get("crs"), Mapping) else {}
    bbox = raw.get("bbox") if isinstance(raw.get("bbox"), Mapping) else {}
    bbox_lonlat = raw.get("bbox_lonlat")
    if not (
        isinstance(bbox_lonlat, (list, tuple))
        and len(bbox_lonlat) == 4
        and all(
            isinstance(value, (int, float)) and math.isfinite(float(value))
            for value in bbox_lonlat
        )
    ):
        bbox_lonlat = None
    elif float(bbox_lonlat[0]) > float(bbox_lonlat[2]) or float(bbox_lonlat[1]) > float(
        bbox_lonlat[3]
    ):
        bbox_lonlat = None
    invalid = raw.get("invalid_geometry_count")
    try:
        invalid = int(invalid) if invalid is not None else None
    except (TypeError, ValueError):
        invalid = None
    band_count = raw.get("band_count")
    try:
        band_count = int(band_count) if band_count is not None else None
    except (TypeError, ValueError):
        band_count = None
    feature_count = raw.get("feature_count")
    try:
        feature_count = int(feature_count) if feature_count is not None else None
    except (TypeError, ValueError):
        feature_count = None
    return {
        "path": str(Path(path).resolve()),
        "name": str(raw.get("name") or Path(path).stem),
        "layer_type": layer_type,
        "geometry_class": geometry,
        "geometry_category": _geometry_category(geometry),
        "crs": dict(crs),
        "bbox": dict(bbox),
        "bbox_lonlat": list(bbox_lonlat) if bbox_lonlat is not None else None,
        "invalid_geometry_count": invalid,
        "band_count": band_count,
        "feature_count": feature_count,
        "fields": list(raw.get("fields") or []),
        "band_count_known": raw.get("band_count") is not None,
    }


def _input_crs_authid(item: Mapping[str, Any]) -> str:
    crs = item.get("crs") or {}
    authid = normalize_authid(crs.get("authid"))
    if not authid:
        authid = normalize_authid(crs.get("description"))
    return authid


def choose_target_crs(
    inputs: Sequence[Mapping[str, Any]],
    *,
    explicit: Any = None,
    zone_width: int = 3,
    easting_convention: str = "zone",
) -> dict[str, Any]:
    """Pick a projected, metre-based target CRS and record why."""

    missing: list[dict[str, Any]] = []
    for index, item in enumerate(inputs):
        crs = item.get("crs") or {}
        authid = _input_crs_authid(item)
        if not crs.get("valid") or not authid:
            missing.append(
                {"index": index, "path": item["path"], "authid": authid or None}
            )
    if missing:
        raise AnalysisPlanError(
            "Every input needs a valid coordinate reference system before analysis",
            code="MISSING_INPUT_CRS",
            details={"inputs": missing},
        )

    if explicit is not None:
        return _explicit_crs(explicit)

    authids = {_input_crs_authid(item) for item in inputs}
    all_projected = all(
        (item.get("crs") or {}).get("is_geographic") is False for item in inputs
    )
    all_metres = all(
        (item.get("crs") or {}).get("is_meters") is not False for item in inputs
    )
    if len(authids) == 1 and all_projected and all_metres:
        authid = next(iter(authids))
        return {
            "authid": authid,
            "source": "shared",
            "reason": (
                f"All inputs share projected CRS {authid}; no reprojection is needed "
                "and "
                "map units are preserved."
            ),
            "recommendation": None,
        }

    bboxes = [item.get("bbox_lonlat") for item in inputs]
    if any(bbox is None for bbox in bboxes):
        raise AnalysisPlanError(
            "Inputs use different or geographic CRS and their combined extent could "
            "not be "
            "determined; pass an explicit projected crs such as EPSG:4526",
            code="CRS_RECOMMENDATION_FAILED",
            details={
                "input_crs": sorted(authids),
                "missing_bbox_lonlat": [
                    index for index, bbox in enumerate(bboxes) if bbox is None
                ],
            },
        )
    union = [
        min(float(bbox[0]) for bbox in bboxes),
        min(float(bbox[1]) for bbox in bboxes),
        max(float(bbox[2]) for bbox in bboxes),
        max(float(bbox[3]) for bbox in bboxes),
    ]
    recommendation = recommend_projected_crs(
        union, zone_width=zone_width, easting_convention=easting_convention
    )
    if recommendation is None:
        raise AnalysisPlanError(
            "No projected CRS could be recommended from the combined input extent; "
            "pass an "
            "explicit crs such as EPSG:4526",
            code="CRS_RECOMMENDATION_FAILED",
            details={"bbox_lonlat": union, "zone_width": zone_width},
        )
    return {
        "authid": recommendation["authid"],
        "source": "recommended",
        "reason": (
            f"Inputs use different or geographic CRS; {recommendation['authid']} "
            f"({recommendation.get('name') or 'projected CRS'}) was recommended from "
            "the "
            "combined extent to keep metre units "
            f"(method {recommendation.get('method') or 'recommended'})."
        ),
        "recommendation": recommendation,
    }


# ---------------------------------------------------------------------------
# Plan construction
# ---------------------------------------------------------------------------


class _OutputNamer:
    def __init__(self, output_dir: str) -> None:
        self.directory = Path(output_dir)
        self.counter = 0
        self.used: set[str] = set()

    def next(self, name: str, suffix: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("._-") or "step"
        self.counter += 1
        candidate = self.directory / f"{self.counter:02d}_{safe}{suffix}"
        while os.path.normcase(os.path.abspath(str(candidate))) in self.used:
            self.counter += 1
            candidate = self.directory / f"{self.counter:02d}_{safe}{suffix}"
        if candidate.exists():
            raise AnalysisPlanError(
                f"Planned output already exists: {candidate}",
                code="OUTPUT_EXISTS",
                details={"path": str(candidate)},
            )
        self.used.add(os.path.normcase(os.path.abspath(str(candidate))))
        return str(candidate)


def _step_id_factory():
    used: set[str] = set()

    def make(base: str) -> str:
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        return candidate

    return make


def _suffix_for(meta: Mapping[str, Any]) -> str:
    return ".tif" if meta["layer_type"] == "raster" else ".gpkg"


def _role_needs_reproject(meta: Mapping[str, Any], target: str) -> bool:
    return _input_crs_authid(meta) != target


def _input_summary(inspected: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for item in inspected:
        field_names: list[str] = []
        for field in item.get("fields") or []:
            name = field.get("name") if isinstance(field, Mapping) else None
            if isinstance(name, str) and name:
                field_names.append(name)
            if len(field_names) >= 50:
                break
        summary.append(
            {
                "path": item["path"],
                "name": item["name"],
                "layer_type": item["layer_type"],
                "geometry_class": item.get("geometry_class") or None,
                "crs": _input_crs_authid(item) or None,
                "feature_count": item.get("feature_count"),
                "band_count": item.get("band_count"),
                "field_names": field_names,
                "bbox": item.get("bbox") or {},
                "invalid_geometry_count": item.get("invalid_geometry_count"),
            }
        )
    return summary


def _main_analysis(
    kind, namer, inspected, roles, role_paths, role_metas,
    target_crs, settings, next_step_id, fix_enabled,
):
    """Plan the requested operation after input preparation."""
    main_steps: list[dict[str, Any]] = []
    primary_output: str | None = None
    if kind == "reproject":
        primary_output = _plan_reproject(
            namer,
            inspected,
            roles,
            role_paths,
            target_crs,
            settings,
            main_steps,
            next_step_id,
        )
    elif kind == "buffer":
        primary_output = _plan_buffer(
            namer, role_paths, settings, main_steps, next_step_id
        )
    elif kind in {"clip", "proximity_clip"}:
        primary_output = _plan_clip(
            role_paths, kind, namer, settings, main_steps, next_step_id, fix_enabled
        )
    elif kind in {"overlay", "proximity_overlay"}:
        primary_output = _plan_overlay(
            role_paths, kind, namer, settings, main_steps, next_step_id, fix_enabled
        )
    elif kind == "zonal_statistics":
        primary_output = _plan_zonal(
            role_metas, settings, namer, main_steps, next_step_id, role_paths
        )
    elif kind == "spatial_join":
        primary_output = _plan_join(
            namer, role_paths, settings, main_steps, next_step_id
        )
    return main_steps, primary_output


def build_plan(
    *,
    request: Any,
    goal: Any,
    inputs: Sequence[Mapping[str, Any]],
    output_dir: str,
    options: Mapping[str, Any] | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Turn inspected inputs and an intent into a bounded, executable plan."""

    inspected = _inspect_plan_inputs(output_dir, inputs)

    text, kind, settings, warnings, assumptions = _normalise_intent(
        request, goal, options or {}
    )
    settings, setting_warnings, setting_assumptions = _normalise_settings(
        settings, text=text, kind=kind
    )
    warnings.extend(setting_warnings)
    assumptions.extend(setting_assumptions)

    if settings.get("crs") is not None:
        settings["crs"] = str(settings["crs"]).strip()
    crs_choice = choose_target_crs(
        inspected,
        explicit=settings.get("crs"),
        zone_width=int(settings.get("zone_width") or 3),
        easting_convention=str(settings.get("easting_convention") or "zone"),
    )
    target_crs = crs_choice["authid"]

    roles = _resolve_roles(kind, inspected, settings, assumptions)
    _check_role_inputs(roles, inspected, kind)

    namer = _OutputNamer(output_dir)
    next_step_id = _step_id_factory()
    steps: list[dict[str, Any]] = []
    role_paths = {role: inspected[index]["path"] for role, index in roles.items()}
    role_metas = {role: inspected[index] for role, index in roles.items()}
    reprojected: list[dict[str, Any]] = []
    repaired: list[dict[str, Any]] = []

    _plan_reprojections(
        role_metas,
        target_crs,
        namer,
        role_paths,
        settings,
        steps,
        next_step_id,
        reprojected,
        warnings,
    )

    fix_enabled = _plan_repairs(
        settings, role_metas, warnings, namer, steps, next_step_id, role_paths, repaired
    )

    main_steps, primary_output = _main_analysis(
        kind, namer, inspected, roles, role_paths, role_metas,
        target_crs, settings, next_step_id, fix_enabled,
    )
    steps.extend(main_steps)
    _check_plan_size(primary_output, kind, steps, max_steps)

    expected_outputs = [str(step["params"]["output_path"]) for step in steps]
    units = _plan_units(kind, target_crs)

    goal_text = text or _GOAL_LABELS[kind]
    plan = {
        "schema_version": 1,
        "goal": goal_text,
        "goal_kind": kind,
        "inputs": [item["path"] for item in inspected],
        "input_names": [item["name"] for item in inspected],
        "input_summary": _input_summary(inspected),
        "input_roles": {role: role_paths[role] for role in role_paths},
        "input_role_indexes": dict(roles),
        "crs": target_crs,
        "crs_reason": crs_choice["reason"],
        "crs_source": crs_choice["source"],
        "crs_recommendation": crs_choice.get("recommendation"),
        "steps": steps,
        "warnings": warnings,
        "assumptions": assumptions,
        "expected_outputs": expected_outputs,
        "primary_output": primary_output,
        "reprojected_inputs": reprojected,
        "repaired_geometries": repaired,
        "units": units,
        "settings": _plan_settings(settings),
    }
    _attach_decisions(
        plan, settings, crs_choice, inspected, capabilities=capabilities
    )
    _assert_json_safe(plan)
    return plan


def _attach_decisions(
    plan, settings, crs_choice, inspected, *, capabilities=None
):
    plan["decision_records"] = build_planned_decisions(
        plan,
        settings=settings,
        setting_sources=settings.get("_setting_sources") or {},
        crs_choice=crs_choice,
        inspected=inspected,
    )
    suggested, next_meta = build_plan_next_steps(
        plan, inspected=inspected, capabilities=capabilities
    )
    plan["suggested_next_steps"] = suggested
    plan["next_steps_meta"] = next_meta


def _assert_json_safe(value: Any) -> None:
    import json

    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AnalysisPlanError(
            f"Internal planner produced a non JSON-safe plan: {exc}",
            code="INTERNAL_ERROR",
        ) from exc


def describe_supported_goals() -> list[str]:
    """Return the discoverable goal names (used by docs/tests)."""

    return list(SUPPORTED_GOALS)


def _explicit_crs(explicit):
    if not isinstance(explicit, str) or not explicit.strip():
        raise AnalysisPlanError(
            "crs must be an authority code such as EPSG:4526",
            code="INVALID_TARGET_CRS",
            details={"crs": explicit},
        )
    text = explicit.strip()
    if text.isdigit():
        authid = f"EPSG:{text}"
    else:
        authid = normalize_authid(text)
    if not re.match(r"^[A-Z]+:\d+$", authid):
        raise AnalysisPlanError(
            "crs must be an authority code such as EPSG:4526",
            code="INVALID_TARGET_CRS",
            details={"crs": explicit},
        )
    if is_geographic_authid(authid):
        raise AnalysisPlanError(
            "The target CRS must be projected; a geographic CRS would make metres and "
            "areas meaningless",
            code="GEOGRAPHIC_TARGET_CRS",
            details={"crs": authid},
        )
    return {
        "authid": authid,
        "source": "explicit",
        "reason": (
            "Explicit crs setting preserved; analysis requires a projected, "
            "metre-based target CRS."
        ),
        "recommendation": None,
    }


def _plan_reproject(
    namer, inspected, roles, role_paths, target_crs, settings, main_steps, next_step_id
):
    output = namer.next("reprojected", _suffix_for(inspected[roles["input"]]))
    params = {
        "input_path": role_paths["input"],
        "target_crs": target_crs,
        "output_path": output,
    }
    if inspected[roles["input"]]["layer_type"] == "raster":
        params["resampling"] = settings.get("resampling") or "nearest"
    main_steps.append(
        {"id": next_step_id("reproject"), "action": "reproject_layer", "params": params}
    )
    return output


def _plan_buffer(namer, role_paths, settings, main_steps, next_step_id):
    output = namer.next("buffer", ".gpkg")
    params = {
        "input_path": role_paths["features"],
        "distance_m": settings["distance_m"],
        "segments": settings.get("segments", 5),
        "dissolve": bool(settings.get("dissolve", False)),
        "auto_reproject": False,
        "output_path": output,
    }
    if settings.get("end_cap_style"):
        params["end_cap_style"] = settings["end_cap_style"]
    if settings.get("join_style"):
        params["join_style"] = settings["join_style"]
    main_steps.append(
        {"id": next_step_id("buffer"), "action": "buffer_layer", "params": params}
    )
    return output


def _plan_clip(
    role_paths, kind, namer, settings, main_steps, next_step_id, fix_enabled
):
    feature_path = role_paths["features"]
    if kind == "proximity_clip":
        buffer_output = namer.next("buffer", ".gpkg")
        buffer_params = {
            "input_path": feature_path,
            "distance_m": settings["distance_m"],
            "segments": settings.get("segments", 5),
            "dissolve": bool(settings.get("dissolve", False)),
            "auto_reproject": False,
            "output_path": buffer_output,
        }
        if settings.get("end_cap_style"):
            buffer_params["end_cap_style"] = settings["end_cap_style"]
        if settings.get("join_style"):
            buffer_params["join_style"] = settings["join_style"]
        main_steps.append(
            {
                "id": next_step_id("buffer"),
                "action": "buffer_layer",
                "params": buffer_params,
            }
        )
        feature_path = buffer_output
    output = namer.next("clip", ".gpkg")
    main_steps.append(
        {
            "id": next_step_id("clip"),
            "action": "clip_layer",
            "params": {
                "input_path": feature_path,
                "mask_path": role_paths["mask"],
                "auto_fix_geometries": fix_enabled,
                "output_path": output,
            },
        }
    )
    return output


def _plan_overlay(
    role_paths, kind, namer, settings, main_steps, next_step_id, fix_enabled
):
    feature_path = role_paths["features"]
    if kind == "proximity_overlay":
        buffer_output = namer.next("buffer", ".gpkg")
        buffer_params = {
            "input_path": feature_path,
            "distance_m": settings["distance_m"],
            "segments": settings.get("segments", 5),
            "dissolve": bool(settings.get("dissolve", False)),
            "auto_reproject": False,
            "output_path": buffer_output,
        }
        if settings.get("end_cap_style"):
            buffer_params["end_cap_style"] = settings["end_cap_style"]
        if settings.get("join_style"):
            buffer_params["join_style"] = settings["join_style"]
        main_steps.append(
            {
                "id": next_step_id("buffer"),
                "action": "buffer_layer",
                "params": buffer_params,
            }
        )
        feature_path = buffer_output
    output = namer.next(
        "overlay" if kind == "overlay" else "buffer_overlay", ".gpkg"
    )
    params = {
        "input_path": feature_path,
        "operation": settings.get("operation", "intersection"),
        "auto_fix_geometries": fix_enabled,
        "output_path": output,
    }
    if params["operation"] != "dissolve":
        params["overlay_path"] = role_paths["overlay"]
    if settings.get("dissolve_fields"):
        params["dissolve_fields"] = settings["dissolve_fields"]
    main_steps.append(
        {"id": next_step_id("overlay"), "action": "overlay_layers", "params": params}
    )
    return output


def _plan_zonal(role_metas, settings, namer, main_steps, next_step_id, role_paths):
    raster_meta = role_metas["raster"]
    band = int(settings.get("band", 1))
    known_bands = raster_meta.get("band_count")
    if known_bands is not None and band > int(known_bands):
        raise AnalysisPlanError(
            f"band {band} does not exist; the raster has {known_bands} band(s)",
            code="INVALID_BAND",
            details={"band": band, "band_count": int(known_bands)},
        )
    output = namer.next("zonal", ".gpkg")
    main_steps.append(
        {
            "id": next_step_id("zonal"),
            "action": "zonal_statistics",
            "params": {
                "polygon_path": role_paths["polygons"],
                "raster_path": role_paths["raster"],
                "band": band,
                "statistics": settings.get("statistics", ["mean"]),
                "column_prefix": settings.get("column_prefix", "z_"),
                "output_path": output,
            },
        }
    )
    return output


def _plan_join(namer, role_paths, settings, main_steps, next_step_id):
    output = namer.next("join", ".gpkg")
    params = {
        "input_path": role_paths["target"],
        "join_path": role_paths["join"],
        "predicate": settings.get("predicate", "intersects"),
        "join_type": settings.get("join_type", "one_to_many"),
        "prefix": settings.get("prefix", "joined_"),
        "discard_nonmatching": bool(settings.get("discard_nonmatching", False)),
        "output_path": output,
    }
    if settings.get("fields_to_copy"):
        params["fields_to_copy"] = settings["fields_to_copy"]
    main_steps.append(
        {"id": next_step_id("join"), "action": "spatial_join", "params": params}
    )
    return output


def _plan_reprojections(
    role_metas,
    target_crs,
    namer,
    role_paths,
    settings,
    steps,
    next_step_id,
    reprojected,
    warnings,
):
    # 1) Align every role to the target CRS on a copy. ------------------------
    for role, meta in role_metas.items():
        if not _role_needs_reproject(meta, target_crs):
            continue
        suffix = _suffix_for(meta)
        output = namer.next(f"{role}_reproject", suffix)
        params: dict[str, Any] = {
            "input_path": role_paths[role],
            "target_crs": target_crs,
            "output_path": output,
        }
        if meta["layer_type"] == "raster":
            params["resampling"] = settings.get("resampling") or "nearest"
        steps.append(
            {
                "id": next_step_id(f"reproject_{role}"),
                "action": "reproject_layer",
                "params": params,
            }
        )
        reprojected.append(
            {
                "role": role,
                "input": role_paths[role],
                "from_crs": _input_crs_authid(meta),
                "to_crs": target_crs,
                "output": output,
            }
        )
        warnings.append(
            f"Input '{meta['name']}' ({_input_crs_authid(meta)}) will be reprojected "
            "to "
            f"{target_crs} on a copy; the original file is never modified."
        )
        role_paths[role] = output


def _plan_repairs(
    settings, role_metas, warnings, namer, steps, next_step_id, role_paths, repaired
):
    # 2) Repair invalid geometries on copies, with a post-check. --------------
    fix_enabled = bool(settings.get("fix_geometries", True))
    for role, meta in role_metas.items():
        invalid = meta.get("invalid_geometry_count")
        if meta["layer_type"] != "vector" or not invalid:
            continue
        if not fix_enabled:
            warnings.append(
                f"Input '{meta['name']}' reports {invalid} invalid geometr"
                f"{'y' if int(invalid) == 1 else 'ies'} and automatic repair is "
                "disabled; "
                "overlay or clip may refuse to run."
            )
            continue
        output = namer.next(f"{role}_fixed", ".gpkg")
        steps.append(
            {
                "id": next_step_id(f"fix_{role}"),
                "action": "fix_geometries",
                "params": {"input_path": role_paths[role], "output_path": output},
            }
        )
        repaired.append(
            {
                "role": role,
                "input": role_paths[role],
                "invalid_before": int(invalid),
                "output": output,
            }
        )
        warnings.append(
            f"Input '{meta['name']}' reports {invalid} invalid geometr"
            f"{'y' if int(invalid) == 1 else 'ies'}; they will be repaired on a copy "
            "before "
            f"the analysis and checked again afterwards."
        )
        role_paths[role] = output
    return fix_enabled


def _inspect_plan_inputs(output_dir, inputs):
    if not isinstance(output_dir, str) or not os.path.isabs(output_dir):
        raise AnalysisPlanError(
            "output_dir must be a validated absolute directory",
            code="INVALID_OUTPUT_DIR",
            details={"output_dir": output_dir},
        )
    if len(inputs) == 0:
        raise AnalysisPlanError(
            "At least one input dataset is required",
            code="MISSING_PARAMETER",
            details={"field": "inputs"},
        )
    if len(inputs) > MAX_INPUTS:
        raise AnalysisPlanError(
            f"At most {MAX_INPUTS} inputs are supported",
            code="TOO_MANY_INPUTS",
            details={"max_inputs": MAX_INPUTS, "count": len(inputs)},
        )
    inspected = [
        _normalise_input_meta(item, index) for index, item in enumerate(inputs)
    ]
    return inspected


def _check_role_inputs(roles, inspected, kind):
    for role, index in roles.items():
        if inspected[index]["layer_type"] == "raster" and kind in {
            "buffer",
            "clip",
            "proximity_clip",
            "overlay",
            "proximity_overlay",
            "spatial_join",
        }:
            raise AnalysisPlanError(
                f"The {role} role must be a vector layer for {kind}",
                code="ROLE_MISMATCH",
                details={"role": role, "path": inspected[index]["path"]},
            )


def _check_plan_size(primary_output, kind, steps, max_steps):
    if primary_output is None:
        raise AnalysisPlanError(
            "The planner produced no analysis output",
            code="INVALID_ANALYSIS_REQUEST",
            details={"goal_kind": kind},
        )
    if len(steps) > max_steps:
        raise AnalysisPlanError(
            f"The plan needs {len(steps)} steps but max_steps is {max_steps}",
            code="STEP_BUDGET_EXCEEDED",
            details={
                "planned_steps": len(steps),
                "max_steps": max_steps,
                "actions": [step["action"] for step in steps],
            },
        )


def _plan_settings(settings):
    return {
        key: settings[key]
        for key in (
            "distance_m",
            "statistics",
            "band",
            "operation",
            "segments",
            "dissolve",
            "fix_geometries",
            "column_prefix",
            "predicate",
            "join_type",
            "prefix",
            "fields_to_copy",
            "discard_nonmatching",
            "zone_width",
            "easting_convention",
            "resampling",
            "style",
            "upstream",
        )
        if key in settings
    }


def _plan_units(kind, target_crs):
    units: dict[str, str] = {}
    if kind in {"buffer", "proximity_clip", "proximity_overlay"}:
        units["distance"] = "metres"
        units["distance_source"] = "explicit_setting_or_request_text"
    if kind == "zonal_statistics":
        units["raster_value"] = "raster stored units (not converted)"
    units["crs"] = target_crs
    return units
