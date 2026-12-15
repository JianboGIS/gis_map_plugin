"""Real PyQGIS integration tests for bivariate 3x3 legends and precision cuts."""

from __future__ import annotations

import json
import math
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
from PIL import Image
from pypdf import PdfReader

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
def tools(qgis_installation):
    backend = HeadlessWorkerBackend(installation=qgis_installation, pool_size=1)
    server = create_server(backend_factory=lambda: backend)
    tool_map = {t.name: t.fn for t in server._tool_manager.list_tools()}
    try:
        yield tool_map
    finally:
        backend.close()


def _copy_demo_sources(dst_dir: Path) -> dict[str, Path]:
    demo_src = (
        Path(__file__).resolve().parents[1]
        / "output_demo"
        / "0.9.0"
        / "demo"
        / "sources"
    )
    if (
        (demo_src / "districts_multi.geojson").is_file()
        and (demo_src / "boundary.geojson").is_file()
    ):
        dst_dir.mkdir(parents=True, exist_ok=True)
        out = {}
        for name in ("districts_multi.geojson", "boundary.geojson"):
            target = dst_dir / name
            shutil.copy2(demo_src / name, target)
            out[name.removesuffix(".geojson")] = target
        return out
    # Synthetic fallback if demo sources are absent
    dst_dir.mkdir(parents=True, exist_ok=True)
    feats = []
    for row in range(3):
        for col in range(3):
            x0, y0 = 600000.0 + col * 3500.0, 3400000.0 + row * 3500.0
            feats.append(
                {
                    "type": "Feature",
                    "properties": {
                        "id": row * 3 + col + 1,
                        "pop_density": 400.0 + (col * 3 + row) * 380.0,
                        "gdp_growth_pct": -1.5 + (row * 3 + col) * 1.4,
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [x0, y0],
                                [x0 + 3500.0, y0],
                                [x0 + 3500.0, y0 + 3500.0],
                                [x0, y0 + 3500.0],
                                [x0, y0],
                            ]
                        ],
                    },
                }
            )
    districts = dst_dir / "districts_multi.geojson"
    districts.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32650"}},
                "features": feats,
            }
        ),
        encoding="utf-8",
    )
    boundary = dst_dir / "boundary.geojson"
    boundary.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32650"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Boundary"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [600000.0, 3400000.0],
                                    [610500.0, 3400000.0],
                                    [610500.0, 3410500.0],
                                    [600000.0, 3410500.0],
                                    [600000.0, 3400000.0],
                                ]
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return {"districts_multi": districts, "boundary": boundary}


def _extract_legend_labels(qpt_path: Path) -> list[dict[str, object]]:
    tree = ElementTree.parse(qpt_path)
    items = []
    for item in tree.findall(".//LayoutItem"):
        item_id = item.get("id", "")
        if not item_id.startswith("bivariate_") or item.get("labelText") is None:
            continue
        pos = item.get("positionOnPage", "0,0,mm").split(",")
        size = item.get("size", "0,0,mm").split(",")
        items.append(
            {
                "id": item_id,
                "text": item.get("labelText", ""),
                "x_mm": float(pos[0]),
                "y_mm": float(pos[1]),
                "w_mm": float(size[0]),
                "h_mm": float(size[1]),
            }
        )
    return items


@pytest.mark.integration
def test_real_qgis_bivariate_3x3_legend_and_qgz_reopen(
    tools, tmp_path: Path
) -> None:
    sources = _copy_demo_sources(tmp_path / "sources")
    qgz_path = tmp_path / "polygon_bivariate.qgz"
    res = tools["create_map_layout"](
        layers=[
            str(sources["districts_multi"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(qgz_path),
        title="合成多字段面双变量：人口密度 × GDP增长率",
        recipe={"name": "auto", "request": "双变量协同"},
        lang="zh",
        quality_loop={
            "mode": "standard",
            "dpi": 150,
            "compact": False,
            "reuse": False,
        },
    )
    assert res["ok"], res
    assert res["match"]["style"]["renderer"] == "bivariate"
    legend = res["layout"]["legend"]
    assert legend["visible"] is True
    biv = legend["bivariate_legend"]
    assert biv["axis_pt"] >= 6.0
    assert len(set(biv["x_labels"])) == 3
    assert len(set(biv["y_labels"])) == 3

    review = res["export"]["layout_review"]
    assert review["collision_count"] == 0, review["collisions"]
    assert review["overflow"] == []
    assert res["export"]["review_required"] is False

    exports = {e["format"]: Path(e["path"]) for e in res["export"]["exports"]}
    assert {"png", "pdf"} <= exports.keys()
    with Image.open(exports["png"]) as img:
        assert img.width >= 900 and img.height >= 500
    reader = PdfReader(str(exports["pdf"]))
    raw_pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    pdf_text = " ".join(raw_pdf_text.split())
    assert biv["x_field"] in pdf_text
    assert biv["y_field"] in pdf_text
    for tok in (*biv["x_labels"], *biv["y_labels"]):
        assert tok in pdf_text

    # Verify QPT preserves all 3x3 matrix labels inside page & non-collapsed cuts
    labels = _extract_legend_labels(Path(res["qpt_path"]))
    texts = [str(lbl["text"]) for lbl in labels]
    assert any(biv["x_field"] in t for t in texts)
    assert any(biv["y_field"] in t for t in texts)
    for tok in (*biv["x_labels"], *biv["y_labels"]):
        assert tok in texts
    page_w, page_h = (float(v) for v in review["page_mm"])
    for lbl in labels:
        assert float(lbl["x_mm"]) >= -0.05
        assert float(lbl["y_mm"]) >= -0.05
        assert float(lbl["x_mm"]) + float(lbl["w_mm"]) <= page_w + 0.05
        assert float(lbl["y_mm"]) + float(lbl["h_mm"]) <= page_h + 0.05

    # Verify QGZ preserves real 9-rule renderer, cuts & customProperty metadata
    with zipfile.ZipFile(qgz_path) as zf:
        qgs_names = [n for n in zf.namelist() if n.endswith(".qgs")]
        assert qgs_names
        qgs_xml = ElementTree.fromstring(zf.read(qgs_names[0]))
    qgs_str = ElementTree.tostring(qgs_xml, encoding="unicode")
    assert "gismap/bivariate_spec" in qgs_str
    assert len(qgs_xml.findall(".//renderer-v2[@type='RuleRenderer']/rules/rule")) == 9

    # Verify reopenability via export_map(project_path=...)
    re_res = tools["export_map"](
        project_path=str(qgz_path),
        layout_name=res["layout_name"],
        formats=["png", "pdf"],
        output_dir=str(tmp_path / "reexport"),
        filename="reopened",
        dpi=120,
    )
    assert re_res["ok"], re_res
    re_files = {e["format"]: Path(e["path"]) for e in re_res["exports"]}
    assert re_files["png"].is_file() and re_files["png"].stat().st_size > 10_000
    assert re_files["pdf"].is_file() and re_files["pdf"].stat().st_size > 10_000
    re_reader = PdfReader(str(re_files["pdf"]))
    re_pdf_text = " ".join(
        " ".join(page.extract_text() or "" for page in re_reader.pages).split()
    )
    assert biv["x_field"] in re_pdf_text
    assert all(tok in re_pdf_text for tok in biv["x_labels"])


@pytest.mark.integration
def test_real_qgis_bivariate_nearby_cuts_and_comma_fields(
    tools, tmp_path: Path
) -> None:
    feats = []
    vals_x = [999995, 1000000, 1000000.5, 1000001, 1000005]
    vals_y = [10, 20, 30, 40, 50]
    for i in range(9):
        x0 = 600000.0 + (i % 3) * 3000.0
        y0 = 3400000.0 + (i // 3) * 3000.0
        feats.append(
            {
                "type": "Feature",
                "properties": {
                    "pop, density": float(vals_x[i % len(vals_x)]),
                    "gdp, rate": float(vals_y[i % len(vals_y)]),
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [x0, y0],
                            [x0 + 3000.0, y0],
                            [x0 + 3000.0, y0 + 3000.0],
                            [x0, y0 + 3000.0],
                            [x0, y0],
                        ]
                    ],
                },
            }
        )
    src = tmp_path / "comma_nearby.geojson"
    src.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32650"}},
                "features": feats,
            }
        ),
        encoding="utf-8",
    )
    qgz_path = tmp_path / "comma_nearby.qgz"
    res = tools["create_map_layout"](
        layers=[
            {
                "path": str(src),
                "style": {
                    "renderer": "bivariate",
                    "fields": ["pop, density", "gdp, rate"],
                    "x_cuts": [1_000_000.0, 1_000_001.0],
                    "y_cuts": [20.0, 40.0],
                },
            }
        ],
        project_path=str(qgz_path),
        title="Comma Field & Close Cuts Bivariate",
        preset="elsevier_single",
        quality_loop={"mode": "standard", "dpi": 150, "compact": False, "reuse": False},
    )
    assert res["ok"], res
    biv = res["layout"]["legend"]["bivariate_legend"]
    assert biv["x_field"] == "pop, density"
    assert biv["y_field"] == "gdp, rate"
    assert biv["x_labels"] == ["≤ 1000000", "1000000–1000001", "> 1000001"]
    assert biv["y_labels"] == ["≤ 20", "20–40", "> 40"]
    assert res["export"]["layout_review"]["collision_count"] == 0
    assert res["export"]["layout_review"]["overflow"] == []

    exports = {e["format"]: Path(e["path"]) for e in res["export"]["exports"]}
    pdf_reader = PdfReader(str(exports["pdf"]))
    pdf_norm = " ".join(
        " ".join(page.extract_text() or "" for page in pdf_reader.pages).split()
    )
    assert "pop, density" in pdf_norm
    assert "gdp, rate" in pdf_norm
    assert "1000000" in pdf_norm and "1000001" in pdf_norm

    qml_path = tmp_path / "comma_nearby.qml"
    qml_res = tools["style_layer"](
        input_path=str(src),
        style={
            "renderer": "bivariate",
            "fields": ["pop, density", "gdp, rate"],
            "x_cuts": [1_000_000.0, 1_000_001.0],
            "y_cuts": [20.0, 40.0],
        },
        style_path=str(qml_path),
    )
    assert qml_res["ok"], qml_res
    qml_xml = ElementTree.parse(qml_path).getroot()
    rules = qml_xml.findall(".//rules/rule")
    assert len(rules) == 9
    assert math.isclose(qml_res["style"]["x_cuts"][0], 1_000_000.0)
    assert math.isclose(qml_res["style"]["x_cuts"][1], 1_000_001.0)
    labels_xml = [r.get("label", "") for r in rules]
    assert all("1e+06" not in lbl for lbl in labels_xml)


@pytest.mark.integration
def test_real_qgis_graduated_legend_intact(tools, tmp_path: Path) -> None:
    sources = _copy_demo_sources(tmp_path / "sources")
    grad_res = tools["create_map_layout"](
        layers=[
            {
                "path": str(sources["districts_multi"]),
                "style": {
                    "renderer": "graduated",
                    "field": "pop_density",
                    "classes": 5,
                },
            },
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(tmp_path / "graduated.qgz"),
        title="Graduated Legend Regression",
        quality_loop={"mode": "standard", "dpi": 150, "compact": False, "reuse": False},
    )
    assert grad_res["ok"], grad_res
    assert "bivariate_legend" not in grad_res["layout"]["legend"]
    assert grad_res["export"]["layout_review"]["collision_count"] == 0
