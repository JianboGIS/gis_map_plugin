import pytest

from gismap_mcp.qgis_worker.board import validate
from gismap_mcp.qgis_worker.board_plots import prepare_plot, render_plot
from gismap_mcp.qgis_worker.ranked import settings

LABELS = {"title": "Study sites", "xlabel": "Site", "ylabel": "Depth (m)"}
DATA = {
    "time": {
        "x": [2001, 2003],
        "y": [0, 2],
        "low": [-1, 0],
        "high": [2, 4],
        "interval": "95% CI",
    },
    "scatter": {"x": [4, 3], "y": [2, 1]},
    "error": {
        "x": [1, 3],
        "y": [3, 1],
        "low": [1, 0],
        "high": [4, 2],
        "interval": "SD",
    },
    "histogram": {"edges": [0, 5, 10], "counts": [3, 1]},
    "box": {"groups": {"A": [1, 2, 3, 5, 9], "B": [0, 0, 0]}},
}


@pytest.mark.parametrize("kind", DATA)
def test_native_plot_geometry(kind):
    spec = dict(**LABELS, **DATA[kind])
    validate(
        {"modules": [kind], "placement": "right", "lang": "en", "plots": {kind: spec}}
    )
    plot = prepare_plot(kind, spec)
    section = {
        "module": kind,
        "plot": plot,
        "x_mm": 80,
        "y_mm": 20,
        "width_mm": 52,
        "height_mm": 50,
    }
    points = []

    def collect(layout, name, coords, *args):
        points.extend(coords)

    def rect(name, x, y, w, h, color):
        assert w > 0 and h > 0
        points.extend([(80 + x, 20 + y), (80 + x + w, 20 + y + h)])

    render_plot(None, section, lambda *a, **kw: None, rect, collect, collect)
    assert len(points) >= 10
    assert all(80 <= x <= 132 and 20 <= y <= 70 for x, y in points)
    if kind == "box":
        assert plot["boxes"]["A"] == [1, 2, 3, 5, 9]
        assert plot["whiskers"] == "min-max"
    if kind == "time":
        assert plot["bounds"] == [2001, 2003, -1, 4]


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("time", {"x": [2003, 2001]}),
        ("time", {"high": [1]}),
        ("time", {"low": [1, 1]}),
        ("histogram", {"edges": [1, 3, 7]}),
        ("histogram", {"counts": [0, -2]}),
        ("box", {"groups": {"A": []}}),
        ("error", {"interval": ""}),
        ("scatter", {"y": [0, float("nan")]}),
        ("scatter", {"x": [2]}),
    ],
)
def test_bad_plots_are_rejected(kind, change):
    with pytest.raises(ValueError):
        prepare_plot(kind, {**LABELS, **DATA[kind], **change})


def test_english_ranked_defaults_are_overridable():
    cfg = settings(
        {
            "lang": "en",
            "metric": "Runoff",
            "unit": "mm",
            "name_field": "name",
            "components": {"a": "Rainfall", "b": "Snowmelt", "c": "Drainage"},
        }
    )
    assert cfg["region"] == "All regions"
    assert cfg["map_label"] == "Runoff"
    with pytest.raises(ValueError):
        settings(dict(cfg, lang="abc"))
