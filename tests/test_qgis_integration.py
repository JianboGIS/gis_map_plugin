"""Real end-to-end M1 integration tests against the locally installed QGIS.

These tests intentionally use the real python-qgis-ltr installation via
HeadlessWorkerBackend and generate sample GeoJSON/GeoPackage/Shapefile data
inside tmp_path.  They are skipped only when no QGIS installation is found.
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.backends.base import BackendError
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, QGISInstallation, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration


def _install_or_skip() -> QGISInstallation:
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")
    return installation


@pytest.fixture(scope="module")
def qgis_installation() -> QGISInstallation:
    return _install_or_skip()


@pytest.fixture(scope="module")
def backend(qgis_installation):
    b = HeadlessWorkerBackend(qgis_installation, timeout=300, startup_timeout=300)
    yield b
    b.close()


@pytest.fixture(scope="module")
def sample_geojson(tmp_path_factory):
    path = tmp_path_factory.mktemp("gismap-integration") / "sample.geojson"
    payload = {
        "type": "FeatureCollection",
        "name": "sample",
        "crs": {
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"},
        },
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "北京", "value": 1.5},
                "geometry": {"type": "Point", "coordinates": [116.4074, 39.9042]},
            },
            {
                "type": "Feature",
                "properties": {"name": "上海", "value": 2.5},
                "geometry": {"type": "Point", "coordinates": [121.4737, 31.2304]},
            },
            {
                "type": "Feature",
                "properties": {"name": "广州", "value": 3.5},
                "geometry": {"type": "Point", "coordinates": [113.2644, 23.1291]},
            },
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _write_shapefile_files(
    directory: Path, *, cpg: str | None, encoding: str = "utf-8"
) -> Path:
    """Write a minimal, valid point shapefile without GDAL."""

    directory.mkdir(parents=True, exist_ok=True)
    shp = directory / "cities.shp"

    records = [
        ("北京", 1.5, 116.4074, 39.9042),
        ("上海", 2.5, 121.4737, 31.2304),
        ("广州", 3.5, 113.2644, 23.1291),
    ]

    shp_bytes = bytearray()
    shp_bytes += struct.pack(">i", 9994)
    shp_bytes += b"\x00" * 20
    shp_bytes += struct.pack(">i", 50)
    shp_bytes += struct.pack("<i", 1000)
    shp_bytes += struct.pack("<i", 5)
    shp_bytes += struct.pack("<4d", 113.2644, 23.1291, 121.4737, 39.9042)
    shp_bytes += struct.pack("<4d", 0, 0, 0, 0)

    for index, (_, _, x, y) in enumerate(records, start=1):
        shp_bytes += struct.pack(">i", index)
        shp_bytes += struct.pack(">i", 10)
        shp_bytes += struct.pack("<i", 1)
        shp_bytes += struct.pack("<2d", x, y)
    shp_bytes[24:28] = struct.pack(">i", len(shp_bytes) // 2)
    shp.write_bytes(shp_bytes)

    shx_bytes = bytearray()
    shx_bytes += struct.pack(">i", 9994)
    shx_bytes += b"\x00" * 20
    shx_bytes += struct.pack(">i", 50 + 4 * len(records))
    shx_bytes += struct.pack("<i", 1000)
    shx_bytes += struct.pack("<i", 5)
    shx_bytes += struct.pack("<4d", 113.2644, 23.1291, 121.4737, 39.9042)
    shx_bytes += struct.pack("<4d", 0, 0, 0, 0)
    offset = 50
    for _ in records:
        shx_bytes += struct.pack(">i", offset)
        shx_bytes += struct.pack(">i", 10)
        offset += 10
    shx_bytes[24:28] = struct.pack(">i", len(shx_bytes) // 2)
    shp.with_suffix(".shx").write_bytes(shx_bytes)

    header = bytearray()
    header += struct.pack("<B", 3)
    header += struct.pack("<3B", 126, 12, 7)
    header += struct.pack("<I", len(records))
    # dBASE header length = 32-byte header + 32 bytes per field descriptor + 1
    field_count = 1
    header_length = 32 + 32 * field_count + 1
    header += struct.pack("<H", header_length)
    header += struct.pack("<H", 1 + 30)  # deletion flag + one 30-byte field
    header += b"\x00" * 20
    field = bytearray()
    field += b"name".ljust(11, b"\x00")
    field += b"C"
    field += b"\x00" * 4
    field += struct.pack("<B", 30)
    field += struct.pack("<B", 0)
    field += b"\x00" * 14
    header += field
    header += b"\x0d"
    rows = bytearray()
    for name, _, _, _ in records:
        raw = name.encode(encoding)
        rows += b" " + raw.ljust(30, b" ")[:30]
    rows += b"\x1a"
    dbf = header + rows
    shp.with_suffix(".dbf").write_bytes(dbf)

    prj = (
        'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",'
        'SPHEROID["WGS_1984",6378137.0,298.257223563]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
    )
    shp.with_suffix(".prj").write_text(prj, encoding="ascii")
    if cpg is not None:
        shp.with_suffix(".cpg").write_text(cpg, encoding="ascii")
    return shp


@pytest.fixture(scope="module")
def sample_shapefile(tmp_path_factory):
    directory = tmp_path_factory.mktemp("gismap-integration-shp")
    return _write_shapefile_files(directory, cpg="UTF-8", encoding="utf-8")


@pytest.fixture(scope="module")
def sample_shapefile_gbk_cpg(tmp_path_factory):
    directory = tmp_path_factory.mktemp("gismap-integration-shp-gbk")
    return _write_shapefile_files(directory, cpg="GBK", encoding="gb18030")


@pytest.fixture(scope="module")
def sample_shapefile_gb18030_without_cpg(tmp_path_factory):
    directory = tmp_path_factory.mktemp("gismap-integration-shp-gb18030")
    return _write_shapefile_files(directory, cpg=None, encoding="gb18030")


def _find_gdal_tool(installation: QGISInstallation, name: str) -> Path | None:
    for directory in (installation.root / "bin", installation.prefix / "bin"):
        for filename in (f"{name}.exe", name):
            candidate = directory / filename
            if candidate.is_file():
                return candidate
    located = shutil.which(name, path=installation.build_env().get("PATH"))
    return Path(located) if located else None


@pytest.fixture(scope="module")
def sample_geopackage(sample_geojson, qgis_installation, tmp_path_factory):
    output = tmp_path_factory.mktemp("gismap-integration-gpkg") / "sample.gpkg"
    ogr2ogr = _find_gdal_tool(qgis_installation, "ogr2ogr")
    if ogr2ogr is None:
        pytest.skip("ogr2ogr not found in QGIS installation")
    result = subprocess.run(
        [str(ogr2ogr), "-f", "GPKG", str(output), str(sample_geojson)],
        env=qgis_installation.build_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert output.exists(), result.stderr
    return output


@pytest.fixture(scope="module")
def sample_raster(sample_shapefile, qgis_installation, tmp_path_factory):
    output = tmp_path_factory.mktemp("gismap-integration-tif") / "sample.tif"
    gdal_rasterize = _find_gdal_tool(qgis_installation, "gdal_rasterize")
    if gdal_rasterize is None:
        pytest.skip("gdal_rasterize not found in QGIS installation")
    result = subprocess.run(
        [
            str(gdal_rasterize),
            "-burn",
            "1",
            "-ts",
            "64",
            "64",
            "-a_srs",
            "EPSG:4326",
            "-te",
            "113",
            "23",
            "122",
            "40",
            str(sample_shapefile),
            str(output),
        ],
        env=qgis_installation.build_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert output.exists(), result.stderr
    return output


def test_check_qgis_environment_real(backend):
    result = backend.execute("check_environment", {})
    assert result["qgis_version"]
    assert result["qgis_version_int"] >= 30000
    assert result["python_version"]
    assert result["proj_version"]
    assert result["gdal_version"]
    assert result["processing_algorithm_count"] > 0
    assert "native" in result["processing_providers"]
    assert isinstance(result["chinese_fonts"], list)
    assert backend.stray_stdout() == []


def test_ping(backend):
    assert backend.execute("ping", {}) == {"pong": True}


def test_inspect_geojson(backend, sample_geojson):
    result = backend.execute("inspect_layer", {"path": str(sample_geojson)})
    assert result["layer_type"] == "vector"
    assert result["geometry_type"] == "Point"
    assert result["feature_count"] == 3
    assert result["crs"]["authid"] == "EPSG:4326"
    assert result["crs"]["is_geographic"] is True
    assert result["bbox"]["min_x"] == pytest.approx(113.2644)
    assert result["bbox"]["max_y"] == pytest.approx(39.9042)
    assert len(result["sample_rows"]) == 3
    assert result["sample_rows"][0]["attributes"]["name"] == "北京"
    assert result["invalid_geometry_count"] == 0
    assert result["recommended_cgcs2000"]["epsg"] == 4527
    assert backend.stray_stdout() == []


def test_inspect_geopackage(backend, sample_geopackage):
    result = backend.execute("inspect_layer", {"path": str(sample_geopackage)})
    assert result["layer_type"] == "vector"
    assert result["feature_count"] == 3
    assert result["crs"]["authid"] == "EPSG:4326"
    assert result["geometry_type"] == "Point"
    names = [field["name"] for field in result["fields"]]
    assert "name" in names
    assert result["recommended_cgcs2000"]["zone_width"] == 3


def test_inspect_shapefile_with_cpg(backend, sample_shapefile):
    result = backend.execute("inspect_layer", {"path": str(sample_shapefile)})
    assert result["layer_type"] == "vector"
    assert result["feature_count"] == 3
    assert result["encoding"].upper() in {"UTF-8", "UTF8"}
    assert result["sample_rows"][0]["attributes"]["name"] == "北京"
    assert result["crs"]["authid"] == "EPSG:4326"


def test_inspect_shapefile_gbk_cpg(backend, sample_shapefile_gbk_cpg):
    result = backend.execute("inspect_layer", {"path": str(sample_shapefile_gbk_cpg)})
    assert result["sample_rows"][0]["attributes"]["name"] == "北京"
    assert result["encoding"].upper() in {"GB18030", "GBK"}


def test_inspect_shapefile_gb18030_without_cpg(
    backend, sample_shapefile_gb18030_without_cpg
):
    result = backend.execute(
        "inspect_layer", {"path": str(sample_shapefile_gb18030_without_cpg)}
    )
    assert result["sample_rows"][0]["attributes"]["name"] == "北京"
    assert result["encoding"].upper() in {"GB18030", "GBK"}


def test_inspect_raster(backend, sample_raster):
    result = backend.execute("inspect_layer", {"path": str(sample_raster)})
    assert result["layer_type"] == "raster"
    assert result["band_count"] == 1
    assert result["dimensions"]["width"] == 64
    assert result["dimensions"]["height"] == 64
    assert result["crs"]["authid"] == "EPSG:4326"
    assert result["recommended_cgcs2000"]["epsg"] == 4527


def test_sample_limit_is_capped(backend, sample_geojson):
    result = backend.execute(
        "inspect_layer", {"path": str(sample_geojson), "sample_limit": 100}
    )
    assert len(result["sample_rows"]) <= 5


def test_missing_layer_returns_clean_worker_error(backend):
    with pytest.raises(BackendError) as excinfo:
        backend.execute("inspect_layer", {"path": "Z:/definitely/missing.shp"})
    assert excinfo.value.code in {"LAYER_LOAD_ERROR", "WORKER_ERROR"}
    assert backend.execute("ping", {}) == {"pong": True}


def test_mcp_server_tools_against_real_qgis(
    qgis_installation, sample_geojson, sample_geopackage, sample_raster
):
    backend = HeadlessWorkerBackend(qgis_installation, timeout=300, startup_timeout=300)
    try:
        server = create_server(backend_factory=lambda: backend)
        tools = {t.name: t for t in server._tool_manager.list_tools()}
        assert {"check_qgis_environment", "inspect_layer"}.issubset(set(tools))
        assert len(tools) == 17

        env = tools["check_qgis_environment"].fn()
        assert env["ok"] is True
        assert env["qgis_version"]

        for path, expected_type in (
            (sample_geojson, "vector"),
            (sample_geopackage, "vector"),
            (sample_raster, "raster"),
        ):
            result = tools["inspect_layer"].fn(path=str(path))
            assert result["ok"] is True, result
            assert result["layer_type"] == expected_type

        missing = tools["inspect_layer"].fn(path="Z:/missing.shp")
        assert missing["ok"] is False
        assert missing["error"]["code"] == "LAYER_NOT_FOUND"
    finally:
        backend.close()
