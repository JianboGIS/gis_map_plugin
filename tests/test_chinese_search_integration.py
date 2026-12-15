"""Real QGIS integration acceptance tests for Chinese algorithm search."""

from __future__ import annotations

import os

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, QGISInstallation, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration

# Each entry: (query, expected_mode, expected_top3_ids, required_optional_providers)
# Core native/gdal/qgis/gismap items have empty required_optional_providers;
# optional provider items (e.g. pdal) are evaluated in Top@3 when installed and
# asserted as missing_provider when absent.
TOP3_BENCHMARK: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = [
    ("坡度", "direct", ("native:slope", "gdal:slope"), ()),
    ("计算DEM的坡度", "direct", ("native:slope", "gdal:slope"), ()),
    ("坡向", "direct", ("native:aspect", "gdal:aspect"), ()),
    ("山体阴影", "direct", ("native:hillshade", "gdal:hillshade"), ()),
    ("填洼", "direct", ("native:fillsinkswangliu",), ()),
    ("DEM填洼处理", "direct", ("native:fillsinkswangliu",), ()),
    ("等高线", "direct", ("gdal:contour", "gdal:contour_polygon"), ()),
    (
        "地形起伏度",
        "direct",
        ("gdal:triterrainruggednessindex", "native:ruggednessindex"),
        (),
    ),
    ("通视分析", "direct", ("gdal:viewshed",), ()),
    ("地形剖面图", "direct", ("native:generateelevationprofileimage",), ()),
    ("分层设色", "direct", ("qgis:relief", "gdal:colorrelief"), ()),
    ("栅格计算", "direct", ("native:rastercalc", "gdal:rastercalculator"), ()),
    ("重分类", "direct", ("native:reclassifybytable", "native:reclassifybylayer"), ()),
    ("栅格重投影", "direct", ("gdal:warpreproject",), ()),
    (
        "栅格裁剪",
        "direct",
        ("gdal:cliprasterbymasklayer", "gdal:cliprasterbyextent"),
        (),
    ),
    ("影像镶嵌", "direct", ("gdal:merge", "gdal:buildvirtualraster"), ()),
    ("缺失值填充", "direct", ("native:fillnodata", "gdal:fillnodata"), ()),
    ("栅格转矢量", "direct", ("gdal:polygonize", "native:pixelstopolygons"), ()),
    ("矢量转栅格", "direct", ("gdal:rasterize", "native:rasterize"), ()),
    ("栅格采样", "direct", ("native:rastersampling",), ()),
    ("碎斑去除", "direct", ("gdal:sieve",), ()),
    ("栅格归一化", "direct", ("native:rescaleraster",), ()),
    ("分区统计", "direct", ("native:zonalstatisticsfb", "native:zonalstatistics"), ()),
    ("分区直方图", "direct", ("native:zonalhistogram",), ()),
    ("核密度", "direct", ("qgis:heatmapkerneldensityestimation",), ()),
    ("热力图", "direct", ("qgis:heatmapkerneldensityestimation",), ()),
    ("空间插值", "direct", ("qgis:idwinterpolation", "qgis:tininterpolation"), ()),
    ("IDW插值", "direct", ("qgis:idwinterpolation", "gdal:gridinversedistance"), ()),
    ("空间聚类", "direct", ("native:dbscanclustering", "native:kmeansclustering"), ()),
    (
        "最近邻分析",
        "direct",
        ("native:joinbynearest", "native:nearestneighbouranalysis"),
        (),
    ),
    ("距离矩阵", "direct", ("qgis:distancematrix",), ()),
    ("重叠分析", "direct", ("native:calculatevectoroverlaps",), ()),
    ("缓冲区", "direct", ("native:buffer", "gdal:buffervectors"), ()),
    ("多环缓冲区", "direct", ("native:multiringconstantbuffer",), ()),
    ("矢量裁剪", "direct", ("native:clip", "gdal:clipvectorbypolygon"), ()),
    ("矢量相交", "direct", ("native:intersection",), ()),
    ("矢量擦除", "direct", ("native:difference",), ()),
    ("按属性融合", "direct", ("native:dissolve", "gdal:dissolve"), ()),
    ("空间连接", "direct", ("native:joinattributesbylocation",), ()),
    ("属性连接", "direct", ("native:joinattributestable",), ()),
    ("按位置提取", "direct", ("native:extractbylocation",), ()),
    (
        "按属性提取",
        "direct",
        ("native:extractbyattribute", "native:extractbyexpression"),
        (),
    ),
    ("字段计算器", "direct", ("native:fieldcalculator",), ()),
    ("重投影", "direct", ("native:reprojectlayer", "gdal:warpreproject"), ()),
    ("修复几何", "direct", ("native:fixgeometries",), ()),
    ("几何简化", "direct", ("native:simplifygeometries",), ()),
    ("质心", "direct", ("native:centroids",), ()),
    ("泰森多边形", "direct", ("native:voronoipolygons",), ()),
    ("凸包", "direct", ("native:convexhull",), ()),
    ("多部件转单部件", "direct", ("native:multiparttosingleparts",), ()),
    ("渔网", "direct", ("native:creategrid",), ()),
    ("表格转点", "direct", ("native:createpointslayerfromtable",), ()),
    (
        "最短路径",
        "direct",
        ("native:shortestpathpointtopoint", "native:shortestpathpointtolayer"),
        (),
    ),
    (
        "等时圈",
        "direct",
        ("native:serviceareafrompoint", "native:serviceareafromlayer"),
        (),
    ),
    (
        "点云转DEM",
        "direct",
        ("pdal:exportraster", "pdal:exportrastertin"),
        ("pdal",),
    ),
    ("并行工作流", "direct", ("gismap:workflow",), ()),
    ("批处理", "direct", ("gismap:batch",), ()),
    ("智能空间分析", "direct", ("gismap:analysis",), ()),
    (
        "NDVI",
        "workflow",
        ("native:rastercalc", "gdal:rastercalculator", "qgis:rastercalculator"),
        (),
    ),
    (
        "计算NDVI植被指数",
        "workflow",
        ("native:rastercalc", "gdal:rastercalculator", "qgis:rastercalculator"),
        (),
    ),
    (
        "土地利用转移矩阵",
        "workflow",
        (
            "native:rastercalc",
            "native:rasterlayeruniquevaluesreport",
            "native:zonalhistogram",
        ),
        (),
    ),
    (
        "转移矩阵",
        "workflow",
        (
            "native:rastercalc",
            "native:rasterlayeruniquevaluesreport",
            "native:zonalhistogram",
        ),
        (),
    ),
    ("缓冲并裁剪", "workflow", ("gismap:analysis", "gismap:workflow"), ()),
]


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
def qgis_backend(qgis_installation):
    worker = HeadlessWorkerBackend(
        qgis_installation, timeout=180, startup_timeout=180, pool_size=1
    )
    try:
        yield worker
    finally:
        worker.close()


@pytest.fixture(scope="module")
def mcp_search_tool(qgis_backend):
    server = create_server(backend_factory=lambda: qgis_backend)
    tools = {t.name: t for t in server._tool_manager.list_tools()}
    return tools["search_qgis_algorithms"].fn


def test_real_qgis_chinese_benchmark_top3_accuracy(mcp_search_tool, qgis_backend):
    env = qgis_backend.execute("check_environment", {})
    installed = set(env.get("processing_providers") or [])

    hits = 0
    total = 0
    misses = []
    for query, expected_mode, expected_ids, req_opt_provs in TOP3_BENCHMARK:
        res = mcp_search_tool(keyword=query, limit=5)
        assert res["ok"] is True, res
        guidance = res.get("search_guidance") or {}
        mode = guidance.get("mode")
        if req_opt_provs and not (installed & set(req_opt_provs)):
            assert mode == "missing_provider", (query, guidance)
            assert res["algorithms"] == []
            continue

        total += 1
        top3 = [algo["id"] for algo in res["algorithms"][:3]]
        if mode == expected_mode and any(eid in top3 for eid in expected_ids):
            hits += 1
        else:
            misses.append((query, expected_mode, mode, expected_ids, top3))

    assert total >= 62
    hit_rate = hits / total
    assert hit_rate >= 0.95, f"Top@3={hits}/{total} misses={misses}"
    assert qgis_backend.stray_stdout() == []


@pytest.mark.parametrize(
    ("query", "expected_providers"),
    [
        ("汇流累积", ("grass", "sagang")),
        ("克里金", ("sagang", "saga", "grass")),
        ("克里金插值", ("sagang", "saga", "grass")),
        ("冷热点", ("hotspot_analysis", "sagang", "pysal")),
        ("冷热点分析", ("hotspot_analysis", "sagang", "pysal")),
        ("主成分分析", ("grass", "sagang")),
    ],
)
def test_real_qgis_missing_provider_never_fabricates(
    mcp_search_tool, qgis_backend, query, expected_providers
):
    env = qgis_backend.execute("check_environment", {})
    installed = set(env.get("processing_providers") or [])
    res = mcp_search_tool(keyword=query, limit=10)
    assert res["ok"] is True
    guidance = res["search_guidance"]

    if not (installed & set(expected_providers)):
        assert res["count"] == 0
        assert res["total_matched"] == 0
        assert res["algorithms"] == []
        assert guidance["mode"] == "missing_provider"
        assert guidance["missing_providers"]
        for alt_id in guidance["missing_providers"][0]["local_alternatives"]:
            check = mcp_search_tool(algorithm_id=alt_id)
            assert check["ok"] is True
            assert check["algorithms"][0]["id"] == alt_id
    else:
        assert guidance["mode"] in {"direct", "mixed"}
        assert res["count"] >= 1
        assert any(
            (algo.get("provider") or "").lower() in expected_providers
            for algo in res["algorithms"]
        )


@pytest.mark.parametrize("query", ["不存在的量子空间算法", "xyz_nonexistent_algo_999"])
def test_real_qgis_no_match_returns_empty(mcp_search_tool, query):
    res = mcp_search_tool(keyword=query, limit=10)
    assert res["ok"] is True
    assert res["count"] == 0
    assert res["total_matched"] == 0
    assert res["algorithms"] == []
    assert res["search_guidance"]["mode"] == "no_match"


@pytest.mark.parametrize("query", ["插值", "填充", "密度", "裁剪", "统计", "热点"])
def test_real_qgis_ambiguous_queries_report_multiple_intents(mcp_search_tool, query):
    res = mcp_search_tool(keyword=query, limit=10)
    assert res["ok"] is True
    assert res["count"] >= 2
    guidance = res["search_guidance"]
    assert guidance["ambiguous"] is True
    assert len(guidance["matched_intents"]) >= 2


def test_real_qgis_workflows_include_steps_and_real_algorithms(mcp_search_tool):
    for query in ("NDVI", "土地利用转移矩阵", "缓冲并裁剪"):
        res = mcp_search_tool(keyword=query, limit=5)
        assert res["ok"] is True
        assert res["count"] >= 1
        guidance = res["search_guidance"]
        assert guidance["mode"] == "workflow"
        assert guidance["workflows"]
        wf = guidance["workflows"][0]
        assert wf["steps"]
        assert wf["workflow_complete"] is True
        for step in wf["steps"]:
            assert step["available"] is True
            assert step["algorithm_id"]
            detail = mcp_search_tool(algorithm_id=step["algorithm_id"])
            assert detail["ok"] is True
        for algo in res["algorithms"]:
            detail = mcp_search_tool(algorithm_id=algo["id"])
            assert detail["ok"] is True

    # Provider-restricted workflow: every non-None step ID must belong to provider,
    # and missing steps must report available=False without claiming complete execution.
    tm_gdal = mcp_search_tool(keyword="土地利用转移矩阵", provider="gdal", limit=5)
    assert tm_gdal["ok"] is True
    wf_tm = tm_gdal["search_guidance"]["workflows"][0]
    assert wf_tm["workflow_complete"] is False
    assert wf_tm["unavailable_steps"] == [2, 4]
    assert "警告" in wf_tm["summary"]
    for step in wf_tm["steps"]:
        if step["available"]:
            assert step["algorithm_id"].startswith("gdal:")
        else:
            assert step["algorithm_id"] is None
            assert step["availability_reason"] == "filtered_by_provider"

    ndvi_gdal = mcp_search_tool(keyword="NDVI", provider="gdal", limit=5)
    wf_ndvi = ndvi_gdal["search_guidance"]["workflows"][0]
    assert wf_ndvi["workflow_complete"] is True
    assert wf_ndvi["steps"][0]["algorithm_id"] == "gdal:rastercalculator"
    assert wf_ndvi["steps"][0]["substituted_from"] == "native:rastercalc"


def test_real_qgis_non_chinese_regression_and_filters(mcp_search_tool):
    for exact_id in (
        "native:buffer",
        "gdal:slope",
        "gismap:workflow",
        "gismap:analysis",
    ):
        res = mcp_search_tool(algorithm_id=exact_id)
        assert res["ok"] is True
        assert res["count"] == 1
        assert res["algorithms"][0]["id"] == exact_id
        assert "parameters" in res["algorithms"][0]

    for en_query, expected_top in (
        ("buffer", "native:buffer"),
        ("native:buffer", "native:buffer"),
        ("slope", "gdal:slope"),
        ("workflow", "gismap:workflow"),
        ("analysis", "gismap:analysis"),
    ):
        res = mcp_search_tool(keyword=en_query, limit=5)
        assert res["ok"] is True
        assert "search_guidance" not in res
        assert res["algorithms"][0]["id"] == expected_top

    filtered = mcp_search_tool(keyword="坡度", provider="gdal", limit=5)
    assert [a["id"] for a in filtered["algorithms"]] == ["gdal:slope"]
    assert filtered["search_guidance"]["mode"] == "direct"

    empty_filtered = mcp_search_tool(keyword="坡度", provider="pdal", limit=5)
    assert empty_filtered["count"] == 0
    assert empty_filtered["algorithms"] == []
    assert empty_filtered["search_guidance"]["mode"] == "filtered_out"
    assert empty_filtered["search_guidance"]["matched_intents"][0][
        "available_in_other_providers"
    ] == ["native:slope", "gdal:slope"]

    limited = mcp_search_tool(keyword="裁剪", limit=2, include_parameters=True)
    assert limited["count"] == 2
    assert limited["total_matched"] >= 2
    assert all("parameters" in a for a in limited["algorithms"])

    # Mixed exact-ID conflict must prioritize explicit ID over conflicting Chinese
    mixed_ok = mcp_search_tool(keyword="native:buffer 缓冲区", limit=5)
    assert mixed_ok["algorithms"][0]["id"] == "native:buffer"

    mixed_conflict = mcp_search_tool(keyword="gdal:slope 坡向", limit=5)
    assert mixed_conflict["algorithms"][0]["id"] == "gdal:slope"

    mixed_conflict2 = mcp_search_tool(keyword="native:clip 多环缓冲区", limit=5)
    assert mixed_conflict2["algorithms"][0]["id"] == "native:clip"


def test_real_qgis_corrupt_override_file_keeps_builtin_search_working(
    qgis_installation, tmp_path
):
    bad_file = tmp_path / "algorithm_synonyms.json"
    bad_file.write_text("{broken json!!!", encoding="utf-8")
    env = dict(os.environ)
    env["GISMAP_PRESETS_DIR"] = str(tmp_path)
    worker = HeadlessWorkerBackend(
        qgis_installation, env=env, timeout=180, startup_timeout=180, pool_size=1
    )
    try:
        res = worker.execute("search_qgis_algorithms", {"keyword": "坡度", "limit": 5})
        assert res["algorithms"][0]["id"] == "native:slope"
        assert res["search_guidance"]["mode"] == "direct"
        assert worker.stray_stdout() == []
    finally:
        worker.close()
