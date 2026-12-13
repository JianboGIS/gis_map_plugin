"""In-process GDAL warp options and dataset lifecycle."""

from __future__ import annotations

import math
import time
import uuid
from pathlib import Path
from typing import Any, Sequence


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

    from . import raster_ops

    if not raster_ops.turbo_enabled() or not raster_ops.has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    resamp_map, dtype_map = _warp_mappings(gdal)
    dst_vsi = f"/vsimem/turbo_warp_{uuid.uuid4().hex}.tif"
    src_vsi: str | None = None
    try:
        with raster_ops.GDAL_IO_LOCK:
            gdal.UseExceptions()
            if raster_ops.is_mem_uri(input_path):
                src = raster_ops.load_mem_raster(input_path)
                src_vsi = f"/vsimem/turbo_warpsrc_{uuid.uuid4().hex}.tif"
                gtype, _, nd = raster_ops._gdal_dtype_and_nodata(src.array, src.nodata)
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

            kwargs, dname_override = _warp_options(
                resamp_map, dtype_map, resampling, data_type, source_crs, target_crs,
                nodata, target_extent, target_resolution,
            )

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

        out_mem = raster_ops.MemRaster(
            array=arr,
            geotransform=gt,  # type: ignore[arg-type]
            wkt=wkt,
            authid=raster_ops._crs_authid_from_wkt(wkt) or target_crs,
            nodata=float(nd_out)
            if nd_out is not None and math.isfinite(float(nd_out))
            else None,
            dtype_name=dname,
        )
        info = raster_ops.write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        _unlink_warp_files(gdal, src_vsi, dst_vsi)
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


def _warp_mappings(gdal):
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
    return resamp_map, dtype_map


def _warp_options(
    resamp_map, dtype_map, resampling, data_type, source_crs, target_crs,
    nodata, target_extent, target_resolution,
):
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
    return kwargs, dname_override


def _unlink_warp_files(gdal, src_vsi, dst_vsi):
    from . import raster_ops

    with raster_ops.GDAL_IO_LOCK:
        for p in (src_vsi, dst_vsi):
            if p:
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass
