"""Input/output dependency graph, Mermaid flowchart, and offline validator (0.9.0 B02).

Pure-Python module (no PyQGIS imports).  Builds edges strictly from actual
dataset input/output dependencies (never naive sequential order), distinguishes
normal steps, geometry auto-repair, failed steps, and unexecuted steps, strips
machine-local absolute paths, escapes arbitrary user labels, and provides an
offline Mermaid flowchart parser/validator.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_MERMAID_DIRECTIONS = frozenset({"TD", "TB", "LR", "RL", "BT"})
_MERMAID_KEYWORDS = frozenset(
    {
        "end",
        "subgraph",
        "class",
        "classdef",
        "style",
        "linkstyle",
        "click",
        "direction",
        "graph",
        "flowchart",
    }
)
_INPUT_PATH_KEYS = (
    "input_path",
    "mask_path",
    "overlay_path",
    "join_path",
    "polygon_path",
    "raster_path",
    "dem_path",
    "target_path",
    "source_path",
)
_INPUT_LIST_KEYS = ("input_paths", "layers", "inputs")

# Regex patterns for machine-local absolute path detection & scrubbing.
_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:(?:\\\\|\\|/)[^\s\"'`<>|;,)}\]]*")
_UNC_PATH_RE = re.compile(
    r"(?:\\\\\\\\|\\\\)[A-Za-z0-9._-]+(?:\\\\|\\)[^\s\"'`<>|;,)}\]]+"
)
_UNIX_ROOT_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/])/(?:Users|home|tmp|var|opt|mnt|Volumes|private|etc|usr|root|srv|media|data|work|workspace)(?:/[^\s\"'`<>|;,)}\]]*)?"
)

_NODE_DECL_RE = re.compile(
    r"^(?P<id>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<shape>\(\[\"(?P<slabel>(?:[^\"\\]|\\.)*)\"\]\)|"
    r"\[\"(?P<blabel>(?:[^\"\\]|\\.)*)\"\]|"
    r"\{\{\"(?P<hlabel>(?:[^\"\\]|\\.)*)\"\}\})$"
)
_EDGE_LINE_RE = re.compile(
    r"^(?P<src>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<op>-.->|-->|==>)\s*"
    r"(?:\|\"(?P<elabel>(?:[^\"\\]|\\.)*)\"\|\s*)?"
    r"(?P<dst>[A-Za-z_][A-Za-z0-9_]*)\s*;?$"
)
_CLASSDEF_RE = re.compile(r"^classDef\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+.+?;?$")
_CLASS_ASSIGN_RE = re.compile(
    r"^class\s+(?P<nodes>[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)"
    r"\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*;?$"
)


def _basename_from_raw(raw_path: str) -> str:
    cleaned = raw_path.replace("\\\\", "/").replace("\\", "/").rstrip("/")
    name = cleaned.rsplit("/", 1)[-1]
    return name or "dataset"


def _path_variants(raw_path: str) -> list[str]:
    text = str(raw_path).strip()
    if not text:
        return []
    variants = {
        text,
        text.replace("\\", "/"),
        text.replace("/", "\\"),
        text.replace("\\", "\\\\"),
    }
    try:
        resolved = str(Path(text))
        variants.update(
            {
                resolved,
                resolved.replace("\\", "/"),
                resolved.replace("/", "\\"),
                resolved.replace("\\", "\\\\"),
            }
        )
    except Exception:
        pass
    return sorted((v for v in variants if v), key=len, reverse=True)


def display_dataset_name(
    raw_path: Any,
    *,
    output_dir: str | None = None,
) -> str:
    """Return a non-leaking relative or basename label for a dataset path."""
    if not raw_path:
        return "unknown"
    text = str(raw_path).strip()
    if not text:
        return "unknown"
    if output_dir:
        try:
            out_norm = os.path.normcase(os.path.abspath(output_dir))
            path_norm = os.path.normcase(os.path.abspath(text))
            prefix = out_norm.rstrip("\\/") + os.sep
            if path_norm.startswith(prefix):
                rel = os.path.abspath(text)[len(prefix) :].replace("\\", "/")
                if rel:
                    return rel
        except Exception:
            pass
    return _basename_from_raw(text)


def sanitize_text_paths(
    text: Any,
    *,
    known_paths: Sequence[str] = (),
    output_dir: str | None = None,
) -> str:
    """Scrub machine-local absolute paths from arbitrary text."""
    if text is None:
        return ""
    result = str(text)
    if output_dir:
        for variant in _path_variants(output_dir):
            pattern = re.compile(re.escape(variant) + r"(?:\\\\|\\|/)?", re.IGNORECASE)
            result = pattern.sub("<output_dir>/", result)
        result = result.replace("<output_dir>//", "<output_dir>/")
    for raw in known_paths:
        if not raw:
            continue
        replacement = display_dataset_name(raw, output_dir=output_dir)
        for variant in _path_variants(raw):
            pattern = re.compile(re.escape(variant), re.IGNORECASE)
            result = pattern.sub(replacement, result)

    def _scrub_match(match: re.Match[str]) -> str:
        token = match.group(0)
        return _basename_from_raw(token)

    result = _UNC_PATH_RE.sub(_scrub_match, result)
    result = _WIN_DRIVE_PATH_RE.sub(_scrub_match, result)
    result = _UNIX_ROOT_PATH_RE.sub(_scrub_match, result)
    return result


def has_local_absolute_path(text: str) -> list[str]:
    """Detect any remaining machine-local absolute paths in exported text."""
    if not text:
        return []
    hits: list[str] = []
    for regex in (_WIN_DRIVE_PATH_RE, _UNC_PATH_RE, _UNIX_ROOT_PATH_RE):
        for match in regex.finditer(text):
            hits.append(match.group(0))
    return hits


def escape_mermaid_label(
    text: Any,
    *,
    known_paths: Sequence[str] = (),
    output_dir: str | None = None,
    max_len: int = 160,
) -> str:
    """Sanitize paths and escape arbitrary characters for a Mermaid quoted label."""
    cleaned = sanitize_text_paths(
        "" if text is None else str(text),
        known_paths=known_paths,
        output_dir=output_dir,
    )
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1] + "…"
    cleaned = cleaned.replace("&", "&amp;")
    cleaned = cleaned.replace('"', "&quot;")
    cleaned = cleaned.replace("<", "&lt;")
    cleaned = cleaned.replace(">", "&gt;")
    cleaned = cleaned.replace("`", "'")
    return cleaned


def safe_mermaid_id(raw_id: Any, *, prefix: str = "node", used: set[str]) -> str:
    """Convert any identifier into a unique, keyword-safe Mermaid node ID."""
    text = str(raw_id or "").strip()
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_")
    if not slug:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:8]
        slug = f"{prefix}_{digest}"
    if slug[0].isdigit() or slug.lower() in _MERMAID_KEYWORDS:
        slug = f"{prefix}_{slug}"
    candidate = slug
    idx = 2
    while candidate in used or candidate.lower() in _MERMAID_KEYWORDS:
        candidate = f"{slug}_{idx}"
        idx += 1
    used.add(candidate)
    return candidate


def _norm_path_key(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        return os.path.normcase(os.path.abspath(text))
    except Exception:
        return os.path.normcase(text)


def _resolve_events(
    plan: Mapping[str, Any],
    decision_records: Mapping[str, Any] | None,
    execution_events: Sequence[Mapping[str, Any]] | None,
    results: Sequence[Mapping[str, Any]],
    failure: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    raw_events = execution_events
    if not raw_events and isinstance(decision_records, Mapping):
        raw_events = decision_records.get("execution_events") or ()
    for ev in raw_events or ():
        if isinstance(ev, Mapping) and ev.get("step_id"):
            by_id[str(ev["step_id"])] = dict(ev)
    if not by_id and results:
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
    failed_sid = details.get("step_id") if isinstance(details, Mapping) else None
    for step in plan.get("steps") or []:
        sid = str(step.get("id"))
        if sid in by_id:
            continue
        is_failed = failed_sid == sid
        by_id[sid] = {
            "step_id": sid,
            "planned_action": str(step.get("action") or ""),
            "status": "failed" if is_failed else "not_executed",
            "actual_algorithm": None,
            "output_path": None,
            **({"error": dict(err)} if is_failed else {}),
        }
    return by_id


def _step_input_refs(step: Mapping[str, Any]) -> list[tuple[str, str]]:
    params = step.get("params") or {}
    refs: list[tuple[str, str]] = []
    if isinstance(params, Mapping):
        for key in _INPUT_PATH_KEYS:
            val = params.get(key)
            if isinstance(val, str) and val.strip():
                refs.append((key, val.strip()))
        for key in _INPUT_LIST_KEYS:
            seq = params.get(key)
            if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
                for idx, item in enumerate(seq):
                    if isinstance(item, str) and item.strip():
                        refs.append((f"{key}[{idx}]", item.strip()))
    return refs


def _build_input_nodes(
    plan: Mapping[str, Any],
    decision_records: Mapping[str, Any] | None,
    used_ids: set[str],
    known_paths: list[str],
    output_dir: str | None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    nodes: list[dict[str, Any]] = []
    path_producers: dict[str, str] = {}
    sigs = (
        (decision_records or {}).get("applicability", {}).get("input_signatures")
        or plan.get("input_summary")
        or []
    )
    for idx, raw_path in enumerate(plan.get("inputs") or []):
        known_paths.append(str(raw_path))
        nid = safe_mermaid_id(f"in_{idx}", prefix="in", used=used_ids)
        bname = display_dataset_name(raw_path, output_dir=output_dir)
        sig = sigs[idx] if idx < len(sigs) and isinstance(sigs[idx], Mapping) else {}
        ltype = sig.get("data_semantics") or sig.get("layer_type") or ""
        scrs = sig.get("source_crs") or sig.get("crs") or ""
        if isinstance(scrs, Mapping):
            scrs = scrs.get("authid") or ""
        meta_parts = [p for p in (str(ltype), str(scrs)) if p]
        nodes.append(
            {
                "node_id": nid,
                "raw_id": f"input:{idx}",
                "kind": "input",
                "status": "input",
                "title": f"input[{idx}]: {bname}",
                "subtitle": " · ".join(meta_parts),
                "detail": "",
            }
        )
        key = _norm_path_key(str(raw_path))
        if key:
            path_producers[key] = nid
    return nodes, path_producers


def _step_status_summary(
    action: str,
    status: str,
    ev: Mapping[str, Any],
    known_paths: Sequence[str],
    output_dir: str | None,
) -> tuple[str, str, str]:
    actual_algo = ev.get("actual_algorithm")
    if status == "completed":
        algo_txt = (
            f"{action} -> {actual_algo}"
            if actual_algo and actual_algo != action
            else (actual_algo or action)
        )
        accel = ev.get("acceleration")
        if isinstance(accel, Mapping) and accel.get("fallback_occurred"):
            reason = accel.get("fallback_reason") or "fallback"
            return algo_txt, f"completed (fallback: {reason})", "fallback"
        if action == "fix_geometries":
            reps = ev.get("geometry_reports") or []
            rep = reps[0] if reps and isinstance(reps[0], Mapping) else {}
            before = rep.get("invalid_before")
            after = rep.get("invalid_after")
            cnt = rep.get("repaired_count")
            detail = (
                f"repaired {cnt if cnt is not None else '?'} "
                f"({before}->{after} invalid)"
                if before is not None
                else "geometry repair completed"
            )
            return algo_txt, detail, "repair"
        eff = ev.get("effective_params") or {}
        metrics = ev.get("metrics") or {}
        bits: list[str] = ["completed"]
        if eff.get("distance_m") is not None:
            bits.append(f"{eff['distance_m']} {eff.get('distance_unit') or 'm'}")
        elif eff.get("resampling"):
            bits.append(f"resampling={eff['resampling']}")
        elif eff.get("target_crs"):
            bits.append(str(eff["target_crs"]))
        elif metrics.get("feature_count") is not None:
            bits.append(f"{metrics['feature_count']} feat")
        return algo_txt, " · ".join(bits), "completed"
    if status == "failed":
        err = ev.get("error") or {}
        code = err.get("code") or "FAILED"
        msg = sanitize_text_paths(
            err.get("message") or "", known_paths=known_paths, output_dir=output_dir
        )
        short = msg if len(msg) <= 48 else msg[:47] + "…"
        return (
            action,
            f"FAILED ({code}): {short}" if short else f"FAILED ({code})",
            "failed",
        )
    blocker = ev.get("blocked_by_step_id")
    detail = f"not executed (blocked by {blocker})" if blocker else "not executed"
    return action, detail, "skipped"


def _add_edge(
    edges: list[dict[str, Any]],
    edge_keys: set[tuple[str, str, str]],
    *,
    src: str,
    dst: str,
    label: str = "",
    style: str = "solid",
) -> None:
    key = (src, dst, label)
    if key in edge_keys:
        return
    edge_keys.add(key)
    edges.append({"src": src, "dst": dst, "label": label, "style": style})


def _attach_step_dependencies(
    *,
    step: Mapping[str, Any],
    step_nid: str,
    status: str,
    ev: Mapping[str, Any],
    path_producers: Mapping[str, str],
    step_nid_by_id: Mapping[str, str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    edge_keys: set[tuple[str, str, str]],
    used_ids: set[str],
    input_nodes: Sequence[Mapping[str, Any]],
    step_index: int,
    total_steps: int,
) -> None:
    refs = _step_input_refs(step)
    edge_style = "dashed" if status != "completed" else "solid"
    matched = 0
    runtime_repairs = [
        rep
        for rep in (ev.get("geometry_reports") or [])
        if isinstance(rep, Mapping)
        and rep.get("repaired")
        and step.get("action") != "fix_geometries"
    ]
    repair_consumed = False
    for role_key, raw_ref in refs:
        pkey = _norm_path_key(raw_ref)
        producer = path_producers.get(pkey) if pkey else None
        if not producer or producer == step_nid:
            continue
        matched += 1
        label = display_dataset_name(raw_ref)
        if runtime_repairs and not repair_consumed and status == "completed":
            rep = runtime_repairs[0]
            repair_consumed = True
            rep_nid = safe_mermaid_id(
                f"repair_{step['id']}", prefix="repair", used=used_ids
            )
            nodes.append(
                {
                    "node_id": rep_nid,
                    "raw_id": f"repair:{step['id']}",
                    "kind": "auto_repair",
                    "status": "completed",
                    "title": f"auto-repair ({step['id']})",
                    "subtitle": str(rep.get("fix_algorithm") or "native:fixgeometries"),
                    "detail": (
                        f"{rep.get('invalid_before', '?')}"
                        f"->{rep.get('invalid_after', '?')} invalid"
                    ),
                }
            )
            _add_edge(edges, edge_keys, src=producer, dst=rep_nid, label=label)
            _add_edge(
                edges,
                edge_keys,
                src=rep_nid,
                dst=step_nid,
                label=f"{role_key} (repaired)",
            )
        else:
            _add_edge(
                edges,
                edge_keys,
                src=producer,
                dst=step_nid,
                label=label,
                style=edge_style,
            )

    for dep in step.get("depends_on") or step.get("input_steps") or ():
        dep_nid = step_nid_by_id.get(str(dep))
        if dep_nid and dep_nid != step_nid:
            matched += 1
            _add_edge(edges, edge_keys, src=dep_nid, dst=step_nid, style=edge_style)

    if matched == 0 and not refs and input_nodes:
        # Legacy synthetic plans with empty params={}: map inputs directly, never
        # introduce false step-to-step sequential edges.
        if total_steps == 1:
            for in_node in input_nodes:
                _add_edge(
                    edges,
                    edge_keys,
                    src=in_node["node_id"],
                    dst=step_nid,
                    style=edge_style,
                )
        elif step_index < len(input_nodes):
            _add_edge(
                edges,
                edge_keys,
                src=input_nodes[step_index]["node_id"],
                dst=step_nid,
                style=edge_style,
            )


def _classify_patterns(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]
) -> list[str]:
    in_deg: dict[str, int] = {n["node_id"]: 0 for n in nodes}
    for edge in edges:
        in_deg[edge["dst"]] = in_deg.get(edge["dst"], 0) + 1
    patterns: list[str] = []
    if any(n["kind"] in {"repair", "auto_repair"} for n in nodes):
        patterns.append("auto_repair")
    if any(n["status"] == "failed" for n in nodes):
        patterns.append("failure_abort")
    if any(deg >= 2 for deg in in_deg.values()):
        patterns.append("branch_convergence")
    else:
        patterns.append("serial")
    return patterns


def _collect_known_paths(
    plan: Mapping[str, Any], results: Sequence[Mapping[str, Any]]
) -> list[str]:
    known: list[str] = [str(raw) for raw in (plan.get("inputs") or ()) if raw]
    for step in plan.get("steps") or ():
        params = step.get("params") or {}
        if isinstance(params, Mapping) and params.get("output_path"):
            known.append(str(params["output_path"]))
    for res in results:
        if isinstance(res, Mapping) and res.get("path"):
            known.append(str(res["path"]))
    return known


def _attach_map_node(
    *,
    map_report: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    steps: Sequence[Mapping[str, Any]],
    step_nid_by_id: Mapping[str, str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    edge_keys: set[tuple[str, str, str]],
    used_ids: set[str],
) -> None:
    map_nid = safe_mermaid_id("map_delivery", prefix="map", used=used_ids)
    map_ok = bool(map_report.get("ok"))
    primary_step = (
        results[-1]["id"] if results else (steps[-1]["id"] if steps else None)
    )
    primary_nid = step_nid_by_id.get(str(primary_step)) if primary_step else None
    nodes.append(
        {
            "node_id": map_nid,
            "raw_id": "delivery:map_styling",
            "kind": "map",
            "status": "completed" if map_ok else "failed",
            "css_class": "completed" if map_ok else "failed",
            "title": "map_delivery",
            "subtitle": str(map_report.get("preset") or "publication_map"),
            "detail": "completed (PNG/PDF/QGZ)" if map_ok else "FAILED",
        }
    )
    if primary_nid:
        _add_edge(
            edges,
            edge_keys,
            src=primary_nid,
            dst=map_nid,
            label="primary_result",
            style="solid" if map_ok else "dashed",
        )


def build_workflow_graph(
    plan: Mapping[str, Any],
    *,
    decision_records: Mapping[str, Any] | None = None,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
    results: Sequence[Mapping[str, Any]] = (),
    map_report: Mapping[str, Any] | None = None,
    failure: Mapping[str, Any] | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Build a dependency DAG strictly from input/output paths and events."""
    used_ids: set[str] = set()
    known_paths = _collect_known_paths(plan, results)
    events_by_id = _resolve_events(
        plan, decision_records, execution_events, results, failure
    )
    input_nodes, path_producers = _build_input_nodes(
        plan, decision_records, used_ids, known_paths, output_dir
    )
    nodes: list[dict[str, Any]] = list(input_nodes)
    edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str]] = set()
    step_nid_by_id: dict[str, str] = {}
    steps = list(plan.get("steps") or [])

    for step in steps:
        sid = str(step.get("id"))
        ev = events_by_id.get(sid) or {}
        status = str(ev.get("status") or "not_executed")
        nid = safe_mermaid_id(sid, prefix="step", used=used_ids)
        step_nid_by_id[sid] = nid
        algo_txt, detail, css_class = _step_status_summary(
            str(step.get("action") or ""), status, ev, known_paths, output_dir
        )
        nodes.append(
            {
                "node_id": nid,
                "raw_id": sid,
                "kind": "repair" if css_class == "repair" else "step",
                "status": status,
                "css_class": css_class,
                "title": sid,
                "subtitle": algo_txt,
                "detail": detail,
            }
        )
        params = step.get("params") or {}
        for out_candidate in (
            ev.get("output_path"),
            params.get("output_path") if isinstance(params, Mapping) else None,
        ):
            okey = _norm_path_key(out_candidate)
            if okey:
                path_producers[okey] = nid

    for idx, step in enumerate(steps):
        sid = str(step.get("id"))
        ev = events_by_id.get(sid) or {}
        _attach_step_dependencies(
            step=step,
            step_nid=step_nid_by_id[sid],
            status=str(ev.get("status") or "not_executed"),
            ev=ev,
            path_producers=path_producers,
            step_nid_by_id=step_nid_by_id,
            nodes=nodes,
            edges=edges,
            edge_keys=edge_keys,
            used_ids=used_ids,
            input_nodes=input_nodes,
            step_index=idx,
            total_steps=len(steps),
        )

    if map_report is not None:
        _attach_map_node(
            map_report=map_report,
            results=results,
            steps=steps,
            step_nid_by_id=step_nid_by_id,
            nodes=nodes,
            edges=edges,
            edge_keys=edge_keys,
            used_ids=used_ids,
        )

    return {
        "nodes": nodes,
        "edges": edges,
        "patterns": _classify_patterns(nodes, edges),
        "known_paths": known_paths,
        "output_dir": output_dir,
    }


def render_mermaid_flowchart(graph: Mapping[str, Any], *, direction: str = "TD") -> str:
    """Render a path-sanitized, escaped Mermaid flowchart string."""
    dir_code = direction.upper() if direction.upper() in _MERMAID_DIRECTIONS else "TD"
    known_paths = list(graph.get("known_paths") or ())
    output_dir = graph.get("output_dir")
    lines: list[str] = [f"flowchart {dir_code}"]
    class_buckets: dict[str, list[str]] = {
        "inputNode": [],
        "completed": [],
        "repair": [],
        "fallback": [],
        "failed": [],
        "skipped": [],
    }
    for node in graph.get("nodes") or ():
        nid = str(node["node_id"])
        parts = [
            escape_mermaid_label(
                node.get("title") or nid, known_paths=known_paths, output_dir=output_dir
            )
        ]
        if node.get("subtitle"):
            parts.append(
                escape_mermaid_label(
                    node["subtitle"], known_paths=known_paths, output_dir=output_dir
                )
            )
        if node.get("detail"):
            parts.append(
                escape_mermaid_label(
                    node["detail"], known_paths=known_paths, output_dir=output_dir
                )
            )
        label = "<br/>".join(parts)
        if node.get("kind") == "input":
            lines.append(f'    {nid}(["{label}"])')
            class_buckets["inputNode"].append(nid)
        elif node.get("kind") in {"repair", "auto_repair"}:
            lines.append(f'    {nid}{{{{"{label}"}}}}')
            class_buckets["repair"].append(nid)
        else:
            lines.append(f'    {nid}["{label}"]')
            bucket = str(node.get("css_class") or "completed")
            class_buckets.setdefault(bucket, []).append(nid)

    for edge in graph.get("edges") or ():
        src = str(edge["src"])
        dst = str(edge["dst"])
        op = "-.->" if edge.get("style") == "dashed" else "-->"
        raw_lbl = edge.get("label") or ""
        if raw_lbl:
            elabel = escape_mermaid_label(
                raw_lbl, known_paths=known_paths, output_dir=output_dir, max_len=80
            )
            lines.append(f'    {src} {op}|"{elabel}"| {dst}')
        else:
            lines.append(f"    {src} {op} {dst}")

    lines.extend(
        [
            "    classDef inputNode fill:#f4f6f8,stroke:#5c6b73,color:#1f2933;",
            "    classDef completed fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20;",
            (
                "    classDef repair fill:#fff8e1,stroke:#ef6c00,"
                "color:#e65100,stroke-dasharray:4 2;"
            ),
            "    classDef fallback fill:#e3f2fd,stroke:#1565c0,color:#0d47a1;",
            (
                "    classDef failed fill:#ffebee,stroke:#c62828,"
                "color:#b71c1c,stroke-width:2px;"
            ),
            (
                "    classDef skipped fill:#f5f5f5,stroke:#9e9e9e,"
                "color:#616161,stroke-dasharray:5 5;"
            ),
        ]
    )
    for cname, members in class_buckets.items():
        if members:
            lines.append(f"    class {','.join(members)} {cname}")
    return "\n".join(lines) + "\n"


def _strip_mermaid_fences(source: str) -> str:
    lines = source.strip().splitlines()
    if lines and lines[0].strip().lower().startswith("```mermaid"):
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
    return "\n".join(lines)


def _has_cycle(node_ids: set[str], edges: Sequence[tuple[str, str]]) -> bool:
    indeg = {nid: 0 for nid in node_ids}
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for src, dst in edges:
        if src in indeg and dst in indeg:
            adj[src].append(dst)
            indeg[dst] += 1
    queue = deque([nid for nid, deg in indeg.items() if deg == 0])
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    return visited != len(node_ids)


def _parse_mermaid_body(
    raw_lines: Sequence[str],
) -> tuple[
    set[str], list[tuple[str, str, str]], set[str], list[tuple[str, str]], list[str]
]:
    declared_nodes: set[str] = set()
    edges: list[tuple[str, str, str]] = []
    class_defs: set[str] = set()
    class_refs: list[tuple[str, str]] = []
    errors: list[str] = []
    for lineno, line in enumerate(raw_lines, start=2):
        if line.startswith("%%"):
            continue
        cm = _CLASSDEF_RE.match(line)
        if cm:
            class_defs.add(cm.group("name"))
            continue
        cam = _CLASS_ASSIGN_RE.match(line)
        if cam:
            cname = cam.group("name")
            for nid in (part.strip() for part in cam.group("nodes").split(",")):
                class_refs.append((nid, cname))
            continue
        em = _EDGE_LINE_RE.match(line)
        if em:
            edges.append((em.group("src"), em.group("dst"), em.group("op")))
            continue
        nm = _NODE_DECL_RE.match(line.rstrip(";"))
        if nm:
            nid = nm.group("id")
            if nid in declared_nodes:
                errors.append(f"Line {lineno}: duplicate node declaration {nid!r}")
            declared_nodes.add(nid)
            continue
        errors.append(f"Line {lineno}: unrecognized Mermaid syntax {line!r}")
    return declared_nodes, edges, class_defs, class_refs, errors


def parse_and_validate_mermaid(
    source: str,
    *,
    expected_graph: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Offline Mermaid flowchart syntax, DAG, escaping, and dependency validator."""
    text = _strip_mermaid_fences(source)
    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return {
            "valid": False,
            "direction": None,
            "node_count": 0,
            "edge_count": 0,
            "errors": ["Empty Mermaid flowchart."],
            "has_cycle": False,
            "leaked_paths": [],
        }

    header = raw_lines[0].rstrip(";")
    hm = re.match(r"^(?:flowchart|graph)\s+([A-Za-z]+)$", header)
    direction = hm.group(1).upper() if hm else None
    errors: list[str] = []
    if not hm or direction not in _MERMAID_DIRECTIONS:
        errors.append(f"Invalid Mermaid flowchart header: {raw_lines[0]!r}")

    declared_nodes, edges, class_defs, class_refs, body_errors = _parse_mermaid_body(
        raw_lines[1:]
    )
    errors.extend(body_errors)
    for src, dst, _op in edges:
        if src not in declared_nodes:
            errors.append(f"Edge source {src!r} is not declared")
        if dst not in declared_nodes:
            errors.append(f"Edge target {dst!r} is not declared")
    for nid, cname in class_refs:
        if nid not in declared_nodes:
            errors.append(f"Class assignment references undeclared node {nid!r}")
        if cname not in class_defs:
            errors.append(f"Class assignment references undefined classDef {cname!r}")

    edge_pairs = [(src, dst) for src, dst, _ in edges]
    cyclic = _has_cycle(declared_nodes, edge_pairs)
    if cyclic:
        errors.append("Mermaid graph contains a cycle (must be a DAG)")

    leaked_paths = has_local_absolute_path(text)
    if leaked_paths:
        errors.append(f"Leaked machine-local absolute paths: {leaked_paths[:3]}")

    if expected_graph is not None:
        exp_nodes = {str(n["node_id"]) for n in expected_graph.get("nodes") or ()}
        exp_edges = {
            (str(e["src"]), str(e["dst"])) for e in expected_graph.get("edges") or ()
        }
        if declared_nodes != exp_nodes:
            errors.append(
                f"Node mismatch: expected {sorted(exp_nodes)}, "
                f"got {sorted(declared_nodes)}"
            )
        if set(edge_pairs) != exp_edges:
            errors.append(
                f"Edge mismatch: expected {sorted(exp_edges)}, got {sorted(edge_pairs)}"
            )

    return {
        "valid": not errors,
        "direction": direction,
        "node_count": len(declared_nodes),
        "edge_count": len(edges),
        "nodes": sorted(declared_nodes),
        "edges": edge_pairs,
        "errors": errors,
        "has_cycle": cyclic,
        "leaked_paths": leaked_paths,
    }
