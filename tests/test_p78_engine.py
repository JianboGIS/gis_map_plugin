import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pytest

from gismap_mcp.qgis_worker import turbo
from gismap_mcp.qgis_worker import workflow_cache as cache
from gismap_mcp.qgis_worker.raster_blocks import calculate_blocks


@pytest.mark.parametrize("pixels", [1, 3, 10, 524288])
def test_windows(pixels):
    raw = np.array([[0, -99, np.inf, np.nan], [1e38, -1e38, 1, 2]], np.float32)
    layer = SimpleNamespace(array=raw.copy(), nodata=-99)
    for expr in ("a@1", "a@1^2", "1/a@1", "3"):

        def evaluate(env, expr=expr):
            return turbo.evaluate_raster_ast(expr, env, ["a"])

        expected = evaluate({"a": raw})
        expected = np.where(
            (raw == -99) | ~np.isfinite(raw) | ~np.isfinite(expected),
            np.float32(-9999),
            expected,
        )
        actual = calculate_blocks(
            [("a", layer)], raw.shape, evaluate, -9999, pixels=pixels
        )
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(layer.array, raw)


def test_restore_rollback(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    targets = [tmp_path / name for name in ("a", "b")]
    for f in targets:
        f.write_bytes(b"new")
    cache.save_cached_workflow("test", {}, targets, cache_dir=root)
    for f in targets:
        f.write_bytes(b"old")

    def fail(*args):
        raise OSError("commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(cache, "_save_metadata", fail)
        cache.save_cached_workflow("test", {}, targets, cache_dir=root)
        meta = root / "test.json"
        data = json.loads(meta.read_text())
        data["_cached_outputs"][0]["target_mtime_ns"] = -1
        meta.write_text(json.dumps(data))
        assert cache.try_load_cached_workflow("test", cache_dir=root) is None
    assert all(f.read_bytes() == b"old" for f in targets)
    assert not list(tmp_path.rglob("*.tmp"))
    assert cache.try_load_cached_workflow("test", cache_dir=root)
    assert all(f.read_bytes() == b"new" for f in targets)


def test_concurrent_lru(tmp_path):
    root = tmp_path / "cache"
    src = tmp_path / "map.png"
    src.write_bytes(b"ok")
    a, b = "a" * 32, "b" * 32

    def access(i):
        if i % 2:
            cache.save_cached_workflow(a, {"i": i}, [src], cache_dir=root)
        assert cache.try_load_cached_workflow(a, cache_dir=root)["cache_hit"]

    cache.save_cached_workflow(a, {}, [src], cache_dir=root)
    cache.save_cached_workflow(b, {}, [src], cache_dir=root)
    os.utime(root / (b + ".json"), (1000, 1000))
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(access, range(24)))
    cache.prune(root, (root / (a + ".json")).stat().st_size + 2)
    assert cache.try_load_cached_workflow(a, cache_dir=root)
    assert not cache.try_load_cached_workflow(b, cache_dir=root)
    assert not list(root.rglob("*.tmp"))


def _share_workflow(root, src, barrier):
    barrier.wait(timeout=30)
    for i in range(3):
        cache.save_cached_workflow("shared", {"i": i}, [src], cache_dir=root)
        assert cache.try_load_cached_workflow("shared", cache_dir=root)["cache_hit"]


def test_process_cache_contention(tmp_path):
    root = tmp_path / "cache"
    src = tmp_path / "map.png"
    src.write_bytes(b"same data")
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    workers = [
        ctx.Process(target=_share_workflow, args=(root, src, barrier))
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(45)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join()
    src.unlink()
    assert cache.try_load_cached_workflow("shared", cache_dir=root)["cache_hit"]
    assert src.read_bytes() == b"same data"
    assert not list(tmp_path.rglob("*.tmp"))


def test_cache_cost(tmp_path):
    root = tmp_path / "cache"
    src = tmp_path / "input.tif"
    src.write_bytes(bytes(20 * 1024**2))
    side = tmp_path / "input.tif.aux.xml"
    side.write_bytes(b"abc")
    key = cache.workflow_fingerprint(str(src))
    t = perf_counter()
    cache.save_cached_workflow(key, {}, [src], cache_dir=root)
    saved = perf_counter()
    assert cache.try_load_cached_workflow(key, cache_dir=root)
    hit = perf_counter()
    side.write_bytes(b"def")
    assert not cache.try_load_cached_workflow(key, cache_dir=root)
    side.write_bytes(b"abc")
    for f in (src, root / key / "0_input.tif"):
        st = f.stat()
        with f.open("r+b") as stream:
            stream.seek(1234567)
            stream.write(b"x")
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert key != cache.workflow_fingerprint(str(src))
    start = perf_counter()
    assert not cache.try_load_cached_workflow(key, cache_dir=root)
    print(
        "20 MiB save, hit, invalid (s)", saved - t, hit - saved, perf_counter() - start
    )
    assert src.read_bytes()[1234567] == 120
    assert not list(tmp_path.rglob("*.tmp"))
