"""Point density and polygon zonal statistics over in-memory raster grids."""

from __future__ import annotations

import math
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from .turbo_runtime import (
    DEFAULT_RASTER_NODATA,
    GDAL_IO_LOCK,
    MemRaster,
    MemVector,
    _crs_meta_from_gdf,
    has_numpy_gdal,
    has_scipy,
    has_vector_turbo,
    load_mem_raster,
    load_mem_vector,
    turbo_enabled,
    write_raster_mem_or_disk,
    write_vector_mem_or_disk,
)


def _raw_kernel(u, index):
    import numpy as np

    inside = u <= 1
    if index == 1:  # triangular
        return np.where(inside, 1 - u, 0)
    if index == 2:  # uniform
        return inside.astype(float)
    # Quartic, triweight and Epanechnikov kernels.
    return np.maximum(0, 1 - u * u) ** {0: 2, 3: 3, 4: 1}[index]


def _window_kde(cols, rows, weights, width, height, radius_px, kernel_index):
    """Evaluate unsnapped observations within their support on the target grid."""
    import numpy as np

    density = np.zeros((height, width), dtype=np.float64)
    uncovered = np.ones((height, width), dtype=bool)
    # Allow a few ulps for decimal cell sizes at the inclusive support edge.
    support = radius_px + 4 * math.ulp(radius_px)
    for col, row, weight in zip(cols, rows, weights):
        left = max(0, math.ceil(col - support))
        right = min(width, math.floor(col + support) + 1)
        top = max(0, math.ceil(row - support))
        bottom = min(height, math.floor(row + support) + 1)
        if left >= right or top >= bottom:
            continue
        dx = np.arange(left, right) - col
        # Bound temporary memory even for a kernel spanning the whole grid.
        stride = max(1, 1_000_000 // len(dx))
        for start in range(top, bottom, stride):
            stop = min(bottom, start + stride)
            dy = np.arange(start, stop)[:, None] - row
            u = np.hypot(dx, dy) / radius_px
            u[np.abs(u - 1) <= 4 * math.ulp(1.0)] = 1
            density[start:stop, left:right] += weight * _raw_kernel(u, kernel_index)
            uncovered[start:stop, left:right] &= u > 1
    return density.astype(np.float32), uncovered


def fast_kernel_density(
    input_path: str | Path,
    output_path: str | Path,
    *,
    radius: float,
    pixel_size: float,
    kernel_index: int = 0,
    output_value_index: int = 0,
    weight_field: str | None = None,
    extent: Sequence[float] | None = None,
    fill_nodata: bool = False,
) -> dict[str, Any] | None:
    """Use FFT for cell-centered points and exact windows for subpixel positions."""

    if not turbo_enabled() or not (has_vector_turbo() and has_scipy()):
        return None
    if int(output_value_index) != 0:
        return None
    import numpy as np
    from scipy import fft

    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None or gdf.crs.is_geographic or len(gdf) == 0:
            return None
        if weight_field and weight_field not in gdf.columns:
            return None
        # Point coordinates only
        pts = gdf.geometry
        if not (pts.geom_type == "Point").all():
            return None

        grid = _density_grid(mem, radius, pixel_size, extent)
        if grid is None:
            return None
        xmin, ymax, cs, _, _ = grid
        values = _density_values(
            grid, gdf, radius, extent, weight_field, kernel_index, np, fft
        )
        if values is None:
            return None
        algorithm, density, uncovered = values
        density[uncovered] = 0.0 if fill_nodata else DEFAULT_RASTER_NODATA

        gt = (xmin, cs, 0.0, ymax, 0.0, -cs)
        wkt = gdf.crs.to_wkt()
        out_mem = MemRaster(
            array=density,
            geotransform=gt,
            wkt=wkt,
            authid=mem.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "radius": float(radius),
        "pixel_size": float(pixel_size),
        "algorithm": {
            "id": algorithm,
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def _can_rasterize_zones(polys: Any, raster_wkt: str) -> bool:
    """A single zone band can only represent disjoint polygon interiors."""
    import shapely
    from pyproj import CRS

    if (
        polys.crs is None
        or not raster_wkt
        or not CRS.from_wkt(raster_wkt).equals(polys.crs, ignore_axis_order=True)
    ):
        return False
    geometries = polys.geometry.to_numpy()
    if not len(geometries) or not shapely.is_valid(geometries).all():
        return False
    index = shapely.STRtree(geometries)
    for i, geom in enumerate(geometries):
        hits = index.query(geom, predicate="intersects")
        # Unlike overlaps(), this includes containment and identical polygons.
        if shapely.relate_pattern(geom, geometries[hits[hits < i]], "T********").any():
            return False
    return True


def fast_zonal_statistics(
    polygon_path: str | Path,
    raster_path: str | Path,
    output_path: str | Path,
    *,
    statistics: Sequence[str],
    prefix: str = "z_",
) -> dict[str, Any] | None:
    """Fast vectorized zonal stats via /vsimem/ GDAL rasterize + NumPy aggregation."""

    if not turbo_enabled() or not (has_vector_turbo() and has_numpy_gdal()):
        return None
    import numpy as np
    import pyogrio
    from osgeo import gdal

    supported = {"count", "sum", "mean", "median", "stdev", "min", "max"}
    if not set(statistics).issubset(supported):
        return None

    started = time.perf_counter()
    mem_vec_vsi = f"/vsimem/turbo_zvec_{uuid.uuid4().hex}.fgb"
    mem_ras_vsi = f"/vsimem/turbo_zras_{uuid.uuid4().hex}.tif"
    try:
        poly_mem = load_mem_vector(polygon_path)
        ras_mem = load_mem_raster(raster_path)
        polys = poly_mem.gdf.copy()
        if not _can_rasterize_zones(polys, ras_mem.wkt):
            return None
        alignment_changed = False
        work_ras = ras_mem

        work_polys = polys.copy()
        work_polys["_gismap_zid"] = np.arange(1, len(work_polys) + 1, dtype=np.int32)
        height, width = work_ras.shape
        with GDAL_IO_LOCK:
            pyogrio.write_dataframe(
                work_polys[["_gismap_zid", "geometry"]],
                mem_vec_vsi,
                driver="FlatGeobuf",
            )
            ds = gdal.GetDriverByName("GTiff").Create(
                mem_ras_vsi, width, height, 1, gdal.GDT_Int32
            )
            try:
                ds.SetGeoTransform(work_ras.geotransform)
                if work_ras.wkt:
                    ds.SetProjection(work_ras.wkt)
                ds.GetRasterBand(1).Fill(0)
                gdal.Rasterize(
                    ds, mem_vec_vsi, attribute="_gismap_zid", allTouched=False
                )
                zones = ds.GetRasterBand(1).ReadAsArray()
            finally:
                ds = None

        stat_cols = _zone_statistics(work_ras, zones, len(polys), statistics)
        if stat_cols is None:
            return None

        for s in statistics:
            polys[f"{prefix}{s}"] = stat_cols[s]

        out_mem = MemVector(
            gdf=polys, authid=poly_mem.authid, geometry_type=poly_mem.geometry_type
        )
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (mem_vec_vsi, mem_ras_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass

    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "polygon_path": str(polygon_path),
        "raster_path": str(raster_path),
        "band": 1,
        "statistics": list(statistics),
        "column_prefix": prefix,
        "statistics_columns": [f"{prefix}{s}" for s in statistics],
        "raster_alignment": {
            "changed": alignment_changed,
            "crs": _crs_meta_from_gdf(polys, poly_mem.authid),
        },
        "algorithm": {
            "id": "gismap:numpy_zonal",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def _density_grid(mem, radius, pixel_size, extent):
    if extent is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in extent)
    else:
        b = mem.bbox
        if b is None:
            return None
        xmin = b[0] - radius
        ymin = b[1] - radius
        xmax = b[2] + radius
        ymax = b[3] + radius

    cs = float(pixel_size)
    if not (
        0 < radius < math.inf and 0 < cs < math.inf and xmin < xmax and ymin < ymax
    ):
        return None
    # QGIS includes a trailing row and column on its implicit output grid.
    if extent is None and not ((ymax - ymin) / cs).is_integer():
        # Native sampling is anchored at the lower edge, while the
        # geotransform starts at the top. A partial row shifts samples.
        return None
    extra = int(extent is None)
    width = max(1, int(math.ceil((xmax - xmin) / cs)) + extra)
    height = max(1, int(math.ceil((ymax - ymin) / cs)) + extra)
    return xmin, ymax, cs, width, height


def _density_values(
    grid_spec, gdf, radius, extent, weight_field, kernel_index, np, fft
):

    xmin, ymax, cs, width, height = grid_spec
    pts = gdf.geometry
    # Keep points just outside the output extent until after convolution.
    rad_px = max(1, int(math.ceil(radius / cs)))
    pad = rad_px if extent is not None else 0
    grid_h, grid_w = height + 2 * pad, width + 2 * pad
    fh = fft.next_fast_len(grid_h + 2 * rad_px)
    fw = fft.next_fast_len(grid_w + 2 * rad_px)
    if width * height > 25_000_000:
        return None

    xs = pts.x.to_numpy(dtype=np.float64)
    ys = pts.y.to_numpy(dtype=np.float64)
    cols = (xs - xmin) / cs - 0.5
    rows = (ymax - ys) / cs - 0.5

    weights = np.ones(len(xs), dtype=np.float32)
    if weight_field:
        weights = np.nan_to_num(
            gdf[weight_field].to_numpy(dtype=np.float32), nan=0.0
        )

    if (
        fh * fw > 25_000_000
        or not np.all(cols == np.rint(cols))
        or not np.all(rows == np.rint(rows))
    ):
        algorithm = "gismap:window_kde"
        density, uncovered = _window_kde(
            cols, rows, weights, width, height, radius / cs, kernel_index
        )
    else:
        algorithm = "gismap:fft_kde"
        cols = cols.astype(np.int64) + pad
        rows = rows.astype(np.int64) + pad
        valid = (cols >= 0) & (cols < grid_w) & (rows >= 0) & (rows < grid_h)
        grid = np.zeros((grid_h, grid_w), dtype=np.float64)
        np.add.at(grid, (rows[valid], cols[valid]), weights[valid])
        ky, kx = np.ogrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
        u = np.hypot(kx * cs, ky * cs) / float(radius)
        u[np.abs(u - 1) <= 4 * math.ulp(1.0)] = 1
        offset = rad_px + pad

        def convolve(kernel):
            spectrum = fft.rfft2(grid, s=(fh, fw))
            spectrum *= fft.rfft2(kernel, s=(fh, fw))
            conv = fft.irfft2(spectrum, s=(fh, fw))
            return conv[offset : offset + height, offset : offset + width]

        density = convolve(_raw_kernel(u, kernel_index)).astype(np.float32)
        # Coverage is independent of zero, tiny or cancelling weights.
        grid.fill(0)
        grid[rows[valid], cols[valid]] = 1
        uncovered = convolve(u <= 1) < 0.5
    return algorithm, density, uncovered


def _zone_statistics(work_ras, zones, n_polys, statistics):
    import numpy as np

    arr = work_ras.array.astype(np.float64, copy=False)
    valid = (zones > 0) & np.isfinite(arr)
    if work_ras.nodata is not None:
        valid &= arr != float(work_ras.nodata)

    z_ids = zones[valid]
    vals = arr[valid]
    # Native QGIS uses fractional intersections for zones with <= 1 centre.
    counts = np.bincount(z_ids, minlength=n_polys + 1)[1:]
    if (counts <= 1).any():
        return None

    order = np.argsort(z_ids, kind="mergesort")
    sorted_ids = z_ids[order]
    sorted_vals = vals[order]
    splits = np.searchsorted(sorted_ids, np.arange(1, n_polys + 2))

    stat_cols: dict[str, list[float]] = {s: [] for s in statistics}
    for i in range(n_polys):
        slice_vals = sorted_vals[splits[i] : splits[i + 1]]
        if "count" in stat_cols:
            stat_cols["count"].append(float(len(slice_vals)))
        if "sum" in stat_cols:
            stat_cols["sum"].append(float(slice_vals.sum()))
        if "mean" in stat_cols:
            stat_cols["mean"].append(float(slice_vals.mean()))
        if "median" in stat_cols:
            stat_cols["median"].append(float(np.median(slice_vals)))
        if "stdev" in stat_cols:
            stat_cols["stdev"].append(float(slice_vals.std(ddof=0)))
        if "min" in stat_cols:
            stat_cols["min"].append(float(slice_vals.min()))
        if "max" in stat_cols:
            stat_cols["max"].append(float(slice_vals.max()))
    return stat_cols
