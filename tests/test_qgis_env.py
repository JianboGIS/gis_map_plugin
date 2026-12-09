from __future__ import annotations

from pathlib import Path

import pytest

from gismap_mcp.qgis_env import (
    ENV_VAR,
    QGISEnvironmentError,
    detect_qgis,
    find_qgis,
    installation_from_root,
)



def make_tree(base: Path, *, ltr: bool = True, include_python_bin: bool = True) -> Path:
    root = base / "QGIS"
    prefix = root / "apps" / ("qgis-ltr" if ltr else "qgis")
    (prefix / "python" / "qgis").mkdir(parents=True)
    (prefix / "qtplugins").mkdir(parents=True)
    (root / "bin").mkdir(parents=True)
    (root / "apps" / "Python312").mkdir(parents=True)
    (root / "apps" / "Python312" / "python.exe").write_bytes(b"")
    if include_python_bin:
        (root / "bin" / "python3.exe").write_bytes(b"")
    wrapper = "python-qgis-ltr.bat" if ltr else "python-qgis.bat"
    (root / "bin" / wrapper).write_text("@echo off\n", encoding="ascii")
    (root / "bin" / "qgis_process-qgis-ltr.bat").write_text("@echo off\n", encoding="ascii")
    (root / "share" / "proj").mkdir(parents=True)
    (root / "apps" / "gdal" / "share" / "gdal").mkdir(parents=True)
    (root / "apps" / "Qt5" / "plugins").mkdir(parents=True)
    return root


def test_environment_variable_wins(tmp_path, monkeypatch):
    env_root = make_tree(tmp_path / "env")
    scan_root = make_tree(tmp_path / "scan")
    installation = detect_qgis(
        env={ENV_VAR: str(env_root)},
        registry_lookup=lambda: [scan_root],
        search_bases=[tmp_path / "scan"],
    )
    assert installation is not None
    assert installation.root == env_root.resolve()
    assert installation.source == "environment"
    assert installation.is_ltr is True


def test_registry_wins_over_scan(tmp_path):
    registry_root = make_tree(tmp_path / "registry")
    scan_base = tmp_path / "scan"
    scan_base.mkdir()
    make_tree(scan_base)

    installation = detect_qgis(
        env={},
        registry_lookup=lambda: [registry_root],
        search_bases=[scan_base],
    )
    assert installation is not None
    assert installation.root == registry_root.resolve()
    assert installation.source == "registry"


def test_scan_finds_program_files_qgis(tmp_path):
    base = tmp_path / "Program Files"
    root = make_tree(base)
    installation = detect_qgis(
        env={},
        registry_lookup=lambda: [],
        search_bases=[base],
    )
    assert installation is not None
    assert installation.root == root.resolve()
    assert installation.source == "scan"
    assert installation.python_executable == (root / "bin" / "python3.exe").resolve()


def test_scan_resolves_osgeo4w64(tmp_path):
    drive = tmp_path
    osgeo = drive / "OSGeo4W64"
    make_tree(osgeo)
    # make_tree nests QGIS under base; move layout to OSGeo4W64 root shape
    nested = osgeo / "QGIS"
    for item in list(nested.iterdir()):
        item.rename(osgeo / item.name)
    nested.rmdir()
    installation = detect_qgis(env={}, registry_lookup=lambda: [], search_bases=[drive])
    assert installation is not None
    assert installation.root == osgeo.resolve()


def test_not_found_and_find_raises(tmp_path):
    assert detect_qgis(env={}, registry_lookup=lambda: [], search_bases=[tmp_path]) is None
    with pytest.raises(QGISEnvironmentError):
        find_qgis(env={}, registry_lookup=lambda: [], search_bases=[tmp_path])


def test_installation_build_env_and_command(tmp_path):
    root = make_tree(tmp_path)
    installation = installation_from_root(root)
    assert installation is not None
    env = installation.build_env(
        {"PATH": "C:\\Windows", "KEEP": "yes"},
        extra_pythonpath=[tmp_path / "src"],
    )
    assert env["KEEP"] == "yes"
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["OSGEO4W_ROOT"] == str(root.resolve())
    assert env["QGIS_PREFIX_PATH"].endswith("apps/qgis-ltr")
    assert "qgis-ltr\\python" in env["PYTHONPATH"]
    assert str((tmp_path / "src").resolve()) in env["PYTHONPATH"]
    assert env["GDAL_DATA"].endswith("share\\gdal") or env["GDAL_DATA"].endswith("share/gdal")
    assert env["PROJ_DATA"].endswith("proj")

    command = installation.build_python_command(tmp_path / "runner.py")
    assert command[0].endswith("python3.exe")
    assert command[1] == "-u"
    assert command[2].endswith("runner.py")


def test_accepts_bin_and_apps_prefix(tmp_path):
    root = make_tree(tmp_path)
    for candidate in (root / "bin", root / "apps" / "qgis-ltr", root / "apps"):
        installation = installation_from_root(candidate)
        assert installation is not None
        assert installation.root == root.resolve()
