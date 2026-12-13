import json
from xml.etree import ElementTree

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker import layout_furniture as furniture
from gismap_mcp.qgis_worker import styling
from gismap_mcp.utils.presets import load_presets


def test_hemisphere_suffixes_and_fractional_ticks():
    for preset in load_presets(user_dir="").layouts.values():
        if preset.grid.get("annotation_format") == "custom":
            expression = preset.grid["annotation_expression"]
            assert all(f"'{letter}'" in expression for letter in "EWNS")
            assert "abs(@grid_number)" in expression
    assert [
        furniture.annotation_precision(i) for i in (10, 2.5, 0.25, 0.01, 0.025)
    ] == [0, 1, 2, 2, 3]


def test_scale_uses_standard_segments():
    for limit, segment in (
        (0.26, 0.25),
        (1.25, 1),
        (2.45, 2),
        (4, 2.5),
        (9, 5),
        (24, 20),
    ):
        assert furniture.scale_segment_limit(limit) == pytest.approx(segment)
    assert furniture.scale_segment_candidates(5, narrow=False) == [5, 2.5, 2]
    assert furniture.scale_segment_candidates(2.5, narrow=False) == [2.5, 2, 1]
    assert furniture.scale_segment_candidates(2.5, narrow=True) == [2.5]


def test_lab_midpoint_and_round_trip():
    assert styling.interpolate_palette(["#000", "#fff"], 3, space="cielab") == [
        "#000000", "#777777", "#FFFFFF",
    ]
    colors = ["#FF0000", "#125C8F", "#00FF00", "#0000FF"]
    assert styling.interpolate_palette(colors, 4, space="cielab") == colors


def test_jenks_large_sample_preserves_extrema_and_clusters():
    data = [group * 100 + i / 100 for group in range(3) for i in range(1000)]
    data[-1] = 225.0
    boundaries = styling.jenks_breaks(data, 3)
    assert boundaries[0] == 0 and boundaries[-1] == 225
    assert boundaries[1:3] == pytest.approx([9.99, 109.99], abs=.03)


@pytest.fixture(scope="module")
def backend():
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    worker = HeadlessWorkerBackend(installation=installation, pool_size=1)
    try:
        yield worker
    finally:
        worker.close()


def _qml(backend, source, **style):
    target = source.with_suffix(".qml")
    backend.execute(
        "style_layer",
        {"input_path": str(source), "style_path": str(target), "style": style},
    )
    return ElementTree.parse(target)


@pytest.mark.integration
def test_rgb_and_endpoint_sampling(backend, tmp_path):
    from PIL import Image

    source = tmp_path / "satellite.tif"
    image = Image.new("RGB", (4, 4))
    image.putdata([(i, i * 2, i * 3) for i in range(16)])
    image.save(source)
    rgb = _qml(backend, source, renderer="multiband_rgb", bands=[3, 2, 1])
    renderer = rgb.find(".//rasterrenderer")
    assert [renderer.get(k + "Band") for k in ("red", "green", "blue")] == [
        "3",
        "2",
        "1",
    ]
    for discrete in (False, True):
        qml = _qml(
            backend,
            source,
            renderer="pseudocolor",
            classes=3,
            discrete=discrete,
            min_value=0,
            max_value=15,
            palette=["#000000", "#FFFFFF"],
        )
        items = qml.findall(".//colorrampshader/item")
        assert [float(item.get("value")) for item in items] == (
            [5, 10, 15] if discrete else [0, 5, 10, 15]
        )
        assert items[0].get("color").upper() == "#000000"
        assert items[-1].get("color").upper() == "#FFFFFF"
        assert items[-2].get("color") != items[-1].get("color")
    horizontal = _qml(backend, source, renderer="pseudocolor", colorbar="horizontal",
                      labels=["Low", "Mid", "High"], classes=2, unit_suffix=" m")
    legend = horizontal.find(".//rampLegendSettings")
    assert legend is not None
    assert legend.get("orientation") == "1"
    assert legend.get("minimumLabel") == "Low"
    assert legend.get("maximumLabel") == "High"
    log = _qml(backend, source, renderer="pseudocolor", colorbar="horizontal",
               stretch="log", min_value=0.01, max_value=100, classes=4, extend="both")
    stops = log.findall(".//colorrampshader/item")
    assert [float(item.get("value")) for item in stops] == pytest.approx(
        [0.01, 0.1, 1, 10, 100]
    )
    assert log.find(".//rampLegendSettings").get("minimumLabel") == "← 0.01"
    assert log.find(".//rampLegendSettings").get("maximumLabel") == "100 →"


@pytest.mark.integration
def test_polygon_significance_filter(backend, tmp_path):
    source = tmp_path / "areas.geojson"
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"p": 0.03, "income": 5, "risk": 2},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    qml = _qml(backend, source, renderer="significance", field="p")
    assert qml.find(".//rules/rule").get("filter") == '"p" >= 0 AND "p" < 0.05'
    assert "b_diagonal" in ElementTree.tostring(qml.getroot(), encoding="unicode")
    key = _qml(backend, source, renderer="bivariate", fields=["income", "risk"],
               x_cuts=[3, 5], y_cuts=[1, 2])
    rules = key.findall(".//rules/rule")
    assert len(rules) == 9
    assert (
        rules[4].get("filter")
        == '("income" > 3 AND "income" <= 5) AND ("risk" > 1 AND "risk" <= 2)'
    )
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(source),
                    "style": {"renderer": "significance", "field": "p"},
                }
            ],
            "project_path": str(tmp_path / "significance.qgz"),
            "preset": "nature_single",
        },
    )
    report = created["layout"]["maps"][0]
    assert report["grid"]["enabled"]
    assert report["grid"]["annotation_precision"] == furniture.annotation_precision(
        report["grid"]["interval_deg"]
    )
    assert report["scale_bar"]["units_per_segment"] > 0
    saved = ElementTree.parse(created["qpt_path"]).find('.//LayoutItem[@type="65646"]')
    assert float(saved.get("numUnitsPerSegment")) == pytest.approx(
        report["scale_bar"]["units_per_segment"]
    )
