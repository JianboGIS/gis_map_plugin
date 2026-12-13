"""Focused Phase 12 bounded-memory raster streaming tests.

The virtualenv tests exercise the pure window arithmetic and parity against the
historical full-array helper.  The integration test runs a child script in the
real QGIS Python runtime and requires byte-identical Float32 output between the
streamed and full-array paths, including NoData/NaN/Inf cells.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from gismap_mcp.qgis_worker import raster_blocks, raster_ops, turbo


def _evaluator(expression: str, aliases=("a", "b")):
    return raster_ops._raster_evaluator(expression, list(aliases))


def _streamed(layers, shape, expression, nodata, pixels):
    """Run stream_raster_blocks into a preallocated array."""

    result = np.full(shape, np.float32(123456.0), dtype=np.float32)
    max_window = {"pixels": 0}

    def read_window(alias, y0, y1, x0, x1):
        max_window["pixels"] = max(max_window["pixels"], (y1 - y0) * (x1 - x0))
        return next(
            layer.array[y0:y1, x0:x1] for name, layer in layers if name == alias
        )

    def write_window(y0, x0, block):
        result[y0 : y0 + block.shape[0], x0 : x0 + block.shape[1]] = block

    raster_blocks.stream_raster_blocks(
        [(name, layer.nodata) for name, layer in layers],
        shape,
        _evaluator(expression),
        nodata,
        read_window=read_window,
        write_window=write_window,
        pixels=pixels,
    )
    return result, max_window["pixels"]


@pytest.mark.parametrize("pixels", [1, 3, 7, 10, 524288])
@pytest.mark.parametrize(
    "expression",
    [
        "a@1",
        "a@1 * 0.5 + b@1 * 2",
        "1/a@1",
        "a@1^2",
        "where(a@1 >= b@1, a@1, b@1)",
        "a@1 < 0 OR b@1 > 10",
    ],
)
def test_streamed_blocks_match_full_array_helper(pixels, expression):
    generator = np.random.default_rng(1234)
    first = generator.normal(5.0, 2.0, (17, 23)).astype(np.float32)
    second = generator.normal(-2.0, 4.0, (17, 23)).astype(np.float32)
    # Stress every NoData branch: sentinel, NaN, ±Inf and valid zero.
    first[0, 0] = -99.0
    first[1:4, 2:6] = -99.0
    first[5, 5] = np.float32("nan")
    first[6, 6] = np.float32("inf")
    first[7, 7] = np.float32("-inf")
    first[8, 8] = 0.0
    second[2, 2] = -99.0
    second[3, 3] = np.float32("nan")

    layers = [
        ("a", SimpleNamespace(array=first.copy(), nodata=-99.0)),
        ("b", SimpleNamespace(array=second.copy(), nodata=-99.0)),
    ]
    expected = raster_blocks.calculate_blocks(
        layers, first.shape, _evaluator(expression), -9999.0, pixels=pixels
    )
    actual, largest = _streamed(layers, first.shape, expression, -9999.0, pixels)
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(first, layers[0][1].array)
    np.testing.assert_array_equal(second, layers[1][1].array)
    # Bounded temporary arrays: no window exceeds the requested pixel budget.
    assert largest <= pixels
    # Uninitialised destination must be fully overwritten.
    assert not np.any(actual == np.float32(123456.0))


def test_streamed_blocks_handle_none_nodata_and_views():
    source = np.array([[0.0, -1.0], [np.nan, 4.0]], dtype=np.float32)
    layer = SimpleNamespace(array=source.copy(), nodata=None)
    actual, _ = _streamed([("a", layer)], source.shape, "a@1", -9999.0, 1)
    expected = np.array([[0.0, -1.0], [-9999.0, 4.0]], dtype=np.float32)
    np.testing.assert_array_equal(actual, expected)
    # The expression returned a view of the source; it must not be mutated.
    np.testing.assert_array_equal(layer.array, source)


def test_iter_block_windows_covers_every_cell_once():
    shape = (5, 7)
    windows = list(raster_blocks.iter_block_windows(shape, pixels=4))
    assert windows
    covered = np.zeros(shape, dtype=int)
    for y0, y1, x0, x1 in windows:
        assert 0 <= y0 < y1 <= shape[0]
        assert 0 <= x0 < x1 <= shape[1]
        assert (y1 - y0) * (x1 - x0) <= 4
        covered[y0:y1, x0:x1] += 1
    np.testing.assert_array_equal(covered, np.ones(shape, dtype=int))


def test_stream_reader_shape_mismatch_is_rejected():
    def read_window(alias, y0, y1, x0, x1):
        return np.zeros((1, 1), dtype=np.float32)

    with pytest.raises(ValueError, match="returned shape"):
        raster_blocks.stream_raster_blocks(
            [("a", None)],
            (4, 4),
            _evaluator("a@1"),
            -9999.0,
            read_window=read_window,
            write_window=lambda y, x, block: None,
        )


def test_streaming_toggle_and_block_override(monkeypatch):
    assert raster_ops._raster_stream_enabled() is True
    monkeypatch.setenv("GISMAP_RASTER_STREAM", "0")
    assert raster_ops._raster_stream_enabled() is False
    monkeypatch.setenv("GISMAP_RASTER_STREAM", "off")
    assert raster_ops._raster_stream_enabled() is False
    monkeypatch.delenv("GISMAP_RASTER_STREAM")
    monkeypatch.setenv("GISMAP_RASTER_BLOCK_PIXELS", "4096")
    assert raster_ops._raster_block_pixels() == 4096
    monkeypatch.setenv("GISMAP_RASTER_BLOCK_PIXELS", "not-a-number")
    assert raster_ops._raster_block_pixels() == raster_blocks.DEFAULT_BLOCK_PIXELS


def test_gdal_cache_is_shrunk_and_restored():
    class FakeGDAL:
        def __init__(self) -> None:
            self.cache = 200 * 1024 * 1024

        def GetCacheMax(self):
            return self.cache

        def SetCacheMax(self, value):
            self.cache = value

    fake = FakeGDAL()
    previous = raster_ops._shrink_gdal_cache(fake, raster_blocks.DEFAULT_BLOCK_PIXELS)
    assert previous == 200 * 1024 * 1024
    assert fake.cache == 64 * 1024 * 1024
    raster_ops._restore_gdal_cache(fake, previous)
    assert fake.cache == previous

    smaller = FakeGDAL()
    smaller.cache = 16 * 1024 * 1024
    assert raster_ops._shrink_gdal_cache(smaller, 1024) is None
    assert smaller.cache == 16 * 1024 * 1024


def test_turbo_exposes_streaming_helper():
    assert turbo.fast_raster_calculator is raster_ops.fast_raster_calculator
    assert raster_ops.DEFAULT_BLOCK_PIXELS == raster_blocks.DEFAULT_BLOCK_PIXELS


# ---------------------------------------------------------------------------
# Real QGIS child
# ---------------------------------------------------------------------------

_CHILD = r'''
import json
import os
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal, osr

from gismap_mcp.qgis_worker import raster_ops, turbo

root = Path(sys.argv[1])
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GISMAP_TURBO", "1")

HEIGHT, WIDTH = 37, 53
GT = (100.0, 2.0, 0.0, 500.0, 0.0, -2.0)


def make(offset, extra_holes):
    array = (
        np.arange(HEIGHT * WIDTH, dtype=np.float32).reshape(HEIGHT, WIDTH) * 0.25
        + np.float32(offset)
    ).astype(np.float32)
    array[0, 0] = -9999.0
    array[3:6, 2:9] = -9999.0
    array[10, 20] = np.float32("nan")
    array[11, 21] = np.float32("inf")
    array[12, 22] = np.float32("-inf")
    array[0, 5] = 0.0
    for y, x in extra_holes:
        array[y, x] = -9999.0
    return array


a = make(0.0, [(20, 30), (21, 31)])
b = make(3.0, [(30, 40), (31, 41)])
crs = osr.SpatialReference()
crs.ImportFromEPSG(32650)
wkt = crs.ExportToWkt()
for name, array in (("a", a), ("b", b)):
    turbo.write_raster_mem_or_disk(
        turbo.MemRaster(array, GT, wkt, "EPSG:32650", -9999.0, "Float32"),
        root / f"{name}.tif",
    )

expr = '"a@1" * 0.5 + "b@1" * 2'
layers = [("a", root / "a.tif"), ("b", root / "b.tif")]
results = {}
for mode in ("full", "stream"):
    os.environ["GISMAP_RASTER_STREAM"] = "1" if mode == "stream" else "0"
    output = root / f"out_{mode}.tif"
    result = turbo.fast_raster_calculator(layers, expr, output)
    assert result, mode
    loaded = turbo.load_mem_raster(output)
    results[mode] = (result, loaded)

full_result, full = results["full"]
stream_result, stream = results["stream"]
assert full_result["io_mode"] == "full_array", full_result.get("io_mode")
assert stream_result["io_mode"] == "block_stream", stream_result.get("io_mode")
np.testing.assert_array_equal(full.array, stream.array)
np.testing.assert_array_equal(
    full.array == np.float32(-9999.0), stream.array == np.float32(-9999.0)
)
for key in ("crs", "bbox", "dimensions", "pixel_size", "band_count", "layer_type"):
    assert full_result[key] == stream_result[key], key

first = np.asarray(a, dtype=np.float32)
second = np.asarray(b, dtype=np.float32)
reference = first * np.float32(0.5) + second * np.float32(2.0)
invalid = ~np.isfinite(first) | ~np.isfinite(second)
invalid |= first == np.float32(-9999.0)
invalid |= second == np.float32(-9999.0)
reference = reference.astype(np.float32)
invalid |= ~np.isfinite(reference)
reference[invalid] = np.float32(-9999.0)
np.testing.assert_array_equal(full.array, reference)

# Great-circle-friendly metadata sanity: CRS/bbox survive block streaming.
assert stream_result["crs"]["authid"] == "EPSG:32650"
assert stream_result["dimensions"] == {"width": WIDTH, "height": HEIGHT}
assert stream_result["bbox"] == [100.0, 500.0 - 2 * HEIGHT, 100.0 + 2 * WIDTH, 500.0]

# Streaming restores process-global GDAL cache settings on both success and
# failure. Force a small block size so the injected failure happens after one
# output window has already been written, then verify the partial file is gone.
old_cache = int(gdal.GetCacheMax())
gdal.SetCacheMax(200 * 1024 * 1024)
try:
    os.environ["GISMAP_RASTER_STREAM"] = "1"
    os.environ["GISMAP_RASTER_BLOCK_PIXELS"] = "100"
    success = turbo.fast_raster_calculator(
        layers, expr, root / "out_cache_success.tif"
    )
    assert success["io_mode"] == "block_stream"
    assert int(gdal.GetCacheMax()) == 200 * 1024 * 1024

    output_partial = root / "out_partial_failure.tif"
    source_type = raster_ops._RasterWindowSource
    original_read = source_type.read
    read_count = [0]

    def fail_after_first_window(self, *args, **kwargs):
        read_count[0] += 1
        if read_count[0] == 3:
            raise RuntimeError("injected read failure after first output window")
        return original_read(self, *args, **kwargs)

    source_type.read = fail_after_first_window
    try:
        failed = raster_ops._try_block_stream(
            [("a", root / "a.tif"), ("b", root / "b.tif")],
            expr,
            output_partial,
            started=0.0,
            extent=None,
            cell_size=None,
            crs_authid=None,
        )
    finally:
        source_type.read = original_read
    assert failed is None
    assert not output_partial.exists()
    assert int(gdal.GetCacheMax()) == 200 * 1024 * 1024
finally:
    gdal.SetCacheMax(old_cache)

# Explicit extent/cell-size keeps the full-array path and the same result.
os.environ["GISMAP_RASTER_STREAM"] = "1"
extent = [100.0, 500.0 - 2 * HEIGHT, 100.0 + 2 * WIDTH, 500.0]
explicit = turbo.fast_raster_calculator(
    layers, expr, root / "out_explicit.tif", extent=extent, cell_size=2.0
)
assert explicit["io_mode"] == "full_array", explicit.get("io_mode")
np.testing.assert_array_equal(
    turbo.load_mem_raster(root / "out_explicit.tif").array, reference
)

# Unaligned inputs still use the warp-capable full-array path.
shifted = turbo.MemRaster(
    b.copy(),
    (100.0 + 2.0, 2.0, 0.0, 500.0, 0.0, -2.0),
    wkt,
    "EPSG:32650",
    -9999.0,
    "Float32",
)
turbo.write_raster_mem_or_disk(shifted, root / "b_shifted.tif")
misaligned = turbo.fast_raster_calculator(
    [("a", root / "a.tif"), ("b", root / "b_shifted.tif")],
    '"a@1" + "b@1"',
    root / "out_misaligned.tif",
)
assert misaligned["io_mode"] == "full_array", misaligned.get("io_mode")
assert turbo.load_mem_raster(root / "out_misaligned.tif").shape == (HEIGHT, WIDTH)

nodata_cells = int((stream.array == np.float32(-9999.0)).sum())
assert nodata_cells > 0
print(json.dumps({
    "ok": True,
    "nodata_cells": nodata_cells,
    "full_io_mode": full_result["io_mode"],
    "stream_io_mode": stream_result["io_mode"],
    "misaligned_io_mode": misaligned["io_mode"],
}))
'''


@pytest.mark.integration
def test_raster_streaming_qgis_parity(tmp_path):
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))

    script = tmp_path / "phase12_stream_child.py"
    script.write_text(_CHILD, encoding="utf-8")
    repo_root = Path(__file__).resolve().parents[1]
    environment = installation.build_env(
        extra_pythonpath=[repo_root / "src"]
    )
    environment["QT_QPA_PLATFORM"] = "offscreen"
    completed = subprocess.run(
        installation.build_python_command(script, [str(tmp_path)]),
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True
    assert payload["full_io_mode"] == "full_array"
    assert payload["stream_io_mode"] == "block_stream"
    assert payload["misaligned_io_mode"] == "full_array"
    assert payload["nodata_cells"] > 0
