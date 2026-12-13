import pytest

from gismap_mcp.qgis_worker.quality_loop import (
    LayoutError, _curated_alternative, _repair, plan,
)


def test_render_only_effective_changes():
    baseline = {
        "visual": {"positions": {"north_arrow": "top-left", "legend": "bottom-right"}}
    }
    assert _curated_alternative(baseline, {"north_arrow": "top-left"}) == {
        "name": "alternative", "curated": True, "legend": "bottom-left"}
    assert not _curated_alternative(
        baseline, {"north_arrow": "top-left", "legend": "bottom-right"}
    )
    assert not _curated_alternative({}, {})
    assert not _repair([{"warnings": {}}], "Title")
    assert not _repair([{"warnings": {"similar_adjacent_colors": 1}}], "Title")
    assert _repair([{"warnings": {"legend_overflow": 1}}], "Title")["triggers"] == [
        "legend_overflow"
    ]


def test_quality_design_validation():
    args = {
        "quality_loop": {"purpose": "terrain", "design": {"title_pt": 12}},
        "layers": ["a.tif"],
    }
    assert plan(args)["purpose"] == "terrain"
    for design in ({"title_pt": 100}, {"panel_pt": 9}, {"palette": "viridis"}):
        args["quality_loop"]["design"] = design
        with pytest.raises(LayoutError):
            plan(args)
