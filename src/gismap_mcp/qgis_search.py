"""Filesystem and registry candidates for QGIS installations."""
from __future__ import annotations

import os
import re
import string
import sys
from pathlib import Path
from typing import Callable, Iterable, Mapping
def _default_search_bases(
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Path]:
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
    if platform.startswith("darwin"):
        return [
            Path.home() / "Applications",
            Path("/Applications"),
            Path("/opt/homebrew"),
            Path("/opt"),
            Path("/usr/local"),
        ]
    bases: list[Path] = []
    conda_prefix = (env or {}).get("CONDA_PREFIX")
    if conda_prefix:
        bases.append(Path(conda_prefix))
    bases.extend(
        [
            Path("/usr"),
            Path("/usr/local"),
            Path("/opt"),
            Path("/opt/qgis"),
            Path.home() / ".local",
        ]
    )
    return bases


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

        # Filesystem glob order is not stable across platforms; prefer LTR
        # builds first and newer versions before older ones.
        for candidate in sorted(candidates, key=_scan_candidate_sort_key):
            try:
                key = _path_key(candidate.resolve())
            except (OSError, RuntimeError):
                key = _path_key(candidate)
            if key in seen:
                continue
            seen.add(key)
            try:
                if candidate.is_dir():
                    yield candidate
            except OSError:
                continue


def _scan_candidate_sort_key(path: Path) -> tuple[int, tuple[int, ...], str]:
    lowered = path.name.lower()
    ltr_rank = 0 if "-ltr" in lowered else 1
    version = tuple(-number for number in _version_key(lowered))
    return (ltr_rank, version, lowered)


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
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App "
            r"Paths\qgis_process-qgis-ltr.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App "
            r"Paths\qgis_process-qgis.exe",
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


def _path_key(value: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(value)))


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if not value:
            continue
        key = _path_key(value)
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _dedupe_paths(values: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for value in values:
        key = _path_key(value)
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
