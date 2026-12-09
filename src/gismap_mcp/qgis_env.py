"""Discovery helpers for locating a local QGIS installation and building its runtime.

The MCP server must never import PyQGIS itself.  This module only inspects the
filesystem/registry and produces the command line and environment needed to run
a separate worker inside QGIS' own Python runtime.
"""

from __future__ import annotations

import os
import re
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

ENV_VAR = "GISMAP_QGIS_ROOT"

_WINDOWS_PYTHON_NAMES = ("python3.exe", "python.exe")
_WINDOWS_LTR_WRAPPER = "python-qgis-ltr.bat"
_WINDOWS_WRAPPER = "python-qgis.bat"
_WINDOWS_LTR_PROCESS = "qgis_process-qgis-ltr.bat"
_WINDOWS_PROCESS = "qgis_process-qgis.bat"


class QGISEnvironmentError(RuntimeError):
    """Raised when a usable QGIS runtime cannot be located or launched."""


@dataclass(frozen=True)
class QGISInstallation:
    """A discovered QGIS installation.

    ``root`` is the OSGeo4W/QGIS installation root (for example
    ``D:\\Program Files\\QGIS``) and ``prefix`` is the QGIS application prefix
    (normally ``<root>/apps/qgis-ltr``).
    """

    root: Path
    prefix: Path
    python_executable: Path | None = None
    python_home: Path | None = None
    python_wrapper: Path | None = None
    qgis_process_wrapper: Path | None = None
    source: str = "scan"
    is_ltr: bool = False
    metadata: Mapping[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        flavour = "QGIS LTR" if self.is_ltr else "QGIS"
        return f"{flavour} at {self.root}"

    @property
    def python_paths(self) -> list[Path]:
        """Python import paths required by PyQGIS/Processing.

        Windows bundles use <prefix>/python; Linux packages use
        /usr/share/qgis/python; macOS bundles may expose either layout.
        """

        candidates = [
            self.prefix / "python",
            self.prefix / "python" / "plugins",
            self.prefix / "share" / "qgis" / "python",
            self.prefix / "share" / "qgis" / "python" / "plugins",
            self.root / "share" / "qgis" / "python",
            self.root / "share" / "qgis" / "python" / "plugins",
        ]
        result: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            if candidate.exists():
                result.append(candidate)
        return result

    def build_env(
        self,
        base: Mapping[str, str] | None = None,
        *,
        extra_pythonpath: Sequence[Path | str] = (),
    ) -> dict[str, str]:
        """Return a clean environment for a QGIS Python subprocess.

        The QGIS ``.bat`` wrappers mutate a lot of environment variables.  We
        deliberately construct the same environment ourselves and launch the
        native Python executable, which avoids ``cmd.exe`` quoting and banner
        output on stdout.
        """

        env = dict(os.environ if base is None else base)

        root = self.root
        prefix = self.prefix
        path_parts: list[str] = [str(root / "bin")]
        if prefix != root:
            path_parts.append(str(prefix / "bin"))
        for candidate in (
            root / "apps" / "Qt5" / "bin",
            root / "apps" / "gdal" / "bin",
            self.python_home / "Scripts" if self.python_home else None,
            root / "bin",
        ):
            if candidate is not None:
                path_parts.append(str(candidate))
        existing_path = env.get("PATH", "")
        if existing_path:
            path_parts.append(existing_path)
        # Linux/macOS packages may place the Python launcher under the QGIS
        # prefix rather than <root>/bin; include both without disturbing the
        # Windows-specific DLL-first ordering above.
        prefix_bin = prefix / "bin"
        if prefix_bin.exists():
            path_parts.insert(1, str(prefix_bin))
        env["PATH"] = os.pathsep.join(_dedupe(path_parts))

        env["OSGEO4W_ROOT"] = str(root)
        env["QGIS_PREFIX_PATH"] = str(prefix).replace("\\", "/")
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        if self.python_executable is not None:
            env["PYTHONEXECUTABLE"] = str(self.python_executable)
        env["GDAL_FILENAME_IS_UTF8"] = "YES"
        env["VSI_CACHE"] = "TRUE"
        env["VSI_CACHE_SIZE"] = "1000000"

        if self.python_home is not None:
            env["PYTHONHOME"] = str(self.python_home)

        python_path = [str(p) for p in self.python_paths]
        python_path.extend(str(Path(p).resolve()) for p in extra_pythonpath)
        env["PYTHONPATH"] = os.pathsep.join(_dedupe(python_path))

        gdal_data = _first_existing(
            root / "apps" / "gdal" / "share" / "gdal",
            root / "share" / "gdal",
            prefix / "share" / "gdal",
            Path("/usr/share/gdal"),
        )
        if gdal_data is not None:
            env["GDAL_DATA"] = str(gdal_data)

        gdal_driver_path = _first_existing(
            root / "apps" / "gdal" / "lib" / "gdalplugins",
            prefix / "lib" / "gdalplugins",
        )
        if gdal_driver_path is not None:
            env["GDAL_DRIVER_PATH"] = str(gdal_driver_path)

        proj_data = _first_existing(
            root / "share" / "proj",
            prefix / "share" / "proj",
            root / "apps" / "proj" / "share" / "proj",
            Path("/usr/share/proj"),
        )
        if proj_data is not None:
            env["PROJ_DATA"] = str(proj_data)
            env["PROJ_LIB"] = str(proj_data)

        qt_plugins = [p for p in (prefix / "qtplugins", root / "apps" / "Qt5" / "plugins") if p.exists()]
        if qt_plugins:
            env["QT_PLUGIN_PATH"] = os.pathsep.join(str(p) for p in qt_plugins)

        apps = root / "apps"
        for var, rel in (
            ("O4W_QT_PREFIX", "Qt5"),
            ("O4W_QT_BINARIES", "Qt5/bin"),
            ("O4W_QT_PLUGINS", "Qt5/plugins"),
            ("O4W_QT_LIBRARIES", "Qt5/lib"),
            ("O4W_QT_TRANSLATIONS", "Qt5/translations"),
        ):
            candidate = apps / rel
            if candidate.exists():
                env[var] = str(candidate).replace("\\", "/")

        return env

    def build_python_command(
        self,
        script: str | Path,
        args: Sequence[str] = (),
        *,
        unbuffered: bool = True,
    ) -> list[str]:
        """Build a subprocess argv for running *script* under QGIS Python."""

        script_text = str(Path(script).resolve())
        if self.python_executable is not None:
            command = [str(self.python_executable)]
        elif self.python_wrapper is not None:
            command = [str(self.python_wrapper)]
        else:
            raise QGISEnvironmentError(
                f"No QGIS Python executable or wrapper was found under {self.root}"
            )
        if unbuffered:
            command.append("-u")
        command.append(script_text)
        command.extend(str(a) for a in args)
        return command


def detect_qgis(
    *,
    env: Mapping[str, str] | None = None,
    registry_lookup: Callable[[], Iterable[Path | str]] | None = None,
    search_bases: Iterable[Path | str] | None = None,
    platform: str | None = None,
) -> QGISInstallation | None:
    """Locate a QGIS installation.

    Discovery order on Windows is deliberately fixed:

    1. ``GISMAP_QGIS_ROOT``
    2. Windows Registry
    3. fixed-drive scan (``C:`` through ``Z:``)
    """

    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform

    env_value = env.get(ENV_VAR)
    if env_value:
        installation = installation_from_root(Path(env_value), source="environment")
        if installation is not None:
            return installation

    registry_lookup = registry_lookup or _registry_candidates
    for candidate in _safe_iterable(registry_lookup()):
        installation = installation_from_root(candidate, source="registry")
        if installation is not None:
            return installation

    bases = list(search_bases) if search_bases is not None else _default_search_bases(platform)
    for candidate in _scan_search_bases(bases):
        installation = installation_from_root(candidate, source="scan")
        if installation is not None:
            return installation

    return None


def find_qgis(**kwargs) -> QGISInstallation:
    """Like :func:`detect_qgis`, but raise a helpful error when not found."""

    installation = detect_qgis(**kwargs)
    if installation is None:
        raise QGISEnvironmentError(
            "QGIS was not found. Install QGIS Desktop/OSGeo4W, or set "
            f"{ENV_VAR} to the QGIS installation root."
        )
    return installation


def installation_from_root(
    candidate: Path | str,
    *,
    source: str = "scan",
) -> QGISInstallation | None:
    """Normalise a path into a :class:`QGISInstallation` if it looks usable."""

    try:
        path = Path(candidate).expanduser()
        if not path.exists():
            return None
        path = path.resolve()
    except (OSError, RuntimeError):
        return None

    if path.is_file():
        path = path.parent

    # macOS bundles: treat Contents/MacOS as the runtime root.
    if path.name in {"Contents", "MacOS"} and path.parent.name.endswith(".app"):
        bundle = path.parent
        path = bundle / "Contents" / "MacOS"
    elif path.suffix.lower() == ".app":
        candidate = path / "Contents" / "MacOS"
        path = candidate if candidate.exists() else path

    # GISMAP_QGIS_ROOT normally points at the install root, but accepting an
    # apps/qgis-ltr, apps/qgis-ltr/bin or <root>/bin directory is friendlier
    # for manual configuration and registry DisplayIcon values.
    if path.name in {"qgis-ltr", "qgis"} and path.parent.name == "apps":
        path = path.parent.parent
    elif (
        path.name == "bin"
        and path.parent.name in {"qgis-ltr", "qgis"}
        and path.parent.parent.name == "apps"
    ):
        path = path.parent.parent.parent
    elif path.name == "bin" and path.parent.name in {"QGIS", "OSGeo4W64", "OSGeo4W"}:
        path = path.parent
    elif path.name == "apps":
        path = path.parent

    prefix = _select_prefix(path)
    if prefix is None:
        return None

    wrappers = _select_wrappers(path)
    python_home = _select_python_home(path)
    python_executable = _select_python_executable(path)

    if python_executable is None and wrappers["python"] is None:
        return None

    is_ltr = prefix.name.endswith("-ltr") or wrappers["python"] is not None and wrappers["python"].name.endswith("-ltr.bat")

    return QGISInstallation(
        root=path,
        prefix=prefix,
        python_executable=python_executable,
        python_home=python_home,
        python_wrapper=wrappers["python"],
        qgis_process_wrapper=wrappers["qgis_process"],
        source=source,
        is_ltr=is_ltr,
    )


def _select_prefix(root: Path) -> Path | None:
    candidates = [root / "apps" / "qgis-ltr", root / "apps" / "qgis"]

    # macOS .app bundle and Linux package layouts use the root/prefix itself.
    if (root / "share" / "qgis").exists() or (root / "python" / "qgis").exists():
        candidates.append(root)

    for candidate in candidates:
        if candidate.is_dir() and (
            (candidate / "python" / "qgis").exists()
            or (candidate / "bin").exists()
            or (candidate / "qtplugins").exists()
        ):
            return candidate
    return None


def _select_wrappers(root: Path) -> dict[str, Path | None]:
    bin_dir = root / "bin"
    return {
        "python": _first_existing(
            bin_dir / _WINDOWS_LTR_WRAPPER,
            bin_dir / _WINDOWS_WRAPPER,
        ),
        "qgis_process": _first_existing(
            bin_dir / _WINDOWS_LTR_PROCESS,
            bin_dir / _WINDOWS_PROCESS,
        ),
    }


def _select_python_home(root: Path) -> Path | None:
    apps = root / "apps"
    candidates: list[Path] = []
    if apps.is_dir():
        candidates.extend(p for p in apps.iterdir() if p.is_dir() and p.name.lower().startswith("python"))
    candidates.sort(key=lambda p: _version_key(p.name), reverse=True)
    for candidate in candidates:
        if (candidate / "python.exe").exists() or (candidate / "python").exists():
            return candidate
    return None


def _select_python_executable(root: Path) -> Path | None:
    # root/bin/python3.exe is the OSGeo4W launcher and is preferred over the
    # apps/PythonX/python.exe copy: it finds the matching pythonXY.dll from
    # root/bin without relying on a shell.  On Linux/macOS the launcher may be
    # under <prefix>/bin or simply /usr/bin/python3.
    direct = _first_existing(
        root / "bin" / "python3.exe",
        root / "bin" / "python.exe",
        root / "bin" / "python3",
        root / "bin" / "python",
        root / "apps" / "qgis-ltr" / "bin" / "python3",
        root / "apps" / "qgis" / "bin" / "python3",
    )
    if direct is not None:
        return direct
    if root == Path("/usr") or root == Path("/usr/local"):
        return _first_existing(Path("/usr/bin/python3"), Path("/usr/local/bin/python3"))

    apps = root / "apps"
    if not apps.is_dir():
        return None
    python_dirs = [p for p in apps.iterdir() if p.is_dir() and p.name.lower().startswith("python")]
    python_dirs.sort(key=lambda p: _version_key(p.name), reverse=True)
    for directory in python_dirs:
        for name in ("python.exe", "python3.exe", "python3", "python"):
            candidate = directory / name
            if candidate.exists():
                return candidate
    return None


def _default_search_bases(platform: str | None = None) -> list[Path]:
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        bases: list[Path] = []
        for letter in string.ascii_uppercase[2:]:  # C: through Z:
            drive = Path(f"{letter}:\\")
            if not _is_windows_fixed_drive(drive):
                continue
            bases.append(drive)
            bases.append(drive / "Program Files")
            bases.append(drive / "Program Files (x86)")
        return bases
    if platform == "darwin":
        return [Path("/Applications"), Path("/opt"), Path("/usr/local")]
    return [Path("/usr"), Path("/usr/local"), Path("/opt"), Path("/opt/qgis")]


def _is_windows_fixed_drive(drive: Path) -> bool:
    """Return True only for fixed local drives (DRIVE_FIXED=3).

    Scanning disconnected network/removable drives on every MCP startup can
    block for many seconds.  Fall back to a normal existence check outside
    Windows or if the Win32 call fails.
    """

    try:
        import ctypes

        drive_type = ctypes.windll.kernel32.GetDriveTypeW(str(drive))
        return drive_type == 3
    except Exception:
        try:
            return drive.exists()
        except OSError:
            return False


def _scan_search_bases(bases: Iterable[Path | str]) -> Iterable[Path]:
    seen: set[str] = set()
    for base in bases:
        base_path = Path(base)
        try:
            if not base_path.exists():
                continue
        except OSError:
            continue

        candidates: list[Path] = []
        name = base_path.name.lower()
        if name in {"program files", "program files (x86)", "programs"}:
            try:
                candidates.extend(base_path.glob("*QGIS*"))
            except OSError:
                pass
        elif base_path.parent == base_path:  # drive root
            for child_name in ("OSGeo4W64", "OSGeo4W"):
                candidates.append(base_path / child_name)
            try:
                candidates.extend(base_path.glob("QGIS*"))
            except OSError:
                pass
        else:
            candidates.append(base_path)
            for child_name in ("OSGeo4W64", "OSGeo4W"):
                candidates.append(base_path / child_name)
            try:
                candidates.extend(base_path.glob("*QGIS*"))
            except OSError:
                pass

        for candidate in candidates:
            try:
                key = str(candidate.resolve()).lower()
            except (OSError, RuntimeError):
                key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_dir():
                yield candidate


def _registry_candidates() -> list[Path]:
    """Read candidate install roots from the Windows Registry.

    QGIS MSI installs do not always populate ``InstallLocation``.  When it is
    empty we still inspect ``InstallLocation``, ``DisplayIcon`` and App Paths
    values, and OSGeo4W's ``InstallDir`` values.
    """

    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:  # pragma: no cover - only possible on non-Windows
        return []

    candidates: list[Path] = []

    def add(value: object) -> None:
        if not isinstance(value, str) or not value.strip():
            return
        text = value.strip().strip('"')
        text = re.sub(r",\s*-?\d+$", "", text)
        if "%" in text:
            text = os.path.expandvars(text)
        raw = Path(text)
        if raw.is_file():
            raw = raw.parent
        candidates.append(raw)

    def read_tree(root, key_path: str) -> None:
        try:
            with winreg.OpenKey(root, key_path) as key:
                # App Paths stores the executable in the unnamed default value.
                default_value = _registry_value(key, "")
                if default_value:
                    add(default_value)
                _walk_registry_values(key, add)
        except OSError:
            return

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key_path in (
            r"SOFTWARE\QGIS",
            r"SOFTWARE\WOW6432Node\QGIS",
            r"SOFTWARE\OSGeo\OSGeo4W",
            r"SOFTWARE\WOW6432Node\OSGeo\OSGeo4W",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\qgis-ltr-bin.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\qgis-bin.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\qgis_process-qgis-ltr.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\qgis_process-qgis.exe",
        ):
            read_tree(root, key_path)

        for uninstall_path in (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ):
            try:
                with winreg.OpenKey(root, uninstall_path) as uninstall:
                    index = 0
                    while True:
                        try:
                            subkey_name = winreg.EnumKey(uninstall, index)
                        except OSError:
                            break
                        index += 1
                        try:
                            with winreg.OpenKey(uninstall, subkey_name) as subkey:
                                display_name = _registry_value(subkey, "DisplayName")
                                if not isinstance(display_name, str) or not re.search(
                                    r"QGIS|OSGeo4W", display_name, re.IGNORECASE
                                ):
                                    continue
                                for value_name in (
                                    "InstallLocation",
                                    "DisplayIcon",
                                    "InstallSource",
                                ):
                                    value = _registry_value(subkey, value_name)
                                    # InstallSource is the setup media directory,
                                    # not an installed QGIS root. It is only a
                                    # last-resort hint.
                                    if value_name == "InstallSource":
                                        continue
                                    add(value)
                        except OSError:
                            continue
            except OSError:
                continue

    return _dedupe_paths(candidates)


def _walk_registry_values(key, add: Callable[[object], None]) -> None:
    try:
        value_count = __import__("winreg").QueryInfoKey(key)[1]
    except OSError:
        return
    for index in range(value_count):
        try:
            name, value, _ = __import__("winreg").EnumValue(key, index)
        except OSError:
            continue
        if re.search(r"install|root|prefix|path|dir", str(name), re.IGNORECASE):
            add(value)


def _registry_value(key, name: str) -> object | None:
    try:
        return __import__("winreg").QueryValueEx(key, name)[0]
    except OSError:
        return None


def _version_key(name: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", name)
    return tuple(int(n) for n in numbers) if numbers else (0,)


def _first_existing(*paths: Path | None) -> Path | None:
    for path in paths:
        if path is not None:
            try:
                if path.exists():
                    return path
            except OSError:
                continue
    return None


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if not value:
            continue
        key = os.path.normcase(os.path.normpath(value))
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _dedupe_paths(values: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for value in values:
        key = os.path.normcase(str(value))
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _safe_iterable(values: Iterable[Path | str] | None) -> Iterable[Path | str]:
    try:
        return list(values or [])
    except TypeError:
        return []
