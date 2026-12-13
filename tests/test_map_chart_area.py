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
