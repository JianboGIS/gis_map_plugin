"""Phase 11.0 focused tests for the pure goal-based analysis planner.

These tests run in the project virtualenv without PyQGIS.  They pin intent
parsing (Chinese/English), role inference, CRS decisions, explicit settings,
path safety, plan bounds and the delivery contract.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gismap_mcp.backends.base import QGISBackend
from gismap_mcp.qgis_worker import analysis_planner as planner
from gismap_mcp.qgis_worker import workflow
from gismap_mcp.qgis_worker.analysis_engine import validate_delivery_payload
from gismap_mcp.server import create_server


def make_input(
    path: Path,
    layer_type: str = "vector",
    *,
    geometry: str = "Point",
    crs: str = "EPSG:4326",
    geographic: bool = True,
    invalid: int | None = 0,
    bands: int | None = None,
    bbox_lonlat=(112.8, 28.0, 113.2, 28.3),
) -> dict:
    data = {
        "path": str(path.resolve()),
        "name": path.stem,
        "layer_type": layer_type,
        "geometry_class": geometry,
        "crs": {"authid": crs, "is_geographic": geographic, "valid": True},
        "bbox": {"min_x": 0.0, "min_y": 0.0, "max_x": 1.0, "max_y": 1.0},
        "bbox_lonlat": list(bbox_lonlat) if bbox_lonlat else None,
        "invalid_geometry_count": invalid,
        "feature_count": 3,
        "fields": [{"name": "id"}],
    }
    if bands is not None:
        data["band_count"] = bands
    return data


@pytest.fixture()
def out_dir(tmp_path: Path) -> Path:
    path = tmp_path / "out"
    path.mkdir()
    return path


@pytest.fixture()
def inputs(tmp_path: Path) -> tuple[Path, Path]:
    points = tmp_path / "points.geojson"
    polygon = tmp_path / "study.geojson"
    points.write_text("{}", encoding="utf8")
    polygon.write_text("{}", encoding="utf8")
    return points, polygon


def test_synthetic_algorithm_summaries_keep_workflow_batch_and_add_analysis():
    entries = workflow.synthetic_algorithm_summaries(include_parameters=True)
    by_id = {entry["id"]: entry for entry in entries}
    assert set(by_id) == {"gismap:workflow", "gismap:batch", "gismap:analysis"}
    analysis = by_id["gismap:analysis"]
    assert analysis["display_name"] == "GISMap Goal-based Spatial Analysis"
    assert "智能空间分析" in analysis["short_description"]
    names = {parameter["name"] for parameter in analysis["parameters"]}
    assert {
        "request",
        "goal",
        "inputs",
        "output_dir",
        "recipe_dir",
        "recipe_input_root",
        "execute",
        "crs",
        "make_map",
        "options",
    } <= names
    assert analysis["provider"] == "gismap"
    for param in analysis["parameters"]:
        if param["name"] in {"recipe_dir", "recipe_input_root"}:
            assert param["optional"] is True


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------


def test_validate_inputs_accepts_absolute_files_and_rejects_unsafe_values(tmp_path):
    first = tmp_path / "a.geojson"
    second = tmp_path / "b.geojson"
    first.write_text("{}", encoding="utf8")
    second.write_text("{}", encoding="utf8")
    assert planner.validate_input_paths([str(first), str(second)]) == [
        str(first.resolve()),
        str(second.resolve()),
    ]

    cases = [
        (["relative.geojson"], "INPUT_PATH_NOT_ABSOLUTE"),
        ([str(tmp_path / "missing.geojson")], "INPUT_NOT_FOUND"),
        (["memory:layer"], "INVALID_INPUT_PATH"),
        (["https://example.com/a.geojson"], "INVALID_INPUT_PATH"),
        ([str(first), str(first)], "DUPLICATE_INPUTS"),
        ([""], "INVALID_INPUT_PATH"),
        ("not-a-list", "MISSING_PARAMETER"),
    ]
    for value, code in cases:
        with pytest.raises(planner.AnalysisPlanError) as info:
            planner.validate_input_paths(value)
        assert info.value.code == code


def test_validate_output_dir_requires_fresh_existing_absolute_empty(tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.validate_output_dir(str(missing))
    assert info.value.code == "OUTPUT_DIR_NOT_FOUND"

    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf8")
    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.validate_output_dir(str(file_path))
    assert info.value.code == "OUTPUT_DIR_NOT_DIRECTORY"

    dirty = tmp_path / "dirty"
    dirty.mkdir()
    (dirty / "leftover.gpkg").write_text("x", encoding="utf8")
    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.validate_output_dir(str(dirty))
    assert info.value.code == "OUTPUT_DIR_NOT_EMPTY"

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.validate_output_dir("relative-out")
    assert info.value.code == "OUTPUT_DIR_NOT_ABSOLUTE"

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert planner.validate_output_dir(str(fresh)) == str(fresh.resolve())

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.validate_output_dir(
            str(fresh), input_paths=[str(fresh / "inside.geojson")]
        )
    assert info.value.code == "OUTPUT_DIR_OVERLAPS_INPUT"


def test_validate_analysis_paths_pairs_inputs_and_output_dir(tmp_path):
    source = tmp_path / "a.geojson"
    source.write_text("{}", encoding="utf8")
    out = tmp_path / "out"
    out.mkdir()
    inputs, output_dir = planner.validate_analysis_paths([str(source)], str(out))
    assert inputs == [str(source.resolve())]
    assert output_dir == str(out.resolve())


# ---------------------------------------------------------------------------
# Public parameter normalisation
# ---------------------------------------------------------------------------


def test_public_parameters_support_plan_only_and_reject_conflicts(out_dir):
    public = planner.normalize_public_params(
        {
            "request": "buffer points by 1 km",
            "inputs": ["C:/data/p.geojson"],
            "output_dir": str(out_dir),
            "plan_only": True,
            "max_steps": 6,
        }
    )
    assert public["execute"] is False
    assert public["max_steps"] == 6

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.normalize_public_params(
            {
                "request": "buffer",
                "execute": True,
                "plan_only": True,
                "inputs": ["C:/data/p.geojson"],
                "output_dir": str(out_dir),
            }
        )
    assert info.value.code == "CONFLICTING_SETTINGS"

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.normalize_public_params(
            {
                "request": "buffer",
                "plan_only": True,
                "make_map": True,
                "inputs": ["C:/data/p.geojson"],
                "output_dir": str(out_dir),
            }
        )
    assert info.value.code == "INVALID_PARAMETER"

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.normalize_public_params(
            {"request": "x", "inputs": ["C:/a"], "output_dir": str(out_dir), "bogus": 1}
        )
    assert info.value.code == "UNKNOWN_PARAMETER"

    with pytest.raises(planner.AnalysisPlanError) as info:
        planner.normalize_public_params(
            {
                "request": "x",
                "inputs": ["C:/a"],
                "output_dir": str(out_dir),
                "output_path": str(out_dir / "x.gpkg"),
            }
        )
    assert info.value.code == "INVALID_PARAMETER"


# ---------------------------------------------------------------------------
# Intent parsing and plan construction
# ---------------------------------------------------------------------------


def _build(request, inputs, out_dir, *, goal=None, options=None, max_steps=10):
    return planner.build_plan(
        request=request,
        goal=goal,
        inputs=inputs,
        output_dir=str(out_dir),
        options=options or {},
        max_steps=max_steps,
    )


def test_chinese_proximity_clip_plan_projects_repairs_and_clips(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "对点做1000米缓冲区并裁剪到研究区多边形内",
        [make_input(points), make_input(polygon, geometry="Polygon", invalid=2)],
        out_dir,
    )
    assert plan["goal_kind"] == "proximity_clip"
    assert plan["crs"] == "EPSG:4526"
    assert plan["crs_source"] == "recommended"
    assert "CGCS2000 / 3-degree" in plan["crs_reason"]
    assert plan["input_summary"][0]["layer_type"] == "vector"
    assert plan["input_summary"][0]["field_names"] == ["id"]
    assert plan["input_summary"][0]["feature_count"] == 3
    assert plan["input_role_indexes"] == {"features": 0, "mask": 1}
    actions = [step["action"] for step in plan["steps"]]
    assert actions == [
        "reproject_layer",
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
    ]
    buffer_step = next(
        step for step in plan["steps"] if step["action"] == "buffer_layer"
    )
    assert buffer_step["params"]["distance_m"] == 1000.0
    assert buffer_step["params"]["auto_reproject"] is False
    clip_step = next(step for step in plan["steps"] if step["action"] == "clip_layer")
    assert clip_step["params"]["auto_fix_geometries"] is True
    assert plan["primary_output"] == clip_step["params"]["output_path"]
    assert any("invalid geometries" in warning for warning in plan["warnings"])
    assert any("reprojected" in warning for warning in plan["warnings"])
    assert all(
        step["params"]["output_path"].startswith(str(out_dir.resolve()))
        for step in plan["steps"]
    )
    assert len({step["params"]["output_path"] for step in plan["steps"]}) == len(
        plan["steps"]
    )
    assert list(out_dir.iterdir()) == [], "planning must not create outputs"


def test_english_zonal_plan_uses_raster_polygon_and_defaults(inputs, out_dir):
    points, polygon = inputs
    raster = points.with_suffix(".tif")
    plan = _build(
        "zonal statistics of mean raster value per polygon",
        [
            make_input(
                raster,
                "raster",
                invalid=None,
                bands=2,
                bbox_lonlat=(112.8, 28.0, 113.2, 28.3),
            ),
            make_input(polygon, geometry="Polygon"),
        ],
        out_dir,
    )
    assert plan["goal_kind"] == "zonal_statistics"
    assert plan["input_role_indexes"] == {"raster": 0, "polygons": 1}
    zonal = next(step for step in plan["steps"] if step["action"] == "zonal_statistics")
    assert zonal["params"]["statistics"] == ["mean"]
    assert zonal["params"]["band"] == 1
    assert zonal["params"]["column_prefix"] == "z_"
    assert plan["units"]["crs"] == "EPSG:4526"


def test_shared_projected_crs_avoids_reprojection(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "buffer points by 500米",
        [
            make_input(points, crs="EPSG:4526", geographic=False),
        ],
        out_dir,
    )
    assert plan["crs_source"] == "shared"
    assert [step["action"] for step in plan["steps"]] == ["buffer_layer"]
    assert plan["goal_kind"] == "buffer"


def test_overlay_difference_requires_explicit_order(inputs, out_dir):
    points, polygon = inputs
    layer_a = make_input(points, geometry="Polygon")
    layer_b = make_input(polygon, geometry="Polygon")
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build("difference of two vector layers", [layer_a, layer_b], out_dir)
    assert info.value.code == "AMBIGUOUS_ROLES"

    plan = _build(
        None,
        [layer_a, layer_b],
        out_dir,
        goal={
            "kind": "overlay",
            "params": {
                "operation": "difference",
                "feature_index": 0,
                "overlay_index": 1,
            },
        },
    )
    overlay = next(step for step in plan["steps"] if step["action"] == "overlay_layers")
    assert overlay["params"]["operation"] == "difference"
    assert plan["goal_kind"] == "overlay"


def test_overlay_dissolve_accepts_one_vector_and_proximity_dissolve_is_refused(
    inputs, out_dir
):
    points, polygon = inputs
    dissolve = make_input(points, geometry="Polygon")
    plan = _build(
        None,
        [dissolve],
        out_dir,
        goal={"kind": "overlay", "params": {"operation": "dissolve"}},
    )
    overlay = next(step for step in plan["steps"] if step["action"] == "overlay_layers")
    assert overlay["params"]["operation"] == "dissolve"
    assert "overlay_path" not in overlay["params"]

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer and intersect",
            [make_input(points), make_input(polygon, geometry="Polygon")],
            out_dir,
            options={"operation": "dissolve", "distance_m": 500},
        )
    assert info.value.code == "OPTION_NOT_APPLICABLE"


def test_proximity_overlay_buffers_then_overlays(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "buffer the points by 1.5 km and intersect with the parcels",
        [make_input(points), make_input(polygon, geometry="Polygon")],
        out_dir,
    )
    assert plan["goal_kind"] == "proximity_overlay"
    actions = [step["action"] for step in plan["steps"]]
    assert actions[-2:] == ["buffer_layer", "overlay_layers"]
    buffer_step = next(
        step for step in plan["steps"] if step["action"] == "buffer_layer"
    )
    assert buffer_step["params"]["distance_m"] == 1500.0


def test_buffer_requires_units_and_distance(inputs, out_dir):
    points, _ = inputs
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build("buffer the points by 500", [make_input(points)], out_dir)
    assert info.value.code == "AMBIGUOUS_UNIT"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build("缓冲区分析", [make_input(points)], out_dir)
    assert info.value.code == "MISSING_PARAMETER"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build("buffer points by 500度", [make_input(points)], out_dir)
    assert info.value.code == "UNSUPPORTED_UNIT"

    plan = _build(
        None,
        [make_input(points, crs="EPSG:4526", geographic=False)],
        out_dir,
        goal={"kind": "buffer", "distance_m": 300},
    )
    assert plan["settings"]["distance_m"] == 300.0


def test_ambiguous_goal_and_mixed_intent_refused(inputs, out_dir):
    points, polygon = inputs
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build("please do something useful", [make_input(points)], out_dir)
    assert info.value.code == "AMBIGUOUS_GOAL"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer the points and run zonal statistics",
            [make_input(points), make_input(polygon, geometry="Polygon")],
            out_dir,
        )
    assert info.value.code == "AMBIGUOUS_GOAL"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            None,
            [make_input(points)],
            out_dir,
            goal={"kind": "teleport", "params": {}},
        )
    assert info.value.code == "UNSUPPORTED_GOAL"


def test_role_inference_refuses_unused_inputs_and_bad_indexes(inputs, out_dir):
    points, polygon = inputs
    zonal_raster = points.with_suffix(".tif")
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "zonal statistics",
            [
                make_input(zonal_raster, "raster", invalid=None, bands=1),
                make_input(polygon, geometry="Polygon"),
                make_input(points),
            ],
            out_dir,
        )
    assert info.value.code == "UNUSED_INPUTS"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "zonal statistics",
            [
                make_input(zonal_raster, "raster", invalid=None, bands=1),
                make_input(polygon, geometry="Polygon"),
            ],
            out_dir,
            options={"polygon_index": 0},
        )
    assert info.value.code == "ROLE_MISMATCH"


def test_explicit_settings_are_preserved(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "buffer and clip",
        [make_input(points), make_input(polygon, geometry="Polygon")],
        out_dir,
        goal={
            "kind": "proximity_clip",
            "params": {
                "distance_km": 0.75,
                "segments": 8,
                "dissolve": True,
                "feature_index": 0,
                "mask_index": 1,
            },
        },
    )
    buffer_step = next(
        step for step in plan["steps"] if step["action"] == "buffer_layer"
    )
    assert buffer_step["params"]["distance_m"] == 750.0
    assert buffer_step["params"]["segments"] == 8
    assert buffer_step["params"]["dissolve"] is True
    assert plan["settings"]["distance_m"] == 750.0


def test_zonal_explicit_statistics_band_and_prefix(inputs, out_dir):
    points, polygon = inputs
    raster = points.with_suffix(".tif")
    plan = _build(
        "zonal statistics",
        [
            make_input(raster, "raster", invalid=None, bands=3),
            make_input(polygon, geometry="Polygon"),
        ],
        out_dir,
        options={"statistics": "mean, max", "band": 2, "column_prefix": "s_"},
    )
    zonal = next(step for step in plan["steps"] if step["action"] == "zonal_statistics")
    assert zonal["params"]["statistics"] == ["mean", "max"]
    assert zonal["params"]["band"] == 2
    assert zonal["params"]["column_prefix"] == "s_"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "zonal statistics",
            [
                make_input(raster, "raster", invalid=None, bands=1),
                make_input(polygon, geometry="Polygon"),
            ],
            out_dir,
            options={"band": 3},
        )
    assert info.value.code == "INVALID_BAND"


def test_options_that_do_not_apply_are_refused(inputs, out_dir):
    points, polygon = inputs
    raster = points.with_suffix(".tif")
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "zonal statistics",
            [
                make_input(raster, "raster", invalid=None, bands=1),
                make_input(polygon, geometry="Polygon"),
            ],
            out_dir,
            options={"operation": "union"},
        )
    assert info.value.code == "OPTION_NOT_APPLICABLE"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer points by 1 km",
            [make_input(points)],
            out_dir,
            options={"fix_geometries": False, "auto_fix_geometries": True},
        )
    assert info.value.code == "CONFLICTING_SETTINGS"


def test_geographic_and_unresolvable_target_crs_are_refused(inputs, out_dir):
    points, polygon = inputs
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer points by 1 km",
            [make_input(points)],
            out_dir,
            options={"crs": "EPSG:4326"},
        )
    assert info.value.code == "GEOGRAPHIC_TARGET_CRS"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer points by 1 km",
            [make_input(points, crs="EPSG:4526", geographic=False)],
            out_dir,
            options={"crs": "not-a-crs"},
        )
    assert info.value.code == "INVALID_TARGET_CRS"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "clip points to a polygon",
            [
                make_input(points, crs="EPSG:4526", geographic=False, bbox_lonlat=None),
                make_input(
                    polygon, crs="EPSG:4527", geographic=False, bbox_lonlat=None
                ),
            ],
            out_dir,
        )
    assert info.value.code == "CRS_RECOMMENDATION_FAILED"

    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer points by 1 km",
            [make_input(points, crs="", geographic=None)],
            out_dir,
        )
    assert info.value.code == "MISSING_INPUT_CRS"


def test_step_budget_and_max_steps(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "buffer points by 1000米 and clip",
        [make_input(points), make_input(polygon, geometry="Polygon", invalid=1)],
        out_dir,
    )
    assert len(plan["steps"]) == 5
    with pytest.raises(planner.AnalysisPlanError) as info:
        _build(
            "buffer points by 1000米 and clip",
            [make_input(points), make_input(polygon, geometry="Polygon", invalid=1)],
            out_dir,
            max_steps=3,
        )
    assert info.value.code == "STEP_BUDGET_EXCEEDED"


def test_plan_is_json_safe_and_contains_delivery_contract_fields(inputs, out_dir):
    points, polygon = inputs
    plan = _build(
        "对多边形做1000米缓冲并叠加到研究区",
        [
            make_input(points, geometry="Polygon"),
            make_input(polygon, geometry="Polygon"),
        ],
        out_dir,
    )
    encoded = json.dumps(plan, ensure_ascii=False, allow_nan=False)
    decoded = json.loads(encoded)
    assert decoded["goal"]
    assert decoded["inputs"] == [str(points.resolve()), str(polygon.resolve())]
    assert isinstance(decoded["crs"], str)
    assert isinstance(decoded["steps"], list) and decoded["steps"]
    assert isinstance(decoded["warnings"], list)


# ---------------------------------------------------------------------------
# Delivery contract (pure)
# ---------------------------------------------------------------------------


def test_delivery_payload_contract_accepts_valid_and_rejects_broken(tmp_path):
    valid = {
        "quality": {"score": 1},
        "summary": "ok",
        "report_path": str(tmp_path / "report.md"),
        "map": None,
        "review_required": False,
    }
    assert validate_delivery_payload(valid, output_dir=str(tmp_path)) is None

    missing = dict(valid)
    del missing["quality"]
    error = validate_delivery_payload(missing)
    assert error["error"]["code"] == "DELIVERY_CONTRACT_INVALID"

    bad_bool = dict(valid, review_required="no")
    assert (
        validate_delivery_payload(bad_bool)["error"]["code"]
        == "DELIVERY_CONTRACT_INVALID"
    )

    bad_map = dict(valid, map=[])
    assert (
        validate_delivery_payload(bad_map)["error"]["code"]
        == "DELIVERY_CONTRACT_INVALID"
    )

    nan_value = dict(valid, quality={"score": float("nan")})
    assert (
        validate_delivery_payload(nan_value)["error"]["code"]
        == "DELIVERY_CONTRACT_INVALID"
    )

    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf8")
    inside_dir = tmp_path / "inside"
    inside_dir.mkdir()
    escape = dict(valid, report_path=str(outside))
    assert validate_delivery_payload(escape, output_dir=str(inside_dir))["error"][
        "code"
    ] == ("DELIVERY_OUTSIDE_OUTPUT_DIR")


def test_delivery_map_artifacts_must_stay_inside_output_dir(tmp_path):
    inside = tmp_path / "map.png"
    inside.write_text("x", encoding="utf8")
    outside = tmp_path / "outside.png"
    outside.write_text("x", encoding="utf8")
    payload = {
        "quality": {},
        "summary": "ok",
        "report_path": None,
        "map": {"png_path": str(outside)},
        "review_required": False,
    }
    error = validate_delivery_payload(payload, output_dir=str(inside.parent / "sub"))
    assert error["error"]["code"] == "DELIVERY_OUTSIDE_OUTPUT_DIR"
    payload["map"] = {"png_path": str(inside)}
    assert validate_delivery_payload(payload, output_dir=str(tmp_path)) is None


# ---------------------------------------------------------------------------
# Public workspace contract: still 17 MCP tools, server path pre-validation
# ---------------------------------------------------------------------------


class _RecordingBackend(QGISBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def execute(self, action, params):
        self.calls.append((action, params))
        return {"echo": action}

    def close(self):
        self.closed = True


def test_mcp_contract_stays_at_17_tools():
    server = create_server(backend_factory=lambda: _RecordingBackend())
    try:
        names = {tool.name for tool in server._tool_manager.list_tools()}
    finally:
        server._gismap_manager.close()
    assert len(names) == 17
    assert "analysis" not in names
    assert "run_qgis_algorithm" in names


def test_analysis_recipe_paths_checked_before_dispatch(tmp_path):
    backend = _RecordingBackend()
    server = create_server(backend_factory=lambda: backend)
    root = tmp_path / "inputs"
    out = tmp_path / "out"
    bundle = tmp_path / "recipe"
    nested = root / "subdir"
    for directory in (root, out, bundle, nested):
        directory.mkdir()
    source = root / "sample.geojson"
    source.write_text("{}", encoding="utf8")
    params = {
        "request": "buffer points by 500 m",
        "inputs": [str(source)],
        "output_dir": str(out),
        "recipe_dir": str(bundle),
        "recipe_input_root": str(root),
    }

    def call(**overrides):
        args = {
            "algorithm_id": "gismap:analysis",
            "parameters": {**params, **overrides},
        }
        _, data = asyncio.run(server.call_tool("run_qgis_algorithm", args))
        return data

    try:
        for invalid, code in (
            ({"recipe_dir": None}, "MISSING_PARAMETER"),
            ({"recipe_dir": False}, "INVALID_OUTPUT_DIR"),
            ({"recipe_dir": "relative"}, "OUTPUT_DIR_NOT_ABSOLUTE"),
            ({"recipe_dir": "https://example.invalid/a"}, "INVALID_OUTPUT_DIR"),
            ({"recipe_dir": str(tmp_path / "absent")}, "OUTPUT_DIR_NOT_FOUND"),
            ({"recipe_dir": str(root)}, "OUTPUT_DIR_NOT_EMPTY"),
            ({"recipe_dir": str(out)}, "OUTPUT_DIR_OVERLAPS_RECIPE"),
            ({"recipe_dir": str(bundle / ".." / "out")}, "OUTPUT_DIR_OVERLAPS_RECIPE"),
            ({"recipe_dir": str(nested)}, "OUTPUT_DIR_OVERLAPS_INPUT"),
            ({"output_dir": str(nested)}, "OUTPUT_DIR_OVERLAPS_INPUT"),
            ({"recipe_input_root": str(nested)}, "PATH_OUTSIDE_ROOT"),
            ({"recipe_input_root": str(source)}, "INVALID_INPUT_PATH"),
            ({"recipe_input_root": "relative"}, "INVALID_INPUT_PATH"),
            ({"recipe_input_root": 4}, "INVALID_INPUT_PATH"),
            ({"recipe_dr": str(bundle)}, "UNKNOWN_PARAMETER"),
        ):
            assert call(**invalid)["error"]["code"] == code, invalid
        assert not backend.calls
        assert not (tmp_path / "absent").exists()
        assert all(not list(folder.iterdir()) for folder in (out, bundle, nested))
        assert source.read_text(encoding="utf8") == "{}"

        assert call()["ok"]
        assert backend.calls[-1][1]["parameters"] == params
        del params["recipe_input_root"]
        assert call()["ok"]
        assert backend.calls[-1][1]["parameters"] == params
    finally:
        server._gismap_manager.close()


def test_public_analysis_path_protections_run_before_the_worker(tmp_path):
    backend = _RecordingBackend()
    server = create_server(backend_factory=lambda: backend)
    out = tmp_path / "out"
    out.mkdir()
    try:
        args = {
            "algorithm_id": "gismap:analysis",
            "parameters": {
                "request": "buffer points by 1 km",
                "inputs": ["relative.geojson"],
                "output_dir": str(out),
            },
        }
        _content, result = asyncio.run(server.call_tool("run_qgis_algorithm", args))
        assert result["ok"] is False
        assert result["error"]["code"] == "INPUT_PATH_NOT_ABSOLUTE"
        assert backend.calls == []

        source = tmp_path / "points.geojson"
        source.write_text("{}", encoding="utf8")
        dirty = tmp_path / "dirty"
        dirty.mkdir()
        (dirty / "old.gpkg").write_text("x", encoding="utf8")
        args["parameters"] = {
            "request": "buffer points by 1 km",
            "inputs": [str(source)],
            "output_dir": str(dirty),
        }
        _content, result = asyncio.run(server.call_tool("run_qgis_algorithm", args))
        assert result["error"]["code"] == "OUTPUT_DIR_NOT_EMPTY"
        assert backend.calls == []

        args["parameters"] = {
            "request": "buffer points by 1 km",
            "inputs": [str(source)],
            "output_dir": str(out),
            "output_path": str(out / "x.gpkg"),
        }
        _content, result = asyncio.run(server.call_tool("run_qgis_algorithm", args))
        assert result["error"]["code"] == "INVALID_PARAMETER"
        assert backend.calls == []
    finally:
        server._gismap_manager.close()
