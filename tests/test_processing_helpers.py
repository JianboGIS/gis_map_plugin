"""Unit tests for M2 Processing helpers (no QGIS runtime required)."""

from __future__ import annotations


import pytest

from gismap_mcp.qgis_worker import processing as proc


def test_output_conflict_detects_exact_path(tmp_path):
    source = tmp_path / "data.gpkg"
    source.write_bytes(b"x")
    conflict = proc.output_conflict(str(source), [str(source)])
    assert conflict is not None
    assert conflict["matched_path"] == str(source)


def test_output_conflict_detects_relative_equivalent(tmp_path):
    source = tmp_path / "data.geojson"
    source.write_text("{}", encoding="utf-8")
    sneaky = tmp_path / "nested" / ".." / "data.geojson"
    (tmp_path / "nested").mkdir()
    assert proc.output_conflict(str(sneaky), [str(source)]) is not None


def test_output_conflict_detects_shapefile_sidecar(tmp_path):
    shp = tmp_path / "parcels.shp"
    shp.write_bytes(b"x")
    assert proc.output_conflict(str(tmp_path / "parcels.dbf"), [str(shp)]) is not None
    assert proc.output_conflict(str(tmp_path / "other.shp"), [str(shp)]) is None


def test_assert_output_not_input_raises_structured_error(tmp_path):
    source = tmp_path / "data.gpkg"
    source.write_bytes(b"x")
    with pytest.raises(proc.ProcessingError) as excinfo:
        proc.assert_output_not_input(str(source), [str(source)])
    assert excinfo.value.code == "OUTPUT_OVERLAPS_INPUT"


def test_prepare_output_path_rejects_input_overwrite(tmp_path):
    source = tmp_path / "data.gpkg"
    source.write_bytes(b"x")
    with pytest.raises(proc.ProcessingError) as excinfo:
        proc.prepare_output_path(str(source), input_paths=[str(source)])
    assert excinfo.value.code == "OUTPUT_OVERLAPS_INPUT"


def test_prepare_output_path_creates_parents_and_defaults_suffix(tmp_path):
    nested = tmp_path / "a" / "b" / "c"
    result = proc.prepare_output_path(
        nested / "result",
        input_paths=[],
        kind="vector",
        default_suffix=".gpkg",
    )
    assert result.suffix == ".gpkg"
    assert result.parent.is_dir()


def test_prepare_output_path_uses_default_location(tmp_path):
    source = tmp_path / "input.geojson"
    source.write_text("{}", encoding="utf-8")
    result = proc.prepare_output_path(
        None,
        input_paths=[str(source)],
        default_dir=tmp_path,
        default_stem="input_buffer",
        default_suffix=".gpkg",
    )
    assert result == (tmp_path / "input_buffer.gpkg").resolve()


def test_prepare_output_path_rejects_wrong_kind_extension(tmp_path):
    with pytest.raises(proc.ProcessingError) as excinfo:
        proc.prepare_output_path(
            tmp_path / "result.shp", kind="raster", default_suffix=".tif"
        )
    assert excinfo.value.code == "UNSUPPORTED_OUTPUT_FORMAT"


def test_prepare_output_path_rejects_directory(tmp_path):
    directory = tmp_path / "result.gpkg"
    directory.mkdir()
    with pytest.raises(proc.ProcessingError) as excinfo:
        proc.prepare_output_path(directory, kind="vector")
    assert excinfo.value.code == "INVALID_OUTPUT_PATH"


def test_geographic_guard_passes_projected_layers():
    plan = proc.geographic_guard_plan(False, [113, 23, 122, 40], auto_reproject=False)
    assert plan["action"] == "pass"
    assert plan["required"] is False


def test_geographic_guard_rejects_without_auto_reproject():
    plan = proc.geographic_guard_plan(
        True, [116.0, 39.5, 116.6, 40.1], auto_reproject=False
    )
    assert plan["action"] == "error"
    assert plan["code"] == "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"
    assert plan["recommended"]["authid"] == "EPSG:4527"
    assert "EPSG:4527" in plan["message"]


def test_geographic_guard_auto_reprojects_china():
    plan = proc.geographic_guard_plan(
        True, [116.0, 39.5, 116.6, 40.1], auto_reproject=True
    )
    assert plan["action"] == "reproject"
    assert plan["recommended"]["epsg"] == 4527
    assert plan["recommended"]["method"] == "cgcs2000_gauss_kruger"


def test_geographic_guard_uses_utm_outside_china():
    plan = proc.geographic_guard_plan(
        True, [-74.1, 40.6, -73.9, 40.8], auto_reproject=True
    )
    assert plan["action"] == "reproject"
    assert plan["recommended"]["method"] == "utm"
    assert plan["recommended"]["authid"] == "EPSG:32618"


def test_geographic_guard_accepts_degenerate_point_bbox():
    # A single point has min == max; it must still resolve a CGCS2000 zone.
    plan = proc.geographic_guard_plan(
        True, [116.4, 39.9, 116.4, 39.9], auto_reproject=True
    )
    assert plan["action"] == "reproject"
    assert plan["recommended"]["authid"] == "EPSG:4527"


def test_geographic_guard_six_degree_zone_option():
    plan = proc.geographic_guard_plan(
        True, [116.0, 39.5, 116.6, 40.1], auto_reproject=True, zone_width=6
    )
    assert plan["recommended"]["authid"] == "EPSG:4498"


def test_geographic_guard_cm_convention_option():
    plan = proc.geographic_guard_plan(
        True,
        [116.0, 39.5, 116.6, 40.1],
        auto_reproject=True,
        easting_convention="cm",
    )
    assert plan["recommended"]["authid"] == "EPSG:4548"


def test_enum_helpers_accept_predictable_names():
    assert proc.predicate_indices(["intersects", "within"]) == [0, 5]
    assert proc.predicate_indices("contains") == [1]
    assert proc.statistics_indices(["count", "sum", "mean", "min", "max", "stdev"]) == [
        0,
        1,
        2,
        5,
        6,
        4,
    ]
    assert proc.statistics_labels(["stdev", "minimum"]) == ["stdev", "min"]
    assert proc.join_type_index("one_to_one") == 1
    assert proc.join_type_index("largest_overlap") == 2


def test_enum_helpers_reject_unknown_values():
    with pytest.raises(proc.ProcessingError):
        proc.predicate_indices(["nonsense"])
    with pytest.raises(proc.ProcessingError):
        proc.statistics_indices(["nonsense"])
    with pytest.raises(proc.ProcessingError):
        proc.join_type_index("nonsense")


def test_normalise_extent_accepts_list_and_string():
    assert proc.normalise_extent([0, 0, 1, 1]) == [0.0, 0.0, 1.0, 1.0]
    assert proc.normalise_extent("0,0,1,1") == [0.0, 0.0, 1.0, 1.0]
    assert proc.normalise_extent(None) is None
    with pytest.raises(proc.ProcessingError):
        proc.normalise_extent([1, 1, 0, 0])


def test_quote_expression_for_native_quotes_bare_tokens():
    assert (
        proc.quote_expression_for_native("dem@1 * 0.1", ["dem"]) == '"dem@1" * 0.1'
    )
    assert (
        proc.quote_expression_for_native('"dem@1" * 2', ["dem"]) == '"dem@1" * 2'
    )
    assert (
        proc.quote_expression_for_native("dem@1 + slope@2", ["dem", "slope"])
        == '"dem@1" + "slope@2"'
    )


def test_layer_stem_and_suffix_mapping():
    assert proc.layer_stem("C:/data/parcels.gpkg", "buffer") == "parcels_buffer"
    assert proc.output_kind_for_suffix(".GPKG") == "vector"
    assert proc.output_kind_for_suffix(".TIF") == "raster"
    assert proc.output_kind_for_suffix(".docx") is None


def test_normalize_raster_expression_rewrites_exp_calls():
    assert proc.normalize_raster_expression("100 * exp(-dist@1 / 2200)") == (
        "100 * (2.718281828459045 ^ (-dist@1 / 2200))"
    )
    assert proc.normalize_raster_expression("exp(-(a@1 + b@1) / 2)") == (
        "(2.718281828459045 ^ (-(a@1 + b@1) / 2))"
    )
    # Must not rewrite identifiers ending in 'exp('
    assert proc.normalize_raster_expression("myexp(1)") == "myexp(1)"
