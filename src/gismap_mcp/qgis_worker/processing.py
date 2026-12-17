"""Spatial analysis and geoprocessing handlers for the PyQGIS worker.

All functions in this module run inside QGIS' own Python runtime.  Module-level
imports stay pure-Python so the helper functions (path safety, CRS decisions,
enum mapping) can be unit-tested in the project virtualenv without PyQGIS.

Mandatory rules implemented here:

* non-destructive output (never write to an input path, default GeoPackage/TIFF)
* PIT-004 geographic-CRS guard for distance/area/KDE operations
* PIT-006 invalid-geometry recovery via native:fixgeometries
* Processing feedback is captured and mirrored to stderr (never stdout)
"""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker import turbo
from gismap_mcp.qgis_worker.loader import classify_extension

from .processing_inputs import (
    VECTOR_OUTPUT_SUFFIX as VECTOR_OUTPUT_SUFFIX,
    RASTER_OUTPUT_SUFFIX as RASTER_OUTPUT_SUFFIX,
    OUTPUT_VECTOR_EXTENSIONS as OUTPUT_VECTOR_EXTENSIONS,
    OUTPUT_RASTER_EXTENSIONS as OUTPUT_RASTER_EXTENSIONS,
    SHAPEFILE_SIDECARS as SHAPEFILE_SIDECARS,
    PREDICATES as PREDICATES,
    JOIN_TYPES as JOIN_TYPES,
    STATISTICS as STATISTICS,
    STATISTICS_LABELS as STATISTICS_LABELS,
    KERNELS as KERNELS,
    OUTPUT_VALUES as OUTPUT_VALUES,
    END_CAP_STYLES as END_CAP_STYLES,
    JOIN_STYLES as JOIN_STYLES,
    RESAMPLING as RESAMPLING,
    ProcessingError as ProcessingError,
    normalised_path as normalised_path,
    input_path_variants as input_path_variants,
    output_conflict as output_conflict,
    assert_output_not_input as assert_output_not_input,
    _remove_dataset as _remove_dataset,
    prepare_output_path as prepare_output_path,
    recommend_projected_crs as recommend_projected_crs,
    geographic_guard_plan as geographic_guard_plan,
    enum_index as enum_index,
    predicate_indices as predicate_indices,
    statistics_indices as statistics_indices,
    statistics_labels as statistics_labels,
    join_type_index as join_type_index,
    normalise_extent as normalise_extent,
    layer_stem as layer_stem,
    output_kind_for_suffix as output_kind_for_suffix,
)

from .processing_vector import (
    reproject_layer as reproject_layer,
    fix_geometries as fix_geometries,
    buffer_layer as buffer_layer,
    clip_layer as clip_layer,
    overlay_layers as overlay_layers,
    spatial_join as spatial_join,
)
from .processing_raster import (
    _aligned_raw_density as _aligned_raw_density,
    kernel_density as kernel_density,
    zonal_statistics as zonal_statistics,
    _resolve_raster_layers as _resolve_raster_layers,
    normalize_raster_expression as normalize_raster_expression,
    quote_expression_for_native as quote_expression_for_native,
    _extent_argument as _extent_argument,
    raster_calculator as raster_calculator,
)
from .processing_registry import (
    _parameter_schema as _parameter_schema,
    _algorithm_summary as _algorithm_summary,
    _match_score as _match_score,
    search_qgis_algorithms as search_qgis_algorithms,
    _destination_suffix as _destination_suffix,
    _iter_input_strings as _iter_input_strings,
    _guard_generic_distance_algorithm as _guard_generic_distance_algorithm,
    _summarize_output_value as _summarize_output_value,
    _parse_qgis_extent_string as _parse_qgis_extent_string,
    _numeric_parameter as _numeric_parameter,
    _try_fast_qgis_algorithm as _try_fast_qgis_algorithm,
    run_qgis_algorithm as run_qgis_algorithm,
)


@dataclass
class AlgorithmRun:
    algorithm_id: str
    result: dict[str, Any]
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0

    def meta(self) -> dict[str, Any]:
        return {
            "id": self.algorithm_id,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "messages": self.messages[-50:],
            "warnings": self.warnings[-25:],
            "errors": self.errors[-25:],
        }


def _capture_feedback_class():
    from qgis.core import QgsProcessingFeedback

    class CapturingFeedback(QgsProcessingFeedback):
        def __init__(self) -> None:
            super().__init__()
            self.messages: list[str] = []
            self.warnings: list[str] = []
            self.errors: list[str] = []
            self.console: list[str] = []

        @staticmethod
        def _text(value: Any) -> str:
            return " ".join(str(value).replace("\r", " ").split())

        def pushInfo(self, info: str) -> None:  # noqa: N802 - Qt naming
            self.messages.append(self._text(info))

        def pushWarning(self, warning: str) -> None:  # noqa: N802
            self.warnings.append(self._text(warning))

        def pushCommandInfo(self, info: str) -> None:  # noqa: N802
            self.messages.append(self._text(info))

        def pushDebugInfo(self, info: str) -> None:  # noqa: N802
            self.messages.append(self._text(info))

        def pushConsoleInfo(self, info: str) -> None:  # noqa: N802
            self.console.append(self._text(info))

        def reportError(self, error: str) -> None:  # noqa: N802
            self.errors.append(self._text(error))

    return CapturingFeedback


def _write_feedback_stderr(algorithm_id: str, feedback: Any) -> None:
    for line in getattr(feedback, "warnings", []):
        sys.stderr.write(f"[gismap-processing] {algorithm_id} WARNING: {line}\n")
    for line in getattr(feedback, "errors", []):
        sys.stderr.write(f"[gismap-processing] {algorithm_id} ERROR: {line}\n")
    for line in getattr(feedback, "console", []):
        sys.stderr.write(f"[gismap-processing] {algorithm_id} CONSOLE: {line}\n")
    for line in getattr(feedback, "messages", []):
        sys.stderr.write(f"[gismap-processing] {algorithm_id}: {line}\n")
    try:
        sys.stderr.flush()
    except Exception:
        pass


def run_algorithm(algorithm_id: str, parameters: Mapping[str, Any]) -> AlgorithmRun:
    """Run one Processing algorithm with captured feedback."""

    import processing

    turbo.configure_gdal_speed_options()
    feedback = _capture_feedback_class()()
    started = time.perf_counter()
    try:
        with turbo.QT_SINGLETON_LOCK:
            result = processing.run(algorithm_id, dict(parameters), feedback=feedback)
        if not isinstance(result, dict):
            raise ProcessingError(
                f"{algorithm_id} returned a non-object result",
                code="PROCESSING_PROTOCOL_ERROR",
            )
    except ProcessingError:
        raise
    except Exception as exc:
        elapsed = time.perf_counter() - started
        _write_feedback_stderr(algorithm_id, feedback)
        raise ProcessingError(
            f"{algorithm_id} failed: {exc}",
            code="PROCESSING_ALGORITHM_FAILED",
            details={
                "algorithm_id": algorithm_id,
                "exception": exc.__class__.__name__,
                "messages": list(getattr(feedback, "messages", []))[-50:],
                "warnings": list(getattr(feedback, "warnings", []))[-25:],
                "errors": list(getattr(feedback, "errors", []))[-25:],
                "elapsed_seconds": round(elapsed, 4),
            },
        ) from exc
    elapsed = time.perf_counter() - started
    _write_feedback_stderr(algorithm_id, feedback)
    return AlgorithmRun(
        algorithm_id=algorithm_id,
        result=result,
        messages=list(getattr(feedback, "messages", [])),
        warnings=list(getattr(feedback, "warnings", [])),
        errors=list(getattr(feedback, "errors", [])),
        elapsed_seconds=elapsed,
    )


@contextmanager
def _temporary_workdir(prefix: str = "gismap_m2_"):
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _path(value: Any, field_name: str) -> Path:
    if value is None or not str(value).strip():
        raise ProcessingError(f"{field_name} is required", code="MISSING_PARAMETER")
    path = Path(str(value)).expanduser()
    if not path.exists():
        raise ProcessingError(
            f"{field_name} does not exist: {path}",
            code="LAYER_NOT_FOUND",
            details={"path": str(path)},
        )
    return path.resolve()


def _open_vector(path: str | os.PathLike[str]):
    from qgis.core import QgsVectorLayer

    resolved = Path(path)
    layer = QgsVectorLayer(str(resolved), resolved.stem or "layer", "ogr")
    if not layer.isValid():
        provider = layer.dataProvider()
        detail = provider.error().message() if provider else "invalid layer"
        raise ProcessingError(
            f"Could not open vector layer {resolved}: {detail or 'unknown error'}",
            code="LAYER_LOAD_ERROR",
            details={"path": str(resolved)},
        )
    return layer


def _open_raster(path: str | os.PathLike[str]):
    from qgis.core import QgsRasterLayer

    resolved = Path(path)
    layer = QgsRasterLayer(str(resolved), resolved.stem or "layer", "gdal")
    if not layer.isValid():
        provider = layer.dataProvider()
        detail = provider.error().message() if provider else "invalid layer"
        raise ProcessingError(
            f"Could not open raster layer {resolved}: {detail or 'unknown error'}",
            code="LAYER_LOAD_ERROR",
            details={"path": str(resolved)},
        )
    return layer


def _crs_info(crs) -> dict[str, Any]:
    if crs is None or not crs.isValid():
        return {
            "authid": None,
            "description": None,
            "is_geographic": None,
            "valid": False,
            "map_units": None,
        }
    try:
        from qgis.core import QgsUnitTypes

        units = QgsUnitTypes.toString(crs.mapUnits())
    except Exception:
        units = None
    return {
        "authid": crs.authid() or None,
        "description": crs.description() or None,
        "is_geographic": bool(crs.isGeographic()),
        "valid": True,
        "map_units": units,
    }


def _bbox_list(extent) -> list[float] | None:
    try:
        # NOTE (ISSUE-016): QgsRectangle.isEmpty() is True for point/line layers
        # because width or height is zero, even though the coordinates are
        # perfectly valid.  Only reject a true null rectangle.
        if extent is None or extent.isNull():
            return None
        values = [
            float(extent.xMinimum()),
            float(extent.yMinimum()),
            float(extent.xMaximum()),
            float(extent.yMaximum()),
        ]
    except Exception:
        return None
    if not all(math.isfinite(v) for v in values):
        return None
    return values


def _vector_info(
    path: str | os.PathLike[str], *, include_fields: bool = True
) -> dict[str, Any]:
    from qgis.core import QgsWkbTypes

    layer = _open_vector(path)
    try:
        info: dict[str, Any] = {
            "path": str(Path(path).resolve()),
            "layer_type": "vector",
            "feature_count": int(layer.featureCount()),
            "crs": _crs_info(layer.crs()),
            "geometry_type": QgsWkbTypes.displayString(layer.wkbType()),
            "bbox": _bbox_list(layer.extent()),
        }
        if include_fields:
            info["fields"] = [field.name() for field in layer.fields()]
        return info
    finally:
        del layer


def _raster_info(path: str | os.PathLike[str]) -> dict[str, Any]:
    layer = _open_raster(path)
    try:
        return {
            "path": str(Path(path).resolve()),
            "layer_type": "raster",
            "band_count": int(layer.bandCount()),
            "dimensions": {"width": int(layer.width()), "height": int(layer.height())},
            "crs": _crs_info(layer.crs()),
            "bbox": _bbox_list(layer.extent()),
            "pixel_size": {
                "x": float(layer.rasterUnitsPerPixelX()),
                "y": float(layer.rasterUnitsPerPixelY()),
            },
        }
    finally:
        del layer


def _ensure_created(path: str | os.PathLike[str], algorithm_id: str) -> Path:
    resolved = Path(path)
    if not resolved.exists() or not resolved.is_file():
        raise ProcessingError(
            f"{algorithm_id} reported success but did not create the output file",
            code="OUTPUT_NOT_CREATED",
            details={"path": str(resolved), "algorithm_id": algorithm_id},
        )
    try:
        if resolved.stat().st_size <= 0:
            raise ProcessingError(
                f"{algorithm_id} created an empty output file",
                code="OUTPUT_EMPTY",
                details={"path": str(resolved), "algorithm_id": algorithm_id},
            )
    except OSError:
        pass
    return resolved


def _invalid_geometry_count(path: str | os.PathLike[str]) -> int:
    if not turbo.is_mem_uri(path) and Path(path).suffix.lower() != ".shp":
        fast = turbo.fast_invalid_geometry_count(path)
        if fast is not None:
            return fast
    elif turbo.is_mem_uri(path):
        fast = turbo.fast_invalid_geometry_count(path)
        if fast is not None:
            return fast
    layer = _open_vector(path)
    invalid = 0
    try:
        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if geometry is None or geometry.isNull() or not geometry.isGeosValid():
                invalid += 1
        return invalid
    finally:
        del layer


def _fix_if_needed(
    path: str | os.PathLike[str],
    *,
    auto_fix: bool,
    workdir: Path,
    label: str,
) -> tuple[str, dict[str, Any], str | None]:
    """Repair invalid geometries before overlay/clip when requested.

    Returns (path_to_use, report, temporary_path_or_none).
    """

    invalid_before = _invalid_geometry_count(path)
    report: dict[str, Any] = {
        "label": label,
        "checked": True,
        "invalid_before": invalid_before,
        "invalid_after": invalid_before,
        "repaired": False,
    }
    if invalid_before == 0:
        return str(path), report, None
    if not auto_fix:
        raise ProcessingError(
            f"{label} contains {invalid_before} invalid geometries; "
            "re-run with auto_fix_geometries=True to repair them",
            code="INVALID_GEOMETRY",
            details=report,
        )

    fixed = workdir / f"{label}_fixed.gpkg"
    run = run_algorithm(
        "native:fixgeometries",
        {"INPUT": str(path), "OUTPUT": str(fixed)},
    )
    _ensure_created(fixed, "native:fixgeometries")
    invalid_after = _invalid_geometry_count(fixed)
    report.update(
        {
            "invalid_after": invalid_after,
            "repaired": True,
            "fix_algorithm": run.algorithm_id,
        }
    )
    return str(fixed), report, str(fixed)


def _extent_in_lonlat(layer) -> list[float] | None:
    crs = layer.crs()
    extent = layer.extent()
    if crs is None or not crs.isValid() or extent is None or extent.isNull():
        return None
    if crs.isGeographic():
        return _bbox_list(extent)
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsProject,
    )

    target = QgsCoordinateReferenceSystem("EPSG:4326")
    try:
        transform = QgsCoordinateTransform(crs, target, QgsProject.instance())
        box = transform.transformBoundingBox(extent)
        return _bbox_list(box)
    except Exception:
        return None


def _guard_projected(
    layer_path: str | os.PathLike[str],
    *,
    action: str,
    auto_reproject: bool,
    workdir: Path,
    zone_width: int,
    easting_convention: str,
) -> tuple[str, dict[str, Any], str | None]:
    """Apply PIT-004 to a vector layer, optionally reprojecting it."""

    layer = _open_vector(layer_path)
    try:
        crs = layer.crs()
        if crs is None or not crs.isValid():
            raise ProcessingError(
                f"Layer has no valid CRS: {layer_path}",
                code="INVALID_CRS",
                details={"path": str(layer_path)},
            )
        bbox = _extent_in_lonlat(layer)
        plan = geographic_guard_plan(
            bool(crs.isGeographic()),
            bbox,
            auto_reproject=auto_reproject,
            zone_width=zone_width,
            easting_convention=easting_convention,
        )
        guard: dict[str, Any] = {
            "action": action,
            "was_geographic": plan.get("was_geographic"),
            "auto_reprojected": False,
            "original_crs": _crs_info(crs),
            "recommendation": plan.get("recommended"),
        }
        if plan["action"] == "error":
            raise ProcessingError(
                plan["message"],
                code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
                details={
                    **guard,
                    "recommended_authid": (plan.get("recommended") or {}).get("authid"),
                    "suggestion": (
                        "Use reproject_layer with target_crs='auto_cgcs2000' or "
                        "set auto_reproject=True."
                    ),
                },
            )
        if plan["action"] == "pass":
            guard["applied_crs"] = _crs_info(crs)
            return str(layer_path), guard, None

        target_authid = plan["recommended"]["authid"]
        projected = workdir / f"{action}_projected.gpkg"
        run_algorithm(
            "native:reprojectlayer",
            {
                "INPUT": str(layer_path),
                "TARGET_CRS": target_authid,
                "OUTPUT": str(projected),
            },
        )
        _ensure_created(projected, "native:reprojectlayer")
        projected_layer = _open_vector(projected)
        try:
            applied = _crs_info(projected_layer.crs())
        finally:
            del projected_layer
        return str(projected), {
            **guard,
            "auto_reprojected": True,
            "applied_crs": applied,
        }, str(projected)
    finally:
        del layer


def _align_vector(
    path: str | os.PathLike[str],
    target_crs,
    *,
    workdir: Path,
    label: str,
) -> tuple[str, dict[str, Any], str | None]:
    layer = _open_vector(path)
    try:
        if not layer.crs().isValid():
            raise ProcessingError(
                f"Layer has no valid CRS: {path}",
                code="INVALID_CRS",
                details={"path": str(path)},
            )
        if _same_crs(layer.crs(), target_crs):
            return str(path), {"changed": False, "crs": _crs_info(target_crs)}, None
        aligned = workdir / f"{label}_aligned.gpkg"
        run_algorithm(
            "native:reprojectlayer",
            {
                "INPUT": str(path),
                "TARGET_CRS": target_crs.authid() or target_crs.toWkt(),
                "OUTPUT": str(aligned),
            },
        )
        _ensure_created(aligned, "native:reprojectlayer")
        return str(aligned), {
            "changed": True,
            "algorithm_id": "native:reprojectlayer",
            "source_crs": _crs_info(layer.crs()),
            "crs": _crs_info(target_crs),
        }, str(aligned)
    finally:
        del layer


def _align_raster(
    path: str | os.PathLike[str],
    target_crs,
    *,
    workdir: Path,
    label: str,
) -> tuple[str, dict[str, Any], str | None]:
    layer = _open_raster(path)
    try:
        if not layer.crs().isValid():
            raise ProcessingError(
                f"Raster has no valid CRS: {path}",
                code="INVALID_CRS",
                details={"path": str(path)},
            )
        if _same_crs(layer.crs(), target_crs):
            return str(path), {"changed": False, "crs": _crs_info(target_crs)}, None
        aligned = workdir / f"{label}_aligned.tif"
        run_algorithm(
            "gdal:warpreproject",
            {
                "INPUT": str(path),
                "TARGET_CRS": target_crs.authid() or target_crs.toWkt(),
                "RESAMPLING": 0,
                "OUTPUT": str(aligned),
            },
        )
        _ensure_created(aligned, "gdal:warpreproject")
        return str(aligned), {
            "changed": True,
            "algorithm_id": "gdal:warpreproject",
            "resampling": "nearest",
            "resampling_code": 0,
            "source_crs": _crs_info(layer.crs()),
            "crs": _crs_info(target_crs),
        }, str(aligned)
    finally:
        del layer


def _target_crs(authid: str):
    from qgis.core import QgsCoordinateReferenceSystem

    text = str(authid).strip()
    if text.isdigit():
        text = f"EPSG:{text}"
    crs = QgsCoordinateReferenceSystem(text)
    if not crs.isValid():
        crs = QgsCoordinateReferenceSystem()
        if not crs.createFromUserInput(text):
            raise ProcessingError(
                f"Invalid target CRS: {authid}",
                code="INVALID_TARGET_CRS",
                details={"target_crs": authid},
            )
    return crs


def _same_crs(left, right) -> bool:
    """Compare CRS by authid first; WKT strings can differ for the same EPSG."""

    try:
        left_id = (left.authid() or "").strip().upper() if left is not None else ""
        right_id = (right.authid() or "").strip().upper() if right is not None else ""
        if left_id and right_id and left_id == right_id:
            return True
        return bool(left == right)
    except Exception:
        return False


def _crs_from_path(path: str | os.PathLike[str]):
    kind = classify_extension(Path(path))
    layer = _open_vector(path) if kind == "vector" else _open_raster(path)
    try:
        return layer.crs()
    finally:
        del layer


def _sum_area(path: str | os.PathLike[str]) -> float:
    layer = _open_vector(path)
    total = 0.0
    try:
        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if geometry is not None and not geometry.isNull():
                total += float(geometry.area())
    finally:
        del layer
    return total


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return str(value)


# ---------------------------------------------------------------------------
# M2 handlers
# ---------------------------------------------------------------------------


def _resolve_input_ref(value: Any, field_name: str) -> tuple[str | Path, str]:
    if turbo.is_mem_uri(value):
        uri = str(value)
        obj = turbo.STORE.get_mem(uri)
        if obj is None:
            raise ProcessingError(
                f"{field_name} virtual layer not found in memory: {uri}",
                code="LAYER_NOT_FOUND",
                details={"path": uri},
            )
        kind = "raster" if isinstance(obj, turbo.MemRaster) else "vector"
        return uri, kind
    resolved = _path(value, field_name)
    return resolved, classify_extension(resolved)


def _prepare_output_ref(
    output_path: Any,
    *,
    input_paths: Sequence[str | os.PathLike[str] | None] = (),
    default_dir: str | os.PathLike[str] | None = None,
    default_stem: str | None = None,
    default_suffix: str = VECTOR_OUTPUT_SUFFIX,
    kind: str = "vector",
) -> str | Path:
    if turbo.is_mem_uri(output_path):
        uri = str(output_path)
        assert_output_not_input(uri, input_paths)
        turbo.STORE.invalidate_path(uri)
        return uri
    return prepare_output_path(
        output_path,
        input_paths=input_paths,
        default_dir=default_dir,
        default_stem=default_stem,
        default_suffix=default_suffix,
        kind=kind,
    )
