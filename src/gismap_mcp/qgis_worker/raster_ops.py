"""Raster grid alignment, map algebra, proximity, rasterization and mask clipping."""

from __future__ import annotations

import math
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from .raster_expression import (
    evaluate_raster_ast,
)
from .turbo_runtime import (
    DEFAULT_RASTER_NODATA,
    GDAL_IO_LOCK,
    MemRaster,
    _crs_authid_from_wkt,
    _gdal_dtype_and_nodata,
    _wkt_from_crs,
    has_numpy_gdal,
    has_scipy,
    has_vector_turbo,
    is_mem_uri,
    load_mem_raster,
    load_mem_vector,
    turbo_enabled,
    write_raster_mem_or_disk,
)


def _same_raster_crs(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    from osgeo import osr

    return bool(osr.SpatialReference(wkt=left).IsSame(osr.SpatialReference(wkt=right)))


def _warp_mem_raster_to_target(
    src: MemRaster,
    width: int,
    height: int,
    geotransform: tuple[float, float, float, float, float, float],
    dst_wkt: str,
) -> MemRaster:
    import numpy as np
    from osgeo import gdal

    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        if (
            not src.wkt
            or not dst_wkt
            or geotransform[2]
            or geotransform[4]
            or geotransform[1] <= 0
            or geotransform[5] >= 0
        ):
            raise ValueError("Warp requires known CRSs and a north-up target grid")
        # NaN distinguishes uncovered cells from valid zeros even for byte input.
        nd = float(src.nodata) if src.nodata is not None else float("nan")
        drv = gdal.GetDriverByName("MEM")
        s_ds = drv.Create("", src.shape[1], src.shape[0], 1, gdal.GDT_Float64)
        try:
            s_ds.SetGeoTransform(src.geotransform)
            s_ds.SetProjection(src.wkt)
            b = s_ds.GetRasterBand(1)
            b.SetNoDataValue(nd)
            b.WriteArray(src.array)
            s_ds.FlushCache()
            xmin = geotransform[0]
            ymax = geotransform[3]
            xmax = xmin + geotransform[1] * width
            ymin = ymax + geotransform[5] * height
            d_ds = gdal.Warp(
                "",
                s_ds,
                options=gdal.WarpOptions(
                    format="MEM",
                    dstNodata=nd,
                    dstSRS=dst_wkt,
                    outputBounds=[xmin, ymin, xmax, ymax],
                    width=width,
                    height=height,
                    resampleAlg=gdal.GRA_NearestNeighbour,
                    multithread=True,
                ),
            )
            if d_ds is None:
                raise RuntimeError("GDAL memory warp failed")
            try:
                arr = d_ds.GetRasterBand(1).ReadAsArray()
                return MemRaster(
                    array=np.ascontiguousarray(arr),
                    geotransform=geotransform,
                    wkt=dst_wkt,
                    authid=_crs_authid_from_wkt(dst_wkt),
                    nodata=nd,
                    dtype_name="Float64",
                )
            finally:
                d_ds = None
        finally:
            s_ds = None


def fast_raster_calculator(
    ordered: list[tuple[str, str | Path]],
    expression: str,
    output_path: str | Path,
    *,
    extent: Sequence[float] | None = None,
    cell_size: float | None = None,
    crs_authid: str | None = None,
) -> dict[str, Any] | None:
    """Attempt vectorized NumPy raster calculation; return ``None`` if fallback is needed."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        loaded: list[tuple[str, MemRaster]] = [
            (alias, load_mem_raster(path)) for alias, path in ordered
        ]
        ref = loaded[0][1]
        if extent is not None or cell_size is not None or crs_authid is not None:
            cs = float(cell_size or abs(ref.geotransform[1]))
            ext = list(extent) if extent is not None else ref.bbox
            width = max(1, int(round((ext[2] - ext[0]) / cs)))
            height = max(1, int(round((ext[3] - ext[1]) / cs)))
            target_gt = (float(ext[0]), cs, 0.0, float(ext[3]), 0.0, -cs)
            if crs_authid:
                target_wkt, target_auth = _wkt_from_crs(crs_authid)
                if (extent is None or cell_size is None) and not _same_raster_crs(
                    ref.wkt, target_wkt
                ):
                    # Native QGIS can infer the output grid in the target units.
                    return None
            else:
                target_wkt, target_auth = ref.wkt, ref.authid
        else:
            height, width = ref.shape
            target_gt = ref.geotransform
            target_wkt = ref.wkt
            target_auth = ref.authid

        aligned: dict[str, Any] = {}
        invalid_mask = np.zeros((height, width), dtype=bool)
        for alias, mr in loaded:
            if not (
                mr.shape == (height, width)
                # Fixed map-unit tolerances can hide entire pixels on fine grids.
                and tuple(mr.geotransform) == tuple(target_gt)
                and _same_raster_crs(mr.wkt, target_wkt)
            ):
                mr = _warp_mem_raster_to_target(
                    mr, width, height, target_gt, target_wkt
                )
            arr_f = mr.array.astype(np.float32, copy=False)
            invalid_mask |= ~np.isfinite(arr_f)
            if mr.nodata is not None:
                invalid_mask |= arr_f == np.float32(mr.nodata)
            aligned[alias] = arr_f

        out_arr = evaluate_raster_ast(
            expression,
            aligned,
            [alias for alias, _ in ordered],
        )
        out_arr = np.where(
            invalid_mask | ~np.isfinite(out_arr),
            np.float32(DEFAULT_RASTER_NODATA),
            out_arr,
        ).astype(np.float32, copy=False)
        out_mem = MemRaster(
            array=out_arr,
            geotransform=target_gt,
            wkt=target_wkt,
            authid=target_auth,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None

    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "expression": expression,
        "input_layers": [{"name": alias, "path": str(path)} for alias, path in ordered],
        "cell_size": cell_size,
        "extent": list(extent) if extent is not None else None,
        "algorithm": {
            "id": "gismap:numpy_rastercalc",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
        "algorithm_used": "gismap:numpy_rastercalc",
    }


def fast_proximity(
    input_path: str | Path,
    output_path: str | Path,
    *,
    values: str = "1",
    units: int = 0,
    max_distance: float = 0.0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not (has_numpy_gdal() and has_scipy()):
        return None
    import numpy as np
    from scipy.ndimage import distance_transform_edt

    started = time.perf_counter()
    try:
        src = load_mem_raster(input_path)
        targets = [float(v.strip()) for v in str(values).split(",") if v.strip()]
        if not targets:
            targets = [1.0]
        is_target = np.zeros(src.shape, dtype=bool)
        for t in targets:
            is_target |= src.array == t
        if not is_target.any():
            return None
        sampling = (
            (abs(float(src.geotransform[5])), abs(float(src.geotransform[1])))
            if int(units) == 0
            else (1.0, 1.0)
        )
        dist = distance_transform_edt(~is_target, sampling=sampling).astype(np.float32)
        if max_distance and float(max_distance) > 0:
            dist = np.where(
                dist <= float(max_distance), dist, np.float32(DEFAULT_RASTER_NODATA)
            )
        out_mem = MemRaster(
            array=dist,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:scipy_edt",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:scipy_edt",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_fillnodata(
    input_path: str | Path,
    output_path: str | Path,
    *,
    fill_value: float = 0.0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        src = load_mem_raster(input_path)
        arr = src.array.astype(np.float32, copy=True)
        mask = ~np.isfinite(arr)
        if src.nodata is not None:
            mask |= arr == np.float32(src.nodata)
        arr[mask] = np.float32(fill_value)
        out_mem = MemRaster(
            array=arr,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:numpy_fillnodata",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:numpy_fillnodata",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_rasterize_vector(
    input_path: str | Path,
    output_path: str | Path,
    *,
    extent: Sequence[float],
    pixel_size: float,
    burn: float = 1.0,
    init: float = 0.0,
    nodata: float = 255.0,
    data_type: int = 0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    tmp_vsi = f"/vsimem/turbo_rz_{uuid.uuid4().hex}.fgb"
    try:
        vec = load_mem_vector(input_path)
        gdf = vec.gdf
        xmin, ymin, xmax, ymax = (float(v) for v in extent)
        width = max(1, int(round((xmax - xmin) / pixel_size)))
        height = max(1, int(round((ymax - ymin) / pixel_size)))
        gt = (xmin, float(pixel_size), 0.0, ymax, 0.0, -float(pixel_size))
        wkt = gdf.crs.to_wkt() if gdf.crs is not None else ""

        np_dtype = np.uint8 if int(data_type) == 0 else np.float32
        gdal_dtype = gdal.GDT_Byte if int(data_type) == 0 else gdal.GDT_Float32
        dname = "Byte" if int(data_type) == 0 else "Float32"

        if len(gdf) == 0:
            arr = np.full((height, width), init, dtype=np_dtype)
        elif (gdf.geometry.geom_type == "Point").all():
            # Pure-NumPy point rasterization: zero GDAL/FlatGeobuf overhead & zero lock
            arr = np.full((height, width), init, dtype=np_dtype)
            xs = gdf.geometry.x.to_numpy(dtype=np.float64)
            ys = gdf.geometry.y.to_numpy(dtype=np.float64)
            cols = np.floor((xs - xmin) / float(pixel_size)).astype(np.int64)
            rows = np.floor((ymax - ys) / float(pixel_size)).astype(np.int64)
            valid = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
            if valid.any():
                arr[rows[valid], cols[valid]] = np_dtype(burn)
        else:
            import pyogrio

            out_vsi = f"/vsimem/turbo_rzo_{uuid.uuid4().hex}.tif"
            with GDAL_IO_LOCK:
                pyogrio.write_dataframe(gdf[["geometry"]], tmp_vsi, driver="FlatGeobuf")
                ds = gdal.GetDriverByName("GTiff").Create(
                    out_vsi, width, height, 1, gdal_dtype
                )
                try:
                    ds.SetGeoTransform(gt)
                    if wkt:
                        ds.SetProjection(wkt)
                    b = ds.GetRasterBand(1)
                    b.Fill(float(init))
                    gdal.Rasterize(ds, tmp_vsi, burnValues=[float(burn)])
                    arr = np.ascontiguousarray(b.ReadAsArray(), dtype=np_dtype)
                finally:
                    ds = None
                    try:
                        gdal.Unlink(out_vsi)
                    except Exception:
                        pass
        out_mem = MemRaster(
            array=arr,
            geotransform=gt,
            wkt=wkt,
            authid=vec.authid,
            nodata=float(nodata),
            dtype_name=dname,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            try:
                gdal.Unlink(tmp_vsi)
            except Exception:
                pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:vsimem_rasterize",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:vsimem_rasterize",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_clip_raster(
    input_path: str | Path,
    mask_path: str | Path,
    output_path: str | Path,
    *,
    nodata: float = DEFAULT_RASTER_NODATA,
    crop_to_cutline: bool = False,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    if crop_to_cutline:
        # Defer cropped cutline clipping to gdal:cliprasterbymasklayer
        return None
    tmp_vsi = f"/vsimem/turbo_cmask_{uuid.uuid4().hex}.fgb"
    out_vsi = f"/vsimem/turbo_cmask_{uuid.uuid4().hex}.tif"
    try:
        ras = load_mem_raster(input_path)
        vec = load_mem_vector(mask_path)
        gdf = vec.gdf
        target_crs = ras.wkt or ras.authid
        if gdf.crs is None or not target_crs:
            return None
        if not gdf.crs.equals(target_crs, ignore_axis_order=True):
            gdf = gdf.to_crs(target_crs)
        import pyogrio

        height, width = ras.shape
        with GDAL_IO_LOCK:
            pyogrio.write_dataframe(gdf[["geometry"]], tmp_vsi, driver="FlatGeobuf")
            ds = gdal.GetDriverByName("GTiff").Create(
                out_vsi, width, height, 1, gdal.GDT_Byte
            )
            try:
                ds.SetGeoTransform(ras.geotransform)
                if ras.wkt:
                    ds.SetProjection(ras.wkt)
                ds.GetRasterBand(1).Fill(0)
                if not gdal.Rasterize(ds, tmp_vsi, burnValues=[1]):
                    return None
                inside = ds.GetRasterBand(1).ReadAsArray() > 0
            finally:
                ds = None
        # Preserve class IDs and the requested sentinel, including for Byte
        # and UInt16 sources where casting -9999 would wrap or raise.
        dtype = ras.array.dtype
        if np.issubdtype(dtype, np.integer):
            limits = np.iinfo(dtype)
            if not (float(nodata).is_integer() and limits.min <= nodata <= limits.max):
                if (
                    float(nodata).is_integer()
                    and -(2**31) <= nodata < 2**31
                    and dtype.itemsize <= 2
                ):
                    dtype = np.int32
                else:
                    dtype = np.float64
        if ras.nodata is not None:
            inside &= ras.array != ras.nodata
        if np.issubdtype(ras.array.dtype, np.floating):
            inside &= np.isfinite(ras.array)
        arr = ras.array.astype(dtype, copy=True)
        arr[~inside] = nodata
        _, dtype_name, _ = _gdal_dtype_and_nodata(arr, nodata)
        out_mem = MemRaster(
            array=arr,
            geotransform=ras.geotransform,
            wkt=ras.wkt,
            authid=ras.authid,
            nodata=float(nodata),
            dtype_name=dtype_name,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (tmp_vsi, out_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:fast_clipraster",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:fast_clipraster",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_warp_raster(
    input_path: str | Path,
    output_path: str | Path,
    *,
    source_crs: str | None = None,
    target_crs: str | None = None,
    resampling: int = 0,
    nodata: float | None = None,
    target_resolution: float | None = None,
    target_extent: Sequence[float] | None = None,
    data_type: int = 0,
) -> dict[str, Any] | None:
    """In-process GDAL C++ Warp without spawning external ``gdalwarp`` subprocess."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    resamp_map = {
        0: gdal.GRA_NearestNeighbour,
        1: gdal.GRA_Bilinear,
        2: gdal.GRA_Cubic,
        3: gdal.GRA_CubicSpline,
        4: gdal.GRA_Lanczos,
        5: gdal.GRA_Average,
        6: gdal.GRA_Mode,
        7: gdal.GRA_Max,
        8: gdal.GRA_Min,
        9: gdal.GRA_Med,
    }
    dtype_map = {
        0: (None, None),
        1: (gdal.GDT_Byte, "Byte"),
        2: (gdal.GDT_Int16, "Int16"),
        3: (gdal.GDT_UInt16, "UInt16"),
        4: (gdal.GDT_UInt32, "UInt32"),
        5: (gdal.GDT_Int32, "Int32"),
        6: (gdal.GDT_Float32, "Float32"),
        7: (gdal.GDT_Float64, "Float64"),
    }
    dst_vsi = f"/vsimem/turbo_warp_{uuid.uuid4().hex}.tif"
    src_vsi: str | None = None
    try:
        with GDAL_IO_LOCK:
            gdal.UseExceptions()
            if is_mem_uri(input_path):
                src = load_mem_raster(input_path)
                src_vsi = f"/vsimem/turbo_warpsrc_{uuid.uuid4().hex}.tif"
                gtype, _, nd = _gdal_dtype_and_nodata(src.array, src.nodata)
                sds = gdal.GetDriverByName("GTiff").Create(
                    src_vsi, src.shape[1], src.shape[0], 1, gtype
                )
                sds.SetGeoTransform(src.geotransform)
                if src.wkt:
                    sds.SetProjection(src.wkt)
                if nd is not None:
                    sds.GetRasterBand(1).SetNoDataValue(float(nd))
                sds.GetRasterBand(1).WriteArray(src.array)
                sds.FlushCache()
                src_arg = sds
            else:
                src_arg = str(Path(input_path).expanduser().resolve())
                sds = None

            kwargs: dict[str, Any] = {
                "format": "GTiff",
                "resampleAlg": resamp_map[int(resampling)],
                "multithread": True,
            }
            if source_crs:
                kwargs["srcSRS"] = str(source_crs)
            if target_crs:
                kwargs["dstSRS"] = str(target_crs)
            if nodata is not None:
                kwargs["dstNodata"] = float(nodata)
            if target_extent is not None:
                kwargs["outputBounds"] = [float(v) for v in target_extent]
            if target_resolution is not None and float(target_resolution) > 0:
                res = float(target_resolution)
                kwargs["xRes"] = res
                kwargs["yRes"] = res
            g_dtype, dname_override = dtype_map[int(data_type)]
            if g_dtype is not None:
                kwargs["outputType"] = g_dtype

            out_ds = gdal.Warp(dst_vsi, src_arg, options=gdal.WarpOptions(**kwargs))
            sds = None
            if out_ds is None or out_ds.RasterCount != 1:
                return None
            try:
                band = out_ds.GetRasterBand(1)
                arr = np.ascontiguousarray(band.ReadAsArray())
                nd_out = band.GetNoDataValue()
                gt = tuple(float(v) for v in out_ds.GetGeoTransform())
                wkt = out_ds.GetProjection() or ""
                dname = dname_override or gdal.GetDataTypeName(band.DataType)
            finally:
                out_ds = None

        out_mem = MemRaster(
            array=arr,
            geotransform=gt,  # type: ignore[arg-type]
            wkt=wkt,
            authid=_crs_authid_from_wkt(wkt) or target_crs,
            nodata=float(nd_out)
            if nd_out is not None and math.isfinite(float(nd_out))
            else None,
            dtype_name=dname,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (src_vsi, dst_vsi):
                if p:
                    try:
                        gdal.Unlink(p)
                    except Exception:
                        pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gdal:warpreproject",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gdal:warpreproject",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }
