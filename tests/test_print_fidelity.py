from PIL import Image
import pytest

from gismap_mcp.fidelity import compare
from gismap_mcp.qgis_worker.ranked import summarize
from gismap_mcp.qgis_worker.print_quality import evaluate

CFG = dict(
    components={"a": "A", "b": "B", "c": "C"}, name_field="name", unit="ha", top=2
)


def test_stacks_share_order_and_include_all_in_totals():
    data = summarize([dict(name="z", a=2, b=3, c=0), dict(name="a", a=1, b=4, c=0),
                      dict(name="b", a=0, b=0, c=1)], CFG)
    assert [r[0] for r in data["rows"]] == ["a", "z"]
    assert data["totals"] == [3, 7, 1, 11]
    assert data["count"] == 3


@pytest.mark.parametrize("value", [None, -1, float("nan"), float("inf"), "1"])
def test_no_silent_coercion(value):
    with pytest.raises(ValueError):
        summarize([dict(name="a", a=value, b=2, c=3)], CFG)


def test_duplicate_labels_and_bad_breaks():
    row = dict(name="a", a=1, b=2, c=3)
    with pytest.raises(ValueError):
        summarize([row, row], CFG)
    with pytest.raises(ValueError):
        summarize([row], dict(CFG, breaks=[1, 3, 2, 4]))


def test_quality_penalties():
    clean, scores = evaluate(dict(blank_tile_fraction=.1, ink_fraction=.28, min_pt=6.5,
                                  body_pt=7, title_pt=11))
    assert not clean["flags"] and not sum(scores.values())
    bad, scores = evaluate(dict(blank_tile_fraction=.7, ink_fraction=.04, min_pt=4,
                                body_pt=7, title_pt=7))
    assert set(bad["flags"]) == {"whitespace", "density", "small_text", "hierarchy"}
    assert min(scores.values()) > 0


def test_regression_localizes_lost_summary(tmp_path):
    reference, candidate = tmp_path / "a.png", tmp_path / "b.png"
    image = Image.new("RGB", (960, 768), "white")
    image.save(candidate)
    image.paste("#00776e", (470, 587, 910, 612))
    image.save(reference)
    assert compare(reference, reference, "ranked")["passed"]
    report = compare(reference, candidate, "ranked")
    assert not report["passed"]
    assert report["regions"]["map"]["passed"]
    assert not report["regions"]["composition"]["passed"]
