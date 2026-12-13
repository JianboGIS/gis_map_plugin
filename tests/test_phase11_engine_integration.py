"""Phase 11.0 real-QGIS acceptance tests for ``gismap:analysis``.

The module spawns one headless worker (module-scoped) and drives the public
``run_qgis_algorithm`` tool with synthetic GeoJSON/GeoTIFF data around
Changsha.  Assertions cover the real plan, real execution outputs, CRS choice,
geometry repair on a copy, input preservation and the delivery hand-off.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration


def _require_qgis():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:  # pragma: no cover - depends on the host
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
    instance._phase11_qgis_install = install  # type: ignore[attr-defined]
    try:
        yield instance
    finally:
        instance._gismap_manager.close()
        monkeypatch.undo()


def call(server, tool: str, arguments: dict) -> dict:
    _content, result = asyncio.run(server.call_tool(tool, arguments))
    assert isinstance(result, dict), result
    return result


def assert_clean_stdout(server) -> None:
    backend = server._gismap_manager.get()
    stray = getattr(backend, "stray_stdout", None)
    if callable(stray):
        assert stray() == [], "analysis must not print to the worker stdout protocol"


def analysis(server, **parameters) -> dict:
    return call(
        server,
        "run_qgis_algorithm",
        {"algorithm_id": "gismap:analysis", "parameters": parameters},
    )


def write_geojson(path: Path, features: list[dict]) -> Path:
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": features,
            }
        ),
        encoding="utf8",
    )
    return path


def point_feature(lon: float, lat: float, name: str) -> dict:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


def polygon_feature(ring: list[list[float]], name: str = "study") -> dict:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def study_data(tmp_path: Path) -> tuple[Path, Path]:
    points = write_geojson(
        tmp_path / "points.geojson",
        [
            point_feature(112.95 + 0.02 * index, 28.10 + 0.01 * index, f"p{index}")
            for index in range(5)
        ],
    )
    polygon = write_geojson(
        tmp_path / "study.geojson",
        [
            polygon_feature(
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
    return points, polygon


def make_raster(server, path: Path) -> Path:
    install = server._phase11_qgis_install
    code = """
import sys
import numpy as np
from osgeo import gdal, osr
width, height = 40, 30
driver = gdal.GetDriverByName("GTiff")
ds = driver.Create(sys.argv[1], width, height, 1, gdal.GDT_Float32)
crs = osr.SpatialReference()
crs.ImportFromEPSG(4326)
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform((112.8, 0.01, 0.0, 28.3, 0.0, -0.01))
rows, cols = np.indices((height, width))
values = (10.0 + cols + rows).astype("float32")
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
    assert path.is_file() and path.stat().st_size > 0
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assert_outputs_are_safe(
    result: dict, output_dir: Path, inputs: list[Path]
) -> list[Path]:
    output_dir = output_dir.resolve()
    paths = [Path(item["path"]) for item in result["results"]]
    assert paths, result
    canonical = {str(path.resolve()) for path in paths}
    assert len(canonical) == len(paths), "analysis outputs must be unique"
    for path in paths:
        assert path.is_absolute()
        assert path.is_file() and path.stat().st_size > 0
        assert (
            path.resolve().parent == output_dir or output_dir in path.resolve().parents
        )
        for source in inputs:
            assert path.resolve() != source.resolve(), "analysis overwrote an input"
    assert [item["id"] for item in result["results"]] == [
        step["id"] for step in result["plan"]["steps"]
    ]
    assert result["primary_result"]["path"] == result["results"][-1]["path"]
    assert result["plan"]["primary_output"] == result["results"][-1]["path"]
    return paths


def assert_delivery(result: dict, output_dir: Path) -> dict:
    """The agreed delivery contract must succeed for a successful execution."""

    assert result.get("ok") is True, result
    delivery = result["delivery"]
    assert set(delivery) >= {
        "quality",
        "summary",
        "report_path",
        "map",
        "review_required",
    }
    assert isinstance(delivery["review_required"], bool)
    assert delivery["quality"], "delivery quality must not be empty"
    report = Path(delivery["report_path"])
    assert report.is_file()
    assert output_dir.resolve() in report.resolve().parents
    assert report.name == "analysis_report.md"
    assert (output_dir / "analysis_audit.json").is_file()
    return delivery


def test_real_search_discovers_analysis_and_plan_only_writes_nothing(server, tmp_path):
    points, polygon = study_data(tmp_path)
    search = call(
        server,
        "search_qgis_algorithms",
        {"keyword": "analysis", "provider": "gismap", "include_parameters": True},
    )
    assert search["ok"] is True
    assert any(entry["id"] == "gismap:analysis" for entry in search["algorithms"])

    out = tmp_path / "plan_out"
    out.mkdir()
    result = analysis(
        server,
        request="对点做1000米缓冲区并裁剪到研究区多边形内",
        inputs=[str(points), str(polygon)],
        output_dir=str(out),
        execute=False,
    )
    assert result["ok"] is True, result
    assert result["mode"] == "plan"
    assert result["step_count"] >= 4
    plan = result["plan"]
    assert plan["goal_kind"] == "proximity_clip"
    assert plan["crs"].startswith("EPSG:")
    assert plan["crs_source"] in {"shared", "recommended", "explicit"}
    assert [step["action"] for step in plan["steps"]].count("buffer_layer") == 1
    assert plan["steps"][-1]["action"] == "clip_layer"
    assert result["results"] == [] and result["output_paths"] == []
    assert result["delivery"] is None
    assert list(out.iterdir()) == [], "plan-only must not create any output"
    assert_clean_stdout(server)


def test_real_proximity_clip_executes_and_preserves_inputs(server, tmp_path):
    points, polygon = study_data(tmp_path)
    hashes = {path: sha256(path) for path in (points, polygon)}
    out = tmp_path / "clip_out"
    out.mkdir()
    result = analysis(
        server,
        request="对点做1000米缓冲区并裁剪到研究区多边形",
        inputs=[str(points), str(polygon)],
        output_dir=str(out),
    )
    assert result["mode"] == "execute"
    assert result["results"], result
    paths = assert_outputs_are_safe(result, out, [points, polygon])
    assert result["results"][-1]["action"] == "clip_layer"
    assert result["results"][-1]["metrics"].get("feature_count") is not None
    assert result["plan"]["crs"] in {
        step["params"].get("target_crs") for step in result["plan"]["steps"]
    }
    for source, digest in hashes.items():
        assert sha256(source) == digest, f"input changed: {source}"
    assert_delivery(result, out)
    assert all(path.resolve().parent == out.resolve() for path in paths)
    assert_clean_stdout(server)


def test_real_zonal_statistics_writes_real_columns(server, tmp_path):
    _points, polygon = study_data(tmp_path)
    raster = make_raster(server, tmp_path / "values.tif")
    out = tmp_path / "zonal_out"
    out.mkdir()
    result = analysis(
        server,
        request="统计每个多边形内的栅格均值和最大值",
        inputs=[str(raster), str(polygon)],
        output_dir=str(out),
    )
    assert result["results"], result
    paths = assert_outputs_are_safe(result, out, [raster, polygon])
    assert result["results"][-1]["action"] == "zonal_statistics"
    metrics = result["results"][-1]["metrics"]
    assert metrics["statistics"] == ["mean", "max"]
    assert "z_mean" in metrics["statistics_columns"]
    assert metrics["feature_count"] == 1

    inspected = call(server, "inspect_layer", {"path": str(paths[-1])})
    assert inspected["ok"] is True, inspected
    field_names = {field["name"] for field in inspected["fields"]}
    assert {"z_mean", "z_max"} <= field_names
    assert inspected["feature_count"] == 1
    assert inspected["crs"]["authid"] == result["plan"]["crs"]
    assert_delivery(result, out)
    assert_clean_stdout(server)


def test_real_invalid_geometry_is_repaired_on_a_copy(server, tmp_path):
    points, _polygon = study_data(tmp_path)
    bowtie = write_geojson(
        tmp_path / "bowtie.geojson",
        [
            polygon_feature(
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
    digest = sha256(bowtie)
    out = tmp_path / "repair_out"
    out.mkdir()
    result = analysis(
        server,
        request="buffer points by 500米 and clip to the bowtie polygon",
        inputs=[str(points), str(bowtie)],
        output_dir=str(out),
    )
    assert result["results"], result
    actions = [item["action"] for item in result["results"]]
    assert "fix_geometries" in actions
    fix_item = next(
        item for item in result["results"] if item["action"] == "fix_geometries"
    )
    assert fix_item["metrics"]["invalid_geometries_before"] >= 1
    assert fix_item["metrics"]["invalid_geometries_after"] == 0
    assert any(
        "repaired on a copy" in warning for warning in result["plan"]["warnings"]
    )
    assert sha256(bowtie) == digest, "the invalid input must never be edited"
    assert_outputs_are_safe(result, out, [points, bowtie])
    assert_delivery(result, out)
    assert_clean_stdout(server)


def test_real_make_map_returns_delivered_artifacts(server, tmp_path):
    points, polygon = study_data(tmp_path)
    out = tmp_path / "map_out"
    out.mkdir()
    result = analysis(
        server,
        request="buffer points by 500米 and clip to the study polygon",
        inputs=[str(points), str(polygon)],
        output_dir=str(out),
        make_map=True,
    )
    delivery = assert_delivery(result, out)
    map_report = delivery["map"]
    assert isinstance(map_report, dict)
    assert map_report["requested"] is True
    if map_report["ok"]:
        map_dir = out / "map"
        assert map_dir.is_dir()
        for key in ("project_path", "png_path"):
            artifact = map_report.get(key)
            assert artifact and Path(artifact).is_file()
            assert map_dir.resolve() in Path(artifact).resolve().parents
        png = Path(map_report["png_path"])
        assert png.stat().st_size > 0
        deliverables = result.get("map_deliverables") or []
        assert (
            deliverables
            and deliverables[0]["project_path"] == map_report["project_path"]
        )
        assert deliverables[0]["export_paths"]
    else:
        assert map_report["problems"], (
            "an unsuccessful map must state explicit problems"
        )
        assert delivery["review_required"] is True
    assert_outputs_are_safe(result, out, [points, polygon])
    assert_clean_stdout(server)


def test_real_ambiguous_inputs_are_refused_without_writing(server, tmp_path):
    _points, polygon = study_data(tmp_path)
    raster = make_raster(server, tmp_path / "one.tif")
    second = tmp_path / "two.tif"
    shutil.copyfile(raster, second)
    out = tmp_path / "refused_out"
    out.mkdir()
    result = analysis(
        server,
        request="zonal statistics of mean raster value",
        inputs=[str(raster), str(second), str(polygon)],
        output_dir=str(out),
    )
    assert result["ok"] is False
    assert "error" in result
    assert result["error"]["code"] in {
        "AMBIGUOUS_ROLES",
        "UNUSED_INPUTS",
        "REQUIRES_RASTER",
    }
    assert result.get("results", []) == []
    assert list(out.iterdir()) == []
    assert_clean_stdout(server)
