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
from gismap_mcp.qgis_worker.analysis_validation import (
    _canonical,
    _delivery_error,
    _finite,
    _is_within,
    _json_safe,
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
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})
        self.results = [dict(item) for item in results]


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


def _put_metric(metrics: dict[str, Any], key: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, bool) or isinstance(value, int) or isinstance(value, str):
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


def _step_metrics(action: str, result: Mapping[str, Any]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    if action == "reproject_layer":
        _put_metric(
            metrics, "source_crs", (result.get("source_crs") or {}).get("authid")
        )
        _put_metric(metrics, "target_crs", result.get("target_crs"))
        auto = result.get("auto_selected") or {}
        if isinstance(auto, Mapping):
            _put_metric(metrics, "auto_selected_crs", auto.get("authid"))
    elif action == "fix_geometries":
        _put_metric(
            metrics,
            "invalid_geometries_before",
            result.get("invalid_geometries_before"),
        )
        _put_metric(
            metrics, "invalid_geometries_after", result.get("invalid_geometries_after")
        )
        _put_metric(metrics, "repaired_count", result.get("repaired_count"))
        _put_metric(metrics, "feature_count", result.get("feature_count"))
    elif action == "buffer_layer":
        _put_metric(metrics, "distance_m", result.get("distance_m"))
        _put_metric(metrics, "distance_unit", result.get("distance_unit"))
        _put_metric(metrics, "total_area", result.get("total_area"))
        _put_metric(metrics, "feature_count", result.get("feature_count"))
        guard = result.get("crs_guard") or {}
        if isinstance(guard, Mapping) and "auto_reprojected" in guard:
            _put_metric(
                metrics, "auto_reprojected", bool(guard.get("auto_reprojected"))
            )
    elif action == "clip_layer":
        _put_metric(metrics, "feature_count", result.get("feature_count"))
        _put_metric(metrics, "input_type", result.get("input_type"))
        _put_metric(metrics, "geometries_repaired", result.get("geometries_repaired"))
        alignment = result.get("mask_alignment") or {}
        if isinstance(alignment, Mapping):
            _put_metric(metrics, "mask_crs_aligned", bool(alignment.get("changed")))
    elif action == "overlay_layers":
        _put_metric(metrics, "operation", result.get("operation"))
        _put_metric(metrics, "feature_count", result.get("feature_count"))
        _put_metric(metrics, "geometries_repaired", result.get("geometries_repaired"))
    elif action == "zonal_statistics":
        _put_metric(metrics, "feature_count", result.get("feature_count"))
        _put_metric(metrics, "band", result.get("band"))
        _put_metric(metrics, "statistics", result.get("statistics"))
        _put_metric(metrics, "statistics_columns", result.get("statistics_columns"))
        alignment = result.get("raster_alignment") or {}
        if isinstance(alignment, Mapping):
            _put_metric(metrics, "raster_crs_aligned", bool(alignment.get("changed")))
    elif action == "spatial_join":
        _put_metric(metrics, "feature_count", result.get("feature_count"))
        _put_metric(metrics, "joined_count", result.get("joined_count"))
        _put_metric(metrics, "predicate", result.get("predicate"))
        _put_metric(metrics, "join_type", result.get("join_type"))
    return {key: value for key, value in metrics.items() if _json_safe(value)}


def _step_warnings(action: str, result: Mapping[str, Any]) -> list[str]:
    warnings: list[str] = []
    if action == "fix_geometries":
        before = result.get("invalid_geometries_before")
        after = result.get("invalid_geometries_after")
        repaired = result.get("repaired_count")
        if before is not None:
            warnings.append(
                f"Geometry repair: {before} invalid -> {after} invalid "
                f"({repaired if repaired is not None else 'unknown'} repaired) on a "
                "copy."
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
                    f"({report.get('invalid_before')} -> {report.get('invalid_after')}"
                    ")."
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
    feature_count = result.get("feature_count")
    if action in {
        "buffer_layer",
        "clip_layer",
        "overlay_layers",
        "zonal_statistics",
    } and (feature_count == 0):
        warnings.append(
            "The step produced zero features; check that the input extents actually "
            "overlap."
        )
    return warnings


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


def _execute_plan(
    plan: Mapping[str, Any],
    *,
    output_dir: str,
    input_paths: Sequence[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    handlers = _handlers()
    input_keys = {_canonical(path) for path in input_paths}
    seen_outputs: set[str] = set()
    results: list[dict[str, Any]] = []
    warnings: list[str] = []

    for step in plan["steps"]:
        step_id = str(step["id"])
        action = str(step["action"])
        params = dict(step.get("params") or {})
        if action not in _ALLOWED_ACTIONS:
            raise StepFailure(
                f"Unsupported analysis step action {action!r}",
                code="UNSUPPORTED_STEP_ACTION",
                details={"step_id": step_id, "action": action},
                results=results,
            )
        handler = handlers.get(action)
        if handler is None:  # pragma: no cover - guarded by _ALLOWED_ACTIONS
            raise StepFailure(
                f"No handler for analysis action {action!r}",
                code="UNSUPPORTED_STEP_ACTION",
                details={"step_id": step_id, "action": action},
                results=results,
            )
        try:
            result = handler(params)
        except ProcessingError as exc:
            raise StepFailure(
                f"Analysis step '{step_id}' ({action}) failed: {exc}",
                code=str(exc.code or "STEP_FAILED"),
                details={
                    "step_id": step_id,
                    "action": action,
                    "step_details": dict(exc.details or {}),
                },
                results=results,
            ) from exc
        except Exception as exc:
            raise StepFailure(
                f"Analysis step '{step_id}' ({action}) failed: {type(exc).__name__}: "
                f"{exc}",
                code="STEP_FAILED",
                details={"step_id": step_id, "action": action},
                results=results,
            ) from exc

        _verify_step_settings(
            action, params, result, step_id=step_id, results=results
        )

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
        results.append(
            {
                "id": step_id,
                "action": action,
                "path": path,
                "metrics": _step_metrics(action, result),
            }
        )
        warnings.extend(_step_warnings(action, result))
    return results, _merge_warnings(warnings)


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
) -> dict[str, Any]:
    output_paths = [str(item["path"]) for item in results]
    return {
        "algorithm_id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "ok": False,
        "mode": "execute",
        "goal": (plan or {}).get("goal"),
        "goal_kind": (plan or {}).get("goal_kind"),
        "plan": dict(plan or {}),
        "inputs": (plan or {}).get("inputs"),
        "crs": (plan or {}).get("crs"),
        "step_count": len((plan or {}).get("steps") or []),
        "results": [dict(item) for item in results],
        "primary_result": results[-1] if results else None,
        "output_paths": output_paths,
        "delivery": error,
        "quality": None,
        "summary": None,
        "report_path": None,
        "map": None,
        "review_required": True,
        "error": dict(error.get("error") or error),
        "algorithm": _algorithm_meta(plan or {}, elapsed=elapsed),
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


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
        input_paths, output_dir = planner.validate_analysis_paths(
            public["inputs_raw"], public["output_dir_raw"]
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

    if not public["execute"]:
        return _plan_only_payload(plan, elapsed=_elapsed(started))

    before = _fingerprints(input_paths)
    try:
        results, execution_warnings = _execute_plan(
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
        )

    return _deliver_results(output_dir, plan, results, public, started)


def run_analysis_plan(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Plan-only convenience wrapper; never writes analysis outputs."""

    payload = dict(params or {})
    if "execute" in payload or "plan_only" in payload:
        return run_analysis(payload)
    payload["plan_only"] = True
    return run_analysis(payload)


def _deliver_results(output_dir, plan, results, public, started):
    delivery, delivery_error = _call_delivery(
        output_dir=output_dir,
        plan=plan,
        results=results,
        make_map=public["make_map"],
    )
    elapsed = _elapsed(started)
    if delivery_error is not None:
        return _failure_payload(
            plan,
            error=delivery_error,
            results=results,
            elapsed=elapsed,
        )

    assert delivery is not None
    return {
        "algorithm_id": ANALYSIS_ALGO_ID,
        "display_name": ANALYSIS_DISPLAY_NAME,
        "provider": "gismap",
        "ok": True,
        "mode": "execute",
        "goal": plan.get("goal"),
        "goal_kind": plan.get("goal_kind"),
        "plan": plan,
        "inputs": plan.get("inputs"),
        "crs": plan.get("crs"),
        "step_count": len(plan.get("steps") or []),
        "results": results,
        "primary_result": results[-1],
        "output_paths": [str(item["path"]) for item in results],
        "delivery": delivery,
        "quality": delivery.get("quality"),
        "summary": delivery.get("summary"),
        "report_path": delivery.get("report_path"),
        "map": delivery.get("map"),
        "review_required": bool(delivery.get("review_required")),
        "algorithm": _algorithm_meta(plan, elapsed=elapsed),
    }
