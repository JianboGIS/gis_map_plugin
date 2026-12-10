"""Discovery helpers for locating a local QGIS installation and building its runtime.

The MCP server must never import PyQGIS itself.  This module only inspects the
filesystem/registry and produces the command line and environment needed to run
a separate worker inside QGIS' own Python runtime.

The helpers understand the three desktop layouts:

* Windows OSGeo4W / MSI (``<root>/apps/qgis[-ltr]`` plus ``.bat`` wrappers),
* Linux distribution/conda packages (``<prefix>/share/qgis`` and
  ``<prefix>/bin/qgis_process``),
* the official macOS ``QGIS[-LTR].app`` bundle, where binaries live under
  ``Contents/MacOS`` and resources/Python/QGIS data under ``Contents/Resources``.
"""

from __future__ import annotations

import os
import re
import shutil
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

ENV_VAR = "GISMAP_QGIS_ROOT"

_WINDOWS_LTR_WRAPPER = "python-qgis-ltr.bat"
_WINDOWS_WRAPPER = "python-qgis.bat"
_WINDOWS_LTR_PROCESS = "qgis_process-qgis-ltr.bat"
_WINDOWS_PROCESS = "qgis_process-qgis.bat"

_UNIX_PROCESS_NAMES = ("qgis_process",)
_MACOS_FRAMEWORK_PYTHON = (
    Path("Frameworks") / "Python.framework" / "Versions" / "Current" / "bin" / "python3"
)
_PATH_LOOKUP_BINARIES = ("qgis_process", "qgis")


class QGISEnvironmentError(RuntimeError):
    """Raised when a usable QGIS runtime cannot be located or launched."""


@dataclass(frozen=True)
class QGISInstallation:
    """A discovered QGIS installation.

    ``root`` is the installation root: on Windows it is the OSGeo4W/QGIS root
    (for example ``D:\\Program Files\\QGIS``), on Linux/conda the installation
    prefix, and on macOS the ``QGIS.app/Contents/MacOS`` runtime directory.
    ``prefix`` is the QGIS application prefix: ``<root>/apps/qgis-ltr`` on
    Windows, the install prefix on Linux, and ``Contents/Resources`` for macOS
    bundles.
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
    def bundle_path(self) -> Path | None:
        """Return the enclosing ``*.app`` bundle on macOS, if any."""

        return _enclosing_bundle(self.root)

    @property
    def contents_dir(self) -> Path | None:
        """Return the macOS ``Contents`` directory for this runtime, if any."""

        return _bundle_contents(self.root)

    @property
    def python_paths(self) -> list[Path]:
        """Python import paths required by PyQGIS/Processing.

        Windows bundles use ``<prefix>/python``, Linux packages use
        ``<prefix>/share/qgis/python`` (plus dist-packages) and macOS bundles
        keep Python/QGIS resources under ``Contents/Resources``.  Paths are
        de-duplicated with :func:`os.path.normcase`, not ``str.lower()``, so
        genuinely distinct paths on case-sensitive filesystems are kept.
        """

        candidates: list[Path] = [
            self.prefix / "python",
            self.prefix / "python" / "plugins",
        ]

        contents = self.contents_dir
        if contents is not None:
            resources = contents / "Resources"
            candidates.extend(
                [
                    resources / "python",
                    resources / "python" / "plugins",
                    resources / "share" / "qgis" / "python",
                    resources / "share" / "qgis" / "python" / "plugins",
                ]
            )

        candidates.extend(
            [
                self.prefix / "share" / "qgis" / "python",
                self.prefix / "share" / "qgis" / "python" / "plugins",
                self.prefix / "lib" / "python3" / "dist-packages",
                self.root / "share" / "qgis" / "python",
                self.root / "share" / "qgis" / "python" / "plugins",
            ]
        )

        result: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = _path_key(candidate)
            if key in seen:
                continue
            seen.add(key)
            try:
                if candidate.exists():
                    result.append(candidate)
            except OSError:
                continue
        return result

    def build_env(
        self,
        base: Mapping[str, str] | None = None,
        *,
        extra_pythonpath: Sequence[Path | str] = (),
        platform: str | None = None,
    ) -> dict[str, str]:
        """Return a clean environment for a QGIS Python subprocess.

        The QGIS ``.bat`` wrappers mutate a lot of environment variables.  We
        deliberately construct the same environment ourselves and launch the
        native Python executable, which avoids ``cmd.exe`` quoting and banner
        output on stdout.

        ``platform`` defaults to :data:`sys.platform` and exists so tests can
        build macOS/Linux environments on any host.  OSGeo4W-specific variables
        are only emitted for Windows (or an actual OSGeo4W layout), never for a
        POSIX QGIS install.
        """

        platform = sys.platform if platform is None else platform
        is_windows = platform.startswith("win")
        is_darwin = platform.startswith("darwin")
        is_linux = platform.startswith("linux")

        env = dict(os.environ if base is None else base)
        if is_windows:
            # Windows Python <=3.10 fails _Py_HashRandomization_Init without
            # SYSTEMROOT when a caller supplies a stripped-down base env.
            present_upper = {key.upper() for key in env}
            for sys_var in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"):
                if sys_var not in present_upper:
                    host_val = os.environ.get(sys_var)
                    if host_val:
                        env[sys_var] = host_val

        root = self.root
        prefix = self.prefix
        contents = self.contents_dir
        windows_layout = _is_windows_layout(root)

        path_parts: list[str] = []
        if is_windows:
            # DLLs must be resolved before anything else on Windows.
            path_parts.append(str(root / "bin"))
            if prefix != root:
                path_parts.append(str(prefix / "bin"))
            for candidate in (
                root / "apps" / "Qt5" / "bin",
                root / "apps" / "Qt6" / "bin",
                root / "apps" / "gdal" / "bin",
            ):
                if _is_dir(candidate):
                    path_parts.append(str(candidate))
            if self.python_home is not None:
                scripts = self.python_home / "Scripts"
                if _is_dir(scripts):
                    path_parts.append(str(scripts))
        else:
            for candidate in (
                root / "bin",
                prefix / "bin",
                *((contents / "MacOS" / "bin",) if contents is not None and is_darwin else ()),
            ):
                if _is_dir(candidate):
                    path_parts.append(str(candidate))
        existing_path = env.get("PATH", "")
        if existing_path:
            path_parts.append(existing_path)
        env["PATH"] = os.pathsep.join(_dedupe(path_parts))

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

        if is_windows or windows_layout:
            env["OSGEO4W_ROOT"] = str(root)
            apps = root / "apps"
            # Prefer the Qt build QGIS actually links (Qt5 on classic OSGeo4W,
            # Qt6 on newer builds); never let a stray Qt6 tree clobber Qt5.
            qt_rel = "Qt5" if _is_dir(apps / "Qt5") else "Qt6"
            for var, rel in (
                ("O4W_QT_PREFIX", qt_rel),
                ("O4W_QT_BINARIES", f"{qt_rel}/bin"),
                ("O4W_QT_PLUGINS", f"{qt_rel}/plugins"),
                ("O4W_QT_LIBRARIES", f"{qt_rel}/lib"),
                ("O4W_QT_TRANSLATIONS", f"{qt_rel}/translations"),
            ):
                candidate = apps / rel
                if _is_dir(candidate):
                    env[var] = str(candidate).replace("\\", "/")

        gdal_candidates: list[Path] = [
            root / "apps" / "gdal" / "share" / "gdal",
            root / "share" / "gdal",
            prefix / "share" / "gdal",
        ]
        proj_candidates: list[Path] = [
            root / "share" / "proj",
            prefix / "share" / "proj",
            root / "apps" / "proj" / "share" / "proj",
        ]
        if is_darwin and contents is not None:
            gdal_candidates = [
                contents / "Resources" / "gdal",
                prefix / "gdal",
                *gdal_candidates,
            ]
            proj_candidates = [
                contents / "Resources" / "proj",
                prefix / "proj",
                *proj_candidates,
            ]
        if is_linux:
            gdal_candidates.append(Path("/usr/share/gdal"))
            proj_candidates.append(Path("/usr/share/proj"))

        gdal_data = _first_dir(*gdal_candidates)
        if gdal_data is not None:
            env["GDAL_DATA"] = str(gdal_data)

        gdal_driver_path = _first_dir(
            root / "apps" / "gdal" / "lib" / "gdalplugins",
            prefix / "lib" / "gdalplugins",
        )
        if gdal_driver_path is not None:
            env["GDAL_DRIVER_PATH"] = str(gdal_driver_path)

        proj_data = _first_dir(*proj_candidates)
        if proj_data is not None:
            env["PROJ_DATA"] = str(proj_data)
            env["PROJ_LIB"] = str(proj_data)

        qt_plugins = [
            p
            for p in _qt_plugin_candidates(
                is_windows=is_windows,
                is_darwin=is_darwin,
                root=root,
                prefix=prefix,
                contents=contents,
            )
            if _is_dir(p)
        ]
        if qt_plugins:
            env["QT_PLUGIN_PATH"] = os.pathsep.join(_dedupe([str(p) for p in qt_plugins]))

        if is_darwin and contents is not None:
            framework_dirs = [
                p
                for p in (contents / "Frameworks", contents / "MacOS" / "lib", root / "lib")
                if _is_dir(p)
            ]
            if framework_dirs:
                joined = os.pathsep.join(_dedupe([str(p) for p in framework_dirs]))
                env["DYLD_LIBRARY_PATH"] = _prepend_env(env.get("DYLD_LIBRARY_PATH"), joined)
                env["DYLD_FRAMEWORK_PATH"] = _prepend_env(
                    env.get("DYLD_FRAMEWORK_PATH"), joined
                )

        if is_linux and prefix not in {Path("/usr"), Path("/usr/local")}:
            lib_dir = prefix / "lib"
            if _is_dir(lib_dir):
                env["LD_LIBRARY_PATH"] = _prepend_env(
                    env.get("LD_LIBRARY_PATH"), str(lib_dir)
                )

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
    path_lookup: bool | None = None,
) -> QGISInstallation | None:
    """Locate a QGIS installation.

    Discovery order:

    1. ``GISMAP_QGIS_ROOT``
    2. Windows Registry
    3. ``CONDA_PREFIX`` (only during full autodiscovery)
    4. ``qgis_process`` / ``qgis`` on ``PATH`` (optional)
    5. search-base scan (fixed drives on Windows, standard prefixes elsewhere)

    Tests pass explicit ``search_bases`` to stay isolated: in that mode host
    ``PATH`` and ``os.environ["CONDA_PREFIX"]`` are never consulted unless the
    caller opts in with ``path_lookup=True``.
    """

    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    explicit_bases = search_bases is not None
    use_path_lookup = path_lookup if path_lookup is not None else not explicit_bases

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

    if not explicit_bases:
        conda_prefix = env.get("CONDA_PREFIX")
        if conda_prefix:
            installation = installation_from_root(Path(conda_prefix), source="conda")
            if installation is not None:
                return installation

    if use_path_lookup:
        for name in _PATH_LOOKUP_BINARIES:
            try:
                located = shutil.which(name)
            except OSError:
                located = None
            if not located:
                continue
            installation = _installation_from_binary(Path(located), source="path")
            if installation is not None:
                return installation

    bases = list(search_bases) if explicit_bases else _default_search_bases(platform, env)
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
    """Normalise a path into a :class:`QGISInstallation` if it looks usable.

    Paths inside a macOS ``QGIS.app``/``QGIS-LTR.app`` bundle are normalised to
    ``Contents/MacOS`` (the runtime root) so ``Contents``,
    ``Contents/MacOS``, ``Contents/MacOS/bin`` and ``Contents/Resources`` all
    resolve to the same installation.
    """

    try:
        path = Path(candidate).expanduser()
        if not path.exists():
            return None
        path = path.resolve()
    except (OSError, RuntimeError):
        return None

    if path.is_file():
        path = path.parent

    bundle = _enclosing_bundle(path)
    if bundle is not None:
        contents = bundle / "Contents"
        runtime = contents / "MacOS"
        if not runtime.exists() and contents.exists():
            runtime = contents
        path = runtime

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
    elif path.name == "bin" and (path.parent / "share" / "qgis").is_dir():
        # Linux/conda prefix/bin
        path = path.parent
    elif path.name == "apps":
        path = path.parent

    prefix = _select_prefix(path)
    if prefix is None:
        return None

    wrappers = _select_wrappers(path, prefix)
    python_home = _select_python_home(path)
    python_executable = _select_python_executable(path, prefix)

    if python_executable is None and wrappers["python"] is None:
        return None

    return QGISInstallation(
        root=path,
        prefix=prefix,
        python_executable=python_executable,
        python_home=python_home,
        python_wrapper=wrappers["python"],
        qgis_process_wrapper=wrappers["qgis_process"],
        source=source,
        is_ltr=_detect_ltr(path, prefix, wrappers),
    )


def _detect_ltr(root: Path, prefix: Path, wrappers: Mapping[str, Path | None]) -> bool:
    """Return True for QGIS-LTR installs (``QGIS-LTR.app``, apps/qgis-ltr, ...)."""

    for part in (root, prefix, *prefix.parents):
        name = part.name.lower()
        if name == "qgis-ltr" or name.endswith("-ltr.app"):
            return True
    python_wrapper = wrappers.get("python")
    if python_wrapper is not None and "-ltr" in python_wrapper.name.lower():
        return True
    return "-ltr" in f"{root.name} {prefix.name}".lower()


def _is_windows_layout(root: Path) -> bool:
    """Return True when *root* uses the OSGeo4W ``apps/qgis[-ltr]`` layout."""

    for name in ("qgis-ltr", "qgis"):
        try:
            if (root / "apps" / name).is_dir():
                return True
        except OSError:
            continue
    return False


def _enclosing_bundle(path: Path) -> Path | None:
    """Return the closest enclosing ``*.app`` directory, if any."""

    candidates = [path, *path.parents]
    for candidate in candidates:
        try:
            if candidate.suffix.lower() == ".app" and candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _bundle_contents(path: Path) -> Path | None:
    """Return the macOS ``Contents`` directory for *path*, if it is in a bundle."""

    bundle = _enclosing_bundle(path)
    if bundle is not None:
        return bundle / "Contents"
    try:
        if path.name.lower() == "contents" and path.is_dir():
            return path
    except OSError:
        return None
    return None


def _installation_from_binary(binary: Path, *, source: str) -> QGISInstallation | None:
    """Build an installation from a ``qgis_process``/``qgis`` executable path."""

    binary = Path(binary)
    bundle = _enclosing_bundle(binary)
    if bundle is not None:
        return installation_from_root(bundle, source=source)
    try:
        resolved = binary.resolve()
    except (OSError, RuntimeError):
        resolved = binary
    # <prefix>/bin/qgis_process -> <prefix>
    if resolved.parent.name in {"bin", "sbin"}:
        return installation_from_root(resolved.parent.parent, source=source)
    return installation_from_root(resolved.parent, source=source)


def _select_prefix(root: Path) -> Path | None:
    candidates: list[Path] = []

    contents = _bundle_contents(root)
    if contents is not None:
        resources = contents / "Resources"
        try:
            if (resources / "python" / "qgis").exists() or (
                resources / "share" / "qgis"
            ).exists():
                candidates.append(resources)
        except OSError:
            pass
        candidates.extend([contents / "MacOS", contents, resources])

    candidates.extend([root / "apps" / "qgis-ltr", root / "apps" / "qgis"])

    # Linux/conda packages use the prefix itself.
    try:
        if (
            (root / "share" / "qgis").exists()
            or (root / "python" / "qgis").exists()
            or (root / "lib" / "python3").is_dir()
        ):
            candidates.append(root)
    except OSError:
        pass

    seen: set[str] = set()
    for candidate in candidates:
        key = _path_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_dir() and _looks_like_qgis_prefix(candidate):
                return candidate
        except OSError:
            continue
    return None


def _looks_like_qgis_prefix(prefix: Path) -> bool:
    checks = (
        prefix / "python" / "qgis",
        prefix / "bin",
        prefix / "qtplugins",
        prefix / "share" / "qgis",
        prefix / "python3",
        prefix / "lib" / "python3",
    )
    for candidate in checks:
        try:
            if candidate.exists():
                return True
        except OSError:
            continue
    return False


def _select_wrappers(root: Path, prefix: Path | None = None) -> dict[str, Path | None]:
    prefix = root if prefix is None else prefix
    bin_dir = root / "bin"
    python_candidates: list[Path] = [
        bin_dir / _WINDOWS_LTR_WRAPPER,
        bin_dir / _WINDOWS_WRAPPER,
    ]
    process_candidates: list[Path] = [
        bin_dir / _WINDOWS_LTR_PROCESS,
        bin_dir / _WINDOWS_PROCESS,
    ]
    contents = _bundle_contents(root)
    for directory in (bin_dir, prefix / "bin"):
        process_candidates.extend(directory / name for name in _UNIX_PROCESS_NAMES)
    if contents is not None:
        process_candidates.extend(
            [
                contents / "MacOS" / "bin" / "qgis_process",
                contents / "MacOS" / "fcgi-bin" / "qgis_process",
            ]
        )
    return {
        "python": _first_existing(*python_candidates),
        "qgis_process": _first_existing(*process_candidates),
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


def _select_python_executable(root: Path, prefix: Path | None = None) -> Path | None:
    # root/bin/python3.exe is the OSGeo4W launcher and is preferred over the
    # apps/PythonX/python.exe copy: it finds the matching pythonXY.dll from
    # root/bin without relying on a shell.  On Linux/macOS the launcher may be
    # under <prefix>/bin, Contents/MacOS/bin or simply /usr/bin/python3.
    prefix = root if prefix is None else prefix
    candidates: list[Path] = [
        root / "bin" / "python3.exe",
        root / "bin" / "python.exe",
        root / "bin" / "python3",
        root / "bin" / "python",
        root / "apps" / "qgis-ltr" / "bin" / "python3",
        root / "apps" / "qgis" / "bin" / "python3",
    ]
    if prefix != root:
        candidates.extend(
            [
                prefix / "bin" / "python3",
                prefix / "bin" / "python",
                prefix / "python3",
            ]
        )
    contents = _bundle_contents(root)
    if contents is not None:
        macos_bin = contents / "MacOS" / "bin"
        candidates.extend(
            [
                macos_bin / "python3",
                contents / _MACOS_FRAMEWORK_PYTHON,
                contents / "Resources" / "python3",
            ]
        )
        if macos_bin.is_dir():
            versioned = [
                p for p in macos_bin.glob("python3.*") if p.is_file()
            ]
            versioned.sort(key=lambda p: _version_key(p.name), reverse=True)
            candidates.extend(versioned)
    if root in (Path("/usr"), Path("/usr/local")):
        candidates.extend([root / "bin" / "python3", Path("/usr/bin/python3"), Path("/usr/local/bin/python3")])

    direct = _first_existing(*candidates)
    if direct is not None:
        return direct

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


def _first_dir(*paths: Path | None) -> Path | None:
    for path in paths:
        if path is not None and _is_dir(path):
            return path
    return None


def _is_dir(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return path.is_dir()
    except OSError:
        return False


def _prepend_env(existing: str | None, value: str) -> str:
    parts = [value]
    if existing:
        parts.append(existing)
    return os.pathsep.join(_dedupe(parts))


def _qt_plugin_candidates(
    *,
    is_windows: bool,
    is_darwin: bool,
    root: Path,
    prefix: Path,
    contents: Path | None,
) -> list[Path]:
    """Return Qt plugin directories to probe, including Qt5 and Qt6 layouts."""

    if is_windows:
        return [
            prefix / "qtplugins",
            root / "apps" / "Qt5" / "plugins",
            root / "apps" / "Qt6" / "plugins",
        ]
    if is_darwin:
        candidates = [
            prefix / "qtplugins",
            root / "qtplugins",
        ]
        if contents is not None:
            candidates.extend(
                [
                    contents / "PlugIns",
                    contents / "MacOS" / "qtplugins",
                    contents / "Resources" / "qtplugins",
                ]
            )
        return candidates
    candidates = [
        prefix / "qtplugins",
        prefix / "lib" / "qt5" / "plugins",
        prefix / "lib" / "qt6" / "plugins",
    ]
    if not is_windows and not is_darwin:
        # Distribution Qt installations may keep plugins outside the QGIS
        # prefix; probe the common multi-arch locations as a fallback.
        candidates.extend(
            [
                Path("/usr/lib/x86_64-linux-gnu/qt5/plugins"),
                Path("/usr/lib/aarch64-linux-gnu/qt5/plugins"),
                Path("/usr/lib/qt5/plugins"),
                Path("/usr/lib/qt6/plugins"),
                Path("/usr/lib64/qt5/plugins"),
            ]
        )
    return candidates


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
