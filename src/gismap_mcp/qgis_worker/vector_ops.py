"""Shapely and Pyogrio operations over the shared worker dataset store."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from .turbo_runtime import (
    GDAL_IO_LOCK,
    MemVector,
    _crs_meta_from_gdf,
    has_vector_turbo,
    is_mem_uri,
    load_mem_vector,
    turbo_enabled,
    write_vector_mem_or_disk,
)


def fast_invalid_geometry_count(path: str | os.PathLike[str]) -> int | None:
    """Count invalid or null geometries in C using Shapely/Pyogrio (~15-25x faster)."""

    if not turbo_enabled() or not has_vector_turbo():
        return None
    try:
        import pyogrio
        import shapely

        if is_mem_uri(path):
            gdf = load_mem_vector(str(path)).gdf
        else:
            # Read only geometry column (zero attribute decoding)
            with GDAL_IO_LOCK:
                gdf = pyogrio.read_dataframe(str(path), columns=[])
        if len(gdf) == 0:
            return 0
        geoms = gdf.geometry.values
        is_null = shapely.is_missing(geoms) | shapely.is_empty(geoms)
        valid = shapely.is_valid(geoms)
        return int((is_null | (~valid)).sum())
    except Exception:
        return None


def _clip_gdf_with_mask(gdf: Any, mask_gdf: Any) -> Any:
    import geopandas as gpd
    import shapely

    if len(gdf) == 0 or len(mask_gdf) == 0:
        return gdf.iloc[0:0].copy()

    mask_geoms = mask_gdf.geometry.values
    mask_geom = (
        shapely.union_all(mask_geoms)
        if len(mask_geoms) > 1
        else shapely.from_wkb(shapely.to_wkb(mask_geoms[0]))
    )
    if not shapely.is_valid(mask_geom):
        mask_geom = shapely.make_valid(mask_geom)
    shapely.prepare(mask_geom)

    geoms = gdf.geometry.values
    # Spatial bbox/intersects reject completely disjoint features quickly,
    # contains_properly fast-accepts interior features without vertex clipping.
    intersects = shapely.intersects(mask_geom, geoms)
    if not intersects.any():
        return gdf.iloc[0:0].copy()

    sub = gdf.loc[intersects].copy()
    sub_geoms = sub.geometry.values
    inside = shapely.contains_properly(mask_geom, sub_geoms)
    need_clip = ~inside
    if need_clip.any():
        clipped = sub_geoms.copy()
        clipped[need_clip] = shapely.intersection(sub_geoms[need_clip], mask_geom)
        sub["geometry"] = gpd.GeoSeries(clipped, index=sub.index, crs=gdf.crs)
        sub = sub[~sub.geometry.is_empty & ~sub.geometry.isna()]
    return sub


def fast_reproject_vector(
    input_path: str | Path,
    target_crs_spec: str,
    output_path: str | Path,
    *,
    auto_selected: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None:
            return None
        source_crs = _crs_meta_from_gdf(gdf, mem.authid)
        if str(target_crs_spec).upper() == (mem.authid or "").upper():
            out_gdf = gdf.copy()
        else:
            out_gdf = gdf.to_crs(target_crs_spec)
        out_authid = target_crs_spec
        try:
            epsg = out_gdf.crs.to_epsg()
            if epsg:
                out_authid = f"EPSG:{epsg}"
        except Exception:
            pass
        out_mem = MemVector(
            gdf=out_gdf, authid=out_authid, geometry_type=mem.geometry_type
        )
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "source_crs": source_crs,
        "target_crs": out_authid,
        "auto_selected": auto_selected,
        "algorithm": {
            "id": "gismap:pyogrio_reproject",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_clip_vector(
    input_path: str | Path,
    mask_path: str | Path,
    output_path: str | Path,
    *,
    auto_fix: bool = True,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    import shapely

    started = time.perf_counter()
    try:
        src_mem = load_mem_vector(input_path)
        mask_mem = load_mem_vector(mask_path)
        if src_mem.gdf.crs is None or mask_mem.gdf.crs is None:
            return None

        alignment_changed = False
        mask_gdf = mask_mem.gdf
        if mask_gdf.crs != src_mem.gdf.crs:
            mask_gdf = mask_gdf.to_crs(src_mem.gdf.crs)
            alignment_changed = True
        alignment = {
            "changed": alignment_changed,
            "crs": _crs_meta_from_gdf(src_mem.gdf, src_mem.authid),
        }

        # Validate mask and input geometries in C
        def _validate_and_fix(gdf_in: Any, label: str) -> tuple[Any, dict[str, Any]]:
            geoms = gdf_in.geometry.values
            inv = (
                int((shapely.is_missing(geoms) | (~shapely.is_valid(geoms))).sum())
                if len(geoms)
                else 0
            )
            rep = {
                "label": label,
                "checked": True,
                "invalid_before": inv,
                "invalid_after": inv,
                "repaired": False,
            }
            if inv == 0:
                return gdf_in, rep
            if not auto_fix:
                from .processing_inputs import ProcessingError

                raise ProcessingError(
                    f"{label} contains {inv} invalid geometries; "
                    "re-run with auto_fix_geometries=True to repair them",
                    code="INVALID_GEOMETRY",
                    details=rep,
                )
            fixed_gdf = gdf_in.copy()
            valid_mask = ~shapely.is_missing(geoms)
            new_geoms = geoms.copy()
            if valid_mask.any():
                new_geoms[valid_mask] = shapely.make_valid(geoms[valid_mask])
            fixed_gdf["geometry"] = new_geoms
            fixed_gdf = fixed_gdf[
                ~fixed_gdf.geometry.is_empty & ~fixed_gdf.geometry.isna()
            ]
            after_geoms = fixed_gdf.geometry.values
            inv_after = (
                int(
                    (
                        shapely.is_missing(after_geoms)
                        | (~shapely.is_valid(after_geoms))
                    ).sum()
                )
                if len(after_geoms)
                else 0
            )
            rep.update(
                {
                    "invalid_after": inv_after,
                    "repaired": True,
                    "fix_algorithm": "shapely:make_valid",
                }
            )
            return fixed_gdf, rep

        mask_gdf, mask_report = _validate_and_fix(mask_gdf, "clip_mask")
        src_gdf, input_report = _validate_and_fix(src_mem.gdf, "clip_input")
        clipped = _clip_gdf_with_mask(src_gdf, mask_gdf)
        gtypes = (
            set(clipped.geometry.geom_type.dropna().unique()) if len(clipped) else set()
        )
        gtype = (
            next(iter(sorted(gtypes)))
            if len(gtypes) == 1
            else (src_mem.geometry_type or "Unknown")
        )
        out_mem = MemVector(gdf=clipped, authid=src_mem.authid, geometry_type=gtype)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception as exc:
        if getattr(exc, "code", None) == "INVALID_GEOMETRY":
            raise
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "mask_path": str(mask_path),
        "input_type": "vector",
        "mask_alignment": alignment,
        "mask_geometry_report": mask_report,
        "input_geometry_report": input_report,
        "geometries_repaired": bool(
            mask_report.get("repaired") or input_report.get("repaired")
        ),
        "algorithm": {
            "id": "gismap:shapely_clip",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_buffer_vector(
    input_path: str | Path,
    distance_m: float,
    output_path: str | Path,
    *,
    segments: int = 5,
    dissolve: bool = False,
    auto_reproject: bool = True,
    zone_width: int = 3,
    easting_convention: str = "zone",
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    import shapely

    from .processing_inputs import ProcessingError, geographic_guard_plan

    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None:
            return None
        is_geo = bool(gdf.crs.is_geographic)
        bbox_ll = mem.bbox
        if is_geo and bbox_ll is None:
            return None
        if not is_geo and mem.bbox is not None:
            bbox_ll = None
        orig_crs = _crs_meta_from_gdf(gdf, mem.authid)
        plan = geographic_guard_plan(
            is_geo,
            bbox_ll,
            auto_reproject=auto_reproject,
            zone_width=zone_width,
            easting_convention=easting_convention,
        )
        guard = {
            "action": "buffer",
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
        work_gdf = gdf
        work_auth = mem.authid
        if plan["action"] == "reproject":
            target_auth = plan["recommended"]["authid"]
            work_gdf = gdf.to_crs(target_auth)
            work_auth = target_auth
            guard["auto_reprojected"] = True
            guard["applied_crs"] = _crs_meta_from_gdf(work_gdf, work_auth)
        else:
            guard["applied_crs"] = orig_crs

        buf_geoms = shapely.buffer(
            work_gdf.geometry.values, float(distance_m), quad_segs=int(segments)
        )
        if dissolve:
            import geopandas as gpd

            unioned = shapely.union_all(buf_geoms)
            out_gdf = gpd.GeoDataFrame(geometry=[unioned], crs=work_gdf.crs)
            gtype = str(unioned.geom_type) if unioned is not None else "Polygon"
        else:
            out_gdf = work_gdf.copy()
            out_gdf["geometry"] = buf_geoms
            gtype = (
                "MultiPolygon"
                if out_gdf.geometry.geom_type.nunique() > 1
                else "Polygon"
            )
        total_area = float(out_gdf.geometry.area.sum()) if len(out_gdf) else 0.0
        out_mem = MemVector(gdf=out_gdf, authid=work_auth, geometry_type=gtype)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception as exc:
        if isinstance(exc, ProcessingError):
            raise
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "distance_m": float(distance_m),
        "segments": int(segments),
        "dissolve": bool(dissolve),
        "distance_unit": (info.get("crs") or {}).get("map_units"),
        "total_area": total_area,
        "crs_guard": guard,
        "algorithm": {
            "id": "gismap:shapely_buffer",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_count_points_in_polygon(
    polygons_path: str | Path,
    points_path: str | Path,
    output_path: str | Path,
    *,
    field_name: str = "NUMPOINTS",
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    import numpy as np
    import shapely

    started = time.perf_counter()
    try:
        poly_mem = load_mem_vector(polygons_path)
        pt_mem = load_mem_vector(points_path)
        polys = poly_mem.gdf.copy()
        pts = pt_mem.gdf
        if polys.crs is None or pts.crs is None:
            return None
        if pts.crs != polys.crs:
            pts = pts.to_crs(polys.crs)
        counts = np.zeros(len(polys), dtype=np.int64)
        if len(polys) and len(pts):
            tree = shapely.STRtree(pts.geometry.values)
            idx_poly, _idx_pt = tree.query(
                polys.geometry.values, predicate="intersects"
            )
            if len(idx_poly):
                counts = np.bincount(idx_poly, minlength=len(polys))
        polys[field_name] = counts.astype(float)
        out_mem = MemVector(
            gdf=polys, authid=poly_mem.authid, geometry_type=poly_mem.geometry_type
        )
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:strtree_countpoints",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:strtree_countpoints",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }
