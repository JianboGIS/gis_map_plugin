"""Unit tests for Chinese-English GIS search, availability, and overrides."""

from __future__ import annotations

import json
import sys
import types

import pytest

from gismap_mcp.qgis_worker import processing_registry as reg
from gismap_mcp.qgis_worker import processing_synonyms as syn
from gismap_mcp.server import create_server


class _FakeProvider:
    def __init__(self, pid: str, name: str | None = None) -> None:
        self._id = pid
        self._name = name or pid

    def id(self) -> str:
        return self._id

    def name(self) -> str:
        return self._name


class _FakeAlgo:
    def __init__(
        self,
        aid: str,
        display_name: str,
        *,
        short_description: str = "",
        group: str = "",
        provider_name: str | None = None,
    ) -> None:
        self._id = aid
        self._display_name = display_name
        self._short_description = short_description
        self._group = group
        pid = aid.split(":", 1)[0] if ":" in aid else "native"
        self._provider = _FakeProvider(pid, provider_name or pid)

    def id(self) -> str:
        return self._id

    def displayName(self) -> str:  # noqa: N802 - QGIS naming
        return self._display_name

    def shortDescription(self) -> str:  # noqa: N802
        return self._short_description

    def group(self) -> str:
        return self._group

    def provider(self):
        return self._provider

    def parameterDefinitions(self):  # noqa: N802
        return []

    def outputDefinitions(self):  # noqa: N802
        return []


class _FakeRegistry:
    def __init__(self, algos: list[_FakeAlgo]) -> None:
        self._algos = algos
        self._by_id = {a.id(): a for a in algos}

    def algorithms(self) -> list[_FakeAlgo]:
        return list(self._algos)

    def algorithmById(self, aid: str):  # noqa: N802
        return self._by_id.get(aid)


def _patch_qgis_registry(monkeypatch, algos: list[_FakeAlgo], *, synthetic=None):
    fake_reg = _FakeRegistry(algos)
    fake_app = types.SimpleNamespace(processingRegistry=lambda: fake_reg)
    fake_qgis_core = types.ModuleType("qgis.core")
    fake_qgis_core.QgsApplication = fake_app
    fake_qgis = types.ModuleType("qgis")
    fake_qgis.core = fake_qgis_core
    monkeypatch.setitem(sys.modules, "qgis", fake_qgis)
    monkeypatch.setitem(sys.modules, "qgis.core", fake_qgis_core)
    if synthetic is not None:
        from gismap_mcp.qgis_worker import workflow

        monkeypatch.setattr(
            workflow,
            "synthetic_algorithm_summaries",
            lambda include_parameters=False: list(synthetic),
        )


def test_synonym_catalog_size_and_schema():
    catalog = syn.load_synonym_catalog()
    assert 50 <= len(catalog) <= 80
    seen_ids: set[str] = set()
    for entry in catalog:
        eid = entry["id"]
        assert eid and eid not in seen_ids
        seen_ids.add(eid)
        assert entry["name_zh"]
        assert entry["name_en"]
        assert entry["availability"] in {"direct", "workflow", "missing_provider"}
        assert entry["exact_terms"]
        assert entry["algorithms"]
        if entry["availability"] == "workflow":
            assert entry["workflow_summary"]
            assert entry["workflow_steps"]
        if entry["availability"] == "missing_provider":
            assert entry["required_providers"]
            assert entry["missing_reason"]


def test_has_cjk_and_ascii_tokens():
    assert syn.has_cjk("坡度") is True
    assert syn.has_cjk("计算DEM坡度") is True
    assert syn.has_cjk("native:buffer") is False
    assert syn.has_cjk("") is False
    assert syn.extract_ascii_tokens("native:buffer 缓冲区") == ["native:buffer"]
    assert syn.extract_ascii_tokens("IDW 和 TIN 插值") == ["idw", "tin"]


@pytest.mark.parametrize(
    ("query", "expected_id", "expected_availability"),
    [
        ("坡度", "terrain_slope", "direct"),
        ("计算DEM的坡度", "terrain_slope", "direct"),
        ("坡向", "terrain_aspect", "direct"),
        ("填洼", "terrain_fill_sinks", "direct"),
        ("缺失值填充", "raster_fill_nodata", "direct"),
        ("汇流累积", "hydro_flow_accumulation", "missing_provider"),
        ("冷热点分析", "spatial_hotspot_gi", "missing_provider"),
        ("克里金插值", "spatial_kriging", "missing_provider"),
        ("克里金", "spatial_kriging", "missing_provider"),
        ("土地利用转移矩阵", "landuse_transition_matrix", "workflow"),
        ("转移矩阵", "landuse_transition_matrix", "workflow"),
        ("NDVI", "remote_sensing_ndvi", "workflow"),
        ("计算NDVI植被指数", "remote_sensing_ndvi", "workflow"),
        ("泰森多边形", "geometry_voronoi", "direct"),
        ("thiessen", "geometry_voronoi", "direct"),
        ("并行工作流", "gismap_workflow_runner", "direct"),
        ("批处理", "gismap_batch_runner", "direct"),
    ],
)
def test_match_intents_primary_ranking(query, expected_id, expected_availability):
    hits = syn.match_intents(query)
    assert hits, f"Expected intent hit for {query!r}"
    assert hits[0].intent["id"] == expected_id
    assert hits[0].intent["availability"] == expected_availability


def test_directional_conversion_phrases_stay_distinct():
    r2v = syn.match_intents("栅格转矢量")
    v2r = syn.match_intents("矢量转栅格")
    assert r2v[0].intent["id"] == "raster_to_vector"
    assert v2r[0].intent["id"] == "vector_to_raster"


@pytest.mark.parametrize("query", ["插值", "填充", "密度", "裁剪", "统计", "热点"])
def test_ambiguous_queries_surface_multiple_intents(query):
    hits = syn.match_intents(query)
    assert len(hits) >= 2


def test_empty_registry_never_claims_direct(monkeypatch):
    _patch_qgis_registry(monkeypatch, [], synthetic=[])
    res = reg.search_qgis_algorithms({"keyword": "坡度"})
    assert res["count"] == 0
    assert res["total_matched"] == 0
    assert res["algorithms"] == []
    guidance = res["search_guidance"]
    assert guidance["mode"] == "missing_provider"
    assert guidance["matched_intents"][0]["availability"] == "missing_provider"
    assert guidance["matched_intents"][0]["available_algorithms"] == []
    assert "native" in guidance["missing_providers"][0]["required_providers"]
    assert "已按本机可用算法优先级排序" not in guidance["message"]


def test_algorithms_present_but_filtered_out_by_provider(monkeypatch):
    _patch_qgis_registry(
        monkeypatch,
        [
            _FakeAlgo("native:slope", "Slope"),
            _FakeAlgo("gdal:slope", "Slope"),
            _FakeAlgo("pdal:info", "Information"),
        ],
    )
    res = reg.search_qgis_algorithms({"keyword": "坡度", "provider": "pdal"})
    assert res["count"] == 0
    assert res["algorithms"] == []
    guidance = res["search_guidance"]
    assert guidance["mode"] == "filtered_out"
    intent = guidance["matched_intents"][0]
    assert intent["availability"] == "filtered_out"
    assert intent["available_algorithms"] == []
    assert intent["available_in_other_providers"] == ["native:slope", "gdal:slope"]
    assert "过滤" in guidance["message"]


def test_related_only_vs_description_noise(monkeypatch):
    # A tangential algorithm with 'slope' in displayName (not curated slope)
    # should surface as related_only, while description-only match is ignored.
    _patch_qgis_registry(
        monkeypatch,
        [
            _FakeAlgo("custom:slope_helper", "Slope Helper"),
            _FakeAlgo(
                "native:aspect",
                "Aspect",
                short_description="Calculates slope direction.",
            ),
        ],
        synthetic=[],
    )
    res = reg.search_qgis_algorithms({"keyword": "坡度"})
    ids = [a["id"] for a in res["algorithms"]]
    assert "native:aspect" not in ids
    assert ids == ["custom:slope_helper"]
    guidance = res["search_guidance"]
    assert guidance["mode"] == "related_only"
    intent = guidance["matched_intents"][0]
    assert intent["availability"] == "related_only"
    assert intent["available_algorithms"] == []
    assert intent["related_algorithms"] == ["custom:slope_helper"]


def test_missing_vs_installed_extra_provider_in_registry(monkeypatch):
    base_algos = [
        _FakeAlgo("native:fillsinkswangliu", "Fill sinks (Wang & Liu)"),
        _FakeAlgo("native:slope", "Slope"),
    ]
    _patch_qgis_registry(monkeypatch, base_algos, synthetic=[])
    res_missing = reg.search_qgis_algorithms({"keyword": "汇流累积"})
    assert res_missing["count"] == 0
    assert res_missing["search_guidance"]["mode"] == "missing_provider"
    assert res_missing["search_guidance"]["missing_providers"][0][
        "local_alternatives"
    ] == ["native:fillsinkswangliu"]

    _patch_qgis_registry(
        monkeypatch,
        base_algos + [_FakeAlgo("grass7:r.watershed", "r.watershed")],
        synthetic=[],
    )
    res_installed = reg.search_qgis_algorithms({"keyword": "汇流累积"})
    assert res_installed["count"] >= 1
    assert res_installed["algorithms"][0]["id"] == "grass7:r.watershed"
    assert res_installed["search_guidance"]["mode"] == "direct"


def test_mixed_exact_id_conflict_priority(monkeypatch):
    _patch_qgis_registry(
        monkeypatch,
        [
            _FakeAlgo("native:slope", "Slope"),
            _FakeAlgo("gdal:slope", "Slope"),
            _FakeAlgo("native:aspect", "Aspect"),
            _FakeAlgo("native:clip", "Clip"),
            _FakeAlgo("native:buffer", "Buffer"),
            _FakeAlgo("gdal:buffervectors", "Buffer vectors"),
            _FakeAlgo("native:multiringconstantbuffer", "Multi-ring buffer"),
        ],
    )
    # Exact ID conflicts with Chinese intent -> exact ID wins #1
    conflict_slope = reg.search_qgis_algorithms({"keyword": "gdal:slope 坡向"})
    assert conflict_slope["algorithms"][0]["id"] == "gdal:slope"

    conflict_clip = reg.search_qgis_algorithms({"keyword": "native:clip 多环缓冲区"})
    assert conflict_clip["algorithms"][0]["id"] == "native:clip"

    prefer_gdal_buf = reg.search_qgis_algorithms(
        {"keyword": "gdal:buffervectors 缓冲区"}
    )
    assert prefer_gdal_buf["algorithms"][0]["id"] == "gdal:buffervectors"

    # Pure Chinese query without conflicting ID picks primary curated order
    pure_zh = reg.search_qgis_algorithms({"keyword": "坡度"})
    assert pure_zh["algorithms"][0]["id"] == "native:slope"


@pytest.mark.parametrize(
    "bad_content",
    [
        b"{not valid json",
        b"\xff\xfe\x00\x80",
        b'["not", "an", "object"]',
        b'{"intents": "not-a-list"}',
        b'{"intents": [null, 123, {"id": "broken", "exact_terms": 42}]}',
    ],
)
def test_corrupt_user_override_does_not_break_builtin_search(
    monkeypatch, tmp_path, bad_content
):
    (tmp_path / syn.SYNONYMS_FILENAME).write_bytes(bad_content)
    monkeypatch.setenv(syn.ENV_PRESETS_DIR, str(tmp_path))
    syn._CACHE.clear()
    try:
        catalog = syn.load_synonym_catalog()
        assert len(catalog) >= 50
        hits = syn.match_intents("坡度")
        assert hits and hits[0].intent["id"] == "terrain_slope"
    finally:
        syn._CACHE.clear()


def test_user_override_synonyms_via_env(monkeypatch, tmp_path):
    custom = {
        "version": "1.0",
        "intents": [
            {
                "id": "custom_test_intent",
                "name_zh": "自定义测试意图",
                "name_en": "Custom test intent",
                "category": "custom",
                "availability": "direct",
                "exact_terms": ["自定义极光算法"],
                "related_terms": [],
                "algorithms": ["native:slope"],
            }
        ],
    }
    (tmp_path / syn.SYNONYMS_FILENAME).write_text(
        json.dumps(custom, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setenv(syn.ENV_PRESETS_DIR, str(tmp_path))
    syn._CACHE.clear()
    try:
        hits = syn.match_intents("自定义极光算法")
        assert hits and hits[0].intent["id"] == "custom_test_intent"
    finally:
        syn._CACHE.clear()


def test_workflow_steps_filter_unavailable_and_substitute_alternatives(monkeypatch):
    # Only rastercalc is present; alignrasters, reclassifybytable, and
    # rasterlayeruniquevaluesreport are missing -> partial workflow only!
    _patch_qgis_registry(
        monkeypatch,
        [_FakeAlgo("native:rastercalc", "Raster calculator")],
        synthetic=[],
    )
    partial = reg.search_qgis_algorithms({"keyword": "土地利用转移矩阵"})
    wf = partial["search_guidance"]["workflows"][0]
    assert wf["workflow_complete"] is False
    assert wf["unavailable_steps"] == [1, 2, 4]
    assert "警告" in wf["summary"]
    assert "警告" in partial["search_guidance"]["message"]
    steps = {s["step"]: s for s in wf["steps"]}
    assert steps[1]["available"] is False
    assert steps[1]["algorithm_id"] is None
    assert steps[1]["unavailable_algorithm_id"] == "native:alignrasters"
    assert steps[1]["availability_reason"] == "missing_from_registry"
    assert steps[3]["available"] is True
    assert steps[3]["algorithm_id"] == "native:rastercalc"

    # With provider='gdal' when native + gdal exist:
    # Step 1 substitutes gdal:warpreproject, Step 3 substitutes gdal:rastercalculator,
    # while Steps 2 and 4 are marked filtered_by_provider (algorithm_id=None).
    _patch_qgis_registry(
        monkeypatch,
        [
            _FakeAlgo("native:alignrasters", "Align rasters"),
            _FakeAlgo("native:reclassifybytable", "Reclassify by table"),
            _FakeAlgo("native:rastercalc", "Raster calculator"),
            _FakeAlgo(
                "native:rasterlayeruniquevaluesreport",
                "Raster layer unique values report",
            ),
            _FakeAlgo("gdal:warpreproject", "Warp (reproject)"),
            _FakeAlgo("gdal:rastercalculator", "Raster calculator"),
        ],
        synthetic=[],
    )
    gdal_only = reg.search_qgis_algorithms(
        {"keyword": "土地利用转移矩阵", "provider": "gdal"}
    )
    wf_gdal = gdal_only["search_guidance"]["workflows"][0]
    assert wf_gdal["workflow_complete"] is False
    assert wf_gdal["unavailable_steps"] == [2, 4]
    gsteps = {s["step"]: s for s in wf_gdal["steps"]}
    assert gsteps[1]["available"] is True
    assert gsteps[1]["algorithm_id"] == "gdal:warpreproject"
    assert gsteps[1]["substituted_from"] == "native:alignrasters"
    assert gsteps[3]["available"] is True
    assert gsteps[3]["algorithm_id"] == "gdal:rastercalculator"
    assert gsteps[3]["substituted_from"] == "native:rastercalc"
    assert gsteps[2]["available"] is False
    assert gsteps[2]["algorithm_id"] is None
    assert gsteps[2]["availability_reason"] == "filtered_by_provider"
    assert gsteps[4]["available"] is False
    assert gsteps[4]["algorithm_id"] is None
    assert gsteps[4]["availability_reason"] == "filtered_by_provider"

    # NDVI with provider='gdal' substitutes gdal:rastercalculator and stays complete
    ndvi_gdal = reg.search_qgis_algorithms({"keyword": "NDVI", "provider": "gdal"})
    wf_ndvi = ndvi_gdal["search_guidance"]["workflows"][0]
    assert wf_ndvi["workflow_complete"] is True
    assert wf_ndvi["steps"][0]["algorithm_id"] == "gdal:rastercalculator"
    assert wf_ndvi["steps"][0]["substituted_from"] == "native:rastercalc"


def test_search_tool_description_documents_chinese_search():
    server = create_server()
    try:
        tools = {t.name: t for t in server._tool_manager.list_tools()}
    finally:
        server._gismap_manager.close()
    desc = tools["search_qgis_algorithms"].description or ""
    assert "Chinese" in desc
    assert "search_guidance" in desc
    assert "gismap:analysis" in desc
    assert "gismap:workflow" in desc
