"""Unit and PyQGIS integration tests for turbo fast paths, DAG workflows,
parallel worker pools, prewarming, and persistent desktop isolated workers.
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from types import ModuleType
import sys

import pytest

from gismap_mcp.backends.base import QGISBackend
from gismap_mcp.backends.desktop import DesktopBridgeBackend
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker import styling, turbo, workflow
from gismap_mcp.qgis_worker.processing import ProcessingError
from gismap_mcp.server import BackendManager
from gismap_mcp.utils.presets import load_presets


# ---------------------------------------------------------------------------
# Pure helpers & DAG scheduler unit tests (run in plain .venv without PyQGIS)
# ---------------------------------------------------------------------------


def test_preprocess_qgis_raster_expr_rewrites_operators():
    py_expr, token_map = turbo.preprocess_qgis_raster_expr(
        '("dem@1" > 100 AND s@1 <= 25) OR wc@1 = 80 OR wc@1 <> 90',
        ["dem", "s", "wc"],
    )
    assert "==" in py_expr
    assert "!=" in py_expr
    assert " and " in py_expr
    assert " or " in py_expr
    assert set(token_map.values()) == {("dem", 1), ("s", 1), ("wc", 1)}

    with pytest.raises(ValueError, match="Unmapped"):
        turbo.preprocess_qgis_raster_expr("unknown@1 * 2", ["dem"])


def test_memory_dataset_store_put_get_clear_and_stat_invalidation(tmp_path):
    store = turbo.MemoryDatasetStore(max_cached_files=2)
    uri = "mem://wf_abc/layer1"
    dummy_vec = turbo.MemVector(gdf=None, authid="EPSG:4526", geometry_type="Polygon")
    store.put_mem(uri, dummy_vec)
    assert store.get_mem(uri) is dummy_vec
    store.clear_prefix("mem://wf_abc/")
    assert store.get_mem(uri) is None

    f1 = tmp_path / "a.gpkg"
    f1.write_text("v1", encoding="utf-8")
    store.put_cached_file(f1, dummy_vec)
    assert store.get_cached_file(f1) is dummy_vec
    store.invalidate_path(f1)
    assert store.get_cached_file(f1) is None


def test_extract_and_resolve_workflow_refs():
    params = {
        "input_path": "$step_reproj.output_path",
        "extent": ["$c.bbox[0]", "$c.bbox[1]", "$c.bbox[2]", "$c.bbox[3]"],
        "subtitle": "CRS=${step_reproj.crs.authid}",
    }
    assert workflow.extract_referenced_steps(params) == {"step_reproj", "c"}
    results = {
        "step_reproj": {"output_path": "mem://r1", "crs": {"authid": "EPSG:4526"}},
        "c": {"bbox": [1.0, 2.0, 3.0, 4.0]},
    }
    resolved = workflow.resolve_refs(params, results)
    assert resolved["input_path"] == "mem://r1"
    assert resolved["extent"] == [1.0, 2.0, 3.0, 4.0]
    assert resolved["subtitle"] == "CRS=EPSG:4526"


def test_workflow_executes_independent_branches_in_parallel():
    active = 0
    peak = 0
    guard = threading.Lock()

    def fake_exec(action: str, params: dict):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.06)
            return {
                "output_path": params.get("output_path")
                or f"out/{params.get('tag')}.gpkg",
                "tag": params.get("tag"),
            }
        finally:
            with guard:
                active -= 1

    res = workflow.run_workflow(
        {
            "max_workers": 4,
            "steps": [
                {
                    "id": "b1",
                    "action": "reproject_layer",
                    "params": {"tag": "b1"},
                    "persist": False,
                },
                {
                    "id": "b2",
                    "action": "reproject_layer",
                    "params": {"tag": "b2"},
                    "persist": False,
                },
                {
                    "id": "b3",
                    "action": "reproject_layer",
                    "params": {"tag": "b3"},
                    "persist": False,
                },
                {
                    "id": "join",
                    "action": "clip_layer",
                    "params": {
                        "input_path": "$b1.output_path",
                        "mask_path": "$b2.output_path",
                        "extra": "$b3.output_path",
                    },
                    "persist": True,
                },
            ],
        },
        executor=fake_exec,
    )
    assert peak >= 2, "independent DAG branches should run concurrently"
    assert res["step_count"] == 4
    assert res["steps"]["b1"]["output_path"].startswith("mem://wf_")
    assert (
        "mem://wf_" in res["steps"]["join"]["result"].get("output_path", "")
        or res["steps"]["join"]["output_path"]
    )


def test_workflow_validation_rejects_cycles_unknown_deps_and_duplicate_outputs(
    tmp_path,
):
    with pytest.raises(ProcessingError, match="cycle"):
        workflow.run_workflow(
            {
                "steps": [
                    {
                        "id": "a",
                        "action": "inspect_layer",
                        "params": {"p": "$b.output_path"},
                    },
                    {
                        "id": "b",
                        "action": "inspect_layer",
                        "params": {"p": "$a.output_path"},
                    },
                ]
            },
            executor=lambda a, p: {},
        )

    with pytest.raises(ProcessingError, match="unknown step"):
        workflow.run_workflow(
            {
                "steps": [
                    {
                        "id": "a",
                        "action": "inspect_layer",
                        "params": {},
                        "depends_on": ["missing"],
                    }
                ]
            },
            executor=lambda a, p: {},
        )

    dup = tmp_path / "same.gpkg"
    with pytest.raises(ProcessingError) as excinfo:
        workflow.run_workflow(
            {
                "steps": [
                    {
                        "id": "a",
                        "action": "reproject_layer",
                        "params": {"output_path": str(dup)},
                    },
                    {
                        "id": "b",
                        "action": "clip_layer",
                        "params": {"output_path": str(dup)},
                    },
                ]
            },
            executor=lambda a, p: {},
        )
    assert excinfo.value.code == "OUTPUT_PATH_CONFLICT"


def test_workflow_cache_roundtrip_hits_on_unchanged_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_CACHE_DIR", str(tmp_path / "cache"))
    src = tmp_path / "in.geojson"
    src.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")
    out = tmp_path / "out.gpkg"
    calls = 0

    def fake_exec(action: str, params: dict):
        nonlocal calls
        calls += 1
        Path(params["output_path"]).write_text("gpkg-bytes", encoding="utf-8")
        return {"output_path": params["output_path"]}

    steps = [
        {
            "id": "s1",
            "action": "reproject_layer",
            "params": {"input_path": str(src), "output_path": str(out)},
        }
    ]
    r1 = workflow.run_workflow({"steps": steps, "use_cache": True}, executor=fake_exec)
    assert r1["cache_hit"] is False
    assert calls == 1

    # Even if output is removed, cache restores it without re-running executor
    out.unlink()
    r2 = workflow.run_workflow({"steps": steps, "use_cache": True}, executor=fake_exec)
    assert r2["cache_hit"] is True
    assert calls == 1
    assert out.read_text(encoding="utf-8") == "gpkg-bytes"


def test_workflow_cache_reuses_intra_workflow_generated_files_and_inline_exports(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GISMAP_CACHE_DIR", str(tmp_path / "cache"))
    src = tmp_path / "in.geojson"
    src.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")
    mid = tmp_path / "mid.gpkg"
    proj = tmp_path / "map.qgz"
    exp_dir = tmp_path / "exports"
    png = exp_dir / "fig1.png"
    calls = 0

    def fake_exec(action: str, params: dict):
        nonlocal calls
        calls += 1
        if action == "reproject_layer":
            p = Path(params["output_path"])
            p.write_text(f"mid-v{calls}", encoding="utf-8")
            return {"output_path": str(p)}
        if action == "create_map_layout":
            proj_p = Path(params["project_path"])
            proj_p.write_text(f"qgz-v{calls}", encoding="utf-8")
            exp_dir.mkdir(parents=True, exist_ok=True)
            png.write_bytes(b"PNGDATA")
            return {
                "project_path": str(proj_p),
                "export": {
                    "ok": True,
                    "exports": [{"format": "png", "path": str(png)}],
                },
            }
        raise AssertionError(action)

    steps = [
        {
            "id": "s1",
            "action": "reproject_layer",
            "params": {"input_path": str(src), "output_path": str(mid)},
        },
        {
            "id": "s2",
            "action": "create_map_layout",
            "depends_on": ["s1"],
            "params": {
                "project_path": str(proj),
                "layers": [{"path": str(mid)}],
                "export": {
                    "output_dir": str(exp_dir),
                    "filename_prefix": "fig1",
                    "formats": ["png"],
                },
            },
        },
    ]
    r1 = workflow.run_workflow({"steps": steps, "use_cache": True}, executor=fake_exec)
    assert r1["cache_hit"] is False
    assert calls == 2

    # Mutate generated intermediate file (simulating overwrite) and remove inline
    # export PNG
    mid.write_text("mid-overwritten-same-workflow", encoding="utf-8")
    png.unlink()
    r2 = workflow.run_workflow({"steps": steps, "use_cache": True}, executor=fake_exec)
    assert r2["cache_hit"] is True
    assert calls == 2
    assert png.read_bytes() == b"PNGDATA"
    assert mid.read_text(encoding="utf-8") == "mid-v1"


def test_batch_executor_preserves_order():
    res = workflow.run_batch(
        {
            "action": "inspect_layer",
            "items": [{"path": f"layer_{i}.gpkg"} for i in range(5)],
            "max_workers": 3,
        },
        executor=lambda a, p: {"path": p["path"], "ok": True},
    )
    assert res["count"] == 5
    assert [r["path"] for r in res["results"]] == [f"layer_{i}.gpkg" for i in range(5)]


# ---------------------------------------------------------------------------
# Cartography compositing & rich labeling helpers (pure Python, no PyQGIS)
# ---------------------------------------------------------------------------


def test_normalize_opacity_accepts_fraction_percentage_and_none():
    assert styling.normalize_opacity(None) == 1.0
    assert styling.normalize_opacity(0) == 0.0
    assert styling.normalize_opacity(0.75) == pytest.approx(0.75)
    assert styling.normalize_opacity(1) == 1.0
    assert styling.normalize_opacity(40) == pytest.approx(0.4)
    assert styling.normalize_opacity("75") == pytest.approx(0.75)


def test_normalize_opacity_rejects_invalid_values():
    for bad in (-0.5, 101, 1e9, float("nan"), float("inf"), "opaque", True):
        with pytest.raises(styling.StylingError) as excinfo:
            styling.normalize_opacity(bad)
        assert excinfo.value.code == "INVALID_PARAMETER"


def test_resolve_blend_mode_maps_supported_names():
    expected = {
        "normal": "SourceOver",
        "multiply": "Multiply",
        "screen": "Screen",
        "overlay": "Overlay",
        "darken": "Darken",
        "lighten": "Lighten",
        "soft_light": "SoftLight",
        "hard_light": "HardLight",
    }
    for name, suffix in expected.items():
        canonical, mode = styling.resolve_blend_mode(name)
        assert canonical == name
        if mode is not None:  # Qt is absent in the plain server .venv
            assert suffix.lower() in str(mode).lower()
    assert styling.resolve_blend_mode(None)[0] == "normal"
    assert styling.resolve_blend_mode("SOFT-LIGHT")[0] == "soft_light"


def test_resolve_blend_mode_rejects_unknown_modes():
    with pytest.raises(styling.StylingError) as excinfo:
        styling.resolve_blend_mode("dissolve")
    assert excinfo.value.code == "INVALID_PARAMETER"


def test_label_placement_supports_rich_vector_placements():
    expected = {
        "centroid": "Horizontal",
        "over_polygon": "Horizontal",
        "above_polygon": "Horizontal",
        "offset": "OffsetFromPoint",
        "point": "OverPoint",
    }
    for key, enum_name in expected.items():
        assert styling._LABEL_PLACEMENT[key] == enum_name
    assert {
        "OverPoint",
        "AroundPoint",
        "Horizontal",
        "Curved",
        "Line",
        "Free",
        "PerimeterCurved",
    }.issubset(set(styling._LABEL_PLACEMENT.values()))


def test_hillshade_algorithms_skip_the_qt_singleton_lock():
    for algorithm_id in ("gdal:hillshade", "native:hillshade", "native:slope"):
        assert (
            workflow._needs_qt_lock(
                "run_qgis_algorithm", {"algorithm_id": algorithm_id}
            )
            is False
        )
    assert (
        workflow._needs_qt_lock(
            "run_qgis_algorithm", {"algorithm_id": "native:buffer"}
        )
        is True
    )


# ---------------------------------------------------------------------------
# Backend concurrency, prewarm, fast discovery check, and Desktop worker reuse
# ---------------------------------------------------------------------------


def test_preset_library_stat_cache_hits_and_invalidates(tmp_path):
    user_dir = tmp_path / "presets"
    user_dir.mkdir()
    lib1 = load_presets(user_dir)
    lib2 = load_presets(user_dir)
    assert lib1 is lib2

    # Adding a user override invalidates the cached library automatically
    override = user_dir / "palettes.json"
    override.write_text(
        json.dumps({"palettes": {"custom": ["#000000", "#FFFFFF"]}}), encoding="utf-8"
    )
    lib3 = load_presets(user_dir)
    assert lib3 is not lib1
    assert "custom" in lib3.palettes


def test_desktop_auto_discover_missing_file_skips_tcp_timeout(tmp_path):
    missing = tmp_path / "no_bridge.json"
    backend = DesktopBridgeBackend(
        state_file=missing, auto_discover=True, health_timeout=5.0
    )
    t0 = time.perf_counter()
    try:
        assert backend.is_available() is False
    finally:
        backend.close()
    assert time.perf_counter() - t0 < 0.2


def test_headless_backend_overflow_pool_runs_concurrent_requests():
    import io

    created = []
    lock = threading.Lock()

    class SlowFakeProcess:
        def __init__(self, *args, **kwargs):
            self.stdin = io.BytesIO()
            self._out_r, self._out_w = threading.Event(), []
            self._queue = []
            self._cond = threading.Condition()
            self._alive = True
            self.returncode = None
            with lock:
                created.append(self)

            # Wrap stdin/stdout/stderr using clean pipe-like objects
            import os as _os

            r_fd, w_fd = _os.pipe()
            in_r, in_w = _os.pipe()
            self.stdin = _os.fdopen(in_w, "wb", buffering=0)
            self.stdout = _os.fdopen(r_fd, "rb", buffering=0)
            self.stderr = io.BytesIO(b"")
            self._reply_out = _os.fdopen(w_fd, "wb", buffering=0)
            self._req_in = _os.fdopen(in_r, "rb", buffering=0)

            ready = (
                b'@@GISMAP-RPC@@{"jsonrpc":"2.0","id":null,"ok":true,"event":"ready"}\n'
            )
            self._reply_out.write(ready)
            self._reply_out.flush()
            threading.Thread(target=self._serve, daemon=True).start()

        def _serve(self):
            while self._alive:
                line = self._req_in.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                if req["action"] == "shutdown":
                    break
                time.sleep(0.08)
                resp = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": req["id"],
                        "ok": True,
                        "result": {"worker_id": id(self)},
                    }
                ).encode("utf-8")
                self._reply_out.write(b"@@GISMAP-RPC@@" + resp + b"\n")
                self._reply_out.flush()
            self._alive = False
            try:
                self._reply_out.close()
            except OSError:
                pass

        def poll(self):
            return None if self._alive else 0

        def wait(self, timeout=None):
            self._alive = False
            self.returncode = 0
            return 0

        def terminate(self):
            self._alive = False

        def kill(self):
            self._alive = False

    backend = HeadlessWorkerBackend(
        installation=find_qgis() if False else ModuleType("inst"),
        runner=__file__,
        popen_factory=SlowFakeProcess,
        autostart=False,
        pool_size=2,
    )
    # Bypass find_qgis by injecting lightweight stub methods onto fake installation
    backend.installation.build_env = lambda base: dict(base)
    backend.installation.build_python_command = lambda r: ["python", str(r)]

    results = []

    def _call(idx: int):
        results.append(backend.execute("inspect_layer", {"path": f"x_{idx}.gpkg"}))

    try:
        threads = [threading.Thread(target=_call, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        backend.close()

    assert len(results) == 2
    assert len(created) == 2, "concurrent calls should scale into the second pool slot"


def test_backend_manager_prewarm_runs_in_background():
    started = threading.Event()

    class WarmBackend(QGISBackend):
        def start(self):
            started.set()

        def execute(self, action, params):
            return {}

        def close(self):
            pass

    manager = BackendManager(WarmBackend)
    manager.prewarm()
    assert started.wait(timeout=2.0)
    manager.close()


def test_desktop_plugin_reuses_isolated_worker_when_enabled(monkeypatch):
    from qgis_desktop_plugin.gismap_bridge.actions import DesktopActionRouter

    created = []
    calls = []

    class ReuseWorker:
        def __init__(self, *, autostart):
            created.append(self)

        def execute(self, action, params):
            calls.append((action, params))
            return {"ok": True}

        def close(self):
            calls.append("close")

    headless = ModuleType("gismap_mcp.backends.headless")
    headless.HeadlessWorkerBackend = ReuseWorker
    monkeypatch.setitem(sys.modules, headless.__name__, headless)

    iface = ModuleType("iface")
    router = DesktopActionRouter(iface, reuse_isolated_worker=True)
    router.dispatch("create_map_layout", {"project_path": "a.qgz"})
    router.dispatch("export_map", {"project_path": "a.qgz"})
    assert len(created) == 1
    assert calls == [
        ("create_map_layout", {"project_path": "a.qgz"}),
        ("export_map", {"project_path": "a.qgz"}),
    ]
    router.close()
    assert calls[-1] == "close"


# ---------------------------------------------------------------------------
# Real PyQGIS integration tests for turbo parity & single-call DAG workflow
# ---------------------------------------------------------------------------


def _require_qgis():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))


@pytest.mark.integration
def test_real_qgis_workflow_search_parity_and_mem_execution(tmp_path):
    inst = _require_qgis()
    from gismap_mcp.qgis_worker import turbo as _t  # noqa: F401

    pts = tmp_path / "pts.geojson"
    poly = tmp_path / "poly.geojson"
    pts.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": f"p{i}", "w": float(i + 1)},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [112.9 + 0.05 * i, 28.15],
                        },
                    }
                    for i in range(4)
                ],
            }
        ),
        encoding="utf-8",
    )
    poly.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"zone": "Z1"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [112.8, 28.0],
                                    [113.2, 28.0],
                                    [113.2, 28.3],
                                    [112.8, 28.3],
                                    [112.8, 28.0],
                                ]
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    backend = HeadlessWorkerBackend(
        installation=inst, timeout=120.0, startup_timeout=120.0, pool_size=1
    )
    try:
        search = backend.execute(
            "search_qgis_algorithms", {"keyword": "workflow", "provider": "gismap"}
        )
        assert any(a["id"] == "gismap:workflow" for a in search["algorithms"])

        out_dir = tmp_path / "wf_out"
        res = backend.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": "gismap:workflow",
                "parameters": {
                    "steps": [
                        {
                            "id": "proj_poly",
                            "action": "reproject_layer",
                            "params": {
                                "input_path": str(poly),
                                "target_crs": "EPSG:4526",
                            },
                            "persist": True,
                        },
                        {
                            "id": "proj_pts",
                            "action": "reproject_layer",
                            "params": {
                                "input_path": str(pts),
                                "target_crs": "EPSG:4526",
                            },
                            "persist": False,
                        },
                        {
                            "id": "clip_pts",
                            "action": "clip_layer",
                            "params": {
                                "input_path": "$proj_pts.output_path",
                                "mask_path": "$proj_poly.output_path",
                            },
                            "persist": False,
                        },
                        {
                            "id": "kde",
                            "action": "kernel_density",
                            "params": {
                                "input_path": "$clip_pts.output_path",
                                "radius": 8000.0,
                                "pixel_size": 500.0,
                                "fill_nodata": True,
                            },
                            "persist": False,
                        },
                        {
                            "id": "score",
                            "action": "raster_calculator",
                            "params": {
                                "layers": {"k": "$kde.output_path"},
                                "expression": "100 * (1 - exp(-k@1 / 2.0))",
                                "output_path": str(out_dir / "score.tif"),
                            },
                        },
                        {
                            "id": "zonal",
                            "action": "zonal_statistics",
                            "params": {
                                "polygon_path": "$proj_poly.output_path",
                                "raster_path": "$score.output_path",
                                "statistics": ["mean", "max"],
                                "column_prefix": "sc_",
                                "output_path": str(out_dir / "zones.gpkg"),
                            },
                        },
                        {
                            "id": "map",
                            "action": "create_map_layout",
                            "params": {
                                "layers": [
                                    {
                                        "path": "$proj_poly.output_path",
                                        "name": "Zone",
                                        "style": {
                                            "renderer": "single",
                                            "color": "transparent",
                                            "stroke_color": "#0F172A",
                                            "stroke_width": 0.4,
                                        },
                                    },
                                    {
                                        "path": "$score.output_path",
                                        "name": "Score",
                                        "style": {
                                            "renderer": "singleband_pseudocolor",
                                            "palette": "crameri_batlow",
                                        },
                                    },
                                ],
                                "project_path": str(out_dir / "map.qgz"),
                                "preset": "cn_journal_double_portrait",
                                "title": "Turbo Workflow Test",
                                "export": {
                                    "formats": ["png"],
                                    "dpi": 100,
                                    "output_dir": str(out_dir),
                                    "filename": "turbo_map",
                                },
                            },
                        },
                    ]
                },
            },
        )
        assert res["step_count"] == 7
        assert Path(out_dir / "score.tif").is_file()
        assert Path(out_dir / "zones.gpkg").is_file()
        assert res["steps"]["map"]["result"]["export"]["ok"] is True
        assert Path(out_dir / "turbo_map.png").is_file()
        # Intermediate steps ran cleanly in RAM via mem:// URIs!
        assert res["steps"]["proj_pts"]["output_path"].startswith("mem://wf_")
        assert res["steps"]["kde"]["output_path"].startswith("mem://wf_")
    finally:
        backend.close()


# ---------------------------------------------------------------------------
# Real PyQGIS integration: fast hillshade, opacity/blend modes, rich labels
# ---------------------------------------------------------------------------


def _write_ascii_dem(
    path: Path,
    *,
    ncols: int = 20,
    nrows: int = 16,
    cellsize: float = 30.0,
) -> Path:
    """Write a smooth synthetic ESRI ASCII DEM (readable by GDAL/PyQGIS)."""

    lines = [
        f"ncols {ncols}",
        f"nrows {nrows}",
        "xllcorner 500000",
        "yllcorner 3000000",
        f"cellsize {cellsize}",
        "NODATA_value -9999",
    ]
    for row in range(nrows):
        values = []
        for col in range(ncols):
            elevation = (
                650
                + 90 * math.sin(col / 3.0)
                + 60 * math.cos(row / 4.0)
                + 4 * col
                - 3 * row
            )
            values.append(str(int(round(elevation))))
        lines.append(" ".join(values))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def _write_polygons(path: Path) -> Path:
    features = [
        {
            "type": "Feature",
            "properties": {"name": f"Region {index}", "pop": float(10 - index)},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [112.8 + index * 0.2, 28.0],
                        [113.0 + index * 0.2, 28.0],
                        [113.0 + index * 0.2, 28.2],
                        [112.8 + index * 0.2, 28.2],
                        [112.8 + index * 0.2, 28.0],
                    ]
                ],
            },
        }
        for index in range(4)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": features,
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.integration
def test_real_qgis_hillshade_fast_path_returns_valid_byte_raster(tmp_path):
    inst = _require_qgis()
    dem = _write_ascii_dem(tmp_path / "dem.asc")
    backend = HeadlessWorkerBackend(
        installation=inst, timeout=300.0, startup_timeout=300.0, pool_size=1
    )
    try:
        gdal_out = tmp_path / "hillshade_gdal.tif"
        gdal_result = backend.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": "gdal:hillshade",
                "parameters": {
                    "INPUT": str(dem),
                    "AZIMUTH": 315.0,
                    "ALTITUDE": 45.0,
                    "Z_FACTOR": 1.0,
                    "SCALE": 1.0,
                    "MULTIDIRECTIONAL": False,
                    "OUTPUT": str(gdal_out),
                },
            },
        )
        assert gdal_result["algorithm_used"] == "gismap:gdal_hillshade"
        gdal_output = gdal_result["outputs"]["OUTPUT"]
        assert gdal_output["algorithm_used"] == "gismap:gdal_hillshade"
        assert gdal_output["multidirectional"] is False
        assert gdal_output["width"] > 0 and gdal_output["height"] > 0
        assert gdal_out.is_file() and gdal_out.stat().st_size > 200

        inspected = backend.execute("inspect_layer", {"path": str(gdal_out)})
        assert inspected["band_count"] == 1
        band = inspected["bands"][0]
        assert band["data_type"] == "Byte"
        assert band["no_data_value"] == 0.0
        # A freshly written GeoTIFF has no cached statistics; pseudocolor
        # styling forces QGIS to read the band and report its real min/max,
        # proving the hillshade contains non-empty relief instead of a flat 0.
        gdal_probe = backend.execute(
            "style_layer",
            {
                "input_path": str(gdal_out),
                "style": {
                    "renderer": "singleband_pseudocolor",
                    "palette": "terrain_dem",
                    "classes": 8,
                },
            },
        )
        assert gdal_probe["style"]["maximum"] > 1
        assert gdal_probe["style"]["minimum"] < gdal_probe["style"]["maximum"]

        native_out = tmp_path / "hillshade_native.tif"
        native_result = backend.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": "native:hillshade",
                "parameters": {
                    "INPUT": str(dem),
                    "AZIMUTH": 300.0,
                    "V_ANGLE": 40.0,
                    "Z_FACTOR": 2.0,
                    "MULTIDIRECTIONAL": True,
                    "OUTPUT": str(native_out),
                },
            },
        )
        assert native_result["algorithm_used"] == "gismap:numpy_hillshade"
        native_output = native_result["outputs"]["OUTPUT"]
        assert native_output["multidirectional"] is True
        assert native_output["azimuth"] == pytest.approx(300.0)
        assert native_output["altitude"] == pytest.approx(40.0)
        assert native_output["z_factor"] == pytest.approx(2.0)
        assert native_out.is_file() and native_out.stat().st_size > 200
        native_band = backend.execute("inspect_layer", {"path": str(native_out)})[
            "bands"
        ][0]
        assert native_band["data_type"] == "Byte"
        native_probe = backend.execute(
            "style_layer",
            {
                "input_path": str(native_out),
                "style": {
                    "renderer": "singleband_pseudocolor",
                    "palette": "terrain_dem",
                    "classes": 8,
                },
            },
        )
        assert native_probe["style"]["maximum"] > 1

        mem_result = backend.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": "native:hillshade",
                "parameters": {
                    "INPUT": str(dem),
                    "V_ANGLE": 45.0,
                    "MULTIDIRECTIONAL": True,
                    "OUTPUT": "mem://test_hillshade_multi",
                },
            },
        )
        assert mem_result["algorithm_used"] == "gismap:numpy_hillshade"
        assert mem_result["output_paths"] == ["mem://test_hillshade_multi"]
        assert mem_result["outputs"]["OUTPUT"]["multidirectional"] is True
        assert mem_result["outputs"]["OUTPUT"]["width"] > 0
        assert backend.stray_stdout() == []
    finally:
        backend.close()


@pytest.mark.integration
def test_real_qgis_style_layer_opacity_blend_and_rich_labels(tmp_path):
    inst = _require_qgis()
    dem = _write_ascii_dem(tmp_path / "dem.asc")
    polygons = _write_polygons(tmp_path / "regions.geojson")
    backend = HeadlessWorkerBackend(
        installation=inst, timeout=300.0, startup_timeout=300.0, pool_size=1
    )
    try:
        hillshade = tmp_path / "hillshade.tif"
        backend.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": "gdal:hillshade",
                "parameters": {
                    "INPUT": str(dem),
                    "MULTIDIRECTIONAL": True,
                    "OUTPUT": str(hillshade),
                },
            },
        )
        assert hillshade.is_file()

        raster_qml = tmp_path / "hillshade.qml"
        raster_style = backend.execute(
            "style_layer",
            {
                "input_path": str(hillshade),
                "style": {
                    "renderer": "singleband_pseudocolor",
                    "palette": "terrain_dem",
                    "classes": 8,
                    "opacity": 0.75,
                    "blend_mode": "multiply",
                },
                "style_path": str(raster_qml),
            },
        )
        assert raster_style["style"]["opacity"] == pytest.approx(0.75)
        assert raster_style["style"]["blend_mode"] == "multiply"
        assert raster_style["style"]["renderer"] == "singleband_pseudocolor"
        assert raster_qml.is_file() and raster_qml.stat().st_size > 0

        vector_qml = tmp_path / "regions.qml"
        vector_style = backend.execute(
            "style_layer",
            {
                "input_path": str(polygons),
                "style": {
                    "renderer": "single",
                    "color": "#2c7fb8",
                    "stroke_color": "#0f172a",
                    "line_style": "dash",
                    "opacity": 80,
                    "blend_mode": "screen",
                    "labels": {
                        "expression": '"name"',
                        "filter": '"pop" > 5',
                        "priority": 8.0,
                        "italic": True,
                        "letter_spacing": 0.5,
                        "halo_alpha": 0.6,
                        "placement": "centroid",
                        "is_obstacle": True,
                        "obstacle_factor": 0.5,
                        "min_scale": 5000,
                        "max_scale": 4000000,
                    },
                },
                "style_path": str(vector_qml),
            },
        )
        style = vector_style["style"]
        assert style["opacity"] == pytest.approx(0.8)
        assert style["blend_mode"] == "screen"
        labeling = style["labeling"]
        assert labeling["expression"] == '"name"'
        assert labeling["filter"] == '"pop" > 5'
        assert labeling["priority"] == pytest.approx(8.0)
        assert labeling["italic"] is True
        assert labeling["letter_spacing"] == pytest.approx(0.5)
        assert labeling["halo_alpha"] == 153
        assert labeling["placement"] == "centroid"
        assert labeling["is_obstacle"] is True
        assert labeling["obstacle_factor"] == pytest.approx(0.5)
        assert labeling["scale_visibility"] is True
        assert labeling["min_scale"] == pytest.approx(5000)
        assert labeling["max_scale"] == pytest.approx(4000000)
        qml_text = vector_qml.read_text(encoding="utf-8")
        assert "<labeling" in qml_text
        assert "dash" in qml_text.lower()
        assert backend.stray_stdout() == []
    finally:
        backend.close()
