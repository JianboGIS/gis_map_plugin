"""FastMCP entry point for GISMap.

Architecture rule: this module never imports PyQGIS and never manipulates the
worker subprocess.  Both tools delegate to ``QGISBackend.execute(action, params)``
so a Phase 2 DesktopBridgeBackend can be swapped in without changing the MCP
tool contract.

stdout is reserved for JSON-RPC.  Logging is explicitly configured to stderr.
"""

from __future__ import annotations

import atexit
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.backends.desktop import create_backend
from gismap_mcp.backends.headless import (
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
)

LOGGER = logging.getLogger("gismap_mcp.server")

SUPPORTED_INSPECT_EXTENSIONS = (
    ".shp",
    ".gpkg",
    ".geojson",
    ".json",
    ".kml",
    ".csv",
    ".gdb",
    ".gml",
    ".fgb",
    ".tab",
    ".sqlite",
    ".db",
    ".tif",
    ".tiff",
    ".img",
    ".vrt",
    ".jp2",
    ".asc",
    ".nc",
)

VECTOR_OUTPUT_EXTENSIONS = (
    ".gpkg",
    ".shp",
    ".geojson",
    ".json",
    ".kml",
    ".gml",
    ".fgb",
    ".sqlite",
)
RASTER_OUTPUT_EXTENSIONS = (".tif", ".tiff", ".img", ".vrt", ".jp2", ".asc", ".nc")
SHAPEFILE_SIDECARS = (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx")


def _canonical_path(raw: str | os.PathLike[str]) -> str:
    """Resolve symlinks/case so overwrite checks compare real filesystem paths."""

    return os.path.normcase(os.path.realpath(os.path.expanduser(os.fspath(raw))))


def _path_variants(raw: str | os.PathLike[str]) -> list[str]:
    path = Path(os.path.expanduser(str(raw)))
    variants = [str(path)]
    if path.suffix.lower() == ".shp":
        variants.extend(str(path.with_suffix(suffix)) for suffix in SHAPEFILE_SIDECARS)
    return variants


def _output_overlaps_input(
    output_path: str, input_paths: list[str]
) -> dict[str, str] | None:
    output_key = _canonical_path(output_path)
    for raw in input_paths:
        if not raw:
            continue
        for candidate in _path_variants(raw):
            if _canonical_path(candidate) == output_key:
                return {
                    "output_path": str(output_path),
                    "input_path": str(raw),
                    "matched_path": candidate,
                }
    return None


def _validate_output_path(
    raw: str | None,
    *,
    input_paths: list[str],
    kind: str,
    default_suffix: str,
) -> str | None:
    """Reject destructive output paths before any worker call is made."""

    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise BackendError("output_path must be a non-empty string", code="INVALID_PATH")
    path = Path(raw).expanduser()
    if path.suffix == "":
        path = path.with_suffix(default_suffix)
    allowed = (
        VECTOR_OUTPUT_EXTENSIONS if kind == "vector" else RASTER_OUTPUT_EXTENSIONS
    )
    if path.suffix.lower() not in allowed:
        raise BackendError(
            f"Unsupported {kind} output extension '{path.suffix}'",
            code="UNSUPPORTED_OUTPUT_FORMAT",
            details={"path": str(path), "supported": list(allowed)},
        )
    conflict = _output_overlaps_input(str(path), input_paths)
    if conflict is not None:
        raise BackendError(
            "output_path must not overwrite an input dataset",
            code="OUTPUT_OVERLAPS_INPUT",
            details=conflict,
        )
    if path.exists() and path.is_dir():
        raise BackendError(
            f"output_path points at a directory: {path}",
            code="INVALID_OUTPUT_PATH",
            details={"path": str(path)},
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackendError(
            f"Could not create output directory {path.parent}: {exc}",
            code="OUTPUT_DIRECTORY_ERROR",
            details={"path": str(path.parent)},
        ) from exc
    return str(path.resolve())


def _require_layer(raw: str, *, field: str = "path") -> str:
    try:
        return _validate_layer_path(raw)
    except BackendError as exc:
        if exc.code in {"LAYER_NOT_FOUND", "INVALID_PATH"}:
            exc.details.setdefault("field", field)
        raise


def _params_dict(
    raw: dict[str, str] | None, *, field: str = "parameters"
) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BackendError(f"{field} must be an object", code="INVALID_PARAMS")
    return {str(key): value for key, value in raw.items()}



class BackendManager:
    """Lazily creates one backend and closes it exactly once."""

    def __init__(self, factory: Callable[[], QGISBackend] | None = None) -> None:
        self._factory = factory or _default_backend
        self._backend: QGISBackend | None = None
        self._lock = threading.Lock()
        self._closed = False

    def get(self) -> QGISBackend:
        with self._lock:
            if self._closed:
                raise BackendError("Server backend is closed", code="BACKEND_CLOSED")
            if self._backend is None:
                self._backend = self._factory()
            return self._backend

    def prewarm(self) -> None:
        """Start warming the backend on a daemon thread without blocking callers."""

        def _warm() -> None:
            try:
                backend = self.get()
                prewarm_fn = getattr(backend, "prewarm", None)
                if callable(prewarm_fn):
                    prewarm_fn()
                else:
                    start_fn = getattr(backend, "start", None)
                    if callable(start_fn):
                        start_fn()
            except Exception:
                LOGGER.debug("Background backend prewarm failed", exc_info=True)

        thread = threading.Thread(target=_warm, name="gismap-prewarm", daemon=True)
        thread.start()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                LOGGER.exception("Error while closing QGIS backend")


def _default_backend() -> QGISBackend:
    """Build the configured backend (``GISMAP_BACKEND``; default ``headless``).

    ``GISMAP_WORKER_TIMEOUT`` / ``GISMAP_WORKER_STARTUP_TIMEOUT`` still tune the
    headless worker, including when ``auto`` mode falls back to it.
    """

    timeout = float(os.environ.get("GISMAP_WORKER_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
    startup_timeout = float(
        os.environ.get("GISMAP_WORKER_STARTUP_TIMEOUT", DEFAULT_STARTUP_TIMEOUT_SECONDS)
    )
    return create_backend(timeout=timeout, startup_timeout=startup_timeout)


def _validate_layer_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise BackendError("path must be a non-empty string", code="INVALID_PATH")
    path = Path(raw).expanduser()
    if not path.exists():
        raise BackendError(
            f"Layer path does not exist: {path}",
            code="LAYER_NOT_FOUND",
            details={"path": str(path)},
        )
    if not path.is_file() and path.suffix.lower() not in {".gdb"}:
        raise BackendError(
            f"Layer path must be a file: {path}",
            code="INVALID_PATH",
            details={"path": str(path)},
        )
    if path.suffix.lower() not in SUPPORTED_INSPECT_EXTENSIONS and not path.is_dir():
        raise BackendError(
            f"Unsupported layer extension '{path.suffix}'",
            code="UNSUPPORTED_LAYER_FORMAT",
            details={
                "path": str(path),
                "supported": list(SUPPORTED_INSPECT_EXTENSIONS),
            },
        )
    return str(path.resolve())


def _is_destination_key(key: str) -> bool:
    """Heuristic used only to avoid treating previous outputs as inputs."""

    upper = key.upper()
    return (
        upper == "OUTPUT"
        or upper.endswith("_OUTPUT")
        or "DESTINATION" in upper
        or upper in {"NON_MATCHING"}
    )


def _walk_existing_paths(value: Any, *, key: str = "") -> list[str]:
    """Collect existing filesystem paths from nested algorithm parameters."""

    found: list[str] = []
    if isinstance(value, str):
        if value and not value.startswith("memory:") and not _is_destination_key(key):
            try:
                if Path(value).expanduser().exists():
                    found.append(str(Path(value).expanduser()))
            except OSError:
                pass
    elif isinstance(value, dict):
        for item_key, item in value.items():
            found.extend(_walk_existing_paths(item, key=str(item_key)))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            found.extend(_walk_existing_paths(item, key=key))
    return found


def _error_payload(exc: BackendError) -> dict[str, Any]:
    return {"ok": False, "error": exc.to_dict()}


def _map_deliverables(action: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    if action in ("create_map_layout", "export_map") and result.get("project_path"):
        export = result.get("export") or result
        return [{
            "project_path": result["project_path"],
            "layout_name": result.get("layout_name"),
            "export_paths": [item["path"] for item in export.get("exports", [])],
        }]
    if action != "run_qgis_algorithm":
        return []
    maps = []
    if result.get("algorithm_id") == "gismap:workflow":
        for step in result["steps"].values():
            maps.extend(_map_deliverables(step["action"], step["result"]))
    elif result.get("algorithm_id") == "gismap:batch":
        for item in result["results"]:
            maps.extend(_map_deliverables(result["action"], item))
    return maps


def create_server(
    *,
    backend_factory: Callable[[], QGISBackend] | None = None,
    name: str = "gismap-mcp",
) -> FastMCP:
    """Build the FastMCP server.

    A custom *backend_factory* is used by unit tests; production callers get the
    lazily started headless PyQGIS backend.
    """

    manager = BackendManager(backend_factory)
    atexit.register(manager.close)

    server = FastMCP(
        name=name,
        instructions=(
            "GISMap runs real QGIS Processing algorithms headlessly. Inspection "
            "tools are read-only; analysis tools always write to a new output "
            "path and never overwrite an input dataset. Distance/area/KDE "
            "operations reject geographic CRS inputs unless auto_reproject=True. "
            "Cartography tools produce .qml styles, .qgz projects, .qpt layout "
            "templates and publication PNG/TIFF/PDF/SVG exports. By default, "
            "include a clickable link to each final editable .qgz project beside "
            "its map exports in the reply. Use map_deliverables for every figure."
        ),
    )

    @server.tool(
        name="check_qgis_environment",
        description=(
            "Check the local QGIS/PyQGIS worker: QGIS, GDAL and PROJ versions, "
            "Processing provider/algorithm counts, and CJK font availability."
        ),
    )
    def check_qgis_environment() -> dict[str, Any]:
        try:
            result = manager.get().execute("check_environment", {})
        except BackendError as exc:
            LOGGER.warning("check_qgis_environment failed: %s", exc)
            return _error_payload(exc)
        except Exception as exc:  # e.g. QGISEnvironmentError on a machine without QGIS
            LOGGER.warning("check_qgis_environment failed: %s", exc)
            return _error_payload(
                BackendError(str(exc), code="QGIS_ENVIRONMENT_ERROR")
            )
        return {"ok": True, **result}

    @server.tool(
        name="inspect_layer",
        description=(
            "Inspect a vector or raster layer read-only. Returns layer type, "
            "geometry/band metadata, fields, up to 5 sample rows, bbox, CRS and "
            "a CGCS2000 projection recommendation for geographic data in China."
        ),
    )
    def inspect_layer(
        path: str,
        sample_limit: int = 5,
        include_invalid_geometry_count: bool = True,
    ) -> dict[str, Any]:
        try:
            validated = _validate_layer_path(path)
            result = manager.get().execute(
                "inspect_layer",
                {
                    "path": validated,
                    "sample_limit": max(0, min(int(sample_limit), 5)),
                    "include_invalid_geometry_count": bool(
                        include_invalid_geometry_count
                    ),
                },
            )
        except BackendError as exc:
            LOGGER.warning("inspect_layer failed: %s", exc)
            return _error_payload(exc)
        except Exception as exc:
            LOGGER.warning("inspect_layer failed: %s", exc)
            return _error_payload(
                BackendError(str(exc), code="QGIS_ENVIRONMENT_ERROR")
            )
        return {"ok": True, **result}

    def _execute(action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Single backend entry point shared by every M2 tool."""

        try:
            result = manager.get().execute(action, params)
            maps = _map_deliverables(action, result)
            if maps:
                result = {**result, "map_deliverables": maps}
        except BackendError as exc:
            LOGGER.warning("%s failed: %s", action, exc)
            return _error_payload(exc)
        except Exception as exc:  # e.g. QGISEnvironmentError
            LOGGER.warning("%s failed: %s", action, exc)
            if exc.__class__.__name__ == "QGISEnvironmentError":
                code = "QGIS_ENVIRONMENT_ERROR"
            else:
                code = "INTERNAL_ERROR"
            return _error_payload(BackendError(str(exc), code=code))
        return {"ok": True, **result}

    @server.tool(
        name="reproject_layer",
        description=(
            "Reproject a vector (native:reprojectlayer) or raster "
            "(gdal:warpreproject) layer. target_crs accepts EPSG codes or "
            "'auto_cgcs2000', which picks the CGCS2000 Gauss-Kruger zone from "
            "the dataset centre (UTM fallback outside China)."
        ),
    )
    def reproject_layer(
        input_path: str,
        target_crs: str = "auto_cgcs2000",
        output_path: str | None = None,
        zone_width: int = 3,
        easting_convention: str = "zone",
        resampling: str = "nearest",
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            kind = (
                "raster"
                if Path(source).suffix.lower() in RASTER_OUTPUT_EXTENSIONS
                else "vector"
            )
            validated = _validate_output_path(
                output_path,
                input_paths=[source],
                kind=kind,
                default_suffix=".tif" if kind == "raster" else ".gpkg",
            )
        except BackendError as exc:
            return _error_payload(exc)
        params = {
            "input_path": source,
            "target_crs": target_crs,
            "zone_width": int(zone_width),
            "easting_convention": easting_convention,
            "resampling": resampling,
        }
        if validated:
            params["output_path"] = validated
        return _execute("reproject_layer", params)

    @server.tool(
        name="fix_geometries",
        description=(
            "Repair invalid vector geometries with native:fixgeometries. "
            "Returns the repaired GeoPackage path, feature count, CRS and the "
            "number of geometries that were invalid before/after."
        ),
    )
    def fix_geometries(
        input_path: str, output_path: str | None = None
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            validated = _validate_output_path(
                output_path,
                input_paths=[source],
                kind="vector",
                default_suffix=".gpkg",
            )
        except BackendError as exc:
            return _error_payload(exc)
        params = {"input_path": source}
        if validated:
            params["output_path"] = validated
        return _execute("fix_geometries", params)

    @server.tool(
        name="buffer_layer",
        description=(
            "Buffer a vector layer in metres. Geographic CRS inputs are blocked "
            "unless auto_reproject=True, in which case they are reprojected to "
            "CGCS2000 Gauss-Kruger (China) or UTM first. Supports dissolve."
        ),
    )
    def buffer_layer(
        input_path: str,
        distance_m: float,
        output_path: str | None = None,
        segments: int = 5,
        dissolve: bool = False,
        auto_reproject: bool = True,
        end_cap_style: str = "round",
        join_style: str = "round",
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            validated = _validate_output_path(
                output_path,
                input_paths=[source],
                kind="vector",
                default_suffix=".gpkg",
            )
            if not isinstance(distance_m, (int, float)) or isinstance(distance_m, bool):
                raise BackendError("distance_m must be a number", code="INVALID_PARAMETER")
            if float(distance_m) <= 0:
                raise BackendError(
                    "distance_m must be positive", code="INVALID_PARAMETER"
                )
        except BackendError as exc:
            return _error_payload(exc)
        params = {
            "input_path": source,
            "distance_m": float(distance_m),
            "segments": max(1, min(int(segments), 100)),
            "dissolve": bool(dissolve),
            "auto_reproject": bool(auto_reproject),
            "end_cap_style": end_cap_style,
            "join_style": join_style,
        }
        if validated:
            params["output_path"] = validated
        return _execute("buffer_layer", params)

    @server.tool(
        name="clip_layer",
        description=(
            "Clip a vector layer (native:clip) or raster layer "
            "(gdal:cliprasterbymasklayer) with a vector mask. The mask is "
            "reprojected to the input CRS and invalid mask geometries are "
            "repaired by default (auto_fix_geometries=True)."
        ),
    )
    def clip_layer(
        input_path: str,
        mask_path: str,
        output_path: str | None = None,
        auto_fix_geometries: bool = True,
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            mask = _require_layer(mask_path, field="mask_path")
            kind = (
                "raster"
                if Path(source).suffix.lower() in RASTER_OUTPUT_EXTENSIONS
                else "vector"
            )
            validated = _validate_output_path(
                output_path,
                input_paths=[source, mask],
                kind=kind,
                default_suffix=".tif" if kind == "raster" else ".gpkg",
            )
        except BackendError as exc:
            return _error_payload(exc)
        params = {
            "input_path": source,
            "mask_path": mask,
            "auto_fix_geometries": bool(auto_fix_geometries),
        }
        if validated:
            params["output_path"] = validated
        return _execute("clip_layer", params)

    @server.tool(
        name="overlay_layers",
        description=(
            "Vector overlay: operation is one of intersection, union, "
            "difference, dissolve. Overlay inputs are aligned to the input CRS; "
            "invalid geometries are repaired by default (PIT-006). dissolve "
            "accepts optional dissolve_fields."
        ),
    )
    def overlay_layers(
        input_path: str,
        operation: str = "intersection",
        overlay_path: str | None = None,
        output_path: str | None = None,
        auto_fix_geometries: bool = True,
        dissolve_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            operation_normalised = str(operation).strip().lower()
            if operation_normalised not in {
                "intersection",
                "union",
                "difference",
                "dissolve",
            }:
                raise BackendError(
                    f"Unsupported operation: {operation}",
                    code="INVALID_PARAMETER",
                    details={
                        "supported": [
                            "intersection",
                            "union",
                            "difference",
                            "dissolve",
                        ]
                    },
                )
            overlay = None
            if operation_normalised != "dissolve":
                if not overlay_path:
                    raise BackendError(
                        "overlay_path is required for this operation",
                        code="INVALID_PARAMETER",
                    )
                overlay = _require_layer(overlay_path, field="overlay_path")
            validated = _validate_output_path(
                output_path,
                input_paths=[p for p in (source, overlay) if p],
                kind="vector",
                default_suffix=".gpkg",
            )
        except BackendError as exc:
            return _error_payload(exc)
        params = {
            "input_path": source,
            "operation": operation_normalised,
            "auto_fix_geometries": bool(auto_fix_geometries),
        }
        if overlay:
            params["overlay_path"] = overlay
        if dissolve_fields:
            params["dissolve_fields"] = [
                str(value) for value in dissolve_fields
            ]
        if validated:
            params["output_path"] = validated
        return _execute("overlay_layers", params)

    @server.tool(
        name="spatial_join",
        description=(
            "Join attributes by location (native:joinattributesbylocation). "
            "predicate: intersects, contains, within, touches, overlaps, equals, "
            "crosses. join_type: one_to_many, one_to_one, largest_overlap."
        ),
    )
    def spatial_join(
        input_path: str,
        join_path: str,
        output_path: str | None = None,
        predicate: str = "intersects",
        join_type: str = "one_to_many",
        fields_to_copy: list[str] | None = None,
        prefix: str = "joined_",
        discard_nonmatching: bool = False,
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            join_layer = _require_layer(join_path, field="join_path")
            validated = _validate_output_path(
                output_path,
                input_paths=[source, join_layer],
                kind="vector",
                default_suffix=".gpkg",
            )
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "input_path": source,
            "join_path": join_layer,
            "predicate": predicate,
            "join_type": join_type,
            "prefix": prefix,
            "discard_nonmatching": bool(discard_nonmatching),
        }
        if fields_to_copy:
            params["fields_to_copy"] = [str(value) for value in fields_to_copy]
        if validated:
            params["output_path"] = validated
        return _execute("spatial_join", params)

    @server.tool(
        name="kernel_density",
        description=(
            "Kernel density estimation (heatmap) in metres. Geographic CRS "
            "inputs require auto_reproject=True (CGCS2000 in China); optionally "
            "weight by a numeric field."
        ),
    )
    def kernel_density(
        input_path: str,
        radius: float = 1000.0,
        pixel_size: float = 100.0,
        output_path: str | None = None,
        weight_field: str | None = None,
        auto_reproject: bool = True,
        kernel: str = "quartic",
        output_value: str = "raw",
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            validated = _validate_output_path(
                output_path,
                input_paths=[source],
                kind="raster",
                default_suffix=".tif",
            )
            if float(radius) <= 0 or float(pixel_size) <= 0:
                raise BackendError(
                    "radius and pixel_size must be positive", code="INVALID_PARAMETER"
                )
        except BackendError as exc:
            return _error_payload(exc)
        params = {
            "input_path": source,
            "radius": float(radius),
            "pixel_size": float(pixel_size),
            "auto_reproject": bool(auto_reproject),
            "kernel": kernel,
            "output_value": output_value,
        }
        if weight_field:
            params["weight_field"] = weight_field
        if validated:
            params["output_path"] = validated
        return _execute("kernel_density", params)

    @server.tool(
        name="zonal_statistics",
        description=(
            "Zonal statistics of a raster band within polygons "
            "(native:zonalstatisticsfb). statistics accepts count, sum, mean, "
            "median, stdev, min, max, range, minority, majority."
        ),
    )
    def zonal_statistics(
        polygon_path: str,
        raster_path: str,
        output_path: str | None = None,
        band: int = 1,
        statistics: list[str] | None = None,
        column_prefix: str = "z_",
    ) -> dict[str, Any]:
        try:
            polygons = _require_layer(polygon_path, field="polygon_path")
            raster = _require_layer(raster_path, field="raster_path")
            if Path(raster).suffix.lower() not in RASTER_OUTPUT_EXTENSIONS:
                raise BackendError(
                    f"raster_path is not a raster dataset: {raster}",
                    code="WRONG_LAYER_TYPE",
                )
            validated = _validate_output_path(
                output_path,
                input_paths=[polygons, raster],
                kind="vector",
                default_suffix=".gpkg",
            )
            if int(band) < 1:
                raise BackendError("band must be >= 1", code="INVALID_PARAMETER")
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "polygon_path": polygons,
            "raster_path": raster,
            "band": int(band),
            "column_prefix": column_prefix,
        }
        if statistics:
            params["statistics"] = [str(value) for value in statistics]
        if validated:
            params["output_path"] = validated
        return _execute("zonal_statistics", params)

    @server.tool(
        name="raster_calculator",
        description=(
            "Raster calculator (native:rastercalc with qgis:rastercalculator "
            "fallback). layers is a list of raster paths or a name->path map; "
            "use those names in the expression, e.g. \"dem@1 * 0.1\" or "
            "\"100 * exp(-dist@1 / 2200)\"."
        ),
    )
    def raster_calculator(
        layers: list[str] | dict[str, str],
        expression: str,
        output_path: str | None = None,
        extent: list[float] | None = None,
        cell_size: float | None = None,
        crs: str | None = None,
    ) -> dict[str, Any]:
        try:
            if isinstance(layers, dict):
                resolved: dict[str, str] = {
                    str(name): _require_layer(path, field=f"layers[{name}]")
                    for name, path in layers.items()
                }
                input_paths = list(resolved.values())
            elif isinstance(layers, list) and layers:
                resolved_list = [
                    _require_layer(path, field="layers") for path in layers
                ]
                input_paths = resolved_list
            else:
                raise BackendError(
                    "layers must be a non-empty list or object",
                    code="INVALID_PARAMETER",
                )
            if not expression or not str(expression).strip():
                raise BackendError("expression is required", code="INVALID_PARAMETER")
            validated = _validate_output_path(
                output_path,
                input_paths=input_paths,
                kind="raster",
                default_suffix=".tif",
            )
            if cell_size is not None and float(cell_size) <= 0:
                raise BackendError("cell_size must be positive", code="INVALID_PARAMETER")
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "layers": resolved if isinstance(layers, dict) else resolved_list,
            "expression": str(expression),
        }
        if output_path:
            params["output_path"] = validated
        if extent:
            params["extent"] = list(extent)
        if cell_size is not None:
            params["cell_size"] = float(cell_size)
        if crs:
            params["crs"] = str(crs)
        return _execute("raster_calculator", params)

    @server.tool(
        name="search_qgis_algorithms",
        description=(
            "Search the local QGIS Processing registry by keyword and/or "
            "provider (including 'gismap:workflow' and 'gismap:batch' parallel DAG/batch runners). "
            "Pass algorithm_id (or include_parameters=True) to return "
            "the full parameter schema before calling run_qgis_algorithm."
        ),
    )
    def search_qgis_algorithms(
        keyword: str = "",
        provider: str | None = None,
        limit: int = 20,
        include_parameters: bool = False,
        algorithm_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "keyword": keyword,
            "limit": max(1, min(int(limit), 200)),
            "include_parameters": bool(include_parameters),
        }
        if provider:
            params["provider"] = provider
        if algorithm_id:
            params["algorithm_id"] = algorithm_id
        return _execute("search_qgis_algorithms", params)

    @server.tool(
        name="run_qgis_algorithm",
        description=(
            "Generic fallback and high-speed batch/DAG runner: run any QGIS "
            "Processing algorithm by id, or use 'gismap:workflow' (parallel DAG "
            "with $step_id.output_path refs and persist=false zero-disk RAM chaining) "
            "and 'gismap:batch' (parallel batch execution across cores). "
            "Deliver each map with its editable project link from map_deliverables. "
            "Inputs are protected from overwrite and parent directories are created automatically."
        ),
    )
    def run_qgis_algorithm(
        algorithm_id: str,
        parameters: dict[str, Any] | None = None,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        try:
            if not algorithm_id or not str(algorithm_id).strip():
                raise BackendError("algorithm_id is required", code="INVALID_PARAMETER")
            params_in = parameters or {}
            if not isinstance(params_in, dict):
                raise BackendError("parameters must be an object", code="INVALID_PARAMS")
            # Canonical paths are only used for overwrite comparisons; the
            # user-supplied parameter values must be forwarded untouched.
            input_paths = _walk_existing_paths(params_in)
            validated = None
            if output_path:
                suffix = Path(output_path).suffix.lower()
                kind = None
                if suffix in RASTER_OUTPUT_EXTENSIONS:
                    kind = "raster"
                elif suffix in VECTOR_OUTPUT_EXTENSIONS:
                    kind = "vector"
                if kind is not None:
                    validated = _validate_output_path(
                        output_path,
                        input_paths=input_paths,
                        kind=kind,
                        default_suffix=".gpkg",
                    )
                else:
                    # Non-spatial destinations (CSV/PDF/...) are legal for the
                    # generic fallback; still protect inputs and create parents.
                    candidate = Path(output_path).expanduser()
                    conflict = _output_overlaps_input(str(candidate), input_paths)
                    if conflict is not None:
                        raise BackendError(
                            "output_path must not overwrite an input dataset",
                            code="OUTPUT_OVERLAPS_INPUT",
                            details=conflict,
                        )
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    validated = str(candidate.resolve())
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "algorithm_id": str(algorithm_id),
            "parameters": params_in,
        }
        if validated:
            params["output_path"] = validated
        return _execute("run_qgis_algorithm", params)

    # ------------------------------------------------------------------
    # M3: publication-grade cartography
    # ------------------------------------------------------------------
    @server.tool(
        name="list_cartography_presets",
        description=(
            "List publication palettes, layout presets (A4 / comparison grids / "
            "Nature / Science / IEEE column widths) and .qpt templates. "
            "Use category='journal' for study area, linked details, series or statistics. "
            "User overrides are merged from GISMAP_PRESETS_DIR or "
            "~/.gismap/presets; same-name user entries win."
        ),
    )
    def list_cartography_presets(category: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if category:
            params["category"] = str(category)
        return _execute("list_cartography_presets", params)

    @server.tool(
        name="style_layer",
        description=(
            "Style a vector layer (single, categorized, graduated with "
            "jenks/equal_interval/quantile/pretty/custom breaks, heatmap; "
            "supports transparent fills and stroke_width) or a raster layer "
            "(singleband_pseudocolor, paletted with labeled classes). Optional "
            "Chinese labels with a runtime CJK font fallback, white halo and "
            "collision avoidance. Writes a reusable .qml style; the input "
            "dataset is never modified."
        ),
    )
    def style_layer(
        input_path: str,
        style: dict[str, Any],
        style_path: str | None = None,
        output_dir: str | None = None,
        layer_name: str | None = None,
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            if not isinstance(style, dict) or not style:
                raise BackendError("style must be a non-empty object", code="INVALID_PARAMETER")
            if style_path:
                target = Path(style_path).expanduser()
                if target.suffix.lower() != ".qml":
                    raise BackendError(
                        "style_path must end with .qml",
                        code="UNSUPPORTED_OUTPUT_FORMAT",
                        details={"path": str(target)},
                    )
                conflict = _output_overlaps_input(str(target), [source])
                if conflict is not None:
                    raise BackendError(
                        "style_path must not overwrite an input dataset",
                        code="OUTPUT_OVERLAPS_INPUT",
                        details=conflict,
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                style_path = str(target.resolve())
            if output_dir:
                Path(output_dir).expanduser().mkdir(parents=True, exist_ok=True)
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {"input_path": source, "style": style}
        if style_path:
            params["style_path"] = style_path
        if output_dir:
            params["output_dir"] = str(Path(output_dir).expanduser().resolve())
        if layer_name:
            params["layer_name"] = str(layer_name)
        return _execute("style_layer", params)

    @server.tool(
        name="create_map_layout",
        description=(
            "Build a .qgz QGIS project (relative paths) plus a .qpt print "
            "layout. Include the .qgz link with the final map by default. "
            "layers is an ordered list of paths or "
            "{path, name, style, visible} objects; style may be an inline style "
            "object or a .qml path. Vector labels accept role (city, district, "
            "river, tributary, peak), limit, rank_field, group_field, spread_points "
            "for centers and line_side, distance_mm, repeat_mm for rivers. Single symbols "
            "support marker_shape on points or casing_mm and casing_color on lines. A paletted layer may set "
            "generalize={min_pixels:3,protected_values:[0]} for a separate display "
            "raster. Statistics use original cells. For one projected metre map set scale_adaptive=true "
            "to adapt inline symbols and geographic labels. Per-layer generalize accepts tolerance_mm "
            "on vectors. quality_loop={purpose:'auto',dpi:600} compares up to four rendered candidates, "
            "supports visual_feedback={north_arrow:'top-left',legend:'bottom-left'} within quality_loop for regional/terrain maps, "
            "saves an audit and rechecks the winning QGZ with PNG and PDF. For 2/3/4/6 same-metric panels "
            "use quality_loop={purpose:'series'} with panel_layers, common breaks and shared label layers. Use min_area_mm2 "
            "with protected_values and max_changed_fraction for classes. "
            "Select a preset from layout_presets.json "
            "(standard_a4_landscape, compare_2x1, nature_single, ...). Use preset='auto' "
            "for responsive Chinese journal layouts with 1, 2 or 4 panels or an overview "
            "with two detail extents. Explicit palettes and charts take precedence. Or pass a "
            "custom template_path. Adds title, filtered legend, north arrow, "
            "smart scale bar and a coordinate graticule, and attaches a China "
            "map-compliance notice when the extent intersects China. Chinese journal "
            "presets place legends in clear space and center panel_labels below maps. "
            "Use full captions there and omit redundant subtitles. Other presets use badges. Set "
            "panel_labels=['A','B'] or panel_labels='A,B'. Multi-panel presets "
            "isolate layers per panel: tag a layer object with panel=0/'a' (or a "
            "list), or pass panel_layers=[[0],[1]] for exact per-panel layer "
            "indices/names. panel_extents sets one [xmin,ymin,xmax,ymax] per map in "
            "the first layer CRS, null for full extent. atlas_detail_2 needs "
            "[null, detailA, detailB]. atlas_compare_2x2 uses a shared legend. "
            "Single-map smart layouts support map_statistics={layer: 0, values: [4,5], "
            "label: 'IV-V', charts: ['donut','marginals']} for a paletted raster in metres."
        ),
    )
    def create_map_layout(
        layers: list[Any],
        project_path: str,
        preset: str | None = None,
        template_path: str | None = None,
        layout_name: str | None = None,
        title: str | None = None,
        subtitle: str | None = None,
        footer: str | None = None,
        legend_title: str | None = None,
        panel_labels: list[str] | str | None = None,
        panel_layers: list[Any] | None = None,
        panel_extents: list[list[float] | None] | None = None,
        map_statistics: dict[str, Any] | None = None,
        scale_adaptive: bool = False,
        quality_loop: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            if not isinstance(layers, list) or not layers:
                raise BackendError("layers must be a non-empty list", code="INVALID_PARAMETER")
            resolved_layers: list[dict[str, Any]] = []
            input_paths: list[str] = []
            for index, entry in enumerate(layers):
                if isinstance(entry, str):
                    path = _require_layer(entry, field=f"layers[{index}]")
                    resolved_layers.append({"path": path})
                    input_paths.append(path)
                elif isinstance(entry, dict):
                    raw_path = entry.get("path") or entry.get("input_path")
                    if not raw_path:
                        raise BackendError(
                            f"layers[{index}] is missing 'path'",
                            code="INVALID_PARAMETER",
                        )
                    path = _require_layer(str(raw_path), field=f"layers[{index}].path")
                    resolved = {k: v for k, v in entry.items() if k not in {"path", "input_path"}}
                    resolved["path"] = path
                    style = resolved.get("style")
                    if isinstance(style, str) and style.lower().endswith(".qml"):
                        qml = Path(style).expanduser()
                        if not qml.is_file():
                            raise BackendError(
                                f"QML style not found: {qml}",
                                code="QML_NOT_FOUND",
                                details={"path": str(qml)},
                            )
                        resolved["style"] = str(qml.resolve())
                    elif style is not None and not isinstance(style, dict):
                        raise BackendError(
                            f"layers[{index}].style must be an object or .qml path",
                            code="INVALID_PARAMETER",
                        )
                    resolved_layers.append(resolved)
                    input_paths.append(path)
                else:
                    raise BackendError(
                        f"layers[{index}] must be a path or object",
                        code="INVALID_PARAMETER",
                    )
            target = Path(project_path).expanduser()
            if target.suffix.lower() != ".qgz":
                target = target.with_suffix(".qgz")
            conflict = _output_overlaps_input(str(target), input_paths)
            if conflict is not None:
                raise BackendError(
                    "project_path must not overwrite an input dataset",
                    code="OUTPUT_OVERLAPS_INPUT",
                    details=conflict,
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            params: dict[str, Any] = {
                "layers": resolved_layers,
                "project_path": str(target.resolve()),
                "preset": preset or ("auto" if quality_loop is not None else "standard_a4_landscape"),
            }
            if quality_loop is not None:
                params["quality_loop"] = quality_loop
            if template_path:
                params["template_path"] = str(Path(template_path).expanduser())
            if layout_name:
                params["layout_name"] = str(layout_name)
            if title:
                params["title"] = str(title)
            if subtitle:
                params["subtitle"] = str(subtitle)
            if footer:
                params["footer"] = str(footer)
            if legend_title:
                params["legend_title"] = str(legend_title)
            if panel_labels is not None:
                if isinstance(panel_labels, str):
                    normalised = [
                        item.strip()
                        for item in panel_labels.replace(";", ",").split(",")
                        if item.strip()
                    ]
                elif isinstance(panel_labels, (list, tuple)):
                    normalised = [str(item) for item in panel_labels]
                else:
                    raise BackendError(
                        "panel_labels must be a list or comma-separated string",
                        code="INVALID_PARAMETER",
                    )
                params["panel_labels"] = normalised
            if scale_adaptive:
                params["scale_adaptive"] = True
            if map_statistics is not None:
                params["map_statistics"] = map_statistics
            if panel_extents is not None:
                params["panel_extents"] = panel_extents
            if panel_layers is not None:
                if not isinstance(panel_layers, (list, tuple)):
                    raise BackendError(
                        "panel_layers must be a list of per-panel layer lists",
                        code="INVALID_PARAMETER",
                    )
                params["panel_layers"] = [list(entry) for entry in panel_layers]
        except BackendError as exc:
            return _error_payload(exc)
        return _execute("create_map_layout", params)

    @server.tool(
        name="export_map",
        description=(
            "Export a named layout from a .qgz project to png/tiff/pdf/svg at a "
            "requested DPI (300/600). PDF text stays selectable with embedded fonts "
            "by default. Runs automated checks (non-empty file, "
            "pixel size matches mm x DPI, image is not blank, items stay within "
            "the page) and returns structured diagnostics plus file paths. "
            "Check review_required and exports[].review.warnings for visual issues even when ok is true. "
            "Link the editable project_path alongside its exports by default."
        ),
    )
    def export_map(
        project_path: str,
        layout_name: str | None = None,
        formats: list[str] | str | None = None,
        dpi: int = 300,
        output_dir: str | None = None,
        filename: str | None = None,
        pdf_vector_text: bool = True,
    ) -> dict[str, Any]:
        try:
            project = Path(project_path).expanduser()
            if project.suffix.lower() != ".qgz":
                project = project.with_suffix(".qgz")
            if not project.is_file():
                raise BackendError(
                    f"Project not found: {project}",
                    code="PROJECT_NOT_FOUND",
                    details={"path": str(project)},
                )
            if int(dpi) < 30 or int(dpi) > 2400:
                raise BackendError(
                    "dpi must be between 30 and 2400",
                    code="INVALID_PARAMETER",
                    details={"dpi": int(dpi)},
                )
            normalised: list[str] = []
            raw_formats = formats if formats is not None else ["png", "pdf"]
            if isinstance(raw_formats, str):
                raw_values = [item for item in raw_formats.replace(";", ",").split(",") if item.strip()]
            else:
                raw_values = [str(item) for item in raw_formats]
            for item in raw_values:
                value = item.strip().lower().lstrip(".")
                if value == "tif":
                    value = "tiff"
                if value not in {"png", "tiff", "pdf", "svg"}:
                    raise BackendError(
                        f"Unsupported export format: {item}",
                        code="UNSUPPORTED_OUTPUT_FORMAT",
                        details={"supported": ["png", "tiff", "pdf", "svg"]},
                    )
                if value not in normalised:
                    normalised.append(value)
            if not normalised:
                raise BackendError("formats must not be empty", code="INVALID_PARAMETER")
            if output_dir:
                out = Path(output_dir).expanduser()
                out.mkdir(parents=True, exist_ok=True)
                output_dir = str(out.resolve())
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "project_path": str(project.resolve()),
            "formats": normalised,
            "dpi": int(dpi),
            "pdf_vector_text": bool(pdf_vector_text),
        }
        if layout_name:
            params["layout_name"] = str(layout_name)
        if output_dir:
            params["output_dir"] = output_dir
        if filename:
            params["filename"] = str(filename)
        return _execute("export_map", params)

    server._gismap_manager = manager  # type: ignore[attr-defined]
    return server


server = create_server()


def configure_logging() -> None:
    """Send every log record to stderr (never stdout)."""

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point (stdio MCP transport)."""

    configure_logging()
    LOGGER.info("Starting gismap-mcp (stdio transport)")
    if os.environ.get("GISMAP_PREWARM", "1").strip().lower() not in {"0", "false", "no", "off"}:
        manager = getattr(server, "_gismap_manager", None)
        if manager is not None:
            manager.prewarm()
    # FastMCP.run() is synchronous and reads stdin/writes stdout exclusively for
    # JSON-RPC.  No direct stdout writes are permitted anywhere in this process.
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
