"""Phase 10.0 focused tests: deterministic pagination and whole-set audit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gismap_mcp.batch import (
    PAGE_SIZES,
    audit_batch,
    batch_manifest,
    group_scale,
    normalize_ranges,
    paginate,
    panel_letter,
    scenario_groups,
)
from gismap_mcp.paper import consistency, plan


def scenario(index, *, name="NDVI", caption=None, region=None, group=None, time=None,
             min_value=0, max_value=1, palette=None, renderer="pseudocolor"):
    style = dict(renderer=renderer, min_value=min_value, max_value=max_value)
    if palette is not None:
        style["palette"] = palette
    spec = dict(
        role="scenario",
        path=f"{caption or index}.tif",
        caption=caption or f"S{index}",
        name=name,
        style=style,
    )
    if region is not None:
        spec["region"] = region
    if group is not None:
        spec["group"] = group
    if time is not None:
        spec["time"] = time
    return spec


def paper_args(layers, *, figures=("series",), project="paper.qgz", **brief):
    return dict(
        project_path=project,
        layers=layers,
        quality_loop=dict(
            paper=dict(
                request="compare scenarios",
                figures=list(figures),
                memory=False,
                **brief,
            )
        ),
    )


def batch_entry(project, *, figure=1, page=1, pages=1, group="G", indicator="NDVI",
                region="A", low=0, high=1, palette="viridis", renderer="pseudocolor",
                panels=None, scenarios=None, style=None, review_required=False):
    panels = panels or [dict(index=0, label="(a) S0", scenario="S0")]
    data = dict(
        title="t",
        project=project,
        image=project + ".preview.png",
        png=Path(project).with_suffix(".png").name,
        pdf=Path(project).with_suffix(".pdf").name,
        review_required=review_required,
        style=dict(panels=[panel["label"] for panel in panels])
        if style is None
        else style,
        batch=dict(
            figure=figure,
            page=page,
            pages=pages,
            group=group,
            indicator=indicator,
            region=region,
            range=dict(min=low, max=high),
            palette=palette,
            renderer=renderer,
            panels=panels,
            scenarios=scenarios or [panel["scenario"] for panel in panels],
            expected_project=project,
        ),
    )
    return data


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("count,expected", [
    (2, [2]), (3, [3]), (4, [4]), (5, [3, 2]), (6, [6]), (7, [4, 3]),
    (8, [4, 4]), (9, [6, 3]), (10, [6, 4]), (11, [4, 4, 3]), (12, [6, 6]),
    (13, [6, 4, 3]), (14, [6, 4, 4]), (15, [6, 6, 3]), (16, [6, 6, 4]),
    (17, [6, 4, 4, 3]), (18, [6, 6, 6]), (19, [6, 6, 4, 3]), (20, [6, 6, 4, 4]),
])
def test_paginate_supported_grid_sizes_and_odd_tails(count, expected):
    assert paginate(count) == expected
    assert paginate(count) == paginate(count)
    assert sum(expected) == count
    assert all(size in PAGE_SIZES for size in expected)


def test_paginate_is_minimal_and_bounded_across_a_long_range():
    for count in range(2, 121):
        sizes = paginate(count)
        assert sum(sizes) == count
        assert all(2 <= size <= 6 for size in sizes)
        assert (count + 5) // 6 <= len(sizes) <= (count + 1) // 2
        neighbours = [abs(left - right) for left, right in zip(sizes, sizes[1:])]
        assert not neighbours or max(neighbours) <= 3


def test_paginate_rejects_unprintable_or_invalid_counts():
    for bad in (0, 1, -3, 2.0, True, "5"):
        with pytest.raises(ValueError):
            paginate(bad)


def test_panel_letters_continue_after_z():
    assert [panel_letter(index) for index in (0, 3, 25)] == ["a", "d", "z"]
    assert [panel_letter(index) for index in (26, 27, 51, 52)] == [
        "aa",
        "ab",
        "az",
        "ba",
    ]
    with pytest.raises(ValueError):
        panel_letter(-1)


# ---------------------------------------------------------------------------
# Compatible groups and explicit scales
# ---------------------------------------------------------------------------

def test_scenario_groups_split_region_and_indicator_units():
    layers = [
        scenario(0, region="A区", caption="A-2020"),
        scenario(1, region="A区", caption="A-2021"),
        scenario(2, region="B区", caption="B-2020"),
        scenario(3, name="NPP (gC/m2)", region="A区", caption="NPP-2020"),
    ]
    groups = scenario_groups(layers, [0, 1, 2, 3])
    assert [group["indicator"] for group in groups] == ["NDVI", "NDVI", "NPP (gC/m2)"]
    assert [group["region"] for group in groups] == ["A区", "B区", "A区"]
    assert [group["members"] for group in groups] == [[0, 1], [2], [3]]
    assert groups[0]["label"] == "NDVI · A区"


def test_scenario_groups_explicit_group_still_rejects_unit_or_extent_conflicts():
    with pytest.raises(ValueError, match="indicator"):
        scenario_groups(
            [scenario(0, group="g"), scenario(1, name="other", group="g")], [0, 1]
        )
    with pytest.raises(ValueError, match="region"):
        scenario_groups(
            [scenario(0, region="A", group="g"), scenario(1, region="B", group="g")],
            [0, 1],
        )
    # Mixed metadata is a strict planning error, never a silent merge.
    with pytest.raises(ValueError, match="region"):
        scenario_groups([scenario(0, region="A"), scenario(1)], [0, 1])
    with pytest.raises(ValueError, match="group"):
        scenario_groups([scenario(0, group="g"), scenario(1)], [0, 1])


def test_scenario_groups_require_names_captions_and_unique_times():
    with pytest.raises(ValueError, match="indicator name"):
        scenario_groups([dict(role="scenario", path="a.tif", caption="a"),
                         dict(role="scenario", path="b.tif", caption="b")], [0, 1])
    with pytest.raises(ValueError, match="caption"):
        scenario_groups(
            [scenario(0, caption="same"), scenario(1, caption="same")], [0, 1]
        )
    with pytest.raises(ValueError, match="times"):
        scenario_groups([scenario(0, time="2020", caption="a"),
                         scenario(1, time="2020", caption="b")], [0, 1])
    with pytest.raises(ValueError, match="at least two"):
        scenario_groups([scenario(0)], [0])


def test_group_scale_requires_reliable_explicit_inputs():
    layers = [
        scenario(0), scenario(1, max_value=100),
    ]
    group = scenario_groups(layers, [0, 1])[0]
    with pytest.raises(ValueError, match="max_value"):
        group_scale(layers, group, {})
    layers = [
        scenario(0, min_value=None, max_value=None),
        scenario(1, min_value=None, max_value=None),
    ]
    group = scenario_groups(layers, [0, 1])[0]
    with pytest.raises(ValueError, match="min_value/max_value"):
        group_scale(layers, group, {})
    # An explicit range fills the scale only for the matching indicator.
    scale = group_scale(layers, group, normalize_ranges({"NDVI": [0, 1]}))
    assert scale["min"] == 0 and scale["max"] == 1
    # A partially declared style is completed from paper.ranges, never guessed.
    mixed = [
        scenario(0, min_value=0, max_value=1),
        scenario(1, min_value=None, max_value=None),
    ]
    mixed_group = scenario_groups(mixed, [0, 1])[0]
    assert group_scale(mixed, mixed_group, normalize_ranges({"NDVI": [0, 1]})) == dict(
        min=0.0, max=1.0, palette=None, renderer="pseudocolor")
    # Without a declared range a missing bound stays an error.
    with pytest.raises(ValueError, match="min_value/max_value"):
        group_scale(mixed, mixed_group, {})
    layers = [scenario(0, palette="viridis"), scenario(1, palette="batlow")]
    group = scenario_groups(layers, [0, 1])[0]
    with pytest.raises(ValueError, match="palette"):
        group_scale(layers, group, {})


def test_normalize_ranges_rejects_unknown_shapes():
    assert normalize_ranges(None) == {}
    assert normalize_ranges({"NDVI": [0, 1]}) == {"NDVI": (0.0, 1.0)}
    assert normalize_ranges({"NDVI": {"min": 0, "max": 2}}) == {"NDVI": (0.0, 2.0)}
    for bad in ({"NDVI": [1, 0]}, {"NDVI": [0]}, {"NDVI": {"min": 0}},
                {"NDVI": [0, float("nan")]}, "x", {"": [0, 1]}):
        with pytest.raises(ValueError):
            normalize_ranges(bad)


# ---------------------------------------------------------------------------
# plan(): pagination, grouping, boundary keys
# ---------------------------------------------------------------------------

def test_plan_single_page_series_keeps_legacy_title_and_output_name():
    args = paper_args(
        [scenario(index) for index in range(6)], region="测试", metric="适宜性"
    )
    jobs = plan(args, None)
    assert len(jobs) == 1
    assert jobs[0]["project_path"] == "fig01_series.qgz"
    assert jobs[0]["title"] == "测试适宜性情景对比"
    assert jobs[0]["panel_labels"] == [f"({letter}) S{index}"
                                       for index, letter in enumerate("abcdef")]
    assert jobs[0]["_batch"]["pages"] == 1 and jobs[0]["_batch"]["page"] == 1


def test_plan_paginates_eight_scenarios_with_continuous_letters():
    layers = [scenario(index, caption=f"S{index}") for index in range(8)]
    args = paper_args(layers)
    original = json.dumps(args, sort_keys=True, default=str)
    jobs = plan(args, None)
    assert len(jobs) == 2
    assert [job["project_path"] for job in jobs] == [
        "fig01_series_p01.qgz", "fig01_series_p02.qgz"]
    assert [job["panel_labels"] for job in jobs] == [
        ["(a) S0", "(b) S1", "(c) S2", "(d) S3"],
        ["(e) S4", "(f) S5", "(g) S6", "(h) S7"],
    ]
    assert jobs[0]["panel_layers"] == [[0], [1], [2], [3]]
    assert jobs[1]["panel_layers"] == [[0], [1], [2], [3]]
    assert [job["_batch"]["page"] for job in jobs] == [1, 2]
    assert {job["_batch"]["figure"] for job in jobs} == {1}
    assert all(job["quality_loop"]["purpose"] == "series" for job in jobs)
    # The worker boundary keeps exactly the old layer keys.
    for job in jobs:
        for spec in job["layers"]:
            assert not ({"group", "time", "region", "caption"} & set(spec))
            assert spec["style"]["min_value"] == 0 and spec["style"]["max_value"] == 1
    # Planning never mutates the caller's arguments.
    assert json.dumps(args, sort_keys=True, default=str) == original


def test_plan_odd_tail_five_scenarios_uses_three_plus_two():
    jobs = plan(paper_args([scenario(index) for index in range(5)]), None)
    assert [job["_batch"]["page_size"] for job in jobs] == [3, 2]
    assert [job["panel_labels"] for job in jobs] == [
        ["(a) S0", "(b) S1", "(c) S2"], ["(d) S3", "(e) S4"]]


def test_plan_separates_regions_into_their_own_jobs_and_extents():
    layers = [
        scenario(0, region="A区", caption="A-2020"),
        scenario(1, region="A区", caption="A-2021"),
        scenario(2, region="B区", caption="B-2020"),
        scenario(3, region="B区", caption="B-2021"),
    ]
    jobs = plan(paper_args(layers), None)
    assert len(jobs) == 2
    assert [job["_batch"]["region"] for job in jobs] == ["A区", "B区"]
    assert [job["_batch"]["indicator"] for job in jobs] == ["NDVI", "NDVI"]
    assert [Path(spec["path"]).name for spec in jobs[0]["layers"]] == [
        "A-2020.tif",
        "A-2021.tif",
    ]
    assert [Path(spec["path"]).name for spec in jobs[1]["layers"]] == [
        "B-2020.tif",
        "B-2021.tif",
    ]
    assert jobs[0]["title"] != jobs[1]["title"]
    assert [job["project_path"] for job in jobs] == [
        "fig01_series_g1_ndvi_a.qgz", "fig02_series_g2_ndvi_b.qgz"]


def test_plan_keeps_different_indicator_units_in_separate_scales():
    layers = [
        scenario(0, name="NDVI (unitless)", caption="NDVI-a"),
        scenario(1, name="NDVI (unitless)", caption="NDVI-b"),
        scenario(2, name="NPP (gC/m2)", caption="NPP-a", min_value=0, max_value=500),
        scenario(3, name="NPP (gC/m2)", caption="NPP-b", min_value=0, max_value=500),
    ]
    jobs = plan(paper_args(layers), None)
    assert len(jobs) == 2
    assert [job["_batch"]["range"] for job in jobs] == [
        {"min": 0, "max": 1}, {"min": 0, "max": 500}]
    assert {Path(spec["path"]).name for spec in jobs[0]["layers"]} == {
        "NDVI-a.tif",
        "NDVI-b.tif",
    }
    assert {Path(spec["path"]).name for spec in jobs[1]["layers"]} == {
        "NPP-a.tif",
        "NPP-b.tif",
    }


def test_plan_declared_ranges_fill_missing_bounds_and_reject_conflicts():
    layers = [scenario(0, min_value=None, max_value=None),
              scenario(1, min_value=None, max_value=None)]
    args = paper_args(layers, ranges={"NDVI": [0, 2]})
    jobs = plan(args, None)
    assert all(spec["style"]["max_value"] == 2 for spec in jobs[0]["layers"])
    layers = [
        scenario(0, min_value=0, max_value=1),
        scenario(1, min_value=0, max_value=1),
    ]
    with pytest.raises(ValueError, match="max_value"):
        plan(paper_args(layers, ranges={"NDVI": [0, 2]}), None)
    with pytest.raises(ValueError, match="no matching scenarios"):
        plan(paper_args(layers, ranges={"NPP": [0, 2]}), None)


def test_plan_multi_page_shares_one_range_and_grid_only_when_it_fits():
    profile = dict(structure={"grid": [2, 2], "grid_source": "declared"},
                   confidence=0.9, evidence={})
    jobs = plan(paper_args([scenario(index) for index in range(8)]), profile)
    assert [job["quality_loop"]["reference_layout"]["grid"] for job in jobs] == [
        [2, 2],
        [2, 2],
    ]
    profile = dict(structure={"grid": [2, 3], "grid_source": "declared"},
                   confidence=0.9, evidence={})
    jobs = plan(paper_args([scenario(index) for index in range(8)]), profile)
    assert all(
        "grid" not in job["quality_loop"].get("reference_layout", {}) for job in jobs
    )


# ---------------------------------------------------------------------------
# Whole-set audit and manifest
# ---------------------------------------------------------------------------

def test_plan_explicit_groups_keep_independent_pages_and_audit_rows():
    layers = [
        scenario(0, group="winter", caption="winter-2020"),
        scenario(1, group="winter", caption="winter-2021"),
        scenario(2, group="summer", caption="summer-2020"),
        scenario(3, group="summer", caption="summer-2021"),
    ]
    jobs = plan(paper_args(layers), None)
    assert len(jobs) == 2
    assert [job["_batch"]["group"] for job in jobs] == ["winter", "summer"]
    assert [job["_batch"]["group_key"][0] for job in jobs] == ["winter", "summer"]
    assert [Path(spec["path"]).name for spec in jobs[0]["layers"]] == [
        "winter-2020.tif",
        "winter-2021.tif",
    ]
    assert [Path(spec["path"]).name for spec in jobs[1]["layers"]] == [
        "summer-2020.tif",
        "summer-2021.tif",
    ]
    thematic, completeness = audit_batch([
        dict(project=job["project_path"], review_required=False,
             style=dict(panels=[panel["label"] for panel in job["_batch"]["panels"]]),
             batch=job["_batch"]) for job in jobs])
    assert len(thematic["groups"]) == 2
    assert thematic["issues"] == []
    assert completeness["ok"] is True


def test_manifest_is_ordered_and_unique():
    entries = [
        batch_entry("fig01_series_p01.qgz", page=1, pages=2,
                    panels=[dict(index=0, label="(a) S0", scenario="S0")],
                    scenarios=["S0", "S1"]),
        batch_entry("fig01_series_p02.qgz", page=2, pages=2,
                    panels=[dict(index=1, label="(b) S1", scenario="S1")],
                    scenarios=["S0", "S1"]),
    ]
    manifest = batch_manifest(entries)
    assert manifest["pages"] == 2
    assert manifest["unique"] is True
    assert manifest["outputs"] == ["fig01_series_p01.qgz", "fig01_series_p01.png",
                                   "fig01_series_p01.pdf", "fig01_series_p02.qgz",
                                   "fig01_series_p02.png", "fig01_series_p02.pdf"]
    assert manifest["figures"][0]["files"] == [
        "fig01_series_p01.qgz",
        "fig01_series_p02.qgz",
    ]
    entries[1]["project"] = entries[0]["project"]
    assert batch_manifest(entries)["unique"] is False


def test_audit_detects_missing_page_duplicate_and_missing_output(tmp_path):
    entries = [
        batch_entry("fig01_series_p01.qgz", page=1, pages=3,
                    panels=[dict(index=0, label="(a) S0", scenario="S0")],
                    scenarios=["S0", "S1", "S2"]),
        batch_entry("fig01_series_p01.qgz", page=1, pages=3,
                    panels=[dict(index=0, label="(a) S0", scenario="S0")],
                    scenarios=["S0", "S1", "S2"]),
    ]
    (tmp_path / "fig01_series_p01.qgz").write_text("qgz")
    thematic, completeness = audit_batch(entries, tmp_path)
    assert thematic["issues"] == []
    fields = {issue["field"] for issue in completeness["issues"]}
    assert "completeness/duplicate_output" in fields
    assert "completeness/duplicate_page" in fields
    assert completeness["missing_pages"] == [dict(figure=1, pages=[2, 3])]
    assert completeness["duplicate_outputs"] == ["fig01_series_p01.qgz"]
    assert {item["kind"] for item in completeness["missing_outputs"]} == {"png", "pdf"}
    assert completeness["ok"] is False


def test_audit_flags_thematic_drift_inside_a_group():
    entries = [
        batch_entry(
            "a.qgz",
            page=1,
            pages=2,
            low=0,
            high=1,
            panels=[dict(index=0, label="(a) S0", scenario="S0")],
            scenarios=["S0", "S1"],
            style=dict(
                panels=["(a) S0"], ramps={"NDVI": [[0, "#000000"], [1, "#ffffff"]]}
            ),
        ),
        batch_entry(
            "b.qgz",
            page=2,
            pages=2,
            low=0,
            high=1,
            panels=[dict(index=1, label="(b) S1", scenario="S1")],
            scenarios=["S0", "S1"],
            style=dict(
                panels=["(b) S1"], ramps={"NDVI": [[0, "#ff0000"], [1, "#00ff00"]]}
            ),
        ),
    ]
    thematic, completeness = audit_batch(entries)
    fields = {issue["field"] for issue in thematic["issues"]}
    assert "thematic/rendered_ramp" in fields
    assert completeness["ok"] is True
    assert thematic["groups"][0]["consistent"] is False


def test_audit_flags_same_indicator_split_across_groups():
    entries = [
        batch_entry("a.qgz", group="A区", region="A区", low=0, high=1),
        batch_entry("b.qgz", group="B区", region="B区", low=0, high=10),
    ]
    thematic, _ = audit_batch(entries)
    assert "thematic/range:NDVI" in {issue["field"] for issue in thematic["issues"]}
    assert entries[1]["batch"]["group"] == "B区"


def test_consistency_marks_missing_output_for_review(tmp_path):
    entry = batch_entry("fig01_series_p01.qgz", page=1, pages=1)
    entry["review_required"] = False
    (tmp_path / "fig01_series_p01.qgz").write_text("qgz")
    check = consistency([entry], tmp_path)
    assert check["completeness"]["ok"] is False
    assert any(
        issue["field"].startswith("completeness/output:") for issue in check["issues"]
    )
    assert entry["review_required"] is True


def test_consistency_legacy_entries_keep_their_issues_unchanged():
    first = dict(project="a", style=dict(family="A", frame_mm=[.22], panels=["(a) One"],
                                        palettes={"rice": [[1, "rice", "#00aa00"]]}))
    second = dict(
        project="b",
        style=dict(
            family="B",
            frame_mm=[0.20],
            panels=["(b) Two"],
            palettes={"rice": [[1, "rice", "#ff0000"]]},
        ),
    )
    check = consistency([first, second])
    assert {row["field"] for row in check["issues"]} == {
        "family", "frame_mm", "panels", "palette/rice"}
    assert check["completeness"]["ok"] is True
