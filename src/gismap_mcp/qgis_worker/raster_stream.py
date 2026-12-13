"""Windowed raster calculation and GDAL cache management."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Sequence


def _raster_stream_enabled() -> bool:
    """Return ``True`` unless bounded block streaming is disabled explicitly."""

    return os.environ.get("GISMAP_RASTER_STREAM", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _raster_block_pixels() -> int:
    from . import raster_ops

    raw = os.environ.get("GISMAP_RASTER_BLOCK_PIXELS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return max(1, int(raw))
    return raster_ops.DEFAULT_BLOCK_PIXELS


def _shrink_gdal_cache(gdal, block_pixels: int) -> int | None:
    """Temporarily cap GDAL's block cache while streaming (return old size).

    GDAL's default cache is a percentage of RAM, so without this cap a
    block-wise calculation still grows to hundreds of MiB on large rasters.
    The previous value is restored as soon as the stream finishes.
    """

    try:
        previous = int(gdal.GetCacheMax())
    except Exception:
        return None
    if previous <= 0:
        return None
    target = max(64 * 1024 * 1024, int(block_pixels) * 4 * 2)
    if target >= previous:
        return None
    try:
        gdal.SetCacheMax(target)
    except Exception:
        return None
    return previous


def _restore_gdal_cache(gdal, previous: int | None) -> None:
    if previous is None:
        return
    try:
        gdal.SetCacheMax(int(previous))
    except Exception:
        pass


class _RasterWindowSource:
    """Header-only raster handle with windowed reads.

    Opening the dataset reads metadata only; no band array is materialised.  A
    ``mem://`` virtual raster is sliced directly out of the existing array.
    """

    __slots__ = (
        "_band",
        "_dataset",
        "array",
        "authid",
        "dtype_name",
        "geotransform",
        "nodata",
        "path",
        "shape",
        "wkt",
    )

    def __init__(self, reference: str | Path) -> None:
        from . import raster_ops

        self.path = str(reference)
        self.array = None
        self._dataset = None
        self._band = None
        if raster_ops.is_mem_uri(self.path):
            obj = raster_ops.STORE.get_mem(self.path)
            if not isinstance(obj, raster_ops.MemRaster):
                raise FileNotFoundError(
                    f"Virtual raster not found in memory: {self.path}"
                )
            self.array = obj.array
            self.shape = obj.shape
            self.geotransform = tuple(obj.geotransform)
            self.wkt = obj.wkt
            self.authid = obj.authid
            self.nodata = obj.nodata
            self.dtype_name = obj.dtype_name
            return

        path = Path(self.path).expanduser().resolve()
        with raster_ops.GDAL_IO_LOCK:
            from osgeo import gdal

            gdal.UseExceptions()
            dataset = gdal.Open(str(path), gdal.GA_ReadOnly)
            if dataset is None:
                raise RuntimeError(f"Could not open raster: {path}")
            try:
                band = dataset.GetRasterBand(1)
                if band is None:
                    raise RuntimeError(f"Empty raster band: {path}")
                raw_nodata = band.GetNoDataValue()
                nodata = (
                    float(raw_nodata)
                    if raw_nodata is not None and math.isfinite(float(raw_nodata))
                    else None
                )
                wkt = dataset.GetProjection() or ""
                geotransform = tuple(
                    float(value) for value in dataset.GetGeoTransform()
                )
                shape = (int(dataset.RasterYSize), int(dataset.RasterXSize))
                dtype_name = gdal.GetDataTypeName(band.DataType)
            except Exception:
                dataset = None
                raise
        self._dataset = dataset
        self._band = band
        self.shape = shape
        self.geotransform = geotransform
        self.wkt = wkt
        self.authid = raster_ops._crs_authid_from_wkt(wkt)
        self.nodata = nodata
        self.dtype_name = dtype_name

    def read(self, x0: int, y0: int, x1: int, y1: int):
        """Return the top-left anchored window ``[y0:y1, x0:x1]``."""

        from . import raster_ops

        if self.array is not None:
            return self.array[y0:y1, x0:x1]
        band = self._band
        if band is None:
            raise RuntimeError(f"Raster source is closed: {self.path}")
        with raster_ops.GDAL_IO_LOCK:
            values = band.ReadAsArray(
                int(x0), int(y0), int(x1 - x0), int(y1 - y0)
            )
        if values is None:
            raise RuntimeError(
                f"Could not read raster window {(x0, y0, x1, y1)} from {self.path}"
            )
        return values

    def close(self) -> None:
        from . import raster_ops

        if self._dataset is not None:
            with raster_ops.GDAL_IO_LOCK:
                self._dataset = None
        self._band = None
        self.array = None


def _try_block_stream(
    ordered: Sequence[tuple[str, str | Path]],
    expression: str,
    output_path: str | Path,
    *,
    started: float,
    extent: Sequence[float] | None,
    cell_size: float | None,
    crs_authid: str | None,
) -> dict[str, Any] | None:
    """Stream an aligned raster calculation block-by-block.

    Returns ``None`` whenever the requested grid is not the sources' own grid
    (an explicit extent/cell-size/CRS needs the GDAL warp path) or when any
    source is not exactly aligned.  The caller then runs the historical
    full-array implementation, so behaviour never changes, only peak memory.
    """

    from . import raster_ops

    if not raster_ops._raster_stream_enabled():
        return None
    if not ordered:
        return None
    if extent is not None or cell_size is not None or crs_authid is not None:
        return None
    if raster_ops.is_mem_uri(str(output_path)):
        return None

    sources: list[tuple[str, raster_ops._RasterWindowSource]] = []
    out_path: Path | None = None
    try:
        for alias, reference in ordered:
            sources.append((str(alias), raster_ops._RasterWindowSource(reference)))
        _, reference_source = sources[0]
        height, width = reference_source.shape
        if height <= 0 or width <= 0 or not reference_source.wkt:
            return None
        target_geotransform = tuple(reference_source.geotransform)
        for _, source in sources[1:]:
            if source.shape != reference_source.shape:
                return None
            # Exact affine equality, matching the full-array alignment rule.
            if tuple(source.geotransform) != target_geotransform:
                return None
            if not raster_ops._same_raster_crs(source.wkt, reference_source.wkt):
                return None


        aliases = [alias for alias, _ in sources]
        readers = {alias: source for alias, source in sources}
        source_nodata = [
            (alias, source.nodata) for alias, source in sources
        ]
        evaluate = raster_ops._raster_evaluator(expression, aliases)
        block_pixels = raster_ops._raster_block_pixels()

        out_path = Path(str(output_path)).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        raster_ops.STORE.invalidate_path(out_path)

        _write_stream(
            out_path, reference_source, readers, source_nodata, evaluate, block_pixels
        )
    except Exception:
        # A half-written GeoTIFF must not be mistaken for a valid result; the
        # caller falls back to the full-array path (which overwrites it).
        if out_path is not None:
            try:
                out_path.unlink()
            except OSError:
                pass
        return None
    finally:
        for _, source in sources:
            source.close()

    assert out_path is not None
    info = {
        "path": str(out_path),
        "output_path": str(out_path),
        "layer_type": "raster",
        "band_count": 1,
        "dimensions": {"width": width, "height": height},
        "crs": raster_ops._crs_meta_dict(reference_source.authid, reference_source.wkt),
        "bbox": raster_ops._geotransform_bbox(target_geotransform, width, height),
        "pixel_size": {
            "x": abs(float(target_geotransform[1])),
            "y": abs(float(target_geotransform[5])),
        },
    }
    return raster_ops._raster_calc_payload(
        info,
        expression,
        ordered,
        cell_size=cell_size,
        extent=extent,
        started=started,
        io_mode="block_stream",
    )


def _write_stream(
    out_path, reference_source, readers, source_nodata, evaluate, block_pixels
):
    from . import raster_ops
    from .raster_blocks import stream_raster_blocks

    height, width = reference_source.shape
    target_geotransform = tuple(reference_source.geotransform)
    with raster_ops.GDAL_IO_LOCK:
        from osgeo import gdal

        gdal.UseExceptions()
        # Bound GDAL's own block cache; otherwise its RAM-percentage default
        # would keep a streamed calculation at full-raster memory usage.
        previous_cache = raster_ops._shrink_gdal_cache(gdal, block_pixels)
        dataset = None
        band = None
        try:
            dataset = gdal.GetDriverByName("GTiff").Create(
                str(out_path), width, height, 1, gdal.GDT_Float32
            )
            if dataset is None:
                raise RuntimeError(f"Could not create GeoTIFF: {out_path}")
            dataset.SetGeoTransform(target_geotransform)
            dataset.SetProjection(reference_source.wkt)
            band = dataset.GetRasterBand(1)
            if band is None:
                raise RuntimeError(f"Could not create output band: {out_path}")
            band.SetNoDataValue(float(raster_ops.DEFAULT_RASTER_NODATA))

            def read_window(alias: str, y0: int, y1: int, x0: int, x1: int):
                return readers[alias].read(x0, y0, x1, y1)

            def write_window(y0: int, x0: int, block) -> None:
                band.WriteArray(block, int(x0), int(y0))

            stream_raster_blocks(
                source_nodata,
                (height, width),
                evaluate,
                raster_ops.DEFAULT_RASTER_NODATA,
                read_window=read_window,
                write_window=write_window,
                pixels=block_pixels,
            )
            band.FlushCache()
        finally:
            if dataset is not None:
                try:
                    dataset.FlushCache()
                except Exception:
                    pass
            band = None
            dataset = None
            raster_ops._restore_gdal_cache(gdal, previous_cache)
