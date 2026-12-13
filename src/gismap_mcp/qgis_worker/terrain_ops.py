"""DEM slope, Horn illumination and GDAL-compatible hillshade."""

from __future__ import annotations

import math
import time
import uuid
from pathlib import Path
from typing import Any

from .turbo_runtime import (
    DEFAULT_RASTER_NODATA,
    GDAL_IO_LOCK,
    MEM_PREFIX,
    STORE,
    MemRaster,
    _crs_meta_dict,
    _gdal_dtype_and_nodata,
    configure_gdal_speed_options,
    has_numpy_gdal,
    is_mem_uri,
    load_mem_raster,
    turbo_enabled,
    write_raster_mem_or_disk,
)


def fast_slope(
    input_path: str | Path,
    output_path: str | Path,
    *,
    z_factor: float = 1.0,
) -> dict[str, Any] | None:
    """In-process GDAL Horn slope calculation without temp file overhead."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    src_vsi = f"/vsimem/turbo_slp_in_{uuid.uuid4().hex}.tif"
    dst_vsi = f"/vsimem/turbo_slp_out_{uuid.uuid4().hex}.tif"
    try:
        src = load_mem_raster(input_path)
        gtype, _, nd = _gdal_dtype_and_nodata(src.array, src.nodata)
        with GDAL_IO_LOCK:
            gdal.UseExceptions()
            sds = gdal.GetDriverByName("GTiff").Create(
                src_vsi, src.shape[1], src.shape[0], 1, gtype
            )
            try:
                sds.SetGeoTransform(src.geotransform)
                if src.wkt:
                    sds.SetProjection(src.wkt)
                if nd is not None:
                    sds.GetRasterBand(1).SetNoDataValue(float(nd))
                sds.GetRasterBand(1).WriteArray(src.array)
                sds.FlushCache()
                ods = gdal.DEMProcessing(
                    dst_vsi,
                    sds,
                    "slope",
                    options=gdal.DEMProcessingOptions(
                        format="GTiff",
                        scale=1.0 / float(z_factor) if z_factor else 1.0,
                        alg="Horn",
                    ),
                )
            finally:
                sds = None
            if ods is None:
                return None
            try:
                arr = np.ascontiguousarray(
                    ods.GetRasterBand(1).ReadAsArray(), dtype=np.float32
                )
                nd_out = ods.GetRasterBand(1).GetNoDataValue()
            finally:
                ods = None

        out_mem = MemRaster(
            array=arr,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=float(nd_out)
            if nd_out is not None and math.isfinite(float(nd_out))
            else DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (src_vsi, dst_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:gdal_slope",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:gdal_slope",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def _hillshade_illumination(
    elevation: Any,
    valid: Any,
    *,
    azimuth: float,
    altitude: float,
    z_factor: float,
    scale: float,
    multidirectional: bool,
    x_resolution: float = 1.0,
    y_resolution: float = 1.0,
) -> Any:
    """Return a float32 ``0..1`` hillshade illumination grid.

    Gradients come from 3x3 Horn weighted finite differences over an
    edge-replicated copy of the elevation grid (``np.pad(..., mode="edge")``),
    so the outermost rows/columns keep real relief instead of a hard border.
    The per-pixel Horn difference is divided by the cell size and scaled by
    ``z_factor / scale``, matching ``gdaldem hillshade`` (``-z``/``-s``).
    """

    import numpy as np

    safe_scale = float(scale)
    if not math.isfinite(safe_scale) or abs(safe_scale) <= 1e-12:
        safe_scale = 1.0
    safe_x = float(x_resolution)
    safe_y = float(y_resolution)
    if not all(math.isfinite(v) and v > 0 for v in (safe_x, safe_y)):
        raise ValueError("Hillshade pixel spacing must be finite and positive")
    exaggeration = float(z_factor) / safe_scale

    # Extend each valid centre into missing neighbours in its own Horn
    # window. Distant elevations must never affect a cutline gradient.
    filled = np.where(valid, elevation, 0.0).astype(np.float32, copy=False)
    padded = np.pad(filled, 1, mode="edge")
    mask = None if valid.all() else np.pad(valid, 1, mode="edge")
    rows, cols = elevation.shape

    def neighbour(row: int, col: int) -> Any:
        window = (slice(row, row + rows), slice(col, col + cols))
        if mask is None:
            return padded[window]
        return np.where(mask[window], padded[window], filled)

    a, b, c = (neighbour(0, col) for col in range(3))
    d, f = neighbour(1, 0), neighbour(1, 2)
    g, h, i = (neighbour(2, col) for col in range(3))
    # Horn: weighted 3x3 finite differences (rows run north -> south).
    dz_east = (((c + 2.0 * f + i) - (a + 2.0 * d + g)) / 8.0) / safe_x * exaggeration
    dz_north = (((a + 2.0 * b + c) - (g + 2.0 * h + i)) / 8.0) / safe_y * exaggeration
    normal_norm = np.sqrt(1.0 + dz_east * dz_east + dz_north * dz_north)
    alt_rad = math.radians(min(max(float(altitude), 0.0), 90.0))
    cos_alt = math.cos(alt_rad)
    sin_alt = math.sin(alt_rad)

    def _illumination(azimuth_deg: float) -> Any:
        az_rad = math.radians(float(azimuth_deg) % 360.0)
        return (
            -dz_east * math.sin(az_rad) * cos_alt
            - dz_north * math.cos(az_rad) * cos_alt
            + sin_alt
        ) / normal_norm

    if not multidirectional:
        return np.clip(_illumination(azimuth), 0.0, 1.0)

    # Mark (1992): four sin² aspect weights 45 degrees apart sum to two.
    # The downhill compass aspect is atan2(-dz_east, -dz_north).
    aspect = np.arctan2(-dz_east, -dz_north)
    total = np.zeros(elevation.shape, dtype=np.float32)
    for direction in (225.0, 270.0, 315.0, 360.0):
        shade = np.maximum(_illumination(direction), 0.0)
        weight = np.sin(aspect - math.radians(direction)) ** 2
        total += weight * shade
    return np.clip(total * 0.5, 0.0, 1.0)


def _write_uint8_hillshade(mem: MemRaster, output: str | Path) -> dict[str, Any]:
    """Persist a Byte hillshade to the in-worker store or a LZW GeoTIFF."""

    if is_mem_uri(output):
        STORE.put_mem(str(output), mem)
        height, width = mem.shape
        return {
            "path": str(output),
            "output_path": str(output),
            "layer_type": "raster",
            "memory_layer": True,
            "band_count": 1,
            "dimensions": {"width": width, "height": height},
            "crs": _crs_meta_dict(mem.authid, mem.wkt, is_geo=None),
            "bbox": mem.bbox,
            "pixel_size": {
                "x": abs(float(mem.geotransform[1])),
                "y": abs(float(mem.geotransform[5])),
            },
        }

    import numpy as np
    from osgeo import gdal

    configure_gdal_speed_options()
    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    STORE.invalidate_path(out_path)
    height, width = mem.shape
    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        drv = gdal.GetDriverByName("GTiff")
        ds = drv.Create(
            str(out_path),
            width,
            height,
            1,
            gdal.GDT_Byte,
            options=["COMPRESS=LZW", "TILED=YES"],
        )
        if ds is None:
            raise RuntimeError(f"Could not create hillshade GeoTIFF: {out_path}")
        try:
            ds.SetGeoTransform(mem.geotransform)
            if mem.wkt:
                ds.SetProjection(mem.wkt)
            band = ds.GetRasterBand(1)
            band.SetNoDataValue(0.0)
            band.WriteArray(np.ascontiguousarray(mem.array, dtype=np.uint8))
            band.FlushCache()
        finally:
            ds = None

    if mem.array.nbytes <= 64 * 1024 * 1024:
        STORE.put_cached_file(out_path, mem)
    return {
        "path": str(out_path),
        "output_path": str(out_path),
        "layer_type": "raster",
        "band_count": 1,
        "dimensions": {"width": width, "height": height},
        "crs": _crs_meta_dict(mem.authid, mem.wkt, is_geo=None),
        "bbox": mem.bbox,
        "pixel_size": {
            "x": abs(float(mem.geotransform[1])),
            "y": abs(float(mem.geotransform[5])),
        },
    }


def fast_hillshade(
    dem_path: str,
    *,
    azimuth: float = 315.0,
    altitude: float = 45.0,
    z_factor: float = 1.0,
    scale: float = 1.0,
    multidirectional: bool = False,
    gdal_options: dict[str, Any] | None = None,
    output_path: str | None = None,
) -> dict[str, Any] | None:
    """In-process GDAL hillshade, or the NumPy Horn/Mark implementation.

    Returns ``None`` when turbo NumPy/GDAL support is unavailable so the caller
    can fall back to the native Processing algorithm.  Valid cells are written
    as ``uint8`` values in ``1..255`` via ``int(round(254 * shade)) + 1`` and
    nodata cells become ``0`` (the output band's nodata value), i.e. the same
    transparent mask ``gdaldem hillshade`` expects downstream.
    """

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        if not all(
            math.isfinite(float(value))
            for value in (azimuth, altitude, z_factor, scale)
        ):
            return None
        if abs(float(scale)) <= 1e-12:
            return None
        src = load_mem_raster(dem_path)
        if _crs_meta_dict(src.authid, src.wkt)["is_geographic"]:
            return None
        elevation, valid = _hillshade_samples(src, np)
        if not bool(valid.any()):
            return None

        if gdal_options is not None:
            algorithm = "gismap:gdal_hillshade"
            out_array = _gdal_hillshade(
                dem_path, src, elevation, azimuth, altitude, z_factor, scale,
                multidirectional, gdal_options,
            )
        else:
            algorithm = "gismap:numpy_hillshade"
            out_array = _numpy_hillshade(
                src, elevation, valid, azimuth, altitude, z_factor, scale,
                multidirectional,
            )

        out_mem = MemRaster(
            array=out_array,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=0.0,
            dtype_name="Byte",
        )
        target = (
            str(output_path)
            if output_path
            else f"{MEM_PREFIX}hillshade_{uuid.uuid4().hex}"
        )
        info = _write_uint8_hillshade(out_mem, target)
    except Exception:
        return None

    height, width = out_mem.shape
    elapsed = round(time.perf_counter() - started, 4)
    metadata = {
        **info,
        "output_path": info["output_path"],
        "algorithm_used": algorithm,
        "azimuth": float(azimuth),
        "altitude": float(altitude),
        "z_factor": float(z_factor),
        "scale": float(scale),
        "multidirectional": bool(multidirectional),
        "crs": info["crs"],
        "width": width,
        "height": height,
        "nodata": 0.0,
        "data_type": "Byte",
    }
    return {
        **metadata,
        "outputs": {"OUTPUT": metadata},
        "output_paths": [str(info["output_path"])],
        "algorithm": {
            "id": algorithm,
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def _gdal_hillshade(
    dem_path, src, elevation, azimuth, altitude, z_factor, scale,
    multidirectional, gdal_options,
):
    # GDAL's multidirectional formula and boundary treatment differ
    # from Mark's blend. Use the same engine as gdaldem in memory.
    from osgeo import gdal

    with GDAL_IO_LOCK:
        if is_mem_uri(dem_path):
            height, width = src.shape
            dataset = gdal.GetDriverByName("MEM").Create(
                "", width, height, 1, gdal.GDT_Float64
            )
            dataset.SetGeoTransform(src.geotransform)
            if src.wkt:
                dataset.SetProjection(src.wkt)
            dataset.GetRasterBand(1).WriteArray(elevation)
            if src.nodata is not None:
                dataset.GetRasterBand(1).SetNoDataValue(src.nodata)
        else:
            dataset = gdal.Open(str(dem_path), gdal.GA_ReadOnly)
        shaded = gdal.DEMProcessing(
            "",
            dataset,
            "hillshade",
            format="MEM",
            azimuth=None if multidirectional else float(azimuth),
            altitude=float(altitude),
            zFactor=float(z_factor),
            scale=float(scale),
            multiDirectional=multidirectional,
            **gdal_options,
        )
        out_array = shaded.GetRasterBand(1).ReadAsArray()
        shaded = dataset = None
    return out_array


def _numpy_hillshade(
    src, elevation, valid, azimuth, altitude, z_factor, scale, multidirectional
):
    import numpy as np

    shade = _hillshade_illumination(
        elevation,
        valid,
        azimuth=float(azimuth),
        altitude=float(altitude),
        z_factor=float(z_factor),
        scale=float(scale),
        multidirectional=bool(multidirectional),
        x_resolution=abs(float(src.geotransform[1])),
        y_resolution=abs(float(src.geotransform[5])),
    )
    out_array = np.zeros(elevation.shape, dtype=np.uint8)
    scaled = (
        np.rint(254.0 * np.clip(shade[valid], 0.0, 1.0)).astype(np.int32) + 1
    )
    out_array[valid] = np.clip(scaled, 1, 255).astype(np.uint8)
    return out_array


def _hillshade_samples(src, np):
    elevation = np.asarray(src.array, dtype=np.float64)
    valid = np.isfinite(elevation)
    if src.nodata is not None:
        valid &= elevation != float(src.nodata)
    return elevation, valid
