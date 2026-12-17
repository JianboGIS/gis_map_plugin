"""Versioned, traceable decision records for ``gismap:analysis`` (0.9.0 B01).

Pure-Python module (no PyQGIS imports) used by ``analysis_planner``,
``analysis_engine``, and ``analysis_delivery``.  Tracks planned vs actual
values, evidence sources (``actual_execution``, ``user_declared``,
``rule_recommended``, ``unknown``), applicability bounds, execution events,
unverified items, and step execution status without guessing completion.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from gismap_mcp.qgis_worker.analysis_reconcile import (
    DECISION_RULE_VERSION as DECISION_RULE_VERSION,
    DECISION_SCHEMA_VERSION as DECISION_SCHEMA_VERSION,
    DECISION_SOURCES as DECISION_SOURCES,
    _compute_fingerprint as compute_context_fingerprint,
    _json_safe,
    _make_record,
    assemble_decision_bundle,
    finalize_decision_records as finalize_decision_records,
    summarize_decision_bundle as summarize_decision_bundle,
)

STEP_STATUSES = ("completed", "failed", "not_executed", "measured", "unverified")


def _input_crs(item: Mapping[str, Any]) -> str | None:
    crs = item.get("crs")
    if isinstance(crs, Mapping):
        authid = crs.get("authid") or crs.get("description")
        return str(authid) if authid else None
    return str(crs) if isinstance(crs, str) and crs else None


def _combined_bbox_lonlat(inspected: Sequence[Mapping[str, Any]]) -> list[float] | None:
    boxes = [
        item.get("bbox_lonlat")
        for item in inspected
        if isinstance(item.get("bbox_lonlat"), (list, tuple))
        and len(item.get("bbox_lonlat")) == 4
    ]
    if not boxes or len(boxes) != len(inspected):
        return None
    return [
        round(min(float(b[0]) for b in boxes), 6),
        round(min(float(b[1]) for b in boxes), 6),
        round(max(float(b[2]) for b in boxes), 6),
        round(max(float(b[3]) for b in boxes), 6),
    ]


def _data_semantics_tag(item: Mapping[str, Any]) -> str:
    ltype = str(item.get("layer_type") or "unknown").lower()
    if ltype == "raster":
        bands = item.get("band_count")
        return f"raster:{bands}band" if bands is not None else "raster:unknown_bands"
    geom = str(
        item.get("geometry_category") or item.get("geometry_class") or "unknown"
    ).lower()
    return f"vector:{geom}"


def build_context_applicability(
    *,
    goal_kind: str | None,
    inspected: Sequence[Mapping[str, Any]],
    target_crs: str | None,
    units: Mapping[str, Any] | None = None,
    rule_version: str = DECISION_RULE_VERSION,
) -> dict[str, Any]:
    """Build the applicability context binding decisions to data & study extent."""

    signatures = [
        {
            "name": item.get("name"),
            "layer_type": item.get("layer_type"),
            "geometry_category": item.get("geometry_category") or None,
            "data_semantics": _data_semantics_tag(item),
            "source_crs": _input_crs(item),
            "bbox_lonlat": item.get("bbox_lonlat"),
            "band_count": item.get("band_count"),
        }
        for item in inspected
    ]
    return _json_safe(
        {
            "rule_version": rule_version,
            "goal_kind": goal_kind,
            "target_crs": target_crs,
            "units": dict(units or {}),
            "extent_lonlat": _combined_bbox_lonlat(inspected),
            "input_signatures": signatures,
            "note": (
                "Decisions and rationales apply only when data semantics, "
                "study extent, units, source/target CRS, goal, and rule_version match."
            ),
        }
    )


def _boxes_match(left: Any, right: Any, tol: float = 1e-5) -> bool:
    if left is None and right is None:
        return True
    if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
        return False
    if len(left) != 4 or len(right) != 4:
        return False
    return all(abs(float(a) - float(b)) <= tol for a, b in zip(left, right))


def _validate_reuse_evidence(
    prior: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
    *,
    require_full_prior: bool,
) -> list[str]:
    """Fail-closed check ensuring required provenance bounds exist in both contexts."""

    missing: list[str] = []
    if not isinstance(prior, Mapping) or not prior:
        return ["missing_prior_context"]
    if not isinstance(current, Mapping) or not current:
        return ["missing_current_context"]
    required_current = (
        "rule_version",
        "goal_kind",
        "target_crs",
        "units",
        "extent_lonlat",
        "input_signatures",
    )
    for key in required_current:
        val = current.get(key)
        if val is None or (isinstance(val, (dict, list, str)) and not val):
            missing.append(f"missing_current_{key}")
    if require_full_prior:
        for key in required_current:
            val = prior.get(key)
            if val is None or (isinstance(val, (dict, list, str)) and not val):
                missing.append(f"missing_prior_{key}")
    elif not any(
        prior.get(k) not in (None, {}, [])
        for k in (
            "extent_lonlat",
            "layer_types",
            "data_semantics",
            "source_crs",
            "units",
            "target_crs",
        )
    ):
        missing.append("missing_prior_applicability_bounds")
    return missing


def _compare_unit_maps(left: Any, right: Any) -> bool:
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    if not left or not right:
        return False
    return dict(left) == dict(right)


def _shared_context_mismatches(
    prior: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    require_full_prior: bool,
) -> list[str]:
    mismatches = _validate_reuse_evidence(
        prior, current, require_full_prior=require_full_prior
    )
    if mismatches:
        return mismatches
    for key, label in (
        ("rule_version", "rule_version_changed"),
        ("goal_kind", "goal_kind_changed"),
        ("target_crs", "target_crs_changed"),
    ):
        if prior.get(key) != current.get(key):
            if require_full_prior or prior.get(key) is not None:
                mismatches.append(label)
    if require_full_prior or "units" in prior:
        if not _compare_unit_maps(prior.get("units"), current.get("units")):
            mismatches.append("units_changed")
    if require_full_prior or "extent_lonlat" in prior:
        if not _boxes_match(prior.get("extent_lonlat"), current.get("extent_lonlat")):
            mismatches.append("extent_lonlat_changed")

    curr_sigs = list(current.get("input_signatures") or [])
    if require_full_prior:
        prior_sigs = list(prior.get("input_signatures") or [])
        if len(prior_sigs) != len(curr_sigs):
            mismatches.append("input_count_changed")
        else:
            for idx, (left, right) in enumerate(zip(prior_sigs, curr_sigs)):
                if left.get("layer_type") != right.get("layer_type"):
                    mismatches.append(f"input[{idx}].data_type_changed")
                if left.get("data_semantics") != right.get("data_semantics"):
                    mismatches.append(f"input[{idx}].data_semantics_changed")
                if left.get("source_crs") != right.get("source_crs"):
                    mismatches.append(f"input[{idx}].source_crs_changed")
                if not _boxes_match(left.get("bbox_lonlat"), right.get("bbox_lonlat")):
                    mismatches.append(f"input[{idx}].extent_changed")
    else:
        for app_key, sig_key, label in (
            ("layer_types", "layer_type", "data_type_changed"),
            ("data_semantics", "data_semantics", "data_semantics_changed"),
            ("source_crs", "source_crs", "source_crs_changed"),
        ):
            if app_key in prior and list(prior.get(app_key) or []) != [
                s.get(sig_key) for s in curr_sigs
            ]:
                mismatches.append(label)
    return mismatches


def compare_decision_contexts(
    prior: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[str, Any]:
    """Check whether prior decisions/cache remain valid under a new context."""

    mismatches = _shared_context_mismatches(prior, current, require_full_prior=True)
    return {
        "reusable": not mismatches,
        "mismatches": mismatches,
        "prior_fingerprint": compute_context_fingerprint(prior) if prior else None,
        "current_fingerprint": compute_context_fingerprint(current)
        if current
        else None,
    }


def can_reuse_decision(
    record: Mapping[str, Any], current_context: Mapping[str, Any]
) -> tuple[bool, list[str]]:
    """Verify whether a single decision record is applicable to ``current_context``."""

    applicable = record.get("applicable_when") if isinstance(record, Mapping) else None
    if not isinstance(applicable, Mapping) or not applicable:
        return False, ["missing_applicability_bounds"]
    reasons = _shared_context_mismatches(
        applicable, current_context, require_full_prior=False
    )
    return not reasons, reasons


def _upstream_for_input(
    upstream: Any, index: int, name: str
) -> Mapping[str, Any] | None:
    if isinstance(upstream, Sequence) and not isinstance(upstream, (str, bytes)):
        if index < len(upstream) and isinstance(upstream[index], Mapping):
            return upstream[index]
        return None
    if isinstance(upstream, Mapping):
        for key in (str(index), name):
            if isinstance(upstream.get(key), Mapping):
                return upstream[key]
        if any(
            k in upstream
            for k in ("resampling", "method", "source_crs", "value_unit", "note")
        ):
            return upstream
    return None


def _crs_alternatives(
    crs_choice: Mapping[str, Any], target_crs: str
) -> list[dict[str, Any]]:
    source = crs_choice.get("source")
    rec = crs_choice.get("recommendation") or {}
    if source == "explicit":
        return [
            {
                "option": "auto_cgcs2000_or_utm",
                "status": "overridden_by_user",
                "note": f"Caller explicitly declared target CRS {target_crs}.",
            }
        ]
    if source == "recommended" and rec:
        return [
            {
                "option": "explicit_crs",
                "status": "available",
                "note": (
                    "Caller may override with an explicit metric projected EPSG code "
                    f"(method used: {rec.get('method') or 'extent_rule'})."
                ),
            }
        ]
    return []


def _first_step_id(plan: Mapping[str, Any], action: str) -> str | None:
    for step in plan.get("steps") or []:
        if step.get("action") == action:
            return str(step.get("id"))
    return None


def _plan_crs_and_unit_records(
    plan: Mapping[str, Any],
    *,
    crs_choice: Mapping[str, Any],
    setting_sources: Mapping[str, str],
    applicability: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    target_crs = str(plan.get("crs") or "")
    crs_origin = (
        "user_declared"
        if crs_choice.get("source") == "explicit"
        else "rule_recommended"
    )
    records.append(
        _make_record(
            decision_id="dec_target_crs",
            step_id="plan:target_crs",
            category="crs",
            parameter="target_crs",
            planned=target_crs,
            actual=None,
            source=crs_origin,
            planned_source=crs_origin,
            reason=str(crs_choice.get("reason") or ""),
            evidence={
                "crs_source": crs_choice.get("source"),
                "recommendation": crs_choice.get("recommendation"),
                "zone_width": settings.get("zone_width"),
                "easting_convention": settings.get("easting_convention"),
            },
            alternatives=_crs_alternatives(crs_choice, target_crs),
            applicable_when={
                "rule_version": DECISION_RULE_VERSION,
                "goal_kind": plan.get("goal_kind"),
                "extent_lonlat": applicability.get("extent_lonlat"),
                "source_crs": [
                    sig.get("source_crs")
                    for sig in applicability.get("input_signatures") or []
                ],
                "units": dict(applicability.get("units") or {}),
                "target_crs": target_crs,
            },
        )
    )
    if "distance_m" in (plan.get("settings") or {}):
        dist_src = setting_sources.get("distance_m", "user_declared")
        records.append(
            _make_record(
                decision_id="dec_buffer_distance",
                step_id=_first_step_id(plan, "buffer_layer") or "plan:units",
                category="unit",
                parameter="distance_m",
                planned={"value": plan["settings"]["distance_m"], "unit": "metres"},
                actual=None,
                source=dist_src,
                planned_source=dist_src,
                reason="Buffer distance parsed into metres for projected execution.",
                evidence={"declared_units": plan.get("units")},
                applicable_when={
                    "rule_version": DECISION_RULE_VERSION,
                    "goal_kind": plan.get("goal_kind"),
                    "units": dict(applicability.get("units") or {}),
                    "target_crs": target_crs,
                },
            )
        )
    return records


def _plan_single_step_records(
    step: Mapping[str, Any],
    *,
    setting_sources: Mapping[str, str],
    base_app: Mapping[str, Any],
    meta_by_path: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    step_id = str(step.get("id"))
    action = str(step.get("action"))
    params = dict(step.get("params") or {})
    src = "rule_recommended"
    if action == "reproject_layer" and setting_sources.get("crs") == "user_declared":
        src = "user_declared"
    elif (
        action == "buffer_layer"
        and setting_sources.get("distance_m") == "user_declared"
    ):
        src = "user_declared"
    records = [
        _make_record(
            decision_id=f"dec_step_{step_id}",
            step_id=step_id,
            category="algorithm_branch",
            parameter="algorithm_id",
            planned=action,
            actual=None,
            source=src,
            planned_source=src,
            reason=f"Planned handler action '{action}' for step '{step_id}'.",
            evidence={"planned_params": params},
            applicable_when=base_app,
        )
    ]
    if action == "reproject_layer" and "resampling" in params:
        res_src = setting_sources.get("resampling", "rule_recommended")
        in_meta = meta_by_path.get(str(params.get("input_path"))) or {}
        records.append(
            _make_record(
                decision_id=f"dec_resampling_{step_id}",
                step_id=step_id,
                category="resampling",
                parameter="resampling",
                planned=params["resampling"],
                actual=None,
                source=res_src,
                planned_source=res_src,
                reason=(
                    "Explicit resampling method declared by caller."
                    if res_src == "user_declared"
                    else "Default nearest-neighbour resampling selected by rule."
                ),
                evidence={"input_layer_type": in_meta.get("layer_type") or "raster"},
                alternatives=(
                    [
                        {
                            "option": "bilinear / cubic",
                            "status": "available",
                            "note": (
                                "Continuous rasters (e.g. DEM) may use bilinear/cubic; "
                                "categorical rasters should keep nearest/mode."
                            ),
                        }
                    ]
                    if res_src == "rule_recommended"
                    else []
                ),
                applicable_when={
                    **base_app,
                    "layer_types": [in_meta.get("layer_type") or "raster"],
                    "source_crs": [_input_crs(in_meta)],
                },
            )
        )
    if action == "fix_geometries":
        fix_src = setting_sources.get("fix_geometries", "rule_recommended")
        in_meta = meta_by_path.get(str(params.get("input_path"))) or {}
        records.append(
            _make_record(
                decision_id=f"dec_repair_{step_id}",
                step_id=step_id,
                category="geometry_repair",
                parameter="fix_geometries",
                planned={
                    "enabled": True,
                    "invalid_before": in_meta.get("invalid_geometry_count"),
                },
                actual=None,
                source=fix_src,
                planned_source=fix_src,
                reason="Invalid geometries found on inspection; copy repair planned.",
                applicable_when={**base_app, "layer_types": ["vector"]},
            )
        )
    return records


def _plan_input_upstream_records(
    idx: int, item: Mapping[str, Any], upstream_cfg: Any
) -> list[dict[str, Any]]:
    name = str(item.get("name") or f"input_{idx}")
    declared = _upstream_for_input(upstream_cfg, idx, name)
    input_step = f"input:{name}"
    in_app = {
        "rule_version": DECISION_RULE_VERSION,
        "layer_types": [item.get("layer_type")],
        "extent_lonlat": item.get("bbox_lonlat"),
        "source_crs": [_input_crs(item)],
    }
    records: list[dict[str, Any]] = []
    if declared is not None:
        records.append(
            _make_record(
                decision_id=f"dec_upstream_{idx}",
                step_id=input_step,
                category="upstream_provenance",
                parameter="upstream_method",
                planned=dict(declared),
                actual=dict(declared),
                source="user_declared",
                planned_source="user_declared",
                actual_source="user_declared",
                step_status="measured",
                reason=(
                    "Upstream provenance declared via options.upstream; "
                    "not independently verified from file headers."
                ),
                evidence={"input_path": item.get("path"), "declared": dict(declared)},
                applicable_when=in_app,
            )
        )
    else:
        records.append(
            _make_record(
                decision_id=f"dec_upstream_{idx}",
                step_id=input_step,
                category="upstream_provenance",
                parameter="upstream_method",
                planned=None,
                actual=None,
                source="unknown",
                planned_source="unknown",
                actual_source="unknown",
                step_status="unverified",
                reason=(
                    "Input dataset has no verifiable upstream processing or resampling "
                    "history; upstream method must stay unknown rather than inferred."
                ),
                evidence={
                    "input_path": item.get("path"),
                    "layer_type": item.get("layer_type"),
                },
                applicable_when=in_app,
                verification_required=True,
                warnings=[
                    f"Input '{name}' has unknown upstream provenance/resampling; "
                    "verify before publishing."
                ],
            )
        )
    if item.get("layer_type") == "raster":
        has_unit = bool(declared and declared.get("value_unit"))
        records.append(
            _make_record(
                decision_id=f"dec_raster_unit_{idx}",
                step_id=input_step,
                category="unit",
                parameter="raster_value_unit",
                planned=declared.get("value_unit") if has_unit else None,
                actual=declared.get("value_unit") if has_unit else None,
                source="user_declared" if has_unit else "unknown",
                planned_source="user_declared" if has_unit else "unknown",
                actual_source="user_declared" if has_unit else "unknown",
                step_status="measured" if has_unit else "unverified",
                reason=(
                    "Raster value unit declared via options.upstream."
                    if has_unit
                    else (
                        "Raster file does not declare physical value units; "
                        "left unknown."
                    )
                ),
                evidence={"input_path": item.get("path")},
                applicable_when=in_app,
                verification_required=not has_unit,
            )
        )
    return records


def build_planned_decisions(
    plan: Mapping[str, Any],
    *,
    settings: Mapping[str, Any],
    setting_sources: Mapping[str, str],
    crs_choice: Mapping[str, Any],
    inspected: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Create initial versioned decision records at plan time (zero disk writes)."""

    applicability = build_context_applicability(
        goal_kind=plan.get("goal_kind"),
        inspected=inspected,
        target_crs=plan.get("crs"),
        units=plan.get("units"),
    )
    records = _plan_crs_and_unit_records(
        plan,
        crs_choice=crs_choice,
        setting_sources=setting_sources,
        applicability=applicability,
        settings=settings,
    )
    meta_by_path = {str(item.get("path")): item for item in inspected}
    base_app = {
        "rule_version": DECISION_RULE_VERSION,
        "goal_kind": plan.get("goal_kind"),
        "extent_lonlat": applicability.get("extent_lonlat"),
        "units": dict(applicability.get("units") or {}),
        "target_crs": plan.get("crs"),
    }
    for step in plan.get("steps") or []:
        records.extend(
            _plan_single_step_records(
                step,
                setting_sources=setting_sources,
                base_app=base_app,
                meta_by_path=meta_by_path,
            )
        )
    for idx, item in enumerate(inspected):
        records.extend(
            _plan_input_upstream_records(idx, item, settings.get("upstream"))
        )

    explicit_style = settings.get("style")
    style_src = "user_declared" if isinstance(explicit_style, Mapping) else "unknown"
    records.append(
        _make_record(
            decision_id="dec_map_classification",
            step_id="delivery:map_styling",
            category="classification",
            parameter="style_classification",
            planned=dict(explicit_style)
            if isinstance(explicit_style, Mapping)
            else None,
            actual=None,
            source=style_src,
            planned_source=style_src,
            reason=(
                "Explicit map styling declared; awaiting map generation."
                if style_src == "user_declared"
                else (
                    "Map classification is determined only when make_map=true runs."
                )
            ),
            applicable_when={
                "rule_version": DECISION_RULE_VERSION,
                "goal_kind": plan.get("goal_kind"),
                "data_semantics": [
                    sig.get("data_semantics")
                    for sig in applicability.get("input_signatures") or []
                ],
                "extent_lonlat": applicability.get("extent_lonlat"),
            },
        )
    )
    return assemble_decision_bundle(
        plan=plan,
        records=records,
        applicability=applicability,
        execution_events=[
            {
                "step_id": str(step.get("id")),
                "planned_action": str(step.get("action")),
                "status": "not_executed",
                "actual_algorithm": None,
                "output_path": None,
                "reason": "plan_only",
            }
            for step in plan.get("steps") or []
        ],
        mode="plan",
    )


def build_step_execution_event(
    step: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    path: str,
    metrics: Mapping[str, Any],
    warnings: Sequence[str],
) -> dict[str, Any]:
    """Extract verifiable execution facts for one completed step."""

    action = str(step.get("action") or "")
    params = dict(step.get("params") or {})
    algo = (
        result.get("algorithm") if isinstance(result.get("algorithm"), Mapping) else {}
    )
    actual_algorithm = algo.get("id") or result.get("algorithm_used") or action

    geom_reports: list[dict[str, Any]] = []
    if action == "fix_geometries":
        geom_reports.append(
            {
                "label": "input",
                "checked": True,
                "invalid_before": result.get("invalid_geometries_before"),
                "invalid_after": result.get("invalid_geometries_after"),
                "repaired": bool(result.get("repaired_count")),
                "repaired_count": result.get("repaired_count"),
                "fix_algorithm": actual_algorithm,
            }
        )
    for key in ("input_geometry_report", "mask_geometry_report"):
        rep = result.get(key)
        if isinstance(rep, Mapping):
            geom_reports.append(dict(rep))
    for rep in result.get("geometry_reports") or []:
        if isinstance(rep, Mapping):
            geom_reports.append(dict(rep))

    alignments = {
        key: dict(result[key])
        for key in (
            "mask_alignment",
            "raster_alignment",
            "join_alignment",
            "overlay_alignment",
            "crs_guard",
        )
        if isinstance(result.get(key), Mapping)
    }
    effective = {
        key: (result[key] if result.get(key) is not None else params.get(key))
        for key in (
            "target_crs",
            "distance_m",
            "distance_unit",
            "resampling",
            "resampling_code",
            "band",
            "statistics",
            "operation",
            "predicate",
            "join_type",
        )
        if result.get(key) is not None or params.get(key) is not None
    }
    return _json_safe(
        {
            "step_id": str(step.get("id")),
            "planned_action": action,
            "status": "completed",
            "actual_algorithm": actual_algorithm,
            "elapsed_seconds": algo.get("elapsed_seconds"),
            "output_path": path,
            "effective_params": effective,
            "acceleration": result.get("acceleration"),
            "geometry_reports": geom_reports,
            "alignments": alignments,
            "metrics": dict(metrics),
            "warnings": list(warnings),
        }
    )


def build_failure_execution_events(
    plan: Mapping[str, Any],
    completed_events: Sequence[Mapping[str, Any]],
    *,
    failed_step_id: str,
    code: str,
    message: str,
    details: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Record completed, failed, and explicitly unexecuted remaining steps."""

    events = [dict(ev) for ev in completed_events]
    seen = {str(ev.get("step_id")) for ev in events}
    hit_failed = False
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        if sid in seen:
            continue
        action = str(step.get("action") or "")
        if sid == failed_step_id and not hit_failed:
            hit_failed = True
            events.append(
                _json_safe(
                    {
                        "step_id": sid,
                        "planned_action": action,
                        "status": "failed",
                        "actual_algorithm": None,
                        "output_path": None,
                        "error": {
                            "code": code,
                            "message": message,
                            "details": dict(details or {}),
                        },
                    }
                )
            )
        else:
            events.append(
                _json_safe(
                    {
                        "step_id": sid,
                        "planned_action": action,
                        "status": "not_executed",
                        "actual_algorithm": None,
                        "output_path": None,
                        "reason": (
                            f"Skipped after step '{failed_step_id}' failed ({code})."
                        ),
                        "blocked_by_step_id": failed_step_id,
                    }
                )
            )
    return events
