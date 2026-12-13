import json

import pytest

from gismap_mcp.recipes import catalog, expand, freeze
from gismap_mcp.server import create_server


CLASSES = [[0, "Water", "#1689ae"], [2, "Rice"]]


def request(*paths, **kwargs):
    return dict(layers=[dict(path=p) for p in paths], project_path="map.qgz", **kwargs)


def test_template_defaults_and_overrides():
    params = request("v.gpkg", "outline.shp", quality_loop={"mode": "fast", "dpi": 150})
    job = expand(params, dict(name="choropleth", field="mu", label_field="district"))
    assert job["layers"][0]["style"]["color"] == "transparent"
    assert job["layers"][1]["style"]["labels"]["field"] == "district"
    assert "style" not in params["layers"][0]
    assert job["quality_loop"] == dict(mode="fast", dpi=150, reuse=True, compact=True)
    assert (
        expand(request("dem.tif"), "terrain")["layers"][0]["style"]["palette"]
        == "journal_relief"
    )


def test_series_context_and_range():
    job = expand(request("a.tif", "b.tif", "context.gpkg", panel_labels=["A", "B"]),
                 dict(name="series", range=[0, 100], metric="Index"))
    assert job["panel_layers"] == [[0, 1], [0, 2]]
    assert job["layers"][1]["style"] == job["layers"][2]["style"]
    assert job["quality_loop"]["purpose"] == "series"


def test_profile_dem_reindex():
    job = expand(
        request("r.tif", "dem.tif", "border.gpkg"),
        dict(name="statistics", classes=CLASSES, values=[2], line=[[1, 2], [4, 5]]),
    )
    assert job["map_statistics"]["layer"] == 1
    assert job["map_statistics"]["profile"]["layer"] == 2
    assert not job["layers"][2]["visible"]
    assert job["layers"][1]["style"]["classes"][0]["value"] == 0


def test_detail_shared_context():
    boxes = [None, [1, 1, 2, 2], [2, 2, 3, 3]]
    job = expand(request("r.tif", "border.gpkg", panel_extents=boxes),
                 dict(name="detail", classes=CLASSES))
    assert job["panel_layers"] == [[0, 1]] * 3
    assert job["panel_extents"] == boxes


def test_background_never_changes_statistics_source():
    params = request("class.tif", "dem.tif", "boundary.gpkg", "vegetation.tif")
    params["layers"][-1]["role"] = "background"
    job = expand(params, dict(name="statistics", classes=CLASSES, values=[0],
                              line=[[0, 1], [2, 3]]))
    assert job["layers"][-1]["legend"] is False
    assert job["layers"][job["map_statistics"]["layer"]]["path"] == "class.tif"
    assert job["layers"][job["map_statistics"]["profile"]["layer"]]["visible"] is False


@pytest.mark.parametrize("bad", [
    "@../unsafe", "unknown", {"name": "zoning", "classes": CLASSES * 2},
    {"name": "statistics", "classes": CLASSES, "values": [1]},
    {"name": "detail", "classes": CLASSES}, {"name": "terrain", "range": [9, 2]},
    {"name": "terrain", "typo": True}, {"name": "series", "metric": "m"},
    {"name": "choropleth", "field": ""},
])
def test_bad_recipe(bad):
    with pytest.raises(ValueError):
        expand(request("a.tif"), bad)


def test_saved_recipe_slots(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    folder = tmp_path / "recipes"
    folder.mkdir()
    original = request(
        "a.gpkg", "a.gpkg", "b.tif", title="Prior", preset="journal_compact"
    )
    spec, sources = freeze(original)
    assert sources == ["a.gpkg", "b.tif"]
    assert "a.gpkg" not in json.dumps(spec) and "project_path" not in spec
    path = folder / "local.json"
    path.write_text(json.dumps(spec))
    assert catalog()["saved"] == ["@local"]
    result = expand(request("x.gpkg", "y.tif", title="New"), "@local")
    assert result["title"] == "New" and result["preset"] == "journal_compact"
    assert [x["path"] for x in result["layers"]] == ["x.gpkg", "x.gpkg", "y.tif"]
    with pytest.raises(ValueError):
        expand(request("x.gpkg"), "@local")
    spec["layers"][0]["style_path"] = "bad.qml"
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError):
        expand(request("x.gpkg", "y.tif"), "@local")


def test_freeze_builtin_retains_purpose_and_not_sampling(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    folder = tmp_path / "recipes"
    folder.mkdir()
    spec, paths = freeze(dict(layers=["a.tif", "b.tif", "border.gpkg"],
                              recipe=dict(name="series", metric="m", range=[0, 10]),
                              quality_loop={"vision": "sampling", "dpi": 120},
                              panel_labels=["A", "B"]))
    (folder / "series.json").write_text(json.dumps(spec))
    result = expand(request(*paths), "@series")
    assert result["quality_loop"]["purpose"] == "series"
    assert result["quality_loop"]["dpi"] == 600
    assert "vision" not in result["quality_loop"]
    assert result["panel_layers"] == [[0, 1], [0, 2]]


def test_discovery_and_validation_without_worker(tmp_path):
    def fail():
        pytest.fail("unnecessary QGIS startup")
    server = create_server(backend_factory=fail)
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    assert "ranked" in tools["list_cartography_presets"]("recipes")["builtins"]
    layer = tmp_path / "v.geojson"
    layer.write_text("{}")
    result = tools["create_map_layout"](
        [str(layer)], str(tmp_path / "map.qgz"), recipe="choropleth"
    )
    assert result["error"]["code"] == "INVALID_PARAMETER"
