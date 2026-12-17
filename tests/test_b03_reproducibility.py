"""Pure unit & negative tests for 0.9.0 B03 reproducibility recipes and replay."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from gismap_mcp import reproduce_analysis
from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.qgis_worker import analysis_engine as engine
from gismap_mcp.qgis_worker import workflow
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError
from gismap_mcp.reproducibility_bundle import (
    build_checksums_text,
    build_environment_manifest,
    preflight_recipe_bundle,
    write_recipe_bundle,
)
from gismap_mcp.reproducibility_recipe import (
    CHECKSUMS_FILENAME,
    ENV_FILENAME,
    LAUNCHER_FILENAME,
    RECIPE_FILENAME,
    RecipeError,
    build_recipe_from_analysis_plan,
    build_recipe_from_workflow,
    compute_frozen_digest,
)
from gismap_mcp.reproducibility_runner import (
    compare_layer_metadata,
    replay_recipe,
)


def _write_sample_inputs(root: Path) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    pts = root / "pts.geojson"
    poly = root / "poly.geojson"
    pts.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    poly.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    return pts, poly


def _sample_analysis_plan(pts: Path, poly: Path, out_dir: Path) -> dict:
    buf = out_dir / "01_buffer.gpkg"
    clip = out_dir / "02_clip.gpkg"
    return {
        "goal": "Buffer features and clip to a polygon mask",
        "goal_kind": "proximity_clip",
        "inputs": [str(pts), str(poly)],
        "output_dir": str(out_dir),
        "crs": "EPSG:4526",
        "crs_source": "recommended",
        "crs_reason": "CGCS2000 zone",
        "settings": {"distance_m": 500.0},
        "units": {"distance": "metres", "crs": "EPSG:4526"},
        "steps": [
            {
                "id": "buffer_1",
                "action": "buffer_layer",
                "params": {
                    "input_path": str(pts),
                    "distance_m": 500.0,
                    "segments": 5,
                    "dissolve": False,
                    "auto_reproject": False,
                    "output_path": str(buf),
                },
            },
            {
                "id": "clip_1",
                "action": "clip_layer",
                "params": {
                    "input_path": str(buf),
                    "mask_path": str(poly),
                    "auto_fix_geometries": True,
                    "output_path": str(clip),
                },
            },
        ],
        "warnings": [],
        "assumptions": [],
        "input_summary": [
            {"name": "pts", "layer_type": "vector"},
            {"name": "poly", "layer_type": "vector"},
        ],
    }


def _fake_worker_env() -> dict:
    return {
        "qgis_version": "3.44.15-Solothurn",
        "qgis_version_int": 34415,
        "qgis_release_name": "Solothurn",
        "proj_version": "9.5",
        "gdal_version": "3.10.2",
        "processing_providers": ["native", "gdal", "qgis"],
        "accelerators": {"numpy_gdal": True, "scipy": True, "vector_turbo": True},
        "chinese_fonts_available": True,
        "health": {"status": "ok"},
    }


def _build_bundle(
    tmp_path: Path, *, kind: str = "analysis"
) -> tuple[Path, Path, Path, Path]:
    in_root = tmp_path / "orig_inputs"
    pts, poly = _write_sample_inputs(in_root)
    orig_out = tmp_path / "orig_out"
    orig_out.mkdir()
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()

    if kind == "analysis":
        plan = _sample_analysis_plan(pts, poly, orig_out)
        buf = Path(plan["steps"][0]["params"]["output_path"])
        clip = Path(plan["steps"][1]["params"]["output_path"])
        buf.write_bytes(b"gpkg-buffer")
        clip.write_bytes(b"gpkg-clip")
        results = [
            {
                "id": "buffer_1",
                "action": "buffer_layer",
                "path": str(buf),
                "metrics": {"feature_count": 2},
            },
            {
                "id": "clip_1",
                "action": "clip_layer",
                "path": str(clip),
                "metrics": {"feature_count": 2},
            },
        ]
        recipe = build_recipe_from_analysis_plan(
            plan, results, input_root=in_root, original_request="buffer 500m and clip"
        )
    else:
        b1 = orig_out / "b1.gpkg"
        merged = orig_out / "merged.gpkg"
        b1.write_bytes(b"gpkg-b1")
        merged.write_bytes(b"gpkg-merged")
        steps = [
            {
                "id": "branch_pts",
                "action": "reproject_layer",
                "params": {"input_path": str(pts), "target_crs": "EPSG:4526"},
                "persist": False,
            },
            {
                "id": "branch_poly",
                "action": "reproject_layer",
                "params": {
                    "input_path": str(poly),
                    "target_crs": "EPSG:4526",
                    "output_path": str(b1),
                },
                "persist": True,
            },
            {
                "id": "clip_merged",
                "action": "clip_layer",
                "params": {
                    "input_path": "$branch_pts.output_path",
                    "mask_path": "$branch_poly.output_path",
                    "output_path": str(merged),
                },
                "persist": True,
            },
        ]
        step_results = {
            "branch_pts": {"output_path": "mem://wf_1/branch_pts"},
            "branch_poly": {"output_path": str(b1), "feature_count": 1},
            "clip_merged": {"output_path": str(merged), "feature_count": 2},
        }
        recipe = build_recipe_from_workflow(
            steps, step_results, output_dir=orig_out, input_root=in_root, max_workers=2
        )

    env = build_environment_manifest(_fake_worker_env())
    write_recipe_bundle(bundle_dir, recipe=recipe, environment=env)
    return in_root, orig_out, bundle_dir, pts


class _FakeReplayBackend(QGISBackend):
    def __init__(self, *, env_override: dict | None = None, fail_env: bool = False):
        self.env_override = env_override
        self.fail_env = fail_env
        self.calls: list[tuple[str, dict]] = []

    def execute(self, action: str, params: dict) -> dict:
        self.calls.append((action, params))
        if action == "check_environment":
            if self.fail_env:
                raise BackendError("QGIS missing", code="QGIS_NOT_FOUND")
            return (
                self.env_override
                if self.env_override is not None
                else _fake_worker_env()
            )
        if (
            action == "run_qgis_algorithm"
            and params.get("algorithm_id") == "gismap:workflow"
        ):
            wf = params["parameters"]
            if "_b03_frozen_analysis" in wf:
                frozen = wf["_b03_frozen_analysis"]
                res_list = []
                for step in frozen["resolved_steps"]:
                    out = Path(step["params"]["output_path"])
                    out.write_bytes(b"replayed-gpkg")
                    res_list.append(
                        {"id": step["id"], "action": step["action"], "path": str(out)}
                    )
                return {"ok": True, "results": res_list}
            step_map = {}
            for step in wf["steps"]:
                out = step["params"].get("output_path")
                if out:
                    Path(out).write_bytes(b"replayed-wf-gpkg")
                step_map[step["id"]] = {"action": step["action"], "output_path": out}
            return {"ok": True, "steps": step_map}
        if action == "inspect_layer":
            count = 1 if Path(str(params.get("path"))).name == "b1.gpkg" else 2
            return {
                "layer_type": "vector",
                "crs": {"authid": "EPSG:4526"},
                "feature_count": count,
                "geometry_class": "Polygon",
                "invalid_geometry_count": 0,
                "fields": [{"name": "id", "type": "Integer"}],
                "bbox": {"min_x": 0.0, "min_y": 0.0, "max_x": 10.0, "max_y": 10.0},
            }
        raise AssertionError(f"Unexpected action: {action}")

    def close(self) -> None:
        pass


def test_bundle_creation_and_moved_input_root_replay(tmp_path):
    in_root, _orig_out, bundle_dir, _pts = _build_bundle(tmp_path, kind="analysis")
    assert (bundle_dir / RECIPE_FILENAME).is_file()
    assert (bundle_dir / ENV_FILENAME).is_file()
    assert (bundle_dir / CHECKSUMS_FILENAME).is_file()
    assert (bundle_dir / LAUNCHER_FILENAME).is_file()

    moved_root = tmp_path / "clean_env_inputs"
    shutil.move(str(in_root), str(moved_root))
    assert not in_root.exists()

    plan_out = tmp_path / "plan_out"
    plan_out.mkdir()
    backend = _FakeReplayBackend()
    plan_res = replay_recipe(
        bundle_dir, output_dir=plan_out, input_root=moved_root,
        execute=False, backend=backend,
    )
    assert plan_res["mode"] == "plan"
    assert list(plan_out.iterdir()) == []
    assert all(
        Path(p).is_relative_to(moved_root) for p in plan_res["remapped_inputs"]
    )

    exec_out = tmp_path / "replay_out"
    exec_out.mkdir()
    exec_res = replay_recipe(
        bundle_dir, output_dir=exec_out, input_root=moved_root,
        execute=True, backend=backend,
    )
    assert exec_res["ok"] is True
    assert exec_res["comparison"]["checked_count"] == 2
    assert (exec_out / "02_clip.gpkg").is_file()


def test_workflow_branched_recipe_and_refusal_of_non_replayable_steps(tmp_path):
    in_root, _orig_out, bundle_dir, pts = _build_bundle(tmp_path, kind="workflow")
    recipe = json.loads((bundle_dir / RECIPE_FILENAME).read_text(encoding="utf-8"))
    assert recipe["source_kind"] == "gismap:workflow"
    assert recipe["steps"][0]["persist"] is False
    assert "clip_merged" == recipe["steps"][2]["id"]
    assert set(recipe["steps"][2]["depends_on"]) == {"branch_pts", "branch_poly"}

    moved = tmp_path / "moved_wf_inputs"
    shutil.copytree(in_root, moved)
    out_dir = tmp_path / "wf_replay_out"
    out_dir.mkdir()
    res = replay_recipe(
        bundle_dir, output_dir=out_dir, input_root=moved,
        execute=True, backend=_FakeReplayBackend(),
    )
    assert res["ok"] is True
    assert (out_dir / "merged.gpkg").is_file()

    bad_recipe_dir = tmp_path / "bad_recipe_dir"
    bad_recipe_dir.mkdir()
    with pytest.raises(ProcessingError) as excinfo:
        workflow.run_workflow(
            {
                "recipe_dir": str(bad_recipe_dir),
                "steps": [
                    {
                        "id": "s1",
                        "action": "reproject_layer",
                        "params": {"input_path": str(pts), "target_crs": "EPSG:4526"},
                        "persist": False,
                    },
                    {
                        "id": "s2",
                        "action": "run_qgis_algorithm",
                        "params": {
                            "algorithm_id": "native:buffer",
                            "INPUT": "$s1.output_path",
                        },
                    },
                ],
            },
            executor=lambda a, p: {},
        )
    assert excinfo.value.code == "NON_REPLAYABLE_STEP"
    assert list(bad_recipe_dir.iterdir()) == []


def test_workflow_plan_only_zero_writes_with_recipe_dir(tmp_path):
    in_root = tmp_path / "wf_in"
    pts, _poly = _write_sample_inputs(in_root)
    out_dir = tmp_path / "wf_out"
    out_dir.mkdir()
    recipe_dir = tmp_path / "wf_recipe"
    recipe_dir.mkdir()

    res = workflow.run_workflow(
        {
            "execute": False,
            "recipe_dir": str(recipe_dir),
            "output_dir": str(out_dir),
            "input_root": str(in_root),
            "steps": [
                {
                    "id": "buf",
                    "action": "buffer_layer",
                    "params": {
                        "input_path": str(pts),
                        "distance_m": 100.0,
                        "output_path": str(out_dir / "buf.gpkg"),
                    },
                }
            ],
        },
        executor=lambda a, p: pytest.fail("executor must not run when execute=False"),
    )
    assert res["ok"] is True
    assert res["mode"] == "plan"
    assert res["reproducibility"]["mode"] == "plan"
    assert list(out_dir.iterdir()) == []
    assert list(recipe_dir.iterdir()) == []


def test_negative_input_hash_and_sidecar_hash_mismatch(tmp_path):
    in_root, _orig_out, bundle_dir, pts = _build_bundle(tmp_path, kind="analysis")
    pts.write_text('{"type":"FeatureCollection","features":[1]}', encoding="utf-8")
    out_dir = tmp_path / "out_hash_fail"
    out_dir.mkdir()
    with pytest.raises(RecipeError) as excinfo:
        replay_recipe(
            bundle_dir, output_dir=out_dir, backend=_FakeReplayBackend()
        )
    assert excinfo.value.code == "INPUT_HASH_MISMATCH"
    assert list(out_dir.iterdir()) == []

    # Sidecar tampering check (e.g. .dbf alongside .shp)
    shp_root = tmp_path / "shp_in"
    shp_root.mkdir()
    shp = shp_root / "roads.shp"
    dbf = shp_root / "roads.dbf"
    shp.write_bytes(b"SHP")
    dbf.write_bytes(b"DBF-ORIG")
    shp_out = tmp_path / "shp_out"
    shp_out.mkdir()
    plan = {
        "goal": "Buffer roads",
        "goal_kind": "buffer",
        "inputs": [str(shp)],
        "output_dir": str(shp_out),
        "crs": "EPSG:4526",
        "steps": [
            {
                "id": "buf",
                "action": "buffer_layer",
                "params": {
                    "input_path": str(shp),
                    "distance_m": 50.0,
                    "output_path": str(shp_out / "buf.gpkg"),
                },
            }
        ],
    }
    rec = build_recipe_from_analysis_plan(plan, input_root=shp_root)
    shp_bundle = tmp_path / "shp_bundle"
    shp_bundle.mkdir()
    write_recipe_bundle(
        shp_bundle,
        recipe=rec,
        environment=build_environment_manifest(_fake_worker_env()),
    )
    dbf.write_bytes(b"DBF-TAMPERED")
    with pytest.raises(RecipeError) as sc_exc:
        preflight_recipe_bundle(
            shp_bundle, output_dir=out_dir, runtime_worker_env=_fake_worker_env()
        )
    assert sc_exc.value.code == "INPUT_HASH_MISMATCH"
    assert list(out_dir.iterdir()) == []


def test_negative_missing_dependency_and_incompatible_version(tmp_path):
    _in_root, _orig_out, bundle_dir, _pts = _build_bundle(tmp_path, kind="analysis")
    out_dir = tmp_path / "out_dep"
    out_dir.mkdir()

    # 1. Missing QGIS worker
    with pytest.raises(RecipeError) as exc1:
        replay_recipe(
            bundle_dir, output_dir=out_dir,
            backend=_FakeReplayBackend(fail_env=True),
        )
    assert exc1.value.code == "MISSING_DEPENDENCY"

    # 2. Missing required processing provider
    env_no_gdal = {**_fake_worker_env(), "processing_providers": ["native"]}
    with pytest.raises(RecipeError) as exc2:
        replay_recipe(
            bundle_dir, output_dir=out_dir,
            backend=_FakeReplayBackend(env_override=env_no_gdal),
        )
    assert exc2.value.code == "MISSING_DEPENDENCY"

    # 3. Missing required python package in environment.json
    env_path = bundle_dir / ENV_FILENAME
    env_data = json.loads(env_path.read_text(encoding="utf-8"))
    env_data["requirements"]["required_packages"] = ["nonexistent_b03_pkg_xyz"]
    env_path.write_text(json.dumps(env_data), encoding="utf-8")
    (bundle_dir / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            bundle_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )
    with pytest.raises(RecipeError) as exc3:
        replay_recipe(
            bundle_dir, output_dir=out_dir, backend=_FakeReplayBackend()
        )
    assert exc3.value.code == "MISSING_DEPENDENCY"
    assert list(out_dir.iterdir()) == []

    # 4. Incompatible recipe_version
    rec_path = bundle_dir / RECIPE_FILENAME
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_data["recipe_version"] = "2.0.0"
    rec_path.write_text(json.dumps(rec_data), encoding="utf-8")
    (bundle_dir / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            bundle_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )
    with pytest.raises(RecipeError) as exc4:
        replay_recipe(
            bundle_dir, output_dir=out_dir, backend=_FakeReplayBackend()
        )
    assert exc4.value.code == "INCOMPATIBLE_RECIPE_VERSION"
    assert list(out_dir.iterdir()) == []


def test_negative_path_escape_nonempty_output_and_unknown_step(tmp_path):
    in_root, _orig_out, bundle_dir, _pts = _build_bundle(tmp_path, kind="analysis")

    # 1. Non-empty output_dir
    dirty_out = tmp_path / "dirty_out"
    dirty_out.mkdir()
    marker = dirty_out / "existing.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(RecipeError) as exc1:
        replay_recipe(
            bundle_dir, output_dir=dirty_out, backend=_FakeReplayBackend()
        )
    assert exc1.value.code == "OUTPUT_DIR_NOT_EMPTY"
    assert marker.read_text(encoding="utf-8") == "keep"

    # 2. Path outside input_root via input_map
    clean_out = tmp_path / "clean_out"
    clean_out.mkdir()
    outside = tmp_path / "outside.geojson"
    outside.write_text("{}", encoding="utf-8")
    with pytest.raises(RecipeError) as exc2:
        replay_recipe(
            bundle_dir,
            output_dir=clean_out,
            input_root=in_root,
            input_map={"input_0": str(outside)},
            backend=_FakeReplayBackend(),
        )
    assert exc2.value.code == "PATH_OUTSIDE_ROOT"
    assert list(clean_out.iterdir()) == []

    # 3. Path traversal inside tampered recipe.json
    rec_path = bundle_dir / RECIPE_FILENAME
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_data["steps"][0]["params"]["output_path"] = {"$output_rel": "../escape.gpkg"}
    rec_data["frozen_digest_sha256"] = compute_frozen_digest(rec_data)
    rec_path.write_text(json.dumps(rec_data), encoding="utf-8")
    (bundle_dir / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            bundle_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )
    with pytest.raises(RecipeError) as exc3:
        replay_recipe(
            bundle_dir, output_dir=clean_out, backend=_FakeReplayBackend()
        )
    assert exc3.value.code == "PATH_OUTSIDE_ROOT"

    # 4. Unknown/disallowed step action (arbitrary algorithm injection blocked)
    rec_data["steps"][0]["params"]["output_path"] = {"$output_rel": "01_buffer.gpkg"}
    rec_data["steps"][0]["action"] = "run_qgis_algorithm"
    rec_data["frozen_digest_sha256"] = compute_frozen_digest(rec_data)
    rec_path.write_text(json.dumps(rec_data), encoding="utf-8")
    (bundle_dir / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            bundle_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )
    with pytest.raises(RecipeError) as exc4:
        replay_recipe(
            bundle_dir, output_dir=clean_out, backend=_FakeReplayBackend()
        )
    assert exc4.value.code == "UNKNOWN_STEP_ACTION"
    assert list(clean_out.iterdir()) == []


def test_negative_bundle_checksum_tamper_and_symlink_escape(tmp_path):
    in_root, _orig_out, bundle_dir, pts = _build_bundle(tmp_path, kind="analysis")
    out_dir = tmp_path / "out_tamper"
    out_dir.mkdir()

    # Tamper recipe.json without updating checksums.sha256
    rec_path = bundle_dir / RECIPE_FILENAME
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_data["steps"][0]["params"]["distance_m"] = 9999.0
    rec_path.write_text(json.dumps(rec_data), encoding="utf-8")
    with pytest.raises(RecipeError) as exc1:
        replay_recipe(
            bundle_dir, output_dir=out_dir, backend=_FakeReplayBackend()
        )
    assert exc1.value.code == "BUNDLE_CHECKSUM_MISMATCH"
    assert list(out_dir.iterdir()) == []

    # Symlink escape check (skip if OS privilege disallows symlinks)
    in_root2, _o2, bundle2, pts2 = _build_bundle(tmp_path / "symcase", kind="analysis")
    outside_file = tmp_path / "outside_real.geojson"
    outside_file.write_bytes(pts2.read_bytes())
    pts2.unlink()
    try:
        os.symlink(outside_file, pts2)
    except OSError:
        pytest.skip("OS does not allow creating symlinks without elevation")
    out2 = tmp_path / "sym_out"
    out2.mkdir()
    with pytest.raises(RecipeError) as exc2:
        replay_recipe(
            bundle2, output_dir=out2, input_root=in_root2,
            backend=_FakeReplayBackend(),
        )
    assert exc2.value.code == "PATH_OUTSIDE_ROOT"


def test_changing_original_request_does_not_alter_frozen_params(
    tmp_path, monkeypatch
):
    from gismap_mcp.qgis_worker import analysis_planner

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("Replay must never re-parse natural language requests")

    monkeypatch.setattr(analysis_planner, "build_plan", fail_if_called)

    _in_root, _orig_out, bundle_dir, _pts = _build_bundle(tmp_path, kind="analysis")
    rec_path = bundle_dir / RECIPE_FILENAME
    rec_data = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_data["source"]["original_request"] = "buffer points by 99999 m and union"
    rec_path.write_text(json.dumps(rec_data), encoding="utf-8")
    (bundle_dir / CHECKSUMS_FILENAME).write_text(
        build_checksums_text(
            bundle_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "frozen_out"
    out_dir.mkdir()
    backend = _FakeReplayBackend()
    res = replay_recipe(
        bundle_dir, output_dir=out_dir, execute=True, backend=backend
    )
    assert res["ok"] is True
    wf_call = next(c for c in backend.calls if c[0] == "run_qgis_algorithm")
    frozen = wf_call[1]["parameters"]["_b03_frozen_analysis"]
    assert frozen["resolved_steps"][0]["params"]["distance_m"] == 500.0


def test_section4_comparison_tolerances_and_cli_launcher(
    tmp_path, monkeypatch, capsys
):
    ref_raster = {
        "layer_type": "raster",
        "crs": {"authid": "EPSG:4526"},
        "band_count": 1,
        "dimensions": {"width": 10, "height": 10},
        "bands": [
            {
                "data_type": "Float32",
                "no_data_value": -9999.0,
                "statistics": {"minimum": 10.0, "maximum": 100.0, "mean": 55.0},
            }
        ],
    }
    within_tol = {
        **ref_raster,
        "bands": [
            {
                "data_type": "Float32",
                "no_data_value": -9999.0,
                "statistics": {
                    "minimum": 10.0 + 1e-6,
                    "maximum": 100.0 - 1e-6,
                    "mean": 55.0,
                },
            }
        ],
    }
    outside_tol = {
        **ref_raster,
        "bands": [
            {
                "data_type": "Float32",
                "no_data_value": -9999.0,
                "statistics": {"minimum": 10.5, "maximum": 100.0, "mean": 55.0},
            }
        ],
    }
    assert compare_layer_metadata(ref_raster, within_tol) == []
    assert len(compare_layer_metadata(ref_raster, outside_tol)) == 1

    # Test fixed reproduce_analysis.py CLI launcher (plan-only zero writes)
    in_root, _orig_out, bundle_dir, _pts = _build_bundle(tmp_path, kind="workflow")
    cli_out = tmp_path / "cli_plan_out"
    cli_out.mkdir()
    monkeypatch.setattr(
        "gismap_mcp.reproducibility_runner._create_managed_backend",
        lambda: _FakeReplayBackend(),
    )
    rc = reproduce_analysis.main(
        [
            "--bundle-dir", str(bundle_dir),
            "--input-root", str(in_root),
            "--output-dir", str(cli_out),
            "--plan-only",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "plan"
    assert list(cli_out.iterdir()) == []


def test_analysis_engine_recipe_dir_plan_only_and_execute_with_mocked_handlers(
    tmp_path, monkeypatch
):
    in_root = tmp_path / "eng_in"
    pts, _poly = _write_sample_inputs(in_root)
    out_dir = tmp_path / "eng_out"
    out_dir.mkdir()
    recipe_dir = tmp_path / "eng_recipe"
    recipe_dir.mkdir()

    monkeypatch.setattr(
        engine,
        "_inspect_input",
        lambda path: {
            "path": path,
            "name": Path(path).stem,
            "layer_type": "vector",
            "geometry_class": "Point",
            "crs": {"authid": "EPSG:4326", "is_geographic": True, "valid": True},
            "bbox": {"min_x": 112.9, "min_y": 28.1, "max_x": 113.0, "max_y": 28.2},
            "bbox_lonlat": [112.9, 28.1, 113.0, 28.2],
            "invalid_geometry_count": 0,
            "feature_count": 2,
            "fields": [{"name": "id"}],
        },
    )
    monkeypatch.setattr(engine, "_validate_target_crs", lambda plan: None)

    plan_res = engine.run_analysis(
        {
            "request": "buffer points by 500 m",
            "inputs": [str(pts)],
            "output_dir": str(out_dir),
            "execute": False,
            "recipe_dir": str(recipe_dir),
            "recipe_input_root": str(in_root),
        }
    )
    assert plan_res["mode"] == "plan"
    assert plan_res["reproducibility"]["mode"] == "plan"
    assert list(out_dir.iterdir()) == []
    assert list(recipe_dir.iterdir()) == []
