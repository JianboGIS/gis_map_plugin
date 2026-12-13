"""Pointwise raster algebra with bounded temporary arrays.

Two callers share the exact same arithmetic:

* :func:`calculate_blocks` evaluates over in-memory arrays (the historical
  behaviour, kept for workflow/memory virtual datasets);
* :func:`stream_raster_blocks` evaluates window-by-window through caller
  supplied ``read_window``/``write_window`` callables, so a large on-disk
  raster can be processed without materialising a full input or output array.

Both functions iterate the same windows in the same order and apply NoData with
the same rules, which is what makes the parity tests meaningful.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

# ~4 MiB of float32 per block.  Small enough that peak memory stays bounded on
# multi-gigapixel rasters, large enough that NumPy/GDAL call overhead is tiny.
DEFAULT_BLOCK_PIXELS = 524288


def iter_block_windows(
    shape: Sequence[int], pixels: int = DEFAULT_BLOCK_PIXELS
) -> Iterable[tuple[int, int, int, int]]:
    """Yield ``(y0, y1, x0, x1)`` windows covering *shape* with bounded pixels."""

    height, width = int(shape[0]), int(shape[1])
    if height <= 0 or width <= 0:
        return
    step = max(1, int(pixels))
    rows = max(1, step // width)
    for y0 in range(0, height, rows):
        y1 = min(height, y0 + rows)
        for x0 in range(0, width, step):
            x1 = min(width, x0 + step)
            yield y0, y1, x0, x1


def stream_raster_blocks(
    sources: Sequence[tuple[str, float | None]],
    shape: Sequence[int],
    evaluate: Callable[[dict[str, Any]], Any],
    nodata: float,
    *,
    read_window: Callable[[str, int, int, int, int], Any],
    write_window: Callable[[int, int, Any], None],
    pixels: int = DEFAULT_BLOCK_PIXELS,
) -> None:
    """Evaluate *evaluate* per window and hand each block to ``write_window``.

    ``sources`` is ``[(alias, source_nodata_or_None), ...]``.  ``read_window``
    receives ``(alias, y0, y1, x0, x1)`` and must return a 2-D array of exactly
    that shape (row-major, top-left origin).  Invalid source cells (non-finite
    values or equality with the declared source NoData) become *nodata* in the
    output; non-finite expression results are treated the same way.
    """

    import numpy as np

    aliases: list[str] = []
    nodata_by_alias: dict[str, float | None] = {}
    for alias, source_nodata in sources:
        aliases.append(str(alias))
        nodata_by_alias[str(alias)] = source_nodata
    if not aliases:
        raise ValueError("at least one raster source is required")

    for y0, y1, x0, x1 in iter_block_windows(shape, pixels):
        invalid = np.zeros((y1 - y0, x1 - x0), dtype=bool)
        arrays: dict[str, Any] = {}
        for alias in aliases:
            values = np.asarray(read_window(alias, y0, y1, x0, x1)).astype(
                np.float32, copy=False
            )
            if values.shape != invalid.shape:
                raise ValueError(
                    f"window reader for {alias!r} returned shape {values.shape}, "
                    f"expected {invalid.shape}"
                )
            invalid |= ~np.isfinite(values)
            source_nodata = nodata_by_alias[alias]
            if source_nodata is not None:
                invalid |= values == np.float32(source_nodata)
            arrays[alias] = values
        block = np.empty(invalid.shape, dtype=np.float32)
        block[:] = evaluate(arrays)
        invalid |= ~np.isfinite(block)
        block[invalid] = np.float32(nodata)
        write_window(y0, x0, block)


def calculate_blocks(
    layers,
    shape,
    evaluate,
    nodata,
    *,
    pixels: int = DEFAULT_BLOCK_PIXELS,
):
    """Keep aligned in-memory sources intact, including when the expression is a view.

    This is the historical full-array helper.  It delegates to the shared
    windowed arithmetic so streaming and in-memory calculations cannot drift.
    """

    import numpy as np

    result = np.empty(shape, dtype=np.float32)
    by_alias = {}
    sources: list[tuple[str, float | None]] = []
    for alias, layer in layers:
        by_alias[alias] = layer
        sources.append((alias, layer.nodata))

    def read_window(alias: str, y0: int, y1: int, x0: int, x1: int):
        return by_alias[alias].array[y0:y1, x0:x1]

    def write_window(y0: int, x0: int, block) -> None:
        result[y0 : y0 + block.shape[0], x0 : x0 + block.shape[1]] = block

    stream_raster_blocks(
        sources,
        shape,
        evaluate,
        nodata,
        read_window=read_window,
        write_window=write_window,
        pixels=pixels,
    )
    return result
