"""Architecture + dispatch tests for M2 (no QGIS runtime required)."""

from __future__ import annotations

import inspect
from pathlib import Path

from gismap_mcp.qgis_worker import processing as proc
from gismap_mcp.qgis_worker import runner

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


def test_runner_registers_all_m2_actions():
    assert set(runner.M2_ACTIONS) == M2_ACTIONS
    assert len(runner.M2_ACTIONS) == 11


def test_every_registered_action_has_a_handler():
    for action in M2_ACTIONS:
        handler = getattr(proc, action)
        assert callable(handler), action
        assert list(inspect.signature(handler).parameters) == ["params"]


def test_dispatch_checks_m2_actions_before_unknown_action():
    source = inspect.getsource(runner._dispatch)
    assert "M2_ACTIONS" in source
    assert "getattr(processing, action)" in source


def test_server_never_imports_pyqgis_or_subprocess():
    """Architecture guard: server.py must only use QGISBackend.execute()."""

    import ast

    modules = ("server", "analysis_tools", "cartography_tools", "tool_inputs")
    source = "\n".join(
        Path(f"src/gismap_mcp/{name}.py").read_text(encoding="utf-8")
        for name in modules
    )
    tree = ast.parse(source)
    forbidden_modules = {"qgis", "processing", "subprocess"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_modules, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = (node.module or "").split(".")[0]
            assert module not in forbidden_modules, node.module
    identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "QgsApplication" not in identifiers
    assert "Popen" not in identifiers


def test_processing_module_has_no_module_level_qgis_imports():
    """Pure helpers must be importable in the MCP venv (unit tests)."""

    import ast

    source = Path("src/gismap_mcp/qgis_worker/processing.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in {"qgis", "processing"}, alias.name
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            assert root not in {"qgis", "processing"}, node.module
    # Function-local imports are expected and allowed.
    assert "from qgis.core import" in source


def test_processing_feedback_is_never_written_to_stdout():
    source = Path("src/gismap_mcp/qgis_worker/processing.py").read_text(
        encoding="utf-8"
    )
    assert "sys.stdout" not in source
    assert "print(" not in source


def test_worker_releases_project_between_calls():
    source = Path("src/gismap_mcp/qgis_worker/runner.py").read_text(encoding="utf-8")
    assert "_release_project()" in source
    assert "QgsProject.instance().clear()" in source


def test_processing_raises_structured_error_codes():
    error = proc.ProcessingError("boom", code="OUTPUT_OVERLAPS_INPUT", details={"a": 1})
    assert error.code == "OUTPUT_OVERLAPS_INPUT"
    assert error.details == {"a": 1}


def test_unknown_action_still_rejected():
    import pytest

    with pytest.raises(ValueError):
        runner._dispatch(None, "definitely_not_an_action", {})


# --- M3 dispatch ------------------------------------------------------------


def test_runner_registers_all_m3_actions():
    assert set(runner.M3_ACTIONS) == M3_ACTIONS
    assert len(runner.M3_ACTIONS) == 4


def test_m3_actions_are_dispatched_before_unknown_action():
    source = inspect.getsource(runner._dispatch)
    assert '"list_cartography_presets"' in source
    assert '"style_layer"' in source
    assert "gismap_mcp.qgis_worker import layout" in source
    assert "gismap_mcp.qgis_worker import styling" in source


def test_worker_initializes_gui_enabled_application_for_layouts():
    """PIT-001: layout export needs QgsApplication([], True) under offscreen."""

    source = Path("src/gismap_mcp/qgis_worker/runner.py").read_text(encoding="utf-8")
    assert "QgsApplication([], True)" in source
    # Only the explanatory comment may mention the GUI-less variant.
    code_lines = [
        line.split("#", 1)[0]
        for line in source.splitlines()
        if not line.lstrip().startswith("#")
    ]
    assert "QgsApplication([], False)" not in "\n".join(code_lines)
    assert "QT_QPA_PLATFORM" in source or "offscreen" in source


def test_worker_registers_cjk_fonts_before_rendering():
    source = Path("src/gismap_mcp/qgis_worker/runner.py").read_text(encoding="utf-8")
    assert "ensure_cjk_fonts" in source


def test_runner_still_cleans_stdout_and_project():
    source = Path("src/gismap_mcp/qgis_worker/runner.py").read_text(encoding="utf-8")
    assert "sys.stdout = sys.stderr" in source
    assert "os.dup(sys.stdout.fileno())" in source
    assert "_release_project()" in source


def test_layout_and_styling_have_no_stdout_writes():
    for name in ("layout.py", "styling.py"):
        source = Path("src/gismap_mcp/qgis_worker", name).read_text(encoding="utf-8")
        assert "sys.stdout" not in source
        assert "print(" not in source


def test_m3_modules_do_not_import_qgis_at_module_level():
    import ast

    for name in ("layout.py", "styling.py"):
        tree = ast.parse(
            Path("src/gismap_mcp/qgis_worker", name).read_text(encoding="utf-8")
        )
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("qgis"), (name, alias.name)
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("qgis"), (name, node.module)
