"""Real end-to-end M2 integration tests against local QGIS 3.44 LTR.

The full pipeline is exercised through the MCP tool layer (server.py) so path
validation, backend delegation, worker dispatch and Processing feedback capture
are all covered in one chain:

inspect -> reproject (auto CGCS2000) -> buffer (CRS guard) -> overlay
(intersection/dissolve) -> clip (vector & raster) -> spatial join -> KDE ->
zonal statistics -> raster calculator -> search/run generic algorithm.

Skipped only when no local QGIS installation is available.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, QGISInstallation, find_qgis
from gismap_mcp.server import create_server

pytestmark = pytest.mark.integration

M2_TOOL_NAMES = {
    "reproject_layer",
    "fix_geometries",
    "buffer_layer",
    "clip_layer",
    "overlay_layers",
    "spatial_join",
    "kernel_density",
    "zonal_statistics",
    "raster_calculator",
    "search_qgis_algorithms",
    "run_qgis_algorithm",
}


def _install_or_skip() -> QGISInstallation:
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")
    return installation


@pytest.fixture(scope="module")
def qgis_installation() -> QGISInstallation:
    return _install_or_skip()


@pytest.fixture(scope="module")
def backend(qgis_installation):
    worker = HeadlessWorkerBackend(
        qgis_installation, timeout=900, startup_timeout=900
    )
    yield worker
    worker.close()


@pytest.fixture(scope="module")
def tools(qgis_installation, backend):
    server = create_server(backend_factory=lambda: backend)
    return {tool.name: tool for tool in server._tool_manager.list_tools()}


def _write_geojson(
    path: Path, features: list[dict], crs: str = "urn:ogc:def:crs:OGC:1.3:CRS84"
) -> Path:
    payload = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _polygon(coords: list[list[float]], properties: dict) -> dict:
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "Polygon", "coordinates": [coords]},
    }


def _point(x: float, y: float, properties: dict) -> dict:
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "Point", "coordinates": [x, y]},
    }


@pytest.fixture(scope="module")
def sample_data(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("gismap-m2")
    outputs = root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)

    districts = _write_geojson(
        root / "districts.geojson",
        [
            _polygon(
                [
                    [116.0, 39.5],
                    [116.5, 39.5],
                    [116.5, 40.0],
                    [116.0, 40.0],
                    [116.0, 39.5],
                ],
                {"name": "A", "province": "North", "pop": 100},
            ),
            _polygon(
                [
                    [116.4, 39.6],
                    [116.9, 39.6],
                    [116.9, 40.1],
                    [116.4, 40.1],
                    [116.4, 39.6],
                ],
                {"name": "B", "province": "North", "pop": 200},
            ),
            _polygon(
                [
                    [117.2, 39.6],
                    [117.6, 39.6],
                    [117.6, 40.0],
                    [117.2, 40.0],
                    [117.2, 39.6],
                ],
                {"name": "C", "province": "East", "pop": 50},
            ),
        ],
    )
    mask = _write_geojson(
        root / "mask.geojson",
        [
            _polygon(
                [
                    [116.2, 39.55],
                    [116.8, 39.55],
                    [116.8, 40.05],
                    [116.2, 40.05],
                    [116.2, 39.55],
                ],
                {"mask": "west-half"},
            )
        ],
    )
    # A true self-intersecting "bowtie" polygon: invalid for GEOS.
    invalid = _write_geojson(
        root / "invalid.geojson",
        [
            _polygon(
                [
                    [116.1, 39.6],
                    [116.6, 40.0],
                    [116.6, 39.6],
                    [116.1, 40.0],
                    [116.1, 39.6],
                ],
                {"name": "bowtie"},
            )
        ],
    )
    pois = _write_geojson(
        root / "pois.geojson",
        [
            _point(116.2, 39.7, {"pid": 1, "weight": 2.0}),
            _point(116.45, 39.75, {"pid": 2, "weight": 1.0}),
            _point(116.6, 39.85, {"pid": 3, "weight": 3.0}),
            _point(116.75, 39.9, {"pid": 4, "weight": 1.5}),
            _point(117.3, 39.8, {"pid": 5, "weight": 2.5}),
            _point(118.9, 39.8, {"pid": 6, "weight": 0.5}),
        ],
    )
    return {
        "root": root,
        "outputs": outputs,
        "districts": districts,
        "mask": mask,
        "invalid": invalid,
        "pois": pois,
    }


@pytest.fixture(scope="module")
def pipeline(tools, sample_data) -> dict[str, dict]:
    """Run the full M2 chain once; individual tests assert on each stage."""

    results: dict[str, dict] = {}
    out = sample_data["outputs"]

    inspect = tools["inspect_layer"].fn(path=str(sample_data["districts"]))
    assert inspect["ok"] is True, inspect
    results["inspect"] = inspect

    reproject = tools["reproject_layer"].fn(
        input_path=str(sample_data["districts"]),
        target_crs="auto_cgcs2000",
        output_path=str(out / "districts_4527.gpkg"),
    )
    assert reproject["ok"] is True, reproject
    results["reproject"] = reproject

    # PIT-004: geographic input must be rejected without auto_reproject.
    results["buffer_rejected"] = tools["buffer_layer"].fn(
        input_path=str(sample_data["districts"]),
        distance_m=1000,
        auto_reproject=False,
        output_path=str(out / "buffer_rejected.gpkg"),
    )
    buffer_result = tools["buffer_layer"].fn(
        input_path=str(sample_data["districts"]),
        distance_m=1000,
        segments=12,
        dissolve=True,
        auto_reproject=True,
        output_path=str(out / "districts_buffer.gpkg"),
    )
    assert buffer_result["ok"] is True, buffer_result
    results["buffer"] = buffer_result

    overlay = tools["overlay_layers"].fn(
        input_path=reproject["output_path"],
        overlay_path=str(sample_data["mask"]),
        operation="intersection",
        output_path=str(out / "overlay_intersection.gpkg"),
    )
    assert overlay["ok"] is True, overlay
    results["overlay"] = overlay

    dissolve = tools["overlay_layers"].fn(
        input_path=reproject["output_path"],
        operation="dissolve",
        dissolve_fields=["province"],
        output_path=str(out / "overlay_dissolve.gpkg"),
    )
    assert dissolve["ok"] is True, dissolve
    results["dissolve"] = dissolve

    invalid_fixed = tools["overlay_layers"].fn(
        input_path=str(sample_data["invalid"]),
        overlay_path=str(sample_data["mask"]),
        operation="intersection",
        auto_fix_geometries=True,
        output_path=str(out / "overlay_invalid_fixed.gpkg"),
    )
    assert invalid_fixed["ok"] is True, invalid_fixed
    results["invalid_fixed"] = invalid_fixed

    results["invalid_rejected"] = tools["overlay_layers"].fn(
        input_path=str(sample_data["invalid"]),
        overlay_path=str(sample_data["mask"]),
        operation="intersection",
        auto_fix_geometries=False,
        output_path=str(out / "overlay_invalid_rejected.gpkg"),
    )

    clip_vector = tools["clip_layer"].fn(
        input_path=reproject["output_path"],
        mask_path=str(sample_data["mask"]),
        output_path=str(out / "clip_vector.gpkg"),
    )
    assert clip_vector["ok"] is True, clip_vector
    results["clip_vector"] = clip_vector

    join = tools["spatial_join"].fn(
        input_path=reproject["output_path"],
        join_path=str(sample_data["pois"]),
        predicate="intersects",
        join_type="one_to_many",
        fields_to_copy=["pid"],
        output_path=str(out / "spatial_join.gpkg"),
    )
    assert join["ok"] is True, join
    results["join"] = join

    kde = tools["kernel_density"].fn(
        input_path=str(sample_data["pois"]),
        radius=3000,
        pixel_size=500,
        weight_field="weight",
        output_path=str(out / "kde.tif"),
    )
    assert kde["ok"] is True, kde
    results["kde"] = kde

    # Rasterize the projected districts to get an analysis raster, then clip it.
    rasterize = tools["run_qgis_algorithm"].fn(
        algorithm_id="gdal:rasterize",
        parameters={
            "INPUT": reproject["output_path"],
            "FIELD": "pop",
            "UNITS": 0,
            "WIDTH": 64,
            "HEIGHT": 48,
            "EXTENT": [39413000.0, 4373000.0, 39552000.0, 4442000.0],
            "NODATA": -9999,
        },
        output_path=str(out / "pop_density.tif"),
    )
    assert rasterize["ok"] is True, rasterize
    results["rasterize"] = rasterize
    raster_path = rasterize["output_paths"][0]

    clip_raster = tools["clip_layer"].fn(
        input_path=raster_path,
        mask_path=str(sample_data["mask"]),
        output_path=str(out / "clip_raster.tif"),
    )
    assert clip_raster["ok"] is True, clip_raster
    results["clip_raster"] = clip_raster

    # Raster reprojection goes through gdal:warpreproject (not native:reproject).
    reproject_raster = tools["reproject_layer"].fn(
        input_path=raster_path,
        target_crs="EPSG:4326",
        output_path=str(out / "pop_density_4326.tif"),
    )
    assert reproject_raster["ok"] is True, reproject_raster
    results["reproject_raster"] = reproject_raster

    reproject_raster_auto = tools["reproject_layer"].fn(
        input_path=reproject_raster["output_path"],
        target_crs="auto_cgcs2000",
        output_path=str(out / "pop_density_auto.tif"),
    )
    assert reproject_raster_auto["ok"] is True, reproject_raster_auto
    results["reproject_raster_auto"] = reproject_raster_auto

    zonal = tools["zonal_statistics"].fn(
        polygon_path=reproject["output_path"],
        raster_path=raster_path,
        band=1,
        statistics=["count", "sum", "mean", "min", "max", "stdev"],
        column_prefix="pop_",
        output_path=str(out / "zonal.gpkg"),
    )
    assert zonal["ok"] is True, zonal
    results["zonal"] = zonal

    # Deliberate CRS mismatch: 4326 raster against 4527 polygons must be
    # warped automatically (QGIS silently returns zeros otherwise).
    zonal_mismatch = tools["zonal_statistics"].fn(
        polygon_path=reproject["output_path"],
        raster_path=reproject_raster["output_path"],
        statistics=["count", "sum"],
        column_prefix="mm_",
        output_path=str(out / "zonal_mismatch.gpkg"),
    )
    assert zonal_mismatch["ok"] is True, zonal_mismatch
    results["zonal_mismatch"] = zonal_mismatch

    calc = tools["raster_calculator"].fn(
        layers={"pop": raster_path},
        expression='"pop@1" * 2',
        output_path=str(out / "raster_calc.tif"),
    )
    assert calc["ok"] is True, calc
    results["calc"] = calc

    search = tools["search_qgis_algorithms"].fn(
        keyword="buffer", provider="native", limit=10
    )
    assert search["ok"] is True, search
    results["search"] = search

    schema = tools["search_qgis_algorithms"].fn(algorithm_id="native:buffer")
    assert schema["ok"] is True, schema
    results["schema"] = schema

    generic = tools["run_qgis_algorithm"].fn(
        algorithm_id="native:centroids",
        parameters={"INPUT": reproject["output_path"], "ALL_PARTS": False},
        output_path=str(out / "centroids.gpkg"),
    )
    assert generic["ok"] is True, generic
    results["generic"] = generic

    fix = tools["fix_geometries"].fn(
        input_path=str(sample_data["invalid"]),
        output_path=str(out / "fixed_only.gpkg"),
    )
    assert fix["ok"] is True, fix
    results["fix"] = fix

    # Generic fallback to a raster output parameter (gdal:warpreproject) proves
    # output_path is bound to a raster destination, not just vector sinks.
    generic_raster = tools["run_qgis_algorithm"].fn(
        algorithm_id="gdal:warpreproject",
        parameters={
            "INPUT": reproject_raster["output_path"],
            "TARGET_CRS": "EPSG:4527",
        },
        output_path=str(out / "generic_warp.tif"),
    )
    assert generic_raster["ok"] is True, generic_raster
    results["generic_raster"] = generic_raster

    return results


def test_tool_registry_exposes_m1_and_m2(tools):
    assert M2_TOOL_NAMES.issubset(set(tools))
    # 2 M1 + 11 M2 + 4 M3 tools (M3 is covered by test_cartography_integration.py).
    assert len(tools) == 17


def test_pipeline_inspect_then_auto_cgcs2000(pipeline, sample_data):
    inspect = pipeline["inspect"]
    assert inspect["layer_type"] == "vector"
    assert inspect["crs"]["is_geographic"] is True
    assert inspect["recommended_cgcs2000"]["epsg"] == 4527

    reproject = pipeline["reproject"]
    assert reproject["crs"]["authid"] == "EPSG:4527"
    assert reproject["auto_selected"]["method"] == "cgcs2000_gauss_kruger"
    assert reproject["auto_selected"]["epsg"] == 4527
    assert reproject["source_crs"]["authid"] == "EPSG:4326"
    assert Path(reproject["output_path"]).exists()
    assert reproject["feature_count"] == 3


def test_geographic_crs_guard_rejects_and_auto_reprojects(pipeline):
    rejected = pipeline["buffer_rejected"]
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"
    assert "EPSG:4527" in rejected["error"]["message"]
    assert rejected["error"]["details"]["recommendation"]["epsg"] == 4527

    buffer_result = pipeline["buffer"]
    assert buffer_result["crs_guard"]["was_geographic"] is True
    assert buffer_result["crs_guard"]["auto_reprojected"] is True
    assert buffer_result["crs"]["authid"] == "EPSG:4527"
    assert buffer_result["distance_unit"] == "meters"
    # 1000 m buffer around ~0.7 deg x 0.7 deg of districts is millions of m2,
    # not the ~1e6 deg^2 a silent degree buffer would produce.
    assert 1_000_000 < buffer_result["total_area"] < 1e12
    assert buffer_result["feature_count"] == 1  # dissolve=True


def test_overlay_intersection_and_dissolve(pipeline):
    overlay = pipeline["overlay"]
    assert overlay["operation"] == "intersection"
    assert overlay["crs"]["authid"] == "EPSG:4527"
    assert overlay["feature_count"] > 0
    assert overlay["overlay_alignment"]["changed"] is True
    assert overlay["geometries_repaired"] is False

    dissolve = pipeline["dissolve"]
    assert dissolve["operation"] == "dissolve"
    assert dissolve["feature_count"] == 2
    assert set(dissolve["fields"]) >= {"name", "province", "pop"}


def test_invalid_geometry_auto_fix_and_strict_mode(pipeline):
    fixed = pipeline["invalid_fixed"]
    assert fixed["geometries_repaired"] is True
    assert fixed["feature_count"] >= 1
    labels = {report["label"]: report for report in fixed["geometry_reports"]}
    assert labels["input"]["invalid_before"] >= 1
    assert labels["input"]["repaired"] is True

    rejected = pipeline["invalid_rejected"]
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "INVALID_GEOMETRY"


def test_fix_geometries_reports_counts(pipeline):
    fix = pipeline["fix"]
    assert fix["invalid_geometries_before"] >= 1
    assert fix["invalid_geometries_after"] == 0
    assert fix["feature_count"] == 1
    assert fix["crs"]["authid"] == "EPSG:4326"


def test_clip_vector_and_raster(pipeline):
    clip_vector = pipeline["clip_vector"]
    assert clip_vector["input_type"] == "vector"
    assert clip_vector["feature_count"] > 0
    assert clip_vector["mask_alignment"]["changed"] is True

    clip_raster = pipeline["clip_raster"]
    assert clip_raster["input_type"] == "raster"
    assert clip_raster["band_count"] == 1
    assert clip_raster["dimensions"]["width"] > 0
    assert clip_raster["dimensions"]["height"] > 0
    assert clip_raster["crs"]["authid"] == "EPSG:4527"


def test_spatial_join(pipeline):
    join = pipeline["join"]
    assert join["predicate"] == "intersects"
    assert join["joined_count"] is not None and join["joined_count"] >= 1
    assert "joined_pid" in join["fields"]
    assert join["feature_count"] >= 3


def test_kernel_density(pipeline):
    kde = pipeline["kde"]
    assert kde["crs"]["authid"] == "EPSG:4527"
    assert kde["crs_guard"]["auto_reprojected"] is True
    assert kde["weight_field"] == "weight"
    assert kde["dimensions"]["width"] > 0
    assert kde["dimensions"]["height"] > 0
    assert str(kde["output_path"]).lower().endswith(".tif")


def test_zonal_statistics(pipeline):
    zonal = pipeline["zonal"]
    assert zonal["statistics"] == ["count", "sum", "mean", "min", "max", "stdev"]
    assert set(zonal["statistics_columns"]) == {
        "pop_count",
        "pop_sum",
        "pop_mean",
        "pop_min",
        "pop_max",
        "pop_stdev",
    }
    assert zonal["raster_alignment"]["changed"] is False
    assert zonal["feature_count"] == 3


def test_raster_calculator(pipeline):
    calc = pipeline["calc"]
    assert calc["algorithm_used"] in {"native:rastercalc", "gismap:numpy_rastercalc"}
    assert calc["expression"] == '"pop@1" * 2'
    assert calc["dimensions"]["width"] > 0
    assert str(calc["output_path"]).lower().endswith(".tif")


def test_raster_reprojection_uses_gdal_warp(pipeline):
    warped = pipeline["reproject_raster"]
    assert warped["layer_type"] == "raster"
    assert warped["algorithm"]["id"] == "gdal:warpreproject"
    assert warped["crs"]["authid"] == "EPSG:4326"

    auto = pipeline["reproject_raster_auto"]
    assert auto["algorithm"]["id"] == "gdal:warpreproject"
    assert auto["crs"]["authid"] == "EPSG:4527"
    assert auto["auto_selected"]["epsg"] == 4527


def test_zonal_statistics_aligns_mismatched_crs(pipeline):
    mismatch = pipeline["zonal_mismatch"]
    assert mismatch["raster_alignment"]["changed"] is True
    assert mismatch["raster_alignment"]["crs"]["authid"] == "EPSG:4527"
    assert mismatch["statistics_columns"] == ["mm_count", "mm_sum"]
    assert mismatch["feature_count"] == 3


def test_single_point_layer_auto_projection(tools, sample_data):
    # ISSUE-016: QgsRectangle.isEmpty() is True for point layers; auto CGCS2000
    # must still resolve from the point coordinates.
    out = sample_data["outputs"]
    single = out / "single_point.geojson"
    _write_geojson(
        single,
        [_point(116.4074, 39.9042, {"name": "beijing"})],
    )
    result = tools["reproject_layer"].fn(
        input_path=str(single),
        target_crs="auto_cgcs2000",
        output_path=str(out / "single_point_4527.gpkg"),
    )
    assert result["ok"] is True, result
    assert result["crs"]["authid"] == "EPSG:4527"
    assert result["auto_selected"]["epsg"] == 4527


def test_generic_raster_output_binding(pipeline):
    generic = pipeline["generic_raster"]
    assert generic["algorithm_id"] == "gdal:warpreproject"
    assert generic["assigned_output_parameter"] == "OUTPUT"
    output = generic["outputs"]["OUTPUT"]
    assert output["layer_type"] == "raster"
    assert output["crs"]["authid"] == "EPSG:4527"
    assert str(generic["output_paths"][0]).lower().endswith(".tif")


def test_environment_reports_ltr_processing(pipeline, tools):
    env = tools["check_qgis_environment"].fn()
    assert env["ok"] is True
    assert env["qgis_version_int"] >= 30400
    assert "native" in env["processing_providers"]
    assert "gdal" in env["processing_providers"]
    assert env["processing_algorithm_count"] > 100


def test_search_and_generic_algorithm(pipeline):
    search = pipeline["search"]
    assert search["count"] > 0
    ids = [item["id"] for item in search["algorithms"]]
    assert ids[0] == "native:buffer"

    schema = pipeline["schema"]
    params = {p["name"]: p for p in schema["algorithms"][0]["parameters"]}
    assert {"INPUT", "DISTANCE", "SEGMENTS", "DISSOLVE", "OUTPUT"} <= set(params)
    assert params["DISSOLVE"]["type"] == "boolean"

    generic = pipeline["generic"]
    assert generic["algorithm_id"] == "native:centroids"
    output = generic["outputs"]["OUTPUT"]
    assert output["feature_count"] == 3
    assert output["crs"]["authid"] == "EPSG:4527"


def test_worker_stdout_stays_clean_after_processing(backend, pipeline):
    assert backend.stray_stdout() == []
    assert backend.execute("ping", {}) == {"pong": True}


def test_m2_rejects_output_overwriting_input(backend, tools, sample_data):
    districts = sample_data["districts"]
    before = districts.read_bytes()
    result = tools["buffer_layer"].fn(
        input_path=str(districts),
        distance_m=100,
        output_path=str(districts),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert districts.read_bytes() == before

    # The worker enforces the same rule, so a direct backend call cannot bypass
    # the MCP-layer validation either.
    from gismap_mcp.backends.base import BackendError

    with pytest.raises(BackendError) as excinfo:
        backend.execute(
            "buffer_layer",
            {
                "input_path": str(districts),
                "distance_m": 100,
                "auto_reproject": True,
                "output_path": str(districts),
            },
        )
    assert excinfo.value.code == "OUTPUT_OVERLAPS_INPUT"
    assert districts.read_bytes() == before


def test_m2_worker_survives_repeated_calls(backend, tools, sample_data, pipeline):
    """Leak check: repeated Processing calls must not break the worker."""

    out = sample_data["outputs"]
    for index in range(3):
        result = tools["run_qgis_algorithm"].fn(
            algorithm_id="native:centroids",
            parameters={"INPUT": pipeline["reproject"]["output_path"]},
            output_path=str(out / f"repeat_{index}.gpkg"),
        )
        assert result["ok"] is True, result
        assert Path(result["output_paths"][0]).exists()
    assert backend.execute("ping", {}) == {"pong": True}
    assert backend.stray_stdout() == []


def test_processing_feedback_is_captured_not_stdout(backend, tools, sample_data):
    """Algorithm feedback must be structured metadata, never stdout frames."""

    result = tools["run_qgis_algorithm"].fn(
        algorithm_id="native:fixgeometries",
        parameters={"INPUT": str(sample_data["invalid"])},
        output_path=str(sample_data["outputs"] / "feedback_probe.gpkg"),
    )
    assert result["ok"] is True, result
    meta = result["algorithm"]
    assert meta["id"] == "native:fixgeometries"
    assert isinstance(meta["warnings"], list)
    assert isinstance(meta["messages"], list)
    assert backend.stray_stdout() == []


def test_clip_repairs_invalid_input_geometry(tools, sample_data):
    out = sample_data["outputs"]
    result = tools["clip_layer"].fn(
        input_path=str(sample_data["invalid"]),
        mask_path=str(sample_data["mask"]),
        auto_fix_geometries=True,
        output_path=str(out / "clip_invalid_fixed.gpkg"),
    )
    assert result["ok"] is True, result
    assert result["geometries_repaired"] is True
    report = result["input_geometry_report"]
    assert report is not None and report["repaired"] is True
    assert report["invalid_before"] >= 1
    assert result["feature_count"] >= 1


def test_clip_strict_mode_rejects_invalid_input_geometry(tools, sample_data):
    out = sample_data["outputs"]
    result = tools["clip_layer"].fn(
        input_path=str(sample_data["invalid"]),
        mask_path=str(sample_data["mask"]),
        auto_fix_geometries=False,
        output_path=str(out / "clip_invalid_rejected.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_GEOMETRY"


def test_join_rejects_unknown_fields_to_copy(tools, sample_data):
    out = sample_data["outputs"]
    result = tools["spatial_join"].fn(
        input_path=str(sample_data["districts"]),
        join_path=str(sample_data["pois"]),
        fields_to_copy=["does_not_exist"],
        output_path=str(out / "join_bad_field.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_FIELD"
    assert "does_not_exist" in result["error"]["details"]["missing"]


def test_zonal_rejects_out_of_range_band(tools, sample_data, pipeline):
    out = sample_data["outputs"]
    result = tools["zonal_statistics"].fn(
        polygon_path=pipeline["reproject"]["output_path"],
        raster_path=pipeline["rasterize"]["output_paths"][0],
        band=9,
        output_path=str(out / "zonal_bad_band.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_BAND"


def test_worker_rejects_output_overwriting_sibling_mask(backend, sample_data):
    """The worker validates all inputs, not just the primary one."""

    from gismap_mcp.backends.base import BackendError

    out = sample_data["outputs"]
    mask_copy = out / "mask_copy.geojson"
    mask_copy.write_bytes(sample_data["mask"].read_bytes())
    with pytest.raises(BackendError) as excinfo:
        backend.execute(
            "clip_layer",
            {
                "input_path": str(sample_data["districts"]),
                "mask_path": str(mask_copy),
                "output_path": str(mask_copy),
            },
        )
    assert excinfo.value.code == "OUTPUT_OVERLAPS_INPUT"
    assert excinfo.value.details["input_path"] == str(mask_copy.resolve())


def test_output_parent_directories_are_created(tools, sample_data):
    out = sample_data["outputs"] / "deep" / "nested" / "dir"
    assert not out.exists()
    result = tools["run_qgis_algorithm"].fn(
        algorithm_id="native:centroids",
        parameters={"INPUT": str(sample_data["districts"])},
        output_path=str(out / "centroids.gpkg"),
    )
    assert result["ok"] is True, result
    assert (out / "centroids.gpkg").exists()


def test_default_output_suffixes_and_directories(tools, sample_data):
    out = sample_data["outputs"]
    buffer_result = tools["buffer_layer"].fn(
        input_path=str(sample_data["districts"]),
        distance_m=250,
        auto_reproject=True,
        output_path=str(out / "no_suffix_buffer"),
    )
    assert buffer_result["ok"] is True, buffer_result
    assert buffer_result["output_path"].lower().endswith(".gpkg")

    kde = tools["kernel_density"].fn(
        input_path=str(sample_data["pois"]),
        radius=2000,
        pixel_size=250,
        output_path=str(out / "no_suffix_kde"),
    )
    assert kde["ok"] is True, kde
    assert kde["output_path"].lower().endswith(".tif")


def test_empty_statistics_uses_all_supported_defaults(tools, sample_data, pipeline):
    result = tools["zonal_statistics"].fn(
        polygon_path=pipeline["reproject"]["output_path"],
        raster_path=pipeline["rasterize"]["output_paths"][0],
        column_prefix="d_",
        output_path=str(sample_data["outputs"] / "zonal_defaults.gpkg"),
    )
    assert result["ok"] is True, result
    assert result["statistics"] == ["count", "sum", "mean", "min", "max", "stdev"]
    assert set(result["statistics_columns"]) == {
        "d_count",
        "d_sum",
        "d_mean",
        "d_min",
        "d_max",
        "d_stdev",
    }
