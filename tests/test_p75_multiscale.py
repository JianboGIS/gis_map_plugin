"""Real project reopen and multi-scale print checks."""
from pathlib import Path

import pytest
from tests import test_cartography_integration as cartography

CITIES = cartography.CITIES
backend = cartography.backend
qgis_installation = cartography.qgis_installation
sample_data = cartography.sample_data
tools = cartography.tools

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("count", [1, 2, 4, 6, 0])
def test_print(tools, backend, sample_data, tmp_path, count):
    params = dict(layers=[str(sample_data["points"])], lang="en",
                  project_path=str(tmp_path / f"print{count}.qgz"))
    if count:
        centers = [CITIES[i][1:3] for i in (0, 4, 3, 1, 2, 7)]
        boxes = [[x-1, y-1, x+1, y+1] for x, y in centers[:count]]
        params.update(
            preset="journal_detail_pair",
            panel_extents=[None, *boxes],
            locator={"auto": True, "layers": [0]},
            quality_loop=dict(
                print_width_mm=180, mode="fast", dpi=100, paper_style=True
            ),
        )
    else:
        layers = []
        for i in range(4):
            grid = tmp_path / f"scenario{i}.asc"
            rows = [
                " ".join(str(1 + x + y + 8 * i) for x in range(36)) for y in range(40)
            ]
            grid.write_text(
                "ncols 36\nnrows 40\nxllcorner 88\nyllcorner 18\ncellsize 1\n"
                + "\n".join(rows)
                + "\n",
                encoding="ascii",
            )
            grid.with_suffix(".prj").write_text(
                'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,'
                '298.257223563]],'
                'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]',
                encoding="ascii",
            )
            layers.append(
                dict(
                    path=str(grid),
                    name="Index",
                    style=dict(renderer="pseudocolor", min_value=0, max_value=100),
                )
            )
        params.update(
            preset="journal_series_4",
            panel_layers=[[i] for i in range(4)],
            layers=layers,
            lang="zh",
            panel_labels=[
                f"({letter}) 情景 Scenario {i}" for i, letter in enumerate("abcd")
            ],
        )
    result = tools["create_map_layout"].fn(**params)
    assert result["ok"], result
    assert Path(result["qpt_path"]).is_file()
    maps = result["layout"]["maps"]
    if count:
        assert len(maps) == count + 1
        loc = maps[0]["locator"]
        assert loc["visible"] and loc["context_intersects"], loc
    else:
        assert len(result["layout"]["legend"]["layers"]) == 1
        assert all(m["extent"] == maps[0]["extent"] for m in maps)
    exported = backend.execute("export_map", dict(project_path=params["project_path"],
                                                 formats=["png", "pdf"], dpi=150))
    assert exported["ok"], exported


def test_explicit_locator(tools, sample_data, tmp_path):
    create = tools["create_map_layout"].fn
    opts = dict(layers=[str(sample_data["points"])], preset="journal_compact")
    for name, box in [("valid", [40, -30, 170, 100]), ("invalid", [0, 0, 10, 10])]:
        result = create(**opts, project_path=str(tmp_path / f"{name}.qgz"),
                        locator=dict(auto=True, extent=box, size_mm=18))
        if name == "valid":
            assert result["ok"], result
            loc = result["layout"]["maps"][0]["locator"]
            assert loc["extent"] == pytest.approx(box)
            assert loc["size_mm"] == 18
        else:
            assert not result["ok"] and "locator.extent" in str(result)


def test_gutter_route():
    from gismap_mcp.qgis_worker.multiscale import _leader_segment

    target = dict(x_mm=100, y_mm=20, height_mm=30)
    obstacle = (60, 20, 95, 50)
    source = (10, 30, 15, 40)
    path = _leader_segment(source, target, [obstacle], [])
    assert len(path) == 4
    assert path[1][0] < 60 and path[2][0] > 95
    assert path[1][1] == path[2][1] and not 20 <= path[1][1] <= 50
    assert _leader_segment(source, target, [obstacle], [], limits=(20, 50)) is None


def test_vector_color_conflict(tools, sample_data, tmp_path):
    layers = [dict(path=str(sample_data["points"]), name=f"Scenario {i}",
                   style=dict(renderer="categorized", field="region", palette=palette))
              for i, palette in enumerate(("okabe_ito", "viridis"))]
    result = tools["create_map_layout"].fn(
        layers=layers, panel_layers=[[0], [1]], preset="journal_series_2",
        project_path=str(tmp_path / "conflict.qgz"))
    assert not result["ok"] and "vector classes" in str(result)


@pytest.mark.parametrize("offset", [0, -22000000])
def test_context_crs(tools, sample_data, tmp_path, offset):
    import json

    context = tmp_path / "context.geojson"
    context.write_text(json.dumps({
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
        "features": [{"type": "Feature", "properties": {},
                      "geometry": {"type": "Point", "coordinates": [x + offset, y]}}
                     for x, y in [(9000000, 2000000), (15000000, 6000000)]],
    }), encoding="utf8")
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"]), dict(path=str(context), visible=False)],
        preset="journal_compact", project_path=str(tmp_path / "mixed.qgz"),
        locator=dict(auto=True, layers=[1]))
    assert result["ok"], result
    loc = result["layout"]["maps"][0]["locator"]
    if offset:
        assert not loc["visible"] and loc["reason"] == "context_outside_main"
    else:
        assert loc["visible"] and loc["crs"] == "EPSG:4326"
        assert loc["extent"][2] < 180
