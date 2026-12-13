"""Pure input validation, output naming, CRS planning and algorithm options."""
from __future__ import annotations
import math
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from gismap_mcp.utils.crs import recommend_for_bbox
from . import turbo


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
        raise ProcessingError(
            f"{field} must not be a boolean", code="INVALID_PARAMETER"
        )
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
        raise ProcessingError(
            "At least one predicate is required", code="INVALID_PARAMETER"
        )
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
