"""Bilingual traceable Methods drafts and verification checklists (0.9.0 B02).

Pure-Python module (no PyQGIS imports).  Consumes B01 ``decision_records`` and
``execution_events`` (from successful ``analysis_audit.json`` runs, standalone
``failure_payload.json`` records, or ``plan_only`` payloads) to render:

* traceable Chinese and English Methods drafts (``[step:<id>]``, ``[dec:<id>]``),
* explicit attribution distinguishing ``actual_execution``, ``user_declared``,
  ``rule_recommended``, and ``unknown``,
* truthful failure / unexecuted / plan-only status reporting,
* a structured human verification checklist, and
* sanitized outputs with zero machine-local absolute paths and safe escaping.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker.analysis_mermaid import (
    build_workflow_graph,
    display_dataset_name,
    parse_and_validate_mermaid,
    render_mermaid_flowchart,
    sanitize_text_paths,
)
from gismap_mcp.qgis_worker.analysis_methods_render import (
    SOURCE_LABELS_EN,
    SOURCE_LABELS_ZH,
    STATUS_LABELS_EN,
    STATUS_LABELS_ZH,
    fmt_json_compact,
    md_escape,
    render_methods_en,
    render_methods_zh,
    step_metrics_phrase,
    step_params_phrase,
)
from gismap_mcp.qgis_worker.analysis_reconcile import (
    DECISION_RULE_VERSION,
    DECISION_SCHEMA_VERSION,
    finalize_decision_records,
)


def _unpack_source_payload(
    payload: Mapping[str, Any] | None,
    *,
    plan: Mapping[str, Any] | None,
    decision_records: Mapping[str, Any] | None,
    execution_events: Sequence[Mapping[str, Any]] | None,
    results: Sequence[Mapping[str, Any]] | None,
    qa: Mapping[str, Any] | None,
    map_report: Mapping[str, Any] | None,
    provenance: Mapping[str, Any] | None,
    error: Mapping[str, Any] | None,
    output_dir: str | None,
) -> dict[str, Any]:
    src = dict(payload or {})
    resolved_plan = dict(plan or src.get("plan") or {})
    resolved_results = list(
        results if results is not None else (src.get("results") or ())
    )
    resolved_map = map_report if map_report is not None else src.get("map")
    resolved_prov = dict(provenance or src.get("provenance") or {})
    resolved_out = (
        output_dir or src.get("output_dir") or resolved_prov.get("output_dir")
    )
    resolved_err = error
    if resolved_err is None:
        if isinstance(src.get("error"), Mapping):
            resolved_err = {"error": dict(src["error"])}
        elif isinstance(src.get("delivery"), Mapping) and isinstance(
            src["delivery"].get("error"), Mapping
        ):
            resolved_err = {"error": dict(src["delivery"]["error"])}
    resolved_qa = qa
    if resolved_qa is None and isinstance(src.get("quality"), Mapping):
        q = src["quality"]
        resolved_qa = {
            "results": q.get("results") or [],
            "checks": q.get("checks") or [],
        }
    bundle = (
        dict(decision_records)
        if isinstance(decision_records, Mapping) and decision_records
        else (
            dict(src["decision_records"])
            if isinstance(src.get("decision_records"), Mapping)
            else (
                dict(resolved_plan["decision_records"])
                if isinstance(resolved_plan.get("decision_records"), Mapping)
                else None
            )
        )
    )
    mode = str(
        src.get("mode")
        or (
            "failed"
            if resolved_err
            else ("plan" if not resolved_results and src.get("ok") else "execute")
        )
    )
    if bundle is None and resolved_plan:
        bundle = finalize_decision_records(
            resolved_plan,
            execution_events=execution_events,
            results=resolved_results,
            qa=resolved_qa,
            map_report=resolved_map,
            failure=resolved_err,
            mode="failed"
            if resolved_err
            else ("plan" if mode == "plan" else "execute"),
        )
    events = list(
        execution_events
        if execution_events is not None
        else ((bundle or {}).get("execution_events") or ())
    )
    return {
        "plan": resolved_plan,
        "decision_records": bundle or {},
        "execution_events": events,
        "results": resolved_results,
        "qa": resolved_qa or {},
        "quality": src.get("quality")
        if isinstance(src.get("quality"), Mapping)
        else {},
        "map_report": resolved_map,
        "provenance": resolved_prov,
        "failure": resolved_err,
        "output_dir": str(resolved_out) if resolved_out else None,
        "mode": mode,
    }


def _collect_paths(unpacked: Mapping[str, Any]) -> list[str]:
    paths: list[str] = []
    plan = unpacked["plan"]
    for raw in plan.get("inputs") or ():
        if raw:
            paths.append(str(raw))
    path_keys = (
        "input_path",
        "mask_path",
        "overlay_path",
        "join_path",
        "polygon_path",
        "raster_path",
        "output_path",
    )
    for step in plan.get("steps") or ():
        params = step.get("params") or {}
        if isinstance(params, Mapping):
            for key in path_keys:
                if params.get(key):
                    paths.append(str(params[key]))
    for res in unpacked["results"]:
        if isinstance(res, Mapping) and res.get("path"):
            paths.append(str(res["path"]))
    return paths


def _extract_inputs(
    unpacked: Mapping[str, Any], output_dir: str | None
) -> list[dict[str, Any]]:
    plan = unpacked["plan"]
    bundle = unpacked["decision_records"]
    by_dec_id = {
        str(r.get("decision_id")): r
        for r in (bundle.get("records") or ())
        if isinstance(r, Mapping)
    }
    sigs = (bundle.get("applicability") or {}).get("input_signatures") or []
    summaries = plan.get("input_summary") or []
    prov_inputs = {
        display_dataset_name(item.get("path"), output_dir=output_dir): item
        for item in (unpacked["provenance"].get("inputs") or ())
        if isinstance(item, Mapping)
    }
    items: list[dict[str, Any]] = []
    for idx, raw_path in enumerate(plan.get("inputs") or ()):
        bname = display_dataset_name(raw_path, output_dir=output_dir)
        sig = sigs[idx] if idx < len(sigs) and isinstance(sigs[idx], Mapping) else {}
        summary = (
            summaries[idx]
            if idx < len(summaries) and isinstance(summaries[idx], Mapping)
            else {}
        )
        up_rec = by_dec_id.get(f"dec_upstream_{idx}") or {}
        unit_rec = by_dec_id.get(f"dec_raster_unit_{idx}") or {}
        name = str(sig.get("name") or summary.get("name") or Path(bname).stem)
        sha = (prov_inputs.get(bname) or {}).get("sha256")
        items.append(
            {
                "index": idx,
                "name": name,
                "filename": bname,
                "step_id": str(up_rec.get("step_id") or f"input:{name}"),
                "layer_type": sig.get("layer_type")
                or summary.get("layer_type")
                or "unknown",
                "geometry_category": sig.get("geometry_category")
                or summary.get("geometry_class"),
                "band_count": sig.get("band_count")
                if sig.get("band_count") is not None
                else summary.get("band_count"),
                "feature_count": summary.get("feature_count"),
                "source_crs": sig.get("source_crs") or summary.get("crs") or "unknown",
                "sha256_prefix": str(sha)[:16] if sha else None,
                "upstream_source": str(up_rec.get("source") or "unknown"),
                "upstream_declared": up_rec.get("actual")
                if up_rec.get("source") == "user_declared"
                else None,
                "upstream_decision_id": up_rec.get("decision_id")
                or f"dec_upstream_{idx}",
                "raster_unit_source": str(unit_rec.get("source") or "unknown")
                if unit_rec
                else None,
                "raster_unit_value": unit_rec.get("actual") if unit_rec else None,
                "raster_unit_decision_id": unit_rec.get("decision_id")
                if unit_rec
                else None,
            }
        )
    return items


def _extract_crs(unpacked: Mapping[str, Any]) -> dict[str, Any]:
    plan = unpacked["plan"]
    bundle = unpacked["decision_records"]
    by_dec_id = {
        str(r.get("decision_id")): r
        for r in (bundle.get("records") or ())
        if isinstance(r, Mapping)
    }
    crs_rec = by_dec_id.get("dec_target_crs") or {}
    ev = crs_rec.get("evidence") or {}
    rec = ev.get("recommendation") or plan.get("crs_recommendation") or {}
    return {
        "step_id": str(crs_rec.get("step_id") or "plan:target_crs"),
        "decision_id": str(crs_rec.get("decision_id") or "dec_target_crs"),
        "planned_crs": crs_rec.get("planned") or plan.get("crs") or "unknown",
        "actual_crs": crs_rec.get("actual"),
        "source": str(crs_rec.get("source") or "rule_recommended"),
        "actual_source": crs_rec.get("actual_source"),
        "step_status": str(crs_rec.get("step_status") or "not_executed"),
        "diverged": bool(crs_rec.get("diverged")),
        "method": rec.get("method"),
        "zone": rec.get("zone"),
        "name": rec.get("name") or (ev.get("crs_details") or {}).get("description"),
    }


def _extract_single_step(
    step: Mapping[str, Any],
    *,
    ev: Mapping[str, Any],
    step_recs: Sequence[Mapping[str, Any]],
    qa_info: Mapping[str, Any],
    known_paths: Sequence[str],
    output_dir: str | None,
) -> dict[str, Any]:
    sid = str(step.get("id"))
    action = str(step.get("action") or "")
    params = dict(step.get("params") or {})
    status = str(ev.get("status") or "not_executed")
    main_rec = next(
        (r for r in step_recs if r.get("category") == "algorithm_branch"), {}
    )
    err = ev.get("error") if isinstance(ev.get("error"), Mapping) else None
    sanitized_err = (
        {
            "code": str(err.get("code") or "STEP_FAILED"),
            "message": sanitize_text_paths(
                err.get("message") or "", known_paths=known_paths, output_dir=output_dir
            ),
        }
        if err
        else None
    )
    out_raw = ev.get("output_path") or params.get("output_path")
    return {
        "step_id": sid,
        "planned_action": action,
        "actual_algorithm": ev.get("actual_algorithm"),
        "status": status,
        "source": str(
            main_rec.get("source")
            or ("actual_execution" if status == "completed" else "rule_recommended")
        ),
        "decision_ids": [
            str(r.get("decision_id")) for r in step_recs if r.get("decision_id")
        ],
        "planned_params": {
            k: (
                display_dataset_name(v, output_dir=output_dir)
                if k.endswith("_path") or k == "output_path"
                else v
            )
            for k, v in params.items()
        },
        "effective_params": dict(ev.get("effective_params") or {}),
        "metrics": dict(ev.get("metrics") or {}),
        "qa_info": dict(qa_info),
        "output_label": display_dataset_name(out_raw, output_dir=output_dir)
        if out_raw
        else None,
        "acceleration": ev.get("acceleration")
        if isinstance(ev.get("acceleration"), Mapping)
        else None,
        "geometry_reports": [
            dict(rep)
            for rep in (ev.get("geometry_reports") or ())
            if isinstance(rep, Mapping)
        ],
        "alignments": dict(ev.get("alignments") or {}),
        "error": sanitized_err,
        "not_executed_reason": sanitize_text_paths(
            ev.get("reason") or "", known_paths=known_paths, output_dir=output_dir
        )
        if status == "not_executed"
        else None,
        "blocked_by_step_id": ev.get("blocked_by_step_id"),
    }


def _extract_steps(
    unpacked: Mapping[str, Any], known_paths: Sequence[str], output_dir: str | None
) -> list[dict[str, Any]]:
    records = [
        r
        for r in (unpacked["decision_records"].get("records") or ())
        if isinstance(r, Mapping)
    ]
    events_by_id = {
        str(ev.get("step_id")): ev
        for ev in unpacked["execution_events"]
        if isinstance(ev, Mapping) and ev.get("step_id")
    }
    qa_by_id = {
        str(info.get("id")): info
        for info in (unpacked["qa"].get("results") or ())
        if isinstance(info, Mapping)
    }
    out: list[dict[str, Any]] = []
    for step in unpacked["plan"].get("steps") or ():
        sid = str(step.get("id"))
        out.append(
            _extract_single_step(
                step,
                ev=events_by_id.get(sid) or {},
                step_recs=[r for r in records if str(r.get("step_id")) == sid],
                qa_info=qa_by_id.get(sid) or {},
                known_paths=known_paths,
                output_dir=output_dir,
            )
        )
    return out


def _extract_map_styling(
    unpacked: Mapping[str, Any], known_paths: Sequence[str], output_dir: str | None
) -> dict[str, Any]:
    by_dec_id = {
        str(r.get("decision_id")): r
        for r in (unpacked["decision_records"].get("records") or ())
        if isinstance(r, Mapping)
    }
    cls_rec = by_dec_id.get("dec_map_classification") or {}
    map_report = unpacked["map_report"]
    if not isinstance(map_report, Mapping):
        return {
            "requested": False,
            "ok": False,
            "status": str(cls_rec.get("step_status") or "not_executed"),
            "source": str(cls_rec.get("source") or "unknown"),
            "step_id": str(cls_rec.get("step_id") or "delivery:map_styling"),
            "decision_id": "dec_map_classification",
            "planned_style": cls_rec.get("planned"),
            "actual_style": None,
            "diverged": bool(cls_rec.get("diverged")),
        }
    notice = map_report.get("compliance_notice")
    notice_text = None
    if isinstance(notice, Mapping) and notice:
        notice_text = sanitize_text_paths(
            notice.get("message")
            or notice.get("text")
            or "China map compliance review required.",
            known_paths=known_paths,
            output_dir=output_dir,
        )
    err_obj = map_report.get("error")
    return {
        "requested": True,
        "ok": bool(map_report.get("ok")),
        "status": str(
            cls_rec.get("step_status")
            or ("completed" if map_report.get("ok") else "failed")
        ),
        "source": str(cls_rec.get("source") or "rule_recommended"),
        "actual_source": cls_rec.get("actual_source") or "actual_execution",
        "step_id": str(cls_rec.get("step_id") or "delivery:map_styling"),
        "decision_id": "dec_map_classification",
        "planned_style": cls_rec.get("planned"),
        "actual_style": cls_rec.get("actual"),
        "diverged": bool(cls_rec.get("diverged")),
        "preset": map_report.get("preset"),
        "page_mm": map_report.get("page_mm"),
        "compliance_notice": notice_text,
        "error": sanitize_text_paths(
            err_obj.get("message") or "", known_paths=known_paths, output_dir=output_dir
        )
        if isinstance(err_obj, Mapping)
        else None,
    }


def _push_checklist_item(
    items: list[dict[str, Any]],
    seen: set[tuple[str, str, str]],
    *,
    item_id: str,
    step_id: str,
    category: str,
    source: str,
    status: str,
    reason: str,
    action_zh: str,
    action_en: str,
    known_paths: Sequence[str],
    output_dir: str | None,
) -> None:
    key = (str(item_id), str(step_id), str(category))
    if key in seen:
        return
    seen.add(key)
    items.append(
        {
            "item_id": item_id,
            "step_id": step_id,
            "category": category,
            "source": source,
            "status": status,
            "reason": sanitize_text_paths(
                reason, known_paths=known_paths, output_dir=output_dir
            ),
            "action_zh": action_zh,
            "action_en": action_en,
        }
    )


def _push_qa_and_compliance_items(
    items: list[dict[str, Any]],
    seen: set[tuple[str, str, str]],
    unpacked: Mapping[str, Any],
    map_info: Mapping[str, Any],
    kw: Mapping[str, Any],
) -> None:
    if map_info.get("compliance_notice"):
        _push_checklist_item(
            items,
            seen,
            item_id="china_map_compliance",
            step_id=str(map_info.get("step_id") or "delivery:map_styling"),
            category="compliance",
            source="rule_recommended",
            status="review_required",
            reason=str(map_info["compliance_notice"]),
            action_zh="按地图审核规定复核标准底图、边界及审图号。",
            action_en="Review standard basemap, boundaries, and China compliance.",
            **kw,
        )
    for chk in unpacked["quality"].get("checks") or ():
        if isinstance(chk, Mapping) and chk.get("requires_review"):
            _push_checklist_item(
                items,
                seen,
                item_id=str(chk.get("id") or "qa_review"),
                step_id=str(chk.get("result_id") or "global"),
                category="quality_check",
                source="actual_execution",
                status=str(chk.get("status") or "warning"),
                reason=str(chk.get("message") or ""),
                action_zh="复核质量检查告警并确认是否需重算。",
                action_en="Inspect QA warning/error and confirm if rerun needed.",
                **kw,
            )


def _build_verification_checklist(
    unpacked: Mapping[str, Any],
    inputs: Sequence[Mapping[str, Any]],
    map_info: Mapping[str, Any],
    known_paths: Sequence[str],
    output_dir: str | None,
) -> list[dict[str, Any]]:
    bundle = unpacked["decision_records"]
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    kw = {"known_paths": known_paths, "output_dir": output_dir}
    for u in bundle.get("unverified_items") or ():
        if isinstance(u, Mapping):
            _push_checklist_item(
                items,
                seen,
                item_id=str(u.get("decision_id") or "unverified"),
                step_id=str(u.get("step_id") or "—"),
                category=str(u.get("category") or "unknown"),
                source=str(u.get("source") or "unknown"),
                status="unverified",
                reason=str(u.get("reason") or "Verification required."),
                action_zh="补充来源元数据或人工核验参数与单位后定稿。",
                action_en="Supply provenance metadata or verify parameters and units.",
                **kw,
            )
    divergent_list = bundle.get("divergent_decisions") or (
        (bundle.get("plan_vs_actual") or {}).get("divergent_decisions") or ()
    )
    for d in divergent_list:
        if isinstance(d, Mapping):
            reason = (
                f"planned={fmt_json_compact(d.get('planned'), **kw)}, "
                f"actual={fmt_json_compact(d.get('actual'), **kw)} "
                f"({d.get('reason') or ''})"
            )
            _push_checklist_item(
                items,
                seen,
                item_id=str(d.get("decision_id") or "diverged"),
                step_id=str(d.get("step_id") or "—"),
                category=str(d.get("category") or "divergence"),
                source="actual_execution",
                status="diverged",
                reason=reason,
                action_zh="确认实际执行分支或参数变化是否满足研究假设。",
                action_en="Confirm whether actual branch/parameters fit the study.",
                **kw,
            )
    for inp in inputs:
        if inp.get("upstream_source") == "user_declared":
            _push_checklist_item(
                items,
                seen,
                item_id=str(inp["upstream_decision_id"]),
                step_id=str(inp["step_id"]),
                category="upstream_provenance",
                source="user_declared",
                status="declared_unverified",
                reason=(
                    "Caller declared upstream provenance via options.upstream; "
                    "not verified from file headers."
                ),
                action_zh="对照原始数据文档或头信息核实用户声明的上游方法/重采样参数。",
                action_en="Verify caller-declared upstream provenance against docs.",
                **kw,
            )
    _push_qa_and_compliance_items(items, seen, unpacked, map_info, kw)
    return items


def _resolve_execution_state(unpacked: Mapping[str, Any]) -> tuple[str, dict[str, int]]:
    bundle = unpacked["decision_records"]
    pva = bundle.get("plan_vs_actual") or {}
    counts = bundle.get("summary_counts") or {}
    failed = int(counts.get("failed_steps") or pva.get("failed_step_count") or 0)
    completed = int(
        counts.get("completed_steps") or pva.get("executed_step_count") or 0
    )
    not_exec = int(
        counts.get("not_executed_steps") or pva.get("not_executed_step_count") or 0
    )
    planned = int(
        counts.get("planned_steps")
        or pva.get("planned_step_count")
        or len(unpacked["plan"].get("steps") or ())
    )
    if unpacked["mode"] == "plan" or pva.get("mode") == "plan":
        state = "plan_only"
    elif failed > 0 or unpacked["failure"] is not None:
        state = "partial_failed"
    elif unpacked["quality"] and not unpacked["quality"].get("ok", True):
        state = "completed_with_qa_errors"
    elif pva.get("executed_all_planned"):
        state = "completed"
    else:
        state = "partial_executed"
    return state, {
        "planned": planned,
        "completed": completed,
        "failed": failed,
        "not_executed": not_exec,
        "divergent": int(counts.get("divergent_decisions") or 0),
        "unverified": int(counts.get("unverified_items") or 0),
    }


def extract_methods_context(
    payload: Mapping[str, Any] | None = None,
    *,
    plan: Mapping[str, Any] | None = None,
    decision_records: Mapping[str, Any] | None = None,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
    results: Sequence[Mapping[str, Any]] | None = None,
    qa: Mapping[str, Any] | None = None,
    map_report: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
    error: Mapping[str, Any] | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Extract normalized, path-sanitized facts for B02 Methods and Mermaid."""
    unpacked = _unpack_source_payload(
        payload,
        plan=plan,
        decision_records=decision_records,
        execution_events=execution_events,
        results=results,
        qa=qa,
        map_report=map_report,
        provenance=provenance,
        error=error,
        output_dir=output_dir,
    )
    known_paths = _collect_paths(unpacked)
    out_dir = unpacked["output_dir"]
    bundle = unpacked["decision_records"]
    exec_state, counts = _resolve_execution_state(unpacked)
    inputs = _extract_inputs(unpacked, out_dir)
    map_info = _extract_map_styling(unpacked, known_paths, out_dir)
    graph = build_workflow_graph(
        unpacked["plan"],
        decision_records=bundle,
        execution_events=unpacked["execution_events"],
        results=unpacked["results"],
        map_report=unpacked["map_report"],
        failure=unpacked["failure"],
        output_dir=out_dir,
    )
    mermaid = render_mermaid_flowchart(graph)
    failure_error = None
    if isinstance(unpacked["failure"], Mapping):
        err_obj = unpacked["failure"].get("error") or unpacked["failure"]
        if isinstance(err_obj, Mapping):
            failure_error = {
                "code": str(err_obj.get("code") or "EXECUTION_FAILED"),
                "message": sanitize_text_paths(
                    err_obj.get("message") or "",
                    known_paths=known_paths,
                    output_dir=out_dir,
                ),
            }
    return {
        "execution_state": exec_state,
        "goal": sanitize_text_paths(
            unpacked["plan"].get("goal") or "Spatial Analysis",
            known_paths=known_paths,
            output_dir=out_dir,
        ),
        "goal_kind": unpacked["plan"].get("goal_kind"),
        "schema_version": str(bundle.get("schema_version") or DECISION_SCHEMA_VERSION),
        "rule_version": str(bundle.get("rule_version") or DECISION_RULE_VERSION),
        "context_fingerprint": str(bundle.get("context_fingerprint") or ""),
        "counts": counts,
        "software": dict(unpacked["provenance"].get("software") or {}),
        "inputs": inputs,
        "crs": _extract_crs(unpacked),
        "steps": _extract_steps(unpacked, known_paths, out_dir),
        "map_styling": map_info,
        "verification_checklist": _build_verification_checklist(
            unpacked, inputs, map_info, known_paths, out_dir
        ),
        "failure_error": failure_error,
        "graph": graph,
        "mermaid": mermaid,
        "mermaid_validation": parse_and_validate_mermaid(mermaid, expected_graph=graph),
        "known_paths": known_paths,
        "output_dir": out_dir,
    }


def render_checklist_markdown(ctx: Mapping[str, Any], *, lang: str = "zh") -> str:
    """Render the human verification checklist table without leaking local paths."""
    items = ctx.get("verification_checklist") or ()
    kp, out_dir = ctx["known_paths"], ctx["output_dir"]
    if not items:
        return (
            "无待人工核实项。\n"
            if lang == "zh"
            else "No manual verification items pending.\n"
        )
    if lang == "zh":
        lines = [
            "| 编号 | 步骤 | 类别 | 来源 | 状态 | 说明 | 建议核实动作 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in items:
            src = SOURCE_LABELS_ZH.get(item["source"], item["source"])
            st = STATUS_LABELS_ZH.get(item["status"], item["status"])
            lines.append(
                f"| `{md_escape(item['item_id'])}` | `{md_escape(item['step_id'])}` | "
                f"{md_escape(item['category'])} | {md_escape(src)} | {md_escape(st)} | "
                f"{md_escape(item['reason'], known_paths=kp, output_dir=out_dir)} | "
                f"{md_escape(item['action_zh'])} |"
            )
    else:
        lines = [
            "| ID | Step | Category | Source | Status | Reason | Verification |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in items:
            src = SOURCE_LABELS_EN.get(item["source"], item["source"])
            st = STATUS_LABELS_EN.get(item["status"], item["status"])
            lines.append(
                f"| `{md_escape(item['item_id'])}` | `{md_escape(item['step_id'])}` | "
                f"{md_escape(item['category'])} | {md_escape(src)} | {md_escape(st)} | "
                f"{md_escape(item['reason'], known_paths=kp, output_dir=out_dir)} | "
                f"{md_escape(item['action_en'])} |"
            )
    return "\n".join(lines) + "\n"


def render_step_trace_table(ctx: Mapping[str, Any]) -> str:
    """Render a compact step traceability table (zero leaked local paths)."""
    steps = ctx.get("steps") or ()
    if not steps:
        return "无步骤记录。\n"
    kp, out_dir = ctx["known_paths"], ctx["output_dir"]
    lines = [
        "| 步骤 ID | 状态 | 计划动作 | 实际算法 | 来源 | 参数与实测 | 输出 | 决策 ID |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for step in steps:
        st = STATUS_LABELS_ZH.get(step["status"], step["status"])
        src = SOURCE_LABELS_ZH.get(step["source"], step["source"])
        algo = step.get("actual_algorithm") or "—"
        bits = [
            b
            for b in (
                step_params_phrase(step, lang="zh"),
                step_metrics_phrase(step, lang="zh"),
            )
            if b
        ]
        decs = ", ".join(step["decision_ids"]) if step["decision_ids"] else "—"
        summary_cell = md_escape(
            "；".join(bits) if bits else "—", known_paths=kp, output_dir=out_dir
        )
        lines.append(
            f"| `{md_escape(step['step_id'])}` | {md_escape(st)} | "
            f"`{md_escape(step['planned_action'])}` | `{md_escape(algo)}` | "
            f"{md_escape(src)} | {summary_cell} | "
            f"`{md_escape(step.get('output_label') or '—')}` | `{md_escape(decs)}` |"
        )
    return "\n".join(lines) + "\n"


def _render_standalone_doc(ctx: Mapping[str, Any], *, lang: str) -> str:
    title = (
        f"# 方法草稿（中文 Methods）：{md_escape(ctx['goal'])}"
        if lang == "zh"
        else f"# Methods Draft (English): {md_escape(ctx['goal'])}"
    )
    body = render_methods_zh(ctx) if lang == "zh" else render_methods_en(ctx)
    checklist_hdr = (
        "## 人工待确认清单" if lang == "zh" else "## Manual Verification Checklist"
    )
    mermaid_hdr = (
        "## 工作流依赖图（Mermaid）"
        if lang == "zh"
        else "## Workflow Dependency Graph (Mermaid)"
    )
    return "\n".join(
        [
            title,
            "",
            body.rstrip(),
            "",
            mermaid_hdr,
            "",
            "```mermaid",
            ctx["mermaid"].rstrip(),
            "```",
            "",
            checklist_hdr,
            "",
            render_checklist_markdown(ctx, lang=lang).rstrip(),
            "",
        ]
    )


def render_standalone_failure_report(ctx: Mapping[str, Any]) -> str:
    """Render a standalone failure/audit Methods report without local paths."""
    err = ctx.get("failure_error") or {}
    lines = [
        f"# 失败/中断分析方法记录：{md_escape(ctx['goal'])}",
        "",
        f"- 执行状态：`{md_escape(ctx['execution_state'])}`",
    ]
    if err:
        lines.append(
            f"- 中断错误：`{md_escape(err.get('code'))}` — "
            f"{md_escape(err.get('message'))}"
        )
    lines.extend(
        [
            "",
            "## 工作流依赖图（Mermaid）",
            "",
            "```mermaid",
            ctx["mermaid"].rstrip(),
            "```",
            "",
            "## 可追溯步骤索引",
            "",
            render_step_trace_table(ctx).rstrip(),
            "",
            "## 中文 Methods 草稿",
            "",
            render_methods_zh(ctx).rstrip(),
            "",
            "## English Methods Draft",
            "",
            render_methods_en(ctx).rstrip(),
            "",
            "## 人工待确认清单",
            "",
            render_checklist_markdown(ctx, lang="zh").rstrip(),
            "",
        ]
    )
    return "\n".join(lines)


def generate_methods_bundle(
    payload: Mapping[str, Any] | None = None,
    *,
    plan: Mapping[str, Any] | None = None,
    decision_records: Mapping[str, Any] | None = None,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
    results: Sequence[Mapping[str, Any]] | None = None,
    qa: Mapping[str, Any] | None = None,
    map_report: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
    error: Mapping[str, Any] | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Build bilingual Methods drafts, Mermaid source, validation, and checklist."""
    ctx = extract_methods_context(
        payload,
        plan=plan,
        decision_records=decision_records,
        execution_events=execution_events,
        results=results,
        qa=qa,
        map_report=map_report,
        provenance=provenance,
        error=error,
        output_dir=output_dir,
    )
    return {
        "context": ctx,
        "mermaid": ctx["mermaid"],
        "mermaid_validation": ctx["mermaid_validation"],
        "patterns": ctx["graph"]["patterns"],
        "step_trace_table": render_step_trace_table(ctx),
        "methods_zh": _render_standalone_doc(ctx, lang="zh"),
        "methods_en": _render_standalone_doc(ctx, lang="en"),
        "methods_zh_body": render_methods_zh(ctx),
        "methods_en_body": render_methods_en(ctx),
        "checklist_zh": render_checklist_markdown(ctx, lang="zh"),
        "checklist_en": render_checklist_markdown(ctx, lang="en"),
        "standalone_failure_report": render_standalone_failure_report(ctx),
    }


def write_methods_bundle(
    output_dir: str | Path,
    bundle: Mapping[str, Any],
    *,
    include_failure_report: bool = False,
) -> dict[str, str]:
    """Write standalone B02 artifacts to ``output_dir`` without overwriting."""
    out = Path(output_dir)
    if not out.is_dir():
        raise FileNotFoundError(f"output_dir does not exist: {out}")
    targets = {
        "workflow_mmd": (out / "workflow.mmd", str(bundle["mermaid"])),
        "methods_zh": (out / "methods_zh.md", str(bundle["methods_zh"])),
        "methods_en": (out / "methods_en.md", str(bundle["methods_en"])),
    }
    if include_failure_report:
        targets["failure_report"] = (
            out / "failure_methods_report.md",
            str(bundle["standalone_failure_report"]),
        )
    for _key, (target, _content) in targets.items():
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite existing artifact: {target}")
    written: dict[str, str] = {}
    for key, (target, content) in targets.items():
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written[key] = str(target)
    return written
