"""Run pytest -s tests/test_p71_engine.py to include the seeded timing sample."""
import os
from pathlib import Path
from statistics import median
import subprocess
import timeit

import numpy as np

from gismap_mcp.qgis_worker import turbo, workflow_cache


def test_kde_boundary():
    for index in range(5):
        values, missing = turbo._window_kde([0], [0], [1], 5, 1, 0.3 / 0.1, index)
        assert missing.tolist() == [[False, False, False, False, True]]
        assert values[0, 3] == int(index == 2)


def test_spacing():
    dem = np.tile(np.arange(5) * 1e-13, (5, 1))

    def illuminate(dx):
        return turbo._hillshade_illumination(
            dem, np.isfinite(dem), azimuth=270, altitude=45, scale=1,
            z_factor=1, multidirectional=False, x_resolution=dx, y_resolution=1e-13,
        )

    np.testing.assert_allclose(illuminate(1e-13)[1:-1, 1:-1], 1, atol=1e-6)
    for invalid in (0, -1, np.inf, np.nan):
        with np.testing.assert_raises(ValueError):
            illuminate(invalid)


def test_companion_invalidation(tmp_path):
    store = turbo.MemoryDatasetStore()
    src = tmp_path / "points.shp"
    src.touch()
    dbf = src.with_suffix(".dbf")
    layer = turbo.MemVector(None, "EPSG:32650", "Point")
    for change in (dbf.touch, lambda: dbf.write_bytes(b"weight"), dbf.unlink):
        store.put_cached_file(src, layer)
        assert store.get_cached_file(src) is layer
        change()
        assert store.get_cached_file(src) is None


def test_cache_content(tmp_path):
    cache = tmp_path / "cache"
    target = tmp_path / "map.png"
    target.write_bytes(b"good")
    key = workflow_cache.workflow_fingerprint({"output_path": str(target)})
    workflow_cache.save_cached_workflow(key, {}, [target], cache_dir=cache)
    stamp = target.stat().st_mtime_ns
    target.write_bytes(b"oops")
    os.utime(target, ns=(stamp, stamp))
    assert workflow_cache.try_load_cached_workflow(key, cache_dir=cache)["cache_hit"]
    assert target.read_bytes() == b"good"
    (cache / key / "0_map.png").write_bytes(b"oops")
    assert workflow_cache.try_load_cached_workflow(key, cache_dir=cache) is None


def test_kde_benchmark():
    rng = np.random.default_rng(71)
    x, y = rng.uniform(0, 512, (2, 1000))
    weights = np.ones(len(x))

    def sample():
        return turbo._window_kde(x, y, weights, 512, 512, 8, 0)

    assert sample()[0].max() > 0
    print(
        "window KDE median ms",
        round(1000 * median(timeit.repeat(sample, number=1, repeat=7)), 2),
    )


def _warp():
    from osgeo import osr

    crs = osr.SpatialReference()
    crs.ImportFromEPSG(32650)
    arr = np.array([[4000000001, 8], [0, 15]], dtype=np.uint32)
    src = turbo.MemRaster(arr, (0, 1, 0, 2, 0, -1), crs.ExportToWkt(), "EPSG:32650", 0)
    turbo.STORE.put_mem("mem://src", src)
    for mode, expected in [(7, 4000000001), (8, 8), (9, 15)]:
        assert turbo.fast_warp_raster(
            "mem://src", "mem://dst", resampling=mode, target_resolution=2,
        )
        dst = turbo.load_mem_raster("mem://dst")
        assert dst.nodata == 0
        assert dst.array.tolist() == [[expected]], (mode, dst.array)


if __name__ == "__main__":
    _warp()
else:
    import pytest

    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    @pytest.mark.integration
    def test_warp():
        try:
            install = find_qgis()
        except QGISEnvironmentError as exc:
            pytest.skip(str(exc))
        env = install.build_env(
            extra_pythonpath=[Path(__file__).resolve().parents[1] / "src"]
        )
        env["GISMAP_TURBO"] = "1"
        subprocess.run(
            install.build_python_command(__file__), env=env, check=True, timeout=90
        )
