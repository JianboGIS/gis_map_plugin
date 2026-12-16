"""0.8.2 semantic and registry gates. The fixture labels are independent of ranking."""

import json
from pathlib import Path
import pytest
from gismap_mcp.qgis_worker.field_semantics import Column, MAX_DISTINCT

FIXTURES = Path(__file__).parent / "fixtures"


def describe(name, values, numeric=True, full=True):
    col = Column(name, numeric)
    for v in values:
        col.add(v)
    result = col.finish(full)
    json.dumps(result, allow_nan=False)
    return result


def test_attribute_statistics():
    m = describe("area_m2", [None, float("nan"), -3, 2, 2, float("inf")])
    assert (m["count"], m["null_count"], m["invalid_count"]) == (4, 2, 1)
    assert (m["min"], m["max"], m["distinct"]) == (-3, 2, 2)
    assert m["unit"] == "平方米"
    m = describe("x", range(5000))
    assert m["distinct"] == MAX_DISTINCT and m["distinct_truncated"]
    assert describe("x", [])["min"] is None
    assert describe("x", ["1", "-2"], False)["numeric_text"]
    assert not describe("x", ["01", "002"], False)["numeric_text"]
    assert not describe("x", ["1", "abc"], False)["numeric_text"]


@pytest.fixture(scope="module")
def live():
    from gismap_mcp.qgis_env import detect_qgis
    from gismap_mcp.backends.headless import HeadlessWorkerBackend

    installation = detect_qgis()
    if not installation:
        pytest.skip("real QGIS required")
    b = HeadlessWorkerBackend(installation, timeout=180)
    yield b
    b.close()


@pytest.mark.integration
def test_search_corpus(live):
    queries = json.loads((FIXTURES / "082_intents.json").read_bytes())
    hits = dict(direct=0, recipe=0, unavailable=0)
    seen = set()
    for row in queries:
        result = live.execute("search_qgis_algorithms", dict(keyword=row["q"], limit=3))
        ids = [v["id"] for v in result["algorithms"]]
        seen.update(ids)
        kind = row["kind"]
        if kind == "direct":
            ok = bool(set(ids) & set(row["ids"]))
        else:
            ok = not ids and result.get("kind") == kind
        hits[kind] += int(ok)
        if not ok:
            print(row["q"], ids)
    print(hits)
    assert hits["direct"] >= 63 and hits["recipe"] >= 18 and hits["unavailable"] == 10
    for aid in seen:
        result = live.execute("search_qgis_algorithms", dict(algorithm_id=aid))
        assert result["algorithms"][0]["id"] == aid
    for provider in ["native", "gdal"]:
        result = live.execute(
            "search_qgis_algorithms", dict(keyword="坡度", provider=provider)
        )
        assert result["algorithms"][0]["id"] == provider + ":slope"
    assert (
        "零分母"
        in live.execute("search_qgis_algorithms", dict(keyword="NDVI"))["guidance"]
    )


@pytest.mark.integration
def test_profiles(live, tmp_path):
    path = tmp_path / "a.geojson"
    path.write_text(
        json.dumps(
            dict(
                type="FeatureCollection",
                features=[
                    dict(
                        type="Feature",
                        geometry=dict(type="Point", coordinates=[1, 1]),
                        properties=dict(val=int(i == 2048)),
                    )
                    for i in range(2049)
                ],
            )
        )
    )
    args = dict(path=str(path), sample_limit=0, include_invalid_geometry_count=False)
    sample = live.execute("inspect_layer", dict(args, profile="sample"))
    assert not sample["sample_rows"]
    p = sample["profile"]
    assert p["rows_read"] == 2048 and p["truncated"]
    assert p["fields"][0]["distinct"] == 1
    full = live.execute("inspect_layer", dict(args, profile="full"))["profile"]
    assert not full["truncated"] and full["fields"][0]["distinct"] == 2
    assert "profile" not in live.execute("inspect_layer", args)


def test_labelled_roles():
    rows = json.loads((FIXTURES / "082_fields.json").read_bytes())
    failures = []
    for row in rows:
        numeric = not any(isinstance(v, str) for v in row["values"])
        m = describe(row["name"], row["values"], numeric)
        if m["role"] != row["role"]:
            failures.append((row["name"], m["role"], row["role"]))
        if row["role"] in {"identifier", "empty", "constant", "numeric_text"}:
            assert not m["auto_numeric"]
    assert not failures, failures
    assert describe("JOIN_FID", [3, 1, 5])["role"] == "identifier"
    assert describe("growth", [-3, 5, 9])["recommendation"]["center"] == 0
    assert describe("gap", [4, 6, 8])["warnings"]
    assert describe("annual", [1, 2, 3])["warnings"]
    assert describe("annual", [1, 1], full=False)["role"] != "constant"


def test_zh_legend_edge_cases():
    from gismap_mcp.qgis_worker.styling_breaks import chinese_labels

    assert chinese_labels([73362191, 219000000]) == ["7,336 万 – 2.19 亿"]
    assert chinese_labels([-10000, 0, 10000]) == ["-1 万 – 0", "0 – 1 万"]
    assert chinese_labels([10000, 10001]) == ["10,000 – 10,001"]
    assert chinese_labels([0, 100], "%") == ["0% – 100%"]
    assert "万万" not in chinese_labels([10000, 20000], "万")[0]


@pytest.mark.parametrize("limit", [2048, 8192, 32768])
def test_response_budget(limit):
    from gismap_mcp.response_budget import bounded, size

    extra = "地" * 30000
    inspect = dict(
        ok=True, field_count=100, fields=[dict(name="收入", alias="元" * 400)] * 100
    )
    schema = dict(ok=True, algorithms=[dict(id="id", parameters=[extra])])
    layout = dict(
        ok=True,
        review_required=True,
        map_deliverables=[dict(project_path="x.qgz")],
        project_path="x.qgz",
        quality_path="quality.json",
        layout=dict(warnings=["verify"], irrelevant=extra),
    )
    for kind, raw in (("layout", layout), ("inspect", inspect), ("search", schema)):
        result = bounded(raw, limit, kind)
        assert size(result) <= limit and result["truncated"]
        if kind == "layout":
            assert result["warnings"] == ["verify"] and result["review_required"]
            assert result["map_deliverables"] == layout["map_deliverables"]
        if kind == "search":
            assert result["error"]["code"] == "RESPONSE_BUDGET_EXCEEDED"
    layout["warnings"] = [extra]
    result = bounded(layout, limit, "layout")
    assert size(result) <= limit and not result["ok"]
    assert (
        result["execution"] == "completed" and result["quality_path"] == "quality.json"
    )
    assert bounded(schema, limit, "search", exact=True)["ok"] is False


def test_reject_budget_before_backend():
    from gismap_mcp.server import create_server

    s = create_server(backend_factory=lambda: pytest.fail("backend should not start"))
    for name, params in [
        ("inspect_layer", {"path": "missing"}),
        ("create_map_layout", {"layers": [], "project_path": "missing"}),
        ("search_qgis_algorithms", {}),
    ]:
        for value in [2047, 32769, True]:
            r = s._tool_manager.get_tool(name).fn(**params, max_response_bytes=value)
            assert r["error"]["code"] == "INVALID_PARAMETER"


@pytest.fixture
def tiny_layer(tmp_path):
    path = tmp_path / "polys.geojson"

    def box(x, n):
        return [[x, 0], [x + n, 0], [x + n, n], [x, n], [x, 0]]

    path.write_text(
        json.dumps(
            dict(
                type="FeatureCollection",
                crs=dict(type="name", properties=dict(name="EPSG:3857")),
                features=[
                    dict(
                        type="Feature",
                        geometry=dict(type="Polygon", coordinates=[box(x, n)]),
                        properties=dict(adcode=300 + i, value=v, other=o),
                    )
                    for i, (x, n, v, o) in enumerate(
                        [
                            (0, 1000, 1, 1),
                            (1200, 1000, 2, 2),
                            (3000, 1, 3, 3),
                            (4000, 1, None, None),
                        ]
                    )
                ],
            )
        )
    )
    return str(path)


@pytest.mark.integration
def test_style_failures_and_small_polygons(live, tiny_layer, tmp_path):
    from gismap_mcp.backends.base import BackendError

    path = tmp_path / "invalid.qml"
    for style in [
        dict(renderer="single", strok_width=0.2),
        dict(renderer="graduted"),
        dict(renderer="heatmap"),
        dict(renderer="graduated", field="missing"),
        dict(renderer="graduated", field="value", mode="custom", breaks=[2, 1, 3]),
        dict(
            renderer="graduated",
            field="value",
            palette_kind="diverging",
            palette="viridis",
        ),
    ]:
        with pytest.raises(BackendError) as failure:
            live.execute(
                "style_layer",
                dict(input_path=tiny_layer, style=style, style_path=str(path)),
            )
        error = failure.value
        assert error.code != "BACKEND_ERROR"
        assert error.details["path"].startswith("style.")
        assert any(
            error.details.get(k) for k in ("suggestion", "supported", "available")
        )
        assert not path.exists()
    import hashlib

    source = Path(tiny_layer)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    style = dict(
        renderer="single", stroke_width=0, tiny_feature_mm=0.1, tiny_outline_mm=0.15
    )
    result = live.execute(
        "create_map_layout",
        dict(
            layers=[dict(path=tiny_layer, style=style)],
            project_path=str(tmp_path / "tiny.qgz"),
            preset="nature_single",
        ),
    )
    assert result["layout"]["maps"][0]["small_polygons"][0]["count"] == 2
    for dpi in (300, 600):
        live.execute(
            "export_map",
            dict(
                project_path=result["project_path"],
                output_dir=str(tmp_path / str(dpi)),
                formats=["pdf", "png"],
                dpi=dpi,
            ),
        )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


@pytest.mark.integration
def test_matrix_round_trip(live, tiny_layer, tmp_path):
    style = dict(
        renderer="bivariate",
        fields=["value", "other"],
        matrix_legend=True,
        x_cuts=[1, 2],
        y_cuts=[1, 2],
    )
    layers = [dict(path=tiny_layer, style=style)]
    result = live.execute(
        "create_map_layout",
        dict(
            layers=layers,
            project_path=str(tmp_path / "matrix.qgz"),
            preset="nature_single",
        ),
    )
    legend = result["layout"]["legend"]
    assert (
        legend["matrix"]["x_cuts"] == [1, 2]
        and result["layout"]["all_items_within_page"]
    )
    assert len(legend["matrix"]["colors"]) == 3
    qpt = Path(result["qpt_path"])
    assert qpt.read_bytes().count(b'id="matrix-') >= 9
    cloned = live.execute(
        "create_map_layout",
        dict(
            layers=layers,
            template_path=str(qpt),
            project_path=str(tmp_path / "clone.qgz"),
            layout_name="clone",
        ),
    )
    for m in (result, cloned):
        live.execute(
            "export_map",
            dict(
                project_path=m["project_path"],
                output_dir=str(tmp_path / m["layout_name"]),
                formats=["png"],
                dpi=150,
            ),
        )


@pytest.mark.parametrize(
    "skill,topic",
    [
        ("spatial-analysis", "gismap:analysis"),
        ("spatial-analysis", "fix_geometries"),
        ("cartography-layout", "matrix_legend"),
        ("cartography-layout", "consistency.json"),
        ("journal-nature-science", "89"),
        ("journal-nature-science", "CVD"),
        ("journal-elsevier-agu", "190 mm"),
        ("journal-elsevier-agu", "crameri_roma"),
        ("china-standards", "CHINA_MAP_COMPLIANCE"),
        ("china-standards", "analysis_report.md"),
        ("multimodal-critique", "coverage"),
        ("multimodal-critique", "collision"),
    ],
)
def test_skill_routes(skill, topic):
    import re

    plugin = Path(__file__).resolve().parents[1] / "plugin"
    name = "gis-" + skill
    assert name in (plugin / "rules/AGENTS.md").read_text(encoding="utf8")
    folder = plugin / "skills" / name
    body = (folder / "SKILL.md").read_text(encoding="utf8")
    assert topic in body
    for target in re.findall(r"\]\((references/[^)]+)\)", body):
        assert (folder / target).is_file()


def test_auto_map_recommendation_and_ambiguity():
    from gismap_mcp.qgis_worker.auto_map import vector_job
    from gismap_mcp.qgis_worker.layout import LayoutError

    hints = {
        k: describe(k, [1, 5, 10]) for k in ["adcode", "density", "total_pop", "gap"]
    }
    info = dict(
        numeric=list(hints),
        hints=hints,
        candidates=[k for k, v in hints.items() if v["auto_numeric"]],
    )
    opts = {}
    vector_job(info, "", None, opts, [])
    assert opts["field"] == "density"
    hints["other_density"] = describe("other_density", [10, 9, 2])
    info["candidates"].append("other_density")
    with pytest.raises(LayoutError) as exc:
        vector_job(info, "", None, {}, [])
    assert exc.value.code == "MAP_INPUT_REQUIRED"
    reasons = []
    vector_job(info, "", "choropleth", dict(field="gap"), reasons)
    assert any("误差" in s for s in reasons)


@pytest.mark.integration
def test_pam_guard(live, tmp_path):
    import subprocess
    from scripts.benchmark082 import snapshot

    q = live.installation
    script = """from osgeo import gdal,osr
import sys
s=osr.SpatialReference()
s.ImportFromEPSG(3857)
ds=gdal.GetDriverByName("GTiff").Create(sys.argv[1],50,50,1)
ds.SetProjection(s.ExportToWkt())
ds.SetGeoTransform((0,100,0,5000,0,-100))
ds.GetRasterBand(1).Fill(3)
ds=None"""
    if q.python_executable is None:
        pytest.skip("Requires GDAL Python interpreter")
    path = tmp_path / "input.tif"
    subprocess.run(
        [q.python_executable, "-c", script, str(path)], env=q.build_env(), check=True
    )
    before = snapshot(tmp_path)
    result = live.execute("inspect_layer", dict(path=str(path)))
    assert result["bands"][0]["statistics"]["minimum"] == 3
    assert snapshot(tmp_path) == before
