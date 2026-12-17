"""Reconcile planned ``gismap:analysis`` decisions with execution (0.9.0 B01)."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

DECISION_SCHEMA_VERSION = "0.9.0"
DECISION_RULE_VERSION = "gismap-analysis-rules-0.9.0"
DECISION_SOURCES = (
    "actual_execution",
    "user_declared",
    "rule_recommended",
    "unknown",
)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return str(value)


def _compute_fingerprint(applicability: Mapping[str, Any]) -> str:
    payload = json.dumps(
        _json_safe(dict(applicability)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _make_record(
    *,
    decision_id: str,
    step_id: str,
    category: str,
    parameter: str,
    planned: Any,
    actual: Any,
    source: str,
    planned_source: str | None = None,
    actual_source: str | None = None,
    step_status: str = "not_executed",
    diverged: bool = False,
    reason: str = "",
    evidence: Mapping[str, Any] | None = None,
    alternatives: Sequence[Mapping[str, Any]] = (),
    applicable_when: Mapping[str, Any] | None = None,
    verification_required: bool = False,
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    src = source if source in DECISION_SOURCES else "unknown"
    return _json_safe(
        {
            "decision_id": decision_id,
            "step_id": step_id,
            "category": category,
            "parameter": parameter,
            "planned": planned,
            "actual": actual,
            "diverged": bool(diverged),
            "step_status": step_status,
            "source": src,
            "planned_source": planned_source,
            "actual_source": actual_source,
            "reason": reason,
            "evidence": dict(evidence or {}),
            "alternatives": [dict(item) for item in alternatives],
            "applicable_when": dict(applicable_when or {}),
            "verification_required": bool(verification_required),
            "warnings": [str(w) for w in warnings if str(w).strip()],
            "rule_version": DECISION_RULE_VERSION,
        }
    )


def _fallback_applicability_from_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    sigs = [
        {
            "name": item.get("name"),
            "layer_type": item.get("layer_type"),
            "geometry_category": item.get("geometry_class"),
            "source_crs": item.get("crs"),
        }
        for item in plan.get("input_summary") or []
        if isinstance(item, Mapping)
    ]
    return _json_safe(
        {
            "rule_version": DECISION_RULE_VERSION,
            "goal_kind": plan.get("goal_kind"),
            "target_crs": plan.get("crs"),
            "units": dict(plan.get("units") or {}),
            "extent_lonlat": None,
            "input_signatures": sigs,
        }
    )


def _synthesise_planned_records(
    plan: Mapping[str, Any], applicability: Mapping[str, Any]
) -> list[dict[str, Any]]:
    crs_source = plan.get("crs_source")
    crs_origin = "user_declared" if crs_source == "explicit" else "rule_recommended"
    records = [
        _make_record(
            decision_id="dec_target_crs",
            step_id="plan:target_crs",
            category="crs",
            parameter="target_crs",
            planned=plan.get("crs"),
            actual=None,
            source=crs_origin,
            planned_source=crs_origin,
            reason=str(plan.get("crs_reason") or "Target CRS from analysis plan."),
            applicable_when={
                "rule_version": DECISION_RULE_VERSION,
                "goal_kind": plan.get("goal_kind"),
                "target_crs": plan.get("crs"),
            },
        )
    ]
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        action = str(step.get("action"))
        records.append(
            _make_record(
                decision_id=f"dec_step_{sid}",
                step_id=sid,
                category="algorithm_branch",
                parameter="algorithm_id",
                planned=action,
                actual=None,
                source="rule_recommended",
                planned_source="rule_recommended",
                reason=f"Planned action '{action}'.",
                evidence={"planned_params": dict(step.get("params") or {})},
            )
        )
    records.append(
        _make_record(
            decision_id="dec_map_classification",
            step_id="delivery:map_styling",
            category="classification",
            parameter="style_classification",
            planned=None,
            actual=None,
            source="unknown",
            planned_source="unknown",
            reason="Map classification pending execution.",
            applicable_when=applicability,
        )
    )
    return records


def _resolve_events(
    plan: Mapping[str, Any],
    execution_events: Sequence[Mapping[str, Any]] | None,
    results: Sequence[Mapping[str, Any]],
    failure: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    if execution_events:
        for ev in execution_events:
            if isinstance(ev, Mapping) and ev.get("step_id"):
                by_id[str(ev["step_id"])] = dict(ev)
    else:
        for res in results:
            if not isinstance(res, Mapping) or not res.get("id"):
                continue
            sid = str(res["id"])
            action = str(res.get("action") or "")
            by_id[sid] = {
                "step_id": sid,
                "planned_action": action,
                "status": "completed",
                "actual_algorithm": res.get("actual_algorithm") or action,
                "output_path": res.get("path"),
                "effective_params": dict(res.get("effective_params") or {}),
                "acceleration": res.get("acceleration"),
                "geometry_reports": list(res.get("geometry_reports") or []),
                "alignments": dict(res.get("alignments") or {}),
                "metrics": dict(res.get("metrics") or {}),
                "warnings": list(res.get("warnings") or []),
            }
    err = (failure or {}).get("error") or {}
    details = err.get("details") if isinstance(err, Mapping) else {}
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        if sid in by_id:
            continue
        is_failed = isinstance(details, Mapping) and details.get("step_id") == sid
        by_id[sid] = {
            "step_id": sid,
            "planned_action": str(step.get("action") or ""),
            "status": "failed" if is_failed else "not_executed",
            "actual_algorithm": None,
            "output_path": None,
            **(
                {"error": dict(err)}
                if is_failed
                else {"reason": "Step was not executed."}
            ),
        }
    return by_id


def _reconcile_crs(
    records: list[dict[str, Any]],
    plan: Mapping[str, Any],
    events_by_id: Mapping[str, Mapping[str, Any]],
    qa_by_id: Mapping[str, Mapping[str, Any]],
    mode: str,
) -> None:
    crs_rec = next(
        (r for r in records if r.get("decision_id") == "dec_target_crs"), None
    )
    if crs_rec is None or mode == "plan":
        return
    crs_details = (
        plan.get("crs_details") if isinstance(plan.get("crs_details"), Mapping) else {}
    )
    qa_crs = [
        (sid, (info.get("crs") or {}).get("authid"))
        for sid, info in qa_by_id.items()
        if info.get("readable")
    ]
    mismatched = [
        {"step_id": sid, "actual_crs": authid}
        for sid, authid in qa_crs
        if authid and str(authid).upper() != str(plan.get("crs") or "").upper()
    ]
    if qa_crs:
        crs_rec["actual"] = (
            mismatched[0]["actual_crs"] if mismatched else plan.get("crs")
        )
        crs_rec["actual_source"] = "actual_execution"
        crs_rec["step_status"] = "completed" if not mismatched else "failed"
        crs_rec["diverged"] = bool(mismatched)
        crs_rec["verification_required"] = bool(mismatched)
        crs_rec["evidence"].update(
            {
                "crs_details": dict(crs_details),
                "measured_output_crs": [{"step_id": s, "crs": c} for s, c in qa_crs],
            }
        )
        if mismatched:
            crs_rec["warnings"].append(
                f"Actual output CRS {mismatched} differs from planned "
                f"{plan.get('crs')}."
            )
    elif crs_details:
        crs_rec["actual"] = crs_details.get("authid") or plan.get("crs")
        crs_rec["actual_source"] = "actual_execution"
        completed_any = any(
            ev.get("status") == "completed" for ev in events_by_id.values()
        )
        crs_rec["step_status"] = "completed" if completed_any else "not_executed"


def _reconcile_steps_and_fallbacks(
    records: list[dict[str, Any]],
    plan: Mapping[str, Any],
    events_by_id: Mapping[str, Mapping[str, Any]],
    applicability: Mapping[str, Any],
    mode: str,
) -> None:
    by_dec_id = {str(r.get("decision_id")): r for r in records}
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        ev = events_by_id.get(sid) or {}
        status = str(ev.get("status") or "not_executed")
        rec = by_dec_id.get(f"dec_step_{sid}")
        if rec is not None:
            rec["step_status"] = status
            if status == "completed":
                actual_algo = ev.get("actual_algorithm") or step.get("action")
                rec["actual"] = actual_algo
                rec["actual_source"] = "actual_execution"
                rec["source"] = "actual_execution"
                rec["diverged"] = False
                rec["evidence"].update(
                    {
                        "output_path": ev.get("output_path"),
                        "elapsed_seconds": ev.get("elapsed_seconds"),
                        "effective_params": ev.get("effective_params"),
                        "metrics": ev.get("metrics"),
                    }
                )
            elif status == "failed":
                rec["actual"] = None
                rec["actual_source"] = "actual_execution"
                rec["source"] = "actual_execution"
                rec["diverged"] = True
                rec["verification_required"] = True
                rec["evidence"]["error"] = ev.get("error")
            else:
                rec["actual"] = None
                rec["actual_source"] = None
                rec["diverged"] = mode != "plan"
                rec["verification_required"] = mode != "plan"
                if ev.get("reason"):
                    rec["evidence"]["not_executed_reason"] = ev.get("reason")
        _reconcile_step_resampling(by_dec_id.get(f"dec_resampling_{sid}"), status, ev)
        _append_fallback_record(records, sid, status, ev, plan, applicability)


def _reconcile_step_resampling(
    res_rec: dict[str, Any] | None, status: str, ev: Mapping[str, Any]
) -> None:
    if res_rec is None:
        return
    res_rec["step_status"] = status
    if status == "completed":
        actual_res = (ev.get("effective_params") or {}).get("resampling")
        res_rec["actual"] = actual_res or res_rec.get("planned")
        res_rec["actual_source"] = "actual_execution"
        res_rec["diverged"] = actual_res is not None and actual_res != res_rec.get(
            "planned"
        )
        res_rec["evidence"]["actual_algorithm"] = ev.get("actual_algorithm")


def _append_fallback_record(
    records: list[dict[str, Any]],
    sid: str,
    status: str,
    ev: Mapping[str, Any],
    plan: Mapping[str, Any],
    applicability: Mapping[str, Any],
) -> None:
    accel = (
        ev.get("acceleration") if isinstance(ev.get("acceleration"), Mapping) else None
    )
    if status != "completed" or not accel or not accel.get("fallback_occurred"):
        return
    records.append(
        _make_record(
            decision_id=f"dec_fallback_{sid}",
            step_id=sid,
            category="acceleration_fallback",
            parameter="execution_backend",
            planned="turbo_fast_path",
            actual=ev.get("actual_algorithm"),
            source="actual_execution",
            planned_source="rule_recommended",
            actual_source="actual_execution",
            step_status="completed",
            diverged=True,
            reason=(
                f"Turbo acceleration fell back to native algorithm "
                f"({accel.get('fallback_reason') or 'unspecified'})."
            ),
            evidence=dict(accel),
            applicable_when={
                "rule_version": DECISION_RULE_VERSION,
                "goal_kind": plan.get("goal_kind"),
                "extent_lonlat": applicability.get("extent_lonlat"),
            },
            warnings=[
                f"Step '{sid}' fell back from turbo fast path to "
                f"{ev.get('actual_algorithm')} ({accel.get('fallback_reason')})."
            ],
        )
    )


def _reconcile_alignments_and_repairs(
    records: list[dict[str, Any]],
    events_by_id: Mapping[str, Mapping[str, Any]],
    applicability: Mapping[str, Any],
) -> None:
    by_dec_id = {str(r.get("decision_id")): r for r in records}
    for sid, ev in events_by_id.items():
        if ev.get("status") != "completed":
            continue
        for key, alignment in (ev.get("alignments") or {}).items():
            _record_runtime_alignment(records, sid, key, alignment, applicability)
        _record_geometry_repairs(records, by_dec_id, sid, ev)


def _record_runtime_alignment(
    records: list[dict[str, Any]],
    sid: str,
    key: str,
    alignment: Any,
    applicability: Mapping[str, Any],
) -> None:
    if not isinstance(alignment, Mapping):
        return
    if not (alignment.get("changed") or alignment.get("auto_reprojected")):
        return
    category = "raster_alignment" if key == "raster_alignment" else "crs"
    param = "raster_crs_alignment" if key == "raster_alignment" else key
    records.append(
        _make_record(
            decision_id=f"dec_align_{sid}_{key}",
            step_id=sid,
            category=category,
            parameter=param,
            planned=None,
            actual=dict(alignment),
            source="actual_execution",
            planned_source=None,
            actual_source="actual_execution",
            step_status="completed",
            diverged=True,
            reason=(
                f"Runtime {key} reprojected an input on a temporary copy "
                f"(algorithm={alignment.get('algorithm_id') or 'qgis'}, "
                f"resampling={alignment.get('resampling') or 'n/a'})."
            ),
            evidence=dict(alignment),
            applicable_when={
                "rule_version": DECISION_RULE_VERSION,
                "extent_lonlat": applicability.get("extent_lonlat"),
            },
            warnings=[f"Step '{sid}' performed runtime {key} on a temporary copy."],
        )
    )
    if key == "raster_alignment" and alignment.get("resampling"):
        records.append(
            _make_record(
                decision_id=f"dec_align_resampling_{sid}",
                step_id=sid,
                category="resampling",
                parameter="runtime_alignment_resampling",
                planned=None,
                actual=alignment.get("resampling"),
                source="actual_execution",
                planned_source=None,
                actual_source="actual_execution",
                step_status="completed",
                diverged=True,
                reason=(
                    "Internal raster alignment used GDAL nearest-neighbour resampling."
                ),
                evidence=dict(alignment),
            )
        )


def _record_geometry_repairs(
    records: list[dict[str, Any]],
    by_dec_id: Mapping[str, dict[str, Any]],
    sid: str,
    ev: Mapping[str, Any],
) -> None:
    geom_reports = list(ev.get("geometry_reports") or [])
    planned_fix = by_dec_id.get(f"dec_repair_{sid}")
    if planned_fix is not None and geom_reports:
        rep = geom_reports[0]
        planned_fix["step_status"] = "completed"
        planned_fix["actual"] = {
            "invalid_before": rep.get("invalid_before"),
            "invalid_after": rep.get("invalid_after"),
            "repaired_count": rep.get("repaired_count"),
            "fix_algorithm": rep.get("fix_algorithm"),
        }
        planned_fix["actual_source"] = "actual_execution"
        planned_fix["evidence"].update(rep)
        return
    for idx, rep in enumerate(geom_reports):
        if not rep.get("repaired"):
            continue
        records.append(
            _make_record(
                decision_id=f"dec_runtime_repair_{sid}_{idx}",
                step_id=sid,
                category="geometry_repair",
                parameter="runtime_fix_geometries",
                planned={"enabled": True, "expected_runtime_repair": False},
                actual=dict(rep),
                source="actual_execution",
                planned_source="rule_recommended",
                actual_source="actual_execution",
                step_status="completed",
                diverged=True,
                reason=(
                    f"Runtime geometry repair fixed invalid geometries in "
                    f"{rep.get('label') or 'input'} via {rep.get('fix_algorithm')}."
                ),
                evidence=dict(rep),
                warnings=[
                    f"Step '{sid}' repaired invalid geometries at runtime "
                    f"({rep.get('label')})."
                ],
            )
        )


def _reconcile_units(
    records: list[dict[str, Any]],
    events_by_id: Mapping[str, Mapping[str, Any]],
    qa_by_id: Mapping[str, Mapping[str, Any]],
    applicability: Mapping[str, Any],
) -> None:
    by_dec_id = {str(r.get("decision_id")): r for r in records}
    dist_rec = by_dec_id.get("dec_buffer_distance")
    if dist_rec is not None:
        ev = events_by_id.get(str(dist_rec.get("step_id"))) or {}
        if ev.get("status") == "completed":
            eff = ev.get("effective_params") or {}
            dist_rec["step_status"] = "completed"
            dist_rec["actual"] = {
                "value": eff.get("distance_m"),
                "unit": eff.get("distance_unit"),
            }
            dist_rec["actual_source"] = "actual_execution"
            if str(eff.get("distance_unit") or "").lower() in {
                "degree",
                "degrees",
                "°",
            }:
                dist_rec["diverged"] = True
                dist_rec["verification_required"] = True

    for sid, info in qa_by_id.items():
        if not info.get("readable") or info.get("layer_type") != "vector":
            continue
        field_units = {
            str(f.get("name")): f.get("unit") or "unknown"
            for f in info.get("fields") or []
            if f.get("kind") == "numeric"
        }
        if not field_units:
            continue
        has_unknown = any(v == "unknown" for v in field_units.values())
        records.append(
            _make_record(
                decision_id=f"dec_field_units_{sid}",
                step_id=sid,
                category="unit",
                parameter="output_field_units",
                planned=None,
                actual=field_units,
                source="actual_execution" if not has_unknown else "unknown",
                planned_source=None,
                actual_source="actual_execution",
                step_status="measured",
                reason=(
                    "Field units inferred only from unambiguous field suffixes; "
                    "unlabelled fields remain 'unknown'."
                ),
                evidence={"field_units": field_units},
                applicable_when={
                    "rule_version": DECISION_RULE_VERSION,
                    "target_crs": applicability.get("target_crs"),
                },
                verification_required=has_unknown,
            )
        )


def _reconcile_classification(
    records: list[dict[str, Any]],
    map_report: Mapping[str, Any] | None,
    mode: str,
) -> None:
    cls_rec = next(
        (r for r in records if r.get("decision_id") == "dec_map_classification"), None
    )
    if cls_rec is None:
        return
    if map_report is None:
        if cls_rec.get("planned") is not None and mode != "plan":
            cls_rec["diverged"] = True
            cls_rec["verification_required"] = True
            cls_rec["warnings"].append(
                "Style/classification options were supplied, but make_map=false "
                "so no styling ran."
            )
        cls_rec["step_status"] = "not_executed"
        cls_rec["actual"] = None
        return

    style_plan = (
        map_report.get("style_plan")
        if isinstance(map_report.get("style_plan"), Mapping)
        else {}
    )
    planned_style = style_plan.get("style") or cls_rec.get("planned")
    planned_src = str(
        style_plan.get("source") or cls_rec.get("planned_source") or "rule_recommended"
    )
    layer_styles = list(map_report.get("layer_styles") or [])
    actual_style = layer_styles[0].get("style") if layer_styles else None

    cls_rec["planned"] = planned_style
    cls_rec["planned_source"] = planned_src
    if not map_report.get("ok") and not actual_style:
        cls_rec["step_status"] = "failed"
        cls_rec["actual"] = None
        cls_rec["actual_source"] = "actual_execution"
        cls_rec["source"] = "actual_execution"
        cls_rec["diverged"] = True
        cls_rec["verification_required"] = True
        cls_rec["evidence"] = {"error": map_report.get("error")}
        return

    cls_rec["step_status"] = "completed"
    cls_rec["actual"] = actual_style
    cls_rec["actual_source"] = "actual_execution"
    cls_rec["source"] = (
        planned_src if planned_src in DECISION_SOURCES else "rule_recommended"
    )
    diverged = False
    if isinstance(planned_style, Mapping) and isinstance(actual_style, Mapping):
        for key in ("renderer", "field", "mode", "classes"):
            if (
                planned_style.get(key) is not None
                and actual_style.get(key) is not None
                and planned_style.get(key) != actual_style.get(key)
            ):
                diverged = True
    cls_rec["diverged"] = diverged
    cls_rec["reason"] = str(
        style_plan.get("reason")
        or "Classification and symbology measured from actual map renderer."
    )
    cls_rec["evidence"] = {
        "style_plan": dict(style_plan),
        "layer_styles": layer_styles,
        "map_ok": map_report.get("ok"),
    }
    if diverged:
        cls_rec["warnings"].append(
            "Actual applied classification differs from the planned style spec."
        )


def assemble_decision_bundle(
    *,
    plan: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    applicability: Mapping[str, Any],
    execution_events: Sequence[Mapping[str, Any]],
    mode: str,
) -> dict[str, Any]:
    """Build the top-level versioned decision_records container."""

    events_list = [dict(ev) for ev in execution_events]
    records_list = [dict(rec) for rec in records]
    events_by_id = {str(ev.get("step_id")): ev for ev in events_list}

    step_diffs: list[dict[str, Any]] = []
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        ev = events_by_id.get(sid) or {}
        status = str(ev.get("status") or "not_executed")
        actual_algo = ev.get("actual_algorithm")
        step_diffs.append(
            {
                "step_id": sid,
                "planned_action": str(step.get("action") or ""),
                "status": status,
                "actual_algorithm": actual_algo,
                "output_path": ev.get("output_path"),
                "diverged": bool(
                    status == "failed" or (status == "not_executed" and mode != "plan")
                ),
            }
        )

    unverified = [
        {
            "decision_id": rec.get("decision_id"),
            "step_id": rec.get("step_id"),
            "category": rec.get("category"),
            "parameter": rec.get("parameter"),
            "source": rec.get("source"),
            "reason": rec.get("reason"),
        }
        for rec in records_list
        if rec.get("verification_required") or rec.get("source") == "unknown"
    ]
    divergent = [
        {
            "decision_id": rec.get("decision_id"),
            "step_id": rec.get("step_id"),
            "category": rec.get("category"),
            "parameter": rec.get("parameter"),
            "planned": rec.get("planned"),
            "actual": rec.get("actual"),
            "reason": rec.get("reason"),
        }
        for rec in records_list
        if rec.get("diverged")
    ]
    completed_steps = sum(1 for s in step_diffs if s["status"] == "completed")
    failed_steps = sum(1 for s in step_diffs if s["status"] == "failed")
    not_executed_steps = sum(1 for s in step_diffs if s["status"] == "not_executed")
    return _json_safe(
        {
            "schema_version": DECISION_SCHEMA_VERSION,
            "rule_version": DECISION_RULE_VERSION,
            "context_fingerprint": _compute_fingerprint(applicability),
            "applicability": applicability,
            "summary_counts": {
                "total_decisions": len(records_list),
                "planned_steps": len(step_diffs),
                "completed_steps": completed_steps,
                "failed_steps": failed_steps,
                "not_executed_steps": not_executed_steps,
                "divergent_decisions": len(divergent),
                "unverified_items": len(unverified),
            },
            "records": records_list,
            "execution_events": events_list,
            "unverified_items": unverified,
            "plan_vs_actual": {
                "mode": mode,
                "planned_step_count": len(step_diffs),
                "executed_step_count": completed_steps,
                "failed_step_count": failed_steps,
                "not_executed_step_count": not_executed_steps,
                "executed_all_planned": (
                    len(step_diffs) > 0
                    and completed_steps == len(step_diffs)
                    and failed_steps == 0
                    and mode != "plan"
                ),
                "step_diffs": step_diffs,
                "divergent_decisions": divergent,
            },
        }
    )


def summarize_decision_bundle(
    bundle: Mapping[str, Any], *, audit_path: str | None = None
) -> dict[str, Any]:
    """Return a compact, bounded decision summary for MCP responses."""

    pva = bundle.get("plan_vs_actual") or {}
    return _json_safe(
        {
            "schema_version": bundle.get("schema_version"),
            "rule_version": bundle.get("rule_version"),
            "context_fingerprint": bundle.get("context_fingerprint"),
            "audit_path": audit_path,
            "summary_counts": dict(bundle.get("summary_counts") or {}),
            "executed_all_planned": bool(pva.get("executed_all_planned")),
            "step_statuses": [
                {
                    "step_id": s.get("step_id"),
                    "planned_action": s.get("planned_action"),
                    "status": s.get("status"),
                    "actual_algorithm": s.get("actual_algorithm"),
                }
                for s in (pva.get("step_diffs") or [])
            ],
            "divergent_ids": [
                d.get("decision_id") for d in (pva.get("divergent_decisions") or [])
            ],
            "unverified_ids": [
                u.get("decision_id") for u in (bundle.get("unverified_items") or [])
            ],
        }
    )


def _put_metric(metrics: dict[str, Any], key: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, (bool, int, str)):
        metrics[key] = value
        return
    if isinstance(value, float):
        if math.isfinite(value):
            metrics[key] = value
        return
    if isinstance(value, (list, tuple)) and all(
        isinstance(item, (str, int, float, bool)) for item in value
    ):
        metrics[key] = list(value)


def step_metrics(action: str, result: Mapping[str, Any]) -> dict[str, Any]:
    """Extract JSON-safe numeric/summary metrics from a processing step result."""
    metrics: dict[str, Any] = {}
    algo = result.get("algorithm")
    if isinstance(algo, Mapping) and algo.get("id"):
        _put_metric(metrics, "actual_algorithm", algo.get("id"))
    if action == "reproject_layer":
        _put_metric(
            metrics, "source_crs", (result.get("source_crs") or {}).get("authid")
        )
        _put_metric(metrics, "target_crs", result.get("target_crs"))
        _put_metric(metrics, "resampling", result.get("resampling"))
        auto = result.get("auto_selected") or {}
        if isinstance(auto, Mapping):
            _put_metric(metrics, "auto_selected_crs", auto.get("authid"))
    elif action == "fix_geometries":
        for k in (
            "invalid_geometries_before",
            "invalid_geometries_after",
            "repaired_count",
            "feature_count",
        ):
            _put_metric(metrics, k, result.get(k))
    elif action == "buffer_layer":
        for k in ("distance_m", "distance_unit", "total_area", "feature_count"):
            _put_metric(metrics, k, result.get(k))
        guard = result.get("crs_guard") or {}
        if isinstance(guard, Mapping) and "auto_reprojected" in guard:
            _put_metric(
                metrics, "auto_reprojected", bool(guard.get("auto_reprojected"))
            )
    elif action == "clip_layer":
        for k in ("feature_count", "input_type", "geometries_repaired"):
            _put_metric(metrics, k, result.get(k))
        alignment = result.get("mask_alignment") or {}
        if isinstance(alignment, Mapping):
            _put_metric(metrics, "mask_crs_aligned", bool(alignment.get("changed")))
    elif action == "overlay_layers":
        for k in ("operation", "feature_count", "geometries_repaired"):
            _put_metric(metrics, k, result.get(k))
    elif action == "zonal_statistics":
        for k in ("feature_count", "band", "statistics", "statistics_columns"):
            _put_metric(metrics, k, result.get(k))
        alignment = result.get("raster_alignment") or {}
        if isinstance(alignment, Mapping):
            _put_metric(metrics, "raster_crs_aligned", bool(alignment.get("changed")))
    elif action == "spatial_join":
        for k in ("feature_count", "joined_count", "predicate", "join_type"):
            _put_metric(metrics, k, result.get(k))
    return _json_safe(metrics)


def step_warnings(action: str, result: Mapping[str, Any]) -> list[str]:
    """Collect runtime warnings from a processing step result."""
    warnings: list[str] = []
    if action == "fix_geometries":
        before = result.get("invalid_geometries_before")
        if before is not None:
            repaired = result.get("repaired_count")
            warnings.append(
                f"Geometry repair: {before} invalid -> "
                f"{result.get('invalid_geometries_after')} invalid "
                f"({repaired if repaired is not None else 'unknown'} repaired) "
                "on a copy."
            )
    if action in {"clip_layer", "overlay_layers"}:
        for key, label in (
            ("input_geometry_report", "input"),
            ("mask_geometry_report", "mask/overlay"),
        ):
            report = result.get(key) or {}
            if isinstance(report, Mapping) and report.get("repaired"):
                warnings.append(
                    f"{label} invalid geometries were repaired on a temporary copy "
                    f"({report.get('invalid_before')} -> "
                    f"{report.get('invalid_after')})."
                )
        for report in result.get("geometry_reports") or []:
            if isinstance(report, Mapping) and report.get("repaired"):
                warnings.append(
                    f"{report.get('label') or 'layer'} invalid geometries were "
                    f"repaired on a temporary copy "
                    f"({report.get('invalid_before')} -> "
                    f"{report.get('invalid_after')})."
                )
    if action == "buffer_layer":
        guard = result.get("crs_guard") or {}
        if isinstance(guard, Mapping) and guard.get("auto_reprojected"):
            warnings.append(
                "The buffer input was automatically reprojected inside buffer_layer; "
                "the plan normally pre-projects inputs instead."
            )
    if action in {"clip_layer", "zonal_statistics", "spatial_join"}:
        for key, label in (
            ("mask_alignment", "mask"),
            ("raster_alignment", "raster"),
            ("join_alignment", "join"),
        ):
            alignment = result.get(key) or {}
            if isinstance(alignment, Mapping) and alignment.get("changed"):
                warnings.append(
                    f"The {label} input CRS differed and was reprojected to the "
                    "primary input CRS on a temporary copy."
                )
    if (
        action in {"buffer_layer", "clip_layer", "overlay_layers", "zonal_statistics"}
        and result.get("feature_count") == 0
    ):
        warnings.append(
            "The step produced zero features; check that input extents overlap."
        )
    return warnings


def finalize_decision_records(
    plan: Mapping[str, Any],
    *,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
    results: Sequence[Mapping[str, Any]] = (),
    qa: Mapping[str, Any] | None = None,
    map_report: Mapping[str, Any] | None = None,
    failure: Mapping[str, Any] | None = None,
    mode: str = "execute",
) -> dict[str, Any]:
    """Reconcile planned decisions against execution events, QA, and map."""

    prior = (
        plan.get("decision_records")
        if isinstance(plan.get("decision_records"), Mapping)
        else None
    )
    if prior and isinstance(prior.get("records"), Sequence):
        records = [dict(rec) for rec in prior["records"] if isinstance(rec, Mapping)]
        applicability = dict(prior.get("applicability") or {})
    else:
        applicability = _fallback_applicability_from_plan(plan)
        records = _synthesise_planned_records(plan, applicability)

    events_by_id = _resolve_events(plan, execution_events, results, failure)
    qa_by_id = {
        str(item.get("id")): item
        for item in ((qa or {}).get("results") or [])
        if isinstance(item, Mapping)
    }

    _reconcile_crs(records, plan, events_by_id, qa_by_id, mode)
    _reconcile_steps_and_fallbacks(records, plan, events_by_id, applicability, mode)
    _reconcile_alignments_and_repairs(records, events_by_id, applicability)
    _reconcile_units(records, events_by_id, qa_by_id, applicability)
    _reconcile_classification(records, map_report, mode)

    ordered_events = [
        events_by_id[str(step.get("id"))]
        for step in plan.get("steps") or []
        if str(step.get("id")) in events_by_id
    ]
    return assemble_decision_bundle(
        plan=plan,
        records=records,
        applicability=applicability,
        execution_events=ordered_events,
        mode=mode,
    )
