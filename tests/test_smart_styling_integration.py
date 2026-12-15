"""Real PyQGIS integration tests for smart styling, Chinese legends,
and tiny polygon strokes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from gismap_mcp.backends.base import BackendError
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server


@pytest.fixture(scope="module")
def qgis_installation():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def backend(qgis_installation):
    worker = HeadlessWorkerBackend(installation=qgis_installation, pool_size=1)
    try:
        yield worker
    finally:
        worker.close()


def _write_polygons_geojson(
    path: Path, features: list[dict], *, epsg: int = 3857
) -> Path:
    payload = {
        "type": "FeatureCollection",
        "crs": {
            "type": "name",
            "properties": {"name": f"urn:ogc:def:crs:EPSG::{epsg}"},
        },
        "features": features,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _write_float_geotiff(
    qgis_installation, path: Path, low: float, high: float
) -> Path:
    code = (
        "from osgeo import gdal, osr\n"
        "import struct\n"
        f"ds = gdal.GetDriverByName('GTiff').Create(\n"
        f"    {str(path)!r}, 64, 64, 1, gdal.GDT_Float32\n"
        ")\n"
        "ds.SetGeoTransform((500000.0, 1000.0, 0.0, 3400000.0, 0.0, -1000.0))\n"
        "srs = osr.SpatialReference()\n"
        "srs.ImportFromEPSG(3857)\n"
        "ds.SetProjection(srs.ExportToWkt())\n"
        f"lo, hi = {float(low)!r}, {float(high)!r}\n"
        "vals = [lo + (hi - lo) * x / 63.0 for _ in range(64) for x in range(64)]\n"
        "packed = struct.pack('f' * len(vals), *vals)\n"
        "ds.GetRasterBand(1).WriteRaster(0, 0, 64, 64, packed)\n"
        "ds = None\n"
    )
    env = qgis_installation.build_env()
    proc = subprocess.run(
        [str(qgis_installation.python_executable), "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return path


def _rect_coords(x0: float, y0: float, x1: float, y1: float) -> list[list[list[float]]]:
    return [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]


@pytest.mark.integration
def test_worker_validation_field_typo_and_geometry_mismatch(backend, tmp_path):
    pts = tmp_path / "pts.geojson"
    pts.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Changsha", "pop": 10040000},
                        "geometry": {"type": "Point", "coordinates": [112.98, 28.19]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(BackendError) as exc_field:
        backend.execute(
            "style_layer",
            {
                "input_path": str(pts),
                "style": {"renderer": "graduated", "field": "poop"},
            },
        )
    assert exc_field.value.code == "UNKNOWN_FIELD"
    assert "pop" in exc_field.value.details.get("suggestions", [])

    with pytest.raises(BackendError) as exc_str:
        backend.execute(
            "style_layer",
            {
                "input_path": str(pts),
                "style": {"renderer": "graduated", "field": "name"},
            },
        )
    assert exc_str.value.code == "EMPTY_CLASSIFICATION"
    assert "pop" in exc_str.value.details.get("numeric_fields", [])

    with pytest.raises(BackendError) as exc_geom:
        backend.execute(
            "style_layer",
            {
                "input_path": str(pts),
                "style": {"renderer": "single", "tiny_polygon_stroke": True},
            },
        )
    assert exc_geom.value.code == "GEOMETRY_MISMATCH"
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_diverging_and_ratio_raster_centering_and_chinese_legend_export(
    qgis_installation, backend, tmp_path
):
    tif = _write_float_geotiff(
        qgis_installation, tmp_path / "anomaly.tif", -25000.0, 80000.0
    )
    qml = tmp_path / "anomaly.qml"
    styled = backend.execute(
        "style_layer",
        {
            "input_path": str(tif),
            "style": {
                "renderer": "singleband_pseudocolor",
                "semantics": "diverging",
                "center": 0,
                "palette": "crameri_vik",
                "classes": 6,
                "number_format": "zh",
                "colorbar": "vertical",
            },
            "style_path": str(qml),
        },
    )
    assert styled["style"]["semantics"] == "diverging"
    assert styled["style"]["center"] == 0.0
    assert styled["style"]["number_format"] == "zh"

    tree = ElementTree.parse(qml)
    items = tree.findall(".//colorrampshader/item")
    vals = [float(item.get("value")) for item in items]
    labels = [item.get("label") for item in items]
    assert any(abs(v - 0.0) < 1e-6 for v in vals)
    assert vals[0] == pytest.approx(-25000.0)
    assert vals[-1] == pytest.approx(80000.0)
    # Zero gets the neutral midpoint color of crameri_vik (#F7F5F4)
    zero_item = min(items, key=lambda it: abs(float(it.get("value"))))
    assert zero_item.get("color").upper() == "#F7F5F4"
    assert labels[0] == "-2.5万"
    assert labels[-1] == "8万"
    assert "0" in labels

    # Full layout + PNG/PDF export
    qgz = tmp_path / "anomaly_layout.qgz"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(tif),
                    "name": "温度距平",
                    "style": {
                        "renderer": "singleband_pseudocolor",
                        "semantics": "diverging",
                        "center": 0,
                        "palette": "crameri_vik",
                        "classes": 6,
                        "number_format": "zh",
                    },
                }
            ],
            "project_path": str(qgz),
            "preset": "cn_journal_double",
            "title": "发散色带与中文万/亿图例集成测试",
            "legend_title": "图例",
        },
    )
    assert created["layout"]["all_items_within_page"] is True
    exported = backend.execute(
        "export_map",
        {"project_path": str(qgz), "formats": ["png", "pdf"], "dpi": 150},
    )
    assert exported["ok"] is True
    assert exported["layout_ok"] is True
    assert len(exported["exports"]) == 2
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_chinese_graduated_legend_preserves_breaks_and_avoids_duplicates(
    backend, tmp_path
):
    polys = _write_polygons_geojson(
        tmp_path / "close_wan.geojson",
        [
            {
                "type": "Feature",
                "properties": {"id": i, "gdp": val},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _rect_coords(i * 10000, 0, i * 10000 + 8000, 8000),
                },
            }
            for i, val in enumerate([10_000.0, 10_040.0, 10_080.0, 12_000.0])
        ],
    )
    qml = tmp_path / "close_wan.qml"
    res = backend.execute(
        "style_layer",
        {
            "input_path": str(polys),
            "style": {
                "renderer": "graduated",
                "field": "gdp",
                "mode": "custom",
                "breaks": [10_000.0, 10_040.0, 10_080.0, 12_000.0],
                "palette": "crameri_batlow",
                "number_format": "zh",
            },
            "style_path": str(qml),
        },
    )
    # Exact numeric breaks stay untouched while labels use unified 万 precision.
    assert res["style"]["breaks"] == [10000.0, 10040.0, 10080.0, 12000.0]
    assert res["style"]["labels"] == [
        "1万 - 1.004万",
        "1.004万 - 1.008万",
        "1.008万 - 1.2万",
    ]
    assert len(set(res["style"]["labels"])) == 3

    # Verify native QML ranges also store the exact breaks and formatted labels
    tree = ElementTree.parse(qml)
    ranges = tree.findall(".//renderer-v2/ranges/range")
    assert [(float(r.get("lower")), float(r.get("upper"))) for r in ranges] == [
        (10000.0, 10040.0),
        (10040.0, 10080.0),
        (10080.0, 12000.0),
    ]
    assert [r.get("label") for r in ranges] == res["style"]["labels"]
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_tiny_polygon_stroke_enhances_only_tiny_polygons_without_modifying_input(
    backend, tmp_path
):
    from PIL import Image

    # Mixed polygon layer in EPSG:3857 with explicit padded panel_extents so neither
    # the tiny feature (interior upper-left) nor the large feature touches frame edges:
    # - feature 0: tiny 80 m x 80 m patch (~0.13 mm at ~1:606,000)
    # - feature 1: large 24 km x 24 km patch (~39.6 mm)
    padded_extent = [495_000.0, 3_292_000.0, 595_000.0, 3_342_000.0]
    src = _write_polygons_geojson(
        tmp_path / "mixed_polys.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": "微斑块", "val": 10},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _rect_coords(525_000, 3_322_000, 525_080, 3_322_080),
                },
            },
            {
                "type": "Feature",
                "properties": {"name": "大斑块", "val": 100},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _rect_coords(552_000, 3_305_000, 576_000, 3_329_000),
                },
            },
        ],
    )
    raw_before = src.read_bytes()

    def _run_case(
        name: str, extra_style: dict, *, set_base_stroke: bool = True
    ) -> tuple[Path, Path]:
        base = {"renderer": "single", "color": "#a6dba0"}
        if set_base_stroke:
            base["stroke_color"] = "#1b7837"
            base["stroke_width"] = 0.2
        style_spec = {**base, **extra_style}
        qml = tmp_path / f"{name}.qml"
        styled = backend.execute(
            "style_layer",
            {
                "input_path": str(src),
                "style": style_spec,
                "style_path": str(qml),
            },
        )
        assert styled["qml_path"]
        qgz = tmp_path / f"{name}.qgz"
        backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {
                        "path": str(src),
                        "name": "生境斑块",
                        "style": style_spec,
                    }
                ],
                "project_path": str(qgz),
                "preset": "cn_journal_double",
                "panel_extents": [padded_extent],
                "title": f"极小面尺度描边测试 - {name}",
            },
        )
        exp = backend.execute(
            "export_map",
            {
                "project_path": str(qgz),
                "formats": ["png", "pdf"],
                "dpi": 150,
                "filename": name,
            },
        )
        assert exp["ok"] is True and exp["layout_ok"] is True
        png = Path(
            next(item["path"] for item in exp["exports"] if item["format"] == "png")
        )
        return qml, png

    _, png_plain = _run_case("plain", {})
    tiny_spec = {
        "tiny_polygon_stroke": {
            "min_size_mm": 1.0,
            "stroke_width_mm": 1.4,
            "stroke_color": "#b2182b",
        }
    }
    qml_tiny, png_tiny = _run_case("tiny", tiny_spec)
    qml_default_base, png_default_base = _run_case(
        "tiny_default_base", tiny_spec, set_base_stroke=False
    )

    # Original input file and geometries remain byte-for-byte untouched
    assert src.read_bytes() == raw_before

    # QML contains native data-defined @map_scale expression in physical mm
    qml_text = qml_tiny.read_text(encoding="utf-8")
    assert "@map_scale" in qml_text
    assert (
        "MM" in qml_text
        or "RenderMillimeters" in qml_text
        or "outline_width_unit" in qml_text
    )
    # Without user stroke_color/stroke_width, normal polygons keep default #333333 / 0.2
    qml_default_text = qml_default_base.read_text(encoding="utf-8")
    assert "#333333" in qml_default_text
    assert ", 0.2)" in qml_default_text

    # Compare PNG pixels: interior tiny polygon (upper-left) vs large polygon (right).
    img_plain = Image.open(png_plain).convert("RGB")
    img_tiny = Image.open(png_tiny).convert("RGB")
    img_def = Image.open(png_default_base).convert("RGB")
    w, h = img_tiny.size

    def _is_red(px: tuple[int, int, int]) -> bool:
        return px[0] > 140 and px[1] < 80 and px[2] < 80

    left_red_tiny = sum(
        1
        for x in range(int(w * 0.20), int(w * 0.42))
        for y in range(int(h * 0.25), int(h * 0.56))
        if _is_red(img_tiny.getpixel((x, y)))
    )
    left_red_plain = sum(
        1
        for x in range(int(w * 0.20), int(w * 0.42))
        for y in range(int(h * 0.25), int(h * 0.56))
        if _is_red(img_plain.getpixel((x, y)))
    )
    right_red_tiny = sum(
        1
        for x in range(int(w * 0.55), int(w * 0.88))
        for y in range(int(h * 0.22), int(h * 0.78))
        if _is_red(img_tiny.getpixel((x, y)))
    )
    right_red_def = sum(
        1
        for x in range(int(w * 0.55), int(w * 0.88))
        for y in range(int(h * 0.22), int(h * 0.78))
        if _is_red(img_def.getpixel((x, y)))
    )
    assert left_red_tiny > left_red_plain + 15
    assert right_red_tiny == 0
    assert right_red_def == 0
    # Default-base normal polygon edge keeps standard dark #333333 stroke pixels
    def_dark_edge = sum(
        1
        for x in range(int(w * 0.55), int(w * 0.88))
        for y in range(int(h * 0.22), int(h * 0.78))
        if all(40 <= c <= 70 for c in img_def.getpixel((x, y)))
    )
    assert def_dark_edge > 50
    # Legend swatch in bottom-left must NOT inherit tiny-polygon red stroke
    legend_red = sum(
        1
        for x in range(int(w * 0.12), int(w * 0.35))
        for y in range(int(h * 0.58), int(h * 0.85))
        if _is_red(img_tiny.getpixel((x, y)))
    )
    assert legend_red == 0
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_chinese_graduated_yi_layout_export_and_continuous_colorbar_legend(
    qgis_installation, backend, tmp_path
):
    # Vector graduated layer spanning tens of millions to hundreds of millions (亿)
    polys = _write_polygons_geojson(
        tmp_path / "gdp_yi.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": f"区{i}", "gdp": val},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _rect_coords(
                        500_000 + i * 12000, 3_300_000, 510_000 + i * 12000, 3_310_000
                    ),
                },
            }
            for i, val in enumerate(
                [50_000_000.0, 120_000_000.0, 260_000_000.0, 400_000_000.0]
            )
        ],
    )
    # Continuous raster without explicit colorbar triggers _apply_zh_colorbar_labels.
    tif = _write_float_geotiff(
        qgis_installation, tmp_path / "flux_wan.tif", 0.0, 65000.0
    )
    qgz = tmp_path / "zh_legend_combo.qgz"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(polys),
                    "name": "经济总量",
                    "style": {
                        "renderer": "graduated",
                        "field": "gdp",
                        "mode": "custom",
                        "breaks": [
                            50_000_000.0,
                            120_000_000.0,
                            260_000_000.0,
                            400_000_000.0,
                        ],
                        "palette": "brewer_ylorrd",
                        "number_format": "zh",
                    },
                },
                {
                    "path": str(tif),
                    "name": "碳通量",
                    "style": {
                        "renderer": "singleband_pseudocolor",
                        "palette": "crameri_batlow",
                        "classes": 5,
                        "number_format": "zh",
                    },
                },
            ],
            "project_path": str(qgz),
            "preset": "cn_journal_double",
            "title": "中文亿与万统一量级图例验证",
        },
    )
    grad_style = created["layers"][0]["style"]
    assert grad_style["breaks"] == [
        50_000_000.0,
        120_000_000.0,
        260_000_000.0,
        400_000_000.0,
    ]
    assert grad_style["labels"] == ["0.5亿 - 1.2亿", "1.2亿 - 2.6亿", "2.6亿 - 4亿"]
    exported = backend.execute(
        "export_map",
        {
            "project_path": str(qgz),
            "formats": ["png", "pdf"],
            "dpi": 150,
            "filename": "zh_combo",
        },
    )
    assert exported["ok"] is True and exported["layout_ok"] is True
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_mcp_server_end_to_end_rejects_bad_layout_style_with_real_worker(
    backend, tmp_path
):
    server = create_server(backend_factory=lambda: backend)
    src = _write_polygons_geojson(
        tmp_path / "poly.geojson",
        [
            {
                "type": "Feature",
                "properties": {"val": 10000},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _rect_coords(0, 0, 1000, 1000),
                },
            }
        ],
    )
    tool = server._tool_manager._tools["create_map_layout"]
    bad = tool.fn(
        layers=[
            {
                "path": str(src),
                "style": {
                    "renderer": "graduated",
                    "field": "val",
                    "semantics": "diverging",
                    "palette": "crameri_batlow",
                },
            }
        ],
        project_path=str(tmp_path / "bad.qgz"),
    )
    assert bad["ok"] is False
    assert bad["error"]["code"] == "PALETTE_SEMANTIC_CONFLICT"
    assert backend.stray_stdout() == []
