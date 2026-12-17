"""Algorithm discovery, destination handling and generic execution."""

from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# Generic Processing discovery / execution
# ---------------------------------------------------------------------------


def _parameter_schema(parameter) -> dict[str, Any]:
    from qgis.core import QgsProcessingParameterDefinition

    from . import processing

    flags = int(parameter.flags())
    schema: dict[str, Any] = {
        "name": parameter.name(),
        "description": parameter.description(),
        "type": parameter.type(),
        "optional": bool(flags & int(QgsProcessingParameterDefinition.FlagOptional)),
        "advanced": bool(flags & int(QgsProcessingParameterDefinition.FlagAdvanced)),
        "hidden": bool(flags & int(QgsProcessingParameterDefinition.FlagHidden)),
        "destination": bool(parameter.isDestination()),
        "default": processing._json_safe(parameter.defaultValue()),
    }
    try:
        options = parameter.options() if hasattr(parameter, "options") else None
    except Exception:
        options = None
    if options:
        schema["options"] = processing._json_safe(options)
    for attr in ("minimum", "maximum"):
        getter = getattr(parameter, attr, None)
        if callable(getter):
            try:
                schema[attr] = processing._json_safe(getter())
            except Exception:
                pass
    return schema


def _algorithm_summary(algorithm, *, include_parameters: bool) -> dict[str, Any]:
    from . import processing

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
            processing._parameter_schema(parameter)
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


@lru_cache(maxsize=1)
def _intent_index():
    path = Path(__file__).resolve().parents[1] / "templates/algorithm_aliases.json"
    return json.loads(path.read_bytes())


def _intent(query):
    query = query.strip().casefold()
    if not query:
        return {}, None
    index = _intent_index()
    for words, advice in index["recipes"]:
        if any(term in query for term in words.split()):
            return {}, advice
    scores = {}
    for term, ids in index["aliases"].items():
        if term in query:
            for rank, aid in enumerate(ids):
                score = 300 + len(term)*10 - rank + (100 if term == query else 0)
                scores[aid] = max(scores.get(aid, 0), score)
    return scores, None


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


def _build_search_next_steps(
    registry,
    context: Any,
    *,
    keyword: str,
    provider_filter: str,
) -> dict[str, Any]:
    from . import processing
    from .analysis_next_steps import build_search_next_steps

    if not isinstance(context, Mapping):
        raise processing.ProcessingError(
            "context must be a JSON object", code="INVALID_PARAMETER"
        )
    raw_limit = context.get("limit", 3)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        try:
            int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise processing.ProcessingError(
                "context.limit must be an integer", code="INVALID_PARAMETER"
            ) from exc
    return build_search_next_steps(
        registry,
        context,
        keyword=keyword,
        provider_filter=provider_filter,
    )


def _assemble_search_payload(
    registry,
    *,
    matches,
    selected,
    discovery,
    keyword: str,
    provider_filter: str,
    limit: int,
    include_parameters: bool,
    context: Any,
) -> dict[str, Any]:
    from . import processing

    payload = {
        **discovery,
        "query": {
            "keyword": keyword,
            "provider": provider_filter or None,
            "limit": limit,
        },
        "total_matched": len(matches),
        "count": len(selected),
        "algorithms": [
            premade
            if premade is not None
            else processing._algorithm_summary(
                algo, include_parameters=include_parameters
            )
            for _, premade, algo, _ in selected
        ],
    }
    if context is not None:
        payload.update(
            _build_search_next_steps(
                registry,
                context,
                keyword=keyword,
                provider_filter=provider_filter,
            )
        )
    return payload


def search_qgis_algorithms(params: Mapping[str, Any]) -> dict[str, Any]:
    from qgis.core import QgsApplication

    from gismap_mcp.qgis_worker import workflow

    from . import processing

    registry = QgsApplication.processingRegistry()
    if registry is None:
        raise processing.ProcessingError(
            "QGIS Processing registry is unavailable", code="PROCESSING_UNAVAILABLE"
        )

    algorithm_id = params.get("algorithm_id")
    include_parameters = bool(params.get("include_parameters", False))
    context = params.get("context")
    try:
        limit = int(params.get("limit", 20))
    except (TypeError, ValueError) as exc:
        raise processing.ProcessingError(
            "limit must be an integer", code="INVALID_PARAMETER"
        ) from exc
    limit = max(1, min(limit, 200))

    synthetic = workflow.synthetic_algorithm_summaries(
        include_parameters=include_parameters
    )
    synthetic_by_id = {entry["id"]: entry for entry in synthetic}

    if algorithm_id:
        result = _algorithm_by_id(registry, synthetic_by_id, algorithm_id)
        if context is not None:
            result.update(
                _build_search_next_steps(
                    registry,
                    context,
                    keyword=str(params.get("keyword") or algorithm_id),
                    provider_filter=str(params.get("provider") or "").strip().lower(),
                )
            )
        return result

    keyword = str(params.get("keyword") or "").strip()
    provider_filter = str(params.get("provider") or "").strip().lower()
    aliases, advice = _intent(keyword)
    matches: list[tuple[int, dict[str, Any] | None, Any | None, str]] = []

    if not provider_filter or provider_filter in {"gismap", "gismap turbo"}:
        terms = [t for t in keyword.lower().split() if t]
        for entry in synthetic:
            hay = " ".join(
                [
                    entry["id"],
                    entry["display_name"],
                    entry["short_description"],
                    entry["group"],
                ]
            ).lower()
            if not terms or all(t in hay for t in terms):
                score = 200 if keyword and keyword.lower() in entry["id"] else 5
                matches.append((score, entry, None, entry["id"]))

    for algorithm in registry.algorithms():
        provider = algorithm.provider()
        provider_id = provider.id().lower() if provider is not None else ""
        provider_name = provider.name().lower() if provider is not None else ""
        if provider_filter and provider_filter not in {provider_id, provider_name}:
            continue
        score = max(
            aliases.get(algorithm.id(), 0), processing._match_score(algorithm, keyword)
        )
        if score:
            matches.append((score, None, algorithm, algorithm.id()))

    matches.sort(key=lambda item: (-item[0], item[3]))
    selected = matches[:limit]
    discovery = {}
    if advice and not provider_filter:
        discovery = {"kind": "recipe", "guidance": advice}
    elif (
        keyword
        and not matches
        and (advice or aliases or any(ord(c) > 127 for c in keyword))
    ):
        discovery = {"kind": "unavailable",
                     "guidance": "未命中，请检查 provider 或更换关键词。"}
    elif aliases and matches:
        discovery = {"kind": "direct"}
    return _assemble_search_payload(
        registry,
        matches=matches,
        selected=selected,
        discovery=discovery,
        keyword=keyword,
        provider_filter=provider_filter,
        limit=limit,
        include_parameters=include_parameters,
        context=context,
    )


def _destination_suffix(parameter) -> str:
    from . import processing

    type_name = parameter.type().lower()
    if "rasterdestination" in type_name:
        return processing.RASTER_OUTPUT_SUFFIX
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
    return processing.VECTOR_OUTPUT_SUFFIX


def _iter_input_strings(parameters: Mapping[str, Any]) -> list[str]:
    from . import processing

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
        key = processing.normalised_path(item)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _guard_generic_distance_algorithm(
    algorithm_id: str, parameters: Mapping[str, Any]
) -> None:
    from . import processing

    if algorithm_id in {"gdal:hillshade", "native:hillshade"}:
        source = parameters.get("INPUT")
        if not isinstance(source, str) or not source:
            return
        if processing.turbo.is_mem_uri(source):
            dem = processing.turbo.STORE.get_mem(source)
            if not isinstance(dem, processing.turbo.MemRaster):
                return
            wkt = dem.wkt or (
                processing.turbo._wkt_from_crs(dem.authid)[0] if dem.authid else ""
            )
            geographic = processing.turbo._crs_meta_dict(dem.authid, wkt)[
                "is_geographic"
            ]
        else:
            from osgeo import gdal

            with processing.turbo.GDAL_IO_LOCK:
                dataset = gdal.Open(source)
                try:
                    srs = dataset.GetSpatialRef() if dataset is not None else None
                    geographic = srs is not None and srs.IsGeographic()
                finally:
                    dataset = None
        if geographic:
            raise processing.ProcessingError(
                "Reproject the DEM to a projected CRS before computing hillshade.",
                code="GEOGRAPHIC_CRS_REQUIRES_PROJECTION",
                details={"algorithm_id": algorithm_id, "input_path": source},
            )
        return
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
        kind = processing.classify_extension(Path(source))
    except Exception:
        return
    if kind != "vector":
        return
    layer = processing._open_vector(source)
    try:
        crs = layer.crs()
        if crs is None or not crs.isValid() or not crs.isGeographic():
            return
        bbox = processing._extent_in_lonlat(layer)
    finally:
        del layer
    plan = processing.geographic_guard_plan(True, bbox, auto_reproject=False)
    if plan["action"] == "error":
        raise processing.ProcessingError(
            plan["message"],
            code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
            details={
                "algorithm_id": algorithm_id,
                "input_path": source,
                "recommendation": plan.get("recommended"),
            },
        )


def _summarize_output_value(value: Any) -> Any:
    from . import processing

    if isinstance(value, (str, os.PathLike)):
        text = str(value)
        if text.startswith("memory:"):
            return {"path": text, "memory_layer": True}
        path = Path(text)
        if path.exists() and path.is_file():
            try:
                kind = processing.classify_extension(path)
                return (
                    processing._vector_info(path)
                    if kind == "vector"
                    else processing._raster_info(path)
                )
            except Exception:
                return {"path": text, "exists": True}
        return {"path": text, "exists": path.exists()}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple, set)):
        return [processing._summarize_output_value(item) for item in value]
    if isinstance(value, Mapping):
        return {
            str(key): processing._summarize_output_value(item)
            for key, item in value.items()
        }
    source = getattr(value, "source", None)
    if callable(source):
        try:
            return {"layer": str(source())}
        except Exception:
            return {"layer": str(value)}
    return processing._json_safe(value)


def _parse_qgis_extent_string(raw: Any) -> list[float] | None:
    """Convert QGIS xmin,xmax,ymin,ymax [CRS] to [xmin, ymin, xmax, ymax]."""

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

    from . import processing

    for name in names:
        value = parameters.get(name)
        if value is None or value == "":
            continue
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise processing.ProcessingError(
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
    from . import processing

    if not processing.turbo.turbo_enabled():
        return None
    out_val = parameters.get("OUTPUT")
    if not isinstance(out_val, str) or not out_val:
        return None

    fast_res = _dispatch_fast_algorithm(algorithm_id, parameters, out_val)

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
        "parameters_used": {
            key: processing._json_safe(value) for key, value in parameters.items()
        },
        "algorithm": fast_res["algorithm"],
        "algorithm_used": fast_res.get("algorithm_used")
        or fast_res.get("algorithm", {}).get("id"),
    }


def run_qgis_algorithm(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    algorithm_id = str(params.get("algorithm_id") or "").strip()
    if not algorithm_id:
        raise processing.ProcessingError(
            "algorithm_id is required", code="MISSING_PARAMETER"
        )
    raw_parameters = params.get("parameters") or {}
    if not isinstance(raw_parameters, Mapping):
        raise processing.ProcessingError(
            "parameters must be a JSON object", code="INVALID_PARAMETER"
        )

    if algorithm_id == "gismap:workflow":
        from gismap_mcp.qgis_worker import workflow

        return workflow.run_workflow(raw_parameters)
    if algorithm_id == "gismap:batch":
        from gismap_mcp.qgis_worker import workflow

        return workflow.run_batch(raw_parameters)
    from gismap_mcp.qgis_worker.analysis_planner import ANALYSIS_ALGO_ID

    if algorithm_id == ANALYSIS_ALGO_ID:
        from gismap_mcp.qgis_worker import analysis_engine

        return analysis_engine.run_analysis(dict(raw_parameters))

    parameters = {str(key): value for key, value in raw_parameters.items()}

    from qgis.core import QgsApplication

    registry = QgsApplication.processingRegistry()
    algorithm = registry.algorithmById(algorithm_id) if registry is not None else None
    if algorithm is None:
        raise processing.ProcessingError(
            f"Unknown QGIS algorithm: {algorithm_id}",
            code="ALGORITHM_NOT_FOUND",
            details={"algorithm_id": algorithm_id},
        )

    processing._guard_generic_distance_algorithm(algorithm_id, parameters)

    destination_params, destination_names, input_paths, assigned_output = (
        _assign_destination(algorithm, parameters, params)
    )

    prepared_outputs, mem_outputs = _prepare_destinations(
        destination_params, parameters, input_paths
    )

    provider = algorithm.provider()
    provider_id = provider.id() if provider is not None else None
    fast = processing._try_fast_qgis_algorithm(
        algorithm_id, parameters, assigned_output, algorithm.displayName(), provider_id
    )
    if fast is not None:
        return fast

    with processing._temporary_workdir() as workdir:
        qgis_params, temp_out_map = _materialize_parameters(
            parameters, destination_names, mem_outputs, workdir
        )

        run = processing.run_algorithm(algorithm_id, qgis_params)
        _publish_outputs(algorithm_id, run, temp_out_map, prepared_outputs)

    return {
        "algorithm_id": algorithm_id,
        "display_name": algorithm.displayName(),
        "provider": provider_id,
        "outputs": {
            name: processing._summarize_output_value(value)
            if not isinstance(value, dict)
            else value
            for name, value in run.result.items()
        },
        "output_paths": prepared_outputs,
        "assigned_output_parameter": assigned_output,
        "parameters_used": {
            key: processing._json_safe(value) for key, value in parameters.items()
        },
        "algorithm": run.meta(),
    }


def _fast_hillshade(aid, parameters, out_val):
    # gdal:hillshade exposes ALTITUDE/SCALE; native:hillshade calls the
    # same knob V_ANGLE, has no scale parameter and its own defaults.
    from . import processing

    gdal_options = None
    if aid == "native:hillshade":
        default_azimuth, default_altitude = 300.0, 40.0
    else:
        default_azimuth, default_altitude = 315.0, 45.0
        if (
            parameters.get("EXTRA")
            or parameters.get("OPTIONS")
            or parameters.get("CREATION_OPTIONS")
            or int(parameters.get("BAND") or 1) != 1
            or (parameters.get("COMBINED") and parameters.get("MULTIDIRECTIONAL"))
        ):
            return None
        gdal_options = dict(
            computeEdges=bool(parameters.get("COMPUTE_EDGES", False)),
            combined=bool(parameters.get("COMBINED", False)),
            alg="ZevenbergenThorne" if parameters.get("ZEVENBERGEN") else "Horn",
        )
    fast_res = processing.turbo.fast_hillshade(
        parameters.get("INPUT", ""),
        azimuth=processing._numeric_parameter(
            parameters, "AZIMUTH", default=default_azimuth
        ),
        altitude=processing._numeric_parameter(
            parameters, "ALTITUDE", "V_ANGLE", default=default_altitude
        ),
        z_factor=processing._numeric_parameter(parameters, "Z_FACTOR", default=1.0),
        scale=processing._numeric_parameter(parameters, "SCALE", default=1.0),
        multidirectional=bool(parameters.get("MULTIDIRECTIONAL", False)),
        gdal_options=gdal_options,
        output_path=out_val,
    )
    return fast_res


def _dispatch_fast_algorithm(algorithm_id, parameters, out_val):
    from . import processing

    fast_res: dict[str, Any] | None = None
    aid = algorithm_id.lower()
    if aid == "gdal:proximity":
        if (
            int(parameters.get("BAND", 1)) == 1
            and int(parameters.get("UNITS", 0)) in (0, 1)
            and int(parameters.get("DATA_TYPE", 5)) in (5, 6)
        ):
            fast_res = processing.turbo.fast_proximity(
                parameters.get("INPUT", ""),
                out_val,
                values=str(parameters.get("VALUES", "1")),
                units=int(parameters.get("UNITS", 0)),
                max_distance=float(parameters.get("MAX_DISTANCE", 0.0) or 0.0),
            )
    elif aid == "native:fillnodata":
        if (
            int(parameters.get("BAND", 1)) == 1
            and parameters.get("FILL_VALUE") is not None
        ):
            fast_res = processing.turbo.fast_fillnodata(
                parameters.get("INPUT", ""),
                out_val,
                fill_value=float(parameters.get("FILL_VALUE", 0.0)),
            )
    elif aid == "native:countpointsinpolygon":
        if not parameters.get("WEIGHT") and not parameters.get("CLASSFIELD"):
            fast_res = processing.turbo.fast_count_points_in_polygon(
                parameters.get("POLYGONS", ""),
                parameters.get("POINTS", ""),
                out_val,
                field_name=str(parameters.get("FIELD", "NUMPOINTS") or "NUMPOINTS"),
            )
    elif aid == "gdal:rasterize":
        ext = processing._parse_qgis_extent_string(parameters.get("EXTENT"))
        burn = parameters.get("BURN")
        if (
            ext is not None
            and burn is not None
            and not parameters.get("FIELD")
            and int(parameters.get("UNITS", 0)) == 1
            and parameters.get("WIDTH")
            and parameters.get("WIDTH") == parameters.get("HEIGHT")
        ):
            fast_res = processing.turbo.fast_rasterize_vector(
                parameters.get("INPUT", ""),
                out_val,
                extent=ext,
                pixel_size=float(parameters["WIDTH"]),
                burn=float(burn),
                init=float(parameters.get("INIT", 0.0) or 0.0),
                nodata=float(
                    parameters.get("NODATA", 255.0)
                    if parameters.get("NODATA") is not None
                    else 255.0
                ),
                data_type=int(parameters.get("DATA_TYPE", 0)),
            )
    elif aid == "gdal:cliprasterbymasklayer":
        if not bool(parameters.get("CROP_TO_CUTLINE", False)):
            nd = parameters.get("NODATA")
            fast_res = processing.turbo.fast_clip_raster(
                parameters.get("INPUT", ""),
                parameters.get("MASK", ""),
                out_val,
                nodata=float(nd)
                if nd is not None
                else processing.turbo.DEFAULT_RASTER_NODATA,
                crop_to_cutline=False,
            )
    elif aid == "gdal:warpreproject":
        ext = processing._parse_qgis_extent_string(parameters.get("TARGET_EXTENT"))
        fast_res = processing.turbo.fast_warp_raster(
            parameters.get("INPUT", ""),
            out_val,
            source_crs=parameters.get("SOURCE_CRS"),
            target_crs=parameters.get("TARGET_CRS"),
            resampling=int(parameters.get("RESAMPLING", 0) or 0),
            nodata=float(parameters["NODATA"])
            if parameters.get("NODATA") is not None
            else None,
            target_resolution=float(parameters["TARGET_RESOLUTION"])
            if parameters.get("TARGET_RESOLUTION") is not None
            else None,
            target_extent=ext,
            data_type=int(parameters.get("DATA_TYPE", 0) or 0),
        )
    elif aid == "native:slope":
        fast_res = processing.turbo.fast_slope(
            parameters.get("INPUT", ""),
            out_val,
            z_factor=float(parameters.get("Z_FACTOR", 1.0) or 1.0),
        )
    elif aid in {"gdal:hillshade", "native:hillshade"}:
        fast_res = _fast_hillshade(aid, parameters, out_val)
    return fast_res


def _assign_destination(algorithm, parameters, params):
    from . import processing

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
    input_paths = processing._iter_input_strings(
        {
            key: value
            for key, value in parameters.items()
            if key not in destination_names
        }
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
            elif processing.normalised_path(str(current)) != processing.normalised_path(
                str(requested_output)
            ):
                raise processing.ProcessingError(
                    "output_path conflicts with the algorithm's output parameter",
                    code="OUTPUT_PATH_CONFLICT",
                    details={
                        "output_parameter": destination_params[0].name(),
                        "parameter_value": str(current),
                        "output_path": str(requested_output),
                    },
                )
        else:
            raise processing.ProcessingError(
                "This algorithm has multiple output parameters; set them inside "
                "parameters instead of using output_path.",
                code="OUTPUT_PATH_AMBIGUOUS",
                details={"outputs": [p.name() for p in destination_params]},
            )
    return destination_params, destination_names, input_paths, assigned_output


def _prepare_destinations(destination_params, parameters, input_paths):
    from . import processing

    prepared_outputs: list[str] = []
    mem_outputs: dict[str, tuple[str, str]] = {}
    for parameter in destination_params:
        name = parameter.name()
        value = parameters.get(name)
        if value in (None, "", "TEMPORARY_OUTPUT"):
            continue
        if not isinstance(value, str):
            raise processing.ProcessingError(
                f"Output parameter {name} must be a filesystem path",
                code="INVALID_PARAMETER",
            )
        text = str(value)
        if processing.turbo.is_mem_uri(text):
            processing.assert_output_not_input(text, input_paths)
            processing.turbo.STORE.invalidate_path(text)
            suffix = processing._destination_suffix(parameter)
            kind = processing.output_kind_for_suffix(suffix) or "vector"
            mem_outputs[name] = (text, kind)
            prepared_outputs.append(text)
            continue
        if text.startswith("memory:") or "|" in text:
            continue
        suffix = processing._destination_suffix(parameter)
        kind = processing.output_kind_for_suffix(
            Path(text).suffix
        ) or processing.output_kind_for_suffix(suffix)
        if kind is None:
            processing.assert_output_not_input(text, input_paths)
            prepared = Path(text).expanduser().resolve()
            prepared.parent.mkdir(parents=True, exist_ok=True)
            parameters[name] = str(prepared)
            prepared_outputs.append(str(prepared))
            continue
        prepared = processing.prepare_output_path(
            text,
            input_paths=input_paths,
            default_suffix=suffix or processing.VECTOR_OUTPUT_SUFFIX,
            kind=kind,
        )
        parameters[name] = str(prepared)
        prepared_outputs.append(str(prepared))
    return prepared_outputs, mem_outputs


def _algorithm_by_id(registry, synthetic_by_id, algorithm_id):
    from . import processing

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
        raise processing.ProcessingError(
            f"Unknown QGIS algorithm: {algorithm_id}",
            code="ALGORITHM_NOT_FOUND",
            details={"algorithm_id": aid},
        )
    return {
        "query": {"algorithm_id": aid},
        "total_matched": 1,
        "count": 1,
        "algorithms": [
            processing._algorithm_summary(algorithm, include_parameters=True)
        ],
    }


def _materialize_parameters(parameters, destination_names, mem_outputs, workdir):
    from . import processing

    qgis_params = dict(parameters)
    for key, val in list(qgis_params.items()):
        if (
            key not in destination_names
            and isinstance(val, str)
            and processing.turbo.is_mem_uri(val)
        ):
            obj = processing.turbo.STORE.get_mem(val)
            if obj is None:
                raise processing.ProcessingError(
                    f"Virtual layer not found: {val}", code="LAYER_NOT_FOUND"
                )
            k = (
                "raster"
                if isinstance(obj, processing.turbo.MemRaster)
                else "vector"
            )
            qgis_params[key] = str(
                processing.turbo.materialize_to_disk(
                    val, workdir, f"arg_{key}", kind=k
                )
            )
    temp_out_map: dict[str, tuple[str, str, Path]] = {}
    for name, (mem_uri, kind) in mem_outputs.items():
        ext = (
            processing.RASTER_OUTPUT_SUFFIX
            if kind == "raster"
            else processing.VECTOR_OUTPUT_SUFFIX
        )
        disk_tmp = workdir / f"out_{name}{ext}"
        qgis_params[name] = str(disk_tmp)
        temp_out_map[name] = (mem_uri, kind, disk_tmp)
    return qgis_params, temp_out_map


def _publish_outputs(algorithm_id, run, temp_out_map, prepared_outputs):
    from . import processing

    for name, (mem_uri, kind, disk_tmp) in temp_out_map.items():
        processing._ensure_created(disk_tmp, algorithm_id)
        if kind == "raster":
            info = processing.turbo.write_raster_mem_or_disk(
                processing.turbo.load_mem_raster(disk_tmp, cache_file=False),
                mem_uri,
            )
        else:
            info = processing.turbo.write_vector_mem_or_disk(
                processing.turbo.load_mem_vector(disk_tmp, cache_file=False),
                mem_uri,
            )
        run.result[name] = info
    for path in prepared_outputs:
        if not processing.turbo.is_mem_uri(path):
            processing._ensure_created(path, algorithm_id)
