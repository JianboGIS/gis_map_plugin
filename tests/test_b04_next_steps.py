"""Pure unit tests for 0.9.0 B04 offline suggested_next_steps (no QGIS required)."""

from __future__ import annotations

import json
from pathlib import Path

from gismap_mcp import response_budget
from gismap_mcp.backends.base import QGISBackend
from gismap_mcp.qgis_worker import analysis_next_steps as next_steps
from gismap_mcp.qgis_worker import analysis_planner as planner
from gismap_mcp.server import create_server

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "090_b04_contexts.json"

REALISTIC_PROVIDERS = ["3d", "gdal", "native", "pdal", "qgis"]
REALISTIC_ALGORITHMS = [
    "native:slope",
    "gdal:slope",
    "native:aspect",
    "gdal:aspect",
    "native:hillshade",
    "gdal:hillshade",
    "native:fillsinkswangliu",
    "gdal:contour",
    "native:ruggednessindex",
    "qgis:relief",
    "native:zonalstatisticsfb",
    "native:zonalhistogram",
    "native:rasterlayeruniquevaluesreport",
    "native:rasterlayerstatistics",
    "native:zonalminmaxpoint",
    "native:reclassifybytable",
    "native:rastercalc",
    "gdal:rastercalculator",
    "qgis:rastercalculator",
    "gdal:warpreproject",
    "native:reprojectlayer",
    "gdal:cliprasterbymasklayer",
    "native:clip",
    "gdal:rasterize",
    "gdal:polygonize",
    "native:buffer",
    "native:fixgeometries",
    "native:intersection",
    "native:joinattributesbylocation",
    "qgis:heatmapkerneldensityestimation",
    "qgis:statisticsbycategories",
]


def _step_tokens(step: dict) -> set[str]:
    tokens = {str(step.get("id") or ""), str(step.get("tool") or "")}
    if step.get("algorithm_id"):
        tokens.add(str(step["algorithm_id"]))
    return {t for t in tokens if t}


def _make_input(
    path: Path,
    layer_type: str = "vector",
    *,
    geometry: str = "Polygon",
    crs: str = "EPSG:4326",
    geographic: bool = True,
    invalid: int | None = 0,
    bands: int | None = None,
    fields: list | None = None,
) -> dict:
    data = {
        "path": str(path.resolve()),
        "name": path.stem,
        "layer_type": layer_type,
        "geometry_class": geometry,
        "crs": {"authid": crs, "is_geographic": geographic, "valid": True},
        "bbox": {"min_x": 0.0, "min_y": 0.0, "max_x": 1.0, "max_y": 1.0},
        "bbox_lonlat": [112.8, 28.0, 113.2, 28.3],
        "invalid_geometry_count": invalid,
        "feature_count": 5,
        "fields": fields if fields is not None else [{"name": "id"}],
    }
    if bands is not None:
        data["band_count"] = bands
    return data


def test_frozen_15_contexts_hit_top3_and_block_unsafe_or_unavailable():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    contexts = fixture["contexts"]
    assert len(contexts) == 15
    by_domain = {}
    for case in contexts:
        by_domain[case["domain"]] = by_domain.get(case["domain"], 0) + 1
    assert by_domain == {
        "terrain_hydrology": 5,
        "raster_zonal": 5,
        "thematic_cartography": 5,
    }

    hits = 0
    for case in contexts:
        ctx = case["context"]
        res = next_steps.suggest_next_steps(
            goal=ctx.get("goal"),
            goal_kind=ctx.get("goal_kind"),
            keyword=case["keyword"],
            inputs=ctx.get("inputs") or [],
            previous_step=ctx.get("previous_step"),
            has_layout_project=bool(ctx.get("has_layout_project")),
            installed_providers=REALISTIC_PROVIDERS,
            installed_algorithms=REALISTIC_ALGORITHMS,
            limit=int(ctx.get("limit") or 3),
            registry_verified=True,
        )
        top3 = res["suggested_next_steps"]
        assert len(top3) <= 3
        top_tokens = set()
        for item in top3:
            assert item["executable_directly"] is True
            assert item["reason"]
            top_tokens.update(_step_tokens(item))

        expected_any = set(case["expected_top3_any"])
        if top_tokens & expected_any:
            hits += 1
        assert _step_tokens(top3[0]) & set(case["expected_rank1_any"]), (
            case["id"],
            top3[0],
        )

        forbidden = set(case["must_not_recommend_direct"])
        assert not (top_tokens & forbidden), (case["id"], top_tokens & forbidden)

        block_codes = {
            r["code"]
            for b in res["blocked_suggestions"]
            for r in (b.get("reasons") or [])
        }
        for code in case["expected_block_codes"]:
            assert code in block_codes, (case["id"], code, block_codes)

    assert hits >= 13
    assert hits == 15


def test_missing_provider_and_invalid_geometry_and_non_metric_guards():
    # Missing native provider: must not suggest native:* or native-only tools.
    res_no_native = next_steps.suggest_next_steps(
        goal="计算坡度",
        keyword="坡度",
        inputs=[
            {
                "name": "dem",
                "layer_type": "raster",
                "band_count": 1,
                "crs": {
                    "authid": "EPSG:4526",
                    "valid": True,
                    "is_geographic": False,
                    "is_meters": True,
                },
            }
        ],
        installed_providers=["gdal"],
        installed_algorithms=["gdal:slope", "gdal:contour", "gdal:warpreproject"],
        registry_verified=True,
    )
    ids = {s.get("algorithm_id") for s in res_no_native["suggested_next_steps"]}
    assert "native:slope" not in ids
    assert "gdal:slope" in ids

    # No providers at all: no Processing algorithms recommended directly.
    res_empty = next_steps.suggest_next_steps(
        goal="计算坡度 分区统计",
        inputs=[{"name": "dem", "layer_type": "raster", "crs": "EPSG:4526"}],
        installed_providers=[],
        installed_algorithms=[],
        registry_verified=True,
    )
    for item in res_empty["suggested_next_steps"]:
        assert item["algorithm_id"] is None

    # Invalid geometry blocks direct clip/overlay and recommends fix_geometries first.
    res_invalid = next_steps.suggest_next_steps(
        goal="裁剪 叠加",
        inputs=[
            {
                "name": "parcels",
                "layer_type": "vector",
                "geometry_type": "Polygon",
                "crs": {
                    "authid": "EPSG:4526",
                    "valid": True,
                    "is_geographic": False,
                    "is_meters": True,
                },
                "invalid_geometry_count": 4,
            }
        ],
        installed_providers=REALISTIC_PROVIDERS,
        installed_algorithms=REALISTIC_ALGORITHMS,
    )
    assert res_invalid["suggested_next_steps"][0]["tool"] == "fix_geometries"
    blocked_tools = {b["tool"] for b in res_invalid["blocked_suggestions"]}
    assert {"clip_layer", "overlay_layers"} <= blocked_tools

    # Non-metric projected CRS (feet) blocks metric slope/zonal and suggests reproject.
    res_feet = next_steps.suggest_next_steps(
        goal="计算坡度",
        inputs=[
            {
                "name": "dem_ft",
                "layer_type": "raster",
                "band_count": 1,
                "crs": {
                    "authid": "EPSG:2263",
                    "valid": True,
                    "is_geographic": False,
                    "is_meters": False,
                    "map_units": "feet",
                },
            }
        ],
        installed_providers=REALISTIC_PROVIDERS,
        installed_algorithms=REALISTIC_ALGORITHMS,
    )
    assert res_feet["suggested_next_steps"][0]["tool"] == "reproject_layer"
    assert "native:slope" not in {
        s.get("algorithm_id") for s in res_feet["suggested_next_steps"]
    }


def test_analysis_planner_attaches_suggested_next_steps_zero_disk_write(tmp_path):
    dem = tmp_path / "dem.tif"
    poly = tmp_path / "zones.geojson"
    dem.write_bytes(b"tif")
    poly.write_text("{}", encoding="utf-8")
    out_dir = tmp_path / "plan_out"
    out_dir.mkdir()

    # 1. Reproject DEM -> terrain / raster follow-up steps
    reproj_plan = planner.build_plan(
        request="reproject DEM",
        goal=None,
        inputs=[_make_input(dem, "raster", invalid=None, bands=1)],
        output_dir=str(out_dir),
        capabilities={
            "providers": REALISTIC_PROVIDERS,
            "algorithms": REALISTIC_ALGORITHMS,
            "registry_verified": True,
        },
    )
    assert list(out_dir.iterdir()) == []
    assert reproj_plan["suggested_next_steps"]
    algo_ids = {s.get("algorithm_id") for s in reproj_plan["suggested_next_steps"]}
    assert "native:slope" in algo_ids
    assert "grass:r.watershed" not in algo_ids

    # 2. Zonal statistics -> thematic cartography follow-ups
    zonal_plan = planner.build_plan(
        request="zonal statistics of mean raster value per polygon",
        goal=None,
        inputs=[
            _make_input(poly, "vector", geometry="Polygon"),
            _make_input(dem, "raster", invalid=None, bands=1),
        ],
        output_dir=str(out_dir),
        capabilities={
            "providers": REALISTIC_PROVIDERS,
            "algorithms": REALISTIC_ALGORITHMS,
            "registry_verified": True,
        },
    )
    assert list(out_dir.iterdir()) == []
    tools = [s["tool"] for s in zonal_plan["suggested_next_steps"]]
    assert "style_layer" in tools
    assert "export_map" not in tools


class _MockSearchBackend(QGISBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def execute(self, action, params):
        self.calls.append((action, params))
        if action != "search_qgis_algorithms":
            raise AssertionError(action)
        algos = [
            {
                "id": f"native:algo_{i}",
                "display_name": f"Algorithm {i}",
                "provider": "native",
                "provider_name": "QGIS (native c++)",
                "short_description": "desc " * 20,
                "group": "Vector",
            }
            for i in range(20)
        ]
        if params.get("include_parameters"):
            for entry in algos:
                entry["parameters"] = [{"name": "INPUT", "description": "x" * 1500}]
        payload = {
            "query": {
                "keyword": params.get("keyword", ""),
                "limit": params.get("limit", 20),
            },
            "total_matched": len(algos),
            "count": len(algos),
            "algorithms": algos,
        }
        if "context" in params:
            payload.update(
                next_steps.suggest_next_steps(
                    goal=params["context"].get("goal"),
                    keyword=params.get("keyword"),
                    inputs=params["context"].get("inputs") or [],
                    previous_step=params["context"].get("previous_step"),
                    installed_providers=REALISTIC_PROVIDERS,
                    installed_algorithms=REALISTIC_ALGORITHMS,
                    registry_verified=True,
                )
            )
        return payload

    def close(self) -> None:
        self.closed = True


def test_search_tool_legacy_compat_validation_and_max_response_bytes():
    backend = _MockSearchBackend()
    server = create_server(backend_factory=lambda: backend)
    search_tool = server._tool_manager.get_tool("search_qgis_algorithms")
    try:
        assert len(server._tool_manager.list_tools()) == 17

        # Legacy call without context sends the exact legacy payload keys.
        legacy = search_tool.fn(
            keyword="buffer", provider="native", limit=500, include_parameters=True
        )
        assert legacy["ok"] is True
        assert "context" not in backend.calls[-1][1]
        assert "suggested_next_steps" not in legacy

        # Invalid context fails cleanly without calling backend.
        calls_before = len(backend.calls)
        bad = search_tool.fn(keyword="坡度", context="invalid")  # type: ignore[arg-type]
        assert bad["ok"] is False
        assert bad["error"]["code"] == "INVALID_PARAMETER"
        assert len(backend.calls) == calls_before

        # max_response_bytes compatibility with context
        ctx = {
            "goal": "地形分析 坡度",
            "inputs": [{"layer_type": "raster", "crs": "EPSG:4526", "band_count": 1}],
        }
        for limit in (2048, 8192, 32768):
            res = search_tool.fn(
                keyword="坡度",
                limit=20,
                context=ctx,
                max_response_bytes=limit,
            )
            assert response_budget.size(res) <= limit
            assert res["ok"] is True
            assert res["suggested_next_steps"]

        # Exact schema exceeding 2048 B still fails with RESPONSE_BUDGET_EXCEEDED
        oversized = search_tool.fn(
            algorithm_id="native:algo_0",
            include_parameters=True,
            context=ctx,
            max_response_bytes=2048,
        )
        assert oversized["ok"] is False
        assert oversized["error"]["code"] == "RESPONSE_BUDGET_EXCEEDED"
        assert response_budget.size(oversized) <= 2048
    finally:
        server._gismap_manager.close()


def _eval_fixture_case(case_id: str, installed_algorithms: list[str]) -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    case = next(c for c in fixture["contexts"] if c["id"] == case_id)
    ctx = case["context"]
    return next_steps.suggest_next_steps(
        goal=ctx.get("goal"),
        goal_kind=ctx.get("goal_kind"),
        keyword=case["keyword"],
        inputs=ctx.get("inputs") or [],
        previous_step=ctx.get("previous_step"),
        has_layout_project=bool(ctx.get("has_layout_project")),
        installed_providers=REALISTIC_PROVIDERS,
        installed_algorithms=installed_algorithms,
        limit=int(ctx.get("limit") or 3),
        registry_verified=True,
    )


def test_hydrology_prefers_fillsinks_when_installed():
    for case_id in (
        "th_02_dem_projected_hydro_prep",
        "th_05_watershed_missing_provider_neg",
    ):
        res = _eval_fixture_case(case_id, REALISTIC_ALGORITHMS)
        top3 = res["suggested_next_steps"]
        assert top3[0]["algorithm_id"] == "native:fillsinkswangliu"
        assert all(
            s.get("algorithm_id") not in {"grass:r.watershed", "saga:twi"}
            for s in top3
        )


def test_hydrology_falls_back_to_contour_when_fillsinks_uninstalled():
    algos_340 = [a for a in REALISTIC_ALGORITHMS if a != "native:fillsinkswangliu"]
    for case_id in (
        "th_02_dem_projected_hydro_prep",
        "th_05_watershed_missing_provider_neg",
    ):
        res = _eval_fixture_case(case_id, algos_340)
        top3 = res["suggested_next_steps"]
        assert top3[0]["algorithm_id"] == "gdal:contour"
        assert "does not replace depression filling" in top3[0]["reason"].lower()
        top_ids = {s.get("algorithm_id") for s in top3}
        assert "native:fillsinkswangliu" not in top_ids
        assert not (top_ids & {"grass:r.watershed", "saga:twi"})
        blocked_codes = {
            b["algorithm_id"]: {r["code"] for r in b.get("reasons") or []}
            for b in res["blocked_suggestions"]
        }
        assert "ALGORITHM_NOT_INSTALLED" in blocked_codes["native:fillsinkswangliu"]
        assert "MISSING_PROVIDER" in blocked_codes["grass:r.watershed"]
