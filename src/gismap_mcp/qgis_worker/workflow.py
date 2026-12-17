"""Declarative parallel DAG workflow and batch execution engine.

Exposed cleanly through the existing ``search_qgis_algorithms`` and
``run_qgis_algorithm`` tools (``gismap:workflow`` and ``gismap:batch``) so
multi-step GIS pipelines collapse from dozens of serial MCP/LLM turns into
one parallel, RAM-chained call without expanding the 17-tool MCP contract.
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Mapping

from gismap_mcp.qgis_worker import turbo

WORKFLOW_ALGO_ID = "gismap:workflow"
BATCH_ALGO_ID = "gismap:batch"

_REF_FULL_RE = re.compile(
    r"^\$(?:\{([A-Za-z0-9_.-]+(?:\[\d+\])?)\}|([A-Za-z0-9_.-]+(?:\[\d+\])?))$"
)
_REF_INLINE_RE = re.compile(
    r"\$\{([A-Za-z0-9_.-]+(?:\[\d+\])?)\}|\$([A-Za-z0-9_.-]+\.[A-Za-z0-9_.\[\]-]+)"
)

# Actions that touch Qt's QgsProject.instance() / QgsLayoutExporter / Processing
# singletons when run on QGIS C++ objects.
QT_SINGLETON_LOCK = turbo.QT_SINGLETON_LOCK

_THREAD_SAFE_ACTIONS = frozenset(
    {
        "reproject_layer",
        "buffer_layer",
        "clip_layer",
        "kernel_density",
        "zonal_statistics",
        "raster_calculator",
    }
)

_SUPPORTED_ACTIONS = frozenset(
    {
        "inspect_layer",
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
        "overlay_layers",
        "spatial_join",
        "kernel_density",
        "zonal_statistics",
        "raster_calculator",
        "search_qgis_algorithms",
        "run_qgis_algorithm",
        "list_cartography_presets",
        "style_layer",
        "create_map_layout",
        "export_map",
    }
)


def _parameter(
    name,
    description,
    kind,
    *,
    optional=True,
    default=None,
    destination=False,
    advanced=False,
    hidden=False,
):
    return {
        "name": name,
        "description": description,
        "type": kind,
        "optional": optional,
        "advanced": advanced,
        "hidden": hidden,
        "destination": destination,
        "default": default,
    }


def _workflow_parameters():
    return [
        _parameter(
            "steps",
            "List of {id, action, params, depends_on?, persist?} objects",
            "list",
            optional=False,
        ),
        _parameter(
            "max_workers", "Max concurrent DAG workers (1-16)", "number", default=8
        ),
        _parameter(
            "verify_level",
            "'final' (fast intermediate verification) or 'all'",
            "string",
            default="final",
        ),
        _parameter(
            "use_cache",
            "Reuse deterministic cached outputs when inputs match",
            "boolean",
            default=False,
        ),
    ]


def _batch_parameters():
    return [
        _parameter("action", "Target GISMap action name", "string", optional=False),
        _parameter(
            "items", "List of parameter dicts for each item", "list", optional=False
        ),
        _parameter(
            "max_workers", "Max concurrent batch workers (1-16)", "number", default=8
        ),
    ]


def _analysis_parameters():
    return [
        _parameter(
            "request",
            "Chinese or English analysis intent, e.g. 'buffer points 1000米 and clip "
            "to the study polygon'",
            "string",
        ),
        _parameter(
            "goal",
            "Structured goal {kind|action, params?, ...} when a text intent is not "
            "wanted",
            "object",
        ),
        _parameter(
            "inputs",
            "Absolute local dataset paths (max 8); roles are inferred from inspected "
            "type, CRS, fields and extent",
            "list",
            optional=False,
        ),
        _parameter(
            "output_dir",
            "Existing empty absolute folder for analysis results",
            "string",
            optional=False,
            destination=True,
        ),
        _parameter(
            "recipe_dir",
            "Separate existing empty absolute folder for the optional replay bundle",
            "string",
            destination=True,
        ),
        _parameter(
            "recipe_input_root",
            "Optional absolute input root for remapping with recipe_dir. "
            "Keep both output folders outside this root.",
            "string",
        ),
        _parameter(
            "execute",
            "false returns a validated plan without writing any output",
            "boolean",
            default=True,
        ),
        _parameter(
            "crs",
            "Explicit metric projected target CRS (e.g. EPSG:4526); otherwise shared "
            "or recommended",
            "string",
        ),
        _parameter(
            "make_map",
            "Ask analysis_delivery to build a map of the primary result",
            "boolean",
            default=False,
        ),
        _parameter(
            "options",
            "Explicit settings: distance_m/distance_km, segments, dissolve, "
            "statistics, band, operation, role indexes, ...",
            "object",
        ),
    ]


def synthetic_algorithm_summaries(
    *, include_parameters: bool = False
) -> list[dict[str, Any]]:
    """Return algorithm metadata entries for ``search_qgis_algorithms``."""

    from gismap_mcp.qgis_worker.analysis_planner import (
        ANALYSIS_ALGO_ID,
        ANALYSIS_DISPLAY_NAME,
    )

    wf_summary: dict[str, Any] = {
        "id": WORKFLOW_ALGO_ID,
        "display_name": "GISMap Parallel DAG Workflow",
        "provider": "gismap",
        "provider_name": "GISMap Turbo",
        "short_description": (
            "Execute a multi-step spatial analysis and cartography DAG in one call "
            "with automatic parallel execution, $step_id.output_path references, and "
            "optional zero-disk RAM intermediates (persist=false)."
        ),
        "group": "Workflow & Batch",
    }
    batch_summary: dict[str, Any] = {
        "id": BATCH_ALGO_ID,
        "display_name": "GISMap Parallel Batch Executor",
        "provider": "gismap",
        "provider_name": "GISMap Turbo",
        "short_description": (
            "Execute multiple independent calls to one GISMap action concurrently "
            "across CPU cores in a single MCP request."
        ),
        "group": "Workflow & Batch",
    }
    analysis_summary: dict[str, Any] = {
        "id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "provider_name": "GISMap Turbo",
        "short_description": (
            "Plan and run a bounded goal-based spatial analysis from a Chinese or "
            "English intent or structured goal: buffers/proximity, clip, overlay, "
            "spatial join and zonal statistics with automatic input inspection, safe "
            "metric CRS selection, geometry repair on copies and quality-delivered "
            "reports. 智能空间分析工作流：缓冲邻近、裁剪叠加、空间连接与分区统计。"
        ),
        "group": "Workflow & Batch",
    }
    if include_parameters:
        wf_summary["parameters"] = _workflow_parameters()
        wf_summary["outputs"] = [
            {
                "name": "results",
                "description": "Per-step execution results keyed by step id",
                "type": "dict",
            }
        ]
        batch_summary["parameters"] = _batch_parameters()
        batch_summary["outputs"] = [
            {
                "name": "results",
                "description": "Ordered list of item results",
                "type": "list",
            }
        ]
        analysis_summary["parameters"] = _analysis_parameters()
        analysis_summary["outputs"] = [
            {
                "name": "plan",
                "description": "Validated plan: goal, inputs, crs, steps and warnings",
                "type": "dict",
            },
            {
                "name": "results",
                "description": (
                    "Ordered executed steps {id, action, path, metrics}; the last is "
                    "primary"
                ),
                "type": "list",
            },
            {
                "name": "delivery",
                "description": (
                    "analysis_delivery payload: quality, summary, report_path, map, "
                    "review_required"
                ),
                "type": "dict",
            },
        ]
    return [wf_summary, batch_summary, analysis_summary]


def _parse_ref_path(expr: str) -> tuple[str, list[str | int]]:
    parts: list[str | int] = []
    tokens = expr.split(".")
    step_id = tokens[0]
    for raw in tokens[1:]:
        m = re.match(r"^([A-Za-z0-9_-]+)\[(\d+)\]$", raw)
        if m:
            parts.append(m.group(1))
            parts.append(int(m.group(2)))
        else:
            parts.append(raw)
    if not parts:
        parts = ["output_path"]
    return step_id, parts


def extract_referenced_steps(value: Any) -> set[str]:
    """Find all upstream ``step_id`` tokens referenced via ``$step_id...`` in
    *value*."""

    found: set[str] = set()
    if isinstance(value, str):
        full = _REF_FULL_RE.match(value.strip())
        if full:
            step_id, _ = _parse_ref_path(full.group(1) or full.group(2))
            found.add(step_id)
            return found
        for m in _REF_INLINE_RE.finditer(value):
            expr = m.group(1) or m.group(2)
            step_id, _ = _parse_ref_path(expr)
            found.add(step_id)
        return found
    if isinstance(value, Mapping):
        for v in value.values():
            found.update(extract_referenced_steps(v))
    elif isinstance(value, (list, tuple)):
        for v in value:
            found.update(extract_referenced_steps(v))
    return found


def _lookup_ref(results: Mapping[str, dict[str, Any]], expr: str) -> Any:
    step_id, path = _parse_ref_path(expr)
    if step_id not in results:
        raise KeyError(f"Referenced step '{step_id}' has no recorded result")
    cur: Any = results[step_id]
    for key in path:
        if isinstance(key, int):
            cur = cur[key]
        elif isinstance(cur, Mapping):
            cur = cur[key]
        else:
            raise KeyError(f"Cannot resolve '{key}' on {type(cur).__name__} in ${expr}")
    return cur


def resolve_refs(value: Any, results: Mapping[str, dict[str, Any]]) -> Any:
    """Recursively resolve ``$step_id.field`` references against completed step
    results."""

    if isinstance(value, str):
        stripped = value.strip()
        full = _REF_FULL_RE.match(stripped)
        if full:
            return _lookup_ref(results, full.group(1) or full.group(2))

        def _repl(match: re.Match[str]) -> str:
            expr = match.group(1) or match.group(2)
            return str(_lookup_ref(results, expr))

        return _REF_INLINE_RE.sub(_repl, value)
    if isinstance(value, Mapping):
        return {str(k): resolve_refs(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_refs(v, results) for v in value]
    if isinstance(value, tuple):
        return [resolve_refs(v, results) for v in value]
    return value


def _step_has_output_consumers(step_id: str, steps: list[dict[str, Any]]) -> set[str]:
    """Return actions that directly consume *step_id*'s output."""

    consumers: set[str] = set()
    for other in steps:
        refs = extract_referenced_steps(other.get("params") or {})
        if step_id in refs:
            consumers.add(str(other.get("action") or ""))
    return consumers


def _can_stay_in_memory(step: Mapping[str, Any], steps: list[dict[str, Any]]) -> bool:
    """Only keep a step's output in RAM when explicitly requested and valid."""

    if step.get("persist", True):
        return False
    params = step.get("params") or {}
    if params.get("output_path"):
        return False
    action = str(step.get("action") or "")
    if {"create_map_layout", "style_layer", "export_map"} & _step_has_output_consumers(
        str(step.get("id") or ""), steps
    ):
        return False
    return action in {
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
        "kernel_density",
        "raster_calculator",
        "zonal_statistics",
        "run_qgis_algorithm",
    }


def _default_handler(action: str, params: dict[str, Any]) -> dict[str, Any]:
    from gismap_mcp.qgis_worker import layout, processing, styling
    from gismap_mcp.qgis_worker.inspect import inspect_dataset

    if action == "inspect_layer":
        path = params.get("path")
        if not path:
            raise ValueError("inspect_layer requires a 'path' parameter")
        return inspect_dataset(
            str(path),
            sample_limit=int(params.get("sample_limit", 5)),
            include_invalid_geometry_count=bool(
                params.get("include_invalid_geometry_count", True)
            ),
        )
    if action == "list_cartography_presets":
        return layout.list_cartography_presets(params)
    if action == "style_layer":
        return styling.style_layer(params)
    if action in ("create_map_layout", "export_map"):
        return getattr(layout, action)(params)
    handler = getattr(processing, action, None)
    if handler is None:
        raise ValueError(f"Unsupported workflow action: {action}")
    return handler(params)


_MAIN_THREAD_ACTIONS = frozenset({"style_layer", "create_map_layout", "export_map"})


def _needs_qt_lock(action: str, params: Mapping[str, Any]) -> bool:
    if action in _THREAD_SAFE_ACTIONS and turbo.turbo_enabled():
        # Note: if an edge case triggers QGIS Processing fallback inside one of
        # these handlers, processing.run_algorithm itself acquires QT_SINGLETON_LOCK.
        return False
    if action == "run_qgis_algorithm":
        algo_id = str(params.get("algorithm_id") or "").strip().lower()
        if algo_id in {
            "gdal:rasterize",
            "gdal:proximity",
            "native:fillnodata",
            "native:countpointsinpolygon",
            "gdal:cliprasterbymasklayer",
            "gdal:warpreproject",
            "native:slope",
            "gdal:hillshade",
            "native:hillshade",
        } and turbo.turbo_enabled():
            return False
    return True


def _collect_persisted_outputs(results: Mapping[str, dict[str, Any]]) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        if not isinstance(raw, str) or not raw or turbo.is_mem_uri(raw):
            return
        p = Path(raw)
        if p.is_file():
            key = os.path.normcase(str(p.resolve()))
            if key not in seen:
                seen.add(key)
                paths.append(p.resolve())

    def _visit_result(node: Any) -> None:
        if not isinstance(node, Mapping):
            return
        _add(node.get("output_path"))
        _add(node.get("project_path"))
        _add(node.get("qpt_path"))
        _add(node.get("qml_path"))
        for entry in node.get("output_paths") or []:
            _add(entry)
        for exp in node.get("exports") or []:
            if isinstance(exp, Mapping):
                _add(exp.get("path"))
        nested_export = node.get("export")
        if isinstance(nested_export, Mapping):
            _visit_result(nested_export)

    for res in results.values():
        _visit_result(res)
    return paths


def _validated_steps(raw_steps):
    from gismap_mcp.qgis_worker.processing import ProcessingError

    steps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    declared_outputs: dict[str, str] = {}
    for index, raw in enumerate(raw_steps):
        if not isinstance(raw, Mapping):
            raise ProcessingError(
                f"Workflow step {index} must be an object",
                code="INVALID_PARAMETER",
            )
        step_id = str(raw.get("id") or f"step_{index + 1}").strip()
        if not step_id or step_id in seen_ids:
            raise ProcessingError(
                f"Duplicate or empty workflow step id: {step_id!r}",
                code="INVALID_PARAMETER",
            )
        seen_ids.add(step_id)
        action = str(raw.get("action") or "").strip()
        if action not in _SUPPORTED_ACTIONS:
            raise ProcessingError(
                f"Unsupported workflow action {action!r} on step '{step_id}'",
                code="INVALID_PARAMETER",
                details={"supported_actions": sorted(_SUPPORTED_ACTIONS)},
            )
        step_params = dict(raw.get("params") or {})
        out_path = step_params.get("output_path")
        if (
            isinstance(out_path, str)
            and out_path.strip()
            and not out_path.startswith("$")
        ):
            norm = os.path.normcase(str(Path(out_path).expanduser().resolve()))
            if norm in declared_outputs:
                raise ProcessingError(
                    f"Steps '{declared_outputs[norm]}' and '{step_id}' write to the "
                    "same output_path",
                    code="OUTPUT_PATH_CONFLICT",
                    details={"output_path": out_path},
                )
            declared_outputs[norm] = step_id
        steps.append(
            {
                "id": step_id,
                "action": action,
                "params": step_params,
                "depends_on": list(raw.get("depends_on") or []),
                "persist": bool(raw.get("persist", True)),
            }
        )
    return steps, seen_ids


def _workflow_graph(steps, seen_ids):
    from gismap_mcp.qgis_worker.processing import ProcessingError

    # Build dependency graph & detect cycles via Kahn topological sort
    deps: dict[str, set[str]] = {}
    dependents: dict[str, set[str]] = {s["id"]: set() for s in steps}
    by_id = {s["id"]: s for s in steps}
    for s in steps:
        sid = s["id"]
        step_deps = {str(d) for d in s["depends_on"]}
        step_deps.update(extract_referenced_steps(s["params"]))
        step_deps.discard(sid)
        unknown = step_deps - seen_ids
        if unknown:
            raise ProcessingError(
                f"Workflow step '{sid}' depends on unknown step(s): {sorted(unknown)}",
                code="INVALID_PARAMETER",
            )
        deps[sid] = step_deps
        for parent in step_deps:
            dependents[parent].add(sid)

    indegree = {sid: len(parents) for sid, parents in deps.items()}
    topo_queue = [s["id"] for s in steps if indegree[s["id"]] == 0]
    visited = 0
    tmp_indeg = dict(indegree)
    q = list(topo_queue)
    while q:
        node = q.pop(0)
        visited += 1
        for child in dependents[node]:
            tmp_indeg[child] -= 1
            if tmp_indeg[child] == 0:
                q.append(child)
    if visited != len(steps):
        raise ProcessingError(
            "Workflow DAG contains a dependency cycle",
            code="INVALID_PARAMETER",
        )

    return by_id, dependents, indegree


def _execute_graph(steps, graph, dispatch_fn, mem_prefix, max_workers):
    by_id, dependents, indegree = graph
    results: dict[str, dict[str, Any]] = {}
    timings: dict[str, float] = {}
    lock = threading.Lock()

    def _run_step(step: dict[str, Any]) -> tuple[str, dict[str, Any], float]:
        sid = step["id"]
        action = step["action"]
        with lock:
            resolved_params = resolve_refs(step["params"], results)
        if _can_stay_in_memory(step, steps):
            resolved_params["output_path"] = f"{mem_prefix}{sid}"
        t0 = time.perf_counter()
        if _needs_qt_lock(action, resolved_params):
            with QT_SINGLETON_LOCK:
                res = dispatch_fn(action, resolved_params)
        else:
            res = dispatch_fn(action, resolved_params)
        dt = round(time.perf_counter() - t0, 4)
        if (
            isinstance(res, dict)
            and "output_path" not in res
            and isinstance(res.get("output_paths"), list)
            and len(res["output_paths"]) == 1
        ):
            res = {**res, "output_path": res["output_paths"][0]}
        return sid, res, dt

    remaining_deps = dict(indegree)
    ready = [by_id[s["id"]] for s in steps if remaining_deps[s["id"]] == 0]
    in_flight: dict[Any, str] = {}
    with ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix="gismap-dag"
    ) as pool:
        while ready or in_flight:
            main_step: dict[str, Any] | None = None
            remaining_ready: list[dict[str, Any]] = []
            for st in ready:
                if st["action"] in _MAIN_THREAD_ACTIONS or _needs_qt_lock(
                    st["action"], st["params"]
                ):
                    if main_step is None:
                        main_step = st
                    else:
                        remaining_ready.append(st)
                    continue
                if len(in_flight) >= max_workers:
                    remaining_ready.append(st)
                    continue
                fut = pool.submit(_run_step, st)
                in_flight[fut] = st["id"]

            ready = remaining_ready
            if main_step is not None:
                sid, step_res, dt = _run_step(main_step)
                with lock:
                    results[sid] = step_res
                    timings[sid] = dt
                for child in dependents[sid]:
                    remaining_deps[child] -= 1
                    if remaining_deps[child] == 0:
                        ready.append(by_id[child])
                continue

            if not in_flight:
                break
            done, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
            for fut in done:
                sid = in_flight.pop(fut)
                _, step_res, dt = fut.result()
                with lock:
                    results[sid] = step_res
                    timings[sid] = dt
                for child in dependents[sid]:
                    remaining_deps[child] -= 1
                    if remaining_deps[child] == 0:
                        ready.append(by_id[child])
    return results, timings


def _resolve_workflow_flags(
    params: Mapping[str, Any],
) -> tuple[bool, str | None, str | None, str | None]:
    from gismap_mcp.qgis_worker.processing import ProcessingError

    execute = True
    if "execute" in params:
        val = params["execute"]
        if not isinstance(val, bool):
            raise ProcessingError("execute must be a boolean", code="INVALID_PARAMETER")
        execute = val
    if "plan_only" in params:
        plan_only = params["plan_only"]
        if not isinstance(plan_only, bool):
            raise ProcessingError(
                "plan_only must be a boolean", code="INVALID_PARAMETER"
            )
        if "execute" in params and plan_only == execute:
            raise ProcessingError(
                "execute and plan_only conflict; pass only one of them",
                code="CONFLICTING_SETTINGS",
            )
        execute = not plan_only
    recipe_dir = params.get("recipe_dir")
    if recipe_dir is not None and not isinstance(recipe_dir, str):
        raise ProcessingError(
            "recipe_dir must be a directory path string", code="INVALID_PARAMETER"
        )
    output_dir = params.get("output_dir")
    if output_dir is not None and not isinstance(output_dir, str):
        raise ProcessingError(
            "output_dir must be a directory path string", code="INVALID_PARAMETER"
        )
    input_root = params.get("input_root")
    if input_root is not None and not isinstance(input_root, str):
        raise ProcessingError(
            "input_root must be a directory path string", code="INVALID_PARAMETER"
        )
    return execute, recipe_dir, output_dir, input_root


def _workflow_plan_payload(
    steps: list[dict[str, Any]],
    *,
    max_workers: int,
    recipe_dir: str | None,
    recipe_preview: Mapping[str, Any] | None,
) -> dict[str, Any]:
    plan_payload: dict[str, Any] = {
        "algorithm_id": WORKFLOW_ALGO_ID,
        "display_name": "GISMap Parallel DAG Workflow",
        "provider": "gismap",
        "ok": True,
        "mode": "plan",
        "step_count": len(steps),
        "max_workers": max_workers,
        "steps": {
            s["id"]: {"action": s["action"], "depends_on": s["depends_on"]}
            for s in steps
        },
        "output_paths": [],
    }
    if recipe_preview is not None:
        plan_payload["reproducibility"] = {
            "mode": "plan",
            "recipe_dir": recipe_dir,
            "frozen_digest_sha256": recipe_preview["frozen_digest_sha256"],
        }
    return plan_payload


def _assemble_workflow_payload(
    steps: list[dict[str, Any]],
    results: Mapping[str, dict[str, Any]],
    timings: Mapping[str, float],
    *,
    max_workers: int,
    elapsed: float,
) -> dict[str, Any]:
    summary_steps = {
        s["id"]: {
            "action": s["action"],
            "elapsed_seconds": timings[s["id"]],
            "output_path": (
                results[s["id"]].get("output_path")
                or results[s["id"]].get("project_path")
            ),
            "result": results[s["id"]],
        }
        for s in steps
    }
    return {
        "algorithm_id": WORKFLOW_ALGO_ID,
        "display_name": "GISMap Parallel DAG Workflow",
        "provider": "gismap",
        "step_count": len(steps),
        "max_workers": max_workers,
        "steps": summary_steps,
        "timings_seconds": dict(timings),
        "output_paths": [str(p) for p in _collect_persisted_outputs(results)],
        "cache_hit": False,
        "algorithm": {
            "id": WORKFLOW_ALGO_ID,
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def run_workflow(
    params: Mapping[str, Any],
    *,
    executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a validated DAG of GISMap actions with parallel ready scheduling."""

    from gismap_mcp.qgis_worker.processing import ProcessingError

    if "_b03_frozen_analysis" in params:
        from gismap_mcp.qgis_worker import analysis_engine

        return analysis_engine.run_frozen_analysis_recipe(
            params["_b03_frozen_analysis"]
        )

    raw_steps = params.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ProcessingError(
            "gismap:workflow requires a non-empty 'steps' list",
            code="INVALID_PARAMETER",
        )

    execute, recipe_dir, wf_output_dir, wf_input_root = _resolve_workflow_flags(params)
    default_workers = min(4, max(2, (os.cpu_count() or 4) // 4))
    max_workers = max(1, min(int(params.get("max_workers") or default_workers), 8))
    verify_level = str(params.get("verify_level") or "final").strip().lower()
    use_cache = bool(params.get("use_cache", False)) and recipe_dir is None
    cleanup_mem = bool(params.get("cleanup_mem", True))

    steps, seen_ids = _validated_steps(raw_steps)
    graph = _workflow_graph(steps, seen_ids)
    recipe_preview = None
    if recipe_dir is not None:
        from gismap_mcp.qgis_worker import analysis_reproducibility as repro

        recipe_preview = repro.preflight_workflow_recipe_export(
            steps, recipe_dir=recipe_dir, output_dir=wf_output_dir,
            input_root=wf_input_root, max_workers=max_workers,
        )

    if not execute:
        return _workflow_plan_payload(
            steps, max_workers=max_workers, recipe_dir=recipe_dir,
            recipe_preview=recipe_preview,
        )

    cache_key: str | None = None
    if use_cache:
        cache_key = turbo.workflow_fingerprint(
            {"steps": raw_steps, "verify_level": verify_level}
        )
        cached = turbo.try_load_cached_workflow(cache_key)
        if cached is not None:
            return cached

    run_id = uuid.uuid4().hex[:10]
    mem_prefix = f"{turbo.MEM_PREFIX}wf_{run_id}/"
    dispatch_fn = executor or _default_handler
    turbo.configure_gdal_speed_options()
    started = time.perf_counter()
    try:
        results, timings = _execute_graph(
            steps, graph, dispatch_fn, mem_prefix, max_workers
        )
    finally:
        if cleanup_mem:
            turbo.STORE.clear_prefix(mem_prefix)

    payload = _assemble_workflow_payload(
        steps, results, timings, max_workers=max_workers,
        elapsed=round(time.perf_counter() - started, 4),
    )
    if recipe_dir is not None:
        from gismap_mcp.qgis_worker import analysis_reproducibility as repro

        payload["reproducibility"] = repro.finalize_workflow_recipe_export(
            steps, results, recipe_dir=recipe_dir, output_dir=wf_output_dir,
            input_root=wf_input_root, max_workers=max_workers,
        )
    if use_cache and cache_key:
        turbo.save_cached_workflow(
            cache_key, payload, _collect_persisted_outputs(results)
        )
    return payload


def run_batch(
    params: Mapping[str, Any],
    *,
    executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a homogeneous batch of independent GISMap actions in parallel."""

    from gismap_mcp.qgis_worker.processing import ProcessingError

    action = str(params.get("action") or "").strip()
    items = params.get("items")
    if action not in _SUPPORTED_ACTIONS:
        raise ProcessingError(
            f"Unsupported batch action: {action!r}",
            code="INVALID_PARAMETER",
            details={"supported_actions": sorted(_SUPPORTED_ACTIONS)},
        )
    if not isinstance(items, list) or not items:
        raise ProcessingError(
            "gismap:batch requires a non-empty 'items' list",
            code="INVALID_PARAMETER",
        )
    default_workers = min(4, max(2, (os.cpu_count() or 4) // 4))
    max_workers = int(params.get("max_workers") or default_workers)
    max_workers = max(1, min(max_workers, 8))
    dispatch_fn = executor or _default_handler
    turbo.configure_gdal_speed_options()

    started = time.perf_counter()

    def _run_one(item: Mapping[str, Any]) -> dict[str, Any]:
        item_params = dict(item)
        if _needs_qt_lock(action, item_params):
            with QT_SINGLETON_LOCK:
                return dispatch_fn(action, item_params)
        return dispatch_fn(action, item_params)

    if action in _MAIN_THREAD_ACTIONS or any(
        _needs_qt_lock(action, it) for it in items
    ):
        results = [_run_one(item) for item in items]
    else:
        with ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="gismap-batch"
        ) as pool:
            results = list(pool.map(_run_one, items))

    elapsed = round(time.perf_counter() - started, 4)
    return {
        "algorithm_id": BATCH_ALGO_ID,
        "display_name": "GISMap Parallel Batch Executor",
        "provider": "gismap",
        "action": action,
        "count": len(results),
        "results": results,
        "output_paths": [
            str(r["output_path"])
            for r in results
            if isinstance(r, Mapping) and isinstance(r.get("output_path"), str)
        ],
        "algorithm": {
            "id": BATCH_ALGO_ID,
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }
