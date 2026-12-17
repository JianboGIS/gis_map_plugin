"""Worker-side B03 reproducibility helpers for ``analysis_engine`` and ``workflow``.

Kept free of top-level PyQGIS imports so unit tests run in the standard
virtualenv while real QGIS execution captures live QGIS/GDAL/PROJ versions
and processing providers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker.analysis_decisions import build_planned_decisions
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError
from gismap_mcp.reproducibility_bundle import (
    build_environment_manifest,
    validate_recipe_document,
    write_recipe_bundle,
)
from gismap_mcp.reproducibility_recipe import (
    ANALYSIS_ALLOWED_ACTIONS,
    RecipeError,
    build_recipe_from_analysis_plan,
    build_recipe_from_workflow,
    is_within_dir,
    sha256_file,
    validate_empty_dir,
)


def _as_processing_error(exc: RecipeError) -> ProcessingError:
    return ProcessingError(str(exc), code=exc.code, details=exc.details)


def worker_environment_snapshot() -> dict[str, Any] | None:
    """Capture live QGIS worker environment if running inside PyQGIS."""

    try:
        from qgis.core import QgsApplication

        if QgsApplication.instance() is None:
            return None
        from gismap_mcp.qgis_worker.runner import check_environment

        return check_environment()
    except Exception:
        return None


def preflight_analysis_recipe_export(
    plan: Mapping[str, Any],
    *,
    recipe_dir: str,
    output_dir: str | None = None,
    input_root: str | None = None,
    original_request: str | None = None,
    make_map: bool = False,
) -> dict[str, Any]:
    """Validate ``recipe_dir`` and frozen ``gismap:analysis`` steps (zero writes)."""

    try:
        target = validate_empty_dir(recipe_dir, field="recipe_dir")
        out_raw = output_dir if output_dir is not None else plan.get("output_dir")
        out_dir = Path(str(out_raw or "")).resolve()
        if target == out_dir:
            raise RecipeError(
                "recipe_dir must be separate from output_dir when preflighting",
                code="OUTPUT_DIR_OVERLAPS_RECIPE",
            )
        return build_recipe_from_analysis_plan(
            plan,
            (),
            output_dir=out_raw,
            input_root=input_root,
            original_request=original_request,
            make_map=make_map,
        )
    except RecipeError as exc:
        raise _as_processing_error(exc) from exc


def finalize_analysis_recipe_export(
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    *,
    recipe_dir: str,
    output_dir: str | None = None,
    input_root: str | None = None,
    original_request: str | None = None,
    make_map: bool = False,
    worker_env: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Write ``recipe.json``, ``environment.json``, checksums and launcher."""

    try:
        out_raw = output_dir if output_dir is not None else plan.get("output_dir")
        recipe = build_recipe_from_analysis_plan(
            plan,
            results,
            output_dir=out_raw,
            input_root=input_root,
            original_request=original_request,
            make_map=make_map,
        )
        env_data = (
            dict(worker_env)
            if worker_env is not None
            else worker_environment_snapshot()
        )
        env_manifest = build_environment_manifest(env_data)
        return write_recipe_bundle(
            recipe_dir, recipe=recipe, environment=env_manifest
        )
    except RecipeError as exc:
        raise _as_processing_error(exc) from exc


def preflight_workflow_recipe_export(
    steps: Sequence[Mapping[str, Any]],
    *,
    recipe_dir: str,
    output_dir: str | None = None,
    input_root: str | None = None,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Validate ``recipe_dir`` and allowlisted workflow steps (zero writes)."""

    try:
        validate_empty_dir(recipe_dir, field="recipe_dir")
        return build_recipe_from_workflow(
            steps,
            None,
            output_dir=output_dir,
            input_root=input_root,
            max_workers=max_workers,
        )
    except RecipeError as exc:
        raise _as_processing_error(exc) from exc


def finalize_workflow_recipe_export(
    steps: Sequence[Mapping[str, Any]],
    step_results: Mapping[str, Mapping[str, Any]],
    *,
    recipe_dir: str,
    output_dir: str | None = None,
    input_root: str | None = None,
    max_workers: int | None = None,
    worker_env: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Write a complete B03 bundle for an executed allowlisted workflow."""

    try:
        recipe = build_recipe_from_workflow(
            steps,
            step_results,
            output_dir=output_dir,
            input_root=input_root,
            max_workers=max_workers,
        )
        env_data = (
            dict(worker_env)
            if worker_env is not None
            else worker_environment_snapshot()
        )
        env_manifest = build_environment_manifest(env_data)
        return write_recipe_bundle(
            recipe_dir, recipe=recipe, environment=env_manifest
        )
    except RecipeError as exc:
        raise _as_processing_error(exc) from exc


def _validate_frozen_inputs(
    recipe: Mapping[str, Any], remapped_raw: Any, out_dir: Path
) -> list[str]:
    if not isinstance(remapped_raw, list) or len(remapped_raw) != len(recipe["inputs"]):
        raise RecipeError(
            "remapped_inputs count does not match recipe inputs",
            code="INVALID_INPUT_REMAP",
        )
    input_paths: list[str] = []
    for idx, (raw_p, spec) in enumerate(zip(remapped_raw, recipe["inputs"])):
        p = Path(str(raw_p)).expanduser().resolve()
        if is_within_dir(p, out_dir):
            raise RecipeError(
                f"Input {p} overlaps output_dir", code="OUTPUT_DIR_OVERLAPS_INPUT"
            )
        if not p.is_file():
            raise RecipeError(
                f"Input missing for slot {idx}: {p}", code="INPUT_NOT_FOUND"
            )
        digest, size = sha256_file(p)
        if digest != spec["sha256"] or size != int(spec["size_bytes"]):
            raise RecipeError(
                f"Input hash mismatch for slot {idx}", code="INPUT_HASH_MISMATCH"
            )
        input_paths.append(str(p))
    return input_paths


def _validate_frozen_steps(
    recipe: Mapping[str, Any], resolved_steps: Any, out_dir: Path
) -> list[dict[str, Any]]:
    if not isinstance(resolved_steps, list) or len(resolved_steps) != len(
        recipe["steps"]
    ):
        raise RecipeError("Resolved steps mismatch", code="INVALID_RECIPE_STEP")
    steps: list[dict[str, Any]] = []
    for frozen_step, step in zip(recipe["steps"], resolved_steps):
        if not isinstance(step, Mapping):
            raise RecipeError("Step must be an object", code="INVALID_RECIPE_STEP")
        sid = str(step.get("id") or "")
        action = str(step.get("action") or "")
        if sid != frozen_step["id"] or action != frozen_step["action"]:
            raise RecipeError(
                "Resolved step does not match frozen recipe", code="INVALID_RECIPE_STEP"
            )
        if action not in ANALYSIS_ALLOWED_ACTIONS:
            raise RecipeError(
                f"Disallowed analysis replay action: {action}",
                code="UNKNOWN_STEP_ACTION",
            )
        params = dict(step.get("params") or {})
        out_val = params.get("output_path")
        if not isinstance(out_val, str) or not is_within_dir(out_val, out_dir):
            raise RecipeError(
                f"Step '{sid}' output_path escapes output_dir", code="PATH_OUTSIDE_ROOT"
            )
        steps.append({"id": sid, "action": action, "params": params})
    return steps


def _frozen_setting_sources(
    meta: Mapping[str, Any],
    crs_source: str,
    settings: Mapping[str, Any],
) -> dict[str, str]:
    raw = meta.get("setting_sources")
    if isinstance(raw, Mapping) and raw:
        return {str(k): str(v) for k, v in raw.items()}
    sources: dict[str, str] = {
        "crs": "user_declared" if crs_source == "explicit" else "rule_recommended",
    }
    if "distance_m" in settings:
        sources["distance_m"] = "user_declared"
    if "resampling" in settings:
        res_val = str(settings.get("resampling") or "nearest").lower()
        sources["resampling"] = (
            "rule_recommended" if res_val == "nearest" else "user_declared"
        )
    if "fix_geometries" in settings:
        sources["fix_geometries"] = (
            "rule_recommended"
            if settings["fix_geometries"] is True
            else "user_declared"
        )
    return sources


def _frozen_lineage(
    steps: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    reprojected: list[dict[str, Any]] = []
    repaired: list[dict[str, Any]] = []
    for step in steps:
        sid = str(step.get("id") or "")
        action = str(step.get("action") or "")
        params = step.get("params") or {}
        if action == "reproject_layer":
            reprojected.append(
                {
                    "role": sid.removeprefix("reproject_"),
                    "input": params.get("input_path"),
                    "to_crs": params.get("target_crs"),
                    "output": params.get("output_path"),
                }
            )
        elif action == "fix_geometries":
            repaired.append(
                {
                    "role": sid.removeprefix("fix_"),
                    "input": params.get("input_path"),
                    "output": params.get("output_path"),
                }
            )
    return reprojected, repaired


def build_frozen_plan_for_replay(
    payload: Mapping[str, Any],
    *,
    inspect_fn: Callable[[str], dict[str, Any]],
) -> tuple[dict[str, Any], list[str], str, bool]:
    """Validate frozen ``gismap:analysis`` replay payload and build execution plan."""

    if not isinstance(payload, Mapping):
        raise ProcessingError(
            "Frozen analysis replay payload must be an object", code="INVALID_RECIPE"
        )
    recipe = payload.get("recipe")
    make_map = bool(payload.get("make_map", False))
    try:
        validate_recipe_document(recipe)
        if recipe["source_kind"] != "gismap:analysis":
            raise RecipeError(
                "Frozen analysis replay requires source_kind='gismap:analysis'",
                code="INVALID_RECIPE",
            )
        out_dir = validate_empty_dir(payload.get("output_dir"), field="output_dir")
        input_paths = _validate_frozen_inputs(
            recipe, payload.get("remapped_inputs"), out_dir
        )
        steps = _validate_frozen_steps(recipe, payload.get("resolved_steps"), out_dir)
    except RecipeError as exc:
        raise _as_processing_error(exc) from exc

    meta = dict(recipe.get("analysis_metadata") or {})
    src_meta = dict(recipe.get("source") or {})
    inspected = [inspect_fn(p) for p in input_paths]
    goal_kind = str(meta.get("goal_kind") or src_meta.get("goal_kind") or "")
    target_crs = str(meta.get("crs") or recipe.get("crs") or "")
    crs_source = str(meta.get("crs_source") or "explicit")
    crs_choice = {
        "authid": target_crs,
        "source": crs_source,
        "reason": meta.get("crs_reason") or "Frozen target CRS from B03 recipe.",
        "recommendation": meta.get("crs_recommendation"),
    }
    settings = dict(meta.get("settings") or {})
    setting_sources = _frozen_setting_sources(meta, crs_source, settings)
    units = dict(meta.get("units") or {"crs": target_crs})
    reprojected, repaired = _frozen_lineage(steps)
    expected_outputs = [str(step["params"]["output_path"]) for step in steps]
    goal_text = str(
        meta.get("goal") or src_meta.get("goal") or "Frozen analysis replay"
    )
    plan: dict[str, Any] = {
        "schema_version": 1,
        "goal": goal_text,
        "goal_kind": goal_kind,
        "inputs": input_paths,
        "input_names": [
            str(item.get("name") or Path(p).stem)
            for p, item in zip(input_paths, inspected)
        ],
        "input_summary": [
            {
                "name": item.get("name"),
                "layer_type": item.get("layer_type"),
                "geometry_class": item.get("geometry_class"),
                "crs": (item.get("crs") or {}).get("authid"),
            }
            for item in inspected
        ],
        "crs": target_crs,
        "crs_source": crs_source,
        "crs_reason": crs_choice["reason"],
        "crs_recommendation": crs_choice["recommendation"],
        "settings": settings,
        "units": units,
        "steps": steps,
        "warnings": list(meta.get("warnings") or []),
        "assumptions": list(meta.get("assumptions") or []),
        "expected_outputs": expected_outputs,
        "primary_output": expected_outputs[-1] if expected_outputs else None,
        "reprojected_inputs": reprojected,
        "repaired_geometries": repaired,
    }
    plan["decision_records"] = build_planned_decisions(
        plan,
        settings=settings,
        setting_sources=setting_sources,
        crs_choice=crs_choice,
        inspected=inspected,
    )
    return plan, input_paths, str(out_dir), make_map
