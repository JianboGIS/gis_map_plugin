"""Real QGIS integration tests for 0.9.0 B04 offline suggested_next_steps."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from gismap_mcp import response_budget
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "090_b04_contexts.json"


def _require_qgis():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:  # pragma: no cover - host dependent
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def server():
    install = _require_qgis()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("GISMAP_BACKEND", "headless")
    monkeypatch.setenv("GISMAP_WORKER_POOL", "1")
    monkeypatch.setenv("GISMAP_WORKER_TIMEOUT", "240")
    monkeypatch.setenv("GISMAP_WORKER_STARTUP_TIMEOUT", "180")
    instance = create_server()
    instance._b04_qgis_install = install  # type: ignore[attr-defined]
    try:
        yield instance
    finally:
        instance._gismap_manager.close()
        monkeypatch.undo()


def _call(server, tool: str, arguments: dict) -> dict:
    _content, result = asyncio.run(server.call_tool(tool, arguments))
    assert isinstance(result, dict), result
    return result


def _assert_clean_stdout(server) -> None:
    backend = server._gismap_manager.get()
    stray = getattr(backend, "stray_stdout", None)
    if callable(stray):
        assert stray() == []


def _step_tokens(step: dict) -> set[str]:
    tokens = {str(step.get("id") or ""), str(step.get("tool") or "")}
    if step.get("algorithm_id"):
        tokens.add(str(step["algorithm_id"]))
    return {t for t in tokens if t}


def _make_dem(server, path: Path, *, epsg: int = 4326) -> Path:
    install = server._b04_qgis_install
    gt = (
        "(112.8, 0.01, 0.0, 28.3, 0.0, -0.01)"
        if epsg == 4326
        else "(580000.0, 100.0, 0.0, 3130000.0, 0.0, -100.0)"
    )
    code = f"""
import sys
import numpy as np
from osgeo import gdal, osr
w, h = 24, 20
ds = gdal.GetDriverByName("GTiff").Create(sys.argv[1], w, h, 1, gdal.GDT_Float32)
crs = osr.SpatialReference()
crs.ImportFromEPSG({epsg})
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform({gt})
r, c = np.indices((h, w))
b = ds.GetRasterBand(1)
b.WriteArray((100.0 + c * 5.0 + r * 3.0).astype("float32"))
b.SetNoDataValue(-9999.0)
b.FlushCache()
ds = None
"""
    subprocess.run(
        [str(install.python_executable), "-c", code, str(path)],
        env=install.build_env(),
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


def _make_zones(path: Path) -> Path:
    payload = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "z1", "adcode": 430100},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [112.85, 28.1],
                            [113.0, 28.1],
                            [113.0, 28.25],
                            [112.85, 28.25],
                            [112.85, 28.1],
                        ]
                    ],
                },
            }
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _confirm_algorithm_installed(server, algorithm_id: str) -> bool:
    """Confirm whether *algorithm_id* exists via exact registry lookup."""
    probe = _call(server, "search_qgis_algorithms", {"algorithm_id": algorithm_id})
    if probe.get("ok") is True:
        algos = probe.get("algorithms") or []
        assert len(algos) == 1 and algos[0].get("id") == algorithm_id, probe
        return True
    err = probe.get("error") or {}
    details = err.get("details") or {}
    assert (
        probe.get("ok") is False
        and err.get("code") == "ALGORITHM_NOT_FOUND"
        and details.get("algorithm_id") == algorithm_id
    ), (algorithm_id, probe)
    return False


def _assert_th05_contour_fallback(
    server, case: dict, res: dict, top3: list[dict], top_tokens: set[str]
) -> None:
    """Validate th_05 fallback to gdal:contour when fillsinks is absent."""
    assert "gdal:contour" in case["expected_top3_any"]
    assert _confirm_algorithm_installed(server, "gdal:contour") is True
    assert top3[0].get("algorithm_id") == "gdal:contour", top3[0]
    assert "does not replace depression filling" in (
        str(top3[0].get("reason") or "").lower()
    )
    assert "native:fillsinkswangliu" not in top_tokens
    blocked_by_algo = {
        b.get("algorithm_id"): {r["code"] for r in (b.get("reasons") or [])}
        for b in res["blocked_suggestions"]
    }
    assert "ALGORITHM_NOT_INSTALLED" in blocked_by_algo.get(
        "native:fillsinkswangliu", set()
    )


def test_real_registry_evaluates_15_frozen_contexts(server):
    env = _call(server, "check_qgis_environment", {})
    assert env["ok"] is True
    real_providers = sorted(p.lower() for p in env["processing_providers"])
    assert {"native", "gdal", "qgis"} <= set(real_providers)
    fillsinks_installed = _confirm_algorithm_installed(
        server, "native:fillsinkswangliu"
    )

    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    contexts = fixture["contexts"]
    hits = 0
    raw_rank1_hits = 0
    fallback_rank1_hits = 0
    verified_algos: set[str] = set()

    for case in contexts:
        res = _call(
            server,
            "search_qgis_algorithms",
            {
                "keyword": case["keyword"],
                "limit": 5,
                "context": case["context"],
            },
        )
        assert res["ok"] is True, res
        assert res["capabilities"]["registry_verified"] is True
        assert sorted(res["capabilities"]["installed_providers"]) == real_providers

        top3 = res["suggested_next_steps"]
        assert len(top3) <= 3
        top_tokens = set()
        for item in top3:
            assert item["executable_directly"] is True
            aid = item.get("algorithm_id")
            if isinstance(aid, str) and ":" in aid and not aid.startswith("gismap:"):
                verified_algos.add(aid)
            top_tokens.update(_step_tokens(item))

        if top_tokens & set(case["expected_top3_any"]):
            hits += 1
        rank1_tokens = _step_tokens(top3[0])
        if rank1_tokens & set(case["expected_rank1_any"]):
            raw_rank1_hits += 1
            if (
                case["id"] == "th_02_dem_projected_hydro_prep"
                and fillsinks_installed
            ):
                assert top3[0].get("algorithm_id") == "native:fillsinkswangliu"
        elif (
            case["id"] == "th_05_watershed_missing_provider_neg"
            and not fillsinks_installed
        ):
            _assert_th05_contour_fallback(server, case, res, top3, top_tokens)
            fallback_rank1_hits += 1
        else:
            raise AssertionError((case["id"], top3[0]))
        assert not (top_tokens & set(case["must_not_recommend_direct"])), case["id"]

        block_codes = {
            r["code"]
            for b in res["blocked_suggestions"]
            for r in (b.get("reasons") or [])
        }
        for code in case["expected_block_codes"]:
            assert code in block_codes, (case["id"], code, block_codes)

    assert hits >= 13
    assert raw_rank1_hits + fallback_rank1_hits == len(contexts)
    if fillsinks_installed:
        assert raw_rank1_hits == len(contexts)
        assert fallback_rank1_hits == 0
    for aid in sorted(verified_algos):
        check = _call(server, "search_qgis_algorithms", {"algorithm_id": aid})
        assert check["ok"] is True
        assert check["algorithms"][0]["id"] == aid
    _assert_clean_stdout(server)


def test_real_search_context_with_files_max_bytes_and_analysis_plan(server, tmp_path):
    dem = _make_dem(server, tmp_path / "dem_4326.tif", epsg=4326)
    zones = _make_zones(tmp_path / "zones.geojson")
    dem_sha = hashlib.sha256(dem.read_bytes()).hexdigest()
    zones_sha = hashlib.sha256(zones.read_bytes()).hexdigest()
    before_files = sorted(p.name for p in tmp_path.iterdir())

    # 1. Read-only suggestion search with real input paths + max_response_bytes
    for limit in (2048, 8192, 32768):
        search_res = _call(
            server,
            "search_qgis_algorithms",
            {
                "keyword": "坡度",
                "limit": 10,
                "max_response_bytes": limit,
                "context": {
                    "goal": "计算坡度",
                    "inputs": [str(dem)],
                },
            },
        )
        assert search_res["ok"] is True, search_res
        assert response_budget.size(search_res) <= limit
        assert search_res["suggested_next_steps"][0]["tool"] == "reproject_layer"

    # Zero files created on disk and inputs untouched.
    assert sorted(p.name for p in tmp_path.iterdir()) == before_files
    assert hashlib.sha256(dem.read_bytes()).hexdigest() == dem_sha

    # 2. plan-only gismap:analysis writes zero files and returns verified next steps
    plan_out = tmp_path / "plan_only_out"
    plan_out.mkdir()
    plan_res = _call(
        server,
        "run_qgis_algorithm",
        {
            "algorithm_id": "gismap:analysis",
            "parameters": {
                "request": "reproject DEM",
                "inputs": [str(dem)],
                "output_dir": str(plan_out),
                "execute": False,
            },
        },
    )
    assert plan_res["ok"] is True, plan_res
    assert plan_res["mode"] == "plan"
    assert list(plan_out.iterdir()) == []
    caps = plan_res["plan"]["next_steps_meta"]["capabilities"]
    assert caps["registry_verified"] is True
    assert any(
        s.get("algorithm_id") == "native:slope"
        for s in plan_res["plan"]["suggested_next_steps"]
    )

    # 3. Execute zonal statistics and verify thematic cartography follow-ups
    zonal_out = tmp_path / "zonal_exec_out"
    zonal_out.mkdir()
    exec_res = _call(
        server,
        "run_qgis_algorithm",
        {
            "algorithm_id": "gismap:analysis",
            "parameters": {
                "request": "zonal statistics mean per polygon",
                "inputs": [str(dem), str(zones)],
                "output_dir": str(zonal_out),
            },
        },
    )
    assert exec_res["ok"] is True, exec_res
    next_tools = [s["tool"] for s in exec_res["plan"]["suggested_next_steps"]]
    assert "style_layer" in next_tools
    assert "export_map" not in next_tools
    assert hashlib.sha256(dem.read_bytes()).hexdigest() == dem_sha
    assert hashlib.sha256(zones.read_bytes()).hexdigest() == zones_sha
    _assert_clean_stdout(server)
