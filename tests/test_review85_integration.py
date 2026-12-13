"""Phase 8.5 integration and regression tests.

Covers the wiring of ``gismap_mcp.review85.assess_layout`` into:
- ``cartography_review`` (element/label collection, coverage, flagged items)
- ``layout_export`` / ``export_map`` diagnostics
- ``quality_loop`` bounded automatic correction, locked options, original
  preservation, regression guards (including capped >200 collision_count),
  and no-data-change guarantees
- ``render_budget`` compact summaries and ``vision`` diagnostics
- Real QGIS headless smoke test (``@pytest.mark.integration``)
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from PIL import Image
import pytest

from gismap_mcp import review85, vision
from gismap_mcp.qgis_worker import (
    cartography_review,
    print_quality,
    quality_loop,
    render_budget,
    render_plan,
    turbo,
    visual_review,
)
from gismap_mcp.server import create_server
from gismap_mcp.utils.presets import load_presets


# ---------------------------------------------------------------------------
# 1. Real review85 contract wiring via cartography_review.assess_collected_layout
# ---------------------------------------------------------------------------


def test_assess_collected_layout_uses_real_review85_contract():
    page_mm = [180.0, 140.0]
    clean_items = [
        {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 18.0, 160.0, 95.0]},
        {"id": "title:0", "kind": "title", "bbox_mm": [30.0, 4.0, 120.0, 9.0]},
        {"id": "legend:0", "kind": "legend", "bbox_mm": [20.0, 118.0, 140.0, 16.0]},
        {"id": "scale:0", "kind": "scale", "bbox_mm": [14.0, 102.0, 32.0, 7.0]},
        {"id": "north:0", "kind": "north", "bbox_mm": [158.0, 22.0, 8.0, 8.0]},
        {
            "id": "inset:Locator",
            "kind": "inset",
            "bbox_mm": [125.0, 22.0, 24.0, 24.0],
            "parent_id": "map:0",
        },
        {
            "id": "label:map:0:0",
            "kind": "label",
            "bbox_mm": [50.0, 50.0, 18.0, 5.0],
            "parent_id": "map:0",
        },
        # Label inside inset is a child of inset: intentional overlap ignored.
        {
            "id": "label:inset:Locator:0",
            "kind": "label",
            "bbox_mm": [130.0, 30.0, 8.0, 4.0],
            "parent_id": "inset:Locator",
        },
        # Touching within 0.05 mm tolerance is NOT a collision.
        {
            "id": "label:map:0:1",
            "kind": "label",
            "bbox_mm": [67.97, 50.0, 15.0, 5.0],
            "parent_id": "map:0",
        },
    ]
    clean = cartography_review.assess_collected_layout(
        clean_items,
        page_mm,
        missing_labels=0,
        coverage={"layout_items": True, "text_bounds": True, "map_labels": True},
    )
    assert clean["available"] is True
    assert clean["score"] == 100.0
    assert clean["collision_count"] == 0
    assert clean["collisions"] == []
    assert clean["collisions_truncated"] is False
    assert clean["overflow"] == []
    assert clean["missing_labels"] == 0
    assert clean["tolerance_mm"] == review85.TOUCH_TOLERANCE_MM == 0.05
    assert clean["flagged_items"] == {}
    assert clean["item_kinds"]["map"] == 1
    assert clean["item_kinds"]["inset"] == 1
    assert clean["item_kinds"]["label"] == 3
    # Verify full JSON serializability.
    json.dumps(clean)

    # Real overlap (>0.05 mm) + overflow + missing labels.
    dirty_items = list(clean_items) + [
        {
            "id": "label:map:0:2",
            "kind": "label",
            "bbox_mm": [14.0, 102.0, 12.0, 6.0],
            "parent_id": "map:0",
        },
        {"id": "text:footer", "kind": "text", "bbox_mm": [165.0, 136.0, 22.0, 6.0]},
    ]
    dirty = cartography_review.assess_collected_layout(
        dirty_items,
        page_mm,
        missing_labels=2,
        item_meta={"label:map:0:2": {"role": "map_label", "text": "Beijing"}},
    )
    assert dirty["collision_count"] == 1
    assert dirty["collisions"] == [["scale:0", "label:map:0:2"]]
    assert dirty["overflow"] == ["text:footer"]
    assert dirty["missing_labels"] == 2
    assert dirty["score"] < 100.0
    assert set(dirty["flagged_items"]) == {"scale:0", "label:map:0:2", "text:footer"}
    assert dirty["flagged_items"]["label:map:0:2"]["kind"] == "label"
    assert dirty["flagged_items"]["label:map:0:2"]["text"] == "Beijing"


def test_assess_collected_layout_tracks_truncated_collision_count():
    # 25 identical overlapping foreground boxes produce 25 * 24 / 2 = 300 pairs >
    # 200 cap.
    items = [
        {"id": f"label:map:0:{i}", "kind": "label", "bbox_mm": [20.0, 20.0, 15.0, 6.0]}
        for i in range(25)
    ]
    result = cartography_review.assess_collected_layout(items, [180.0, 140.0])
    assert result["collision_count"] == 300
    assert len(result["collisions"]) == review85.MAX_COLLISIONS == 200
    assert result["collisions_truncated"] is True


# ---------------------------------------------------------------------------
# 2. quality_loop bounded automatic correction, locks, preservation, guards
# ---------------------------------------------------------------------------


def _stub_quality_harness(
    tmp_path,
    monkeypatch,
    *,
    review_by_call,
    labels_by_call=None,
    warnings_by_call=None,
    layout_problems_by_call=None,
):
    """Stub QGIS creation/export while using real ``review85.assess_layout``."""
    calls = []
    seen_layers = []

    def write_png(path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (60, 60), (240, 240, 240)).save(path)

    def _resolve_for_call(mapping, name, is_final, call_idx, default):
        if callable(mapping):
            return mapping(name, is_final, call_idx)
        if isinstance(mapping, dict):
            key = f"{name}:final" if is_final and f"{name}:final" in mapping else name
            return mapping.get(key, default)
        return default

    def fake_create(options, variant=None):
        name = "baseline" if variant is None else variant["name"]
        is_preview = options.get("export") is not None
        call_idx = len(calls)
        calls.append(
            {
                "name": name,
                "preview": is_preview,
                "variant": deepcopy(variant),
                "title": options.get("title"),
            }
        )
        seen_layers.append(deepcopy(options["layers"]))
        proj = Path(options["project_path"])
        proj.parent.mkdir(parents=True, exist_ok=True)
        proj.write_text(f"qgz:{name}:{call_idx}", encoding="utf-8")
        qpt = proj.with_suffix(".qpt")
        qpt.write_text(f"qpt:{name}:{call_idx}", encoding="utf-8")
        preset = options.get("preset", "journal_study_area")
        res = {
            "project_path": str(proj),
            "qpt_path": str(qpt),
            "layout_name": str(preset),
            "preset": str(preset),
            "layers": [],
            "layout": {
                "page": {"width_mm": 180, "height_mm": 140},
                "maps": [
                    {
                        "rect_mm": {
                            "x_mm": 5,
                            "y_mm": 10,
                            "width_mm": 170,
                            "height_mm": 120,
                        },
                        "north_arrow": {"visible": True},
                        "scale_bar": {"visible": True},
                    }
                ],
                "adjustments": [],
                "typography": {"min_pt": 7.0, "title_body_ratio": 1.5},
            },
        }
        if is_preview:
            exp = options["export"]
            png = Path(exp["output_dir"]) / f"{exp['filename']}.png"
            write_png(png)
            lr = _resolve_for_call(review_by_call, name, False, call_idx, None)
            lbls = _resolve_for_call(labels_by_call, name, False, call_idx, 8)
            warns = [
                {"code": w}
                for w in _resolve_for_call(warnings_by_call, name, False, call_idx, [])
            ]
            probs = list(
                _resolve_for_call(layout_problems_by_call, name, False, call_idx, [])
            )
            lr_bad = bool(
                lr
                and lr.get("available")
                and (
                    lr.get("collision_count", 0) > 0
                    or lr.get("overflow")
                    or lr.get("missing_labels", 0) > 0
                )
            )
            res["export"] = {
                "ok": not probs,
                "layout_ok": not probs,
                "raster_checks_ok": True,
                "review_required": bool(warns or probs or lr_bad),
                "dpi": exp["dpi"],
                "layout_problems": probs,
                "layout_review": lr,
                "exports": [
                    {
                        "format": "png",
                        "path": str(png),
                        "review": {
                            "warnings": warns,
                            "maps": [{"label_count": lbls}],
                            "layout_review": lr,
                        },
                    }
                ],
            }
        return res

    def fake_export(exp_params):
        out_dir = Path(exp_params["output_dir"])
        stem = exp_params["filename"]
        png = out_dir / f"{stem}.png"
        pdf = out_dir / f"{stem}.pdf"
        write_png(png)
        pdf.write_bytes(b"%PDF-1.4")
        last_name = calls[-1]["name"] if calls else "baseline"
        call_idx = len(calls) - 1
        lr = _resolve_for_call(review_by_call, last_name, True, call_idx, None)
        lbls = _resolve_for_call(labels_by_call, last_name, True, call_idx, 8)
        warns = [
            {"code": w}
            for w in _resolve_for_call(warnings_by_call, last_name, True, call_idx, [])
        ]
        probs = list(
            _resolve_for_call(layout_problems_by_call, last_name, True, call_idx, [])
        )
        lr_bad = bool(
            lr
            and lr.get("available")
            and (
                lr.get("collision_count", 0) > 0
                or lr.get("overflow")
                or lr.get("missing_labels", 0) > 0
            )
        )
        return {
            "ok": not probs,
            "layout_ok": not probs,
            "raster_checks_ok": True,
            "review_required": bool(warns or probs or lr_bad),
            "dpi": exp_params["dpi"],
            "layout_problems": probs,
            "layout_review": lr,
            "exports": [
                {
                    "format": "png",
                    "path": str(png),
                    "review": {
                        "warnings": warns,
                        "maps": [{"label_count": lbls}],
                        "layout_review": lr,
                    },
                },
                {
                    "format": "pdf",
                    "path": str(pdf),
                    "review": {
                        "warnings": warns,
                        "maps": [{"label_count": lbls}],
                        "layout_review": lr,
                    },
                },
            ],
        }

    monkeypatch.setattr(quality_loop, "export_map", fake_export)
    monkeypatch.setattr(turbo, "set_loaded_project_sig", lambda sig: None)
    monkeypatch.setattr(
        print_quality,
        "distribution",
        lambda png: {"ink_fraction": 0.4, "blank_tile_fraction": 0.2},
    )
    monkeypatch.setattr(
        print_quality,
        "evaluate",
        lambda m: ({"ink_fraction": 0.4, "blank_tile_fraction": 0.2, "flags": []}, {}),
    )
    monkeypatch.setattr(
        print_quality,
        "composition",
        lambda q, lay: (
            {"center": [0.5, 0.5], "blank_delta": [0.0, 0.0], "arrow_ratios": [0.08]},
            {},
        ),
    )
    monkeypatch.setattr(
        visual_review,
        "inspect_print",
        lambda trial, exp: {
            "available": True,
            "positions": {"north_arrow": "top-right", "legend": "bottom-left"},
            "clear_fraction": {
                "top-left": 0.9,
                "top-right": 0.5,
                "bottom-left": 0.9,
                "bottom-right": 0.5,
            },
        },
    )
    return fake_create, calls, seen_layers


def _make_collision_review():
    items = [
        {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 15.0, 160.0, 100.0]},
        {"id": "north:0", "kind": "north", "bbox_mm": [15.0, 95.0, 9.0, 9.0]},
        {"id": "scale:0", "kind": "scale", "bbox_mm": [14.0, 98.0, 30.0, 6.0]},
    ]
    return cartography_review.assess_collected_layout(items, [180.0, 140.0])


def _make_clean_review():
    items = [
        {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 15.0, 160.0, 100.0]},
        {"id": "north:0", "kind": "north", "bbox_mm": [14.0, 19.0, 9.0, 9.0]},
        {"id": "scale:0", "kind": "scale", "bbox_mm": [135.0, 102.0, 28.0, 6.0]},
    ]
    return cartography_review.assess_collected_layout(items, [180.0, 140.0])


def test_quality_loop_review85_resolves_overlap_and_preserves_original(
    tmp_path, monkeypatch
):
    colliding = _make_collision_review()
    clean = _make_clean_review()
    assert colliding["collision_count"] == 1 and colliding["score"] < 100.0
    assert clean["collision_count"] == 0 and clean["score"] == 100.0

    fake_create, calls, seen_layers = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call={
            "baseline": colliding,
            "alternative": colliding,
            "visual": colliding,
            "review85_fix_1": clean,
        },
    )
    src = tmp_path / "cities.geojson"
    src.write_text("{}", encoding="utf-8")
    input_layers = [
        {
            "path": str(src),
            "style": {
                "renderer": "graduated",
                "field": "pop",
                "classes": 4,
                "palette": "viridis",
            },
        }
    ]
    original_layers = deepcopy(input_layers)
    params = {
        "layers": input_layers,
        "project_path": str(tmp_path / "out_map.qgz"),
        "title": "Population Distribution",
        "quality_loop": {"mode": "standard", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    assert res["ok"] is True
    ql = res["quality_loop"]
    assert ql["selected"] == "review85_fix_1"
    assert ql["final"]["layout_review"]["score"] == 100.0
    assert ql["final"]["layout_review"]["collision_count"] == 0
    assert ql["auto_review"]["attempted_rounds"] == 1
    assert ql["auto_review"]["max_rounds"] == quality_loop.MAX_REVIEW85_REPAIRS == 2
    assert ql["auto_review"]["improved"] is True
    assert ql["auto_review"]["baseline_score"] == colliding["score"]
    assert ql["auto_review"]["final_score"] == 100.0

    # Original baseline candidate artifacts remain preserved on disk.
    baseline_cand = next(
        c for c in ql["candidates"] if c["variant"]["name"] == "baseline"
    )
    assert Path(baseline_cand["project_path"]).is_file()
    assert Path(baseline_cand["preview"]).is_file()
    assert Path(baseline_cand["project_path"]) != Path(res["project_path"])

    # No data changes: layer specs stayed completely untouched across every trial.
    assert input_layers == original_layers
    for layer_list in seen_layers:
        assert layer_list == original_layers

    # HTML comparison page renders review85 score and candidate card cleanly.
    html = Path(res["comparison_path"]).read_text(encoding="utf-8")
    assert "自动避让版 1" in html
    assert "自动版面评估" in html


def test_quality_loop_review85_is_strictly_bounded_to_two_rounds(tmp_path, monkeypatch):
    colliding = _make_collision_review()
    fake_create, calls, _ = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call=lambda name, is_final, idx: colliding,
    )
    src = tmp_path / "a.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src)],
        "project_path": str(tmp_path / "bounded.qgz"),
        "title": "Bounded Test",
        "quality_loop": {"mode": "standard", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    ql = res["quality_loop"]
    assert ql["auto_review"]["attempted_rounds"] <= quality_loop.MAX_REVIEW85_REPAIRS
    assert ql["auto_review"]["attempted_rounds"] == 2
    fix_names = [
        c["variant"]["name"] for c in ql["candidates"] if c["variant"].get("review85")
    ]
    assert fix_names == ["review85_fix_1", "review85_fix_2"]


def test_quality_loop_review85_respects_locked_options(tmp_path, monkeypatch):
    # Collision involving north arrow and legend.
    items = [
        {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 15.0, 160.0, 100.0]},
        {"id": "north:0", "kind": "north", "bbox_mm": [15.0, 95.0, 9.0, 9.0]},
        {"id": "legend:0", "kind": "legend", "bbox_mm": [16.0, 96.0, 30.0, 18.0]},
    ]
    lr = cartography_review.assess_collected_layout(items, [180.0, 140.0])
    assert lr["collision_count"] == 1

    # Lock every applicable furniture/typography option for north + legend.
    locked = {
        "north_arrow",
        "arrow_fraction",
        "legend",
        "legend_columns",
        "legend_pt",
        "legend_width_mm",
        "scale_fraction",
    }
    row = {"layout_review": lr, "visual": {"positions": {"north_arrow": "top-right"}}}
    assert (
        quality_loop.propose_review85_repair(row, {"title": "Short"}, locked, step=1)
        is None
    )

    # Partial lock: lock north_arrow and legend, leave legend_pt and arrow_fraction
    # unlocked.
    partial_locked = {"north_arrow", "legend", "legend_columns"}
    proposal = quality_loop.propose_review85_repair(
        row, {"title": "Short"}, partial_locked, step=1
    )
    assert proposal is not None
    assert "north_anchor" not in proposal["actions"]
    assert "legend_external" not in proposal["actions"]
    assert "legend_columns" not in proposal["actions"]
    assert "legend_pt_delta" in proposal["actions"]

    # Defense-in-depth inside adjust(): even if someone forces actions, locked keys
    # stay intact.
    lib = load_presets()
    preset = lib.layout("journal_study_area")
    forced = {
        "name": "review85_fix_1",
        "review85": True,
        "locked": [
            "north_arrow",
            "legend",
            "legend_columns",
            "title_pt",
            "scale_fraction",
        ],
        "actions": {
            "north_anchor": "top-left",
            "legend_external": True,
            "legend_columns": 3,
            "title_pt_delta": -2.0,
            "scale_max_fraction": 0.17,
            "legend_pt_delta": -1.0,
        },
    }
    adjusted = quality_loop.adjust(preset, forced)
    assert adjusted.north_arrow["anchor"] == preset.north_arrow["anchor"]
    assert adjusted.legend.get("external_only") == preset.legend.get("external_only")
    assert adjusted.legend.get("columns") == preset.legend.get("columns")
    assert adjusted.fonts.get("title_pt") == preset.fonts.get("title_pt")
    assert adjusted.scale_bar.get("max_fraction") == preset.scale_bar.get(
        "max_fraction"
    )
    # Unlocked legend_pt was adjusted.
    assert adjusted.fonts["legend_pt"] < preset.fonts["legend_pt"]

    # configure_preset preserves unlocked review85 font adjustments through
    # responsive_typography
    # while keeping locked design fonts intact.
    configured, _, _ = render_plan.configure_preset(
        {"preset": "auto", "lang": "en", "_design": {"title_pt": 13.0}},
        preset,
        variant=forced,
    )
    assert configured.fonts["title_pt"] == 13.0
    assert configured.fonts["legend_pt"] == adjusted.fonts["legend_pt"]

    # End-to-end quality_loop run with all relevant controls locked skips repair
    # cleanly.
    fake_create, _, _ = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call=lambda name, is_final, idx: lr,
    )
    src = tmp_path / "locked.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src)],
        "project_path": str(tmp_path / "locked_run.qgz"),
        "title": "Locked",
        "quality_loop": {
            "mode": "curated",
            "dpi": 150,
            "visual_feedback": {"north_arrow": "top-right", "legend": "bottom-left"},
            "design": {
                "arrow_fraction": 0.09,
                "legend_columns": 1,
                "legend_pt": 8,
                "scale_fraction": 0.3,
            },
        },
    }
    res = quality_loop.run(params, fake_create)
    ql = res["quality_loop"]
    assert ql["auto_review"]["attempted_rounds"] == 0
    assert set(ql["auto_review"]["locked_options"]) >= {
        "north_arrow",
        "legend",
        "arrow_fraction",
        "legend_columns",
        "legend_pt",
        "scale_fraction",
    }
    skip_reasons = {item["name"]: item["reason"] for item in ql["skipped_candidates"]}
    assert skip_reasons.get("review85_fix_1") == "all_applicable_controls_locked"


@pytest.mark.parametrize(
    "mode",
    [
        "lost_labels",
        "more_collisions_over_200",
        "more_overflow",
        "more_missing_labels",
        "final_dpi_regression",
    ],
)
def test_quality_loop_regression_guards_keep_original_baseline(
    tmp_path, monkeypatch, mode
):
    colliding = _make_collision_review()
    clean = _make_clean_review()

    # Build >200 collision reviews to ensure collision_count (not len(collisions))
    # governs
    # comparisons.
    over_205 = cartography_review.assess_collected_layout(
        [
            {"id": f"label:m:{i}", "kind": "label", "bbox_mm": [20.0, 20.0, 15.0, 6.0]}
            for i in range(21)
        ],
        [180.0, 140.0],
    )
    over_231 = cartography_review.assess_collected_layout(
        [
            {"id": f"label:m:{i}", "kind": "label", "bbox_mm": [20.0, 20.0, 15.0, 6.0]}
            for i in range(22)
        ],
        [180.0, 140.0],
    )
    assert over_205["collision_count"] == 210 and len(over_205["collisions"]) == 200
    assert over_231["collision_count"] == 231 and len(over_231["collisions"]) == 200

    overflow_review = cartography_review.assess_collected_layout(
        [
            {"id": "map:0", "kind": "map", "bbox_mm": [10.0, 15.0, 160.0, 100.0]},
            {"id": "legend:0", "kind": "legend", "bbox_mm": [150.0, 130.0, 45.0, 18.0]},
        ],
        [180.0, 140.0],
    )
    missing_review = cartography_review.assess_collected_layout(
        [{"id": "map:0", "kind": "map", "bbox_mm": [10.0, 15.0, 160.0, 100.0]}],
        [180.0, 140.0],
        missing_labels=3,
    )

    def review_fn(name, is_final, idx):
        if mode == "more_collisions_over_200":
            return over_205 if name == "baseline" else over_231
        if mode == "more_overflow":
            return colliding if name == "baseline" else overflow_review
        if mode == "more_missing_labels":
            return colliding if name == "baseline" else missing_review
        if mode == "final_dpi_regression":
            if name == "baseline":
                return colliding
            if name.startswith("review85_fix_"):
                return overflow_review if is_final else clean
            return colliding
        # lost_labels: review85 becomes clean, but labels drop below baseline.
        return colliding if name == "baseline" else clean

    def labels_fn(name, is_final, idx):
        if mode == "lost_labels" and name != "baseline":
            return 5
        return 8

    fake_create, _, _ = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call=review_fn,
        labels_by_call=labels_fn,
    )
    src = tmp_path / f"{mode}.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src), str(src)],
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a)", "(b)"],
        "project_path": str(tmp_path / f"guard_{mode}.qgz"),
        "title": "Regression Guard Test",
        "quality_loop": {"mode": "curated", "purpose": "series", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    ql = res["quality_loop"]
    assert ql["selected"] == "baseline"
    assert ql["auto_review"]["regression_rejected"]
    rejected_reasons = {
        reason
        for item in ql["auto_review"]["regression_rejected"]
        for reason in item["reasons"]
    }
    if mode == "lost_labels":
        assert "lost_labels" in rejected_reasons
        assert ql["rejected_because"]["review85_fix_1"] == "regression_guard"
    elif mode == "more_collisions_over_200":
        assert "more_collisions" in rejected_reasons
    elif mode == "more_overflow":
        assert "more_overflow" in rejected_reasons
    elif mode == "more_missing_labels":
        assert "more_missing_labels" in rejected_reasons
    elif mode == "final_dpi_regression":
        assert "more_overflow" in rejected_reasons


# ---------------------------------------------------------------------------
# 3. Default compatibility, compact budget, vision diagnostics, MCP tool count
# ---------------------------------------------------------------------------


def test_default_compatibility_and_diagnostics_exposure(tmp_path, monkeypatch):
    clean = _make_clean_review()
    fake_create, calls, _ = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call=lambda name, is_final, idx: clean,
    )
    src = tmp_path / "clean.tif"
    src.write_bytes(b"tif")

    # 1. Clean baseline in standard mode triggers 0 review85 repair attempts and
    # early-exits.
    res_std = quality_loop.run(
        {
            "layers": [str(src)],
            "project_path": str(tmp_path / "std_clean.qgz"),
            "title": "Clean Map",
            "quality_loop": {"mode": "standard", "dpi": 150},
        },
        fake_create,
    )
    assert res_std["quality_loop"]["selected"] == "baseline"
    assert res_std["quality_loop"]["auto_review"]["attempted_rounds"] == 0
    assert res_std["quality_loop"]["final"]["layout_review"]["score"] == 100.0
    assert res_std["review_required"] is False

    # 2. Fast mode remains single-pass (preview_count == 0) while exposing
    # layout_review.
    calls.clear()
    colliding = _make_collision_review()
    fake_create_fast, fast_calls, _ = _stub_quality_harness(
        tmp_path,
        monkeypatch,
        review_by_call=lambda name, is_final, idx: colliding,
    )
    res_fast = quality_loop.run(
        {
            "layers": [str(src)],
            "project_path": str(tmp_path / "fast_diag.qgz"),
            "title": "Fast Diag",
            "quality_loop": {"mode": "fast", "dpi": 150, "compact": True},
        },
        fake_create_fast,
    )
    assert res_fast["quality_loop"]["preview_count"] == 0
    assert len(fast_calls) == 1
    assert res_fast["quality_loop"]["auto_review"]["enabled"] is False
    assert res_fast["quality_loop"]["final"]["layout_review"]["collision_count"] == 1
    assert res_fast["export"]["layout_review"]["collision_count"] == 1
    assert res_fast["review_required"] is True

    # 3. vision.diagnostics() surfaces layout_review when present and stays
    # compatible when absent.
    diag_with = vision.diagnostics(res_fast)
    assert diag_with["layout_review"]["collision_count"] == 1
    diag_without = vision.diagnostics(
        {
            "quality_loop": {
                "final": {
                    "warnings": {},
                    "layout_problems": [],
                    "print_quality": {"flags": []},
                }
            }
        }
    )
    assert "layout_review" not in diag_without

    # 4. render_budget._brief() works cleanly without layout_review (backward
    # compatibility).
    minimal_brief = render_budget._brief(
        {
            "ok": True,
            "project_path": "a.qgz",
            "export": {
                "ok": True,
                "layout_ok": True,
                "raster_checks_ok": True,
                "review_required": False,
                "dpi": 150,
                "exports": [],
            },
            "quality_loop": {
                "plan": {"dpi": 150},
                "mode": "fast",
                "preview_count": 0,
                "selected": "baseline",
                "final": {
                    "labels": 0,
                    "lost_labels": 0,
                    "warnings": {},
                    "unmet_preferences": [],
                    "export_ok": True,
                    "layout_problems": [],
                    "print_quality": {"flags": []},
                },
            },
        }
    )
    assert "layout_review" not in minimal_brief["quality_loop"]["final"]

    # 5. No new MCP tools added (tool count stays 17).
    server = create_server()
    assert len(server._tool_manager.list_tools()) == 17


# ---------------------------------------------------------------------------
# 4. Real QGIS headless smoke test
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_real_qgis_smoke_review85_export_and_quality_loop(tmp_path):
    from gismap_mcp.backends.headless import HeadlessWorkerBackend
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")

    points_path = tmp_path / "cities.geojson"
    points_path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": name, "pop": pop},
                        "geometry": {"type": "Point", "coordinates": [x, y]},
                    }
                    for name, x, y, pop in (
                        ("Beijing", 116.4074, 39.9042, 21.9),
                        ("Shanghai", 121.4737, 31.2304, 24.9),
                        ("Guangzhou", 113.2644, 23.1291, 18.7),
                        ("Chengdu", 104.0665, 30.5723, 21.2),
                        ("Xi'an", 108.9398, 34.3416, 13.0),
                        ("Harbin", 126.6425, 45.7567, 10.0),
                    )
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    backend = HeadlessWorkerBackend(installation, timeout=300, startup_timeout=300)
    try:
        layer_spec = {
            "path": str(points_path),
            "name": "Major Cities",
            "style": {
                "renderer": "graduated",
                "field": "pop",
                "mode": "jenks",
                "classes": 3,
                "palette": "viridis",
                "labels": {
                    "field": "name",
                    "font_size": 8.0,
                    "halo": True,
                    "placement": "around_point",
                },
            },
        }

        # Smoke 1: direct create_map_layout + export_map collects real elements &
        # labels.
        direct_proj = tmp_path / "direct_review85.qgz"
        created = backend.execute(
            "create_map_layout",
            {
                "layers": [layer_spec],
                "project_path": str(direct_proj),
                "preset": "elsevier_double",
                "title": "China Cities Smoke Test",
                "lang": "en",
            },
        )
        exported = backend.execute(
            "export_map",
            {
                "project_path": created["project_path"],
                "layout_name": created["layout_name"],
                "formats": ["png"],
                "dpi": 120,
                "output_dir": str(tmp_path / "direct_exports"),
            },
        )
        assert exported["ok"] is True
        lr = exported["layout_review"]
        assert isinstance(lr, dict) and lr["available"] is True
        assert 0.0 <= lr["score"] <= 100.0
        assert lr["tolerance_mm"] == 0.05
        assert isinstance(lr["collision_count"], int) and lr["collision_count"] >= 0
        assert isinstance(lr["collisions"], list)
        assert isinstance(lr["overflow"], list)
        assert isinstance(lr["missing_labels"], int) and lr["missing_labels"] >= 0
        assert lr["coverage"]["layout_items"] is True
        assert lr["coverage"]["text_bounds"] is True
        assert lr["coverage"]["map_labels"] is True
        assert lr["coverage"]["placed_labels"] > 0
        assert lr["coverage"]["grid_annotations"] is False
        assert {"map", "label", "legend", "scale", "north", "title"}.issubset(
            set(lr["item_kinds"])
        )

        # Smoke 2: quality_loop standard mode runs end-to-end with review85
        # diagnostics &
        # auto_review.
        ql_proj = tmp_path / "ql_review85.qgz"
        ql_res = backend.execute(
            "create_map_layout",
            {
                "layers": [layer_spec],
                "project_path": str(ql_proj),
                "title": "China Cities Quality Loop Smoke Test",
                "lang": "en",
                "quality_loop": {"mode": "standard", "dpi": 120},
            },
        )
        assert ql_res["ok"] is True
        assert Path(ql_res["project_path"]).is_file()
        assert Path(ql_res["quality_path"]).is_file()
        assert Path(ql_res["comparison_path"]).is_file()
        ql = ql_res["quality_loop"]
        assert ql["final"]["layout_review"]["available"] is True
        assert ql["auto_review"]["enabled"] is True
        assert ql["auto_review"]["max_rounds"] == 2
        assert ql["auto_review"]["attempted_rounds"] <= 2
        assert backend.stray_stdout() == []
    finally:
        backend.close()
