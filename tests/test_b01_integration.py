"""Real QGIS headless integration tests for 0.9.0 B01 decision records."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker import analysis_decisions as decisions
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration


def _require_qgis():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:  # pragma: no cover - depends on host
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
    instance._b01_qgis_install = install  # type: ignore[attr-defined]
    try:
        yield instance
    finally:
        instance._gismap_manager.close()
        monkeypatch.undo()


def _call(server, tool: str, arguments: dict) -> dict:
    _content, result = asyncio.run(server.call_tool(tool, arguments))
    assert isinstance(result, dict), result
    return result


def _analysis(server, **parameters) -> dict:
    return _call(
        server,
        "run_qgis_algorithm",
        {"algorithm_id": "gismap:analysis", "parameters": parameters},
    )


def _write_geojson(path: Path, features: list[dict], crs: str = "EPSG:4326") -> Path:
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": crs}},
                "features": features,
            }
        ),
        encoding="utf8",
    )
    return path


def _point(lon: float, lat: float, name: str) -> dict:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


def _polygon(ring: list[list[float]], name: str = "study") -> dict:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def _make_raster(server, path: Path, *, epsg: int = 4326) -> Path:
    install = server._b01_qgis_install
    if epsg == 4326:
        gt = "(112.8, 0.01, 0.0, 28.3, 0.0, -0.01)"
    else:
        gt = "(580000.0, 100.0, 0.0, 3130000.0, 0.0, -100.0)"
    code = f"""
import sys
import numpy as np
from osgeo import gdal, osr
width, height = 40, 30
driver = gdal.GetDriverByName("GTiff")
ds = driver.Create(sys.argv[1], width, height, 1, gdal.GDT_Float32)
crs = osr.SpatialReference()
crs.ImportFromEPSG({epsg})
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform({gt})
rows, cols = np.indices((height, width))
values = (10.0 + cols * 2.0 + rows).astype("float32")
band = ds.GetRasterBand(1)
band.WriteArray(values)
band.SetNoDataValue(-9999.0)
band.FlushCache()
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
    assert path.is_file()
    return path


def _make_shapefile(server, geojson_path: Path, shp_path: Path) -> Path:
    install = server._b01_qgis_install
    code = """
import sys
from osgeo import ogr
src = ogr.Open(sys.argv[1])
drv = ogr.GetDriverByName("ESRI Shapefile")
dst = drv.CreateDataSource(sys.argv[2])
dst.CopyLayer(src.GetLayer(0), "pts")
dst = None
src = None
"""
    subprocess.run(
        [str(install.python_executable), "-c", code, str(geojson_path), str(shp_path)],
        env=install.build_env(),
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    assert shp_path.is_file()
    return shp_path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_b01_real_auto_crs_unknown_upstream_and_plan_only(server, tmp_path):
    pts = _write_geojson(
        tmp_path / "pts.geojson",
        [_point(112.95, 28.10, "p1"), _point(113.02, 28.15, "p2")],
    )
    poly = _write_geojson(
        tmp_path / "poly.geojson",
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
    hashes = {p: _sha256(p) for p in (pts, poly)}

    plan_out = tmp_path / "plan_only"
    plan_out.mkdir()
    planned = _analysis(
        server,
        request="对点做500米缓冲区并裁剪到研究区",
        inputs=[str(pts), str(poly)],
        output_dir=str(plan_out),
        execute=False,
    )
    assert planned["ok"] is True
    assert planned["mode"] == "plan"
    assert list(plan_out.iterdir()) == []
    assert planned["decision_summary"]["executed_all_planned"] is False
    assert planned["plan"]["decision_records"]["summary_counts"]["completed_steps"] == 0

    exec_out = tmp_path / "exec_auto"
    exec_out.mkdir()
    res = _analysis(
        server,
        request="对点做500米缓冲区并裁剪到研究区",
        inputs=[str(pts), str(poly)],
        output_dir=str(exec_out),
    )
    assert res["ok"] is True, res
    assert "decision_records" not in res["plan"]
    audit = json.loads(Path(res["audit_path"]).read_text(encoding="utf8"))
    bundle = audit["decision_records"]
    assert bundle["schema_version"] == "0.9.0"
    assert bundle["plan_vs_actual"]["executed_all_planned"] is True
    by_id = {r["decision_id"]: r for r in bundle["records"]}
    assert by_id["dec_target_crs"]["source"] == "rule_recommended"
    assert by_id["dec_target_crs"]["actual"] == "EPSG:4526"
    assert by_id["dec_upstream_0"]["source"] == "unknown"
    assert by_id["dec_upstream_0"]["verification_required"] is True
    report = Path(res["report_path"]).read_text(encoding="utf8")
    assert "3.1 决策追溯与计划/实际差异" in report
    assert "None" not in report
    for p, digest in hashes.items():
        assert _sha256(p) == digest


def test_b01_real_explicit_crs_and_declared_upstream(server, tmp_path):
    pts = _write_geojson(
        tmp_path / "pts.geojson",
        [_point(112.95, 28.10, "p1"), _point(113.02, 28.15, "p2")],
    )
    out = tmp_path / "explicit_out"
    out.mkdir()
    res = _analysis(
        server,
        request="buffer points by 500 m",
        inputs=[str(pts)],
        output_dir=str(out),
        options={
            "crs": "EPSG:32649",
            "upstream": {"method": "GPS field survey", "value_unit": "none"},
        },
    )
    assert res["ok"] is True, res
    audit = json.loads(Path(res["audit_path"]).read_text(encoding="utf8"))
    by_id = {r["decision_id"]: r for r in audit["decision_records"]["records"]}
    assert by_id["dec_target_crs"]["source"] == "user_declared"
    assert by_id["dec_target_crs"]["actual"] == "EPSG:32649"
    assert by_id["dec_buffer_distance"]["source"] == "user_declared"
    assert by_id["dec_buffer_distance"]["actual"]["value"] == 500.0
    assert by_id["dec_upstream_0"]["source"] == "user_declared"


def test_b01_real_repair_and_failure_unexecuted(server, tmp_path):
    pts = _write_geojson(tmp_path / "pts.geojson", [_point(113.0, 28.15, "p1")])
    bowtie = _write_geojson(
        tmp_path / "bowtie.geojson",
        [
            _polygon(
                [
                    [112.9, 28.1],
                    [113.1, 28.2],
                    [113.1, 28.1],
                    [112.9, 28.2],
                    [112.9, 28.1],
                ],
                "bowtie",
            )
        ],
    )
    repair_out = tmp_path / "repair_ok"
    repair_out.mkdir()
    ok_res = _analysis(
        server,
        request="buffer points by 500 m and clip to bowtie",
        inputs=[str(pts), str(bowtie)],
        output_dir=str(repair_out),
    )
    assert ok_res["ok"] is True, ok_res
    audit = json.loads(Path(ok_res["audit_path"]).read_text(encoding="utf8"))
    rep_recs = [
        r
        for r in audit["decision_records"]["records"]
        if r["category"] == "geometry_repair"
    ]
    assert rep_recs and rep_recs[0]["actual"]["invalid_before"] >= 1
    assert rep_recs[0]["actual"]["invalid_after"] == 0

    fail_out = tmp_path / "repair_disabled_fail"
    fail_out.mkdir()
    fail_res = _analysis(
        server,
        request="buffer points by 500 m and clip to bowtie",
        inputs=[str(pts), str(bowtie)],
        output_dir=str(fail_out),
        options={"fix_geometries": False},
    )
    assert fail_res["ok"] is False
    assert fail_res["report_path"] is None
    assert not (fail_out / "analysis_audit.json").exists()
    pva = fail_res["decision_records"]["plan_vs_actual"]
    assert pva["executed_all_planned"] is False
    assert pva["failed_step_count"] == 1
    assert pva["executed_step_count"] >= 1


def test_b01_real_resampling_classification_and_fallback(server, tmp_path):
    ras = _make_raster(server, tmp_path / "dem.tif", epsg=4326)
    reproj_out = tmp_path / "reproj_out"
    reproj_out.mkdir()
    reproj_res = _analysis(
        server,
        request="reproject raster",
        inputs=[str(ras)],
        output_dir=str(reproj_out),
        options={"resampling": "bilinear"},
    )
    assert reproj_res["ok"] is True, reproj_res
    reproj_audit = json.loads(Path(reproj_res["audit_path"]).read_text(encoding="utf8"))
    res_rec = next(
        r
        for r in reproj_audit["decision_records"]["records"]
        if r["category"] == "resampling"
    )
    assert res_rec["source"] == "user_declared"
    assert res_rec["planned"] == "bilinear"
    assert res_rec["actual"] == "bilinear"
    assert res_rec["actual_source"] == "actual_execution"

    # Zonal statistics + range fallback + classification divergence (5 -> 2)
    polys = _write_geojson(
        tmp_path / "zones.geojson",
        [
            _polygon(
                [
                    [112.82, 28.05],
                    [112.92, 28.05],
                    [112.92, 28.15],
                    [112.82, 28.15],
                    [112.82, 28.05],
                ],
                "z1",
            ),
            _polygon(
                [
                    [112.93, 28.05],
                    [113.03, 28.05],
                    [113.03, 28.15],
                    [112.93, 28.15],
                    [112.93, 28.05],
                ],
                "z2",
            ),
            _polygon(
                [
                    [113.04, 28.16],
                    [113.14, 28.16],
                    [113.14, 28.26],
                    [113.04, 28.26],
                    [113.04, 28.16],
                ],
                "z3",
            ),
        ],
    )
    zonal_out = tmp_path / "zonal_map_out"
    zonal_out.mkdir()
    zonal_res = _analysis(
        server,
        request="zonal statistics per polygon",
        inputs=[str(ras), str(polys)],
        output_dir=str(zonal_out),
        make_map=True,
        options={
            "statistics": ["mean", "range"],
            "style": {
                "renderer": "graduated",
                "field": "z_mean",
                "mode": "jenks",
                "classes": 5,
            },
        },
    )
    assert zonal_res["ok"] is True, zonal_res
    z_audit = json.loads(Path(zonal_res["audit_path"]).read_text(encoding="utf8"))
    z_bundle = z_audit["decision_records"]
    fb_recs = [
        r for r in z_bundle["records"] if r["category"] == "acceleration_fallback"
    ]
    assert fb_recs and fb_recs[0]["diverged"] is True
    assert (
        fb_recs[0]["evidence"]["fallback_reason"]
        == "unsupported_statistics_for_turbo"
    )
    cls_rec = next(r for r in z_bundle["records"] if r["category"] == "classification")
    assert cls_rec["source"] == "user_declared"
    assert cls_rec["actual_source"] == "actual_execution"
    assert cls_rec["planned"]["classes"] == 5
    assert 1 <= cls_rec["actual"]["classes"] < 5
    assert cls_rec["diverged"] is True

    # Shapefile buffer fallback
    pts = _write_geojson(tmp_path / "shp_pts.geojson", [_point(113.0, 28.15, "p1")])
    shp = _make_shapefile(server, pts, tmp_path / "shp_pts.shp")
    shp_out = tmp_path / "shp_buf_out"
    shp_out.mkdir()
    shp_res = _analysis(
        server,
        request="buffer points by 500 m",
        inputs=[str(shp)],
        output_dir=str(shp_out),
    )
    assert shp_res["ok"] is True, shp_res
    shp_audit = json.loads(Path(shp_res["audit_path"]).read_text(encoding="utf8"))
    shp_fb = [
        r
        for r in shp_audit["decision_records"]["records"]
        if r["category"] == "acceleration_fallback"
    ]
    assert shp_fb and shp_fb[0]["evidence"]["fallback_reason"] == "shapefile_input"

    # Cross-scenario reuse check: raster reproject vs shapefile buffer -> refused
    cmp = decisions.compare_decision_contexts(
        reproj_audit["decision_records"]["applicability"],
        shp_audit["decision_records"]["applicability"],
    )
    assert cmp["reusable"] is False
