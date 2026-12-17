"""Register processing tools with a worker-backed executor."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .backends.base import BackendError
from . import response_budget
from .tool_inputs import (
    RASTER_OUTPUT_EXTENSIONS,
    VECTOR_OUTPUT_EXTENSIONS,
    _error_payload,
    _output_overlaps_input,
    _require_layer,
    _validate_output_path,
    _walk_existing_paths,
)


def register_vector(server, _execute):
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


def register_geometry(server, _execute):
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
                raise BackendError(
                    "distance_m must be a number", code="INVALID_PARAMETER"
                )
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


def register_overlay(server, _execute):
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


def register_join(server, _execute):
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


def register_statistics(server, _execute):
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


def _fit_bounded_next_steps(
    bounded: dict[str, Any], raw: dict[str, Any], limit: int
) -> dict[str, Any]:
    steps = [
        {
            k: item[k]
            for k in (
                "rank",
                "id",
                "title",
                "tool",
                "algorithm_id",
                "provider",
                "executable_directly",
                "reason",
            )
            if k in item
        }
        for item in (raw.get("suggested_next_steps") or [])
        if isinstance(item, dict)
    ]
    if not steps:
        return bounded
    candidate = dict(bounded)
    candidate["suggested_next_steps"] = steps
    if response_budget.size(candidate) <= limit:
        return candidate
    algos = list(candidate.get("algorithms") or [])
    min_algos = 1 if algos else 0
    while len(algos) > min_algos and response_budget.size(candidate) > limit:
        algos.pop()
        candidate["algorithms"] = algos
        candidate["count"] = len(algos)
    if response_budget.size(candidate) <= limit:
        return candidate
    for count in range(len(steps), 0, -1):
        candidate["suggested_next_steps"] = steps[:count]
        if response_budget.size(candidate) <= limit:
            return candidate
    return bounded


def _execute_search_algorithms(
    _execute,
    *,
    keyword: str,
    provider: str | None,
    limit: int,
    include_parameters: bool,
    algorithm_id: str | None,
    max_response_bytes: int | None,
    context: dict[str, Any] | None,
) -> dict[str, Any]:
    if error := response_budget.invalid(max_response_bytes):
        return error
    if context is not None and not isinstance(context, dict):
        return _error_payload(
            BackendError(
                "context must be a JSON object",
                code="INVALID_PARAMETER",
                details={"field": "context"},
            )
        )
    params: dict[str, Any] = {
        "keyword": keyword,
        "limit": max(1, min(int(limit), 200)),
        "include_parameters": bool(include_parameters),
    }
    if provider:
        params["provider"] = provider
    if algorithm_id:
        params["algorithm_id"] = algorithm_id
    if context is not None:
        params["context"] = context
    raw = _execute("search_qgis_algorithms", params)
    bounded = response_budget.bounded(
        raw, max_response_bytes, "search", exact=bool(algorithm_id)
    )
    if (
        context is not None
        and max_response_bytes is not None
        and isinstance(raw, dict)
        and isinstance(bounded, dict)
        and bounded.get("ok")
        and bounded.get("truncated")
        and "suggested_next_steps" in raw
    ):
        return _fit_bounded_next_steps(bounded, raw, max_response_bytes)
    return bounded


def register_raster(server, _execute):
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
                raise BackendError(
                    "cell_size must be positive", code="INVALID_PARAMETER"
                )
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
            "provider (including the GISMap synthetic runners 'gismap:analysis' "
            "goal-based spatial analysis with plan-only execute=false, "
            "'gismap:workflow' parallel DAG and 'gismap:batch'). Pass algorithm_id "
            "(or include_parameters=True) to return the full parameter schema "
            "before calling run_qgis_algorithm. Chinese terms are supported. "
            "Optional context returns offline filtered suggested_next_steps. "
            "Recipe guidance is advisory. max_response_bytes: 2048-32768."
        ),
    )
    def search_qgis_algorithms(
        keyword: str = "",
        provider: str | None = None,
        limit: int = 20,
        include_parameters: bool = False,
        algorithm_id: str | None = None,
        max_response_bytes: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _execute_search_algorithms(
            _execute,
            keyword=keyword,
            provider=provider,
            limit=limit,
            include_parameters=include_parameters,
            algorithm_id=algorithm_id,
            max_response_bytes=max_response_bytes,
            context=context,
        )


ALGORITHM_DESCRIPTION = (
    "Generic fallback and high-speed batch/DAG runner: run any QGIS "
    "Processing algorithm by id, or use 'gismap:workflow' (parallel DAG "
    "with $step_id.output_path refs and persist=false zero-disk RAM chaining), "
    "'gismap:batch' (parallel batch execution across cores), or "
    "'gismap:analysis' (bounded goal-based spatial analysis from Chinese/English "
    "intent: buffer/proximity + clip/overlay, vector overlay, spatial join and "
    "zonal statistics; plan-only with execute=false). gismap:analysis "
    "writes results to an existing, empty, absolute output_dir and returns "
    "measured QA, a Chinese analysis_report.md and analysis_audit.json; "
    "make_map=true adds an editable map. Optional recipe_dir exports a replay "
    "bundle to a separate empty absolute directory. Optional recipe_input_root "
    "must contain the inputs and exclude both output directories. "
    "Use gismap:preferences for explicit local feedback with action, scope and values. "
    "Deliver each map with its editable project link from map_deliverables. "
    "Inputs are protected from overwrite and parent directories are created "
    "automatically."
)


def register_processing(server, _execute):
    @server.tool(
        name="run_qgis_algorithm",
        description=ALGORITHM_DESCRIPTION,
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
                raise BackendError(
                    "parameters must be an object", code="INVALID_PARAMS"
                )
            if algorithm_id == "gismap:preferences":
                from .preferences import apply_action
                try:
                    if output_path:
                        raise ValueError("Preference actions do not accept output_path")
                    return {"ok": True, "preferences": apply_action(params_in)}
                except (ValueError, TypeError, KeyError, OSError) as exc:
                    raise BackendError(str(exc), code="INVALID_PARAMETER") from exc
            if algorithm_id == "gismap:analysis":
                # Refuse unsafe/ambiguous requests before spawning the worker.
                # The worker repeats this validation authoritatively.
                from .qgis_worker.analysis_planner import (
                    AnalysisPlanError,
                    normalize_public_params,
                    validate_public_paths,
                )

                if output_path:
                    raise BackendError(
                        "gismap:analysis uses output_dir; "
                        "do not pass output_path",
                        code="INVALID_PARAMETER",
                        details={"field": "output_path"},
                    )
                try:
                    public = normalize_public_params(params_in)
                    validate_public_paths(public)
                except AnalysisPlanError as exc:
                    raise BackendError(
                        str(exc), code=exc.code, details=exc.details
                    ) from exc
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
