"""Focused Phase 12 runtime-diagnostics tests.

These tests run in the project virtualenv (no PyQGIS/GDAL required) and pin the
actionable diagnostics added to ``check_qgis_environment`` on success and on
failure, plus the worker-isolation architecture guard.  The real-QGIS check at
the bottom is marked ``integration`` and skips when QGIS is not installed.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from gismap_mcp import qgis_env
from gismap_mcp.backends import headless
from gismap_mcp.backends.base import BackendError
from gismap_mcp.qgis_worker import env_checks


def _healthy_report(tmp_path: Path) -> tuple[dict, dict[str, str]]:
    project_data = tmp_path / "proj"
    project_data.mkdir()
    (project_data / "proj.db").write_text("x", encoding="utf-8")
    gdal_data = tmp_path / "gdal"
    gdal_data.mkdir()
    executable = tmp_path / "python.exe"
    executable.write_bytes(b"")
    prefix = tmp_path / "qgis"
    prefix.mkdir()
    report = {
        "qgis_version": "3.44.15",
        "gdal_version": "3.11.4",
        "proj_version": "9.6.2",
        "processing_algorithm_count": 440,
        "processing_providers": ["gdal", "native", "qgis"],
        "chinese_fonts": ["Microsoft YaHei", "SimHei"],
        "chinese_fonts_available": True,
        "layout_font_family": "Microsoft YaHei",
        "python_executable": str(executable),
        "prefix_path": str(prefix),
        "accelerators": {"numpy_gdal": True, "scipy": True, "vector_turbo": True},
        "worker": {"pid": 4242, "isolated_process": True},
    }
    environ = {
        "PROJ_DATA": str(project_data),
        "GDAL_DATA": str(gdal_data),
        "QT_QPA_PLATFORM": "offscreen",
    }
    return report, environ


def test_healthy_environment_is_ready_and_has_isolation_check(tmp_path):
    report, environ = _healthy_report(tmp_path)
    diagnostics = env_checks.build_runtime_diagnostics(report, environ=environ)
    assert diagnostics["health"]["ready"] is True
    assert diagnostics["health"]["status"] == "ok"
    ids = env_checks.check_ids(diagnostics["checks"])
    assert "qgis.version" in ids
    assert "processing.native_provider" in ids
    assert "worker.isolation" in ids
    assert "proj.data" in ids
    assert diagnostics["hints"] == []
    assert diagnostics["next_steps"]
    # Every failed/warning check must explain the next action.
    assert all(
        "hint" in item for item in diagnostics["checks"] if item["status"] != "pass"
    )
    json.dumps(diagnostics)


def test_unhealthy_environment_returns_errors_and_actionable_hints(tmp_path):
    report = {
        "qgis_version": "3.22.0",
        "gdal_version": None,
        "gdal_error": "ImportError: DLL load failed",
        "processing_algorithm_count": 0,
        "processing_providers": [],
        "chinese_fonts": [],
        "chinese_fonts_available": False,
        "layout_font_family": "",
        "python_executable": "",
        "prefix_path": "",
        "accelerators": {},
        "worker": {"pid": 1},
    }
    missing_proj = tmp_path / "missing-proj"
    diagnostics = env_checks.build_runtime_diagnostics(
        report, environ={"PROJ_DATA": str(missing_proj)}
    )
    health = diagnostics["health"]
    assert health["ready"] is False
    assert health["status"] == "error"
    assert health["counts"]["errors"] >= 4
    ids = env_checks.check_ids(diagnostics["checks"])
    assert {
        "qgis.version",
        "gdal.bindings",
        "proj.data",
        "processing.algorithms",
        "processing.native_provider",
        "fonts.cjk",
        "qt.offscreen",
    }.issubset(set(ids))
    # Errors come first and every non-pass check carries a concrete hint.
    assert diagnostics["checks"][0]["status"] == "error"
    for item in diagnostics["checks"]:
        if item["status"] != "pass":
            assert item.get("hint"), item
    hints = "\n".join(diagnostics["hints"])
    assert "3.28" in hints
    assert "proj.db" in hints
    assert "Processing" in hints
    assert diagnostics["health"]["counts"] == {
        "checks": len(diagnostics["checks"]),
        "passed": len([c for c in diagnostics["checks"] if c["status"] == "pass"]),
        "warnings": len([c for c in diagnostics["checks"] if c["status"] == "warning"]),
        "errors": len([c for c in diagnostics["checks"] if c["status"] == "error"]),
        "info": len([c for c in diagnostics["checks"] if c["status"] == "info"]),
    }


def test_qt_platform_not_offscreen_is_flagged(tmp_path):
    report, environ = _healthy_report(tmp_path)
    environ["QT_QPA_PLATFORM"] = "windows"
    diagnostics = env_checks.build_runtime_diagnostics(report, environ=environ)
    qt_check = next(
        item for item in diagnostics["checks"] if item["id"] == "qt.offscreen"
    )
    assert qt_check["status"] == "warning"
    assert "offscreen" in qt_check["hint"]


def test_version_tuple_parses_qgis_build_strings():
    assert env_checks.version_tuple("3.44.15-Bialowieza") == (3, 44, 15)
    assert env_checks.version_tuple("3.28.0") >= env_checks.MINIMUM_QGIS_VERSION
    assert env_checks.version_tuple("3.22.9") < env_checks.MINIMUM_QGIS_VERSION
    assert env_checks.version_tuple(None) == (0,)


def test_environment_snapshot_only_reports_runtime_variables(monkeypatch):
    monkeypatch.setenv("PROJ_DATA", "/data/proj")
    snapshot = env_checks.environment_snapshot()
    assert snapshot["PROJ_DATA"] == "/data/proj"
    assert set(snapshot) == set(env_checks.RUNTIME_ENV_VARS)
    assert "PATH" not in snapshot


def test_env_checks_module_stays_dependency_free():
    """The server venv imports this module; it must never import QGIS/GDAL/Qt."""

    source = Path("src/gismap_mcp/qgis_worker/env_checks.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    forbidden = {"qgis", "osgeo", "numpy", "PyQt5", "PyQt6", "processing"}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden, alias.name
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            assert root not in forbidden, node.module
    assert "print(" not in source
    assert "sys.stdout" not in source


# ---------------------------------------------------------------------------
# QGIS-not-found failure diagnostics
# ---------------------------------------------------------------------------


def test_find_qgis_failure_carries_actionable_details(tmp_path):
    with pytest.raises(qgis_env.QGISEnvironmentError) as excinfo:
        qgis_env.find_qgis(
            env={}, registry_lookup=list, search_bases=[tmp_path]
        )
    error = excinfo.value
    assert error.code == "QGIS_NOT_FOUND"
    details = error.details
    assert details["environment_variable"]["present"] is False
    assert details["search"] == {"explicit_bases": True, "base_count": 1}
    assert details["expected_layouts"]
    assert details["worker_isolation"]
    assert details["hints"]
    assert any(item["id"] == "qgis_env.search" for item in details["diagnostics"])
    json.dumps(details)  # must be JSON-safe for the MCP error payload


def test_find_qgis_reports_missing_env_path(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(qgis_env.QGISEnvironmentError) as excinfo:
        qgis_env.find_qgis(
            env={qgis_env.ENV_VAR: str(missing)},
            registry_lookup=list,
            search_bases=[tmp_path],
        )
    details = excinfo.value.details
    env_info = details["environment_variable"]
    assert env_info["present"] is True
    assert env_info["path_exists"] is False
    assert "does not exist" in details["hints"][0]


def test_discovery_diagnostics_redact_local_environment_paths(tmp_path):
    private_root = tmp_path / "private-user-root"
    secret_prefix = tmp_path / "private-conda-prefix"
    with pytest.raises(qgis_env.QGISEnvironmentError) as excinfo:
        qgis_env.find_qgis(
            env={
                qgis_env.ENV_VAR: str(private_root),
                "CONDA_PREFIX": str(secret_prefix),
            },
            registry_lookup=list,
            search_bases=[tmp_path / "empty"],
            path_lookup=False,
        )
    details = excinfo.value.details
    serialized = json.dumps(details)
    assert str(private_root) not in serialized
    assert str(secret_prefix) not in serialized
    assert details["environment_variable"]["value"] is None
    assert details["environment_variable"]["value_redacted"] is True
    assert details["conda_prefix"] == {"present": True}


def test_find_qgis_reports_existing_but_unusable_root(tmp_path):
    with pytest.raises(qgis_env.QGISEnvironmentError) as excinfo:
        qgis_env.find_qgis(
            env={qgis_env.ENV_VAR: str(tmp_path)},
            registry_lookup=list,
            search_bases=[tmp_path / "empty"],
        )
    details = excinfo.value.details
    assert details["environment_variable"]["path_exists"] is True
    root_check = next(
        item for item in details["diagnostics"] if item["id"] == "qgis_env.root"
    )
    assert "no usable QGIS layout" in root_check["message"]


def test_worker_failure_hints_are_evidence_based():
    assert "DLL" in qgis_env.worker_failure_hints("ImportError: DLL load failed")[0]
    assert "PROJ_DATA" in qgis_env.worker_failure_hints(
        "PROJ: proj_create_from_database: Cannot find proj.db"
    )[0]
    assert "QGIS Python" in qgis_env.worker_failure_hints(
        "ModuleNotFoundError: No module named 'qgis'"
    )[0]
    assert "permission" in qgis_env.worker_failure_hints(
        "PermissionError: [Errno 13] Permission denied"
    )[0].lower()
    generic = qgis_env.worker_failure_hints("")
    assert len(generic) == 1 and "manually" in generic[0]


def test_headless_backend_wraps_missing_qgis_with_details(monkeypatch):
    def fail() -> None:
        raise qgis_env.QGISEnvironmentError(
            "QGIS was not found.",
            code="QGIS_NOT_FOUND",
            details={"hints": ["install qgis"], "diagnostics": []},
        )

    monkeypatch.setattr(headless, "find_qgis", fail)
    with pytest.raises(BackendError) as excinfo:
        headless.HeadlessWorkerBackend(
            installation=None, autostart=True, startup_timeout=1
        )
    assert excinfo.value.code == "QGIS_ENVIRONMENT_ERROR"
    assert excinfo.value.details["hints"] == ["install qgis"]


def test_worker_crash_details_include_hints(tmp_path):
    from tests.fakes import make_fake_installation, write_fake_worker

    source_root = Path(__file__).resolve().parents[1] / "src"
    backend = headless.HeadlessWorkerBackend(
        make_fake_installation(tmp_path),
        runner=write_fake_worker(tmp_path),
        timeout=10,
        startup_timeout=10,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "FAKE_GISMAP_SRC": str(source_root),
        },
    )
    try:
        with pytest.raises(headless.WorkerCrashed) as excinfo:
            backend.execute("crash", {})
        details = excinfo.value.details
        assert details["worker_isolated"] is True
        assert details["hints"]
    finally:
        backend.close()


# ---------------------------------------------------------------------------
# Real QGIS: success payload is actionable and unchanged through the MCP tool
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_check_qgis_environment_reports_actionable_diagnostics():
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
    from gismap_mcp.server import create_server

    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))

    backend = headless.HeadlessWorkerBackend(
        installation, timeout=120, startup_timeout=180
    )
    try:
        result = backend.execute("check_environment", {})
        assert result["health"]["ready"] is True
        ids = {item["id"] for item in result["diagnostics"]}
        assert {
            "qgis.version",
            "gdal.bindings",
            "proj.data",
            "processing.algorithms",
            "processing.native_provider",
            "worker.isolation",
        }.issubset(ids)
        assert result["environment_variables"]["QT_QPA_PLATFORM"] == "offscreen"
        assert result["worker"]["isolated_process"] is True
        assert result["worker"]["pid"] > 0
        assert backend.stray_stdout() == []

        server = create_server(backend_factory=lambda: backend)
        payload = server._tool_manager.get_tool("check_qgis_environment").fn()
        assert payload["ok"] is True
        assert payload["diagnostics"] == result["diagnostics"]
        assert payload["health"] == result["health"]
        json.dumps(payload)
    finally:
        backend.close()
