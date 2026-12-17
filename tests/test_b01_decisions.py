"""Pure unit tests for 0.9.0 B01 traceable versioned decision records."""

from __future__ import annotations

import json
from pathlib import Path


from gismap_mcp.qgis_worker import analysis_decisions as decisions
from gismap_mcp.qgis_worker import analysis_delivery as delivery
from gismap_mcp.qgis_worker import analysis_engine as engine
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
        "feature_count": 3,
        "fields": [{"name": "id"}],
    }
    if bands is not None:
        data["band_count"] = bands
    return data


def test_plan_decisions_cover_sources_versions_and_not_executed_status(tmp_path):
    pts = tmp_path / "pts.geojson"
    poly = tmp_path / "poly.geojson"
    pts.write_text("{}", encoding="utf8")
    poly.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    plan = planner.build_plan(
        request="buffer points by 0.5 km and clip to polygon",
        goal=None,
        inputs=[_make_input(pts), _make_input(poly, geometry="Polygon", invalid=2)],
        output_dir=str(out_dir),
        options={},
    )
    bundle = plan["decision_records"]
    assert bundle["schema_version"] == decisions.DECISION_SCHEMA_VERSION
    assert bundle["rule_version"] == decisions.DECISION_RULE_VERSION
    assert len(bundle["context_fingerprint"]) == 64
    assert bundle["plan_vs_actual"]["mode"] == "plan"
    assert bundle["plan_vs_actual"]["executed_all_planned"] is False
    assert bundle["summary_counts"]["not_executed_steps"] == len(plan["steps"])
    assert bundle["summary_counts"]["completed_steps"] == 0

    for rec in bundle["records"]:
        assert rec["source"] in decisions.DECISION_SOURCES
        assert rec["step_id"]

    by_id = {r["decision_id"]: r for r in bundle["records"]}
    assert by_id["dec_target_crs"]["source"] == "rule_recommended"
    assert by_id["dec_target_crs"]["planned"] == "EPSG:4526"
    assert by_id["dec_buffer_distance"]["source"] == "user_declared"
    assert by_id["dec_buffer_distance"]["planned"] == {
        "value": 500.0,
        "unit": "metres",
    }
    assert by_id["dec_upstream_0"]["source"] == "unknown"
    assert by_id["dec_upstream_0"]["verification_required"] is True
    assert list(out_dir.iterdir()) == []


def test_explicit_crs_resampling_and_upstream_are_user_declared(tmp_path):
    ras = tmp_path / "dem.tif"
    ras.write_text("x", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    plan = planner.build_plan(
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
    by_id = {r["decision_id"]: r for r in plan["decision_records"]["records"]}
    assert by_id["dec_target_crs"]["source"] == "user_declared"
    assert by_id["dec_target_crs"]["planned"] == "EPSG:32649"
    res_rec = next(
        r for r in plan["decision_records"]["records"] if r["category"] == "resampling"
    )
    assert res_rec["source"] == "user_declared"
    assert res_rec["planned"] == "bilinear"
    assert by_id["dec_upstream_0"]["source"] == "user_declared"
    assert by_id["dec_raster_unit_0"]["source"] == "user_declared"
    assert by_id["dec_raster_unit_0"]["planned"] == "metres"


def test_reuse_refuses_missing_evidence_and_context_changes(tmp_path):
    assert decisions.compare_decision_contexts({}, {})["reusable"] is False
    empty_res = decisions.compare_decision_contexts(
        {"rule_version": "1"}, {"rule_version": "1"}
    )
    assert empty_res["reusable"] is False
    assert "missing_current_extent_lonlat" in empty_res["mismatches"]

    ok_empty, reasons_empty = decisions.can_reuse_decision({"applicable_when": {}}, {})
    assert ok_empty is False
    assert "missing_applicability_bounds" in reasons_empty

    pts = tmp_path / "pts.geojson"
    pts.write_text("{}", encoding="utf8")
    ras = tmp_path / "dem.tif"
    ras.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    plan_cs = planner.build_plan(
        request="buffer points by 500 m",
        goal=None,
        inputs=[_make_input(pts, bbox_lonlat=(112.8, 28.0, 113.2, 28.3))],
        output_dir=str(out_dir),
    )
    ctx_cs = plan_cs["decision_records"]["applicability"]
    assert decisions.compare_decision_contexts(ctx_cs, ctx_cs)["reusable"] is True

    # Missing extent in current context -> refuse reuse
    ctx_no_ext = {**ctx_cs, "extent_lonlat": None}
    assert decisions.compare_decision_contexts(ctx_cs, ctx_no_ext)["reusable"] is False

    # Extent changed (Changsha -> Kunming) -> refuse reuse
    plan_km = planner.build_plan(
        request="buffer points by 500 m",
        goal=None,
        inputs=[_make_input(pts, bbox_lonlat=(102.6, 24.9, 102.9, 25.2))],
        output_dir=str(out_dir),
    )
    ctx_km = plan_km["decision_records"]["applicability"]
    res_ext = decisions.compare_decision_contexts(ctx_cs, ctx_km)
    assert res_ext["reusable"] is False
    assert "extent_lonlat_changed" in res_ext["mismatches"]

    crs_rec = next(
        r
        for r in plan_cs["decision_records"]["records"]
        if r["decision_id"] == "dec_target_crs"
    )
    ok_km, reasons_km = decisions.can_reuse_decision(crs_rec, ctx_km)
    assert ok_km is False
    assert "extent_lonlat_changed" in reasons_km

    # Units changed only -> refuse reuse in both helpers
    ctx_units_changed = {
        **ctx_cs,
        "units": {"distance": "kilometres", "crs": ctx_cs["target_crs"]},
    }
    res_units = decisions.compare_decision_contexts(ctx_cs, ctx_units_changed)
    assert res_units["reusable"] is False
    assert "units_changed" in res_units["mismatches"]
    ok_units, reasons_units = decisions.can_reuse_decision(crs_rec, ctx_units_changed)
    assert ok_units is False
    assert "units_changed" in reasons_units

    # Data type changed only (vector -> raster) -> refuse reuse
    plan_ras = planner.build_plan(
        request="reproject raster",
        goal=None,
        inputs=[
            _make_input(
                ras,
                layer_type="raster",
                invalid=None,
                bands=1,
                bbox_lonlat=(112.8, 28.0, 113.2, 28.3),
            )
        ],
        output_dir=str(out_dir),
    )
    ctx_ras = plan_ras["decision_records"]["applicability"]
    res_type = decisions.compare_decision_contexts(ctx_cs, ctx_ras)
    assert res_type["reusable"] is False
    assert any(
        "data_type_changed" in m or "goal_kind_changed" in m
        for m in res_type["mismatches"]
    )

    cls_rec = next(
        r
        for r in plan_cs["decision_records"]["records"]
        if r["decision_id"] == "dec_map_classification"
    )
    ok_type, reasons_type = decisions.can_reuse_decision(cls_rec, ctx_ras)
    assert ok_type is False
    assert "data_semantics_changed" in reasons_type


def test_empty_plan_never_marked_all_executed(tmp_path):
    bundle = decisions.finalize_decision_records(
        {"goal": "empty", "inputs": [], "crs": "EPSG:4526", "steps": []},
        results=[],
        mode="execute",
    )
    assert bundle["plan_vs_actual"]["planned_step_count"] == 0
    assert bundle["plan_vs_actual"]["executed_all_planned"] is False


def test_failure_and_unexecuted_steps_are_not_marked_completed(tmp_path):
    pts = tmp_path / "pts.geojson"
    poly = tmp_path / "poly.geojson"
    pts.write_text("{}", encoding="utf8")
    poly.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    plan = planner.build_plan(
        request="buffer points by 500 m and clip",
        goal=None,
        inputs=[_make_input(pts), _make_input(poly, geometry="Polygon")],
        output_dir=str(out_dir),
    )
    steps = plan["steps"]
    assert len(steps) == 4
    first_ev = decisions.build_step_execution_event(
        steps[0],
        {"algorithm": {"id": "gismap:pyogrio_reproject", "elapsed_seconds": 0.01}},
        path=steps[0]["params"]["output_path"],
        metrics={"target_crs": "EPSG:4526"},
        warnings=[],
    )
    all_events = decisions.build_failure_execution_events(
        plan,
        [first_ev],
        failed_step_id=steps[1]["id"],
        code="STEP_FAILED",
        message="boom",
    )
    bundle = decisions.finalize_decision_records(
        plan,
        execution_events=all_events,
        results=[
            {
                "id": steps[0]["id"],
                "action": steps[0]["action"],
                "path": steps[0]["params"]["output_path"],
            }
        ],
        failure={
            "error": {
                "code": "STEP_FAILED",
                "message": "boom",
                "details": {"step_id": steps[1]["id"]},
            }
        },
        mode="failed",
    )
    pva = bundle["plan_vs_actual"]
    assert pva["executed_all_planned"] is False
    assert pva["executed_step_count"] == 1
    assert pva["failed_step_count"] == 1
    assert pva["not_executed_step_count"] == 2
    statuses = {s["step_id"]: s["status"] for s in pva["step_diffs"]}
    assert statuses[steps[0]["id"]] == "completed"
    assert statuses[steps[1]["id"]] == "failed"
    assert statuses[steps[2]["id"]] == "not_executed"
    assert statuses[steps[3]["id"]] == "not_executed"


def test_reconcile_fallback_alignment_repair_and_classification(tmp_path):
    poly = tmp_path / "poly.geojson"
    ras = tmp_path / "dem.tif"
    poly.write_text("{}", encoding="utf8")
    ras.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    plan = planner.build_plan(
        request="zonal statistics of mean raster value per polygon",
        goal=None,
        inputs=[
            _make_input(poly, geometry="Polygon", crs="EPSG:4526", geographic=False),
            _make_input(
                ras,
                layer_type="raster",
                crs="EPSG:4526",
                geographic=False,
                invalid=None,
                bands=1,
            ),
        ],
        output_dir=str(out_dir),
        options={
            "style": {
                "renderer": "graduated",
                "field": "z_mean",
                "mode": "quantile",
                "classes": 5,
            }
        },
    )
    zonal_step = plan["steps"][0]
    ev = decisions.build_step_execution_event(
        zonal_step,
        {
            "algorithm": {"id": "native:zonalstatisticsfb", "elapsed_seconds": 0.2},
            "acceleration": {
                "turbo_enabled": True,
                "turbo_applicable": True,
                "used_turbo": False,
                "fallback_occurred": True,
                "fallback_reason": "crs_mismatch_or_unrasterizable_zones",
            },
            "raster_alignment": {
                "changed": True,
                "algorithm_id": "gdal:warpreproject",
                "resampling": "nearest",
            },
            "geometry_reports": [
                {
                    "label": "input",
                    "checked": True,
                    "invalid_before": 1,
                    "invalid_after": 0,
                    "repaired": True,
                    "fix_algorithm": "native:fixgeometries",
                }
            ],
        },
        path=zonal_step["params"]["output_path"],
        metrics={"feature_count": 3},
        warnings=[],
    )
    map_report = {
        "ok": True,
        "style_plan": {
            "source": "user_declared",
            "reason": "Explicit style",
            "style": {
                "renderer": "graduated",
                "field": "z_mean",
                "mode": "quantile",
                "classes": 5,
            },
        },
        "layer_styles": [
            {
                "name": "zonal",
                "layer_type": "vector",
                "style": {
                    "renderer": "graduated",
                    "field": "z_mean",
                    "mode": "quantile",
                    "classes": 3,
                    "breaks": [1.0, 2.0, 3.0, 4.0],
                },
            }
        ],
    }
    bundle = decisions.finalize_decision_records(
        plan, execution_events=[ev], map_report=map_report, mode="execute"
    )
    cats = {r["category"]: r for r in bundle["records"]}
    assert "acceleration_fallback" in cats
    assert cats["acceleration_fallback"]["diverged"] is True
    assert "raster_alignment" in cats
    assert cats["raster_alignment"]["diverged"] is True
    assert "geometry_repair" in cats
    assert cats["geometry_repair"]["diverged"] is True
    cls_rec = cats["classification"]
    assert cls_rec["diverged"] is True
    assert cls_rec["planned"]["classes"] == 5
    assert cls_rec["actual"]["classes"] == 3
    assert cls_rec["source"] == "user_declared"
    assert cls_rec["actual_source"] == "actual_execution"


def test_mcp_response_does_not_duplicate_full_decision_records(tmp_path, monkeypatch):
    pts = tmp_path / "pts.geojson"
    pts.write_text("{}", encoding="utf8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    out_file = out_dir / "01_buffer.gpkg"

    def fake_inspect(path):
        return _make_input(Path(path), crs="EPSG:4526", geographic=False)

    def fake_validate(plan):
        plan["crs_details"] = {"authid": "EPSG:4526", "map_units": "meters"}

    def fake_execute(plan, *, output_dir, input_paths):
        out_file.write_text("gpkg", encoding="utf8")
        step = plan["steps"][0]
        ev = decisions.build_step_execution_event(
            step,
            {
                "output_path": str(out_file),
                "distance_m": 500.0,
                "distance_unit": "meters",
                "algorithm": {"id": "gismap:shapely_buffer", "elapsed_seconds": 0.01},
            },
            path=str(out_file),
            metrics={"distance_m": 500.0, "distance_unit": "meters"},
            warnings=[],
        )
        return (
            [
                {
                    "id": step["id"],
                    "action": step["action"],
                    "path": str(out_file),
                    "metrics": {"distance_m": 500.0},
                }
            ],
            [],
            [ev],
        )

    def fake_deliver(
        *, output_dir, plan, results, make_map=False, execution_events=None
    ):
        audit_path = Path(output_dir) / "analysis_audit.json"
        report_path = Path(output_dir) / "analysis_report.md"
        bundle = decisions.finalize_decision_records(
            plan, execution_events=execution_events, results=results, mode="execute"
        )
        summary = {
            "headline": "ok",
            "audit_path": str(audit_path),
            "decision_summary": decisions.summarize_decision_bundle(
                bundle, audit_path=str(audit_path)
            ),
        }
        audit_plan = {k: v for k, v in plan.items() if k != "decision_records"}
        audit_path.write_text(
            json.dumps(
                {
                    "schema_version": "11.0",
                    "plan": audit_plan,
                    "decision_records": bundle,
                }
            ),
            encoding="utf8",
        )
        report_path.write_text("# ok\n", encoding="utf8")
        return {
            "quality": {"ok": True, "verdict": "pass"},
            "summary": summary,
            "report_path": str(report_path),
            "map": None,
            "review_required": False,
        }

    monkeypatch.setattr(engine, "_inspect_input", fake_inspect)
    monkeypatch.setattr(engine, "_validate_target_crs", fake_validate)
    monkeypatch.setattr(engine, "_execute_plan", fake_execute)
    monkeypatch.setattr(delivery, "deliver_analysis", fake_deliver)

    res = engine.run_analysis(
        {
            "request": "buffer points by 500 m",
            "inputs": [str(pts)],
            "output_dir": str(out_dir),
        }
    )
    assert res["ok"] is True
    assert "decision_records" not in res["plan"]
    assert "decision_records" not in res
    assert res["audit_path"] == str(out_dir / "analysis_audit.json")
    assert res["summary"]["decision_summary"]["executed_all_planned"] is True
    audit = json.loads((out_dir / "analysis_audit.json").read_text(encoding="utf8"))
    assert "decision_records" not in audit["plan"]
    assert (
        audit["decision_records"]["schema_version"] == decisions.DECISION_SCHEMA_VERSION
    )
