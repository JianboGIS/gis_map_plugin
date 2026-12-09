from __future__ import annotations

from pathlib import Path

import pytest

from gismap_mcp.qgis_worker.loader import (
    LayerLoadError,
    build_uri,
    classify_extension,
    detect_legacy_shp_encoding,
    normalize_encoding,
    read_cpg,
    shapefile_encoding,
)


def test_classify_extensions():
    assert classify_extension(Path("a.SHP")) == "vector"
    assert classify_extension(Path("a.gpkg")) == "vector"
    assert classify_extension(Path("a.geojson")) == "vector"
    assert classify_extension(Path("a.kml")) == "vector"
    assert classify_extension(Path("a.csv")) == "vector"
    assert classify_extension(Path("a.tif")) == "raster"
    assert classify_extension(Path("a.TIFF")) == "raster"
    with pytest.raises(LayerLoadError):
        classify_extension(Path("a.docx"))


def test_normalize_encoding_aliases():
    assert normalize_encoding("UTF-8") == "UTF-8"
    assert normalize_encoding("utf8") == "UTF-8"
    assert normalize_encoding("65001") == "UTF-8"
    assert normalize_encoding("936") == "GB18030"
    assert normalize_encoding("GBK") == "GB18030"
    assert normalize_encoding("cp936") == "GB18030"
    assert normalize_encoding("not-a-codec") is None
    assert normalize_encoding(None) is None


def test_cpg_and_shapefile_encoding(tmp_path):
    shp = tmp_path / "data.shp"
    shp.write_bytes(b"")
    (tmp_path / "data.dbf").write_bytes(b"")
    assert read_cpg(shp) is None
    (tmp_path / "data.cpg").write_text("UTF-8", encoding="ascii")
    assert read_cpg(shp) == "UTF-8"
    assert shapefile_encoding(shp) == "UTF-8"


def _dbf_with_payload(payload: bytes) -> bytes:
    import struct

    header = bytearray()
    header += struct.pack("<B", 3)
    header += struct.pack("<3B", 26, 12, 7)
    header += struct.pack("<I", 1)
    header += struct.pack("<H", 65)
    header += struct.pack("<H", 1 + len(payload))
    header += b"\x00" * 20
    field = bytearray()
    field += b"name".ljust(11, b"\x00")
    field += b"C"
    field += b"\x00" * 4
    field += struct.pack("<B", len(payload))
    field += struct.pack("<B", 0)
    field += b"\x00" * 14
    header += field
    header += b"\x0d"
    return bytes(header) + b" " + payload + b"\x1a"


def test_legacy_gb18030_detection(tmp_path):
    shp = tmp_path / "legacy.shp"
    shp.write_bytes(b"")
    (tmp_path / "legacy.dbf").write_bytes(_dbf_with_payload("北京市".encode("gb18030")))
    assert detect_legacy_shp_encoding(shp) == "GB18030"
    assert shapefile_encoding(shp) == "GB18030"


def test_legacy_utf8_detection(tmp_path):
    shp = tmp_path / "utf8.shp"
    shp.write_bytes(b"")
    (tmp_path / "utf8.dbf").write_bytes(_dbf_with_payload("北京市".encode("utf-8")))
    assert detect_legacy_shp_encoding(shp) == "UTF-8"


def test_build_uri():
    assert build_uri(Path("C:/data/a.geojson")) == "C:\\data\\a.geojson" or build_uri(
        Path("C:/data/a.geojson")
    ).endswith("a.geojson")
    assert "|encoding=GB18030" in build_uri(Path("a.shp"), "GB18030")
