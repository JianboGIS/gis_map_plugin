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
from typing import Any, Iterable, Mapping, Sequence

from gismap_mcp.qgis_worker import turbo
from gismap_mcp.qgis_worker.loader import classify_extension
from gismap_mcp.utils.crs import recommend_for_bbox

VECTOR_OUTPUT_SUFFIX = ".gpkg"
RASTER_OUTPUT_SUFFIX = ".tif"

OUTPUT_VECTOR_EXTENSIONS = {
    ".gpkg",
    ".shp",
    ".geojson",
    ".json",
    ".kml",
    ".gml",
    ".fgb",
    ".sqlite",
    ".tab",
}
OUTPUT_RASTER_EXTENSIONS = {".tif", ".tiff", ".img", ".vrt", ".jp2", ".asc", ".nc"}
SHAPEFILE_SIDECARS = (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx")

PREDICATES = {
    "intersects": 0,
    "intersect": 0,
    "contains": 1,
    "contain": 1,
    "equals": 2,
    "equal": 2,
    "touches": 3,
    "touch": 3,
    "overlaps": 4,
    "overlap": 4,
    "within": 5,
    "are within": 5,
    "crosses": 6,
    "cross": 6,
}
JOIN_TYPES = {
    "one_to_many": 0,
    "one-to-many": 0,
    "many": 0,
    "one_to_one": 1,
    "one-to-one": 1,
    "first": 1,
    "largest_overlap": 2,
    "largest-overlap": 2,
    "overlap": 2,
}
STATISTICS = {
    "count": 0,
    "sum": 1,
    "mean": 2,
    "average": 2,
    "median": 3,
    "stdev": 4,
    "std": 4,
    "stddev": 4,
    "st_dev": 4,
    "standard_deviation": 4,
    "min": 5,
    "minimum": 5,
    "max": 6,
    "maximum": 6,
    "range": 7,
    "minority": 8,
    "majority": 9,
}
STATISTICS_LABELS = (
    "count",
    "sum",
    "mean",
    "median",
    "stdev",
    "min",
    "max",
    "range",
    "minority",
    "majority",
)
KERNELS = {
    "quartic": 0,
    "triangular": 1,
    "uniform": 2,
    "triweight": 3,
    "epanechnikov": 4,
}
OUTPUT_VALUES = {"raw": 0, "scaled": 1}
END_CAP_STYLES = {"round": 0, "flat": 1, "square": 2}
JOIN_STYLES = {"round": 0, "miter": 1, "bevel": 2}
RESAMPLING = {
    "nearest": 0,
    "bilinear": 1,
    "cubic": 2,
    "cubicspline": 3,
    "cubic_spline": 3,
    "lanczos": 4,
    "average": 5,
    "mode": 6,
    "max": 7,
    "maximum": 7,
    "min": 8,
    "minimum": 8,
    "median": 9,
}


class ProcessingError(RuntimeError):
    """Structured worker-side failure with a stable machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROCESSING_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable without PyQGIS)
# ---------------------------------------------------------------------------


def normalised_path(path: str | os.PathLike[str]) -> str:
    raw = os.fspath(path)
    try:
        resolved = os.path.realpath(raw)
    except (OSError, ValueError):
        resolved = os.path.abspath(raw)
    return os.path.normcase(resolved)


def input_path_variants(path: str | os.PathLike[str]) -> list[str]:
    """Return a path plus its shapefile sidecars, for overwrite detection."""

    base = Path(path).expanduser()
    variants = [base]
    if base.suffix.lower() == ".shp":
        variants.extend(base.with_suffix(suffix) for suffix in SHAPEFILE_SIDECARS)
    return [str(item) for item in variants]


def output_conflict(
    output_path: str | os.PathLike[str],
    input_paths: Sequence[str | os.PathLike[str] | None],
) -> dict[str, str] | None:
    """Return details when *output_path* would overwrite an input dataset."""

    output_key = normalised_path(output_path)
    for raw in input_paths:
        if raw is None or not str(raw).strip():
            continue
        for candidate in input_path_variants(raw):
            if normalised_path(candidate) == output_key:
                return {
                    "output_path": str(output_path),
                    "input_path": str(raw),
                    "matched_path": candidate,
                }
    return None


def assert_output_not_input(
    output_path: str | os.PathLike[str],
    input_paths: Sequence[str | os.PathLike[str] | None],
) -> None:
    conflict = output_conflict(output_path, input_paths)
    if conflict is not None:
        raise ProcessingError(
            "output_path must not overwrite an input dataset",
            code="OUTPUT_OVERLAPS_INPUT",
            details=conflict,
        )


def _remove_dataset(path: Path) -> None:
    targets = [path]
    if path.suffix.lower() == ".shp":
        targets.extend(path.with_suffix(suffix) for suffix in SHAPEFILE_SIDECARS)
    if path.suffix.lower() == ".gpkg":
        targets.extend(
            Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
        )
    for target in targets:
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass


def prepare_output_path(
    output_path: str | os.PathLike[str] | None,
    *,
    input_paths: Sequence[str | os.PathLike[str] | None] = (),
    default_dir: str | os.PathLike[str] | None = None,
    default_stem: str | None = None,
    default_suffix: str = VECTOR_OUTPUT_SUFFIX,
    kind: str = "vector",
    overwrite: bool = True,
) -> Path:
    """Resolve, validate, create parents for, and clear a worker output path."""

    if output_path is None or not str(output_path).strip():
        if default_dir is None or default_stem is None:
            raise ProcessingError(
                "output_path is required (no default location is available)",
                code="OUTPUT_PATH_REQUIRED",
            )
        path = Path(default_dir) / f"{default_stem}{default_suffix}"
    else:
        path = Path(str(output_path)).expanduser()
        if path.suffix == "":
            path = path.with_suffix(default_suffix)

    if kind == "vector" and path.suffix.lower() not in OUTPUT_VECTOR_EXTENSIONS:
        raise ProcessingError(
            f"Unsupported vector output extension '{path.suffix}'. "
            f"Use one of: {', '.join(sorted(OUTPUT_VECTOR_EXTENSIONS))}",
            code="UNSUPPORTED_OUTPUT_FORMAT",
            details={"path": str(path), "kind": "vector"},
        )
    if kind == "raster" and path.suffix.lower() not in OUTPUT_RASTER_EXTENSIONS:
        raise ProcessingError(
            f"Unsupported raster output extension '{path.suffix}'. "
            f"Use one of: {', '.join(sorted(OUTPUT_RASTER_EXTENSIONS))}",
            code="UNSUPPORTED_OUTPUT_FORMAT",
            details={"path": str(path), "kind": "raster"},
        )

    path = path.resolve()
    assert_output_not_input(path, input_paths)

    if path.exists() and path.is_dir():
        raise ProcessingError(
            f"output_path points at a directory: {path}",
            code="INVALID_OUTPUT_PATH",
            details={"path": str(path)},
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ProcessingError(
            f"Could not create output directory {path.parent}: {exc}",
            code="OUTPUT_DIRECTORY_ERROR",
            details={"path": str(path.parent)},
        ) from exc

    if path.exists():
        if not overwrite:
            raise ProcessingError(
                f"Output already exists: {path}",
                code="OUTPUT_EXISTS",
                details={"path": str(path)},
            )
        _remove_dataset(path)
    turbo.STORE.invalidate_path(path)
    return path


def recommend_projected_crs(
    bbox: Sequence[float] | None,
    *,
    zone_width: int = 3,
    easting_convention: str = "zone",
) -> dict[str, Any] | None:
    """Recommend CGCS2000 inside China, otherwise a suitable UTM zone."""

    recommendation = recommend_for_bbox(
        bbox, zone_width=zone_width, easting_convention=easting_convention
    )
    if recommendation is not None:
        return {**recommendation, "method": "cgcs2000_gauss_kruger"}

    if bbox is None:
        return None
    try:
        min_x, min_y, max_x, max_y = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (min_x, min_y, max_x, max_y)):
        return None
    if not (-180.0 <= min_x <= max_x <= 180.0 and -90.0 <= min_y <= max_y <= 90.0):
        return None
    lon = (min_x + max_x) / 2.0
    lat = (min_y + max_y) / 2.0
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = min(max(zone, 1), 60)
    epsg = (32600 if lat >= 0 else 32700) + zone
    hemisphere = "N" if lat >= 0 else "S"
    return {
        "epsg": epsg,
        "authid": f"EPSG:{epsg}",
        "name": f"WGS 84 / UTM zone {zone}{hemisphere}",
        "zone": zone,
        "zone_width": 6,
        "central_meridian": None,
        "method": "utm",
    }


def geographic_guard_plan(
    is_geographic: bool,
    bbox: Sequence[float] | None,
    *,
    auto_reproject: bool,
    zone_width: int = 3,
    easting_convention: str = "zone",
) -> dict[str, Any]:
    """Decide what to do before a metre-based operation on a layer.

    The result is pure data so the rule can be unit-tested without a QGIS
    runtime.  The action is one of "pass", "reproject" or "error".
    """

    if not is_geographic:
        return {
            "required": False,
            "action": "pass",
            "was_geographic": False,
            "recommended": None,
        }

    recommendation = recommend_projected_crs(
        bbox, zone_width=zone_width, easting_convention=easting_convention
    )
    if recommendation is None:
        return {
            "required": True,
            "action": "error",
            "was_geographic": True,
            "recommended": None,
            "code": "GEOGRAPHIC_CRS_RECOMMENDATION_FAILED",
            "message": (
                "The layer uses a geographic CRS and no projected CRS could be "
                "recommended from its extent. Provide an explicit projected CRS."
            ),
        }

    if not auto_reproject:
        return {
            "required": True,
            "action": "error",
            "was_geographic": True,
            "recommended": recommendation,
            "code": "GEOGRAPHIC_CRS_REQUIRES_PROJECTION",
            "message": (
                "Distance/area operations cannot run on a geographic CRS without "
                "interpreting the distance as degrees. Re-run with "
                "auto_reproject=True or reproject the layer to "
                f"{recommendation['authid']} first."
            ),
        }

    return {
        "required": True,
        "action": "reproject",
        "was_geographic": True,
        "recommended": recommendation,
    }


def enum_index(mapping: Mapping[str, int], value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ProcessingError(f"{field} must not be a boolean", code="INVALID_PARAMETER")
    if isinstance(value, int):
        return int(value)
    if isinstance(value, str):
        key = value.strip().lower().replace("-", "_")
        if key in mapping:
            return int(mapping[key])
        spaced = key.replace("_", " ")
        if spaced in mapping:
            return int(mapping[spaced])
    raise ProcessingError(
        f"Unsupported {field} value: {value!r}. Supported: {sorted(mapping)}",
        code="INVALID_PARAMETER",
        details={"field": field, "value": value, "supported": sorted(mapping)},
    )


def predicate_indices(predicates: str | Iterable[str]) -> list[int]:
    values = [predicates] if isinstance(predicates, str) else list(predicates)
    if not values:
        raise ProcessingError("At least one predicate is required", code="INVALID_PARAMETER")
    return [enum_index(PREDICATES, value, field="predicate") for value in values]


def statistics_indices(statistics: Iterable[str] | None) -> list[int]:
    values = list(statistics) if statistics else [
        "count",
        "sum",
        "mean",
        "min",
        "max",
        "stdev",
    ]
    return [enum_index(STATISTICS, value, field="statistics") for value in values]


def statistics_labels(statistics: Iterable[str] | None) -> list[str]:
    values = list(statistics) if statistics else [
        "count",
        "sum",
        "mean",
        "min",
        "max",
        "stdev",
    ]
    labels = []
    for value in values:
        index = enum_index(STATISTICS, value, field="statistics")
        labels.append(STATISTICS_LABELS[index])
    return labels


def join_type_index(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip().lower().replace(" ", "_")
    if text in JOIN_TYPES:
        return JOIN_TYPES[text]
    if "separate" in text:
        return 0
    if "largest" in text:
        return 2
    if "first" in text:
        return 1
    raise ProcessingError(
        f"Unsupported join_type: {value!r}",
        code="INVALID_PARAMETER",
        details={"supported": ["one_to_many", "one_to_one", "largest_overlap"]},
    )


def normalise_extent(value: Any, *, field: str = "extent") -> list[float] | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        parts = [p for p in value.replace(";", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ProcessingError(
            f"{field} must be a [xmin, ymin, xmax, ymax] list or comma string",
            code="INVALID_PARAMETER",
        )
    if len(parts) != 4:
        raise ProcessingError(
            f"{field} must contain exactly four numbers",
            code="INVALID_PARAMETER",
            details={"value": value},
        )
    try:
        numbers = [float(v) for v in parts]
    except (TypeError, ValueError) as exc:
        raise ProcessingError(
            f"{field} contains a non-numeric value", code="INVALID_PARAMETER"
        ) from exc
    if not all(math.isfinite(v) for v in numbers):
        raise ProcessingError(
            f"{field} contains a non-finite value", code="INVALID_PARAMETER"
        )
    if numbers[0] >= numbers[2] or numbers[1] >= numbers[3]:
        raise ProcessingError(
            f"{field} must satisfy xmin < xmax and ymin < ymax",
            code="INVALID_PARAMETER",
            details={"value": numbers},
        )
    return numbers


def layer_stem(path: str | os.PathLike[str], action: str) -> str:
    base = Path(path)
    name = base.name if base.suffix.lower() == ".gdb" else base.stem
    return f"{name}_{action}"


def output_kind_for_suffix(suffix: str) -> str | None:
    suffix = suffix.lower()
    if suffix in OUTPUT_RASTER_EXTENSIONS:
        return "raster"
    if suffix in OUTPUT_VECTOR_EXTENSIONS:
        return "vector"
    return None


# ---------------------------------------------------------------------------
# QGIS helpers
# ---------------------------------------------------------------------------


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


def reproject_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    input_ref, kind = _resolve_input_ref(params.get("input_path"), "input_path")
    target = str(params.get("target_crs") or "auto_cgcs2000").strip()

    auto_selected = None
    source_crs_info: dict[str, Any] | None = None
    if target.lower() == "auto_cgcs2000":
        if kind == "vector" and not turbo.is_mem_uri(input_ref) and Path(input_ref).suffix.lower() != ".shp" and turbo.turbo_enabled() and turbo.has_vector_turbo():
            mem_vec = turbo.load_mem_vector(input_ref)
            gdf = mem_vec.gdf
            if gdf.crs is None:
                lonlat_bbox = mem_vec.bbox
            elif gdf.crs.is_geographic:
                lonlat_bbox = mem_vec.bbox
            else:
                b = gdf.to_crs("EPSG:4326").total_bounds
                lonlat_bbox = [float(b[0]), float(b[1]), float(b[2]), float(b[3])] if all(math.isfinite(float(v)) for v in b) else None
            source_crs_info = turbo._crs_meta_from_gdf(gdf, mem_vec.authid)
        elif turbo.is_mem_uri(input_ref) and kind == "vector":
            mem_vec = turbo.load_mem_vector(input_ref)
            gdf = mem_vec.gdf
            if gdf.crs is not None and not gdf.crs.is_geographic:
                b = gdf.to_crs("EPSG:4326").total_bounds
                lonlat_bbox = [float(b[0]), float(b[1]), float(b[2]), float(b[3])]
            else:
                lonlat_bbox = mem_vec.bbox
            source_crs_info = turbo._crs_meta_from_gdf(gdf, mem_vec.authid)
        else:
            with _temporary_workdir() as tmp_w:
                disk_in = turbo.materialize_to_disk(input_ref, tmp_w, "in", kind=kind)
                layer = _open_vector(disk_in) if kind == "vector" else _open_raster(disk_in)
                try:
                    lonlat_bbox = _extent_in_lonlat(layer)
                    source_crs_info = _crs_info(layer.crs())
                finally:
                    del layer
        recommendation = recommend_projected_crs(
            lonlat_bbox,
            zone_width=int(params.get("zone_width", 3)),
            easting_convention=str(params.get("easting_convention", "zone")),
        )
        if recommendation is None:
            raise ProcessingError(
                "auto_cgcs2000 could not determine a projection from the dataset "
                "extent. Provide target_crs explicitly.",
                code="AUTOMATIC_CRS_UNAVAILABLE",
                details={"path": str(input_ref), "bbox_lonlat": lonlat_bbox},
            )
        target_crs = recommendation["authid"]
        auto_selected = recommendation
    else:
        target_crs = _target_crs(target).authid() or target

    suffix = VECTOR_OUTPUT_SUFFIX if kind == "vector" else RASTER_OUTPUT_SUFFIX
    default_dir = Path(input_ref).parent if not turbo.is_mem_uri(input_ref) else None
    default_stem = layer_stem(input_ref, "reprojected") if not turbo.is_mem_uri(input_ref) else "reprojected"
    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=default_dir,
        default_stem=default_stem,
        default_suffix=suffix,
        kind=kind,
    )

    if kind == "vector" and (turbo.is_mem_uri(input_ref) or Path(input_ref).suffix.lower() != ".shp"):
        fast = turbo.fast_reproject_vector(
            input_ref, target_crs, output, auto_selected=auto_selected
        )
        if fast is not None:
            return fast

    with _temporary_workdir() as workdir:
        disk_in = turbo.materialize_to_disk(input_ref, workdir, "reproj_in", kind=kind)
        disk_out = workdir / f"reproj_out{suffix}" if turbo.is_mem_uri(output) else Path(output)
        if kind == "vector":
            run = run_algorithm(
                "native:reprojectlayer",
                {
                    "INPUT": str(disk_in),
                    "TARGET_CRS": target_crs,
                    "OUTPUT": str(disk_out),
                },
            )
            _ensure_created(disk_out, "native:reprojectlayer")
            if turbo.is_mem_uri(output):
                info = turbo.write_vector_mem_or_disk(turbo.load_mem_vector(disk_out, cache_file=False), output)
            else:
                info = _vector_info(disk_out)
        else:
            resampling = enum_index(
                RESAMPLING, params.get("resampling", "nearest"), field="resampling"
            )
            run = run_algorithm(
                "gdal:warpreproject",
                {
                    "INPUT": str(disk_in),
                    "TARGET_CRS": target_crs,
                    "RESAMPLING": resampling,
                    "OUTPUT": str(disk_out),
                },
            )
            _ensure_created(disk_out, "gdal:warpreproject")
            if turbo.is_mem_uri(output):
                info = turbo.write_raster_mem_or_disk(turbo.load_mem_raster(disk_out, cache_file=False), output)
            else:
                info = _raster_info(disk_out)
        if source_crs_info is None:
            source_crs_info = _crs_info(_crs_from_path(disk_in))

    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "source_crs": source_crs_info,
        "target_crs": target_crs,
        "auto_selected": auto_selected,
        "algorithm": run.meta(),
    }


def fix_geometries(params: Mapping[str, Any]) -> dict[str, Any]:
    input_path = _path(params.get("input_path"), "input_path")
    if classify_extension(input_path) != "vector":
        raise ProcessingError(
            "fix_geometries requires a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_path)},
        )
    output = prepare_output_path(
        params.get("output_path"),
        input_paths=[input_path],
        default_dir=input_path.parent,
        default_stem=layer_stem(input_path, "fixed"),
        default_suffix=VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )
    invalid_before = _invalid_geometry_count(input_path)
    run = run_algorithm(
        "native:fixgeometries",
        {"INPUT": str(input_path), "OUTPUT": str(output)},
    )
    _ensure_created(output, "native:fixgeometries")
    invalid_after = _invalid_geometry_count(output)
    info = _vector_info(output)
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_path),
        "feature_count": info["feature_count"],
        "crs": info["crs"],
        "invalid_geometries_before": invalid_before,
        "invalid_geometries_after": invalid_after,
        "repaired_count": max(0, invalid_before - invalid_after),
        "algorithm": run.meta(),
    }


def buffer_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    input_ref, kind = _resolve_input_ref(params.get("input_path"), "input_path")
    if kind != "vector":
        raise ProcessingError(
            "buffer_layer requires a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_ref)},
        )
    try:
        distance = float(params.get("distance_m", params.get("distance", 1000.0)))
    except (TypeError, ValueError) as exc:
        raise ProcessingError(
            "distance_m must be a number", code="INVALID_PARAMETER"
        ) from exc
    if not math.isfinite(distance) or distance <= 0:
        raise ProcessingError(
            "distance_m must be a positive finite number", code="INVALID_PARAMETER"
        )
    segments = int(params.get("segments", 5))
    if segments < 1 or segments > 100:
        raise ProcessingError(
            "segments must be between 1 and 100", code="INVALID_PARAMETER"
        )
    dissolve = bool(params.get("dissolve", False))
    auto_reproject = bool(params.get("auto_reproject", True))
    end_cap = enum_index(
        END_CAP_STYLES, params.get("end_cap_style", "round"), field="end_cap_style"
    )
    join_style = enum_index(
        JOIN_STYLES, params.get("join_style", "round"), field="join_style"
    )

    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=Path(input_ref).parent if not turbo.is_mem_uri(input_ref) else None,
        default_stem=layer_stem(input_ref, "buffer") if not turbo.is_mem_uri(input_ref) else "buffer",
        default_suffix=VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if end_cap == 0 and join_style == 0 and (turbo.is_mem_uri(input_ref) or Path(input_ref).suffix.lower() != ".shp"):
        fast = turbo.fast_buffer_vector(
            input_ref,
            distance,
            output,
            segments=segments,
            dissolve=dissolve,
            auto_reproject=auto_reproject,
            zone_width=int(params.get("zone_width", 3)),
            easting_convention=str(params.get("easting_convention", "zone")),
        )
        if fast is not None:
            return fast

    with _temporary_workdir() as workdir:
        disk_in = turbo.materialize_to_disk(input_ref, workdir, "buf_in", kind="vector")
        disk_out = workdir / "buf_out.gpkg" if turbo.is_mem_uri(output) else Path(output)
        working, guard, _temporary = _guard_projected(
            disk_in,
            action="buffer",
            auto_reproject=auto_reproject,
            workdir=workdir,
            zone_width=int(params.get("zone_width", 3)),
            easting_convention=str(params.get("easting_convention", "zone")),
        )
        run = run_algorithm(
            "native:buffer",
            {
                "INPUT": working,
                "DISTANCE": distance,
                "SEGMENTS": segments,
                "END_CAP_STYLE": end_cap,
                "JOIN_STYLE": join_style,
                "DISSOLVE": dissolve,
                "OUTPUT": str(disk_out),
            },
        )
        _ensure_created(disk_out, "native:buffer")
        area = _sum_area(disk_out)
        if turbo.is_mem_uri(output):
            info = turbo.write_vector_mem_or_disk(turbo.load_mem_vector(disk_out, cache_file=False), output)
        else:
            info = _vector_info(disk_out)

    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "distance_m": distance,
        "segments": segments,
        "dissolve": dissolve,
        "distance_unit": (info.get("crs") or {}).get("map_units"),
        "total_area": area,
        "crs_guard": guard,
        "algorithm": run.meta(),
    }


def clip_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    input_ref, input_kind = _resolve_input_ref(params.get("input_path"), "input_path")
    mask_ref, mask_kind = _resolve_input_ref(
        params.get("mask_path", params.get("overlay_path")), "mask_path"
    )
    if mask_kind != "vector":
        raise ProcessingError(
            "clip mask must be a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(mask_ref)},
        )
    auto_fix = bool(params.get("auto_fix_geometries", True))

    suffix = RASTER_OUTPUT_SUFFIX if input_kind == "raster" else VECTOR_OUTPUT_SUFFIX
    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref, mask_ref],
        default_dir=Path(input_ref).parent if not turbo.is_mem_uri(input_ref) else None,
        default_stem=layer_stem(input_ref, "clip") if not turbo.is_mem_uri(input_ref) else "clip",
        default_suffix=suffix,
        kind=input_kind,
    )

    if input_kind == "vector" and (
        (turbo.is_mem_uri(input_ref) or Path(input_ref).suffix.lower() != ".shp")
        and (turbo.is_mem_uri(mask_ref) or Path(mask_ref).suffix.lower() != ".shp")
    ):
        fast = turbo.fast_clip_vector(input_ref, mask_ref, output, auto_fix=auto_fix)
        if fast is not None:
            return fast

    with _temporary_workdir() as workdir:
        disk_in = turbo.materialize_to_disk(input_ref, workdir, "clip_in", kind=input_kind)
        disk_mask = turbo.materialize_to_disk(mask_ref, workdir, "clip_mask_in", kind="vector")
        disk_out = workdir / f"clip_out{suffix}" if turbo.is_mem_uri(output) else Path(output)
        source_crs = _crs_from_path(disk_in)
        aligned_mask, alignment, _temp_mask = _align_vector(
            disk_mask, source_crs, workdir=workdir, label="clip_mask"
        )
        fixed_mask, mask_report, _temp_fixed = _fix_if_needed(
            aligned_mask, auto_fix=auto_fix, workdir=workdir, label="clip_mask"
        )
        input_report: dict[str, Any] | None = None
        source_for_clip = str(disk_in)
        if input_kind == "vector":
            source_for_clip, input_report, _temp_input = _fix_if_needed(
                disk_in, auto_fix=auto_fix, workdir=workdir, label="clip_input"
            )
            algorithm_id = "native:clip"
            run = run_algorithm(
                algorithm_id,
                {"INPUT": source_for_clip, "OVERLAY": fixed_mask, "OUTPUT": str(disk_out)},
            )
        else:
            algorithm_id = "gdal:cliprasterbymasklayer"
            run = run_algorithm(
                algorithm_id,
                {
                    "INPUT": str(disk_in),
                    "MASK": fixed_mask,
                    "CROP_TO_CUTLINE": True,
                    "KEEP_RESOLUTION": True,
                    "OUTPUT": str(disk_out),
                },
            )

        _ensure_created(disk_out, algorithm_id)
        if turbo.is_mem_uri(output):
            if input_kind == "vector":
                info = turbo.write_vector_mem_or_disk(turbo.load_mem_vector(disk_out, cache_file=False), output)
            else:
                info = turbo.write_raster_mem_or_disk(turbo.load_mem_raster(disk_out, cache_file=False), output)
        else:
            info = _vector_info(disk_out) if input_kind == "vector" else _raster_info(disk_out)
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "mask_path": str(mask_ref),
        "input_type": input_kind,
        "mask_alignment": alignment,
        "mask_geometry_report": mask_report,
        "input_geometry_report": input_report,
        "geometries_repaired": bool(
            mask_report.get("repaired") or (input_report or {}).get("repaired")
        ),
        "crs": info.get("crs"),
        "algorithm": run.meta(),
    }


def overlay_layers(params: Mapping[str, Any]) -> dict[str, Any]:
    input_path = _path(params.get("input_path"), "input_path")
    if classify_extension(input_path) != "vector":
        raise ProcessingError(
            "overlay_layers requires vector inputs",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_path)},
        )
    operation = str(params.get("operation", "intersection")).strip().lower()
    if operation not in {"intersection", "union", "difference", "dissolve"}:
        raise ProcessingError(
            f"Unsupported operation: {operation}",
            code="INVALID_PARAMETER",
            details={"supported": ["intersection", "union", "difference", "dissolve"]},
        )
    overlay_resolved = None
    if operation != "dissolve":
        overlay_resolved = _path(
            params.get("overlay_path", params.get("overlay_input")), "overlay_path"
        )
        if classify_extension(overlay_resolved) != "vector":
            raise ProcessingError(
                "overlay_path must be a vector layer",
                code="WRONG_LAYER_TYPE",
                details={"path": str(overlay_resolved)},
            )
    auto_fix = bool(params.get("auto_fix_geometries", True))
    dissolve_fields = params.get("dissolve_fields")
    if isinstance(dissolve_fields, str):
        dissolve_fields = [dissolve_fields]
    elif dissolve_fields is not None:
        dissolve_fields = [str(value) for value in dissolve_fields]

    output = prepare_output_path(
        params.get("output_path"),
        input_paths=[p for p in (input_path, overlay_resolved) if p is not None],
        default_dir=input_path.parent,
        default_stem=layer_stem(input_path, operation),
        default_suffix=VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    input_crs = _crs_from_path(input_path)
    reports: list[dict[str, Any]] = []
    alignment: dict[str, Any] = {"changed": False}

    with _temporary_workdir() as workdir:
        fixed_input, report, _temp = _fix_if_needed(
            input_path, auto_fix=auto_fix, workdir=workdir, label="input"
        )
        reports.append(report)
        working_overlay = None
        if overlay_resolved is not None:
            aligned_overlay, alignment, _temp2 = _align_vector(
                overlay_resolved, input_crs, workdir=workdir, label="overlay"
            )
            working_overlay, report, _temp3 = _fix_if_needed(
                aligned_overlay, auto_fix=auto_fix, workdir=workdir, label="overlay"
            )
            reports.append(report)

        if operation == "dissolve":
            algorithm_id = "native:dissolve"
            algorithm_params: dict[str, Any] = {
                "INPUT": fixed_input,
                "OUTPUT": str(output),
            }
            if dissolve_fields:
                algorithm_params["FIELD"] = dissolve_fields
        else:
            algorithm_id = {
                "intersection": "native:intersection",
                "union": "native:union",
                "difference": "native:difference",
            }[operation]
            algorithm_params = {
                "INPUT": fixed_input,
                "OVERLAY": working_overlay,
                "OUTPUT": str(output),
            }

        try:
            run = run_algorithm(algorithm_id, algorithm_params)
        except ProcessingError as exc:
            message = str(exc).lower()
            repaired = any(report.get("repaired") for report in reports)
            if auto_fix and not repaired and (
                "invalid geometry" in message or "geos exception" in message
            ):
                # Recovery path: some datasets report valid but still trip GEOS.
                fixed_input, report, _temp4 = _fix_if_needed(
                    input_path, auto_fix=True, workdir=workdir, label="input_retry"
                )
                reports.append(report)
                _remove_dataset(output)
                algorithm_params["INPUT"] = fixed_input
                if overlay_resolved is not None:
                    aligned_overlay, alignment, _temp5 = _align_vector(
                        overlay_resolved, input_crs, workdir=workdir, label="overlay_retry"
                    )
                    working_overlay, report, _temp6 = _fix_if_needed(
                        aligned_overlay,
                        auto_fix=True,
                        workdir=workdir,
                        label="overlay_retry",
                    )
                    reports.append(report)
                    algorithm_params["OVERLAY"] = working_overlay
                run = run_algorithm(algorithm_id, algorithm_params)
            else:
                raise

    _ensure_created(output, algorithm_id)
    info = _vector_info(output)
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_path),
        "overlay_path": str(overlay_resolved) if overlay_resolved else None,
        "operation": operation,
        "dissolve_fields": dissolve_fields,
        "overlay_alignment": alignment,
        "geometry_reports": reports,
        "geometries_repaired": any(report.get("repaired") for report in reports),
        "crs": info.get("crs"),
        "algorithm": run.meta(),
    }


def spatial_join(params: Mapping[str, Any]) -> dict[str, Any]:
    input_path = _path(params.get("input_path"), "input_path")
    join_path = _path(params.get("join_path"), "join_path")
    for label, path in (("input_path", input_path), ("join_path", join_path)):
        if classify_extension(path) != "vector":
            raise ProcessingError(
                f"{label} must be a vector layer",
                code="WRONG_LAYER_TYPE",
                details={"path": str(path)},
            )

    predicate = params.get("predicate", "intersects")
    predicates = predicate_indices(
        predicate if isinstance(predicate, (list, tuple)) else [predicate]
    )
    join_method = join_type_index(params.get("join_type", "one_to_many"))
    fields_to_copy = params.get("fields_to_copy")
    if fields_to_copy is not None:
        fields_to_copy = [str(value) for value in fields_to_copy]
    prefix = str(params.get("prefix", "joined_"))
    discard_nonmatching = bool(params.get("discard_nonmatching", False))

    output = prepare_output_path(
        params.get("output_path"),
        input_paths=[input_path, join_path],
        default_dir=input_path.parent,
        default_stem=layer_stem(input_path, "join"),
        default_suffix=VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if fields_to_copy:
        join_layer = _open_vector(join_path)
        try:
            available = {field.name() for field in join_layer.fields()}
        finally:
            del join_layer
        missing = [name for name in fields_to_copy if name not in available]
        if missing:
            raise ProcessingError(
                f"fields_to_copy not present in join layer: {missing}",
                code="INVALID_FIELD",
                details={"missing": missing, "available": sorted(available)},
            )

    input_crs = _crs_from_path(input_path)
    with _temporary_workdir() as workdir:
        aligned_join, alignment, _temp = _align_vector(
            join_path, input_crs, workdir=workdir, label="join"
        )
        algorithm_params: dict[str, Any] = {
            "INPUT": str(input_path),
            "PREDICATE": predicates,
            "JOIN": aligned_join,
            "METHOD": join_method,
            "DISCARD_NONMATCHING": discard_nonmatching,
            "PREFIX": prefix,
            "OUTPUT": str(output),
        }
        if fields_to_copy:
            algorithm_params["JOIN_FIELDS"] = fields_to_copy
        run = run_algorithm("native:joinattributesbylocation", algorithm_params)

    _ensure_created(output, "native:joinattributesbylocation")
    info = _vector_info(output)
    try:
        joined_count = int(str(run.result.get("JOINED_COUNT")))
    except (TypeError, ValueError):
        joined_count = None
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_path),
        "join_path": str(join_path),
        "predicate": predicate,
        "join_type": params.get("join_type", "one_to_many"),
        "fields_to_copy": fields_to_copy,
        "prefix": prefix,
        "join_alignment": alignment,
        "joined_count": joined_count,
        "crs": info.get("crs"),
        "algorithm": run.meta(),
    }


def kernel_density(params: Mapping[str, Any]) -> dict[str, Any]:
    input_ref, in_kind = _resolve_input_ref(params.get("input_path"), "input_path")
    if in_kind != "vector":
        raise ProcessingError(
            "kernel_density requires a vector point layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_ref)},
        )
    try:
        radius = float(params.get("radius", params.get("radius_m", 1000.0)))
        pixel_size = float(params.get("pixel_size", 100.0))
    except (TypeError, ValueError) as exc:
        raise ProcessingError(
            "radius and pixel_size must be numeric", code="INVALID_PARAMETER"
        ) from exc
    if (
        radius <= 0
        or pixel_size <= 0
        or not math.isfinite(radius)
        or not math.isfinite(pixel_size)
    ):
        raise ProcessingError(
            "radius and pixel_size must be positive finite numbers",
            code="INVALID_PARAMETER",
        )
    auto_reproject = bool(params.get("auto_reproject", True))
    kernel = enum_index(KERNELS, params.get("kernel", "quartic"), field="kernel")
    output_value = enum_index(
        OUTPUT_VALUES, params.get("output_value", "raw"), field="output_value"
    )
    weight_field = params.get("weight_field")
    extent = normalise_extent(params.get("extent"))
    fill_nodata = bool(params.get("fill_nodata", False))

    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=Path(input_ref).parent if not turbo.is_mem_uri(input_ref) else None,
        default_stem=layer_stem(input_ref, "kde") if not turbo.is_mem_uri(input_ref) else "kde",
        default_suffix=RASTER_OUTPUT_SUFFIX,
        kind="raster",
    )

    zone_width = int(params.get("zone_width", 3))
    easting_convention = str(params.get("easting_convention", "zone"))
    if turbo.turbo_enabled() and turbo.has_vector_turbo() and turbo.has_scipy() and (
        turbo.is_mem_uri(input_ref) or Path(input_ref).suffix.lower() != ".shp"
    ):
        try:
            mem_in = turbo.load_mem_vector(input_ref)
            gdf = mem_in.gdf
            if gdf.crs is not None and gdf.crs.isValid() if hasattr(gdf.crs, "isValid") else gdf.crs is not None:
                is_geo = bool(gdf.crs.is_geographic)
                bbox_ll = mem_in.bbox
                plan = geographic_guard_plan(
                    is_geo,
                    bbox_ll,
                    auto_reproject=auto_reproject,
                    zone_width=zone_width,
                    easting_convention=easting_convention,
                )
                orig_crs = turbo._crs_meta_from_gdf(gdf, mem_in.authid)
                guard = {
                    "action": "kde",
                    "was_geographic": plan.get("was_geographic"),
                    "auto_reprojected": False,
                    "original_crs": orig_crs,
                    "recommendation": plan.get("recommended"),
                }
                if plan["action"] == "error":
                    raise ProcessingError(
                        plan["message"],
                        code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
                        details={
                            **guard,
                            "recommended_authid": (plan.get("recommended") or {}).get("authid"),
                            "suggestion": "Use reproject_layer with target_crs='auto_cgcs2000' or set auto_reproject=True.",
                        },
                    )
                kde_in_ref: str | Path = input_ref
                temp_mem_uri: str | None = None
                if plan["action"] == "reproject":
                    target_auth = plan["recommended"]["authid"]
                    proj_gdf = gdf.to_crs(target_auth)
                    temp_mem_uri = f"{turbo.MEM_PREFIX}kde_guard_{id(proj_gdf)}"
                    turbo.STORE.put_mem(
                        temp_mem_uri,
                        turbo.MemVector(gdf=proj_gdf, authid=target_auth, geometry_type=mem_in.geometry_type),
                    )
                    kde_in_ref = temp_mem_uri
                    guard["auto_reprojected"] = True
                    guard["applied_crs"] = turbo._crs_meta_from_gdf(proj_gdf, target_auth)
                    avail_fields = set(proj_gdf.columns)
                else:
                    guard["applied_crs"] = orig_crs
                    avail_fields = set(gdf.columns)
                if weight_field and str(weight_field) not in avail_fields:
                    if temp_mem_uri:
                        turbo.STORE.delete_mem(temp_mem_uri)
                    raise ProcessingError(
                        f"weight_field '{weight_field}' is not present in the layer",
                        code="INVALID_FIELD",
                        details={
                            "field": str(weight_field),
                            "available": sorted(avail_fields),
                        },
                    )
                try:
                    fast = turbo.fast_kernel_density(
                        kde_in_ref,
                        output,
                        radius=radius,
                        pixel_size=pixel_size,
                        kernel_index=kernel,
                        output_value_index=output_value,
                        weight_field=str(weight_field) if weight_field else None,
                        extent=extent,
                        fill_nodata=fill_nodata,
                    )
                finally:
                    if temp_mem_uri:
                        turbo.STORE.delete_mem(temp_mem_uri)
                if fast is not None:
                    return {
                        **fast,
                        "source_path": str(input_ref),
                        "weight_field": weight_field,
                        "kernel": params.get("kernel", "quartic"),
                        "output_value": params.get("output_value", "raw"),
                        "distance_unit": (fast.get("crs") or {}).get("map_units"),
                        "crs_guard": guard,
                    }
        except ProcessingError:
            raise
        except Exception:
            pass

    with _temporary_workdir() as workdir:
        disk_in = turbo.materialize_to_disk(input_ref, workdir, "kde_in", kind="vector")
        disk_out = workdir / "kde_out.tif" if turbo.is_mem_uri(output) else Path(output)
        working, guard, _temp = _guard_projected(
            disk_in,
            action="kde",
            auto_reproject=auto_reproject,
            workdir=workdir,
            zone_width=zone_width,
            easting_convention=easting_convention,
        )
        if weight_field:
            layer = _open_vector(working)
            try:
                field_names = {field.name() for field in layer.fields()}
            finally:
                del layer
            if str(weight_field) not in field_names:
                raise ProcessingError(
                    f"weight_field '{weight_field}' is not present in the layer",
                    code="INVALID_FIELD",
                    details={
                        "field": str(weight_field),
                        "available": sorted(field_names),
                    },
                )
        algorithm_params: dict[str, Any] = {
            "INPUT": working,
            "RADIUS": radius,
            "PIXEL_SIZE": pixel_size,
            "KERNEL": kernel,
            "OUTPUT_VALUE": output_value,
            "OUTPUT": str(disk_out),
        }
        if weight_field:
            algorithm_params["WEIGHT_FIELD"] = str(weight_field)
        run = run_algorithm("qgis:heatmapkerneldensityestimation", algorithm_params)

        _ensure_created(disk_out, "qgis:heatmapkerneldensityestimation")
        if turbo.is_mem_uri(output):
            info = turbo.write_raster_mem_or_disk(turbo.load_mem_raster(disk_out, cache_file=False), output)
        else:
            info = _raster_info(disk_out)
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "radius": radius,
        "pixel_size": pixel_size,
        "weight_field": weight_field,
        "kernel": params.get("kernel", "quartic"),
        "output_value": params.get("output_value", "raw"),
        "distance_unit": (info.get("crs") or {}).get("map_units"),
        "crs_guard": guard,
        "algorithm": run.meta(),
    }


def zonal_statistics(params: Mapping[str, Any]) -> dict[str, Any]:
    polygon_ref, poly_kind = _resolve_input_ref(
        params.get("polygon_path", params.get("input_path")), "polygon_path"
    )
    raster_ref, ras_kind = _resolve_input_ref(params.get("raster_path"), "raster_path")
    if poly_kind != "vector":
        raise ProcessingError(
            "polygon_path must be a vector layer", code="WRONG_LAYER_TYPE"
        )
    if ras_kind != "raster":
        raise ProcessingError(
            "raster_path must be a raster layer", code="WRONG_LAYER_TYPE"
        )
    try:
        band = int(params.get("band", 1))
    except (TypeError, ValueError) as exc:
        raise ProcessingError(
            "band must be an integer", code="INVALID_PARAMETER"
        ) from exc
    if band < 1:
        raise ProcessingError("band must be >= 1", code="INVALID_PARAMETER")
    requested_statistics = params.get("statistics")
    stats = statistics_indices(requested_statistics)
    labels = statistics_labels(requested_statistics)
    prefix = str(params.get("column_prefix", "z_"))

    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[polygon_ref, raster_ref],
        default_dir=Path(polygon_ref).parent if not turbo.is_mem_uri(polygon_ref) else None,
        default_stem=layer_stem(polygon_ref, "zonal") if not turbo.is_mem_uri(polygon_ref) else "zonal",
        default_suffix=VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if turbo.is_mem_uri(raster_ref):
        band_count = 1
    else:
        raster_layer = _open_raster(raster_ref)
        try:
            band_count = int(raster_layer.bandCount())
        finally:
            del raster_layer
    if band > band_count:
        raise ProcessingError(
            f"band {band} does not exist (raster has {band_count} band(s))",
            code="INVALID_BAND",
            details={"band": band, "band_count": band_count, "raster_path": str(raster_ref)},
        )

    if band == 1 and (turbo.is_mem_uri(polygon_ref) or Path(polygon_ref).suffix.lower() != ".shp"):
        fast = turbo.fast_zonal_statistics(
            polygon_ref, raster_ref, output, statistics=labels, prefix=prefix
        )
        if fast is not None:
            return fast

    with _temporary_workdir() as workdir:
        disk_poly = turbo.materialize_to_disk(polygon_ref, workdir, "zonal_poly", kind="vector")
        disk_ras = turbo.materialize_to_disk(raster_ref, workdir, "zonal_ras", kind="raster")
        disk_out = workdir / "zonal_out.gpkg" if turbo.is_mem_uri(output) else Path(output)
        polygon_crs = _crs_from_path(disk_poly)
        aligned_raster, alignment, _temp = _align_raster(
            disk_ras, polygon_crs, workdir=workdir, label="zonal_raster"
        )
        run = run_algorithm(
            "native:zonalstatisticsfb",
            {
                "INPUT": str(disk_poly),
                "INPUT_RASTER": aligned_raster,
                "RASTER_BAND": band,
                "COLUMN_PREFIX": prefix,
                "STATISTICS": stats,
                "OUTPUT": str(disk_out),
            },
        )
        _ensure_created(disk_out, "native:zonalstatisticsfb")
        if turbo.is_mem_uri(output):
            info = turbo.write_vector_mem_or_disk(turbo.load_mem_vector(disk_out, cache_file=False), output)
        else:
            info = _vector_info(disk_out)
    available = set(info.get("fields") or [])
    columns = [f"{prefix}{label}" for label in labels]
    return {
        **info,
        "output_path": str(output),
        "polygon_path": str(polygon_ref),
        "raster_path": str(raster_ref),
        "band": band,
        "statistics": labels,
        "column_prefix": prefix,
        "statistics_columns": [c for c in columns if c in available] or columns,
        "raster_alignment": alignment,
        "crs": info.get("crs"),
        "algorithm": run.meta(),
    }


def _resolve_raster_layers(raw_layers: Any) -> list[tuple[str, str | Path]]:
    if isinstance(raw_layers, Mapping):
        resolved: list[tuple[str, str | Path]] = []
        for key, value in raw_layers.items():
            ref, kind = _resolve_input_ref(value, f"layers[{key}]")
            if kind != "raster":
                raise ProcessingError(
                    f"layers[{key}] is not a raster",
                    code="WRONG_LAYER_TYPE",
                    details={"path": str(ref)},
                )
            resolved.append((str(key), ref))
        return resolved
    if isinstance(raw_layers, (list, tuple)) and raw_layers:
        resolved_list: list[tuple[str, str | Path]] = []
        for value in raw_layers:
            ref, kind = _resolve_input_ref(value, "layers")
            if kind != "raster":
                raise ProcessingError(
                    f"layers entry is not a raster: {ref}",
                    code="WRONG_LAYER_TYPE",
                    details={"path": str(ref)},
                )
            name = str(value).rsplit("/", 1)[-1] if turbo.is_mem_uri(value) else Path(str(value)).stem
            resolved_list.append((name, ref))
        return resolved_list
    raise ProcessingError(
        "layers must be a non-empty list of raster paths or a name->path mapping",
        code="MISSING_PARAMETER",
    )


def normalize_raster_expression(expression: str) -> str:
    """Rewrite common math functions into QGIS raster calculator operators.

    QGIS 3.44 ``native:rastercalc`` and ``qgis:rastercalculator`` reject
    ``exp(x)`` with a parse error even though ``ln(x)`` and ``^`` work
    natively.  Convert balanced ``exp(...)`` calls to Euler's power syntax.
    """

    result = str(expression)
    lower = result.lower()
    idx = 0
    while True:
        pos = lower.find("exp(", idx)
        if pos < 0:
            break
        if pos > 0 and (lower[pos - 1].isalnum() or lower[pos - 1] in "_@"):
            idx = pos + 4
            continue
        depth = 1
        cursor = pos + 4
        while cursor < len(result) and depth > 0:
            ch = result[cursor]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            cursor += 1
        if depth != 0:
            break
        inner = result[pos + 4 : cursor - 1]
        replacement = f"(2.718281828459045 ^ ({inner}))"
        result = result[:pos] + replacement + result[cursor:]
        lower = result.lower()
        idx = pos + len(replacement)
    return result


def quote_expression_for_native(expression: str, aliases: Iterable[str]) -> str:
    # QGIS 3.44 native:rastercalc requires "layer@1"; the Python calculator
    # accepts layer@1. Quote bare tokens so both planners see valid syntax.
    result = expression
    for alias in sorted({str(a) for a in aliases if a}, key=len, reverse=True):
        index = 0
        while True:
            token = f"{alias}@"
            position = result.find(token, index)
            if position < 0:
                break
            digits_start = position + len(token)
            digits_end = digits_start
            while digits_end < len(result) and result[digits_end].isdigit():
                digits_end += 1
            if digits_end == digits_start:
                index = position + len(token)
                continue
            if position > 0 and result[position - 1] == chr(34):
                index = digits_end
                continue
            result = (
                result[:position]
                + chr(34)
                + result[position:digits_end]
                + chr(34)
                + result[digits_end:]
            )
            index = digits_end + 2
    return result


def _extent_argument(value: Sequence[float] | None):
    if value is None:
        return None
    from qgis.core import QgsRectangle

    return QgsRectangle(value[0], value[1], value[2], value[3])


def raster_calculator(params: Mapping[str, Any]) -> dict[str, Any]:
    ordered = _resolve_raster_layers(params.get("layers"))
    expression = params.get("expression")
    if not expression or not str(expression).strip():
        raise ProcessingError("expression is required", code="MISSING_PARAMETER")
    raw_expression = str(expression)
    expression = normalize_raster_expression(raw_expression)

    first_ref = ordered[0][1]
    output = _prepare_output_ref(
        params.get("output_path"),
        input_paths=[path for _, path in ordered],
        default_dir=Path(first_ref).parent if not turbo.is_mem_uri(first_ref) else None,
        default_stem="raster_calculator",
        default_suffix=RASTER_OUTPUT_SUFFIX,
        kind="raster",
    )
    extent = normalise_extent(params.get("extent"))
    cell_size_value = params.get("cell_size")
    if cell_size_value is not None and str(cell_size_value).strip() != "":
        cell_size: float | None = float(cell_size_value)
        if cell_size <= 0 or not math.isfinite(cell_size):
            raise ProcessingError(
                "cell_size must be a positive finite number", code="INVALID_PARAMETER"
            )
    else:
        cell_size = None
    crs_authid = None
    if params.get("crs"):
        crs_authid = _target_crs(str(params.get("crs"))).authid() or str(
            params.get("crs")
        )

    fast = turbo.fast_raster_calculator(
        ordered,
        raw_expression,
        output,
        extent=extent,
        cell_size=cell_size,
        crs_authid=crs_authid,
    )
    if fast is not None:
        return fast

    from qgis.core import QgsProject, QgsRasterLayer

    with _temporary_workdir() as workdir:
        disk_ordered = [
            (alias, turbo.materialize_to_disk(ref, workdir, f"rc_{idx}", kind="raster"))
            for idx, (alias, ref) in enumerate(ordered)
        ]
        disk_out = workdir / "rc_out.tif" if turbo.is_mem_uri(output) else Path(output)
        with turbo.QT_SINGLETON_LOCK:
            project = QgsProject.instance()
            added: list[str] = []
            layer_objects = []
            try:
                for alias, path in disk_ordered:
                    layer = QgsRasterLayer(str(path), alias, "gdal")
                    if not layer.isValid():
                        raise ProcessingError(
                            f"Could not load raster layer: {path}",
                            code="LAYER_LOAD_ERROR",
                            details={"path": str(path)},
                        )
                    project.addMapLayer(layer)
                    added.append(layer.id())
                    layer_objects.append(layer)

                extent_value = _extent_argument(extent)
                native_expression = quote_expression_for_native(
                    expression, [alias for alias, _ in disk_ordered]
                )
                algorithm_id = "native:rastercalc"
                algorithm_params: dict[str, Any] = {
                    "LAYERS": layer_objects,
                    "EXPRESSION": native_expression,
                    "OUTPUT": str(disk_out),
                }
                if extent_value is not None:
                    algorithm_params["EXTENT"] = extent_value
                if cell_size is not None:
                    algorithm_params["CELL_SIZE"] = cell_size
                if crs_authid:
                    algorithm_params["CRS"] = crs_authid
                try:
                    run = run_algorithm(algorithm_id, algorithm_params)
                except ProcessingError:
                    fallback_size = cell_size
                    if fallback_size is None:
                        try:
                            fallback_size = float(layer_objects[0].rasterUnitsPerPixelX())
                        except Exception:
                            fallback_size = 1.0
                    fallback_expression = expression
                    for alias, path in disk_ordered:
                        stem = Path(path).stem
                        if alias != stem:
                            fallback_expression = fallback_expression.replace(
                                f"{alias}@", f"{stem}@"
                            )
                    _remove_dataset(disk_out)
                    algorithm_id = "qgis:rastercalculator"
                    fallback_params: dict[str, Any] = {
                        "LAYERS": layer_objects,
                        "EXPRESSION": fallback_expression,
                        "CELLSIZE": fallback_size,
                        "OUTPUT": str(disk_out),
                    }
                    if extent_value is not None:
                        fallback_params["EXTENT"] = extent_value
                    if crs_authid:
                        fallback_params["CRS"] = crs_authid
                    run = run_algorithm(algorithm_id, fallback_params)
            finally:
                for layer_id in added:
                    try:
                        project.removeMapLayer(layer_id)
                    except Exception:
                        pass
                for layer in layer_objects:
                    del layer

        _ensure_created(disk_out, algorithm_id)
        if turbo.is_mem_uri(output):
            info = turbo.write_raster_mem_or_disk(turbo.load_mem_raster(disk_out, cache_file=False), output)
        else:
            info = _raster_info(disk_out)
    return {
        **info,
        "output_path": str(output),
        "expression": expression,
        "input_layers": [{"name": alias, "path": str(path)} for alias, path in ordered],
        "cell_size": cell_size,
        "extent": extent,
        "crs": info.get("crs"),
        "algorithm": run.meta(),
        "algorithm_used": algorithm_id,
    }


# ---------------------------------------------------------------------------
# Generic Processing discovery / execution
# ---------------------------------------------------------------------------


def _parameter_schema(parameter) -> dict[str, Any]:
    from qgis.core import QgsProcessingParameterDefinition

    flags = int(parameter.flags())
    schema: dict[str, Any] = {
        "name": parameter.name(),
        "description": parameter.description(),
        "type": parameter.type(),
        "optional": bool(flags & int(QgsProcessingParameterDefinition.FlagOptional)),
        "advanced": bool(flags & int(QgsProcessingParameterDefinition.FlagAdvanced)),
        "hidden": bool(flags & int(QgsProcessingParameterDefinition.FlagHidden)),
        "destination": bool(parameter.isDestination()),
        "default": _json_safe(parameter.defaultValue()),
    }
    try:
        options = parameter.options() if hasattr(parameter, "options") else None
    except Exception:
        options = None
    if options:
        schema["options"] = _json_safe(options)
    for attr in ("minimum", "maximum"):
        getter = getattr(parameter, attr, None)
        if callable(getter):
            try:
                schema[attr] = _json_safe(getter())
            except Exception:
                pass
    return schema


def _algorithm_summary(algorithm, *, include_parameters: bool) -> dict[str, Any]:
    provider = algorithm.provider()
    summary: dict[str, Any] = {
        "id": algorithm.id(),
        "display_name": algorithm.displayName(),
        "provider": provider.id() if provider is not None else None,
        "provider_name": provider.name() if provider is not None else None,
        "short_description": algorithm.shortDescription() or "",
        "group": algorithm.group() or "",
    }
    if include_parameters:
        summary["parameters"] = [
            _parameter_schema(parameter)
            for parameter in algorithm.parameterDefinitions()
        ]
        summary["outputs"] = [
            {
                "name": output.name(),
                "description": output.description(),
                "type": output.type(),
            }
            for output in algorithm.outputDefinitions()
        ]
    return summary


def _match_score(algorithm, keyword: str) -> int:
    if not keyword:
        return 1
    terms = [term for term in keyword.lower().split() if term]
    if not terms:
        return 1
    text = " ".join(
        [
            algorithm.id(),
            algorithm.displayName(),
            algorithm.shortDescription() or "",
            algorithm.group() or "",
        ]
    ).lower()
    if not all(term in text for term in terms):
        return 0
    score = 1
    keyword_lower = keyword.lower().strip()
    lower_id = algorithm.id().lower()
    lower_name = algorithm.displayName().lower()
    if lower_id == keyword_lower:
        score += 100
    elif lower_id.startswith(keyword_lower):
        score += 40
    if lower_name == keyword_lower:
        score += 80
    elif lower_name.startswith(keyword_lower):
        score += 30
    if keyword_lower in lower_id:
        score += 10
    if keyword_lower in lower_name:
        score += 8
    return score


def search_qgis_algorithms(params: Mapping[str, Any]) -> dict[str, Any]:
    from gismap_mcp.qgis_worker import workflow
    from qgis.core import QgsApplication

    registry = QgsApplication.processingRegistry()
    if registry is None:
        raise ProcessingError(
            "QGIS Processing registry is unavailable", code="PROCESSING_UNAVAILABLE"
        )

    algorithm_id = params.get("algorithm_id")
    include_parameters = bool(params.get("include_parameters", False))
    try:
        limit = int(params.get("limit", 20))
    except (TypeError, ValueError) as exc:
        raise ProcessingError("limit must be an integer", code="INVALID_PARAMETER") from exc
    limit = max(1, min(limit, 200))

    synthetic = workflow.synthetic_algorithm_summaries(include_parameters=include_parameters)
    synthetic_by_id = {entry["id"]: entry for entry in synthetic}

    if algorithm_id:
        aid = str(algorithm_id)
        if aid in synthetic_by_id:
            return {
                "query": {"algorithm_id": aid},
                "total_matched": 1,
                "count": 1,
                "algorithms": [synthetic_by_id[aid]],
            }
        algorithm = registry.algorithmById(aid)
        if algorithm is None:
            raise ProcessingError(
                f"Unknown QGIS algorithm: {algorithm_id}",
                code="ALGORITHM_NOT_FOUND",
                details={"algorithm_id": aid},
            )
        return {
            "query": {"algorithm_id": aid},
            "total_matched": 1,
            "count": 1,
            "algorithms": [_algorithm_summary(algorithm, include_parameters=True)],
        }

    keyword = str(params.get("keyword") or "").strip()
    provider_filter = str(params.get("provider") or "").strip().lower()
    matches: list[tuple[int, dict[str, Any] | None, Any | None, str]] = []

    if not provider_filter or provider_filter in {"gismap", "gismap turbo"}:
        terms = [t for t in keyword.lower().split() if t]
        for entry in synthetic:
            hay = " ".join([entry["id"], entry["display_name"], entry["short_description"], entry["group"]]).lower()
            if not terms or all(t in hay for t in terms):
                score = 200 if keyword and keyword.lower() in entry["id"] else 5
                matches.append((score, entry, None, entry["id"]))

    for algorithm in registry.algorithms():
        provider = algorithm.provider()
        provider_id = provider.id().lower() if provider is not None else ""
        provider_name = provider.name().lower() if provider is not None else ""
        if provider_filter and provider_filter not in {provider_id, provider_name}:
            continue
        score = _match_score(algorithm, keyword)
        if score:
            matches.append((score, None, algorithm, algorithm.id()))

    matches.sort(key=lambda item: (-item[0], item[3]))
    selected = matches[:limit]
    return {
        "query": {
            "keyword": keyword,
            "provider": provider_filter or None,
            "limit": limit,
        },
        "total_matched": len(matches),
        "count": len(selected),
        "algorithms": [
            premade if premade is not None else _algorithm_summary(algo, include_parameters=include_parameters)
            for _, premade, algo, _ in selected
        ],
    }


def _destination_suffix(parameter) -> str:
    type_name = parameter.type().lower()
    if "rasterdestination" in type_name:
        return RASTER_OUTPUT_SUFFIX
    if "folderdestination" in type_name:
        return ""
    getter = getattr(parameter, "defaultFileExtension", None)
    if callable(getter):
        try:
            extension = str(getter()).strip()
            if extension:
                return extension if extension.startswith(".") else f".{extension}"
        except Exception:
            pass
    return VECTOR_OUTPUT_SUFFIX


def _iter_input_strings(parameters: Mapping[str, Any]) -> list[str]:
    found: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, str):
            if value.startswith("memory:") or "|" in value:
                return
            try:
                if Path(value).exists():
                    found.append(str(Path(value).resolve()))
            except OSError:
                return
        elif isinstance(value, Mapping):
            for item in value.values():
                visit(item)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                visit(item)

    for value in parameters.values():
        visit(value)
    seen: set[str] = set()
    unique = []
    for item in found:
        key = normalised_path(item)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _guard_generic_distance_algorithm(
    algorithm_id: str, parameters: Mapping[str, Any]
) -> None:
    if algorithm_id not in {
        "native:buffer",
        "qgis:heatmapkerneldensityestimation",
        "native:multiringconstantbuffer",
    }:
        return
    source = parameters.get("INPUT")
    if not isinstance(source, str) or not source or source.startswith("memory:"):
        return
    try:
        kind = classify_extension(Path(source))
    except Exception:
        return
    if kind != "vector":
        return
    layer = _open_vector(source)
    try:
        crs = layer.crs()
        if crs is None or not crs.isValid() or not crs.isGeographic():
            return
        bbox = _extent_in_lonlat(layer)
    finally:
        del layer
    plan = geographic_guard_plan(True, bbox, auto_reproject=False)
    if plan["action"] == "error":
        raise ProcessingError(
            plan["message"],
            code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
            details={
                "algorithm_id": algorithm_id,
                "input_path": source,
                "recommendation": plan.get("recommended"),
            },
        )


def _summarize_output_value(value: Any) -> Any:
    if isinstance(value, (str, os.PathLike)):
        text = str(value)
        if text.startswith("memory:"):
            return {"path": text, "memory_layer": True}
        path = Path(text)
        if path.exists() and path.is_file():
            try:
                kind = classify_extension(path)
                return _vector_info(path) if kind == "vector" else _raster_info(path)
            except Exception:
                return {"path": text, "exists": True}
        return {"path": text, "exists": path.exists()}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple, set)):
        return [_summarize_output_value(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _summarize_output_value(item) for key, item in value.items()}
    source = getattr(value, "source", None)
    if callable(source):
        try:
            return {"layer": str(source())}
        except Exception:
            return {"layer": str(value)}
    return _json_safe(value)


def _parse_qgis_extent_string(raw: Any) -> list[float] | None:
    """Parse QGIS Processing ``xmin,xmax,ymin,ymax [CRS]`` string into ``[xmin, ymin, xmax, ymax]``."""

    if not isinstance(raw, str):
        return None
    head = raw.split("[", 1)[0].strip()
    parts = [p.strip() for p in head.split(",") if p.strip()]
    if len(parts) != 4:
        return None
    try:
        xmin, xmax, ymin, ymax = (float(p) for p in parts)
    except ValueError:
        return None
    if xmin < xmax and ymin < ymax:
        return [xmin, ymin, xmax, ymax]
    return None


def _numeric_parameter(
    parameters: Mapping[str, Any], *names: str, default: float
) -> float:
    """Return the first present numeric parameter value, falling back cleanly."""

    for name in names:
        value = parameters.get(name)
        if value is None or value == "":
            continue
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ProcessingError(
                f"{name} must be a number",
                code="INVALID_PARAMETER",
                details={"parameter": name, "value": value},
            ) from exc
    return default


def _try_fast_qgis_algorithm(
    algorithm_id: str,
    parameters: Mapping[str, Any],
    assigned_output: str | None,
    algorithm_display_name: str,
    provider_id: str | None,
) -> dict[str, Any] | None:
    if not turbo.turbo_enabled():
        return None
    out_val = parameters.get("OUTPUT")
    if not isinstance(out_val, str) or not out_val:
        return None

    fast_res: dict[str, Any] | None = None
    aid = algorithm_id.lower()
    if aid == "gdal:proximity":
        if (
            int(parameters.get("BAND", 1)) == 1
            and int(parameters.get("UNITS", 0)) in (0, 1)
            and int(parameters.get("DATA_TYPE", 5)) in (5, 6)
        ):
            fast_res = turbo.fast_proximity(
                parameters.get("INPUT", ""),
                out_val,
                values=str(parameters.get("VALUES", "1")),
                units=int(parameters.get("UNITS", 0)),
                max_distance=float(parameters.get("MAX_DISTANCE", 0.0) or 0.0),
            )
    elif aid == "native:fillnodata":
        if int(parameters.get("BAND", 1)) == 1 and parameters.get("FILL_VALUE") is not None:
            fast_res = turbo.fast_fillnodata(
                parameters.get("INPUT", ""),
                out_val,
                fill_value=float(parameters.get("FILL_VALUE", 0.0)),
            )
    elif aid == "native:countpointsinpolygon":
        if not parameters.get("WEIGHT") and not parameters.get("CLASSFIELD"):
            fast_res = turbo.fast_count_points_in_polygon(
                parameters.get("POLYGONS", ""),
                parameters.get("POINTS", ""),
                out_val,
                field_name=str(parameters.get("FIELD", "NUMPOINTS") or "NUMPOINTS"),
            )
    elif aid == "gdal:rasterize":
        ext = _parse_qgis_extent_string(parameters.get("EXTENT"))
        burn = parameters.get("BURN")
        if (
            ext is not None
            and burn is not None
            and not parameters.get("FIELD")
            and int(parameters.get("UNITS", 0)) == 1
            and parameters.get("WIDTH")
            and parameters.get("WIDTH") == parameters.get("HEIGHT")
        ):
            fast_res = turbo.fast_rasterize_vector(
                parameters.get("INPUT", ""),
                out_val,
                extent=ext,
                pixel_size=float(parameters["WIDTH"]),
                burn=float(burn),
                init=float(parameters.get("INIT", 0.0) or 0.0),
                nodata=float(parameters.get("NODATA", 255.0) if parameters.get("NODATA") is not None else 255.0),
                data_type=int(parameters.get("DATA_TYPE", 0)),
            )
    elif aid == "gdal:cliprasterbymasklayer":
        if not bool(parameters.get("CROP_TO_CUTLINE", False)):
            nd = parameters.get("NODATA")
            fast_res = turbo.fast_clip_raster(
                parameters.get("INPUT", ""),
                parameters.get("MASK", ""),
                out_val,
                nodata=float(nd) if nd is not None else turbo.DEFAULT_RASTER_NODATA,
                crop_to_cutline=False,
            )
    elif aid == "gdal:warpreproject":
        ext = _parse_qgis_extent_string(parameters.get("TARGET_EXTENT"))
        fast_res = turbo.fast_warp_raster(
            parameters.get("INPUT", ""),
            out_val,
            source_crs=parameters.get("SOURCE_CRS"),
            target_crs=parameters.get("TARGET_CRS"),
            resampling=int(parameters.get("RESAMPLING", 0) or 0),
            nodata=float(parameters["NODATA"]) if parameters.get("NODATA") is not None else None,
            target_resolution=float(parameters["TARGET_RESOLUTION"]) if parameters.get("TARGET_RESOLUTION") is not None else None,
            target_extent=ext,
            data_type=int(parameters.get("DATA_TYPE", 0) or 0),
        )
    elif aid == "native:slope":
        fast_res = turbo.fast_slope(
            parameters.get("INPUT", ""),
            out_val,
            z_factor=float(parameters.get("Z_FACTOR", 1.0) or 1.0),
        )
    elif aid in {"gdal:hillshade", "native:hillshade"}:
        # gdal:hillshade exposes ALTITUDE/SCALE; native:hillshade calls the
        # same knob V_ANGLE, has no scale parameter and its own defaults.
        if aid == "native:hillshade":
            default_azimuth, default_altitude = 300.0, 40.0
        else:
            default_azimuth, default_altitude = 315.0, 45.0
        fast_res = turbo.fast_hillshade(
            parameters.get("INPUT", ""),
            azimuth=_numeric_parameter(
                parameters, "AZIMUTH", default=default_azimuth
            ),
            altitude=_numeric_parameter(
                parameters, "ALTITUDE", "V_ANGLE", default=default_altitude
            ),
            z_factor=_numeric_parameter(parameters, "Z_FACTOR", default=1.0),
            scale=_numeric_parameter(parameters, "SCALE", default=1.0),
            multidirectional=bool(parameters.get("MULTIDIRECTIONAL", False)),
            output_path=out_val,
        )

    if fast_res is None:
        return None
    out_summary = fast_res.get("outputs", {}).get("OUTPUT") or fast_res
    return {
        "algorithm_id": algorithm_id,
        "display_name": algorithm_display_name,
        "provider": provider_id,
        "outputs": {"OUTPUT": out_summary},
        "output_paths": [str(out_val)],
        "assigned_output_parameter": assigned_output,
        "parameters_used": {key: _json_safe(value) for key, value in parameters.items()},
        "algorithm": fast_res["algorithm"],
        "algorithm_used": fast_res.get("algorithm_used")
        or fast_res.get("algorithm", {}).get("id"),
    }


def run_qgis_algorithm(params: Mapping[str, Any]) -> dict[str, Any]:
    algorithm_id = str(params.get("algorithm_id") or "").strip()
    if not algorithm_id:
        raise ProcessingError("algorithm_id is required", code="MISSING_PARAMETER")
    raw_parameters = params.get("parameters") or {}
    if not isinstance(raw_parameters, Mapping):
        raise ProcessingError("parameters must be a JSON object", code="INVALID_PARAMETER")

    if algorithm_id == "gismap:workflow":
        from gismap_mcp.qgis_worker import workflow

        return workflow.run_workflow(raw_parameters)
    if algorithm_id == "gismap:batch":
        from gismap_mcp.qgis_worker import workflow

        return workflow.run_batch(raw_parameters)

    parameters = {str(key): value for key, value in raw_parameters.items()}

    from qgis.core import QgsApplication

    registry = QgsApplication.processingRegistry()
    algorithm = registry.algorithmById(algorithm_id) if registry is not None else None
    if algorithm is None:
        raise ProcessingError(
            f"Unknown QGIS algorithm: {algorithm_id}",
            code="ALGORITHM_NOT_FOUND",
            details={"algorithm_id": algorithm_id},
        )

    _guard_generic_distance_algorithm(algorithm_id, parameters)

    definitions = {
        parameter.name(): parameter
        for parameter in algorithm.parameterDefinitions()
    }
    destination_params = [
        parameter for parameter in definitions.values() if parameter.isDestination()
    ]
    destination_names = {parameter.name() for parameter in destination_params}
    # Only *source* parameters count as protected inputs.  An existing file
    # passed to an output parameter is a previous result that may be replaced.
    input_paths = _iter_input_strings(
        {key: value for key, value in parameters.items() if key not in destination_names}
    )
    requested_output = params.get("output_path")
    assigned_output: str | None = None

    if requested_output:
        from qgis.core import QgsProcessingParameterDefinition

        empty_destinations = [
            parameter
            for parameter in destination_params
            if parameter.name() not in parameters
            or parameters.get(parameter.name()) in (None, "")
        ]
        required_empty = [
            parameter
            for parameter in empty_destinations
            if not (
                int(parameter.flags())
                & int(QgsProcessingParameterDefinition.FlagOptional)
            )
        ]
        if len(required_empty) == 1:
            parameters[required_empty[0].name()] = str(requested_output)
            assigned_output = required_empty[0].name()
        elif len(empty_destinations) == 1:
            parameters[empty_destinations[0].name()] = str(requested_output)
            assigned_output = empty_destinations[0].name()
        elif len(destination_params) == 1:
            current = parameters.get(destination_params[0].name())
            if current in (None, ""):
                parameters[destination_params[0].name()] = str(requested_output)
                assigned_output = destination_params[0].name()
            elif normalised_path(str(current)) != normalised_path(str(requested_output)):
                raise ProcessingError(
                    "output_path conflicts with the algorithm's output parameter",
                    code="OUTPUT_PATH_CONFLICT",
                    details={
                        "output_parameter": destination_params[0].name(),
                        "parameter_value": str(current),
                        "output_path": str(requested_output),
                    },
                )
        else:
            raise ProcessingError(
                "This algorithm has multiple output parameters; set them inside "
                "parameters instead of using output_path.",
                code="OUTPUT_PATH_AMBIGUOUS",
                details={"outputs": [p.name() for p in destination_params]},
            )

    prepared_outputs: list[str] = []
    mem_outputs: dict[str, tuple[str, str]] = {}
    for parameter in destination_params:
        name = parameter.name()
        value = parameters.get(name)
        if value in (None, "", "TEMPORARY_OUTPUT"):
            continue
        if not isinstance(value, str):
            raise ProcessingError(
                f"Output parameter {name} must be a filesystem path",
                code="INVALID_PARAMETER",
            )
        text = str(value)
        if turbo.is_mem_uri(text):
            assert_output_not_input(text, input_paths)
            turbo.STORE.invalidate_path(text)
            suffix = _destination_suffix(parameter)
            kind = output_kind_for_suffix(suffix) or "vector"
            mem_outputs[name] = (text, kind)
            prepared_outputs.append(text)
            continue
        if text.startswith("memory:") or "|" in text:
            continue
        suffix = _destination_suffix(parameter)
        kind = output_kind_for_suffix(Path(text).suffix) or output_kind_for_suffix(suffix)
        if kind is None:
            assert_output_not_input(text, input_paths)
            prepared = Path(text).expanduser().resolve()
            prepared.parent.mkdir(parents=True, exist_ok=True)
            parameters[name] = str(prepared)
            prepared_outputs.append(str(prepared))
            continue
        prepared = prepare_output_path(
            text,
            input_paths=input_paths,
            default_suffix=suffix or VECTOR_OUTPUT_SUFFIX,
            kind=kind,
        )
        parameters[name] = str(prepared)
        prepared_outputs.append(str(prepared))

    provider = algorithm.provider()
    provider_id = provider.id() if provider is not None else None
    fast = _try_fast_qgis_algorithm(
        algorithm_id, parameters, assigned_output, algorithm.displayName(), provider_id
    )
    if fast is not None:
        return fast

    with _temporary_workdir() as workdir:
        qgis_params = dict(parameters)
        for key, val in list(qgis_params.items()):
            if key not in destination_names and isinstance(val, str) and turbo.is_mem_uri(val):
                obj = turbo.STORE.get_mem(val)
                if obj is None:
                    raise ProcessingError(f"Virtual layer not found: {val}", code="LAYER_NOT_FOUND")
                k = "raster" if isinstance(obj, turbo.MemRaster) else "vector"
                qgis_params[key] = str(turbo.materialize_to_disk(val, workdir, f"arg_{key}", kind=k))
        temp_out_map: dict[str, tuple[str, str, Path]] = {}
        for name, (mem_uri, kind) in mem_outputs.items():
            ext = RASTER_OUTPUT_SUFFIX if kind == "raster" else VECTOR_OUTPUT_SUFFIX
            disk_tmp = workdir / f"out_{name}{ext}"
            qgis_params[name] = str(disk_tmp)
            temp_out_map[name] = (mem_uri, kind, disk_tmp)

        run = run_algorithm(algorithm_id, qgis_params)
        for name, (mem_uri, kind, disk_tmp) in temp_out_map.items():
            _ensure_created(disk_tmp, algorithm_id)
            if kind == "raster":
                info = turbo.write_raster_mem_or_disk(turbo.load_mem_raster(disk_tmp, cache_file=False), mem_uri)
            else:
                info = turbo.write_vector_mem_or_disk(turbo.load_mem_vector(disk_tmp, cache_file=False), mem_uri)
            run.result[name] = info
        for path in prepared_outputs:
            if not turbo.is_mem_uri(path):
                _ensure_created(path, algorithm_id)

    return {
        "algorithm_id": algorithm_id,
        "display_name": algorithm.displayName(),
        "provider": provider_id,
        "outputs": {
            name: _summarize_output_value(value) if not isinstance(value, dict) else value
            for name, value in run.result.items()
        },
        "output_paths": prepared_outputs,
        "assigned_output_parameter": assigned_output,
        "parameters_used": {
            key: _json_safe(value) for key, value in parameters.items()
        },
        "algorithm": run.meta(),
    }
