"""Vector projection, repair, buffering, overlay and joins."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping


def _vector_fallback_reason(
    processing,
    input_ref: str | Path,
    *,
    mask_ref: str | Path | None = None,
    end_cap: int = 0,
    join_style: int = 0,
) -> str:
    if not processing.turbo.turbo_enabled():
        return "turbo_disabled_env"
    if not processing.turbo.has_vector_turbo():
        return "missing_turbo_deps"
    if end_cap != 0 or join_style != 0:
        return "non_default_cap_or_join_style"
    if (
        not processing.turbo.is_mem_uri(input_ref)
        and Path(input_ref).suffix.lower() == ".shp"
    ):
        return "shapefile_input"
    if (
        mask_ref is not None
        and not processing.turbo.is_mem_uri(mask_ref)
        and Path(mask_ref).suffix.lower() == ".shp"
    ):
        return "shapefile_input"
    return "fast_path_returned_none"


def _accel_meta(
    processing,
    *,
    used_turbo: bool,
    fallback_reason: str | None = None,
    turbo_applicable: bool = True,
) -> dict[str, Any]:
    fb = None if used_turbo or not turbo_applicable else fallback_reason
    return {
        "turbo_enabled": bool(processing.turbo.turbo_enabled()),
        "turbo_applicable": bool(turbo_applicable),
        "used_turbo": bool(used_turbo),
        "fallback_occurred": bool(turbo_applicable and not used_turbo),
        "fallback_reason": fb,
    }


def reproject_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    input_ref, kind = processing._resolve_input_ref(
        params.get("input_path"), "input_path"
    )
    target = str(params.get("target_crs") or "auto_cgcs2000").strip()

    target_crs, auto_selected, source_crs_info = _projection_target(
        params, input_ref, kind, target
    )

    output, suffix = _projection_output(params, input_ref, kind)

    if kind == "vector" and (
        processing.turbo.is_mem_uri(input_ref)
        or Path(input_ref).suffix.lower() != ".shp"
    ):
        fast = processing.turbo.fast_reproject_vector(
            input_ref, target_crs, output, auto_selected=auto_selected
        )
        if fast is not None:
            return {**fast, "acceleration": _accel_meta(processing, used_turbo=True)}

    resampling_name = str(params.get("resampling", "nearest")).strip().lower()
    resampling_code: int | None = None
    with processing._temporary_workdir() as workdir:
        disk_in = processing.turbo.materialize_to_disk(
            input_ref, workdir, "reproj_in", kind=kind
        )
        disk_out = (
            workdir / f"reproj_out{suffix}"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        if kind == "vector":
            run = processing.run_algorithm(
                "native:reprojectlayer",
                {
                    "INPUT": str(disk_in),
                    "TARGET_CRS": target_crs,
                    "OUTPUT": str(disk_out),
                },
            )
            processing._ensure_created(disk_out, "native:reprojectlayer")
            if processing.turbo.is_mem_uri(output):
                info = processing.turbo.write_vector_mem_or_disk(
                    processing.turbo.load_mem_vector(disk_out, cache_file=False), output
                )
            else:
                info = processing._vector_info(disk_out)
        else:
            resampling_code = processing.enum_index(
                processing.RESAMPLING,
                resampling_name,
                field="resampling",
            )
            run = processing.run_algorithm(
                "gdal:warpreproject",
                {
                    "INPUT": str(disk_in),
                    "TARGET_CRS": target_crs,
                    "RESAMPLING": resampling_code,
                    "OUTPUT": str(disk_out),
                },
            )
            processing._ensure_created(disk_out, "gdal:warpreproject")
            if processing.turbo.is_mem_uri(output):
                info = processing.turbo.write_raster_mem_or_disk(
                    processing.turbo.load_mem_raster(disk_out, cache_file=False), output
                )
            else:
                info = processing._raster_info(disk_out)
        if source_crs_info is None:
            source_crs_info = processing._crs_info(processing._crs_from_path(disk_in))

    payload = {
        **info,
        "output_path": str(output),
        "source_path": str(input_ref),
        "source_crs": source_crs_info,
        "target_crs": target_crs,
        "auto_selected": auto_selected,
        "algorithm": run.meta(),
        "acceleration": _accel_meta(
            processing,
            used_turbo=False,
            fallback_reason=_vector_fallback_reason(processing, input_ref)
            if kind == "vector"
            else None,
            turbo_applicable=(kind == "vector"),
        ),
    }
    if kind == "raster":
        payload["resampling"] = resampling_name
        payload["resampling_code"] = resampling_code
    return payload


def fix_geometries(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    input_path = processing._path(params.get("input_path"), "input_path")
    if processing.classify_extension(input_path) != "vector":
        raise processing.ProcessingError(
            "fix_geometries requires a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_path)},
        )
    output = processing.prepare_output_path(
        params.get("output_path"),
        input_paths=[input_path],
        default_dir=input_path.parent,
        default_stem=processing.layer_stem(input_path, "fixed"),
        default_suffix=processing.VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )
    invalid_before = processing._invalid_geometry_count(input_path)
    run = processing.run_algorithm(
        "native:fixgeometries",
        {"INPUT": str(input_path), "OUTPUT": str(output)},
    )
    processing._ensure_created(output, "native:fixgeometries")
    invalid_after = processing._invalid_geometry_count(output)
    info = processing._vector_info(output)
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
    from . import processing

    input_ref, distance, segments = _buffer_input(params)
    dissolve = bool(params.get("dissolve", False))
    auto_reproject = bool(params.get("auto_reproject", True))
    end_cap = processing.enum_index(
        processing.END_CAP_STYLES,
        params.get("end_cap_style", "round"),
        field="end_cap_style",
    )
    join_style = processing.enum_index(
        processing.JOIN_STYLES, params.get("join_style", "round"), field="join_style"
    )

    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=Path(input_ref).parent
        if not processing.turbo.is_mem_uri(input_ref)
        else None,
        default_stem=processing.layer_stem(input_ref, "buffer")
        if not processing.turbo.is_mem_uri(input_ref)
        else "buffer",
        default_suffix=processing.VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if (
        end_cap == 0
        and join_style == 0
        and (
            processing.turbo.is_mem_uri(input_ref)
            or Path(input_ref).suffix.lower() != ".shp"
        )
    ):
        fast = processing.turbo.fast_buffer_vector(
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
            return {**fast, "acceleration": _accel_meta(processing, used_turbo=True)}

    return _native_buffer(
        params, input_ref, distance, segments, dissolve,
        auto_reproject, end_cap, join_style, output,
    )


def _native_buffer(
    params, input_ref, distance, segments, dissolve,
    auto_reproject, end_cap, join_style, output,
):
    from . import processing

    with processing._temporary_workdir() as workdir:
        disk_in = processing.turbo.materialize_to_disk(
            input_ref, workdir, "buf_in", kind="vector"
        )
        disk_out = (
            workdir / "buf_out.gpkg"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        working, guard, _temporary = processing._guard_projected(
            disk_in,
            action="buffer",
            auto_reproject=auto_reproject,
            workdir=workdir,
            zone_width=int(params.get("zone_width", 3)),
            easting_convention=str(params.get("easting_convention", "zone")),
        )
        run = processing.run_algorithm(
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
        processing._ensure_created(disk_out, "native:buffer")
        area = processing._sum_area(disk_out)
        if processing.turbo.is_mem_uri(output):
            info = processing.turbo.write_vector_mem_or_disk(
                processing.turbo.load_mem_vector(disk_out, cache_file=False), output
            )
        else:
            info = processing._vector_info(disk_out)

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
        "acceleration": _accel_meta(
            processing,
            used_turbo=False,
            fallback_reason=_vector_fallback_reason(
                processing, input_ref, end_cap=end_cap, join_style=join_style
            ),
        ),
    }


def clip_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    input_ref, input_kind = processing._resolve_input_ref(
        params.get("input_path"), "input_path"
    )
    mask_ref, mask_kind = processing._resolve_input_ref(
        params.get("mask_path", params.get("overlay_path")), "mask_path"
    )
    if mask_kind != "vector":
        raise processing.ProcessingError(
            "clip mask must be a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(mask_ref)},
        )
    auto_fix = bool(params.get("auto_fix_geometries", True))

    suffix = (
        processing.RASTER_OUTPUT_SUFFIX
        if input_kind == "raster"
        else processing.VECTOR_OUTPUT_SUFFIX
    )
    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref, mask_ref],
        default_dir=Path(input_ref).parent
        if not processing.turbo.is_mem_uri(input_ref)
        else None,
        default_stem=processing.layer_stem(input_ref, "clip")
        if not processing.turbo.is_mem_uri(input_ref)
        else "clip",
        default_suffix=suffix,
        kind=input_kind,
    )

    if input_kind == "vector" and (
        (
            processing.turbo.is_mem_uri(input_ref)
            or Path(input_ref).suffix.lower() != ".shp"
        )
        and (
            processing.turbo.is_mem_uri(mask_ref)
            or Path(mask_ref).suffix.lower() != ".shp"
        )
    ):
        fast = processing.turbo.fast_clip_vector(
            input_ref, mask_ref, output, auto_fix=auto_fix
        )
        if fast is not None:
            return {**fast, "acceleration": _accel_meta(processing, used_turbo=True)}

    native = _native_clip(input_ref, input_kind, mask_ref, output, suffix, auto_fix)
    native["acceleration"] = _accel_meta(
        processing,
        used_turbo=False,
        fallback_reason=_vector_fallback_reason(
            processing, input_ref, mask_ref=mask_ref
        )
        if input_kind == "vector"
        else None,
        turbo_applicable=(input_kind == "vector"),
    )
    return native


def overlay_layers(params: Mapping[str, Any]) -> dict[str, Any]:
    from . import processing

    input_path, operation, overlay_resolved, auto_fix, dissolve_fields, output = (
        _overlay_inputs(params)
    )

    input_crs = processing._crs_from_path(input_path)
    reports: list[dict[str, Any]] = []
    alignment: dict[str, Any] = {"changed": False}

    with processing._temporary_workdir() as workdir:
        fixed_input, report, _temp = processing._fix_if_needed(
            input_path, auto_fix=auto_fix, workdir=workdir, label="input"
        )
        reports.append(report)
        working_overlay = None
        if overlay_resolved is not None:
            aligned_overlay, alignment, _temp2 = processing._align_vector(
                overlay_resolved, input_crs, workdir=workdir, label="overlay"
            )
            working_overlay, report, _temp3 = processing._fix_if_needed(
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
            run = processing.run_algorithm(algorithm_id, algorithm_params)
        except processing.ProcessingError as exc:
            message = str(exc).lower()
            repaired = any(report.get("repaired") for report in reports)
            if auto_fix and not repaired and (
                "invalid geometry" in message or "geos exception" in message
            ):
                # Recovery path: some datasets report valid but still trip GEOS.
                fixed_input, report, _temp4 = processing._fix_if_needed(
                    input_path, auto_fix=True, workdir=workdir, label="input_retry"
                )
                reports.append(report)
                processing._remove_dataset(output)
                algorithm_params["INPUT"] = fixed_input
                if overlay_resolved is not None:
                    aligned_overlay, alignment, _temp5 = processing._align_vector(
                        overlay_resolved,
                        input_crs,
                        workdir=workdir,
                        label="overlay_retry",
                    )
                    working_overlay, report, _temp6 = processing._fix_if_needed(
                        aligned_overlay,
                        auto_fix=True,
                        workdir=workdir,
                        label="overlay_retry",
                    )
                    reports.append(report)
                    algorithm_params["OVERLAY"] = working_overlay
                run = processing.run_algorithm(algorithm_id, algorithm_params)
            else:
                raise

    processing._ensure_created(output, algorithm_id)
    info = processing._vector_info(output)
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
    from . import processing

    input_path = processing._path(params.get("input_path"), "input_path")
    join_path = processing._path(params.get("join_path"), "join_path")
    for label, path in (("input_path", input_path), ("join_path", join_path)):
        if processing.classify_extension(path) != "vector":
            raise processing.ProcessingError(
                f"{label} must be a vector layer",
                code="WRONG_LAYER_TYPE",
                details={"path": str(path)},
            )

    predicate = params.get("predicate", "intersects")
    predicates = processing.predicate_indices(
        predicate if isinstance(predicate, (list, tuple)) else [predicate]
    )
    join_method = processing.join_type_index(params.get("join_type", "one_to_many"))
    fields_to_copy = params.get("fields_to_copy")
    if fields_to_copy is not None:
        fields_to_copy = [str(value) for value in fields_to_copy]
    prefix = str(params.get("prefix", "joined_"))
    discard_nonmatching = bool(params.get("discard_nonmatching", False))

    output = processing.prepare_output_path(
        params.get("output_path"),
        input_paths=[input_path, join_path],
        default_dir=input_path.parent,
        default_stem=processing.layer_stem(input_path, "join"),
        default_suffix=processing.VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )

    if fields_to_copy:
        join_layer = processing._open_vector(join_path)
        try:
            available = {field.name() for field in join_layer.fields()}
        finally:
            del join_layer
        missing = [name for name in fields_to_copy if name not in available]
        if missing:
            raise processing.ProcessingError(
                f"fields_to_copy not present in join layer: {missing}",
                code="INVALID_FIELD",
                details={"missing": missing, "available": sorted(available)},
            )

    input_crs = processing._crs_from_path(input_path)
    with processing._temporary_workdir() as workdir:
        aligned_join, alignment, _temp = processing._align_vector(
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
        run = processing.run_algorithm(
            "native:joinattributesbylocation", algorithm_params
        )

    processing._ensure_created(output, "native:joinattributesbylocation")
    info = processing._vector_info(output)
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


def _projection_target(params, input_ref, kind, target):
    from . import processing

    auto_selected = None
    source_crs_info: dict[str, Any] | None = None
    if target.lower() == "auto_cgcs2000":
        if (
            kind == "vector"
            and not processing.turbo.is_mem_uri(input_ref)
            and Path(input_ref).suffix.lower() != ".shp"
            and processing.turbo.turbo_enabled()
            and processing.turbo.has_vector_turbo()
        ):
            mem_vec = processing.turbo.load_mem_vector(input_ref)
            gdf = mem_vec.gdf
            if gdf.crs is None:
                lonlat_bbox = mem_vec.bbox
            elif gdf.crs.is_geographic:
                lonlat_bbox = mem_vec.bbox
            else:
                b = gdf.to_crs("EPSG:4326").total_bounds
                lonlat_bbox = (
                    [float(b[0]), float(b[1]), float(b[2]), float(b[3])]
                    if all(math.isfinite(float(v)) for v in b)
                    else None
                )
            source_crs_info = processing.turbo._crs_meta_from_gdf(gdf, mem_vec.authid)
        elif processing.turbo.is_mem_uri(input_ref) and kind == "vector":
            mem_vec = processing.turbo.load_mem_vector(input_ref)
            gdf = mem_vec.gdf
            if gdf.crs is not None and not gdf.crs.is_geographic:
                b = gdf.to_crs("EPSG:4326").total_bounds
                lonlat_bbox = [float(b[0]), float(b[1]), float(b[2]), float(b[3])]
            else:
                lonlat_bbox = mem_vec.bbox
            source_crs_info = processing.turbo._crs_meta_from_gdf(gdf, mem_vec.authid)
        else:
            with processing._temporary_workdir() as tmp_w:
                disk_in = processing.turbo.materialize_to_disk(
                    input_ref, tmp_w, "in", kind=kind
                )
                layer = (
                    processing._open_vector(disk_in)
                    if kind == "vector"
                    else processing._open_raster(disk_in)
                )
                try:
                    lonlat_bbox = processing._extent_in_lonlat(layer)
                    source_crs_info = processing._crs_info(layer.crs())
                finally:
                    del layer
        recommendation = processing.recommend_projected_crs(
            lonlat_bbox,
            zone_width=int(params.get("zone_width", 3)),
            easting_convention=str(params.get("easting_convention", "zone")),
        )
        if recommendation is None:
            raise processing.ProcessingError(
                "auto_cgcs2000 could not determine a projection from the dataset "
                "extent. Provide target_crs explicitly.",
                code="AUTOMATIC_CRS_UNAVAILABLE",
                details={"path": str(input_ref), "bbox_lonlat": lonlat_bbox},
            )
        target_crs = recommendation["authid"]
        auto_selected = recommendation
    else:
        target_crs = processing._target_crs(target).authid() or target
    return target_crs, auto_selected, source_crs_info


def _overlay_inputs(params):
    from . import processing

    input_path = processing._path(params.get("input_path"), "input_path")
    if processing.classify_extension(input_path) != "vector":
        raise processing.ProcessingError(
            "overlay_layers requires vector inputs",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_path)},
        )
    operation = str(params.get("operation", "intersection")).strip().lower()
    if operation not in {"intersection", "union", "difference", "dissolve"}:
        raise processing.ProcessingError(
            f"Unsupported operation: {operation}",
            code="INVALID_PARAMETER",
            details={"supported": ["intersection", "union", "difference", "dissolve"]},
        )
    overlay_resolved = None
    if operation != "dissolve":
        overlay_resolved = processing._path(
            params.get("overlay_path", params.get("overlay_input")), "overlay_path"
        )
        if processing.classify_extension(overlay_resolved) != "vector":
            raise processing.ProcessingError(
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

    output = processing.prepare_output_path(
        params.get("output_path"),
        input_paths=[p for p in (input_path, overlay_resolved) if p is not None],
        default_dir=input_path.parent,
        default_stem=processing.layer_stem(input_path, operation),
        default_suffix=processing.VECTOR_OUTPUT_SUFFIX,
        kind="vector",
    )
    return input_path, operation, overlay_resolved, auto_fix, dissolve_fields, output


def _projection_output(params, input_ref, kind):
    from . import processing

    suffix = (
        processing.VECTOR_OUTPUT_SUFFIX
        if kind == "vector"
        else processing.RASTER_OUTPUT_SUFFIX
    )
    default_dir = (
        Path(input_ref).parent if not processing.turbo.is_mem_uri(input_ref) else None
    )
    default_stem = (
        processing.layer_stem(input_ref, "reprojected")
        if not processing.turbo.is_mem_uri(input_ref)
        else "reprojected"
    )
    output = processing._prepare_output_ref(
        params.get("output_path"),
        input_paths=[input_ref],
        default_dir=default_dir,
        default_stem=default_stem,
        default_suffix=suffix,
        kind=kind,
    )
    return output, suffix


def _buffer_input(params):
    from . import processing

    input_ref, kind = processing._resolve_input_ref(
        params.get("input_path"), "input_path"
    )
    if kind != "vector":
        raise processing.ProcessingError(
            "buffer_layer requires a vector layer",
            code="WRONG_LAYER_TYPE",
            details={"path": str(input_ref)},
        )
    try:
        distance = float(params.get("distance_m", params.get("distance", 1000.0)))
    except (TypeError, ValueError) as exc:
        raise processing.ProcessingError(
            "distance_m must be a number", code="INVALID_PARAMETER"
        ) from exc
    if not math.isfinite(distance) or distance <= 0:
        raise processing.ProcessingError(
            "distance_m must be a positive finite number", code="INVALID_PARAMETER"
        )
    segments = int(params.get("segments", 5))
    if segments < 1 or segments > 100:
        raise processing.ProcessingError(
            "segments must be between 1 and 100", code="INVALID_PARAMETER"
        )
    return input_ref, distance, segments


def _native_clip(input_ref, input_kind, mask_ref, output, suffix, auto_fix):
    from . import processing

    with processing._temporary_workdir() as workdir:
        disk_in = processing.turbo.materialize_to_disk(
            input_ref, workdir, "clip_in", kind=input_kind
        )
        disk_mask = processing.turbo.materialize_to_disk(
            mask_ref, workdir, "clip_mask_in", kind="vector"
        )
        disk_out = (
            workdir / f"clip_out{suffix}"
            if processing.turbo.is_mem_uri(output)
            else Path(output)
        )
        source_crs = processing._crs_from_path(disk_in)
        aligned_mask, alignment, _temp_mask = processing._align_vector(
            disk_mask, source_crs, workdir=workdir, label="clip_mask"
        )
        fixed_mask, mask_report, _temp_fixed = processing._fix_if_needed(
            aligned_mask, auto_fix=auto_fix, workdir=workdir, label="clip_mask"
        )
        input_report: dict[str, Any] | None = None
        source_for_clip = str(disk_in)
        if input_kind == "vector":
            source_for_clip, input_report, _temp_input = processing._fix_if_needed(
                disk_in, auto_fix=auto_fix, workdir=workdir, label="clip_input"
            )
            algorithm_id = "native:clip"
            run = processing.run_algorithm(
                algorithm_id,
                {
                    "INPUT": source_for_clip,
                    "OVERLAY": fixed_mask,
                    "OUTPUT": str(disk_out),
                },
            )
        else:
            algorithm_id = "gdal:cliprasterbymasklayer"
            run = processing.run_algorithm(
                algorithm_id,
                {
                    "INPUT": str(disk_in),
                    "MASK": fixed_mask,
                    "CROP_TO_CUTLINE": True,
                    "KEEP_RESOLUTION": True,
                    "OUTPUT": str(disk_out),
                },
            )

        processing._ensure_created(disk_out, algorithm_id)
        if processing.turbo.is_mem_uri(output):
            if input_kind == "vector":
                info = processing.turbo.write_vector_mem_or_disk(
                    processing.turbo.load_mem_vector(disk_out, cache_file=False), output
                )
            else:
                info = processing.turbo.write_raster_mem_or_disk(
                    processing.turbo.load_mem_raster(disk_out, cache_file=False), output
                )
        else:
            info = (
                processing._vector_info(disk_out)
                if input_kind == "vector"
                else processing._raster_info(disk_out)
            )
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
