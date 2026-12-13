"""Phase 9.5 high-precision reference matching regressions.

All fixtures are deterministic synthetic plates; no subject labels, fonts or
network models are used. The suite checks scale invariance, panel/gap/legend/
typography measurement, confidence + provenance + low-confidence fallback in
retrieval, confidence-gated paper-plan transfer with explicit precedence, and a
before/after comparison against the Phase 8 similarity formula.
"""

from copy import deepcopy
import colorsys
import json
import math

import numpy as np
from PIL import Image, ImageDraw
import pytest

from gismap_mcp import gallery, preferences
from gismap_mcp.paper import plan
from gismap_mcp.reference_index import (
    SCHEMA,
    descriptors,
    match,
    similarity,
)
from gismap_mcp.reference_style import (
    REFERENCE_LIMITS,
    TRANSFER_CONFIDENCE,
    learn,
    measure,
    placement_design,
    reference_layout,
    typography_design,
)

ALLOWED_REFERENCE_KEYS = {"grid", "gap_mm", "frame_mm", "legend_mm"}
ALLOWED_LOOP_KEYS = {
    "purpose", "dpi", "column", "visual_feedback", "reference_layout",
    "mode", "reuse", "compact", "paper_style", "print_width_mm", "design",
}


def _accent(hue):
    red, green, blue = colorsys.hsv_to_rgb(hue / 360.0, 0.72, 0.72)
    return "#%02x%02x%02x" % (round(red * 255), round(green * 255), round(blue * 255))


def plate(
    path,
    *,
    width=1200,
    height=1600,
    dpi=300,
    rows=2,
    columns=2,
    margins=(80, 80, 160, 230),
    gap=40,
    hue=210,
    title=60,
    legend="box",
    scale=1.0,
):
    """Draw a deterministic journal-style plate with measurable furniture."""
    width, height = int(round(width * scale)), int(round(height * scale))

    def px(value):
        return int(round(value * scale))

    left, right, top, bottom = (px(value) for value in margins)
    gap_px = px(gap)
    image = Image.new("RGB", (width, height), "white")
    pen = ImageDraw.Draw(image)
    if title:
        pen.rectangle((px(120), px(40), px(600), px(40 + title)), fill="black")
    pane_width = (width - left - right - (columns - 1) * gap_px) // columns
    pane_height = (height - top - bottom - (rows - 1) * gap_px) // rows
    for row in range(rows):
        for column in range(columns):
            x0 = left + column * (pane_width + gap_px)
            y0 = top + row * (pane_height + gap_px)
            pen.rectangle(
                (x0, y0, x0 + pane_width, y0 + pane_height),
                outline="black",
                width=max(2, px(5)),
            )
            pen.rectangle(
                (
                    x0 + px(8),
                    y0 + px(8),
                    x0 + pane_width - px(8),
                    y0 + pane_height - px(8),
                ),
                fill="#eef5f8",
            )
            pen.ellipse(
                (
                    x0 + px(60),
                    y0 + px(60),
                    x0 + pane_width - px(60),
                    y0 + pane_height - px(60),
                ),
                fill=_accent(hue),
            )
    if legend == "box":
        bx0, bx1 = left + px(10), left + px(370)
        by0, by1 = height - bottom + px(10), height - px(30)
        pen.rectangle((bx0, by0, bx1, by1), outline="black", width=max(2, px(3)))
        for index in range(3):
            gy = by0 + px(15) + index * px(30)
            pen.rectangle((bx0 + px(20), gy, bx0 + px(210), gy + px(20)), fill="black")
    elif legend == "colorbar":
        cx0 = width - right + px(20)
        cx1 = cx0 + px(18)
        cy0, cy1 = int(height * 0.22), int(height * 0.68)
        steps = 20
        for index in range(steps):
            shade = round(255 * (1 - index / steps))
            pen.rectangle(
                (
                    cx0,
                    cy0 + (cy1 - cy0) * index // steps,
                    cx1,
                    cy0 + (cy1 - cy0) * (index + 1) // steps,
                ),
                fill=(shade, shade, shade),
            )
    image.save(path, dpi=(dpi * scale, dpi * scale))
    return path


def paper_spec(tmp_path, *, scenarios=4, figures=("series",)):
    layers = [
        dict(role="base", path="base.gpkg"),
        dict(role="dem", path="dem.tif"),
        dict(
            role="classes",
            path="class.tif",
            style=dict(
                renderer="paletted",
                classes=[dict(value=0, color="#2564ab"), dict(value=1), dict(value=2)],
            ),
        ),
        *[
            dict(
                role="scenario",
                caption=chr(65 + index),
                name="index",
                path=f"{chr(65 + index)}.tif",
                style=dict(renderer="pseudocolor", min_value=0, max_value=1),
            )
            for index in range(scenarios)
        ],
    ]
    brief = dict(
        request="研究区地形、情景比较、分区、分析与剖面",
        region="测试",
        metric="适宜性",
        values=[1],
        line=[[0, 1], [2, 3]],
        figures=list(figures),
        memory=False,
    )
    return dict(
        project_path=str(tmp_path / "paper.qgz"),
        layers=layers,
        quality_loop=dict(paper=brief),
    )


def test_scaled_plate_measurements_are_scale_invariant(tmp_path):
    base = plate(tmp_path / "base.png")
    scaled = plate(tmp_path / "scaled.png", scale=1.5)
    query, candidate = descriptors([base, scaled], cache=False)[0]
    assert query["version"] == SCHEMA
    assert query["grid"] == [2, 2] and candidate["grid"] == [2, 2]
    assert query["rows"] == candidate["rows"] == 2
    assert query["columns"] == candidate["columns"] == 2
    for key in ("top", "right", "bottom", "left"):
        assert query["margins"][key] == pytest.approx(
            candidate["margins"][key], abs=0.01
        )
    for left, right in zip(query["panels"], candidate["panels"]):
        for a, b in zip(left, right):
            assert a == pytest.approx(b, abs=0.012)
    assert similarity(query, candidate) >= 0.97
    scored = match(query, candidate)
    assert scored["geometry"] >= 0.97 and scored["confidence"] >= 0.6
    left_gap, right_gap = measure(base)["gap_mm"], measure(scaled)["gap_mm"]
    assert left_gap == pytest.approx(right_gap, abs=0.15)
    assert left_gap == pytest.approx(40 * 25.4 / 300, abs=0.6)


def test_panel_margins_gap_legend_and_typography(tmp_path):
    path = plate(tmp_path / "plate.png")
    measured = measure(str(path))
    assert measured["rows"] == 2 and measured["columns"] == 2
    assert len(measured["panels"]) == 4
    expected = {
        "left": 80 / 1200,
        "right": 80 / 1200,
        "top": 160 / 1600,
        "bottom": 230 / 1600,
    }
    for key, value in expected.items():
        assert measured["margins"][key] == pytest.approx(value, abs=0.02)
    assert measured["gap"]["x"] > 0 and measured["gap"]["y"] > 0
    assert measured["gap_mm"] == pytest.approx(40 * 25.4 / 300, abs=0.6)
    assert measured["legend"]["side"] == "bottom-left"
    assert measured["legend"]["style"] == "box"
    assert measured["typography"]["hierarchy"] == pytest.approx(60 / 20, abs=0.4)
    assert measured["typography"]["pt"]["title"] == pytest.approx(
        60 * 72 / 300, abs=0.9
    )
    assert measured["evidence"]["gap_mm"]["source"] == "dpi"
    assert measured["evidence"]["frame_mm"]["source"] == "dpi"
    assert measured["frame_mm"] == REFERENCE_LIMITS["frame_mm"][1]


def test_reference_layout_uses_accepted_ranges_only(tmp_path):
    profile = learn([str(plate(tmp_path / "p.png"))])
    selected = reference_layout(profile)
    assert set(selected) <= ALLOWED_REFERENCE_KEYS
    for key, value in selected.items():
        low, high = REFERENCE_LIMITS[key]
        assert low <= value <= high
    # A profile whose only evidence is below the threshold transfers nothing.
    weak = dict(frame_mm=0.2, gap_mm=3.0, legend_mm=26.0, confidence=0.3,
                evidence={key: {"confidence": 0.2} for key in REFERENCE_LIMITS})
    assert reference_layout(weak) == {}


def test_typography_and_placement_transfer_are_clamped(tmp_path):
    profile = learn([str(plate(tmp_path / "box.png"))])
    assert profile["evidence"]["typography"]["confidence"] >= TRANSFER_CONFIDENCE
    design = typography_design(profile)
    assert set(design) <= {"title_pt", "legend_pt"}
    assert 9.0 <= design["title_pt"] <= 15.0
    assert 6.0 <= design["legend_pt"] <= 10.0
    assert placement_design(profile) == {"legend": "bottom-left"}
    # Physical units are required; a profile without DPI yields no sizes.
    weak = dict(typography={"hierarchy": 2.0, "pt": None, "confidence": 0.5},
                evidence={"typography": {"confidence": 0.5, "value": {}}})
    assert typography_design(weak) == {}


def test_paper_plan_forwards_supported_fields_only(tmp_path):
    profile = learn([str(plate(tmp_path / "plate.png"))])
    before = deepcopy(profile)
    jobs = plan(paper_spec(tmp_path), profile)
    assert profile == before
    series = jobs[0]
    reference = series["quality_loop"]["reference_layout"]
    assert set(reference) <= ALLOWED_REFERENCE_KEYS
    assert reference["grid"] == [2, 2]
    for key, value in reference.items():
        if key in REFERENCE_LIMITS:
            low, high = REFERENCE_LIMITS[key]
            assert low <= value <= high
    assert set(series["quality_loop"]) <= ALLOWED_LOOP_KEYS
    # Inferred typography is a suggestion accepted by the series schema.
    assert series["quality_loop"]["design"]["legend_pt"] == 6.0


def test_explicit_declarations_beat_inferred_preferences(tmp_path, monkeypatch):
    profile = learn([str(plate(tmp_path / "plate.png"))])
    monkeypatch.setattr(
        preferences, "show", lambda scope: {scope: {"effective": {"title_pt": 11}}}
    )
    args = paper_spec(tmp_path)
    args["quality_loop"]["paper"]["memory"] = True
    series = plan(args, profile)[0]
    titles = series["quality_loop"]["design"]
    assert titles["title_pt"] == 11
    assert titles["legend_pt"] == 6.0
    # Declared grid wins over a measured one when both are present.
    profile["structure"].update(grid=[1, 3], grid_source="declared")
    job = plan(paper_spec(tmp_path, scenarios=3), profile)[0]
    assert job["quality_loop"]["reference_layout"]["grid"] == [1, 3]


def test_explicit_visual_feedback_beats_inferred_placement(tmp_path, monkeypatch):
    profile = learn([str(plate(tmp_path / "plate.png"))])
    monkeypatch.setattr(
        preferences, "show", lambda scope: {scope: {"effective": {}}}
    )
    args = paper_spec(tmp_path)
    args["quality_loop"]["paper"]["figures"] = ["terrain"]
    args["quality_loop"]["paper"]["memory"] = True
    terrain = plan(args, profile)[0]
    assert terrain["quality_loop"]["visual_feedback"] == {"legend": "bottom-left"}
    monkeypatch.setattr(
        preferences,
        "show",
        lambda scope: {scope: {"effective": {"legend": "bottom-right"}}},
    )
    args = paper_spec(tmp_path)
    args["quality_loop"]["paper"]["figures"] = ["terrain"]
    args["quality_loop"]["paper"]["memory"] = True
    terrain = plan(args, profile)[0]
    assert terrain["quality_loop"]["visual_feedback"] == {"legend": "bottom-right"}


def _catalog(tmp_path, entries):
    (tmp_path / "catalog.json").write_text(json.dumps(entries), encoding="utf8")


def test_retrieval_low_confidence_keeps_declared_structure(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "settings"))
    plate(tmp_path / "a.png")
    Image.new("RGB", (400, 300), "white").save(tmp_path / "blank.png")
    _catalog(
        tmp_path,
        [
            dict(
                category="gis",
                id="a",
                file="a.png",
                title="Scenario series",
                structure=dict(grid=[1, 3]),
            )
        ],
    )
    design, _, _ = gallery.select(
        dict(
            gallery=tmp_path,
            request="Scenario series",
            example=str(tmp_path / "blank.png"),
            memory=False,
        )
    )
    assert design["visual_search"]["fallback"] == "low_confidence"
    assert design["structure"]["grid"] == [1, 3]
    assert design["structure"]["grid_source"] == "declared"
    hit = design["matches"][0]["structure"]
    assert hit.get("grid_source") == "declared"


def test_retrieval_high_confidence_records_measured_structure(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "settings"))
    plate(tmp_path / "a.png")
    plate(tmp_path / "example.png")
    _catalog(
        tmp_path, [dict(category="gis", id="a", file="a.png", title="Scenario series")]
    )
    design, _, _ = gallery.select(
        dict(
            gallery=tmp_path,
            request="Scenario series",
            example=str(tmp_path / "example.png"),
            memory=False,
        )
    )
    assert design["visual_search"]["fallback"] is None
    assert design["visual_search"]["match_confidence"] >= 0.5
    assert design["structure"]["grid"] == [2, 2]
    assert design["structure"]["grid_source"] == "measured"
    assert design["reference_match"]["confidence"] >= 0.5
    assert design["reference_match"]["provenance"]["panels"]["candidate"] == "measured"


def test_ambiguous_retrieval_skips_measured_transfer(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "settings"))
    plate(tmp_path / "a.png")
    plate(tmp_path / "b.png")
    plate(tmp_path / "example.png")
    _catalog(
        tmp_path,
        [
            dict(category="gis", id="a", file="a.png", title="Scenario series"),
            dict(category="gis", id="b", file="b.png", title="Scenario series"),
        ],
    )
    design, _, _ = gallery.select(
        dict(
            gallery=tmp_path,
            request="Scenario series",
            example=str(tmp_path / "example.png"),
            memory=False,
        )
    )
    assert design["visual_search"]["fallback"] == "ambiguous"
    assert all("grid" not in hit["structure"] for hit in design["matches"])


def _phase8_similarity(query, candidate):
    distance = np.abs(np.subtract(query["coverage"], candidate["coverage"])).mean()
    aspect = min(1, abs(math.log2(query["aspect"] / candidate["aspect"])))
    grid = query["grid"] != candidate["grid"]
    return max(
        0.0, 1 - 0.60 * min(1.0, float(distance) * 3) - 0.20 * aspect - 0.20 * grid
    )


def test_phase95_ranking_improves_on_phase8(tmp_path):
    query = plate(tmp_path / "query.png", gap=40, hue=210)
    good = plate(tmp_path / "good.png", gap=40, hue=210)
    shifted = plate(tmp_path / "shifted.png", gap=110, hue=210)
    recolored = plate(tmp_path / "recolored.png", gap=40, hue=30)
    layouts, _ = descriptors([query, good, shifted, recolored], cache=False)
    query_layout, good_layout, shifted_layout, recolored_layout = layouts

    def isolate(layout):
        # Equal Phase 8 inputs: only Phase 9.5 facets may differ.
        return {
            **layout,
            "coverage": query_layout["coverage"],
            "aspect": query_layout["aspect"],
            "grid": query_layout["grid"],
        }

    for candidate in (isolate(good_layout), isolate(shifted_layout)):
        assert _phase8_similarity(query_layout, candidate) == pytest.approx(
            1.0, abs=1e-9
        )
    new_good = match(query_layout, isolate(good_layout))["score"]
    new_shifted = match(query_layout, isolate(shifted_layout))["score"]
    assert new_good == pytest.approx(1.0, abs=0.02)
    assert new_good - new_shifted >= 0.02

    # Palette separates two plates that Phase 8 scores identically.
    old_good = _phase8_similarity(query_layout, good_layout)
    old_recolored = _phase8_similarity(query_layout, recolored_layout)
    assert old_good - old_recolored <= 0.005
    good_match = match(query_layout, good_layout)
    recolored_match = match(query_layout, recolored_layout)
    assert good_match["geometry"] == pytest.approx(
        recolored_match["geometry"], abs=0.005
    )
    assert good_match["palette"] - recolored_match["palette"] >= 0.5
    assert good_match["score"] > recolored_match["score"]
    assert recolored_match["score"] < old_recolored
    assert good_match["score"] >= old_good


def test_descriptor_cache_and_legacy_compatibility(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "prefs"))
    path = plate(tmp_path / "a.png")
    first, hits = descriptors([path])
    assert first[0]["version"] == SCHEMA and hits == 0
    second, hits = descriptors([path])
    assert hits == 1 and second[0]["grid"] == [2, 2]
    legacy = {
        "coverage": first[0]["coverage"],
        "aspect": first[0]["aspect"],
        "grid": [2, 2],
    }
    assert similarity(legacy, first[0]) >= 0.9
    scored = match(legacy, first[0])
    assert 0.0 <= scored["confidence"] <= 1.0
    # A Phase 8 (layout-1) row must never be treated as a v2 hit.
    assert SCHEMA == 2


def test_blank_reference_is_rejected_and_uninformative(tmp_path):
    blank = tmp_path / "blank.png"
    Image.new("RGB", (400, 300), "white").save(blank)
    with pytest.raises(ValueError, match="Blank"):
        learn([str(blank)])
    descriptor = descriptors([blank], cache=False)[0][0]
    assert descriptor["content"] == 0
    assert descriptor["confidence"] == 0
    assert descriptor["evidence"]["panels"] == 0
    assert descriptor["grid"] is None
