"""Pure unit tests for field_semantics (no PyQGIS dependency)."""

from __future__ import annotations

import json
import math

import pytest

from gismap_mcp.qgis_worker.field_semantics import profile_layer
from gismap_mcp.qgis_worker.field_semantics_rules import (
    DISTINCT_CAP,
    FULL_SCAN_ROW_LIMIT,
    VALID_ROLES,
)


class _FakeField:
    def __init__(
        self, name: str, type_name: str, numeric: bool, alias: str | None = None
    ):
        self._name = name
        self._type_name = type_name
        self._numeric = numeric
        self._alias = alias

    def name(self) -> str:
        return self._name

    def typeName(self) -> str:
        return self._type_name

    def isNumeric(self) -> bool:
        return self._numeric

    def alias(self) -> str:
        return self._alias or ""


class _FakeCRS:
    def __init__(
        self, authid: str | None, is_geographic: bool | None, unit: str = "meters"
    ):
        self._authid = authid
        self._is_geog = is_geographic
        self.unit_name = unit

    def isValid(self) -> bool:
        return self._authid is not None

    def authid(self) -> str:
        return self._authid or ""

    def isGeographic(self) -> bool:
        return bool(self._is_geog)


class _FakeFeature:
    def __init__(self, attrs: list):
        self._attrs = attrs

    def attributes(self) -> list:
        return self._attrs


class _FakeLayer:
    def __init__(
        self,
        fields: list[_FakeField],
        rows: list[list],
        *,
        feature_count: int | None = None,
        crs: _FakeCRS | None = None,
        valid: bool = True,
    ):
        self._fields = fields
        self._rows = rows
        self._feature_count = len(rows) if feature_count is None else feature_count
        self._crs = crs or _FakeCRS("EPSG:4526", False, "meters")
        self._valid = valid
        self.requests_seen: list = []

    def isValid(self) -> bool:
        return self._valid

    def fields(self) -> list[_FakeField]:
        return self._fields

    def featureCount(self) -> int:
        return self._feature_count

    def crs(self) -> _FakeCRS:
        return self._crs

    def getFeatures(self, request=None):
        self.requests_seen.append(request)
        return (_FakeFeature(r) for r in self._rows)


def _by_name(profile: dict) -> dict[str, dict]:
    return {f["name"]: f for f in profile["fields"]}


def test_contract_schema_and_all_15_roles():
    fields = [
        _FakeField("OBJECTID", "Integer", True),
        _FakeField("adcode", "Integer", True),
        _FakeField("const_col", "Integer", True),
        _FakeField("empty_col", "String", False),
        _FakeField("seq_no", "Integer", True),
        _FakeField("num_txt", "String", False),
        _FakeField("dem_rms", "Real", True),
        _FakeField("Shape_Area", "Real", True),
        _FakeField("total_pop", "Integer", True, alias="总人口(万人)"),
        _FakeField("pop_dens", "Real", True, alias="人口密度(人/km²)"),
        _FakeField("forest_share", "Real", True, alias="林地占比(%)"),
        _FakeField("temp_anom", "Real", True, alias="气温距平(℃)"),
        _FakeField("elevation", "Real", True),
        _FakeField("land_use", "String", False, alias="土地利用"),
        _FakeField("notes", "String", False),
    ]
    rows = [
        [
            1, 430102, 9, None, 1, "0012", 0.4, 0.001, 120,
            350.5, 45.2, -0.8, 120.5, "row_cat_a", "secret_note_alpha",
        ],
        [
            2, 430103, 9, "", 2, "0034", 0.5, 0.002, 240,
            420.1, 30.1, 0.0, 210.2, "row_cat_b", "secret_note_beta",
        ],
        [
            3, 430104, 9, "   ", 3, "0056", 0.2, 0.003, 360,
            510.8, 55.4, 1.3, 315.8, "row_cat_a", "secret_note_gamma",
        ],
        [
            4, 430105, 9, None, 4, "0078", 0.6, 0.004, 480,
            610.2, 62.0, 2.1, 410.0, "row_cat_c", "secret_note_delta",
        ],
    ]
    layer = _FakeLayer(fields, rows, crs=_FakeCRS("EPSG:4326", True, "degrees"))
    prof = profile_layer(layer)

    serialized = json.dumps(prof, ensure_ascii=False, allow_nan=False)
    for forbidden in (
        "secret_note_alpha", "secret_note_beta", "row_cat_a", "row_cat_b"
    ):
        assert forbidden not in serialized

    assert prof["scan"] == "full"
    assert prof["rows_scanned"] == 4
    assert prof["feature_count"] == 4
    by_name = _by_name(prof)

    expected_roles = {
        "OBJECTID": ("identifier", False),
        "adcode": ("code", False),
        "const_col": ("constant", False),
        "empty_col": ("empty", False),
        "seq_no": ("sequence", False),
        "num_txt": ("numeric_text", False),
        "dem_rms": ("error", False),
        "Shape_Area": ("geographic_measure", False),
        "total_pop": ("total", True),
        "pop_dens": ("density", True),
        "forest_share": ("ratio", True),
        "temp_anom": ("change", True),
        "elevation": ("continuous", True),
        "land_use": ("category", False),
        "notes": ("text", False),
    }
    seen_roles = set()
    for fname, (role, eligible) in expected_roles.items():
        item = by_name[fname]
        assert item["role"] in VALID_ROLES
        assert item["role"] == role, fname
        assert item["eligible"] is eligible, fname
        assert isinstance(item["distinct"], int)
        assert isinstance(item["null_count"], int)
        assert isinstance(item["reasons"], list) and item["reasons"]
        assert isinstance(item["warnings"], list)
        seen_roles.add(item["role"])

    assert seen_roles == VALID_ROLES
    assert by_name["num_txt"]["numeric"] is False
    assert by_name["num_txt"]["min"] is None and by_name["num_txt"]["max"] is None
    assert by_name["num_txt"]["numeric_text_rate"] == 1.0
    assert by_name["num_txt"]["leading_zero_risk"] is True
    assert by_name["total_pop"]["unit"] == "万人"
    assert by_name["pop_dens"]["unit"] == "人/km²"
    assert by_name["forest_share"]["unit"] == "%"
    assert by_name["temp_anom"]["unit"] == "℃"
    assert "area" not in prof["unit_groups"]
    assert "population" in prof["unit_groups"]
    assert "land_use" in prof["domains"]


def test_topology_and_join_ids_and_token_false_positives():
    fields = [
        _FakeField("ORIG_FID", "Integer", True),
        _FakeField("TARGET_FID", "Integer", True),
        _FakeField("JOIN_FID", "Integer", True),
        _FakeField("FNODE_", "Integer", True),
        _FakeField("LPOLY_", "Integer", True),
        _FakeField("grid", "Real", True),
        _FakeField("valid", "Integer", True),
        _FakeField("terrain", "Real", True),
        _FakeField("concentration", "Real", True),
        _FakeField("gap", "Real", True),
    ]
    rows = [
        [0, 10, 100, 1, 1, 1.5, 1, 120.0, 0.25, 0.02],
        [1, 11, 101, 2, 2, 2.7, 0, 240.0, 0.45, 0.05],
        [2, 12, 102, 3, 3, 3.9, 1, 360.0, 0.65, 0.01],
    ]
    prof = profile_layer(_FakeLayer(fields, rows))
    f = _by_name(prof)
    for col in ("ORIG_FID", "TARGET_FID", "JOIN_FID", "FNODE_", "LPOLY_"):
        assert f[col]["role"] == "identifier"
        assert f[col]["eligible"] is False

    assert f["grid"]["role"] == "continuous"
    assert f["grid"]["eligible"] is True
    assert f["valid"]["role"] == "category"
    assert f["valid"]["eligible"] is False
    assert f["terrain"]["role"] == "continuous"
    assert f["terrain"]["eligible"] is True
    assert f["concentration"]["role"] != "ratio"
    assert f["gap"]["role"] == "error"
    assert f["gap"]["eligible"] is False


def test_geographic_degrees_vs_explicit_metre_units():
    fields = [
        _FakeField("AREA", "Real", True),
        _FakeField("LENGTH", "Real", True),
        _FakeField("AREA_M2", "Real", True),
        _FakeField("LENGTH_M", "Real", True),
        _FakeField("面积_平方米", "Real", True),
        _FakeField("长度_米", "Real", True),
    ]
    rows = [
        [0.001, 0.12, 1000.0, 120.0, 1000.0, 120.0],
        [0.002, 0.25, 2500.0, 310.0, 2500.0, 310.0],
    ]
    geo_prof = profile_layer(
        _FakeLayer(fields, rows, crs=_FakeCRS("EPSG:4326", True, "degrees"))
    )
    gf = _by_name(geo_prof)
    assert gf["AREA"]["role"] == "geographic_measure"
    assert gf["AREA"]["eligible"] is False
    assert gf["LENGTH"]["role"] == "geographic_measure"
    assert gf["LENGTH"]["eligible"] is False
    assert gf["AREA_M2"]["role"] == "total"
    assert gf["AREA_M2"]["unit"] == "m²"
    assert gf["AREA_M2"]["eligible"] is True
    assert gf["LENGTH_M"]["role"] == "continuous"
    assert gf["LENGTH_M"]["unit"] == "m"
    assert gf["LENGTH_M"]["eligible"] is True
    assert gf["面积_平方米"]["unit"] == "m²" and gf["面积_平方米"]["eligible"] is True
    assert gf["长度_米"]["unit"] == "m" and gf["长度_米"]["eligible"] is True

    proj_prof = profile_layer(
        _FakeLayer(fields, rows, crs=_FakeCRS("EPSG:4526", False, "meters"))
    )
    pf = _by_name(proj_prof)
    assert pf["AREA"]["role"] == "total"
    assert pf["AREA"]["unit"] == "m²"
    assert pf["AREA"]["eligible"] is True
    assert pf["LENGTH"]["role"] == "continuous"
    assert pf["LENGTH"]["unit"] == "m"
    assert pf["LENGTH"]["eligible"] is True


def test_sequence_does_not_kill_increasing_business_metrics():
    fields = [
        _FakeField("pop", "Integer", True),
        _FakeField("year", "Integer", True),
        _FakeField("col_a", "Integer", True),
        _FakeField("row_no", "Integer", True),
    ]
    rows = [[i, 2019 + i, i, 100 + i] for i in range(1, 7)]
    prof = profile_layer(_FakeLayer(fields, rows))
    f = _by_name(prof)
    assert f["pop"]["role"] == "total" and f["pop"]["eligible"] is True
    assert f["year"]["role"] == "continuous" and f["year"]["eligible"] is True
    assert f["col_a"]["role"] == "sequence" and f["col_a"]["eligible"] is False
    assert f["row_no"]["role"] == "sequence" and f["row_no"]["eligible"] is False


def test_nan_inf_negative_and_all_nan_empty():
    fields = [
        _FakeField("tot_area", "Real", True, alias="总面积_ha"),
        _FakeField("only_nan", "Real", True),
        _FakeField("rel_base1", "Real", True, alias="相对基准比值"),
    ]
    rows = [
        [-9999.0, float("nan"), 0.75],
        [float("nan"), float("inf"), 1.0],
        [float("inf"), float("-inf"), 1.45],
        [120.5, None, 0.95],
    ]
    prof = profile_layer(_FakeLayer(fields, rows))
    json.dumps(prof, allow_nan=False)
    f = _by_name(prof)

    assert f["tot_area"]["min"] == -9999.0
    assert f["tot_area"]["max"] == 120.5
    assert f["tot_area"]["nan_count"] == 1
    assert f["tot_area"]["inf_count"] == 1
    assert f["tot_area"]["negative_count"] == 1
    assert any("NaN" in w for w in f["tot_area"]["warnings"])
    assert any("负值" in w for w in f["tot_area"]["warnings"])

    assert f["only_nan"]["role"] == "empty"
    assert f["only_nan"]["eligible"] is False
    assert f["only_nan"]["min"] is None and f["only_nan"]["max"] is None

    assert f["rel_base1"]["role"] == "ratio"
    assert f["rel_base1"]["eligible"] is True
    assert any("1.0" in w for w in f["rel_base1"]["warnings"])


def test_large_table_strided_sampling_and_no_constant_assertion():
    fields = [
        _FakeField("const_in_head", "Integer", True),
        _FakeField("always_7", "Integer", True),
        _FakeField("high_card", "Integer", True),
        _FakeField("gdp_pc", "Real", True, alias="人均GDP(元)"),
    ]
    total_rows = FULL_SCAN_ROW_LIMIT + 1000
    rows = [
        [1 if i < 4000 else 2, 7, i, 30000.0 + i * 2.5]
        for i in range(total_rows)
    ]
    layer = _FakeLayer(fields, rows)
    prof = profile_layer(layer, mode="auto")
    f = _by_name(prof)

    assert prof["scan"] == "sample"
    assert prof["feature_count"] == total_rows
    assert prof["rows_scanned"] < total_rows
    # Strided sampling spans past row 4000 so it avoids prefix order bias.
    assert f["const_in_head"]["distinct"] == 2
    assert f["const_in_head"]["min"] == 1 and f["const_in_head"]["max"] == 2
    # Sample scan must NEVER assert constant on always_7.
    assert f["always_7"]["role"] != "constant"
    assert f["always_7"]["eligible"] is False
    assert any("不能断言为常量" in w for w in f["always_7"]["warnings"])
    assert f["gdp_pc"]["role"] == "density"
    assert f["gdp_pc"]["eligible"] is True


def test_distinct_cap_and_unknown_feature_count():
    fields = [_FakeField("val", "Integer", True)]
    total = DISTINCT_CAP + 400
    rows = [[i] for i in range(total)]

    # Known count with mode="full": exact row scan, distinct capped at DISTINCT_CAP.
    prof_full = profile_layer(_FakeLayer(fields, rows), mode="full")
    fv = _by_name(prof_full)["val"]
    assert prof_full["scan"] == "full"
    assert fv["distinct"] == DISTINCT_CAP
    assert fv["distinct_capped"] is True
    assert fv["distinct_precision"] == "lower_bound"
    assert fv["min"] == 0 and fv["max"] == total - 1

    # Unknown featureCount (-1) exceeding FULL_SCAN_ROW_LIMIT -> sample + None count.
    big_rows = [[i] for i in range(FULL_SCAN_ROW_LIMIT + 50)]
    prof_unk = profile_layer(
        _FakeLayer(fields, big_rows, feature_count=-1), mode="auto"
    )
    assert prof_unk["scan"] == "sample"
    assert prof_unk["feature_count"] is None
    assert prof_unk["rows_scanned"] == FULL_SCAN_ROW_LIMIT
    assert any("未知" in w for w in prof_unk["warnings"])

    # Unknown featureCount (-1) below FULL_SCAN_ROW_LIMIT -> turns into full scan!
    small_rows = [[1], [2], [3]]
    prof_unk_small = profile_layer(
        _FakeLayer(fields, small_rows, feature_count=-1), mode="auto"
    )
    assert prof_unk_small["scan"] == "full"
    assert prof_unk_small["feature_count"] == 3


def test_conflicts_alias_refinement_and_invalid_inputs():
    fields = [
        _FakeField("pop", "Real", True, alias="人口密度(人/km²)"),
        _FakeField("pop_total", "Real", True, alias="人口密度"),
        _FakeField("dbf_num", "String", False),
        _FakeField("mixed_txt", "String", False),
    ]
    rows = [
        [100.0, 10.0, "  12.5 ", "10"],
        [200.0, 20.0, " -3.0", "暂无"],
        [300.0, 30.0, "1,234.5", "30"],
        [400.0, 40.0, "45", "未知"],
    ]
    prof = profile_layer(_FakeLayer(fields, rows))
    f = _by_name(prof)

    assert f["pop"]["role"] == "density"
    assert f["pop_total"]["role"] == "continuous"
    assert any("冲突" in w for w in f["pop_total"]["warnings"])
    assert f["dbf_num"]["role"] == "numeric_text"
    assert f["dbf_num"]["numeric_text_rate"] == 1.0
    assert f["dbf_num"]["eligible"] is False
    assert f["mixed_txt"]["numeric_text_rate"] == 0.5
    assert f["mixed_txt"]["role"] != "numeric_text"

    with pytest.raises(ValueError):
        profile_layer(None)
    with pytest.raises(ValueError):
        profile_layer(_FakeLayer(fields, rows, valid=False))
    with pytest.raises(ValueError):
        profile_layer(_FakeLayer(fields, rows), mode="invalid_mode")
    assert math.isfinite(f["pop"]["min"])


def test_pure_chinese_names_land_categories_units_and_forced_sample_mode():
    fields = [
        _FakeField("行政区划代码", "String", False),
        _FakeField("耕地面积_ha", "Real", True),
        _FakeField("林地面积_ha", "Real", True),
        _FakeField("人口密度", "Real", True),
        _FakeField("人均GDP", "Real", True),
        _FakeField("城镇化率", "Real", True),
        _FakeField("同比变化率", "Real", True),
        _FakeField("土地类别", "Integer", True),
        _FakeField("备注", "String", False),
        _FakeField("常数项", "Integer", True),
    ]
    rows = [
        ["0101", 120.5, 340.2, 450.0, 62000.0, 65.2, 3.4, 1, "note_0", 5]
        if i % 2 == 0
        else ["0102", 220.5, 440.2, 550.0, 72000.0, 75.2, -1.2, 2, f"note_{i}", 5]
        for i in range(60)
    ]
    layer = _FakeLayer(fields, rows)
    prof_full = profile_layer(layer, mode="auto")
    ff = _by_name(prof_full)
    assert ff["行政区划代码"]["role"] == "code"
    assert ff["行政区划代码"]["leading_zero_risk"] is True
    assert ff["耕地面积_ha"]["role"] == "total" and ff["耕地面积_ha"]["unit"] == "ha"
    assert ff["林地面积_ha"]["role"] == "total" and ff["林地面积_ha"]["unit"] == "ha"
    assert prof_full["unit_groups"]["area"] == ["耕地面积_ha", "林地面积_ha"]
    assert ff["人口密度"]["role"] == "density"
    assert ff["人均GDP"]["role"] == "density"
    assert ff["城镇化率"]["role"] == "ratio"
    assert ff["同比变化率"]["role"] == "change"
    assert ff["土地类别"]["role"] == "category"
    assert ff["土地类别"]["eligible"] is False
    assert ff["备注"]["role"] == "text"
    assert ff["常数项"]["role"] == "constant" and ff["常数项"]["eligible"] is False

    prof_sample = profile_layer(layer, mode="sample")
    fs = _by_name(prof_sample)
    assert prof_sample["scan"] == "sample"
    assert prof_sample["rows_scanned"] < 60
    assert not any("大表" in w for w in prof_sample["warnings"])
    assert any("显式抽样" in w for w in prof_sample["warnings"])
    assert fs["常数项"]["role"] != "constant"
    assert fs["常数项"]["eligible"] is False


def test_int64_precision_positive_and_negative_boundaries():
    p53 = 2**53
    p62 = 2**62
    max_i64 = 2**63 - 1
    min_i64 = -(2**63)
    fields = [
        _FakeField("seq_no", "Integer64", True),
        _FakeField("big_pos", "Integer64", True),
        _FakeField("big_neg", "Integer64", True),
        _FakeField("extreme_i64", "Integer64", True),
    ]
    rows = [
        [p53, p53, -p53 - 1, min_i64],
        [p53 + 1, p53 + 1, -p53, -p62 - 1],
        [p53 + 2, p62, -p62 - 1, -p62],
        [p53 + 3, p62 + 1, -p62, max_i64],
    ]
    prof = profile_layer(_FakeLayer(fields, rows))
    f = _by_name(prof)

    assert f["seq_no"]["role"] == "sequence"
    assert f["seq_no"]["distinct"] == 4
    assert f["seq_no"]["min"] == p53 and f["seq_no"]["max"] == p53 + 3

    assert f["big_pos"]["distinct"] == 4
    assert f["big_pos"]["min"] == p53 and f["big_pos"]["max"] == p62 + 1

    assert f["big_neg"]["distinct"] == 4
    assert f["big_neg"]["min"] == -p62 - 1 and f["big_neg"]["max"] == -p53

    assert f["extreme_i64"]["distinct"] == 4
    assert f["extreme_i64"]["min"] == min_i64
    assert f["extreme_i64"]["max"] == max_i64
    json.dumps(prof, allow_nan=False)


def test_endpoint_inclusive_sampling_over_100k_and_row_pos_sequence():
    # 1) Divisible total (6000) & non-divisible (5001): endpoints & exact count.
    fields = [
        _FakeField("zero_seq", "Integer", True),
        _FakeField("one_seq", "Integer", True),
        _FakeField("pop", "Integer", True),
        _FakeField("offset_metric", "Integer", True),
        _FakeField("tail_spike", "Integer", True),
    ]
    rows_6000 = [
        [i, i + 1, i + 1, 100 + i, 999999 if i == 5999 else 1]
        for i in range(6000)
    ]
    p6000 = profile_layer(_FakeLayer(fields, rows_6000), mode="auto")
    assert p6000["scan"] == "sample"
    assert p6000["rows_scanned"] == 2000
    assert p6000["sampling"]["rows_sampled"] == 2000
    assert p6000["sampling"]["rows_iterated"] == 6000
    f6 = _by_name(p6000)
    assert f6["tail_spike"]["min"] == 1 and f6["tail_spike"]["max"] == 999999
    assert f6["zero_seq"]["role"] == "sequence" and f6["zero_seq"]["eligible"] is False
    assert f6["one_seq"]["role"] == "sequence" and f6["one_seq"]["eligible"] is False
    assert f6["pop"]["role"] == "total" and f6["pop"]["eligible"] is True
    assert f6["offset_metric"]["role"] == "continuous"
    assert f6["offset_metric"]["eligible"] is True

    # 2) Small tables under explicit mode="sample": >= 2 rows when >= 2 exist.
    p2 = profile_layer(
        _FakeLayer([_FakeField("v", "Integer", True)], [[10], [20]]),
        mode="sample",
    )
    assert p2["rows_scanned"] == 2
    assert _by_name(p2)["v"]["min"] == 10 and _by_name(p2)["v"]["max"] == 20

    p3 = profile_layer(
        _FakeLayer([_FakeField("v", "Integer", True)], [[10], [20], [30]]),
        mode="sample",
    )
    assert p3["scan"] == "sample" and p3["rows_scanned"] == 2
    assert _by_name(p3)["v"]["min"] == 10 and _by_name(p3)["v"]["max"] == 30

    # 3) Over 100k read cap: stops iterating at MAX_SCAN_BUDGET & downgrades constant.
    class _LazyBigLayer(_FakeLayer):
        def __init__(self, total: int):
            super().__init__(
                [
                    _FakeField("const_in_window", "Integer", True),
                    _FakeField("edge_val", "Integer", True),
                ],
                [],
                feature_count=total,
            )
            self.iterated = 0

        def getFeatures(self, request=None):
            for i in range(self._feature_count):
                self.iterated += 1
                yield _FakeFeature(
                    [7 if i < 100_000 else 8, 555 if i == 99_999 else 1]
                )

    lazy = _LazyBigLayer(102_500)
    p100k = profile_layer(lazy, mode="auto")
    assert lazy.iterated == 100_000
    assert p100k["scan"] == "sample"
    assert p100k["feature_count"] == 102_500
    assert p100k["rows_scanned"] == 2000
    assert p100k["sampling"]["rows_iterated"] == 100_000
    assert p100k["sampling"]["rows_sampled"] == 2000
    assert p100k["sampling"]["truncated_by_budget"] is True
    f100k = _by_name(p100k)
    assert f100k["const_in_window"]["role"] != "constant"
    assert f100k["const_in_window"]["eligible"] is False
    assert f100k["edge_val"]["max"] == 555
