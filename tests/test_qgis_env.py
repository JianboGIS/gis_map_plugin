from __future__ import annotations

import os
from pathlib import Path

import pytest

from gismap_mcp import qgis_env
from gismap_mcp.qgis_env import (
    ENV_VAR,
    QGISEnvironmentError,
    QGISInstallation,
    _default_search_bases,
    detect_qgis,
    find_qgis,
    installation_from_root,
)


def make_tree(
    base: Path,
    *,
    ltr: bool = True,
    include_python_bin: bool = True,
    name: str = "QGIS",
) -> Path:
    root = base / name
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
    (root / "bin" / "qgis_process-qgis-ltr.bat").write_text(
        "@echo off\n", encoding="ascii"
    )
    (root / "share" / "proj").mkdir(parents=True)
    (root / "apps" / "gdal" / "share" / "gdal").mkdir(parents=True)
    (root / "apps" / "Qt5" / "plugins").mkdir(parents=True)
    return root


def make_macos_bundle(base: Path, *, ltr: bool = True) -> Path:
    """Create a minimal but realistic ``QGIS[-LTR].app`` bundle."""

    bundle = base / ("QGIS-LTR.app" if ltr else "QGIS.app")
    contents = bundle / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    (macos / "bin").mkdir(parents=True)
    (macos / "bin" / "python3").write_text("#!/bin/sh\n", encoding="ascii")
    (macos / "bin" / "qgis_process").write_text("#!/bin/sh\n", encoding="ascii")
    (macos / "lib").mkdir()
    framework = (
        contents / "Frameworks" / "Python.framework" / "Versions" / "Current" / "bin"
    )
    framework.mkdir(parents=True)
    (framework / "python3").write_text("#!/bin/sh\n", encoding="ascii")
    (resources / "python" / "qgis").mkdir(parents=True)
    (resources / "python" / "plugins").mkdir(parents=True)
    (resources / "share" / "qgis" / "python").mkdir(parents=True)
    (resources / "share" / "qgis" / "python" / "plugins").mkdir(parents=True)
    (resources / "gdal").mkdir(parents=True)
    (resources / "proj").mkdir(parents=True)
    (contents / "PlugIns").mkdir(parents=True)
    (resources / "qtplugins").mkdir(parents=True)
    return bundle


def make_linux_prefix(base: Path, name: str = "qgis") -> Path:
    """Create a minimal Linux/conda style install prefix."""

    prefix = base / name
    (prefix / "share" / "qgis" / "python" / "qgis").mkdir(parents=True)
    (prefix / "share" / "qgis" / "python" / "plugins").mkdir(parents=True)
    (prefix / "share" / "gdal").mkdir(parents=True)
    (prefix / "share" / "proj").mkdir(parents=True)
    (prefix / "lib" / "python3" / "dist-packages").mkdir(parents=True)
    (prefix / "lib" / "qt5" / "plugins").mkdir(parents=True)
    (prefix / "lib" / "qt6" / "plugins").mkdir(parents=True)
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "python3").write_bytes(b"")
    (prefix / "bin" / "qgis_process").write_bytes(b"")
    return prefix


# --- Windows / OSGeo4W discovery -------------------------------------------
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
    assert (
        detect_qgis(env={}, registry_lookup=lambda: [], search_bases=[tmp_path]) is None
    )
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
    # OS-agnostic: PYTHONPATH is os.pathsep-joined, not always backslashes.
    assert str(installation.prefix / "python") in env["PYTHONPATH"].split(os.pathsep)
    assert str((tmp_path / "src").resolve()) in env["PYTHONPATH"]
    assert env["GDAL_DATA"].endswith("share\\gdal") or env["GDAL_DATA"].endswith(
        "share/gdal"
    )
    assert env["PROJ_DATA"].endswith("proj")


def test_windows_build_env_preserves_systemroot_from_host(tmp_path, monkeypatch):
    root = make_tree(tmp_path)
    installation = installation_from_root(root)
    assert installation is not None
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")

    env = installation.build_env({"PATH": r"C:\Tools"}, platform="win32")
    assert env["SYSTEMROOT"] == r"C:\Windows"

    explicit = installation.build_env(
        {"PATH": r"C:\Tools", "SystemRoot": r"D:\CustomWin"},
        platform="win32",
    )
    assert explicit["SystemRoot"] == r"D:\CustomWin"
    assert "SYSTEMROOT" not in explicit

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


# --- macOS bundle discovery -------------------------------------------------
@pytest.mark.parametrize(
    "entry",
    ["bundle", "contents", "macos", "resources", "macos_bin"],
)
def test_macos_bundle_entry_points_normalise_to_same_installation(tmp_path, entry):
    bundle = make_macos_bundle(tmp_path, ltr=True)
    contents = bundle / "Contents"
    candidates = {
        "bundle": bundle,
        "contents": contents,
        "macos": contents / "MacOS",
        "resources": contents / "Resources",
        "macos_bin": contents / "MacOS" / "bin",
    }
    installation = installation_from_root(candidates[entry])
    assert installation is not None, entry
    assert installation.root == (contents / "MacOS").resolve()
    assert installation.prefix == (contents / "Resources").resolve()
    assert (
        installation.python_executable
        == (contents / "MacOS" / "bin" / "python3").resolve()
    )
    assert installation.qgis_process_wrapper == (
        contents / "MacOS" / "bin" / "qgis_process"
    ).resolve()
    assert installation.is_ltr is True


def test_macos_bundle_python_paths_and_resources(tmp_path):
    bundle = make_macos_bundle(tmp_path, ltr=False)
    contents = (bundle / "Contents").resolve()
    installation = installation_from_root(bundle)
    assert installation is not None
    assert installation.is_ltr is False

    python_paths = [str(path) for path in installation.python_paths]
    assert str(contents / "Resources" / "python") in python_paths
    assert str(contents / "Resources" / "python" / "plugins") in python_paths
    assert str(contents / "Resources" / "share" / "qgis" / "python") in python_paths


def test_macos_scan_prefers_ltr_app(tmp_path):
    applications = tmp_path / "Applications"
    make_macos_bundle(applications, ltr=False)
    make_macos_bundle(applications, ltr=True)

    installation = detect_qgis(
        env={}, registry_lookup=lambda: [], search_bases=[applications]
    )
    assert installation is not None
    assert installation.root == (
        applications / "QGIS-LTR.app" / "Contents" / "MacOS"
    ).resolve()
    assert installation.is_ltr is True


def test_macos_build_env_uses_resources_and_never_osgeo4w(tmp_path):
    bundle = make_macos_bundle(tmp_path, ltr=True)
    contents = bundle / "Contents"
    resources = contents / "Resources"
    installation = installation_from_root(bundle)
    assert installation is not None

    env = installation.build_env({"PATH": "/usr/bin"}, platform="darwin")
    assert "OSGEO4W_ROOT" not in env
    assert not any(key.startswith("O4W_QT_") for key in env)
    assert env["QGIS_PREFIX_PATH"] == str(resources).replace("\\", "/")
    assert Path(env["GDAL_DATA"]) == (resources / "gdal").resolve()
    assert Path(env["PROJ_DATA"]) == (resources / "proj").resolve()
    assert Path(env["PROJ_LIB"]) == (resources / "proj").resolve()
    assert str((contents / "PlugIns").resolve()) in env["QT_PLUGIN_PATH"].split(
        os.pathsep
    )
    assert str((resources / "qtplugins").resolve()) in env["QT_PLUGIN_PATH"].split(
        os.pathsep
    )
    dyld = env["DYLD_LIBRARY_PATH"].split(os.pathsep)
    assert str((contents / "Frameworks").resolve()) in dyld
    assert str((contents / "MacOS" / "lib").resolve()) in dyld
    assert env["DYLD_FRAMEWORK_PATH"].split(os.pathsep)[0] == str(
        (contents / "Frameworks").resolve()
    )
    assert env["PATH"].split(os.pathsep)[0] == str(
        (contents / "MacOS" / "bin").resolve()
    )
    assert env["QT_QPA_PLATFORM"] == "offscreen"


def test_macos_falls_back_to_framework_python(tmp_path):
    bundle = make_macos_bundle(tmp_path, ltr=True)
    contents = bundle / "Contents"
    (contents / "MacOS" / "bin" / "python3").unlink()

    installation = installation_from_root(bundle)
    assert installation is not None
    framework_python = (
        contents
        / "Frameworks"
        / "Python.framework"
        / "Versions"
        / "Current"
        / "bin"
        / "python3"
    )
    assert installation.python_executable == framework_python.resolve()


def test_macos_versioned_python_is_discovered(tmp_path):
    bundle = make_macos_bundle(tmp_path, ltr=True)
    contents = bundle / "Contents"
    (contents / "MacOS" / "bin" / "python3").unlink()
    (
        contents
        / "Frameworks"
        / "Python.framework"
        / "Versions"
        / "Current"
        / "bin"
        / "python3"
    ).unlink()
    (contents / "MacOS" / "bin" / "python3.12").write_bytes(b"")

    installation = installation_from_root(bundle)
    assert installation is not None
    assert (
        installation.python_executable
        == (contents / "MacOS" / "bin" / "python3.12").resolve()
    )


# --- Linux / conda / PATH discovery ----------------------------------------
def test_linux_prefix_discovery(tmp_path):
    prefix = make_linux_prefix(tmp_path)
    resolved = prefix.resolve()
    installation = installation_from_root(prefix)
    assert installation is not None
    assert installation.root == resolved
    assert installation.prefix == resolved
    assert installation.is_ltr is False
    assert installation.python_executable == (resolved / "bin" / "python3")
    assert installation.qgis_process_wrapper == (resolved / "bin" / "qgis_process")

    python_paths = [str(path) for path in installation.python_paths]
    assert str(resolved / "share" / "qgis" / "python") in python_paths
    assert str(resolved / "share" / "qgis" / "python" / "plugins") in python_paths
    assert str(resolved / "lib" / "python3" / "dist-packages") in python_paths


def test_linux_bin_entry_point_normalises_to_prefix(tmp_path):
    prefix = make_linux_prefix(tmp_path)
    installation = installation_from_root(prefix / "bin")
    assert installation is not None
    assert installation.root == prefix.resolve()


def test_linux_build_env_has_qt_plugins_ld_path_and_no_osgeo4w(tmp_path):
    prefix = make_linux_prefix(tmp_path)
    installation = installation_from_root(prefix)
    assert installation is not None

    env = installation.build_env({"PATH": "/bin"}, platform="linux")
    assert "OSGEO4W_ROOT" not in env
    assert not any(key.startswith("O4W_QT_") for key in env)
    assert env["QGIS_PREFIX_PATH"] == str(prefix.resolve()).replace("\\", "/")
    qt_plugins = env["QT_PLUGIN_PATH"].split(os.pathsep)
    assert str((prefix / "lib" / "qt5" / "plugins").resolve()) in qt_plugins
    assert str((prefix / "lib" / "qt6" / "plugins").resolve()) in qt_plugins
    assert str((prefix / "lib").resolve()) in env["LD_LIBRARY_PATH"].split(os.pathsep)
    assert Path(env["GDAL_DATA"]) == (prefix / "share" / "gdal").resolve()
    assert Path(env["PROJ_DATA"]) == (prefix / "share" / "proj").resolve()
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert env["PYTHONUNBUFFERED"] == "1"


def test_linux_default_search_bases_include_conda_first(tmp_path):
    conda = tmp_path / "miniconda3"
    bases = _default_search_bases("linux", {"CONDA_PREFIX": str(conda)})
    assert Path(conda) in bases
    assert Path("/usr") in bases
    assert Path("/usr/local") in bases
    assert Path("/opt/qgis") in bases


def test_darwin_default_search_bases():
    bases = _default_search_bases("darwin", {})
    assert Path.home() / "Applications" in bases
    assert Path("/Applications") in bases
    assert Path("/opt/homebrew") in bases
    assert Path("/usr/local") in bases


def test_conda_prefix_is_used_for_detection(tmp_path):
    conda = make_linux_prefix(tmp_path / "miniconda3", name="")
    installation = detect_qgis(
        env={"CONDA_PREFIX": str(conda)},
        registry_lookup=lambda: [],
        platform="linux",
        path_lookup=False,
    )
    assert installation is not None
    assert installation.source == "conda"
    assert installation.root == conda.resolve()


def test_path_lookup_finds_qgis_process(tmp_path, monkeypatch):
    prefix = make_linux_prefix(tmp_path)
    binary = prefix / "bin" / "qgis_process"

    def fake_which(name: str):
        return str(binary) if name == "qgis_process" else None

    monkeypatch.setattr(qgis_env.shutil, "which", fake_which)
    installation = detect_qgis(
        env={},
        registry_lookup=lambda: [],
        search_bases=[tmp_path / "empty"],
        platform="linux",
        path_lookup=True,
    )
    assert installation is not None
    assert installation.source == "path"
    assert installation.root == prefix.resolve()


def test_explicit_search_bases_never_consult_host_path_or_conda(tmp_path, monkeypatch):
    conda = make_linux_prefix(tmp_path / "conda")
    empty = tmp_path / "empty"
    empty.mkdir()

    def fail_which(name: str):  # pragma: no cover - must not be called
        raise AssertionError(f"PATH lookup leaked into isolated discovery: {name}")

    monkeypatch.setattr(qgis_env.shutil, "which", fail_which)
    assert (
        detect_qgis(
            env={"CONDA_PREFIX": str(conda)},
            registry_lookup=lambda: [],
            search_bases=[empty],
        )
        is None
    )


def test_scan_prefers_higher_version(tmp_path):
    older = make_tree(tmp_path, name="QGIS 3.40")
    newer = make_tree(tmp_path, name="QGIS 3.44")
    assert older.is_dir() and newer.is_dir()

    installation = detect_qgis(
        env={},
        registry_lookup=lambda: [],
        platform="linux",
        search_bases=[tmp_path],
    )
    assert installation is not None
    assert installation.root == newer.resolve()


def test_python_paths_keep_case_distinct_entries_on_case_sensitive_fs(monkeypatch):
    if os.path.normcase("A") == "a":
        pytest.skip("case-insensitive filesystem")

    installation = QGISInstallation(root=Path("/srv/QGIS"), prefix=Path("/srv/qgis"))
    monkeypatch.setattr(Path, "exists", lambda self: True)
    texts = [str(path) for path in installation.python_paths]
    assert any(text.endswith("qgis/share/qgis/python") for text in texts)
    assert any(text.endswith("QGIS/share/qgis/python") for text in texts)
    keys = [os.path.normcase(text) for text in texts]
    assert len(keys) == len(set(keys))
