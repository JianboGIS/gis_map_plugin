from hashlib import sha256
import json

import pytest
from PIL import Image

from gismap_mcp import preferences as pref
from gismap_mcp import recipes
from gismap_mcp.server import create_server


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "本地样式"))


def report(tmp_path, name, color, pt=12):
    png = tmp_path / (name + ".png")
    Image.new("RGB", (10, 10), color).save(png)
    path = png.with_suffix(".json")
    path.write_text(
        json.dumps(
            {
                "design": {
                    "png": png.name,
                    "fingerprint": pref.fingerprint(png),
                    "scope": "ranked",
                    "values": {"title_pt": pt},
                }
            }
        )
    )
    return path


def test_preference_reads_are_pure():
    assert pref.show() == {}
    server = create_server(backend_factory=lambda: pytest.fail("unneeded QGIS"))
    tool = server._tool_manager.get_tool("list_cartography_presets")
    assert tool.fn("preferences") == {"ok": True, "preferences": {}}
    assert not pref.location().exists()


def test_learn_deduplicate_reject_undo_and_forget(tmp_path):
    red = report(tmp_path, "red", "red")
    blue = report(tmp_path, "blue", "blue")
    for path in [red, report(tmp_path, "copy", "red")]:
        assert not pref.feedback("approve", "ranked", path, ["title_pt"])["effective"]
    assert pref.feedback("approve", "ranked", blue, ["title_pt"])["learned"] == {
        "title_pt": 12
    }
    assert not pref.feedback("reject", "ranked", red, ["title_pt"])["learned"]
    assert pref.change("ranked", "undo")["effective"] == {"title_pt": 12}
    assert not pref.show("terrain")["terrain"]["effective"]
    assert pref.change("ranked", "set", {"title_pt": 13})["effective"]["title_pt"] == 13
    assert pref.change("ranked", "unset", ["title_pt"])["effective"]["title_pt"] == 12
    pref.change("ranked", "forget")
    assert pref.show() == {}


def test_changed_image_and_wrong_scope_are_rejected(tmp_path):
    path = report(tmp_path, "sample", "red")
    with pytest.raises(ValueError):
        pref.feedback("approve", "terrain", path, ["title_pt"])
    Image.new("RGB", (10, 10), "green").save(path.with_suffix(".png"))
    with pytest.raises(ValueError):
        pref.feedback("approve", "ranked", path, ["title_pt"])
    assert not pref.location().exists()


def test_tied_votes_do_not_override():
    for i, size in enumerate([11, 12, 11, 12]):
        state = pref.change(
            "series", "approve", {"title_pt": size}, sha256(str(i).encode()).hexdigest()
        )
    assert not state["learned"]


@pytest.mark.parametrize(
    "values",
    [
        {"title": "private"},
        {"stack_colors": ["#zzzzzz"]},
        {"title_pt": True},
        {"title_pt": 30},
        {"unit": "ha"},
        {"opacity": 0.4},
        {"north_arrow": "top-left"},
    ],
)
def test_only_scoped_design_values(values):
    with pytest.raises(ValueError):
        pref.change("ranked", "set", values)
    assert pref.show() == {}


def test_override_and_skip_and_freeze():
    params = dict(layers=[dict(path="my.tif")], project_path="out.qgz")
    pref.change("surface", "set", {"palette": "crameri_batlow", "title_pt": 12,
                                   "north_arrow": "top-left"})
    r = recipes.expand(
        params, dict(name="surface", design={"title_pt": 13}, palette="journal_relief")
    )
    assert r["_preference_sources"] == {"title_pt": "request", "north_arrow": "pinned"}
    assert r["layers"][0]["style"]["palette"] == "journal_relief"
    assert r["quality_loop"]["visual_feedback"]["north_arrow"] == "top-left"
    q = recipes.expand(
        dict(params, quality_loop=dict(visual_feedback=dict(north_arrow="top-right"))),
        "surface",
    )
    assert q["quality_loop"]["visual_feedback"]["north_arrow"] == "top-right"
    assert "north_arrow" not in q["_design"]
    assert "_design" not in recipes.expand(params, dict(name="surface", memory=False))
    assert pref.show("surface")["surface"]["effective"]["title_pt"] == 12
    frozen, paths = recipes.freeze(dict(params, recipe="surface"))
    assert paths == ["my.tif"] and "_preference_sources" not in frozen


def test_saved_layout_keeps_approved_design():
    pref.change("statistics", "set", {"title_pt": 12})
    recipes.folder().mkdir(parents=True)
    (recipes.folder() / "old.json").write_text(json.dumps(dict(
        map_statistics=dict(layer=0), layers=[dict(source=0)])))
    params = dict(layers=[dict(path="one.tif")])
    assert "_design" not in recipes.expand(params, "@old")
    revised = recipes.expand(params, dict(name="@old", design=dict(title_pt=10)))
    assert revised["_design"] == {"title_pt": 10}


def test_adaptive_design_survives_freeze_and_override():
    pref.change("zoning", "set", {"legend": "bottom-left"})
    recipe = dict(
        name="zoning",
        classes=[[1, "A"]],
        design=dict(legend="bottom-right", arrow_fraction=0.09),
    )
    spec, _ = recipes.freeze(dict(recipe=recipe, layers=["zones.tif"]))
    assert spec["_adaptive_furniture"]
    assert spec["quality_loop"]["visual_feedback"]["legend"] == "bottom-right"
    with pytest.raises(ValueError):
        pref.change("zoning", "set", {"arrow_fraction": .9})
