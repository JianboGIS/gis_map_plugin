"""Real QGIS headless integration tests for 0.9.0 B02 Methods and Mermaid."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker import analysis_delivery as delivery
from gismap_mcp.qgis_worker import analysis_mermaid as mermaid
from gismap_mcp.qgis_worker import analysis_methods as methods
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration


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
    instance._b02_qgis_install = install  # type: ignore[attr-defined]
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
    install = server._b02_qgis_install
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
ds.SetGeoTransform((112.8, 0.01, 0.0, 28.3, 0.0, -0.01))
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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_clean_b02_files(out_dir: Path) -> tuple[str, str, str]:
    mmd = (out_dir / "workflow.mmd").read_text(encoding="utf8")
    zh = (out_dir / "methods_zh.md").read_text(encoding="utf8")
    en = (out_dir / "methods_en.md").read_text(encoding="utf8")
    for text in (mmd, zh, en):
        assert not mermaid.has_local_absolute_path(text), text
        assert "None" not in text, text
    val = mermaid.parse_and_validate_mermaid(mmd)
    assert val["valid"] is True, val
    return mmd, zh, en


def test_b02_real_serial_and_branch_convergence_with_declared_and_unknown_upstream(
    server, tmp_path
):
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

    # 1) Serial pipeline with user-declared upstream + explicit CRS
    serial_out = tmp_path / "serial_out"
    serial_out.mkdir()
    serial_res = _analysis(
        server,
        request="buffer points by 500 m",
        inputs=[str(pts)],
        output_dir=str(serial_out),
        options={
            "crs": "EPSG:32649",
            "upstream": {"method": "GPS survey", "resampling": "none"},
        },
    )
    assert serial_res["ok"] is True, serial_res
    assert "```mermaid" not in json.dumps(serial_res, ensure_ascii=False)
    mmd_s, zh_s, en_s = _assert_clean_b02_files(serial_out)
    val_s = mermaid.parse_and_validate_mermaid(mmd_s)
    assert set(val_s["edges"]) == {
        ("in_0", "reproject_features"),
        ("reproject_features", "buffer"),
    }
    assert "用户声明" in zh_s and "caller-declared" in en_s
    assert "EPSG:32649" in zh_s and "EPSG:32649" in en_s
    assert "500" in zh_s and "500" in en_s
    assert "gismap:shapely_buffer" in zh_s and "gismap:shapely_buffer" in en_s
    assert "[step:buffer" in zh_s and "[step:buffer" in en_s

    # 2) Two-branch convergence with unknown upstream + plan-only check
    plan_out = tmp_path / "plan_only"
    plan_out.mkdir()
    plan_res = _analysis(
        server,
        request="对点做500米缓冲区并裁剪到研究区",
        inputs=[str(pts), str(poly)],
        output_dir=str(plan_out),
        execute=False,
    )
    assert plan_res["ok"] is True
    assert list(plan_out.iterdir()) == []
    plan_bundle = methods.generate_methods_bundle(plan_res)
    assert "plan-only" in plan_bundle["methods_zh"]
    assert "Plan-only" in plan_bundle["methods_en"]

    branch_out = tmp_path / "branch_out"
    branch_out.mkdir()
    branch_res = _analysis(
        server,
        request="对点做500米缓冲区并裁剪到研究区",
        inputs=[str(pts), str(poly)],
        output_dir=str(branch_out),
    )
    assert branch_res["ok"] is True, branch_res
    mmd_b, zh_b, en_b = _assert_clean_b02_files(branch_out)
    val_b = mermaid.parse_and_validate_mermaid(mmd_b)
    edges_b = set(val_b["edges"])
    assert ("reproject_features", "buffer") in edges_b
    assert ("buffer", "clip") in edges_b
    assert ("reproject_mask", "clip") in edges_b
    assert ("reproject_features", "reproject_mask") not in edges_b
    assert ("reproject_mask", "buffer") not in edges_b
    assert "未知" in zh_b and "unknown" in en_b
    assert "dec_upstream_0" in zh_b and "dec_upstream_0" in en_b
    report_b = Path(branch_res["report_path"]).read_text(encoding="utf8")
    assert "### 3.2 工作流依赖图（Mermaid）" in report_b
    assert "### 3.4 方法草稿（中文 Methods）" in report_b
    assert "### 3.5 方法草稿（English Methods）" in report_b
    assert "None" not in report_b

    for p, digest in hashes.items():
        assert _sha256(p) == digest


def test_b02_real_auto_repair_zonal_fallback_and_failure_abort(server, tmp_path):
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

    # 3) Auto-repair
    repair_out = tmp_path / "repair_out"
    repair_out.mkdir()
    repair_res = _analysis(
        server,
        request="buffer points by 500 m and clip to bowtie",
        inputs=[str(pts), str(bowtie)],
        output_dir=str(repair_out),
    )
    assert repair_res["ok"] is True, repair_res
    mmd_r, zh_r, en_r = _assert_clean_b02_files(repair_out)
    assert "class fix_mask repair" in mmd_r
    assert "native:fixgeometries" in zh_r and "native:fixgeometries" in en_r
    assert "[step:fix_mask" in zh_r and "[step:fix_mask" in en_r

    # 4) Failure-abort (standalone failure generation)
    fail_out = tmp_path / "fail_out"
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

    fail_methods_dir = tmp_path / "fail_methods_out"
    fail_methods_dir.mkdir()
    standalone = delivery.deliver_failure_methods(
        output_dir=str(fail_methods_dir), failure_payload=fail_res
    )
    assert standalone["ok"] is True
    assert standalone["mermaid_validation"]["valid"] is True
    mmd_f, zh_f, en_f = _assert_clean_b02_files(fail_methods_dir)
    fail_md = (fail_methods_dir / "failure_methods_report.md").read_text(
        encoding="utf8"
    )
    assert "class clip failed" in mmd_f
    assert "失败" in zh_f and "failed" in en_f
    assert "INVALID_GEOMETRY" in fail_md
    assert not mermaid.has_local_absolute_path(fail_md)
    assert "None" not in fail_md

    # 5) Raster zonal fallback + map classification divergence
    ras = _make_raster(server, tmp_path / "dem.tif")
    zones = _write_geojson(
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
        ],
    )
    zonal_out = tmp_path / "zonal_out"
    zonal_out.mkdir()
    zonal_res = _analysis(
        server,
        request="zonal statistics per polygon",
        inputs=[str(ras), str(zones)],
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
    mmd_z, zh_z, en_z = _assert_clean_b02_files(zonal_out)
    assert "map_delivery" in mmd_z
    assert "native:zonalstatisticsfb" in zh_z and "native:zonalstatisticsfb" in en_z
    assert "unsupported_statistics_for_turbo" in zh_z
    assert "unsupported_statistics_for_turbo" in en_z
    assert "dec_map_classification" in zh_z and "dec_map_classification" in en_z
