from __future__ import annotations

import json

import pytest

from gismap_mcp.utils import crs


@pytest.fixture(autouse=True)
def clear_cache():
    crs.load_zone_table.cache_clear()
    yield
    crs.load_zone_table.cache_clear()


def test_template_contains_all_cgcs2000_zone_codes():
    table = crs.load_zone_table()
    epsgs = {zone.epsg for zone in table.zones}
    assert set(range(4491, 4513)).issubset(epsgs)
    assert set(range(4513, 4555)).issubset(epsgs)
    assert len(table.zones) == 64


def test_three_degree_zone_selection_for_beijing():
    result = crs.recommend_cgcs2000(116.4074, 39.9042)
    assert result is not None
    assert result["authid"] == "EPSG:4527"
    assert result["zone"] == 39
    assert result["central_meridian"] == 117.0
    assert result["zone_width"] == 3


def test_three_degree_cm_variant_selection():
    result = crs.recommend_cgcs2000(
        116.4074,
        39.9042,
        zone_width=3,
        easting_convention="cm",
    )
    assert result is not None
    assert result["authid"] == "EPSG:4548"  # CM 117E
    assert result["zone"] is None
    assert result["easting_convention"] == "cm"


def test_six_degree_zone_selection():
    result = crs.recommend_cgcs2000(116.4074, 39.9042, zone_width=6)
    assert result is not None
    assert result["authid"] == "EPSG:4498"  # zone 20, CM 117E
    assert result["computed_zone"] == 20
    assert result["central_meridian"] == 117.0


def test_six_degree_cm_variant_selection():
    result = crs.recommend_cgcs2000(
        105.0,
        30.0,
        zone_width=6,
        easting_convention="cm",
    )
    assert result is not None
    assert result["authid"] == "EPSG:4507"  # CM 105E
    assert result["central_meridian"] == 105.0


def test_outside_china_returns_none():
    assert crs.recommend_cgcs2000(-74.0, 40.7) is None
    assert crs.recommend_for_bbox([-10, -10, 10, 10]) is None


def test_bbox_uses_centre_and_geographic_filter():
    rec = crs.recommend_for_bbox([113.0, 23.0, 122.0, 40.0])
    assert rec is not None
    assert 4491 <= rec["epsg"] <= 4554

    assert crs.recommendation_for_layer("EPSG:3857", False, [113, 23, 122, 40]) is None
    rec = crs.recommendation_for_layer("EPSG:4490", True, [113, 23, 122, 40])
    assert rec is not None


def test_geographic_authid_normalisation():
    assert crs.is_geographic_authid("EPSG:4326")
    assert crs.is_geographic_authid("epsg:4326")
    assert crs.is_geographic_authid("urn:ogc:def:crs:OGC:1.3:CRS84")
    assert not crs.is_geographic_authid("EPSG:3857")
    assert not crs.is_geographic_authid(None)


def test_invalid_zone_width_and_convention():
    with pytest.raises(ValueError):
        crs.recommend_cgcs2000(116.0, 39.0, zone_width=5)
    with pytest.raises(ValueError):
        crs.recommend_cgcs2000(116.0, 39.0, easting_convention="invalid")


def test_custom_table_path(tmp_path):
    data = json.loads(
        (crs.resources.files(crs.TEMPLATE_PACKAGE) / crs.TEMPLATE_NAME).read_text(
            encoding="utf-8"
        )
    )
    data["zones"] = data["zones"][:2]
    custom = tmp_path / "zones.json"
    custom.write_text(json.dumps(data), encoding="utf-8")
    table = crs.load_zone_table(str(custom))
    assert len(table.zones) == 2


def test_duplicate_epsg_rejected(tmp_path):
    data = {
        "china_extent": {"min_lon": 73, "min_lat": 3.5, "max_lon": 135, "max_lat": 54},
        "defaults": {"zone_width": 3, "easting_convention": "zone"},
        "geographic_crs_authids": ["EPSG:4326"],
        "zones": [
            {
                "epsg": 4527,
                "name": "A",
                "zone_width": 3,
                "zone": 39,
                "central_meridian": 117,
            },
            {
                "epsg": 4527,
                "name": "B",
                "zone_width": 3,
                "zone": 39,
                "central_meridian": 117,
            },
        ],
    }
    custom = tmp_path / "dupe.json"
    custom.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        crs.load_zone_table(str(custom))
