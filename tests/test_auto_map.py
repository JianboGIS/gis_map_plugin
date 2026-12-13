import json

import pytest

from gismap_mcp import approved_maps, recipes
from gismap_mcp.qgis_worker import auto_map
from gismap_mcp.qgis_worker.layout import LayoutError


def job(*layers, **opts):
    return dict(
        layers=[{"path": p} for p in layers],
        auto_recipe=dict(plan_only=True, **opts),
        project_path="result.qgz",
    )


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    vector = dict(
        kind="vector",
        count=30,
        geometry="polygon",
        numeric=["a_ha", "b_ha", "c_ha", "total_ha"],
        strings=["place"],
        metres=True,
        crs="EPSG:32649",
        role=None,
    )
    raster = dict(
        kind="raster",
        codes=[0, 2, 9],
        categories={2: "forest"},
        limits=[0, 9],
        metres=True,
        crs="EPSG:32649",
        role=None,
        stem="land",
    )
    options = {"units": vector, "town": dict(vector, count=1), "land": raster,
               "dem": dict(raster, stem="dem_10", codes=None, limits=[-10, 12]),
               "temp": dict(raster, stem="temp", codes=None, limits=[0, 42])}
    monkeypatch.setattr(auto_map, "inspect", lambda s, details: options[s["path"]])
    return options


def test_area_ranking_and_manual_field(profiles):
    profiles["units"]["numeric"].remove("total_ha")
    result, match, dry = auto_map.resolve(job("town", "units", request="面积排名前5"))
    assert dry and match["workflow"] == "ranked"
    cfg = result["map_statistics"]["ranked"]
    assert cfg["top"] == 5 and cfg["unit"] == "ha"
    assert cfg["components"] == {"a_ha": "a", "b_ha": "b", "c_ha": "c"}
    _, match, _ = auto_map.resolve(job("units", field="c_ha"))
    assert match["workflow"] == "choropleth" and match["recipe"]["field"] == "c_ha"


def test_missing_units_never_guessed(profiles):
    profiles["units"]["numeric"] = ["first", "second", "third"]
    for goal in ("rank", "choropleth"):
        with pytest.raises(LayoutError) as error:
            auto_map.resolve(job("units", request=goal))
        assert error.value.code == "MAP_INPUT_REQUIRED"


def test_zero_is_a_valid_code_and_unknown_names_stay_neutral(profiles):
    result, match, _ = auto_map.resolve(job("land"))
    assert match["recipe"]["classes"] == [[0, "编码 0"], [2, "forest"], [9, "编码 9"]]
    assert result["layers"][0]["style"]["renderer"] == "paletted"
    with pytest.raises(LayoutError):
        auto_map.resolve(job("land", classes=[[2, "forest"]]))


def test_statistics_and_profile(profiles):
    result, match, _ = auto_map.resolve(job("town", "land", request="各类占比"))
    assert match["workflow"] == "statistics"
    assert result["map_statistics"]["charts"] == ["bars"]
    result, match, _ = auto_map.resolve(job("dem", "land", line=[[0, 0], [1, 1]]))
    assert (
        result["layers"][result["map_statistics"]["profile"]["layer"]]["path"] == "dem"
    )
    profiles["land"]["metres"] = False
    with pytest.raises(LayoutError):
        auto_map.resolve(job("land", request="占比"))


def test_shared_scale_and_surface(profiles):
    assert auto_map.resolve(job("temp"))[1]["workflow"] == "surface"
    assert auto_map.resolve(job("dem"))[1]["workflow"] == "terrain"
    with pytest.raises(LayoutError):
        auto_map.resolve(job("temp", "dem", request="对比"))
    result, match, _ = auto_map.resolve(
        job("temp", "dem", request="对比", metric="test")
    )
    assert match["recipe"]["range"] == [-10, 42]
    assert result["panel_labels"] == ["temp", "dem_10"]


def test_dense_nonoverlapping_windows():
    grid = [[0]*96 for _ in range(96)]
    grid[10][30] = 100
    with pytest.raises(LayoutError):
        auto_map.windows(grid, 0, 100, 100, 100)
    grid[80][80] = 80
    _, a, b = auto_map.windows(grid, 0, 100, 100, 100)
    assert a[0] < 31.5 < a[2] and b[0] < 84 < b[2] and a[2] < b[0]


def test_binding_is_content_based_and_invalidates(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    a, b = tmp_path / "first.tif", tmp_path / "second.gpkg"
    a.write_bytes(b"image")
    b.write_bytes(b"boundary")
    recipes.folder().mkdir()
    target = recipes.folder() / "local.json"
    target.write_text(json.dumps(dict(layers=[dict(source=0), dict(source=1)])))
    approved_maps.bind("local", "zoning", [a, b])
    assert approved_maps.lookup([b, a], "zoning") == ("local", "zoning", [1, 0])
    assert not approved_maps.lookup([a, b], "statistics")
    a.write_bytes(b"other")
    assert not approved_maps.lookup([b, a], "zoning")
    a.write_bytes(b"image")
    target.write_text("{}")
    assert not approved_maps.lookup([b, a], "zoning")
