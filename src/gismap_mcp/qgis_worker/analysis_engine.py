"""Worker-side execution engine for the ``gismap:analysis`` action.

The public surface stays inside the existing 17-tool MCP contract: the action
is discovered through ``search_qgis_algorithms`` and invoked through
``run_qgis_algorithm``.  This module:

1. validates the public request and its paths (server-side pre-checks use the
   same pure planner helper);
2. inspects every input with the existing read-only inspection code;
3. builds a bounded plan with :mod:`gismap_mcp.qgis_worker.analysis_planner`;
4. executes the plan with the existing Processing handlers, verifying that every
   output is unique, non-empty, and strictly inside the fresh output directory;
5. confirms that no input file changed, then hands the plan plus ordered results
   to ``analysis_delivery.deliver_analysis``.

Delivery failures are reported explicitly while successful analysis results are
preserved.  Nothing in this module prints to stdout.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from gismap_mcp.qgis_worker import analysis_planner as planner
from gismap_mcp.qgis_worker import analysis_validation as _analysis_validation
from gismap_mcp.qgis_worker.analysis_decisions import (
    build_failure_execution_events,
    build_step_execution_event,
    finalize_decision_records,
    summarize_decision_bundle,
)
from gismap_mcp.qgis_worker.analysis_reconcile import (
    step_metrics as _step_metrics,
    step_warnings as _step_warnings,
)
from gismap_mcp.qgis_worker.analysis_validation import (
    _canonical,
    _delivery_error,
    _finite,
    _is_within,
    validate_delivery_payload,
)
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError

# Preserve existing imports from this module.
_PATH_KEYS = _analysis_validation._PATH_KEYS
DELIVERY_REQUIRED_KEYS = _analysis_validation.DELIVERY_REQUIRED_KEYS
_delivery_map_paths_outside = _analysis_validation._delivery_map_paths_outside

ANALYSIS_ALGO_ID = planner.ANALYSIS_ALGO_ID
ANALYSIS_DISPLAY_NAME = planner.ANALYSIS_DISPLAY_NAME


_ALLOWED_ACTIONS = frozenset(
    {
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
        "overlay_layers",
        "zonal_statistics",
        "spatial_join",
    }
)

_SHAPEFILE_SIDECARS = (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx")


class StepFailure(RuntimeError):
    """A step failed after zero or more successful steps."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
        results: Sequence[Mapping[str, Any]] = (),
        execution_events: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})
        self.results = [dict(item) for item in results]
        self.execution_events = [dict(item) for item in execution_events]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _elapsed(started: float) -> float:
    return round(time.perf_counter() - started, 4)


# ---------------------------------------------------------------------------
# Input inspection (QGIS imports stay function-local)
# ---------------------------------------------------------------------------


def _crs_unit_metadata(authid: str | None) -> dict[str, Any]:
    if not authid:
        return {}
    try:
        from qgis.core import QgsCoordinateReferenceSystem, QgsUnitTypes

        crs = QgsCoordinateReferenceSystem(str(authid))
        if not crs.isValid():
            return {}
        units = crs.mapUnits()
        try:
            label = QgsUnitTypes.toString(units)
        except Exception:
            label = str(units)
        return {
            "is_meters": units == QgsUnitTypes.DistanceMeters,
            "map_units": label,
        }
    except Exception:
        return {}


def _bbox_lonlat(metadata: Mapping[str, Any]) -> list[float] | None:
    bbox = metadata.get("bbox")
    if not isinstance(bbox, Mapping):
        return None
    try:
        values = [
            float(bbox["min_x"]),
            float(bbox["min_y"]),
            float(bbox["max_x"]),
            float(bbox["max_y"]),
        ]
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in values):
        return None
    if values[0] > values[2] or values[1] > values[3]:
        return None
    crs_info = metadata.get("crs") or {}
    authid = crs_info.get("authid")
    if not authid:
        return None
    try:
        from qgis.core import (
            QgsCoordinateReferenceSystem,
            QgsCoordinateTransform,
            QgsProject,
            QgsRectangle,
        )

        source = QgsCoordinateReferenceSystem(str(authid))
        if not source.isValid():
            return None
        target = QgsCoordinateReferenceSystem("EPSG:4326")
        if source == target:
            return values
        transform = QgsCoordinateTransform(source, target, QgsProject.instance())
        rectangle = transform.transformBoundingBox(
            QgsRectangle(values[0], values[1], values[2], values[3])
        )
        result = [
            float(rectangle.xMinimum()),
            float(rectangle.yMinimum()),
            float(rectangle.xMaximum()),
            float(rectangle.yMaximum()),
        ]
        if not all(math.isfinite(value) for value in result):
            return None
        if result[0] > result[2] or result[1] > result[3]:
            return None
        return result
    except Exception:
        return None


def _inspect_input(path: str) -> dict[str, Any]:
    from gismap_mcp.qgis_worker.inspect import inspect_dataset

    try:
        metadata = inspect_dataset(
            path, sample_limit=0, include_invalid_geometry_count=True
        )
    except ProcessingError as exc:
        raise ProcessingError(
            f"Could not inspect input '{path}': {exc}",
            code="INPUT_INSPECTION_FAILED",
            details={"path": path, "cause": exc.code},
        ) from exc
    except Exception as exc:
        raise ProcessingError(
            f"Could not inspect input '{path}': {type(exc).__name__}: {exc}",
            code="INPUT_INSPECTION_FAILED",
            details={"path": path},
        ) from exc
    layer_type = str(metadata.get("layer_type") or "").lower()
    if layer_type not in {"vector", "raster"}:
        raise ProcessingError(
            f"Input '{path}' is not a supported vector or raster dataset",
            code="UNSUPPORTED_INPUT_TYPE",
            details={"path": path, "layer_type": layer_type},
        )
    metadata["path"] = str(Path(path).resolve())
    metadata["layer_type"] = layer_type
    crs_info = metadata.get("crs") or {}
    if isinstance(crs_info, Mapping):
        metadata["crs"] = {
            **dict(crs_info),
            **_crs_unit_metadata(crs_info.get("authid")),
        }
    metadata["bbox_lonlat"] = _bbox_lonlat(metadata)
    return metadata


def _validate_target_crs(plan: dict[str, Any]) -> None:
    target = plan.get("crs")
    if not isinstance(target, str) or not target:
        raise ProcessingError(
            "The analysis plan has no target CRS",
            code="INVALID_TARGET_CRS",
            details={"crs": target},
        )
    try:
        from qgis.core import QgsCoordinateReferenceSystem, QgsUnitTypes

        crs = QgsCoordinateReferenceSystem(target)
        if not crs.isValid():
            raise ProcessingError(
                f"The target CRS is not valid: {target}",
                code="INVALID_TARGET_CRS",
                details={"crs": target},
            )
        if crs.isGeographic():
            raise ProcessingError(
                "The target CRS must be projected; a geographic CRS would make metres "
                "and "
                "areas meaningless",
                code="GEOGRAPHIC_TARGET_CRS",
                details={"crs": target},
            )
        units = crs.mapUnits()
        if units != QgsUnitTypes.DistanceMeters:
            try:
                label = QgsUnitTypes.toString(units)
            except Exception:
                label = str(units)
            raise ProcessingError(
                "The target CRS must use metres; pass a metric projected CRS such as "
                "EPSG:4526",
                code="NON_METRIC_CRS",
                details={"crs": target, "map_units": label},
            )
        try:
            unit_label = QgsUnitTypes.toString(units)
        except Exception:
            unit_label = "metres"
        plan["crs_details"] = {
            "authid": target,
            "description": crs.description() or None,
            "is_geographic": False,
            "map_units": unit_label,
        }
    except ProcessingError:
        raise
    except Exception as exc:
        raise ProcessingError(
            f"Could not validate the target CRS {target}: {exc}",
            code="INVALID_TARGET_CRS",
            details={"crs": target},
        ) from exc


# ---------------------------------------------------------------------------
# Step execution
# ---------------------------------------------------------------------------


def _handlers() -> dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]]:
    from gismap_mcp.qgis_worker import processing

    return {
        "reproject_layer": processing.reproject_layer,
        "fix_geometries": processing.fix_geometries,
        "buffer_layer": processing.buffer_layer,
        "clip_layer": processing.clip_layer,
        "overlay_layers": processing.overlay_layers,
        "zonal_statistics": processing.zonal_statistics,
        "spatial_join": processing.spatial_join,
    }


def _verify_output(
    raw_path: Any,
    *,
    step_id: str,
    action: str,
    output_dir: str,
    input_keys: set[str],
    seen: set[str],
) -> str:
    if not isinstance(raw_path, str) or not raw_path:
        raise StepFailure(
            f"Step '{step_id}' ({action}) returned no output path",
            code="STEP_OUTPUT_MISSING",
            details={"step_id": step_id, "action": action},
        )
    lowered = raw_path.lower()
    if "://" in raw_path or "|" in raw_path or lowered.startswith("memory:"):
        raise StepFailure(
            f"Step '{step_id}' ({action}) returned an unsupported output reference",
            code="UNSAFE_STEP_OUTPUT",
            details={"step_id": step_id, "action": action, "path": raw_path},
        )
    path = Path(raw_path)
    if not path.is_absolute():
        raise StepFailure(
            f"Step '{step_id}' ({action}) returned a relative output path",
            code="UNSAFE_STEP_OUTPUT",
            details={"step_id": step_id, "action": action, "path": raw_path},
        )
    try:
        resolved = path.resolve()
        exists = resolved.exists()
        is_file = resolved.is_file()
        size = resolved.stat().st_size if is_file else 0
    except OSError as exc:
        raise StepFailure(
            f"Step '{step_id}' ({action}) output cannot be inspected: {exc}",
            code="STEP_OUTPUT_MISSING",
            details={"step_id": step_id, "action": action, "path": raw_path},
        ) from exc
    if not exists or not is_file or size <= 0:
        raise StepFailure(
            f"Step '{step_id}' ({action}) did not create a non-empty output file",
            code="STEP_OUTPUT_MISSING",
            details={
                "step_id": step_id,
                "action": action,
                "path": str(resolved),
                "exists": exists,
                "bytes": size,
            },
        )
    if not _is_within(str(resolved), output_dir):
        raise StepFailure(
            f"Step '{step_id}' ({action}) wrote outside output_dir",
            code="UNSAFE_STEP_OUTPUT",
            details={
                "step_id": step_id,
                "action": action,
                "path": str(resolved),
                "output_dir": output_dir,
            },
        )
    key = _canonical(resolved)
    if key in input_keys:
        raise StepFailure(
            f"Step '{step_id}' ({action}) produced a path that overwrites an input",
            code="OUTPUT_OVERLAPS_INPUT",
            details={"step_id": step_id, "action": action, "path": str(resolved)},
        )
    if key in seen:
        raise StepFailure(
            f"Step '{step_id}' ({action}) produced a duplicate output path",
            code="DUPLICATE_STEP_OUTPUT",
            details={"step_id": step_id, "action": action, "path": str(resolved)},
        )
    seen.add(key)
    return str(resolved)


def _merge_warnings(*groups: Sequence[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for warning in group:
            text = str(warning)
            if text and text not in seen:
                seen.add(text)
                merged.append(text)
    return merged


def _verify_step_settings(
    action: str,
    params: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    step_id: str,
    results: Sequence[Mapping[str, Any]],
) -> None:
    """Fail loudly when a handler silently ignored an explicit setting."""

    def mismatch(field: str, expected: Any, actual: Any) -> None:
        raise StepFailure(
            f"Analysis step '{step_id}' ({action}) did not honour {field}: "
            f"expected {expected!r}, got {actual!r}",
            code="STEP_SETTINGS_MISMATCH",
            details={
                "step_id": step_id,
                "action": action,
                "field": field,
                "expected": expected,
                "actual": actual,
            },
            results=results,
        )

    if action == "buffer_layer":
        unit = str(result.get("distance_unit") or "").strip().lower()
        if unit in {"degree", "degrees", "°"}:
            raise StepFailure(
                f"Analysis step '{step_id}' would report a degree-based buffer; "
                "refusing an "
                "unsafe metric result",
                code="UNSAFE_BUFFER_UNIT",
                details={
                    "step_id": step_id,
                    "distance_unit": result.get("distance_unit"),
                },
                results=results,
            )
        expected = _finite(params.get("distance_m"))
        actual = _finite(result.get("distance_m"))
        if (
            expected is not None
            and actual is not None
            and abs(expected - actual) > 1e-9
        ):
            mismatch("distance_m", expected, actual)
    elif action == "zonal_statistics":
        expected_band = params.get("band")
        actual_band = result.get("band")
        if expected_band is not None and actual_band is not None:
            if int(expected_band) != int(actual_band):
                mismatch("band", expected_band, actual_band)
        expected_stats = list(params.get("statistics") or [])
        actual_stats = list(result.get("statistics") or [])
        if expected_stats and actual_stats != expected_stats:
            mismatch("statistics", expected_stats, actual_stats)
    elif action == "overlay_layers":
        expected = str(params.get("operation") or "intersection").lower()
        actual = str(result.get("operation") or expected).lower()
        if actual != expected:
            mismatch("operation", expected, actual)
    elif action == "reproject_layer":
        expected = str(params.get("target_crs") or "").upper()
        actual = str(result.get("target_crs") or "").upper()
        if expected and actual and actual != expected:
            mismatch("target_crs", expected, actual)


def _run_one_step(
    plan: Mapping[str, Any],
    step: Mapping[str, Any],
    handlers: Mapping[str, Callable[[Mapping[str, Any]], dict[str, Any]]],
    *,
    output_dir: str,
    input_keys: set[str],
    seen_outputs: set[str],
    results: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    step_id = str(step["id"])
    action = str(step["action"])
    params = dict(step.get("params") or {})

    def fail_step(message: str, *, code: str, details: Mapping[str, Any] | None = None):
        all_events = build_failure_execution_events(
            plan, events, failed_step_id=step_id, code=code,
            message=message, details=details,
        )
        raise StepFailure(
            message, code=code, details=details,
            results=results, execution_events=all_events,
        )

    if action not in _ALLOWED_ACTIONS:
        fail_step(
            f"Unsupported analysis step action {action!r}",
            code="UNSUPPORTED_STEP_ACTION",
            details={"step_id": step_id, "action": action},
        )
    handler = handlers.get(action)
    if handler is None:  # pragma: no cover - guarded by _ALLOWED_ACTIONS
        fail_step(
            f"No handler for analysis action {action!r}",
            code="UNSUPPORTED_STEP_ACTION",
            details={"step_id": step_id, "action": action},
        )
    try:
        result = handler(params)
    except ProcessingError as exc:
        fail_step(
            f"Analysis step '{step_id}' ({action}) failed: {exc}",
            code=str(exc.code or "STEP_FAILED"),
            details={
                "step_id": step_id,
                "action": action,
                "step_details": dict(exc.details or {}),
            },
        )
    except Exception as exc:
        fail_step(
            f"Analysis step '{step_id}' ({action}) failed: "
            f"{type(exc).__name__}: {exc}",
            code="STEP_FAILED",
            details={"step_id": step_id, "action": action},
        )

    try:
        _verify_step_settings(action, params, result, step_id=step_id, results=results)
        if action == "fix_geometries" and result.get("invalid_geometries_after"):
            raise StepFailure(
                f"Geometry repair for step '{step_id}' left "
                f"{result['invalid_geometries_after']} invalid geometries",
                code="GEOMETRY_REPAIR_INCOMPLETE",
                details={
                    "step_id": step_id,
                    "invalid_geometries_before": result.get(
                        "invalid_geometries_before"
                    ),
                    "invalid_geometries_after": result.get("invalid_geometries_after"),
                },
                results=results,
            )
        path = _verify_output(
            result.get("output_path"),
            step_id=step_id,
            action=action,
            output_dir=output_dir,
            input_keys=input_keys,
            seen=seen_outputs,
        )
    except StepFailure as exc:
        exc.execution_events = build_failure_execution_events(
            plan, events, failed_step_id=step_id,
            code=exc.code, message=str(exc), details=exc.details,
        )
        raise

    metrics = _step_metrics(action, result)
    step_warns = _step_warnings(action, result)
    entry = {"id": step_id, "action": action, "path": path, "metrics": metrics}
    event = build_step_execution_event(
        step, result, path=path, metrics=metrics, warnings=step_warns
    )
    return entry, event, step_warns


def _execute_plan(
    plan: Mapping[str, Any],
    *,
    output_dir: str,
    input_paths: Sequence[str],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    handlers = _handlers()
    input_keys = {_canonical(path) for path in input_paths}
    seen_outputs: set[str] = set()
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    events: list[dict[str, Any]] = []
    for step in plan["steps"]:
        entry, event, step_warns = _run_one_step(
            plan,
            step,
            handlers,
            output_dir=output_dir,
            input_keys=input_keys,
            seen_outputs=seen_outputs,
            results=results,
            events=events,
        )
        results.append(entry)
        events.append(event)
        warnings.extend(step_warns)
    return results, _merge_warnings(warnings), events


# ---------------------------------------------------------------------------
# Non-destructive proof: input fingerprints
# ---------------------------------------------------------------------------


def _fingerprint_file(path: Path) -> list[int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return [int(stat.st_size), int(stat.st_mtime_ns)]


def _fingerprints(paths: Sequence[str]) -> dict[str, list[int] | None]:
    fingerprints: dict[str, list[int] | None] = {}
    for raw in paths:
        path = Path(raw)
        if path.suffix.lower() == ".shp":
            for suffix in _SHAPEFILE_SIDECARS:
                candidate = path.with_suffix(suffix)
                if candidate.exists():
                    fingerprints[_canonical(candidate)] = _fingerprint_file(candidate)
            continue
        if path.is_dir():
            try:
                for child in sorted(path.rglob("*")):
                    if child.is_file():
                        fingerprints[_canonical(child)] = _fingerprint_file(child)
            except OSError:
                fingerprints[_canonical(path)] = _fingerprint_file(path)
            continue
        fingerprints[_canonical(path)] = _fingerprint_file(path)
    return fingerprints


def _changed_inputs(
    before: Mapping[str, list[int] | None], paths: Sequence[str]
) -> list[str]:
    after = _fingerprints(paths)
    changed: list[str] = []
    for key, value in before.items():
        if after.get(key) != value:
            changed.append(key)
    return changed


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


def _call_delivery(
    *,
    output_dir: str,
    plan: dict[str, Any],
    results: list[dict[str, Any]],
    make_map: bool,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        from gismap_mcp.qgis_worker.analysis_delivery import deliver_analysis
    except Exception as exc:  # ImportError or a broken optional dependency
        return None, _delivery_error(
            "DELIVERY_UNAVAILABLE",
            "analysis_delivery.deliver_analysis is not available in this worker",
            cause=f"{type(exc).__name__}: {exc}",
        )
    try:
        payload = deliver_analysis(
            output_dir=output_dir,
            plan=plan,
            results=results,
            make_map=make_map,
            execution_events=execution_events,
        )
    except Exception as exc:
        return None, _delivery_error(
            "DELIVERY_FAILED",
            f"analysis delivery failed: {type(exc).__name__}: {exc}",
            make_map=make_map,
        )
    error = validate_delivery_payload(payload, output_dir=output_dir)
    if error is not None:
        return None, error
    return dict(payload), None


# ---------------------------------------------------------------------------
# Response payloads
# ---------------------------------------------------------------------------


def _algorithm_meta(
    plan: Mapping[str, Any], *, elapsed: float, extra_warnings: Sequence[str] = ()
) -> dict[str, Any]:
    warnings = _merge_warnings(list(plan.get("warnings") or []), list(extra_warnings))
    return {
        "id": ANALYSIS_ALGO_ID,
        "elapsed_seconds": elapsed,
        "messages": [],
        "warnings": warnings,
        "errors": [],
    }


def _plan_only_payload(plan: dict[str, Any], *, elapsed: float) -> dict[str, Any]:
    return {
        "algorithm_id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "ok": True,
        "mode": "plan",
        "goal": plan.get("goal"),
        "goal_kind": plan.get("goal_kind"),
        "plan": plan,
        "inputs": plan.get("inputs"),
        "crs": plan.get("crs"),
        "step_count": len(plan.get("steps") or []),
        "results": [],
        "primary_result": None,
        "output_paths": [],
        "delivery": None,
        "quality": None,
        "summary": None,
        "report_path": None,
        "audit_path": None,
        "decision_summary": summarize_decision_bundle(
            plan.get("decision_records") or {}
        ),
        "map": None,
        "review_required": False,
        "algorithm": _algorithm_meta(plan, elapsed=elapsed),
    }


def _failure_payload(
    plan: Mapping[str, Any] | None,
    *,
    error: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    elapsed: float,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    output_paths = [str(item["path"]) for item in results]
    raw_plan = dict(plan or {})
    final_decisions = (
        finalize_decision_records(
            raw_plan,
            execution_events=execution_events,
            results=results,
            failure=error,
            mode="failed",
        )
        if raw_plan
        else None
    )
    compact_plan = {k: v for k, v in raw_plan.items() if k != "decision_records"}
    return {
        "algorithm_id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "ok": False,
        "mode": "execute",
        "goal": raw_plan.get("goal"),
        "goal_kind": raw_plan.get("goal_kind"),
        "plan": compact_plan,
        "inputs": raw_plan.get("inputs"),
        "crs": raw_plan.get("crs"),
        "step_count": len(raw_plan.get("steps") or []),
        "results": [dict(item) for item in results],
        "primary_result": results[-1] if results else None,
        "output_paths": output_paths,
        "delivery": error,
        "quality": None,
        "summary": None,
        "report_path": None,
        "audit_path": None,
        "decision_records": final_decisions,
        "decision_summary": (
            summarize_decision_bundle(final_decisions) if final_decisions else None
        ),
        "map": None,
        "review_required": True,
        "error": dict(error.get("error") or error),
        "algorithm": _algorithm_meta(raw_plan, elapsed=elapsed),
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _run_analysis_core(
    plan: dict[str, Any],
    *,
    output_dir: str,
    input_paths: Sequence[str],
    public: Mapping[str, Any],
    started: float,
) -> dict[str, Any]:
    before = _fingerprints(input_paths)
    try:
        results, execution_warnings, execution_events = _execute_plan(
            plan, output_dir=output_dir, input_paths=input_paths
        )
    except StepFailure as failure:
        plan["warnings"] = _merge_warnings(plan.get("warnings") or [])
        return _failure_payload(
            plan,
            error={
                "ok": False,
                "error": {
                    "code": failure.code,
                    "message": str(failure),
                    "details": failure.details,
                },
            },
            results=failure.results,
            elapsed=_elapsed(started),
            execution_events=failure.execution_events,
        )

    plan["warnings"] = _merge_warnings(plan.get("warnings") or [], execution_warnings)
    changed = _changed_inputs(before, input_paths)
    if changed:
        return _failure_payload(
            plan,
            error={
                "ok": False,
                "error": {
                    "code": "INPUT_MODIFIED",
                    "message": (
                        "One or more inputs changed during analysis; the result is "
                        "not trusted"
                    ),
                    "details": {
                        "changed_paths": changed,
                        "input_paths": list(input_paths),
                    },
                },
            },
            results=results,
            elapsed=_elapsed(started),
            execution_events=execution_events,
        )

    return _deliver_results(
        output_dir, plan, results, public, started, execution_events
    )


def run_analysis(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate, plan, execute and deliver one ``gismap:analysis`` request."""

    started = time.perf_counter()
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise ProcessingError(
            "gismap:analysis parameters must be a JSON object",
            code="INVALID_PARAMETER",
        )

    try:
        public = planner.normalize_public_params(params)
        input_paths, output_dir, recipe_dir, recipe_input_root = (
            planner.validate_public_paths(public)
        )
    except planner.AnalysisPlanError as exc:
        raise ProcessingError(str(exc), code=exc.code, details=exc.details) from exc

    inspected = [_inspect_input(path) for path in input_paths]
    try:
        plan = planner.build_plan(
            request=public["request"],
            goal=public["goal"],
            inputs=inspected,
            output_dir=output_dir,
            options=public["options"],
            max_steps=public["max_steps"],
        )
    except planner.AnalysisPlanError as exc:
        raise ProcessingError(str(exc), code=exc.code, details=exc.details) from exc

    try:
        _validate_target_crs(plan)
    except ProcessingError as exc:
        raise ProcessingError(
            str(exc),
            code=exc.code,
            details={**dict(exc.details or {}), "plan_crs": plan.get("crs")},
        ) from exc

    recipe_preview = None
    if recipe_dir is not None:
        from gismap_mcp.qgis_worker import analysis_reproducibility as repro

        recipe_preview = repro.preflight_analysis_recipe_export(
            plan,
            recipe_dir=recipe_dir,
            output_dir=output_dir,
            input_root=recipe_input_root,
            original_request=public["request"],
            make_map=public["make_map"],
        )

    if not public["execute"]:
        payload = _plan_only_payload(plan, elapsed=_elapsed(started))
        if recipe_preview is not None:
            payload["reproducibility"] = {
                "mode": "plan",
                "recipe_dir": str(recipe_dir),
                "frozen_digest_sha256": recipe_preview["frozen_digest_sha256"],
            }
        return payload

    payload = _run_analysis_core(
        plan, output_dir=output_dir, input_paths=input_paths,
        public=public, started=started,
    )
    if recipe_dir is not None and payload.get("ok"):
        from gismap_mcp.qgis_worker import analysis_reproducibility as repro

        payload["reproducibility"] = repro.finalize_analysis_recipe_export(
            plan,
            payload["results"],
            recipe_dir=recipe_dir,
            output_dir=output_dir,
            input_root=recipe_input_root,
            original_request=public["request"],
            make_map=public["make_map"],
        )
    return payload


def run_frozen_analysis_recipe(frozen_payload: Mapping[str, Any]) -> dict[str, Any]:
    """Execute a validated frozen ``gismap:analysis`` recipe without re-planning."""

    from gismap_mcp.qgis_worker import analysis_reproducibility as repro

    started = time.perf_counter()
    plan, input_paths, output_dir, make_map = repro.build_frozen_plan_for_replay(
        frozen_payload, inspect_fn=_inspect_input
    )
    _validate_target_crs(plan)
    return _run_analysis_core(
        plan,
        output_dir=output_dir,
        input_paths=input_paths,
        public={"make_map": make_map},
        started=started,
    )


def run_analysis_plan(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Plan-only convenience wrapper; never writes analysis outputs."""

    payload = dict(params or {})
    if "execute" in payload or "plan_only" in payload:
        return run_analysis(payload)
    payload["plan_only"] = True
    return run_analysis(payload)


def _deliver_results(output_dir, plan, results, public, started, execution_events=None):
    delivery, delivery_error = _call_delivery(
        output_dir=output_dir,
        plan=plan,
        results=results,
        make_map=public["make_map"],
        execution_events=execution_events,
    )
    elapsed = _elapsed(started)
    if delivery_error is not None:
        return _failure_payload(
            plan,
            error=delivery_error,
            results=results,
            elapsed=elapsed,
            execution_events=execution_events,
        )

    assert delivery is not None
    compact_plan = {k: v for k, v in plan.items() if k != "decision_records"}
    summary = delivery.get("summary") or {}
    return {
        "algorithm_id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "ok": True,
        "mode": "execute",
        "goal": plan.get("goal"),
        "goal_kind": plan.get("goal_kind"),
        "plan": compact_plan,
        "inputs": plan.get("inputs"),
        "crs": plan.get("crs"),
        "step_count": len(plan.get("steps") or []),
        "results": results,
        "primary_result": results[-1],
        "output_paths": [str(item["path"]) for item in results],
        "delivery": delivery,
        "quality": delivery.get("quality"),
        "summary": summary,
        "report_path": delivery.get("report_path"),
        "audit_path": summary.get("audit_path"),
        "map": delivery.get("map"),
        "review_required": bool(delivery.get("review_required")),
        "algorithm": _algorithm_meta(plan, elapsed=elapsed),
    }
