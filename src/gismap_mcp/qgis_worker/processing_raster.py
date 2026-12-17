"""Density, zonal statistics and raster algebra handlers."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


def _aligned_raw_density(
    source, output, extent, pixel_size, radius, kernel, weight_field, fill
):
    """Evaluate the raw kernel directly because QGIS heatmaps lack a target grid."""
    from qgis.core import QgsWkbTypes

    from . import processing

    started = time.perf_counter()
    layer = processing._open_vector(source)
    if layer.geometryType() != QgsWkbTypes.PointGeometry:
        raise processing.ProcessingError(
            "Expected point features", code="WRONG_LAYER_TYPE"
        )
    xmin, ymin, xmax, ymax = extent
    width = math.ceil((xmax - xmin) / pixel_size)
    height = math.ceil((ymax - ymin) / pixel_size)
    if width * height > 25_000_000:
        raise processing.ProcessingError(
            "Use a coarser pixel_size or smaller KDE extent", code="INVALID_PARAMETER"
        )
    cols, rows, weights = [], [], []
    for feature in layer.getFeatures():
        geom = feature.geometry()
        if geom.isEmpty():
            continue
        weight = float(feature[weight_field] or 0) if weight_field else 1
        for point in geom.vertices():
            cols.append((point.x() - xmin) / pixel_size - .5)
            rows.append((ymax - point.y()) / pixel_size - .5)
            weights.append(weight)
    if not cols:
        raise processing.ProcessingError(
            "No points available for KDE", code="INVALID_PARAMETER"
        )
    density, uncovered = processing.turbo._window_kde(
        cols, rows, weights, width, height, radius / pixel_size, kernel
    )
    density[uncovered] = 0 if fill else processing.turbo.DEFAULT_RASTER_NODATA
    raster = processing.turbo.MemRaster(
        density, (xmin, pixel_size, 0, ymax, 0, -pixel_size),
        layer.crs().toWkt(), layer.crs().authid(),
    )
    info = processing.turbo.write_raster_mem_or_disk(raster, output)
    return info, dict(
        id="gismap:window_kde",
        elapsed_seconds=round(time.perf_counter() - started, 4),
        messages=[],
        warnings=[],
        errors=[],
    )


@dataclass(frozen=True)
class _DensityOptions:
    radius: float
    pixel_size: float
    kernel: int
    output_value: int
    weight_field: Any
    extent: Sequence[float] | None
    fill_nodata: bool
    auto_reproject: bool
    zone_width: int
    easting_convention: str


def kernel_density(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    input_ref, in_kind = processing._resolve_input_ref(
        params.get("input_path"), "input_path"
    )
    if in_kind != "vector":
        raise processing.ProcessingError(
            "kernel_density requires a vector point layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_ref)},
        )
    try:
        radius = float(params.get("radius", params.get("radius_m", 1000.0)))
        pixel_size = float(params.get("pixel_size", 100.0))
    except (TypeError, ValueError) as exc:
        raise processing.ProcessingError(
            "radius and pixel_size must be numeric", code="INVALID_PARAMETER"
        ) from exc
    if (
        radius <= 0
        or pixel_size <= 0
        or not math.isfinite(radius)
        or not math.isfinite(pixel_size)
    ):
        raise processing.ProcessingError(
            "radius and pixel_size must be positive finite numbers",
            code="INVALID_PARAMETER",
        )
    auto_reproject = bool(params.get("auto_reproject", True))
    kernel = processing.enum_index(
        processing.KERNELS, params.get("kernel", "quartic"), field="kernel"
    )
    output_value = processing.enum_index(
        processing.OUTPUT_VALUES,
        params.get("output_value", "raw"),
        field="output_value",
    )
    weight_field = params.get("weight_field")
    extent = processing.normalise_extent(params.get("extent"))
    fill_nodata = bool(params.get("fill_nodata", False))
    if extent is not None and output_value != 0:
        raise processing.ProcessingError(
            "Explicit KDE extents require raw output", code="INVALID_PARAMETER"
        )

    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=Path(input_ref).parent
        if not processing.turbo.is_mem_uri(input_ref)
        else None,
        default_stem=processing.layer_stem(input_ref, "kde")
        if not processing.turbo.is_mem_uri(input_ref)
        else "kde",
        default_suffix=processing.RASTER_OUTPUT_SUFFIX,
        kind="raster",
    )

    zone_width = int(params.get("zone_width", 3))
    easting_convention = str(params.get("easting_convention", "zone"))
    options = _DensityOptions(
        radius=radius,
        pixel_size=pixel_size,
        kernel=kernel,
        output_value=output_value,
        weight_field=weight_field,
        extent=extent,
        fill_nodata=fill_nodata,
        auto_reproject=auto_reproject,
        zone_width=zone_width,
        easting_convention=easting_convention,
    )
    fast = _try_fast_density(params, input_ref, output, options)
    if fast is not None:
        return fast
    return _native_density(params, input_ref, output, options)


def zonal_statistics(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    polygon_ref, poly_kind = processing._resolve_input_ref(
        params.get("polygon_path", params.get("input_path")), "polygon_path"
    )
    raster_ref, ras_kind = processing._resolve_input_ref(
        params.get("raster_path"), "raster_path"
    )
    if poly_kind != "vector":
        raise processing.ProcessingError(
            "polygon_path must be a vector layer", code="WRONG_LAYER_TYPE"
        )
    if ras_kind != "raster":
        raise processing.ProcessingError(
            "raster_path must be a raster layer", code="WRONG_LAYER_TYPE"
        )
    try:
        band = int(params.get("band", 1))
    except (TypeError, ValueError) as exc:
        raise processing.ProcessingError(
            "band must be an integer", code="INVALID_PARAMETER"
        ) from exc
    if band < 1:
        raise processing.ProcessingError("band must be >= 1", code="INVALID_PARAMETER")
    requested_statistics = params.get("statistics")
    stats = processing.statistics_indices(requested_statistics)
    labels = processing.statistics_labels(requested_statistics)
    prefix = str(params.get("column_prefix", "z_"))

    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[polygon_ref, raster_ref],
        default_dir=Path(polygon_ref).parent
        if not processing.turbo.is_mem_uri(polygon_ref)
        else None,
        default_stem=processing.layer_stem(polygon_ref, "zonal")
        if not processing.turbo.is_mem_uri(polygon_ref)
        else "zonal",
        default_suffix=processing.VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if processing.turbo.is_mem_uri(raster_ref):
        band_count = 1
    else:
        raster_layer = processing._open_raster(raster_ref)
        try:
            band_count = int(raster_layer.bandCount())
        finally:
            del raster_layer
    if band > band_count:
        raise processing.ProcessingError(
            f"band {band} does not exist (raster has {band_count} band(s))",
            code="INVALID_BAND",
            details={
                "band": band,
                "band_count": band_count,
                "raster_path": str(raster_ref),
            },
        )

    if band == 1 and (
        processing.turbo.is_mem_uri(polygon_ref)
        or Path(polygon_ref).suffix.lower() != ".shp"
    ):
        fast = processing.turbo.fast_zonal_statistics(
            polygon_ref, raster_ref, output, statistics=labels, prefix=prefix
        )
        if fast is not None:
            return {
                **fast,
                "acceleration": {
                    "turbo_enabled": bool(processing.turbo.turbo_enabled()),
                    "turbo_applicable": True,
                    "used_turbo": True,
                    "fallback_occurred": False,
                    "fallback_reason": None,
                },
            }

    fallback_reason = _zonal_fallback_reason(
        processing, polygon_ref, band=band, labels=labels
    )
    native = _native_zonal_statistics(
        polygon_ref, raster_ref, output, band, prefix, stats, labels
    )
    native["acceleration"] = {
        "turbo_enabled": bool(processing.turbo.turbo_enabled()),
        "turbo_applicable": True,
        "used_turbo": False,
        "fallback_occurred": True,
        "fallback_reason": fallback_reason,
    }
    return native


def _zonal_fallback_reason(processing, polygon_ref, *, band: int, labels) -> str:
    if not processing.turbo.turbo_enabled():
        return "turbo_disabled_env"
    if band != 1:
        return "band_not_1"
    if (
        not processing.turbo.is_mem_uri(polygon_ref)
        and Path(polygon_ref).suffix.lower() == ".shp"
    ):
        return "shapefile_input"
    if not (
        processing.turbo.has_vector_turbo() and processing.turbo.has_numpy_gdal()
    ):
        return "missing_turbo_deps"
    if not set(labels).issubset(
        {"count", "sum", "mean", "median", "stdev", "min", "max"}
    ):
        return "unsupported_statistics_for_turbo"
    return "crs_mismatch_or_unrasterizable_zones"


def _resolve_raster_layers(raw_layers: Any) -> list[tuple[str, str | Path]]:
    from . import processing

    if isinstance(raw_layers, Mapping):
        resolved: list[tuple[str, str | Path]] = []
        for key, value in raw_layers.items():
            ref, kind = processing._resolve_input_ref(value, f"layers[{key}]")
            if kind != "raster":
                raise processing.ProcessingError(
                    f"layers[{key}] is not a raster",
                    code="WRONG_LAYER_TYPE",
                    details={"path": str(ref)},
                )
            resolved.append((str(key), ref))
        return resolved
    if isinstance(raw_layers, (list, tuple)) and raw_layers:
        resolved_list: list[tuple[str, str | Path]] = []
        for value in raw_layers:
            ref, kind = processing._resolve_input_ref(value, "layers")
            if kind != "raster":
                raise processing.ProcessingError(
                    f"layers entry is not a raster: {ref}",
                    code="WRONG_LAYER_TYPE",
                    details={"path": str(ref)},
                )
            name = (
                str(value).rsplit("/", 1)[-1]
                if processing.turbo.is_mem_uri(value)
                else Path(str(value)).stem
            )
            resolved_list.append((name, ref))
        return resolved_list
    raise processing.ProcessingError(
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
    from . import processing

    ordered = processing._resolve_raster_layers(params.get("layers"))
    expression = params.get("expression")
    if not expression or not str(expression).strip():
        raise processing.ProcessingError(
            "expression is required", code="MISSING_PARAMETER"
        )
    raw_expression = str(expression)
    expression = processing.normalize_raster_expression(raw_expression)

    first_ref = ordered[0][1]
    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[path for _, path in ordered],
        default_dir=Path(first_ref).parent
        if not processing.turbo.is_mem_uri(first_ref)
        else None,
        default_stem="raster_calculator",
        default_suffix=processing.RASTER_OUTPUT_SUFFIX,
        kind="raster",
    )
    extent = processing.normalise_extent(params.get("extent"))
    cell_size_value = params.get("cell_size")
    if cell_size_value is not None and str(cell_size_value).strip() != "":
        cell_size: float | None = float(cell_size_value)
        if cell_size <= 0 or not math.isfinite(cell_size):
            raise processing.ProcessingError(
                "cell_size must be a positive finite number", code="INVALID_PARAMETER"
            )
    else:
        cell_size = None
    crs_authid = None
    if params.get("crs"):
        crs_authid = processing._target_crs(str(params.get("crs"))).authid() or str(
            params.get("crs")
        )

    fast = processing.turbo.fast_raster_calculator(
        ordered,
        raw_expression,
        output,
        extent=extent,
        cell_size=cell_size,
        crs_authid=crs_authid,
    )
    if fast is not None:
        return fast

    return _native_calculator(
        ordered, output, expression, extent, cell_size, crs_authid
    )


def _try_fast_density(params, input_ref, output, options: _DensityOptions):
    from . import processing

    if (
        processing.turbo.turbo_enabled()
        and processing.turbo.has_vector_turbo()
        and processing.turbo.has_scipy()
        and (
            processing.turbo.is_mem_uri(input_ref)
            or Path(input_ref).suffix.lower() != ".shp"
        )
    ):
        try:
            mem_in = processing.turbo.load_mem_vector(input_ref)
            gdf = mem_in.gdf
            if (
                gdf.crs is not None and gdf.crs.isValid()
                if hasattr(gdf.crs, "isValid")
                else gdf.crs is not None
            ):
                plan, guard, orig_crs = _density_guard(mem_in, options)
                kde_in_ref: str | Path = input_ref
                temp_mem_uri: str | None = None
                if plan["action"] == "reproject":
                    target_auth = plan["recommended"]["authid"]
                    proj_gdf = gdf.to_crs(target_auth)
                    temp_mem_uri = (
                        f"{processing.turbo.MEM_PREFIX}kde_guard_{id(proj_gdf)}"
                    )
                    processing.turbo.STORE.put_mem(
                        temp_mem_uri,
                        processing.turbo.MemVector(
                            gdf=proj_gdf,
                            authid=target_auth,
                            geometry_type=mem_in.geometry_type,
                        ),
                    )
                    kde_in_ref = temp_mem_uri
                    guard["auto_reprojected"] = True
                    guard["applied_crs"] = processing.turbo._crs_meta_from_gdf(
                        proj_gdf, target_auth
                    )
                    avail_fields = set(proj_gdf.columns)
                else:
                    guard["applied_crs"] = orig_crs
                    avail_fields = set(gdf.columns)
                if (
                    options.weight_field
                    and str(options.weight_field) not in avail_fields
                ):
                    if temp_mem_uri:
                        processing.turbo.STORE.delete_mem(temp_mem_uri)
                    raise processing.ProcessingError(
                        f"weight_field '{options.weight_field}' "
                        "is not present in the layer",
                        code="INVALID_FIELD",
                        details={
                            "field": str(options.weight_field),
                            "available": sorted(avail_fields),
                        },
                    )
                try:
                    fast = processing.turbo.fast_kernel_density(
                        kde_in_ref,
                        output,
                        radius=options.radius,
                        pixel_size=options.pixel_size,
                        kernel_index=options.kernel,
                        output_value_index=options.output_value,
                        weight_field=str(options.weight_field)
                        if options.weight_field
                        else None,
                        extent=options.extent,
                        fill_nodata=options.fill_nodata,
                    )
                finally:
                    if temp_mem_uri:
                        processing.turbo.STORE.delete_mem(temp_mem_uri)
                if fast is not None:
                    return {
                        **fast,
                        "source_path": str(input_ref),
                        "weight_field": options.weight_field,
                        "kernel": params.get("kernel", "quartic"),
                        "output_value": params.get("output_value", "raw"),
                        "distance_unit": (fast.get("crs") or {}).get("map_units"),
                        "crs_guard": guard,
                    }
        except processing.ProcessingError:
            raise
        except Exception:
            pass
    return None


def _native_density(params, input_ref, output, options: _DensityOptions):
    from . import processing

    with processing._temporary_workdir() as workdir:
        disk_in = processing.turbo.materialize_to_disk(
            input_ref, workdir, "kde_in", kind="vector"
        )
        disk_out = (
            workdir / "kde_out.tif"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        working, guard, _temp = processing._guard_projected(
            disk_in,
            action="kde",
            auto_reproject=options.auto_reproject,
            workdir=workdir,
            zone_width=options.zone_width,
            easting_convention=options.easting_convention,
        )
        if options.weight_field:
            layer = processing._open_vector(working)
            try:
                field_names = {field.name() for field in layer.fields()}
            finally:
                del layer
            if str(options.weight_field) not in field_names:
                raise processing.ProcessingError(
                    f"weight_field '{options.weight_field}' "
                    "is not present in the layer",
                    code="INVALID_FIELD",
                    details={
                        "field": str(options.weight_field),
                        "available": sorted(field_names),
                    },
                )
        algorithm_params: dict[str, Any] = {
            "INPUT": working,
            "RADIUS": options.radius,
            "PIXEL_SIZE": options.pixel_size,
            "KERNEL": options.kernel,
            "OUTPUT_VALUE": options.output_value,
            "OUTPUT": str(disk_out),
        }
        if options.weight_field:
            algorithm_params["WEIGHT_FIELD"] = str(options.weight_field)
        if options.extent is not None:
            info, algorithm = processing._aligned_raw_density(
                working,
                output,
                options.extent,
                options.pixel_size,
                options.radius,
                options.kernel,
                options.weight_field,
                options.fill_nodata,
            )
        else:
            run = processing.run_algorithm(
                "qgis:heatmapkerneldensityestimation", algorithm_params
            )
            algorithm = run.meta()
            processing._ensure_created(disk_out, "qgis:heatmapkerneldensityestimation")
            if options.fill_nodata:
                from osgeo import gdal

                with processing.turbo.GDAL_IO_LOCK:
                    dataset = gdal.Open(str(disk_out), gdal.GA_Update)
                    band = dataset.GetRasterBand(1)
                    nodata = band.GetNoDataValue()
                    if nodata is not None:
                        for row in range(0, band.YSize, 256):
                            values = band.ReadAsArray(
                                0, row, band.XSize, min(256, band.YSize - row)
                            )
                            values[values == nodata] = 0
                            band.WriteArray(values, 0, row)
                    band = dataset = None
            if processing.turbo.is_mem_uri(output):
                info = processing.turbo.write_raster_mem_or_disk(
                    processing.turbo.load_mem_raster(disk_out, cache_file=False), output
                )
            else:
                info = processing._raster_info(disk_out)
    return {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "radius": options.radius,
        "pixel_size": options.pixel_size,
        "weight_field": options.weight_field,
        "kernel": params.get("kernel", "quartic"),
        "output_value": params.get("output_value", "raw"),
        "distance_unit": (info.get("crs") or {}).get("map_units"),
        "crs_guard": guard,
        "algorithm": algorithm,
    }


def _native_calculator(ordered, output, expression, extent, cell_size, crs_authid):
    from qgis.core import QgsProject, QgsRasterLayer

    from . import processing

    with processing._temporary_workdir() as workdir:
        disk_ordered = [
            (
                alias,
                processing.turbo.materialize_to_disk(
                    ref, workdir, f"rc_{idx}", kind="raster"
                ),
            )
            for idx, (alias, ref) in enumerate(ordered)
        ]
        disk_out = (
            workdir / "rc_out.tif"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        with processing.turbo.QT_SINGLETON_LOCK:
            project = QgsProject.instance()
            added: list[str] = []
            layer_objects = []
            try:
                for alias, path in disk_ordered:
                    layer = QgsRasterLayer(str(path), alias, "gdal")
                    if not layer.isValid():
                        raise processing.ProcessingError(
                            f"Could not load raster layer: {path}",
                            code="LAYER_LOAD_ERROR",
                            details={"path": str(path)},
                        )
                    project.addMapLayer(layer)
                    added.append(layer.id())
                    layer_objects.append(layer)

                extent_value = processing._extent_argument(extent)
                native_expression = processing.quote_expression_for_native(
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
                    run = processing.run_algorithm(algorithm_id, algorithm_params)
                except processing.ProcessingError:
                    algorithm_id, run = _fallback_calculator(
                        cell_size, layer_objects, expression, disk_ordered,
                        disk_out, extent_value, crs_authid,
                    )
            finally:
                for layer_id in added:
                    try:
                        project.removeMapLayer(layer_id)
                    except Exception:
                        pass
                for layer in layer_objects:
                    del layer

        processing._ensure_created(disk_out, algorithm_id)
        if processing.turbo.is_mem_uri(output):
            info = processing.turbo.write_raster_mem_or_disk(
                processing.turbo.load_mem_raster(disk_out, cache_file=False), output
            )
        else:
            info = processing._raster_info(disk_out)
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


def _native_zonal_statistics(
    polygon_ref, raster_ref, output, band, prefix, stats, labels
):
    from . import processing

    with processing._temporary_workdir() as workdir:
        disk_poly = processing.turbo.materialize_to_disk(
            polygon_ref, workdir, "zonal_poly", kind="vector"
        )
        disk_ras = processing.turbo.materialize_to_disk(
            raster_ref, workdir, "zonal_ras", kind="raster"
        )
        disk_out = (
            workdir / "zonal_out.gpkg"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        polygon_crs = processing._crs_from_path(disk_poly)
        aligned_raster, alignment, _temp = processing._align_raster(
            disk_ras, polygon_crs, workdir=workdir, label="zonal_raster"
        )
        run = processing.run_algorithm(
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
        processing._ensure_created(disk_out, "native:zonalstatisticsfb")
        if processing.turbo.is_mem_uri(output):
            info = processing.turbo.write_vector_mem_or_disk(
                processing.turbo.load_mem_vector(disk_out, cache_file=False), output
            )
        else:
            info = processing._vector_info(disk_out)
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


def _density_guard(mem_in, options):
    from . import processing

    gdf = mem_in.gdf
    is_geo = bool(gdf.crs.is_geographic)
    bbox_ll = mem_in.bbox
    plan = processing.geographic_guard_plan(
        is_geo,
        bbox_ll,
        auto_reproject=options.auto_reproject,
        zone_width=options.zone_width,
        easting_convention=options.easting_convention,
    )
    orig_crs = processing.turbo._crs_meta_from_gdf(gdf, mem_in.authid)
    guard = {
        "action": "kde",
        "was_geographic": plan.get("was_geographic"),
        "auto_reprojected": False,
        "original_crs": orig_crs,
        "recommendation": plan.get("recommended"),
    }
    if plan["action"] == "error":
        raise processing.ProcessingError(
            plan["message"],
            code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
            details={
                **guard,
                "recommended_authid": (plan.get("recommended") or {}).get(
                    "authid"
                ),
                "suggestion": (
                    "Use reproject_layer with target_crs='auto_cgcs2000' "
                    "or set auto_reproject=True."
                ),
            },
        )
    return plan, guard, orig_crs


def _fallback_calculator(
    cell_size, layer_objects, expression, disk_ordered, disk_out, extent_value,
    crs_authid,
):
    from . import processing

    fallback_size = cell_size
    if fallback_size is None:
        try:
            fallback_size = float(
                layer_objects[0].rasterUnitsPerPixelX()
            )
        except Exception:
            fallback_size = 1.0
    fallback_expression = expression
    for alias, path in disk_ordered:
        stem = Path(path).stem
        if alias != stem:
            fallback_expression = fallback_expression.replace(
                f"{alias}@", f"{stem}@"
            )
    processing._remove_dataset(disk_out)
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
    run = processing.run_algorithm(algorithm_id, fallback_params)
    return algorithm_id, run
