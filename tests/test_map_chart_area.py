from types import SimpleNamespace

import pytest

from gismap_mcp.qgis_worker.map_charts import _area_metadata


def crs(code, projection):
    return SimpleNamespace(authid=lambda: code, projectionAcronym=lambda: projection)


@pytest.mark.parametrize(
    "code,projection",
    [
        ("EPSG:3857", ""),
        ("EPSG:3395", "merc"),
        ("", "merc"),
        ("USER:100001", "webmerc"),
    ],
)
def test_mercator_area_rejected(code, projection):
    with pytest.raises(ValueError, match="equal-area"):
        _area_metadata(crs(code, projection))


def test_transverse_mercator_areas_disclose_projection():
    metadata = _area_metadata(crs("EPSG:32649", "utm"))
    assert metadata["area_crs"] == "EPSG:32649"
    assert "equal-area" in metadata["area_warning"]
    assert "area_warning" in _area_metadata(crs("", "tmerc"))


def test_equal_area_measurement():
    metadata = _area_metadata(crs("EPSG:6933", "cea"))
    assert "area_warning" not in metadata


def test_projected_area_uses_centres_mask_nodata_and_rectangular_pixels():
    import numpy as np
    from gismap_mcp.qgis_worker.map_charts import summarize

    cells = np.array([[0, 1, 1, 0], [1, 0, 1, 255]])
    mask = np.full_like(cells, 255)
    mask[0, 2] = 0

    def reader(array):
        return lambda x, y, w, h: array[y : y + h, x : x + w]

    band = SimpleNamespace(
        XSize=4,
        YSize=2,
        ReadAsArray=reader(cells),
        GetNoDataValue=lambda: 255,
        GetMaskBand=lambda: SimpleNamespace(ReadAsArray=reader(mask)),
    )
    # Lower x is inclusive, upper x exclusive. Three columns survive.
    summary = summarize(
        band,
        (0, 200, 0, 200, 0, -100),
        (300, 0, 800, 150),
        {0: {}, 1: {}},
        [1],
        crs=crs("EPSG:4526", "tmerc"),
    )
    assert summary["valid_cells"] == 4
    assert summary["area_km2"] == pytest.approx(0.08)
    assert summary["selected_percent"] == 50
    assert summary["selected_km2"] == pytest.approx(0.04)
    for axis in ("west_to_east_km2", "north_to_south_km2"):
        assert sum(summary[axis]) == pytest.approx(summary["selected_km2"])
    assert "area_warning" in summary
