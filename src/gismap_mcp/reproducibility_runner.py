"""Dual-process replay orchestrator and Section 4 semantic comparator (0.9.0 B03).

This module runs in standard Python (never imports PyQGIS).  It connects to
the isolated PyQGIS worker through ``QGISBackend.execute`` (or a caller-supplied
backend), runs zero-write preflight checks, executes frozen ``gismap:analysis``
or allowlisted ``gismap:workflow`` recipes, and compares replayed outputs
against expected metadata using Section 4 numerical tolerances.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.backends.desktop import create_backend
from gismap_mcp.reproducibility_bundle import (
    build_environment_manifest,
    preflight_recipe_bundle,
    write_recipe_bundle,
)
from gismap_mcp.reproducibility_recipe import (
    ENV_FILENAME,
    RECIPE_FILENAME,
    RecipeError,
    build_recipe_from_analysis_plan,
    is_within_dir,
    json_safe,
    sha256_file,
    validate_safe_rel_path,
)

FLOAT32_DTYPES = frozenset({"Float32", "CFloat32"})
_DEFAULT_METRIC_KEYS = (
    "feature_count",
    "distance_m",
    "target_crs",
    "operation",
    "band",
    "statistics",
    "width",
    "height",
    "band_count",
)


def _close_float(actual: float, expected: float, *, float32: bool = False) -> bool:
    if not (math.isfinite(actual) and math.isfinite(expected)):
        return False
    atol = 1e-5 if float32 else 1e-8
    rtol = 1e-5 if float32 else 1e-6
    return abs(actual - expected) <= atol + rtol * abs(expected)


def probe_worker_environment(backend: QGISBackend) -> dict[str, Any]:
    """Query the worker's live QGIS/GDAL/PROJ environment via ``QGISBackend``."""

    try:
        report = backend.execute("check_environment", {})
    except BackendError as exc:
        raise RecipeError(
            f"QGIS worker environment unavailable: {exc}",
            code="MISSING_DEPENDENCY",
            details={"cause": exc.code, "message": str(exc)},
        ) from exc
    except Exception as exc:
        raise RecipeError(
            f"Failed to probe QGIS worker environment: {exc}",
            code="MISSING_DEPENDENCY",
            details={"exception": type(exc).__name__},
        ) from exc
    if not isinstance(report, Mapping) or not report.get("qgis_version"):
        raise RecipeError(
            "Worker environment report missing qgis_version",
            code="MISSING_DEPENDENCY",
        )
    return dict(report)


def _extract_actual_paths(
    source_kind: str,
    raw_result: Mapping[str, Any],
    resolved_steps: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    by_id: dict[str, str] = {}
    if source_kind == "gismap:analysis":
        for item in raw_result.get("results") or []:
            if isinstance(item, Mapping) and item.get("id") and item.get("path"):
                by_id[str(item["id"])] = str(item["path"])
        return by_id
    steps_map = raw_result.get("steps") or {}
    if isinstance(steps_map, Mapping):
        for sid, entry in steps_map.items():
            if isinstance(entry, Mapping):
                out = entry.get("output_path")
                if isinstance(out, str) and out and not out.startswith("mem://"):
                    by_id[str(sid)] = out
    for step in resolved_steps:
        sid = str(step["id"])
        if sid not in by_id:
            out = (step.get("params") or {}).get("output_path")
            if isinstance(out, str) and out and not out.startswith("mem://"):
                by_id[sid] = out
    return by_id


def _compare_numeric_map(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
    *,
    float32: bool,
    prefix: str,
) -> list[str]:
    mismatches: list[str] = []
    for key, exp_val in expected.items():
        act_val = actual.get(key)
        if exp_val is None and act_val is None:
            continue
        if isinstance(exp_val, (int, float)) and not isinstance(exp_val, bool):
            if not isinstance(act_val, (int, float)) or isinstance(act_val, bool):
                mismatches.append(
                    f"{prefix}.{key}: expected {exp_val!r}, got {act_val!r}"
                )
            elif not _close_float(float(act_val), float(exp_val), float32=float32):
                mismatches.append(
                    f"{prefix}.{key}: {act_val!r} differs from {exp_val!r}"
                )
        elif act_val != exp_val:
            mismatches.append(f"{prefix}.{key}: {act_val!r} != {exp_val!r}")
    return mismatches


def _compare_sample_rows(
    expected_rows: Sequence[Mapping[str, Any]],
    actual_rows: Sequence[Mapping[str, Any]],
    *,
    label: str,
) -> list[str]:
    diffs: list[str] = []
    if len(expected_rows) != len(actual_rows):
        return [
            f"{label}.sample_rows: {len(actual_rows)} != {len(expected_rows)}"
        ]
    for idx, (er, ar) in enumerate(zip(expected_rows, actual_rows)):
        ea = er.get("attributes") or {}
        aa = ar.get("attributes") or {}
        if isinstance(ea, Mapping) and isinstance(aa, Mapping):
            diffs.extend(
                _compare_numeric_map(
                    ea, aa, float32=False, prefix=f"{label}.row[{idx}]"
                )
            )
    return diffs


def compare_layer_metadata(
    expected_meta: Mapping[str, Any],
    actual_meta: Mapping[str, Any],
    *,
    label: str = "output",
) -> list[str]:
    """Compare two ``inspect_layer`` metadata dicts under Section 4 rules."""

    diffs: list[str] = []
    exp_type = expected_meta.get("layer_type")
    act_type = actual_meta.get("layer_type")
    if exp_type != act_type:
        return [f"{label}.layer_type: {act_type!r} != {exp_type!r}"]

    exp_crs = (expected_meta.get("crs") or {}).get("authid")
    act_crs = (actual_meta.get("crs") or {}).get("authid")
    if exp_crs != act_crs:
        diffs.append(f"{label}.crs: {act_crs!r} != {exp_crs!r}")

    if exp_type == "vector":
        for key in ("feature_count", "geometry_class", "invalid_geometry_count"):
            if expected_meta.get(key) != actual_meta.get(key):
                diffs.append(
                    f"{label}.{key}: {actual_meta.get(key)!r} != "
                    f"{expected_meta.get(key)!r}"
                )
        exp_fields = [
            (f.get("name"), f.get("type"))
            for f in (expected_meta.get("fields") or [])
            if isinstance(f, Mapping)
        ]
        act_fields = [
            (f.get("name"), f.get("type"))
            for f in (actual_meta.get("fields") or [])
            if isinstance(f, Mapping)
        ]
        if exp_fields != act_fields:
            diffs.append(f"{label}.fields: {act_fields!r} != {exp_fields!r}")
        if isinstance(expected_meta.get("bbox"), Mapping) and isinstance(
            actual_meta.get("bbox"), Mapping
        ):
            diffs.extend(
                _compare_numeric_map(
                    {
                        k: expected_meta["bbox"][k]
                        for k in ("min_x", "min_y", "max_x", "max_y")
                        if k in expected_meta["bbox"]
                    },
                    actual_meta["bbox"],
                    float32=False,
                    prefix=f"{label}.bbox",
                )
            )
        diffs.extend(
            _compare_sample_rows(
                expected_meta.get("sample_rows") or [],
                actual_meta.get("sample_rows") or [],
                label=label,
            )
        )
    elif exp_type == "raster":
        if expected_meta.get("band_count") != actual_meta.get("band_count"):
            diffs.append(
                f"{label}.band_count: {actual_meta.get('band_count')!r} != "
                f"{expected_meta.get('band_count')!r}"
            )
        if expected_meta.get("dimensions") != actual_meta.get("dimensions"):
            diffs.append(
                f"{label}.dimensions: {actual_meta.get('dimensions')!r} != "
                f"{expected_meta.get('dimensions')!r}"
            )
        exp_bands = list(expected_meta.get("bands") or [])
        act_bands = list(actual_meta.get("bands") or [])
        for idx, (eb, ab) in enumerate(zip(exp_bands, act_bands), 1):
            dtype = str(eb.get("data_type") or "")
            is_f32 = dtype in FLOAT32_DTYPES
            if eb.get("data_type") != ab.get("data_type"):
                diffs.append(
                    f"{label}.band{idx}.data_type: {ab.get('data_type')!r} != "
                    f"{eb.get('data_type')!r}"
                )
            if eb.get("no_data_value") != ab.get("no_data_value"):
                diffs.append(
                    f"{label}.band{idx}.no_data_value: "
                    f"{ab.get('no_data_value')!r} != {eb.get('no_data_value')!r}"
                )
            if isinstance(eb.get("statistics"), Mapping) and isinstance(
                ab.get("statistics"), Mapping
            ):
                diffs.extend(
                    _compare_numeric_map(
                        eb["statistics"],
                        ab["statistics"],
                        float32=is_f32,
                        prefix=f"{label}.band{idx}.stats",
                    )
                )
    return diffs


def _compare_audit_qa(reference_dir: Path, output_dir: Path) -> list[str]:
    ref_audit_path = reference_dir / "analysis_audit.json"
    out_audit_path = output_dir / "analysis_audit.json"
    if not (ref_audit_path.is_file() and out_audit_path.is_file()):
        return []
    ref_doc = json.loads(ref_audit_path.read_text(encoding="utf-8"))
    out_doc = json.loads(out_audit_path.read_text(encoding="utf-8"))
    ref_qa = (ref_doc.get("quality") or {}).get("results") or []
    out_qa = (out_doc.get("quality") or {}).get("results") or []
    by_id_out = {str(r.get("id")): r for r in out_qa if isinstance(r, Mapping)}
    diffs: list[str] = []
    for rr in ref_qa:
        sid = str(rr.get("id") or "")
        ar = by_id_out.get(sid)
        if ar is None:
            diffs.append(f"audit.{sid}: missing in replayed analysis_audit.json")
            continue
        out_fields = {
            str(f.get("name")): f
            for f in (ar.get("fields") or [])
            if isinstance(f, Mapping)
        }
        for ef in rr.get("fields") or []:
            fname = str(ef.get("name") or "")
            af = out_fields.get(fname)
            if af is None:
                diffs.append(f"audit.{sid}.{fname}: missing field")
                continue
            ef_stats = ef.get("statistics")
            af_stats = af.get("statistics")
            if isinstance(ef_stats, Mapping) and isinstance(af_stats, Mapping):
                diffs.extend(
                    _compare_numeric_map(
                        ef_stats,
                        af_stats,
                        float32=False,
                        prefix=f"audit.{sid}.{fname}",
                    )
                )
    return diffs


def compare_replayed_outputs(
    expected_outputs: Sequence[Mapping[str, Any]],
    actual_paths_by_id: Mapping[str, str],
    *,
    output_dir: Path,
    backend: QGISBackend | None = None,
    reference_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify replayed outputs exist, are non-empty, and match expected metrics."""

    diffs: list[str] = []
    inspected: list[dict[str, Any]] = []
    for exp in expected_outputs:
        sid = str(exp.get("id") or "")
        rel = exp.get("rel_path")
        actual_path = actual_paths_by_id.get(sid)
        if not rel and not actual_path:
            continue
        if rel:
            safe_rel = validate_safe_rel_path(rel, field=f"expected.{sid}")
            target = (output_dir / safe_rel).resolve()
        else:
            target = Path(str(actual_path)).resolve()
        if not is_within_dir(target, output_dir):
            diffs.append(f"{sid}: output {target} escaped output_dir")
            continue
        if not target.is_file() or target.stat().st_size <= 0:
            diffs.append(f"{sid}: missing or empty replayed output {target}")
            continue
        actual_sha, actual_size = sha256_file(target)
        entry: dict[str, Any] = {
            "id": sid,
            "path": str(target),
            "rel_path": rel,
            "sha256": actual_sha,
            "size_bytes": actual_size,
            "expected_sha256": exp.get("sha256"),
        }
        if backend is not None:
            try:
                actual_meta = backend.execute(
                    "inspect_layer",
                    {
                        "path": str(target),
                        "sample_limit": 5,
                        "include_invalid_geometry_count": True,
                    },
                )
                entry["actual_crs"] = (actual_meta.get("crs") or {}).get("authid")
                entry["actual_feature_count"] = actual_meta.get("feature_count")
                entry["actual_dimensions"] = actual_meta.get("dimensions")
                if reference_dir is not None and rel:
                    ref_file = (reference_dir / safe_rel).resolve()
                    if ref_file.is_file():
                        ref_meta = backend.execute(
                            "inspect_layer",
                            {
                                "path": str(ref_file),
                                "sample_limit": 5,
                                "include_invalid_geometry_count": True,
                            },
                        )
                        diffs.extend(
                            compare_layer_metadata(ref_meta, actual_meta, label=sid)
                        )
            except Exception as exc:
                diffs.append(f"{sid}: inspect_layer failed during comparison: {exc}")
        exp_metrics = exp.get("metrics") or {}
        if isinstance(exp_metrics, Mapping) and "actual_feature_count" in entry:
            if (
                "feature_count" in exp_metrics
                and exp_metrics["feature_count"] != entry["actual_feature_count"]
            ):
                diffs.append(
                    f"{sid}.feature_count: {entry['actual_feature_count']} != "
                    f"{exp_metrics['feature_count']}"
                )
        inspected.append(entry)

    if reference_dir is not None:
        diffs.extend(_compare_audit_qa(reference_dir, output_dir))

    return {
        "ok": not diffs,
        "checked_count": len(inspected),
        "differences": diffs,
        "outputs": inspected,
    }


def _create_managed_backend() -> QGISBackend:
    return create_backend(timeout=240.0, startup_timeout=180.0)


def _prepare_output_parents(
    resolved_steps: Sequence[Mapping[str, Any]], output_dir: Path
) -> None:
    for step in resolved_steps:
        out_val = (step.get("params") or {}).get("output_path")
        if isinstance(out_val, str) and out_val and not out_val.startswith("mem://"):
            target = Path(out_val).resolve()
            if not is_within_dir(target, output_dir):
                raise RecipeError(
                    f"Output {target} is outside output_dir {output_dir}",
                    code="PATH_OUTSIDE_ROOT",
                )
            target.parent.mkdir(parents=True, exist_ok=True)


def _verify_inputs_unchanged(
    remapped_inputs: Sequence[str], recipe_inputs: Sequence[Mapping[str, Any]]
) -> None:
    for path_str, spec in zip(remapped_inputs, recipe_inputs):
        digest, size = sha256_file(Path(path_str))
        if digest != spec["sha256"] or size != int(spec["size_bytes"]):
            raise RecipeError(
                f"Input changed during replay: {path_str}",
                code="INPUT_MODIFIED",
                details={"path": path_str},
            )


def _execute_replay_job(
    active_backend: QGISBackend,
    preflight: Mapping[str, Any],
    *,
    out_path: Path,
) -> dict[str, Any]:
    recipe = preflight["recipe"]
    resolved_steps = preflight["resolved_steps"]
    _prepare_output_parents(resolved_steps, out_path)
    if recipe["source_kind"] == "gismap:analysis":
        wf_params: dict[str, Any] = {
            "_b03_frozen_analysis": {
                "recipe": recipe,
                "output_dir": str(out_path),
                "remapped_inputs": preflight["remapped_inputs"],
                "resolved_steps": resolved_steps,
                "make_map": bool((recipe.get("source") or {}).get("make_map")),
            }
        }
    else:
        wf_params = {
            "steps": resolved_steps,
            "use_cache": False,
            "verify_level": "all",
        }
        max_workers = (recipe.get("source") or {}).get("max_workers")
        if max_workers is not None:
            wf_params["max_workers"] = int(max_workers)

    try:
        raw_result = active_backend.execute(
            "run_qgis_algorithm",
            {"algorithm_id": "gismap:workflow", "parameters": wf_params},
        )
    except BackendError as exc:
        raise RecipeError(
            f"Replay execution failed: {exc}",
            code=str(exc.code or "REPLAY_EXECUTION_FAILED"),
            details={"message": str(exc)},
        ) from exc

    if isinstance(raw_result, Mapping) and raw_result.get("ok") is False:
        err = raw_result.get("error") or {}
        raise RecipeError(
            f"Replay execution returned failure: {err.get('message') or err}",
            code=str(err.get("code") or "REPLAY_EXECUTION_FAILED"),
            details={"error": err},
        )
    return dict(raw_result)


def replay_recipe(
    bundle_dir: str | Path,
    *,
    output_dir: str | Path | None = None,
    input_root: str | Path | None = None,
    input_map: Mapping[str, str] | None = None,
    execute: bool = True,
    backend: QGISBackend | None = None,
    compare: bool = True,
    verify_checksums: bool = True,
    reference_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and optionally replay a B03 recipe bundle into an empty directory."""

    if not isinstance(execute, bool):
        raise RecipeError("execute must be a boolean", code="INVALID_PARAMETER")
    if execute and output_dir is None:
        raise RecipeError(
            "output_dir is required when execute=True", code="MISSING_PARAMETER"
        )

    owned_backend = backend is None
    active_backend = backend or _create_managed_backend()
    try:
        runtime_env = probe_worker_environment(active_backend)
        preflight = preflight_recipe_bundle(
            bundle_dir,
            output_dir=output_dir,
            input_root=input_root,
            input_map=input_map,
            runtime_worker_env=runtime_env,
            verify_checksums=verify_checksums,
            require_worker_env=True,
        )
        if not execute:
            return json_safe(
                {
                    "ok": True,
                    "mode": "plan",
                    "source_kind": preflight["source_kind"],
                    "bundle_dir": preflight["bundle_dir"],
                    "output_dir": preflight["output_dir"],
                    "remapped_inputs": preflight["remapped_inputs"],
                    "resolved_steps": preflight["resolved_steps"],
                    "environment_warnings": preflight["environment_warnings"],
                }
            )

        out_path = Path(str(preflight["output_dir"]))
        recipe = preflight["recipe"]
        resolved_steps = preflight["resolved_steps"]
        raw_result = _execute_replay_job(
            active_backend, preflight, out_path=out_path
        )
        _verify_inputs_unchanged(preflight["remapped_inputs"], recipe["inputs"])
        actual_paths = _extract_actual_paths(
            recipe["source_kind"], raw_result, resolved_steps
        )
        ref_path = (
            Path(reference_dir).expanduser().resolve()
            if reference_dir is not None
            else None
        )
        comparison = (
            compare_replayed_outputs(
                recipe.get("expected_outputs") or [],
                actual_paths,
                output_dir=out_path,
                backend=active_backend,
                reference_dir=ref_path,
            )
            if compare
            else None
        )
        return json_safe(
            {
                "ok": comparison["ok"] if comparison is not None else True,
                "mode": "execute",
                "source_kind": recipe["source_kind"],
                "bundle_dir": preflight["bundle_dir"],
                "output_dir": str(out_path),
                "remapped_inputs": preflight["remapped_inputs"],
                "step_count": len(resolved_steps),
                "output_paths": list(actual_paths.values()),
                "execution": raw_result,
                "comparison": comparison,
                "environment_warnings": preflight["environment_warnings"],
            }
        )
    finally:
        if owned_backend:
            active_backend.close()


def export_recipe_from_audit(
    audit_path: str | Path,
    *,
    recipe_dir: str | Path,
    input_root: str | Path | None = None,
    backend: QGISBackend | None = None,
) -> dict[str, Any]:
    """Build and write a B03 recipe bundle from an existing ``analysis_audit.json``."""

    audit_file = Path(audit_path).expanduser().resolve()
    if not audit_file.is_file():
        raise RecipeError(
            f"Audit file does not exist: {audit_file}",
            code="AUDIT_NOT_FOUND",
        )
    audit = json.loads(audit_file.read_text(encoding="utf-8"))
    plan = dict(audit.get("plan") or {})
    if "decision_records" not in plan and audit.get("decision_records"):
        plan["decision_records"] = audit["decision_records"]
    results = audit.get("results") or []
    worker_env = None
    if backend is not None:
        worker_env = probe_worker_environment(backend)
    else:
        prov_sw = ((audit.get("provenance") or {}).get("software")) or {}
        if prov_sw.get("qgis"):
            worker_env = {
                "qgis_version": prov_sw.get("qgis"),
                "gdal_version": prov_sw.get("gdal"),
                "proj_version": prov_sw.get("proj"),
                "processing_providers": ["native", "gdal"],
            }
    recipe = build_recipe_from_analysis_plan(
        plan,
        results,
        output_dir=audit.get("output_dir") or plan.get("output_dir"),
        input_root=input_root,
        original_request=plan.get("request"),
        make_map=bool(audit.get("map")),
    )
    env_manifest = build_environment_manifest(worker_env)
    written = write_recipe_bundle(recipe_dir, recipe=recipe, environment=env_manifest)
    return {
        "ok": True,
        "recipe_path": str(Path(written["recipe_dir"]) / RECIPE_FILENAME),
        "environment_path": str(Path(written["recipe_dir"]) / ENV_FILENAME),
        "checksums_path": written["checksums_path"],
        "reproduce_path": written["reproduce_path"],
        "frozen_digest_sha256": recipe["frozen_digest_sha256"],
    }
