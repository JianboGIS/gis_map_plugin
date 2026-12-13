"""High-speed in-memory and C-vectorized GIS execution helpers.

Design rules:
* Pure-Python module imports only: scientific/GDAL/PyQGIS dependencies are
  imported lazily inside helper functions so the server virtualenv (unit tests)
  never fails when optional native GIS wheels are absent.
* Every fast path falls back cleanly to standard PyQGIS Processing whenever
  optional engines are unavailable or an edge case requires native behavior.
* Set ``GISMAP_TURBO=0`` to disable fast paths globally (useful for strict A/B
  benchmarks and differential testing).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .raster_expression import evaluate_raster_ast as evaluate_raster_ast
from .raster_expression import (
    preprocess_qgis_raster_expr as preprocess_qgis_raster_expr,
)
from .raster_ops import _same_raster_crs as _same_raster_crs
from .raster_ops import _warp_mem_raster_to_target as _warp_mem_raster_to_target
from .raster_ops import fast_clip_raster as fast_clip_raster
from .raster_ops import fast_fillnodata as fast_fillnodata
from .raster_ops import fast_proximity as fast_proximity
from .raster_ops import fast_raster_calculator as fast_raster_calculator
from .raster_ops import fast_rasterize_vector as fast_rasterize_vector
from .raster_ops import fast_warp_raster as fast_warp_raster
from .surface_ops import _can_rasterize_zones as _can_rasterize_zones
from .surface_ops import _raw_kernel as _raw_kernel
from .surface_ops import _window_kde as _window_kde
from .surface_ops import fast_kernel_density as fast_kernel_density
from .surface_ops import fast_zonal_statistics as fast_zonal_statistics
from .terrain_ops import _hillshade_illumination as _hillshade_illumination
from .terrain_ops import _write_uint8_hillshade as _write_uint8_hillshade
from .terrain_ops import fast_hillshade as fast_hillshade
from .terrain_ops import fast_slope as fast_slope
from .turbo_runtime import DEFAULT_RASTER_NODATA as DEFAULT_RASTER_NODATA
from .turbo_runtime import GDAL_IO_LOCK as GDAL_IO_LOCK
from .turbo_runtime import MEM_PREFIX as MEM_PREFIX
from .turbo_runtime import QT_SINGLETON_LOCK as QT_SINGLETON_LOCK
from .turbo_runtime import STORE as STORE
from .turbo_runtime import MemoryDatasetStore as MemoryDatasetStore
from .turbo_runtime import MemRaster as MemRaster
from .turbo_runtime import MemVector as MemVector
from .turbo_runtime import _crs_authid_from_wkt as _crs_authid_from_wkt
from .turbo_runtime import _crs_meta_dict as _crs_meta_dict
from .turbo_runtime import _crs_meta_from_gdf as _crs_meta_from_gdf
from .turbo_runtime import _gdal_dtype_and_nodata as _gdal_dtype_and_nodata
from .turbo_runtime import _wkt_from_crs as _wkt_from_crs
from .turbo_runtime import configure_gdal_speed_options as configure_gdal_speed_options
from .turbo_runtime import has_numpy_gdal as has_numpy_gdal
from .turbo_runtime import has_scipy as has_scipy
from .turbo_runtime import has_vector_turbo as has_vector_turbo
from .turbo_runtime import is_loaded_project_fresh as is_loaded_project_fresh
from .turbo_runtime import is_mem_uri as is_mem_uri
from .turbo_runtime import load_mem_raster as load_mem_raster
from .turbo_runtime import load_mem_vector as load_mem_vector
from .turbo_runtime import materialize_to_disk as materialize_to_disk
from .turbo_runtime import set_loaded_project_sig as set_loaded_project_sig
from .turbo_runtime import turbo_enabled as turbo_enabled
from .turbo_runtime import write_raster_mem_or_disk as write_raster_mem_or_disk
from .turbo_runtime import write_vector_mem_or_disk as write_vector_mem_or_disk
from .vector_ops import _clip_gdf_with_mask as _clip_gdf_with_mask
from .vector_ops import fast_buffer_vector as fast_buffer_vector
from .vector_ops import fast_clip_vector as fast_clip_vector
from .vector_ops import fast_count_points_in_polygon as fast_count_points_in_polygon
from .vector_ops import fast_invalid_geometry_count as fast_invalid_geometry_count
from .vector_ops import fast_reproject_vector as fast_reproject_vector
from .workflow_cache import default_cache_dir as default_cache_dir
from .workflow_cache import save_cached_workflow as save_cached_workflow
from .workflow_cache import try_load_cached_workflow as try_load_cached_workflow
from .workflow_cache import workflow_fingerprint as workflow_fingerprint

# ---------------------------------------------------------------------------
# Fast PNG diagnostics (replaces pure-Python 32,400 pixelColor calls)
# ---------------------------------------------------------------------------


def fast_inspect_png(
    path: Path,
    *,
    expected_width: int | None = None,
    expected_height: int | None = None,
    tolerance_px: int = 3,
    min_unique_colors: int,
    min_ink_fraction: float,
) -> dict[str, Any] | None:
    """Inspect an exported PNG using vectorized PIL + NumPy (~1-3ms)."""

    if not turbo_enabled():
        return None
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None

    diagnostics: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }
    try:
        with Image.open(path) as img:
            if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(bg, rgba).convert("RGB")
            else:
                rgb = img.convert("RGB")
            width, height = rgb.size
            arr = np.asarray(rgb, dtype=np.uint8)
    except Exception:
        return None

    sampling = max(1, min(width, height) // 180)
    sampled = arr[::sampling, ::sampling]
    flat = sampled.reshape(-1, 3)
    samples = int(flat.shape[0])
    if samples == 0:
        return None

    packed = (
        (flat[:, 0].astype(np.uint32) << 16)
        | (flat[:, 1].astype(np.uint32) << 8)
        | flat[:, 2].astype(np.uint32)
    )
    vals, counts = np.unique(packed, return_counts=True)
    unique = int(len(vals))
    dom_idx = int(np.argmax(counts))
    dominant = int(counts[dom_idx])
    dom_val = int(vals[dom_idx])
    dominant_hex = (
        f"#{(dom_val >> 16) & 0xFF:02x}{(dom_val >> 8) & 0xFF:02x}{dom_val & 0xFF:02x}"
    )

    non_white = int(
        ((flat[:, 0] < 245) | (flat[:, 1] < 245) | (flat[:, 2] < 245)).sum()
    )
    dark = int(((flat[:, 0] < 128) & (flat[:, 1] < 128) & (flat[:, 2] < 128)).sum())
    ink_fraction = (samples - dominant) / samples

    problems: list[str] = []
    if unique < min_unique_colors:
        problems.append(f"image has only {unique} unique sampled colors")
    if ink_fraction < min_ink_fraction:
        problems.append(f"image appears blank (ink fraction {ink_fraction:.5f})")
    if dark == 0:
        problems.append("image contains no dark pixels (labels/grid missing?)")
    if expected_width is not None and abs(width - expected_width) > tolerance_px:
        problems.append(f"width {width}px != expected {expected_width}px")
    if expected_height is not None and abs(height - expected_height) > tolerance_px:
        problems.append(f"height {height}px != expected {expected_height}px")
    blank = (
        bool(problems) and unique < min_unique_colors or ink_fraction < min_ink_fraction
    )
    diagnostics.update(
        {
            "readable": True,
            "width_px": width,
            "height_px": height,
            "expected_width_px": expected_width,
            "expected_height_px": expected_height,
            "unique_sampled_colors": unique,
            "dominant_color": dominant_hex,
            "dominant_fraction": round(dominant / samples, 5),
            "non_white_fraction": round(non_white / samples, 5),
            "dark_fraction": round(dark / samples, 5),
            "blank": blank,
            "problems": problems,
            "ok": not problems,
        }
    )
    return diagnostics
