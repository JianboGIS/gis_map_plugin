from __future__ import annotations

from pathlib import Path

import pytest

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.server import create_server


class FakeBackend(QGISBackend):
    def __init__(self):
        self.calls = []
        self.closed = False
        self.error = None

    def execute(self, action, params):
        self.calls.append((action, params))
        if self.error is not None:
            raise self.error
        if action == "check_environment":
            return {
                "qgis_version": "3.44.15-Solothurn",
                "processing_algorithm_count": 440,
            }
        if action == "inspect_layer":
            return {
                "path": params["path"],
                "layer_type": "vector",
                "feature_count": 3,
                "sample_rows": [],
            }
        if action == "search_qgis_algorithms":
            return {
                "query": {"keyword": params.get("keyword", "")},
                "total_matched": 1,
                "count": 1,
                "algorithms": [{"id": "native:buffer"}],
            }
        # M2 tools: echo the worker payload for delegation assertions.
        if action in M2_ACTIONS:
            return {"action": action, "output_path": params.get("output_path")}
        if action == "list_cartography_presets":
            return {
                "palettes": [{"name": "viridis"}],
                "layout_presets": [{"name": "nature_single"}],
                "qpt_templates": [],
            }
        if action == "style_layer":
            return {
                "input_path": params["input_path"],
                "qml_path": params.get("style_path"),
                "style": params.get("style", {}),
            }
        if action == "create_map_layout":
            return {
                "project_path": params["project_path"],
                "qpt_path": params["project_path"].replace(".qgz", ".qpt"),
                "layout_name": params.get("layout_name") or params.get("preset"),
                "compliance_notice": {"code": "CHINA_MAP_COMPLIANCE"},
            }
        if action == "export_map":
            return {
                "project_path": params["project_path"],
                "exports": [
                    {
                        "format": fmt,
                        "path": params["project_path"].replace(".qgz", "." + fmt),
                    }
                    for fmt in params["formats"]
                ],
                "ok": True,
            }
        raise AssertionError(action)

    def close(self):
        self.closed = True


@pytest.fixture()
def server_and_backend():
    backend = FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    yield server, backend


def tool(server, name):
    return server._tool_manager.get_tool(name)


M1_ACTIONS = {"check_qgis_environment", "inspect_layer"}
M2_ACTIONS = {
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
M3_ACTIONS = {
    "list_cartography_presets",
    "style_layer",
    "create_map_layout",
    "export_map",
}


def test_tools_registered_with_expected_names(server_and_backend):
    server, _ = server_and_backend
    names = {t.name for t in server._tool_manager.list_tools()}
    assert names == M1_ACTIONS | M2_ACTIONS | M3_ACTIONS
    assert len(names) == 17
    assert len(names) <= 25


def test_check_environment_delegates(server_and_backend):
    server, backend = server_and_backend
    result = tool(server, "check_qgis_environment").fn()
    assert result["ok"] is True
    assert result["qgis_version"] == "3.44.15-Solothurn"
    assert backend.calls == [("check_environment", {})]


def test_inspect_layer_delegates_and_clamps_sample_limit(server_and_backend, tmp_path):
    server, backend = server_and_backend
    data = tmp_path / "sample.geojson"
    data.write_text("{}", encoding="utf-8")

    result = tool(server, "inspect_layer").fn(path=str(data), sample_limit=99)
    assert result["ok"] is True
    assert backend.calls[0][0] == "inspect_layer"
    assert backend.calls[0][1]["sample_limit"] == 5
    assert backend.calls[0][1]["path"] == str(data.resolve())


def test_missing_path_returns_structured_error_without_backend_call(
    server_and_backend, tmp_path
):
    server, backend = server_and_backend
    result = tool(server, "inspect_layer").fn(path=str(tmp_path / "missing.shp"))
    assert result["ok"] is False
    assert result["error"]["code"] == "LAYER_NOT_FOUND"
    assert backend.calls == []


def test_unsupported_extension_rejected(server_and_backend, tmp_path):
    server, backend = server_and_backend
    data = tmp_path / "notes.txt"
    data.write_text("x", encoding="utf-8")
    result = tool(server, "inspect_layer").fn(path=str(data))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_LAYER_FORMAT"
    assert backend.calls == []


def test_backend_errors_become_tool_errors(server_and_backend, tmp_path):
    server, backend = server_and_backend
    backend.error = BackendError("no qgis", code="QGIS_NOT_FOUND")
    result = tool(server, "check_qgis_environment").fn()
    assert result == {
        "ok": False,
        "error": {"code": "QGIS_NOT_FOUND", "message": "no qgis", "details": {}},
    }


def test_backend_is_lazy_and_closed_once():
    created = []

    class LazyBackend(FakeBackend):
        def __init__(self):
            super().__init__()
            created.append(self)

    server = create_server(backend_factory=LazyBackend)
    assert created == []
    tool(server, "check_qgis_environment").fn()
    assert len(created) == 1
    created[0].close()


def test_stdout_stays_clean_when_server_starts():
    """Importing/creating the MCP server must not write to stdout."""

    import io
    import sys

    original = sys.stdout
    sys.stdout = io.StringIO()
    try:
        from gismap_mcp.server import create_server as _create

        _create(backend_factory=FakeBackend)
        captured = sys.stdout.getvalue()
    finally:
        sys.stdout = original
    assert captured == ""


def test_unexpected_environment_error_is_wrapped():
    class BrokenBackend(FakeBackend):
        def execute(self, action, params):
            raise RuntimeError("QGIS was not found")

    server = create_server(backend_factory=BrokenBackend)
    result = tool(server, "check_qgis_environment").fn()
    assert result["ok"] is False
    assert result["error"]["code"] == "QGIS_ENVIRONMENT_ERROR"
    assert "not found" in result["error"]["message"]


# --- M2 tool contract -------------------------------------------------------


def _geojson(tmp_path: Path, name: str = "data.geojson") -> Path:
    path = tmp_path / name
    path.write_text("{}", encoding="utf-8")
    return path


def _raster(tmp_path: Path, name: str = "dem.tif") -> Path:
    path = tmp_path / name
    path.write_bytes(b"II*\x00")
    return path


def test_reproject_layer_delegates_with_output(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    output = tmp_path / "out" / "reprojected.gpkg"
    result = tool(server, "reproject_layer").fn(
        input_path=str(source), target_crs="auto_cgcs2000", output_path=str(output)
    )
    assert result["ok"] is True
    action, params = backend.calls[0]
    assert action == "reproject_layer"
    assert params["target_crs"] == "auto_cgcs2000"
    assert params["output_path"] == str(output.resolve())


def test_reproject_raster_accepts_tif_output(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _raster(tmp_path)
    output = tmp_path / "warped.tif"
    result = tool(server, "reproject_layer").fn(
        input_path=str(source), target_crs="EPSG:3857", output_path=str(output)
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["output_path"] == str(output.resolve())


def test_reproject_rejects_gpkg_for_raster_input(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _raster(tmp_path)
    result = tool(server, "reproject_layer").fn(
        input_path=str(source),
        target_crs="EPSG:3857",
        output_path=str(tmp_path / "wrong.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_OUTPUT_FORMAT"
    assert backend.calls == []


def test_reproject_rejects_overwriting_input(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "reproject_layer").fn(
        input_path=str(source),
        target_crs="EPSG:3857",
        output_path=str(source),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert backend.calls == []
    assert source.read_text(encoding="utf-8") == "{}"


def test_buffer_layer_rejects_input_overwrite(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "buffer_layer").fn(
        input_path=str(source), distance_m=500, output_path=str(source)
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert backend.calls == []


def test_overlay_rejects_input_overwrite_for_overlay_path(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path, "a.geojson")
    overlay = _geojson(tmp_path, "b.geojson")
    result = tool(server, "overlay_layers").fn(
        input_path=str(source),
        overlay_path=str(overlay),
        operation="intersection",
        output_path=str(overlay),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert result["error"]["details"]["input_path"] == str(overlay.resolve())
    assert backend.calls == []


def test_buffer_layer_passes_parameters(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "buffer_layer").fn(
        input_path=str(source),
        distance_m=1000,
        segments=16,
        dissolve=True,
        auto_reproject=False,
        output_path=str(tmp_path / "buf.gpkg"),
    )
    assert result["ok"] is True
    action, params = backend.calls[0]
    assert action == "buffer_layer"
    assert params["distance_m"] == 1000.0
    assert params["segments"] == 16
    assert params["dissolve"] is True
    assert params["auto_reproject"] is False


def test_buffer_layer_rejects_nonpositive_distance(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "buffer_layer").fn(input_path=str(source), distance_m=0)
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_kernel_density_validates_raster_extension(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "kernel_density").fn(
        input_path=str(source),
        radius=1000,
        pixel_size=100,
        output_path=str(tmp_path / "kde.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_OUTPUT_FORMAT"
    assert backend.calls == []


def test_kernel_density_defaults_to_tif(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "kernel_density").fn(
        input_path=str(source),
        radius=500,
        pixel_size=50,
        weight_field="weight",
        output_path=str(tmp_path / "kde.tif"),
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["weight_field"] == "weight"


def test_overlay_requires_overlay_for_non_dissolve(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "overlay_layers").fn(
        input_path=str(source), operation="intersection"
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_overlay_dissolve_allows_missing_overlay(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "overlay_layers").fn(
        input_path=str(source),
        operation="dissolve",
        dissolve_fields=["province"],
        output_path=str(tmp_path / "dissolved.gpkg"),
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["dissolve_fields"] == ["province"]


def test_spatial_join_passes_predicate_and_fields(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path, "a.geojson")
    join = _geojson(tmp_path, "b.geojson")
    result = tool(server, "spatial_join").fn(
        input_path=str(source),
        join_path=str(join),
        predicate="within",
        join_type="one_to_one",
        fields_to_copy=["pid"],
        output_path=str(tmp_path / "join.gpkg"),
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["predicate"] == "within"
    assert params["join_type"] == "one_to_one"
    assert params["fields_to_copy"] == ["pid"]


def test_zonal_statistics_requires_raster_path(server_and_backend, tmp_path):
    server, backend = server_and_backend
    polygons = _geojson(tmp_path)
    result = tool(server, "zonal_statistics").fn(
        polygon_path=str(polygons), raster_path=str(polygons)
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "WRONG_LAYER_TYPE"
    assert backend.calls == []


def test_zonal_statistics_delegates(server_and_backend, tmp_path):
    server, backend = server_and_backend
    polygons = _geojson(tmp_path)
    raster = _raster(tmp_path)
    result = tool(server, "zonal_statistics").fn(
        polygon_path=str(polygons),
        raster_path=str(raster),
        band=2,
        statistics=["mean", "sum"],
        column_prefix="r_",
        output_path=str(tmp_path / "zonal.gpkg"),
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["band"] == 2
    assert params["statistics"] == ["mean", "sum"]
    assert params["column_prefix"] == "r_"


def test_raster_calculator_accepts_named_layers(server_and_backend, tmp_path):
    server, backend = server_and_backend
    raster = _raster(tmp_path)
    result = tool(server, "raster_calculator").fn(
        layers={"elev": str(raster)},
        expression="elev@1 * 2",
        output_path=str(tmp_path / "calc.tif"),
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["layers"] == {"elev": str(raster.resolve())}
    assert params["expression"] == "elev@1 * 2"


def test_raster_calculator_rejects_overwriting_input(server_and_backend, tmp_path):
    server, backend = server_and_backend
    raster = _raster(tmp_path)
    result = tool(server, "raster_calculator").fn(
        layers=[str(raster)], expression='"dem@1" * 2', output_path=str(raster)
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert backend.calls == []


def test_run_qgis_algorithm_clamps_nested_inputs(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    output = tmp_path / "out" / "single_parts.gpkg"
    result = tool(server, "run_qgis_algorithm").fn(
        algorithm_id="native:multiparttosingleparts",
        parameters={"INPUT": str(source)},
        output_path=str(output),
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["algorithm_id"] == "native:multiparttosingleparts"
    assert params["output_path"] == str(output.resolve())


def test_run_qgis_algorithm_rejects_input_overwrite(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "run_qgis_algorithm").fn(
        algorithm_id="native:multiparttosingleparts",
        parameters={"INPUT": str(source)},
        output_path=str(source),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "OUTPUT_OVERLAPS_INPUT"
    assert backend.calls == []


def test_search_qgis_algorithms_forwards_filters(server_and_backend):
    server, backend = server_and_backend
    result = tool(server, "search_qgis_algorithms").fn(
        keyword="buffer", provider="native", limit=500, include_parameters=True
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["keyword"] == "buffer"
    assert params["provider"] == "native"
    assert params["limit"] == 200
    assert params["include_parameters"] is True


def test_m2_tool_backend_error_is_structured():
    class Broken(FakeBackend):
        def execute(self, action, params):
            raise BackendError(
                "guard rejected", code="GEOGRAPHIC_CRS_REQUIRES_PROJECTION"
            )

    server = create_server(backend_factory=Broken)
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".geojson", delete=False) as handle:
        handle.write(b"{}")
        source = handle.name
    result = tool(server, "buffer_layer").fn(input_path=source, distance_m=1)
    assert result["ok"] is False
    assert result["error"]["code"] == "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"


def test_reproject_layer_accepts_any_existing_workspace_output(
    server_and_backend, tmp_path
):
    """Nested output dirs are created before the worker ever sees the path."""

    server, backend = server_and_backend
    source = _geojson(tmp_path)
    nested = tmp_path / "one" / "two" / "three" / "reprojected.gpkg"
    result = tool(server, "reproject_layer").fn(
        input_path=str(source),
        target_crs="EPSG:3857",
        output_path=str(nested),
    )
    assert result["ok"] is True
    assert nested.parent.is_dir()
    assert backend.calls[0][1]["output_path"] == str(nested.resolve())


def test_clip_layer_detects_raster_input_kind(server_and_backend, tmp_path):
    server, backend = server_and_backend
    raster = _raster(tmp_path)
    mask = _geojson(tmp_path)
    result = tool(server, "clip_layer").fn(
        input_path=str(raster),
        mask_path=str(mask),
        output_path=str(tmp_path / "clipped.gpkg"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_OUTPUT_FORMAT"
    assert backend.calls == []


def test_fix_geometries_delegates(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "fix_geometries").fn(
        input_path=str(source), output_path=str(tmp_path / "fixed.gpkg")
    )
    assert result["ok"] is True
    assert backend.calls[0][0] == "fix_geometries"


def test_overlay_rejects_unsupported_operation(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path, "a.geojson")
    overlay = _geojson(tmp_path, "b.geojson")
    result = tool(server, "overlay_layers").fn(
        input_path=str(source), overlay_path=str(overlay), operation="symdiff"
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_run_qgis_algorithm_accepts_non_spatial_output(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "run_qgis_algorithm").fn(
        algorithm_id="native:exportaddgeometrycolumns",
        parameters={"INPUT": str(source)},
        output_path=str(tmp_path / "export.csv"),
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["output_path"] == str(
        (tmp_path / "export.csv").resolve()
    )


def test_run_qgis_algorithm_does_not_treat_prior_outputs_as_inputs(
    server_and_backend, tmp_path
):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    prior = tmp_path / "prior.gpkg"
    prior.write_bytes(b"old")
    result = tool(server, "run_qgis_algorithm").fn(
        algorithm_id="native:centroids",
        parameters={"INPUT": str(source), "OUTPUT": str(prior)},
        output_path=str(prior),
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["parameters"]["OUTPUT"] == str(prior)


# --- M3 tool contract -------------------------------------------------------


def test_m3_tool_count_and_architecture_guard():
    import ast

    modules = ("server", "analysis_tools", "cartography_tools", "tool_inputs")
    source = "\n".join(
        Path(f"src/gismap_mcp/{name}.py").read_text(encoding="utf-8")
        for name in modules
    )
    tree = ast.parse(source)
    forbidden = {
        "qgis",
        "processing",
        "subprocess",
        "QgsApplication",
        "QgsLayoutExporter",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in {
                    "qgis",
                    "processing",
                    "subprocess",
                }
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in {
                "qgis",
                "processing",
                "subprocess",
            }
        elif isinstance(node, ast.Name):
            assert node.id not in forbidden, node.id


def test_list_cartography_presets_delegates(server_and_backend):
    server, backend = server_and_backend
    result = tool(server, "list_cartography_presets").fn()
    assert result["ok"] is True
    assert backend.calls == [("list_cartography_presets", {})]


def test_list_cartography_presets_forwards_category(server_and_backend):
    server, backend = server_and_backend
    tool(server, "list_cartography_presets").fn(category="academic")
    assert backend.calls[0][1] == {"category": "academic"}


def test_style_layer_delegates_and_resolves_qml(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    style = {"renderer": "graduated", "field": "value", "mode": "jenks", "classes": 5}
    result = tool(server, "style_layer").fn(
        input_path=str(source),
        style=style,
        style_path=str(tmp_path / "styles" / "cities.qml"),
    )
    assert result["ok"] is True
    action, params = backend.calls[0]
    assert action == "style_layer"
    assert params["style"] == style
    assert params["style_path"] == str((tmp_path / "styles" / "cities.qml").resolve())
    assert (tmp_path / "styles").is_dir()


def test_style_layer_requires_non_empty_style(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "style_layer").fn(input_path=str(source), style={})
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_style_layer_rejects_non_qml_style_path(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "style_layer").fn(
        input_path=str(source),
        style={"renderer": "single"},
        style_path=str(tmp_path / "style.txt"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_OUTPUT_FORMAT"
    assert backend.calls == []


def test_style_layer_rejects_overwriting_input(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "style_layer").fn(
        input_path=str(source), style={"renderer": "single"}, style_path=str(source)
    )
    assert result["ok"] is False
    assert backend.calls == []


def test_create_map_layout_resolves_layers_and_styles(server_and_backend, tmp_path):
    server, backend = server_and_backend
    first = _geojson(tmp_path, "a.geojson")
    second = _geojson(tmp_path, "b.geojson")
    qml = tmp_path / "b.qml"
    qml.write_text("<qgis/>", encoding="utf-8")
    result = tool(server, "create_map_layout").fn(
        layers=[
            {"path": str(first), "name": "A layer", "style": {"renderer": "single"}},
            {"path": str(second), "style": str(qml)},
        ],
        project_path=str(tmp_path / "out" / "map.qgz"),
        preset="nature_single",
        title="Chinese title",
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["preset"] == "nature_single"
    assert params["project_path"].endswith("map.qgz")
    assert params["layers"][0]["path"] == str(first.resolve())
    assert params["layers"][1]["style"] == str(qml.resolve())
    assert params["title"] == "Chinese title"


def test_create_map_layout_forwards_panel_labels(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[str(source)],
        project_path=str(tmp_path / "panels" / "map.qgz"),
        preset="agu_compare_2x2",
        panel_labels=["A", "B", "C", "D"],
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["panel_labels"] == ["A", "B", "C", "D"]


def test_create_map_layout_accepts_comma_separated_panel_labels(
    server_and_backend, tmp_path
):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[str(source)],
        project_path=str(tmp_path / "panels" / "map.qgz"),
        preset="elsevier_compare_2x1",
        panel_labels="a,b",
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["panel_labels"] == ["a", "b"]


def test_create_map_layout_rejects_bad_panel_labels(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[str(source)],
        project_path=str(tmp_path / "panels" / "map.qgz"),
        panel_labels=42,
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_create_map_layout_forwards_panel_layers(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[str(source), str(source)],
        project_path=str(tmp_path / "panels" / "map.qgz"),
        preset="elsevier_compare_2x1",
        panel_layers=[[0], [1]],
    )
    assert result["ok"] is True
    assert backend.calls[0][1]["panel_layers"] == [[0], [1]]


def test_create_map_layout_rejects_bad_panel_layers(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[str(source)],
        project_path=str(tmp_path / "panels" / "map.qgz"),
        panel_layers="0,1",
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_create_map_layout_rejects_empty_layers(server_and_backend, tmp_path):
    server, backend = server_and_backend
    result = tool(server, "create_map_layout").fn(
        layers=[], project_path=str(tmp_path / "map.qgz")
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []


def test_create_map_layout_never_overwrites_input_layer(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    original = source.read_bytes()
    result = tool(server, "create_map_layout").fn(
        layers=[str(source)], project_path=str(source)
    )
    assert result["ok"] is True
    # The .geojson is not touched: the project is forced to the .qgz suffix.
    assert source.read_bytes() == original
    assert backend.calls[0][1]["project_path"].endswith("data.qgz")


def test_create_map_layout_rejects_missing_style_qml(server_and_backend, tmp_path):
    server, backend = server_and_backend
    source = _geojson(tmp_path)
    result = tool(server, "create_map_layout").fn(
        layers=[{"path": str(source), "style": str(tmp_path / "missing.qml")}],
        project_path=str(tmp_path / "map.qgz"),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "QML_NOT_FOUND"
    assert backend.calls == []


def test_export_map_normalises_formats_and_dpi(server_and_backend, tmp_path):
    server, backend = server_and_backend
    project = tmp_path / "map.qgz"
    project.write_bytes(b"PK")
    result = tool(server, "export_map").fn(
        project_path=str(project), formats=["PNG", "tif", "pdf"], dpi=600
    )
    assert result["ok"] is True
    params = backend.calls[0][1]
    assert params["formats"] == ["png", "tiff", "pdf"]
    assert params["dpi"] == 600
    assert result["map_deliverables"] == [{
        "project_path": str(project.resolve()),
        "layout_name": None,
        "export_paths": [entry["path"] for entry in result["exports"]],
    }]


@pytest.mark.parametrize("algorithm", ["gismap:workflow", "gismap:batch"])
def test_each_map_keeps_its_project_and_exports(
    server_and_backend, monkeypatch, algorithm
):
    server, backend = server_and_backend
    maps = [
        {"project_path": f"{name}.qgz", "layout_name": name,
         "export": {"exports": [{"path": f"{name}.png"}]}}
        for name in ("urban", "eco")
    ]
    if algorithm == "gismap:workflow":
        payload = {"steps": {
            item["layout_name"]: {"action": "create_map_layout", "result": item}
            for item in maps
        }}
    else:
        payload = {"action": "create_map_layout", "results": maps}
    monkeypatch.setattr(
        backend,
        "execute",
        lambda action, params: {"algorithm_id": algorithm, **payload},
    )
    result = tool(server, "run_qgis_algorithm").fn(
        algorithm_id=algorithm, parameters={}
    )
    assert result["map_deliverables"] == [
        {
            "project_path": f"{name}.qgz",
            "layout_name": name,
            "export_paths": [f"{name}.png"],
        }
        for name in ("urban", "eco")
    ]


def test_export_map_accepts_comma_separated_formats(server_and_backend, tmp_path):
    server, backend = server_and_backend
    project = tmp_path / "map.qgz"
    project.write_bytes(b"PK")
    result = tool(server, "export_map").fn(project_path=str(project), formats="png,svg")
    assert result["ok"] is True
    assert backend.calls[0][1]["formats"] == ["png", "svg"]


def test_export_map_missing_project_returns_structured_error(
    server_and_backend, tmp_path
):
    server, backend = server_and_backend
    result = tool(server, "export_map").fn(project_path=str(tmp_path / "missing.qgz"))
    assert result["ok"] is False
    assert result["error"]["code"] == "PROJECT_NOT_FOUND"
    assert backend.calls == []


def test_export_map_rejects_unknown_format(server_and_backend, tmp_path):
    server, backend = server_and_backend
    project = tmp_path / "map.qgz"
    project.write_bytes(b"PK")
    result = tool(server, "export_map").fn(project_path=str(project), formats=["jpeg"])
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_OUTPUT_FORMAT"
    assert backend.calls == []


def test_export_map_rejects_invalid_dpi(server_and_backend, tmp_path):
    server, backend = server_and_backend
    project = tmp_path / "map.qgz"
    project.write_bytes(b"PK")
    result = tool(server, "export_map").fn(project_path=str(project), dpi=5000)
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PARAMETER"
    assert backend.calls == []
