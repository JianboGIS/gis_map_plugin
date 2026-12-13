import pytest

from gismap_mcp.qgis_worker.print_quality import balance, composition, evaluate
from gismap_mcp.qgis_worker.quality_loop import LayoutError, plan, rank
from gismap_mcp.paper import consistency


def test_symmetry_and_legibility():
    tiles = [[0]*16 for _ in range(12)]
    assert not balance(tiles)
    tiles = [[1]*8+[0]*8 for _ in range(12)]
    a, b = balance(tiles), balance([r[::-1] for r in tiles])
    assert a["center"] == [.25, .5] and b["center"] == [.75, .5]
    assert a["blank_delta"] == [-1, 0]
    _, partial = composition(a, {"maps": []})
    _, even = composition(balance([[1]*16]*12), {"maps": []})
    assert sum(partial.values()) > sum(even.values())
    assert "hierarchy" in evaluate(dict(title_pt=8, body_pt=8))[0]["flags"]


def test_proportions_and_clearance():
    frame = dict(rect_mm=dict(width_mm=100, height_mm=140),
                 north_arrow=dict(visible=True, size_mm=3), legend=dict(clearance_mm=2))
    metrics, costs = composition({}, dict(maps=[frame]))
    assert metrics["arrow_ratios"] == [.03]
    assert costs["breathing_room"] > 0 and costs["proportions"] > 0


def test_curated_validation_and_priority():
    args = dict(layers=["map.tif"], quality_loop=dict(mode="curated", paper_style=True))
    assert plan(args)["dpi"] == 600
    rows = [dict(labels=7, export_ok=True, warnings={"overlap": 1}, penalties={}),
            dict(labels=7, export_ok=True, warnings={}, penalties={"balance": 3})]
    assert rank(rows) is rows[1]
    args["quality_loop"]["paper_style"] = "false"
    with pytest.raises(LayoutError, match="booleans"):
        plan(args)


def test_paper_style_drift():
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
    assert not consistency([first, first])["issues"]
    assert {x["field"] for x in consistency([first, second])["issues"]} == {
        "family", "frame_mm", "panels", "palette/rice"}
    assert second["review_required"]
