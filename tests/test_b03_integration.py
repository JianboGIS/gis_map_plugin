"""Real QGIS headless & second-clean-env integration tests for 0.9.0 B03."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker import analysis_engine as engine
from gismap_mcp.qgis_worker import workflow
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError
from gismap_mcp.reproducibility_bundle import build_checksums_text
from gismap_mcp.reproducibility_recipe import (
    CHECKSUMS_FILENAME,
    ENV_FILENAME,
    LAUNCHER_FILENAME,
    RECIPE_FILENAME,
    RecipeError,
)
from gismap_mcp.reproducibility_runner import replay_recipe

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]


def _require_qgis():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:  # pragma: no cover - host dependent
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def backend():
    install = _require_qgis()
    inst = HeadlessWorkerBackend(
        installation=install, timeout=240.0, startup_timeout=180.0, pool_size=1
    )
    try:
        yield inst, install
    finally:
        inst.close()


@pytest.fixture(scope="module")
def clean_venv_python(tmp_path_factory):
    uv_exe = shutil.which("uv")
    if not uv_exe:
        pytest.skip("uv is required for offline clean-venv replay test")
    stage = tmp_path_factory.mktemp("b03_clean_env")
    wheel_dir = stage / "dist"
    wheel_dir.mkdir()
    subprocess.run(
        [uv_exe, "build", "--wheel", "--offline", "--out-dir", str(wheel_dir)],
        cwd=str(REPO_ROOT),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    wheels = list(wheel_dir.glob("*.whl"))
    assert len(wheels) == 1
    venv_dir = stage / "clean_venv"
    subprocess.run(
        [uv_exe, "venv", "--offline", str(venv_dir), "--python", "3.12"],
        cwd=str(stage),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    py_exe = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [
            uv_exe,
            "pip",
            "install",
            "--python",
            str(py_exe),
            "--offline",
            str(wheels[0]),
        ],
        cwd=str(stage),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    probe = subprocess.run(
        [
            str(py_exe), "-I", "-c",
            "import gismap_mcp, json, sys; "
            "print(json.dumps([sys.prefix, gismap_mcp.__file__, sys.version]))",
        ],
        cwd=stage, check=True, capture_output=True, text=True, timeout=30,
    )
    prefix, module, version = json.loads(probe.stdout)
    assert Path(prefix).resolve() == venv_dir.resolve() != Path(sys.prefix).resolve()
    assert Path(module).resolve().is_relative_to(venv_dir.resolve())
    (stage / "environment_probe.json").write_text(
        json.dumps(
            {"python": version, "package": module, "wheel_sha256": _sha256(wheels[0])}
        ),
        encoding="utf8",
    )
    return py_exe


def _write_geojson(path: Path, features: list[dict], crs: str = "EPSG:4326") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": crs}},
                "features": features,
            }
        ),
        encoding="utf-8",
    )
    return path


def _point(lon: float, lat: float, name: str) -> dict:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


def _polygon(ring: list[list[float]], name: str = "zone") -> dict:
    return {
        "type": "Feature",
        "properties": {"zone": name},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def _make_dem(install, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    code = """
import sys
import numpy as np
from osgeo import gdal, osr
w, h = 30, 24
drv = gdal.GetDriverByName("GTiff")
ds = drv.Create(sys.argv[1], w, h, 1, gdal.GDT_Float32)
srs = osr.SpatialReference()
srs.ImportFromEPSG(4326)
ds.SetProjection(srs.ExportToWkt())
ds.SetGeoTransform((112.85, 0.01, 0.0, 28.25, 0.0, -0.01))
r, c = np.indices((h, w))
vals = (20.0 + c * 1.5 + r * 0.8).astype("float32")
band = ds.GetRasterBand(1)
band.WriteArray(vals)
band.SetNoDataValue(-9999.0)
band.FlushCache()
ds = None
"""
    subprocess.run(
        [str(install.python_executable), "-c", code, str(path)],
        env=install.build_env(),
        check=True,
        timeout=120,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_b03_real_review_fixtures_02_and_07_replay_and_decisions(backend, tmp_path):
    inst_backend, _install = backend
    rev_root = REPO_ROOT / "output_demo" / "090" / "review-jrnh94z4"
    b01_root = REPO_ROOT / "output_demo" / "090" / "b01"
    if not (rev_root / "02recipe").is_dir() or not (rev_root / "07recipe").is_dir():
        pytest.skip("review-jrnh94z4 fixtures not present")

    moved = rev_root / "moved"
    out_02 = tmp_path / "replay_02"
    out_02.mkdir()
    res_02 = replay_recipe(
        rev_root / "02recipe",
        output_dir=out_02,
        input_root=moved,
        execute=True,
        backend=inst_backend,
        reference_dir=b01_root / "02_auto_crs_unknown_upstream",
    )
    assert res_02["ok"] is True, res_02
    assert res_02["comparison"]["differences"] == []
    audit_02 = json.loads((out_02 / "analysis_audit.json").read_text(encoding="utf-8"))
    dec_02 = {
        r["decision_id"]: r for r in audit_02["decision_records"]["records"]
    }
    assert dec_02["dec_target_crs"]["source"] == "rule_recommended"
    assert dec_02["dec_target_crs"]["actual"] == "EPSG:4526"
    assert dec_02["dec_buffer_distance"]["source"] == "user_declared"
    assert dec_02["dec_buffer_distance"]["actual"]["value"] == 500.0

    out_07 = tmp_path / "replay_07"
    out_07.mkdir()
    res_07 = replay_recipe(
        rev_root / "07recipe",
        output_dir=out_07,
        input_root=moved,
        execute=True,
        backend=inst_backend,
        reference_dir=b01_root / "07_zonal_fallback_style",
    )
    assert res_07["ok"] is True, res_07
    assert res_07["comparison"]["differences"] == []
    audit_07 = json.loads((out_07 / "analysis_audit.json").read_text(encoding="utf-8"))
    dec_07 = {
        r["decision_id"]: r for r in audit_07["decision_records"]["records"]
    }
    assert dec_07["dec_fallback_zonal"]["actual"] == "native:zonalstatisticsfb"
    assert dec_07["dec_map_classification"]["step_status"] == "completed"


async def _export_via_mcp(parameters):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gismap_mcp.server"],
        env={**os.environ, "GISMAP_BACKEND": "headless", "GISMAP_WORKER_POOL": "1"},
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        for execute in (False, True):
            result = await client.call_tool(
                "run_qgis_algorithm",
                {
                    "algorithm_id": "gismap:analysis",
                    "parameters": {**parameters, "execute": execute},
                },
            )
            data = result.structuredContent
            assert not result.isError and data and data["ok"], result.content
            bundle = data["reproducibility"]
            if not execute:
                assert bundle["mode"] == "plan"
                for key in ("output_dir", "recipe_dir"):
                    assert not list(Path(parameters[key]).iterdir())
            else:
                assert Path(bundle["recipe_path"]) == (
                    Path(parameters["recipe_dir"]) / RECIPE_FILENAME
                )
                for key in ("recipe_path", "environment_path", "checksums_path",
                            "reproduce_path"):
                    assert Path(bundle[key]).is_file()


def test_b03_clean_venv_buffer_clip_replay_with_moved_inputs(
    clean_venv_python, tmp_path
):
    _require_qgis()
    in_root = tmp_path / "orig_inputs"
    pts = _write_geojson(
        in_root / "pts.geojson",
        [_point(112.95, 28.10, "p1"), _point(113.02, 28.15, "p2")],
    )
    poly = _write_geojson(
        in_root / "poly.geojson",
        [
            _polygon(
                [
                    [112.85, 28.0],
                    [113.15, 28.0],
                    [113.15, 28.3],
                    [112.85, 28.3],
                    [112.85, 28.0],
                ]
            )
        ],
    )
    orig_out = tmp_path / "orig_out"
    orig_out.mkdir()
    recipe_dir = tmp_path / "bundle_buf"
    recipe_dir.mkdir()

    asyncio.run(
        _export_via_mcp(
            {
                "request": "对点做500米缓冲区并裁剪到研究区",
                "inputs": [str(pts), str(poly)],
                "output_dir": str(orig_out),
                "recipe_dir": str(recipe_dir),
                "recipe_input_root": str(in_root),
            }
        )
    )

    moved_inputs = tmp_path / "moved_clean_inputs"
    shutil.move(str(in_root), str(moved_inputs))
    assert not in_root.exists()
    _clean_replay(clean_venv_python, recipe_dir, moved_inputs, orig_out, 4)


def _tree_hashes(root):
    return {p.relative_to(root): _sha256(p) for p in root.rglob("*") if p.is_file()}


def _clean_replay(python, bundle, moved, reference, count):
    """Run the distributed launcher without the checkout or user site on sys.path."""
    env = {
        k: v for k, v in os.environ.items()
        if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
    }
    env["GISMAP_BACKEND"] = "headless"
    inputs = _tree_hashes(moved)
    assert inputs
    original = _tree_hashes(reference)
    recipe = _tree_hashes(bundle)
    work = bundle.parent / (bundle.name + "_clean")
    work.mkdir()
    for mode in ("plan", "execute"):
        out = work / mode
        out.mkdir()
        args = (
            ["--plan-only"] if mode == "plan" else ["--reference-dir", str(reference)]
        )
        proc = subprocess.run(
            [
                str(python), "-I", "-X", "utf8", str(bundle / LAUNCHER_FILENAME),
                "--input-root", str(moved), "--output-dir", str(out), "--json", *args,
            ],
            cwd=work, env=env, capture_output=True, encoding="utf8", timeout=180,
        )
        (work / f"{mode}.json").write_text(proc.stdout, encoding="utf8")
        assert proc.returncode == 0, (proc.stderr, proc.stdout)
        payload = json.loads(proc.stdout)
        assert payload["ok"] and payload["mode"] == mode
        assert {Path(p).resolve() for p in payload["remapped_inputs"]} == {
            (moved / p).resolve() for p in inputs
        }
        assert _tree_hashes(moved) == inputs
        assert _tree_hashes(reference) == original
        assert _tree_hashes(bundle) == recipe
        if mode == "plan":
            assert not list(out.iterdir())
            continue
        comparison = payload["comparison"]
        assert comparison["ok"] and comparison["differences"] == []
        assert comparison["checked_count"] == count
        assert len({item["id"] for item in comparison["outputs"]}) == count
        for item in comparison["outputs"]:
            assert Path(item["path"]).resolve().is_relative_to(out.resolve())
            assert (reference / item["rel_path"]).is_file()
    return payload


def _check_layers(install, reference, replay):
    """Use the QGIS Python GDAL bindings independently of GISMap's comparator."""
    output = Path(replay["output_dir"])
    result = subprocess.run(
        [
            str(install.python_executable),
            str(Path(__file__).with_name("b03_compare_layers.py")),
            str(reference),
            str(output),
        ],
        env={**install.build_env(), "GDAL_PAM_ENABLED": "NO"},
        check=True, capture_output=True, encoding="utf8", timeout=90,
    )
    report = json.loads(result.stdout)
    assert set(report) == {x["rel_path"] for x in replay["comparison"]["outputs"]}
    (output.parent / "layer_checks.json").write_text(result.stdout, encoding="utf8")


@pytest.fixture(params=["current", "clean"])
def replay_python(request):
    # Keep same-environment coverage available on hosts without uv.
    if request.param == "clean":
        return request.getfixturevalue("clean_venv_python")
    return None


def test_b03_real_zonal_replay(backend, tmp_path, replay_python):
    inst_backend, install = backend

    # 1. Zonal statistics analysis + modify original_request without altering params
    z_in = tmp_path / "zonal_in"
    dem = _make_dem(install, z_in / "dem.tif")
    zones = _write_geojson(
        z_in / "zones.geojson",
        [
            _polygon(
                [
                    [112.88, 28.05],
                    [112.98, 28.05],
                    [112.98, 28.18],
                    [112.88, 28.18],
                    [112.88, 28.05],
                ],
                "Z1",
            ),
            _polygon(
                [
                    [112.99, 28.05],
                    [113.10, 28.05],
                    [113.10, 28.18],
                    [112.99, 28.18],
                    [112.99, 28.05],
                ],
                "Z2",
            ),
        ],
    )
    z_orig_out = tmp_path / "zonal_orig_out"
    z_orig_out.mkdir()
    z_res = inst_backend.execute(
        "run_qgis_algorithm",
        {
            "algorithm_id": "gismap:analysis",
            "parameters": {
                "request": "zonal statistics per polygon",
                "inputs": [str(dem), str(zones)],
                "output_dir": str(z_orig_out),
                "options": {"statistics": ["mean", "max"]},
            },
        },
    )
    assert z_res["ok"] is True
    from gismap_mcp.reproducibility_runner import export_recipe_from_audit

    z_bundle = tmp_path / "zonal_bundle"
    z_bundle.mkdir()
    export_recipe_from_audit(
        z_res["audit_path"],
        recipe_dir=z_bundle,
        input_root=z_in,
        backend=inst_backend,
    )
    # Modify original_request to verify frozen parameters stay intact
    rec_path = z_bundle / RECIPE_FILENAME
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_data["source"]["original_request"] = "buffer points by 9999 m"
    rec_path.write_text(json.dumps(rec_data, indent=2), encoding="utf-8")
    (z_bundle / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            z_bundle, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )

    z_moved = tmp_path / "zonal_moved"
    shutil.move(str(z_in), str(z_moved))
    assert not z_in.exists()
    if replay_python:
        replay = _clean_replay(replay_python, z_bundle, z_moved, z_orig_out, 3)
        assert replay["step_count"] == 3
        _check_layers(install, z_orig_out, replay)
        return
    z_replay_out = tmp_path / "zonal_replay_out"
    z_replay_out.mkdir()
    z_replay = replay_recipe(
        z_bundle,
        output_dir=z_replay_out,
        input_root=z_moved,
        backend=inst_backend,
        reference_dir=z_orig_out,
    )
    assert z_replay["ok"] is True
    assert z_replay["comparison"]["differences"] == []


def test_b03_real_branched_workflow_replay(backend, tmp_path, replay_python):
    inst_backend, install = backend
    # Two branches with in-memory intermediate layers and a persisted merge.
    wf_in = tmp_path / "wf_in"
    pts = _write_geojson(
        wf_in / "pts.geojson",
        [_point(112.93, 28.10, "a"), _point(112.96, 28.14, "b")],
    )
    study = _write_geojson(
        wf_in / "study.geojson",
        [
            _polygon(
                [
                    [112.88, 28.05],
                    [113.05, 28.05],
                    [113.05, 28.20],
                    [112.88, 28.20],
                    [112.88, 28.05],
                ]
            )
        ],
    )
    wf_out = tmp_path / "wf_orig_out"
    wf_out.mkdir()
    wf_bundle = tmp_path / "wf_bundle"
    wf_bundle.mkdir()
    wf_res = inst_backend.execute(
        "run_qgis_algorithm",
        {
            "algorithm_id": "gismap:workflow",
            "parameters": {
                "recipe_dir": str(wf_bundle),
                "output_dir": str(wf_out),
                "input_root": str(wf_in),
                "max_workers": 2,
                "steps": [
                    {
                        "id": "b1_proj_pts",
                        "action": "reproject_layer",
                        "params": {"input_path": str(pts), "target_crs": "EPSG:4526"},
                        "persist": False,
                    },
                    {
                        "id": "b2_proj_poly",
                        "action": "reproject_layer",
                        "params": {
                            "input_path": str(study),
                            "target_crs": "EPSG:4526",
                            "output_path": str(wf_out / "study_4526.gpkg"),
                        },
                        "persist": True,
                    },
                    {
                        "id": "buf_pts",
                        "action": "buffer_layer",
                        "params": {
                            "input_path": "$b1_proj_pts.output_path",
                            "distance_m": 400.0,
                            "auto_reproject": False,
                        },
                        "persist": False,
                    },
                    {
                        "id": "clip_buf",
                        "action": "clip_layer",
                        "params": {
                            "input_path": "$buf_pts.output_path",
                            "mask_path": "$b2_proj_poly.output_path",
                            "output_path": str(wf_out / "clipped_buf.gpkg"),
                        },
                        "persist": True,
                    },
                ],
            },
        },
    )
    assert "reproducibility" in wf_res
    wf_moved = tmp_path / "wf_moved"
    shutil.move(str(wf_in), str(wf_moved))
    assert not wf_in.exists()
    if replay_python:
        replay = _clean_replay(replay_python, wf_bundle, wf_moved, wf_out, 2)
        assert replay["step_count"] == 4
        _check_layers(install, wf_out, replay)
        return
    wf_replay_out = tmp_path / "wf_replay_out"
    wf_replay_out.mkdir()
    wf_replay = replay_recipe(
        wf_bundle,
        output_dir=wf_replay_out,
        input_root=wf_moved,
        backend=inst_backend,
        reference_dir=wf_out,
    )
    assert wf_replay["ok"] is True
    assert wf_replay["comparison"]["differences"] == []

    # 3. Negative checks against real backend (zero writes on failure)
    dirty = tmp_path / "dirty_out"
    dirty.mkdir()
    (dirty / "keep.txt").write_text("1", encoding="utf-8")
    with pytest.raises(RecipeError) as e_dirty:
        replay_recipe(
            wf_bundle, output_dir=dirty, input_root=wf_moved, backend=inst_backend
        )
    assert e_dirty.value.code == "OUTPUT_DIR_NOT_EMPTY"

    # Non-replayable workflow refusal in real worker
    bad_rec_dir = tmp_path / "bad_wf_rec"
    bad_rec_dir.mkdir()
    with pytest.raises(ProcessingError):
        workflow.run_workflow(
            {
                "recipe_dir": str(bad_rec_dir),
                "steps": [
                    {
                        "id": "arbitrary",
                        "action": "run_qgis_algorithm",
                        "params": {"algorithm_id": "native:centroids"},
                    }
                ],
            }
        )
    assert list(bad_rec_dir.iterdir()) == []
    assert engine.ANALYSIS_ALGO_ID == "gismap:analysis"
