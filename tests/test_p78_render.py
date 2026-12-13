"""Phase 7.8 rendering optimization, pre-render deduplication and module extraction
tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path


from gismap_mcp.qgis_worker import (
    layout,
    quality_loop,
    render_budget,
    render_plan,
    styling,
    styling_breaks,
)
from gismap_mcp.utils.presets import load_presets


# ---------------------------------------------------------------------------
# 1. Pure module extraction & import compatibility
# ---------------------------------------------------------------------------


def test_styling_breaks_reexports_and_math():
    for name in (
        "StylingError",
        "GRADUATED_MODES",
        "DEFAULT_CLASSES",
        "hex_to_rgb",
        "rgb_to_hex",
        "interpolate_palette",
        "categorical_colors",
        "quantile_breaks",
        "equal_interval_breaks",
        "pretty_breaks",
        "jenks_breaks",
        "custom_breaks",
        "compute_breaks",
        "format_number",
        "break_labels",
        "normalize_paletted_classes",
    ):
        assert getattr(styling, name) is getattr(styling_breaks, name)

    values = [1.0, 2.0, 2.5, 10.0, 11.0, 12.0, 50.0, 52.0, 55.0]
    breaks = styling_breaks.compute_breaks(values, mode="jenks", classes=3)
    assert len(breaks) == 4
    assert breaks[0] == 1.0 and breaks[-1] == 55.0
    assert styling_breaks.break_labels([0, 10, 1000]) == ["0 - 10", "10 - 1,000"]

    classes = styling_breaks.normalize_paletted_classes(
        [
            {"value": 1, "label": "Forest"},
            {"value": 2, "color": "#123456", "label": "Water"},
        ],
        ["#AA0000", "#00AA00"],
    )
    assert classes == [
        {"value": 1, "color": "#AA0000", "label": "Forest"},
        {"value": 2, "color": "#123456", "label": "Water"},
    ]


def test_render_plan_reexports_from_layout():
    for name in (
        "resolve_style",
        "_auto_preset_name",
        "_fit_auto_page",
        "_auto_style",
        "_resolve_preset",
        "configure_preset",
        "resolve_effective_layers",
    ):
        assert getattr(layout, name) is getattr(render_plan, name)


# ---------------------------------------------------------------------------
# 2. Pre-render effective signature & curated eligibility
# ---------------------------------------------------------------------------


def test_candidate_signature_detects_real_changes_and_ignores_hidden_furniture(
    tmp_path,
):
    layer = str(tmp_path / "dem.tif")
    base = {
        "layers": [{"path": layer, "style": {"renderer": "singleband_pseudocolor"}}],
        "preset": "journal_study_area",
        "title": "Study Area",
    }
    lib = load_presets()
    sig_base = render_plan.candidate_signature(base, variant=None, library=lib)
    sig_alt = render_plan.candidate_signature(
        base, variant={"name": "alternative"}, library=lib
    )
    sig_wrap = render_plan.candidate_signature(
        base,
        variant={
            "name": "repair",
            "triggers": ["text_overflow"],
            "wrap": "Study\nArea",
        },
        library=lib,
    )
    assert sig_base != sig_alt
    assert sig_base != sig_wrap

    # Explicit style palette change must alter the effective signature.
    recolored = {
        **base,
        "layers": [
            {
                "path": layer,
                "style": {"renderer": "singleband_pseudocolor", "palette": "viridis"},
            }
        ],
    }
    assert (
        render_plan.candidate_signature(recolored, variant=None, library=lib)
        != sig_base
    )

    # When both legend and north_arrow are hidden, moving/reformatting them produces
    # the exact same normalized preset signature.
    preset = lib.layout("journal_study_area")
    hidden = replace(
        preset,
        legend={**preset.legend, "visible": False},
        north_arrow={**preset.north_arrow, "visible": False},
    )
    adjusted = quality_loop.adjust(hidden, {"name": "alternative"})
    assert render_plan.normalize_preset_for_signature(
        hidden, base
    ) == render_plan.normalize_preset_for_signature(adjusted, base)


def test_can_curated_have_alternative_rules(tmp_path):
    lib = load_presets()
    layer = str(tmp_path / "a.tif")

    # Multi-panel series cannot move single-map furniture.
    ok, reason = render_plan.can_curated_have_alternative(
        {"purpose": "series"},
        {
            "layers": [layer, layer],
            "preset": "journal_series_2",
            "panel_layers": [[0], [1]],
        },
        library=lib,
    )
    assert (ok, reason) == (False, "multi_panel_no_movable_furniture")

    # Detail pair cannot move single-map furniture.
    ok, reason = render_plan.can_curated_have_alternative(
        {"purpose": "detail"},
        {
            "layers": [layer],
            "preset": "journal_detail_pair",
            "panel_extents": [None, [0, 0, 1, 1]],
        },
        library=lib,
    )
    assert (ok, reason) == (False, "multi_panel_no_movable_furniture")

    # Single-map with both north_arrow and legend locked in design.
    ok, reason = render_plan.can_curated_have_alternative(
        {"purpose": "regional"},
        {
            "layers": [layer],
            "preset": "journal_study_area",
            "_design": {"north_arrow": "top-left", "legend": "bottom-left"},
        },
        library=lib,
    )
    assert (ok, reason) == (False, "furniture_locked_by_design")

    # Single-map with unlocked furniture can produce an alternative.
    ok, reason = render_plan.can_curated_have_alternative(
        {"purpose": "regional"},
        {
            "layers": [layer],
            "preset": "journal_study_area",
            "_design": {"north_arrow": "top-left"},
        },
        library=lib,
    )
    assert (ok, reason) == (True, None)


# ---------------------------------------------------------------------------
# 3. quality_loop pre-render deduplication, direct curated path, failure repair
# ---------------------------------------------------------------------------


def _fake_render_harness(tmp_path, monkeypatch, *, warnings_by_variant=None):
    """Stub QGIS export, print_quality, visual_review and turbo for fast unit tests."""
    from PIL import Image
    from gismap_mcp.qgis_worker import print_quality, turbo, visual_review

    warnings_by_variant = warnings_by_variant or {}
    calls = []

    def write_png(path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (60, 60), (240, 240, 240)).save(path)

    def fake_create(options, variant=None):
        name = "baseline" if variant is None else variant["name"]
        calls.append((name, options.get("export") is not None))
        proj = Path(options["project_path"])
        proj.parent.mkdir(parents=True, exist_ok=True)
        proj.write_bytes(b"qgz")
        qpt = proj.with_suffix(".qpt")
        qpt.write_bytes(b"qpt")
        preset = options.get("preset", "journal_series_2")
        maps = (
            [
                {
                    "rect_mm": {"x_mm": 5, "y_mm": 10, "width_mm": 80, "height_mm": 70},
                    "north_arrow": {"visible": True},
                },
                {
                    "rect_mm": {
                        "x_mm": 90,
                        "y_mm": 10,
                        "width_mm": 80,
                        "height_mm": 70,
                    },
                    "north_arrow": {"visible": False},
                },
            ]
            if "series" in str(preset)
            else [
                {
                    "rect_mm": {
                        "x_mm": 5,
                        "y_mm": 10,
                        "width_mm": 170,
                        "height_mm": 120,
                    },
                    "north_arrow": {"visible": True},
                }
            ]
        )
        res = {
            "project_path": str(proj),
            "qpt_path": str(qpt),
            "layout_name": str(preset),
            "preset": str(preset),
            "layers": [],
            "layout": {
                "page": {"width_mm": 180, "height_mm": 140},
                "maps": maps,
                "adjustments": [],
                "typography": {"min_pt": 7.0, "title_body_ratio": 1.5},
            },
        }
        if options.get("export"):
            exp = options["export"]
            png = Path(exp["output_dir"]) / f"{exp['filename']}.png"
            write_png(png)
            warns = [{"code": w} for w in warnings_by_variant.get(name, [])]
            res["export"] = {
                "ok": True,
                "layout_ok": True,
                "raster_checks_ok": True,
                "review_required": bool(warns),
                "dpi": exp["dpi"],
                "layout_problems": [],
                "exports": [
                    {
                        "format": "png",
                        "path": str(png),
                        "review": {"warnings": warns, "maps": [{"label_count": 5}]},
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
        # Determine variant name from most recent create call
        last_name = calls[-1][0] if calls else "baseline"
        warns = [{"code": w} for w in warnings_by_variant.get(last_name, [])]
        return {
            "ok": True,
            "layout_ok": True,
            "raster_checks_ok": True,
            "review_required": bool(warns),
            "dpi": exp_params["dpi"],
            "layout_problems": [],
            "exports": [
                {
                    "format": "png",
                    "path": str(png),
                    "review": {"warnings": warns, "maps": [{"label_count": 5}]},
                },
                {
                    "format": "pdf",
                    "path": str(pdf),
                    "review": {"warnings": warns, "maps": [{"label_count": 5}]},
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
            "positions": {"north_arrow": "top-right", "legend": "bottom-right"},
            "clear_fraction": {
                "top-left": 0.9,
                "top-right": 0.5,
                "bottom-left": 0.9,
                "bottom-right": 0.5,
            },
        },
    )
    return fake_create, calls


def test_curated_series_direct_avoids_duplicate_baseline_build(tmp_path, monkeypatch):
    fake_create, calls = _fake_render_harness(tmp_path, monkeypatch)
    src = tmp_path / "a.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src), str(src)],
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a)", "(b)"],
        "project_path": str(tmp_path / "series.qgz"),
        "title": "Series",
        "quality_loop": {"mode": "curated", "purpose": "series", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    assert res["ok"]
    ql = res["quality_loop"]
    # Built only ONCE (directly as final), 0 preview builds!
    assert calls == [("baseline", False)]
    assert ql["preview_count"] == 0
    assert ql["preview_dpi"] is None
    assert ql["selected"] == "baseline"
    skip_map = {item["name"]: item["reason"] for item in ql["skipped_candidates"]}
    assert skip_map["alternative"] == "multi_panel_no_movable_furniture"
    assert skip_map["repair"] == "no_repair_triggers"


def test_curated_series_preserves_failure_repair(tmp_path, monkeypatch):
    fake_create, calls = _fake_render_harness(
        tmp_path,
        monkeypatch,
        warnings_by_variant={"baseline": ["legend_overflow"], "repair": []},
    )
    src = tmp_path / "a.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src), str(src)],
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a)", "(b)"],
        "project_path": str(tmp_path / "series_repair.qgz"),
        "title": "Series",
        "quality_loop": {"mode": "curated", "purpose": "series", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    assert res["ok"]
    ql = res["quality_loop"]
    assert ql["selected"] == "repair"
    assert ql["preview_count"] == 1
    assert [name for name, _ in calls] == ["baseline", "repair", "repair"]
    assert all(
        Path(c["preview"]).is_file() and Path(c["project_path"]).is_file()
        for c in ql["candidates"]
    )


def test_fast_mode_with_visual_feedback_skips_alternative(tmp_path, monkeypatch):
    fake_create, calls = _fake_render_harness(tmp_path, monkeypatch)
    src = tmp_path / "a.tif"
    src.write_bytes(b"tif")
    params = {
        "layers": [str(src)],
        "project_path": str(tmp_path / "fast_vf.qgz"),
        "title": "Fast Feedback",
        "quality_loop": {
            "mode": "fast",
            "dpi": 150,
            "visual_feedback": {"north_arrow": "top-left", "legend": "bottom-left"},
        },
    }
    res = quality_loop.run(params, fake_create)
    assert res["ok"]
    ql = res["quality_loop"]
    assert "alternative" not in [c["variant"]["name"] for c in ql["candidates"]]
    skip_map = {item["name"]: item["reason"] for item in ql["skipped_candidates"]}
    assert skip_map["alternative"] == "fast_mode_skips_alternative"
    assert ql["preview_count"] == 2  # baseline + visual only
    assert "visual" in [c["variant"]["name"] for c in ql["candidates"]]


def test_publication_deduplicates_equivalent_candidate_before_render(
    tmp_path, monkeypatch
):
    fake_create, calls = _fake_render_harness(tmp_path, monkeypatch)
    src = tmp_path / "a.tif"
    src.write_bytes(b"tif")
    # Force candidate_signature to treat alternative as equivalent to baseline to verify
    # pre-render skip.
    real_sig = quality_loop.candidate_signature

    def fake_sig(p, *, variant=None, library=None):
        if variant and variant.get("name") == "alternative":
            return real_sig(p, variant=None, library=library)
        return real_sig(p, variant=variant, library=library)

    monkeypatch.setattr(quality_loop, "candidate_signature", fake_sig)
    params = {
        "layers": [str(src)],
        "project_path": str(tmp_path / "pub_dedupe.qgz"),
        "title": "Pub",
        "quality_loop": {"mode": "publication", "dpi": 150},
    }
    res = quality_loop.run(params, fake_create)
    assert res["ok"]
    ql = res["quality_loop"]
    assert "alternative" not in [name for name, _ in calls]
    alt_skip = next(
        item for item in ql["skipped_candidates"] if item["name"] == "alternative"
    )
    assert alt_skip["reason"] == "equivalent_layout_and_style"
    assert alt_skip["equivalent_to"] == "baseline"
    # preview_count matches actual rendered previews (baseline + visual)
    assert ql["preview_count"] == len(ql["candidates"])
    assert "渲染前跳过候选" in Path(res["comparison_path"]).read_text(encoding="utf-8")


def test_render_budget_supports_asc_reuse_and_compact_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "presets"))
    asc = tmp_path / "dem.asc"
    asc.write_text(
        "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n1 2\n3 4\n",
        encoding="utf-8",
    )
    asc.with_suffix(".prj").write_text("GEOGCS[]", encoding="utf-8")
    params = {
        "layers": [str(asc)],
        "quality_loop": {"reuse": True, "compact": True},
    }
    calls = []

    def render():
        calls.append(1)
        out = {
            "ok": True,
            "layout_name": "m",
            "preset": "auto",
            "review_required": False,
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
                "skipped_candidates": [
                    {"name": "alternative", "reason": "fast_direct"}
                ],
                "candidates": [],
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
        for key in ("project_path", "qpt_path", "quality_path", "comparison_path"):
            f = tmp_path / key
            f.write_bytes(b"ok")
            out[key] = str(f)
        return out

    first = render_budget.execute(params, render)
    second = render_budget.execute(params, render)
    assert first["reuse_status"] == "miss" and second["reuse_status"] == "hit"
    assert len(calls) == 1
    assert second["quality_loop"]["skipped_candidates"] == [
        {"name": "alternative", "reason": "fast_direct"}
    ]

    # Modifying .asc invalidates cache
    asc.write_text(
        "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n9 9\n9 9\n",
        encoding="utf-8",
    )
    third = render_budget.execute(params, render)
    assert third["reuse_status"] == "miss" and len(calls) == 2
