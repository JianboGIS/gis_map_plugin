"""Pure unit tests for 0.9.0 B02 bilingual Methods drafts and Mermaid graphs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gismap_mcp.qgis_worker import analysis_decisions as decisions
from gismap_mcp.qgis_worker import analysis_delivery as delivery
from gismap_mcp.qgis_worker import analysis_mermaid as mermaid
from gismap_mcp.qgis_worker import analysis_methods as methods
from gismap_mcp.qgis_worker import analysis_planner as planner


def _make_input(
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
        "feature_count": 4,
        "fields": [{"name": "id"}],
    }
    if bands is not None:
        data["band_count"] = bands
    return data


def _build_completed_events(plan: dict, *, runtime_repair: bool = False) -> list[dict]:
    events: list[dict] = []
    for step in plan["steps"]:
        action = step["action"]
        out_path = step["params"]["output_path"]
        algo = {
            "reproject_layer": "gismap:pyogrio_reproject",
            "fix_geometries": "native:fixgeometries",
            "buffer_layer": "gismap:shapely_buffer",
            "clip_layer": "gismap:shapely_clip",
        }.get(action, action)
        res_payload: dict = {"algorithm": {"id": algo, "elapsed_seconds": 0.02}}
        if action == "buffer_layer":
            res_payload.update({"distance_m": 500.0, "distance_unit": "meters"})
        if action == "fix_geometries":
            res_payload.update(
                {
                    "invalid_geometries_before": 2,
                    "invalid_geometries_after": 0,
                    "repaired_count": 2,
                }
            )
        if runtime_repair and action == "clip_layer":
            res_payload["geometry_reports"] = [
                {
                    "label": "clip_mask",
                    "checked": True,
                    "invalid_before": 1,
                    "invalid_after": 0,
                    "repaired": True,
                    "repaired_count": 1,
                    "fix_algorithm": "native:fixgeometries",
                }
            ]
        events.append(
            decisions.build_step_execution_event(
                step,
                res_payload,
                path=out_path,
                metrics={"feature_count": 4},
                warnings=[],
            )
        )
    return events


def test_four_mermaid_topologies_and_no_false_sequential_edges(tmp_path):
    pts = tmp_path / "pts.geojson"
    poly = tmp_path / "poly.geojson"
    pts.write_text("{}", encoding="utf8")
    poly.write_text("{}", encoding="utf8")

    # 1) Serial pipeline: reproject_features -> buffer
    out_serial = tmp_path / "serial"
    out_serial.mkdir()
    serial_plan = planner.build_plan(
        request="buffer points by 500 m",
        goal=None,
        inputs=[_make_input(pts)],
        output_dir=str(out_serial),
        options={"crs": "EPSG:32649", "upstream": {"resampling": "none"}},
    )
    serial_events = _build_completed_events(serial_plan)
    serial_bundle = methods.generate_methods_bundle(
        plan=serial_plan,
        execution_events=serial_events,
        output_dir=str(out_serial),
    )
    assert serial_bundle["mermaid_validation"]["valid"] is True
    assert "serial" in serial_bundle["patterns"]
    assert not mermaid.has_local_absolute_path(serial_bundle["mermaid"])

    # 2) Two-branch convergence: pts -> reproject_features -> buffer -> clip
    #    and poly -> reproject_mask -> clip (NO edge between reproject_features
    #    and reproject_mask, NO edge between reproject_mask and buffer!)
    out_branch = tmp_path / "branch"
    out_branch.mkdir()
    branch_plan = planner.build_plan(
        request="buffer points by 500 m and clip",
        goal=None,
        inputs=[_make_input(pts), _make_input(poly, geometry="Polygon", invalid=0)],
        output_dir=str(out_branch),
    )
    branch_events = _build_completed_events(branch_plan)
    branch_bundle = methods.generate_methods_bundle(
        plan=branch_plan,
        execution_events=branch_events,
        output_dir=str(out_branch),
    )
    val_branch = branch_bundle["mermaid_validation"]
    assert val_branch["valid"] is True
    assert "branch_convergence" in branch_bundle["patterns"]
    edges = set(val_branch["edges"])
    assert ("reproject_features", "buffer") in edges
    assert ("buffer", "clip") in edges
    assert ("reproject_mask", "clip") in edges
    assert ("reproject_features", "reproject_mask") not in edges
    assert ("reproject_mask", "buffer") not in edges
    assert not mermaid.has_local_absolute_path(branch_bundle["mermaid"])

    # 3) Auto-repair: planned fix_geometries step AND runtime implicit repair
    out_repair = tmp_path / "repair"
    out_repair.mkdir()
    repair_plan = planner.build_plan(
        request="buffer points by 500 m and clip",
        goal=None,
        inputs=[_make_input(pts), _make_input(poly, geometry="Polygon", invalid=2)],
        output_dir=str(out_repair),
    )
    repair_events = _build_completed_events(repair_plan)
    repair_bundle = methods.generate_methods_bundle(
        plan=repair_plan,
        execution_events=repair_events,
        output_dir=str(out_repair),
    )
    assert repair_bundle["mermaid_validation"]["valid"] is True
    assert "auto_repair" in repair_bundle["patterns"]
    assert "branch_convergence" in repair_bundle["patterns"]
    assert "class fix_mask repair" in repair_bundle["mermaid"]

    rt_bundle = methods.generate_methods_bundle(
        plan=branch_plan,
        execution_events=_build_completed_events(branch_plan, runtime_repair=True),
        output_dir=str(out_branch),
    )
    assert rt_bundle["mermaid_validation"]["valid"] is True
    assert "auto_repair" in rt_bundle["patterns"]
    assert "repair_clip" in rt_bundle["mermaid"]

    # 4) Failure-abort mid-pipeline (step 0 completed, step 1 failed, steps 2-3 skipped)
    steps = branch_plan["steps"]
    fail_events = decisions.build_failure_execution_events(
        branch_plan,
        [branch_events[0]],
        failed_step_id=steps[1]["id"],
        code="STEP_FAILED",
        message=f"failed reading {poly}",
    )
    fail_bundle = methods.generate_methods_bundle(
        plan=branch_plan,
        decision_records=decisions.finalize_decision_records(
            branch_plan,
            execution_events=fail_events,
            failure={
                "error": {
                    "code": "STEP_FAILED",
                    "message": f"failed reading {poly}",
                    "details": {"step_id": steps[1]["id"]},
                }
            },
            mode="failed",
        ),
        error={
            "error": {
                "code": "STEP_FAILED",
                "message": f"failed reading {poly}",
                "details": {"step_id": steps[1]["id"]},
            }
        },
        output_dir=str(out_branch),
    )
    assert fail_bundle["mermaid_validation"]["valid"] is True
    assert "failure_abort" in fail_bundle["patterns"]
    assert "-.->" in fail_bundle["mermaid"]
    assert f"class {steps[1]['id']} failed" in fail_bundle["mermaid"]
    assert "skipped" in fail_bundle["mermaid"]
    assert not mermaid.has_local_absolute_path(fail_bundle["standalone_failure_report"])


def test_offline_mermaid_parser_rejects_invalid_and_leaked_graphs():
    assert mermaid.parse_and_validate_mermaid("")["valid"] is False
    bad_hdr = mermaid.parse_and_validate_mermaid("sequenceDiagram\nA->>B: hi")
    assert bad_hdr["valid"] is False

    cycle_src = (
        "flowchart TD\n"
        '    a["A"]\n'
        '    b["B"]\n'
        "    a --> b\n"
        "    b --> a\n"
    )
    cycle_res = mermaid.parse_and_validate_mermaid(cycle_src)
    assert cycle_res["valid"] is False
    assert cycle_res["has_cycle"] is True

    leaked_src = (
        "flowchart TD\n"
        '    a["C:\\Users\\alice\\secret.gpkg"]\n'
        '    b["done"]\n'
        "    a --> b\n"
    )
    leaked_res = mermaid.parse_and_validate_mermaid(leaked_src)
    assert leaked_res["valid"] is False
    assert leaked_res["leaked_paths"]

    undeclared = mermaid.parse_and_validate_mermaid(
        'flowchart TD\n    a["A"]\n    a --> missing_node\n'
    )
    assert undeclared["valid"] is False


def test_methods_distinguish_unknown_declared_recommended_and_execution(tmp_path):
    ras = tmp_path / "dem.tif"
    ras.write_text("x", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Unknown upstream + rule-recommended CRS + plan-only
    plan_unk = planner.build_plan(
        request="reproject raster",
        goal=None,
        inputs=[_make_input(ras, layer_type="raster", invalid=None, bands=1)],
        output_dir=str(out_dir),
    )
    bundle_plan_only = methods.generate_methods_bundle(
        {"mode": "plan", "ok": True, "plan": plan_unk}, output_dir=str(out_dir)
    )
    assert "plan-only" in bundle_plan_only["methods_zh"]
    assert "Plan-only" in bundle_plan_only["methods_en"]
    assert "未执行" in bundle_plan_only["methods_zh"]
    assert "not executed" in bundle_plan_only["methods_en"]
    assert "未知" in bundle_plan_only["methods_zh"]
    assert "unknown" in bundle_plan_only["methods_en"]
    assert "dec_upstream_0" in bundle_plan_only["checklist_zh"]
    assert "dec_raster_unit_0" in bundle_plan_only["checklist_zh"]
    assert "None" not in bundle_plan_only["methods_zh"]
    assert "None" not in bundle_plan_only["methods_en"]
    assert list(out_dir.iterdir()) == []

    # User-declared upstream + explicit CRS + actual execution with bilinear
    plan_decl = planner.build_plan(
        request="reproject raster",
        goal=None,
        inputs=[_make_input(ras, layer_type="raster", invalid=None, bands=1)],
        output_dir=str(out_dir),
        options={
            "crs": "EPSG:32649",
            "resampling": "bilinear",
            "upstream": {"resampling": "cubic", "value_unit": "metres"},
        },
    )
    step = plan_decl["steps"][0]
    ev = decisions.build_step_execution_event(
        step,
        {
            "algorithm": {"id": "gdal:warpreproject", "elapsed_seconds": 0.1},
            "resampling": "bilinear",
            "target_crs": "EPSG:32649",
        },
        path=step["params"]["output_path"],
        metrics={"target_crs": "EPSG:32649"},
        warnings=[],
    )
    bundle_decl = methods.generate_methods_bundle(
        plan=plan_decl, execution_events=[ev], output_dir=str(out_dir)
    )
    zh = bundle_decl["methods_zh"]
    en = bundle_decl["methods_en"]
    assert "用户声明" in zh and "caller-declared" in en
    assert "gdal:warpreproject" in zh and "gdal:warpreproject" in en
    assert "bilinear" in zh and "bilinear" in en
    assert "EPSG:32649" in zh and "EPSG:32649" in en
    assert f"[step:{step['id']}" in zh and f"[step:{step['id']}" in en
    assert "[step:plan:target_crs" in zh and "[step:plan:target_crs" in en
    assert "None" not in zh and "None" not in en
    assert not mermaid.has_local_absolute_path(zh)
    assert not mermaid.has_local_absolute_path(en)


def test_arbitrary_input_escaping_and_zero_path_leakage(tmp_path):
    weird_in = tmp_path / "my 'bad' [v1] (test) #1.geojson"
    weird_in.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "escape_out"
    out_dir.mkdir()
    out_file = out_dir / "01_step.gpkg"
    plan = {
        "goal": (
            'Analyze "quotes" | pipes & <script>alert(1)</script> --> '
            r"C:\Users\secret\folder\private.shp"
        ),
        "inputs": [str(weird_in)],
        "crs": "EPSG:4526",
        "steps": [
            {
                "id": "end",
                "action": "buffer_layer",
                "params": {
                    "input_path": str(weird_in),
                    "distance_m": 500.0,
                    "output_path": str(out_file),
                },
            },
            {
                "id": "class",
                "action": "clip_layer",
                "params": {
                    "input_path": str(out_file),
                    "output_path": str(out_dir / "02_clip.gpkg"),
                },
            },
        ],
        "warnings": [],
    }
    fail_payload = {
        "ok": False,
        "plan": plan,
        "results": [],
        "error": {
            "code": "INVALID_GEOMETRY",
            "message": (
                r'Failure in \\server\share\hidden.gpkg and /home/alice/x.tif: '
                '"bad" --> <tag>'
            ),
            "details": {"step_id": "class"},
        },
        "output_dir": str(out_dir),
    }
    bundle = methods.generate_methods_bundle(fail_payload, output_dir=str(out_dir))
    assert bundle["mermaid_validation"]["valid"] is True
    for key in ("mermaid", "methods_zh", "methods_en", "standalone_failure_report"):
        text = bundle[key]
        assert not mermaid.has_local_absolute_path(text), (key, text)
        assert "None" not in text
        assert str(tmp_path) not in text
        assert "secret" not in text
        assert "alice" not in text

    res = delivery.deliver_failure_methods(
        output_dir=str(out_dir), failure_payload=fail_payload
    )
    assert res["ok"] is True
    assert (out_dir / "workflow.mmd").is_file()
    assert (out_dir / "methods_zh.md").is_file()
    assert (out_dir / "methods_en.md").is_file()
    assert (out_dir / "failure_methods_report.md").is_file()
    with pytest.raises(delivery.DeliveryError) as excinfo:
        delivery.deliver_failure_methods(
            output_dir=str(out_dir), failure_payload=fail_payload
        )
    assert excinfo.value.code == "OUTPUT_EXISTS"


def test_deliver_analysis_writes_b02_artifacts_and_keeps_mcp_compact(
    tmp_path, monkeypatch
):
    src = tmp_path / "pts.geojson"
    src.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "deliver_out"
    out_dir.mkdir()
    out_file = out_dir / "01_buffer.gpkg"
    out_file.write_text("gpkg", encoding="utf8")

    plan = {
        "goal": "Compact delivery test",
        "inputs": [str(src)],
        "crs": "EPSG:4526",
        "steps": [
            {
                "id": "buffer",
                "action": "buffer_layer",
                "params": {
                    "input_path": str(src),
                    "distance_m": 500.0,
                    "output_path": str(out_file),
                },
            }
        ],
        "warnings": [],
    }
    results = [
        {
            "id": "buffer",
            "action": "buffer_layer",
            "path": str(out_file),
            "metrics": {"feature_count": 2, "distance_m": 500.0},
        }
    ]
    fake_qa = {
        "checks": [delivery._check("ok", "pass", "ok", requires_review=False)],
        "results": [
            {
                "id": "buffer",
                "readable": True,
                "layer_type": "vector",
                "feature_count": 2,
                "geometry_type": "Polygon",
                "crs": {"authid": "EPSG:4526", "valid": True},
                "geometry": {
                    "null": 0,
                    "empty": 0,
                    "invalid": 0,
                    "checked": 2,
                    "total_area": 1000.0,
                    "area_unit": "平方米",
                },
                "fields": [],
                "warnings": [],
            }
        ],
    }
    import gismap_mcp.qgis_worker.analysis_qa as qa_mod

    monkeypatch.setattr(qa_mod, "qa_results", lambda p, r: fake_qa)
    payload = delivery.deliver_analysis(
        output_dir=str(out_dir), plan=plan, results=results, make_map=False
    )
    assert set(payload) == {
        "quality",
        "summary",
        "report_path",
        "map",
        "review_required",
    }
    # MCP payload must not embed full Methods or Mermaid text.
    payload_bytes = json.dumps(payload, ensure_ascii=False)
    assert "```mermaid" not in payload_bytes
    assert "English Methods" not in payload_bytes

    report = Path(payload["report_path"]).read_text(encoding="utf8")
    assert "### 3.2 工作流依赖图（Mermaid）" in report
    assert "### 3.4 方法草稿（中文 Methods）" in report
    assert "### 3.5 方法草稿（English Methods）" in report
    assert "### 3.6 人工待确认清单" in report
    assert "None" not in report
    for fname in ("workflow.mmd", "methods_zh.md", "methods_en.md"):
        content = (out_dir / fname).read_text(encoding="utf8")
        assert not mermaid.has_local_absolute_path(content)
        assert "None" not in content
    audit = json.loads((out_dir / "analysis_audit.json").read_text(encoding="utf8"))
    assert audit["methods_artifacts"]["mermaid_validation"]["valid"] is True
