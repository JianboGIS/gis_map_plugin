"""Discovery failures and actionable QGIS worker diagnostics."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Mapping

from .qgis_search import _default_search_bases

ENV_VAR = "GISMAP_QGIS_ROOT"
_PATH_LOOKUP_BINARIES = ("qgis_process", "qgis")
def discovery_failure_details(**kwargs) -> dict[str, object]:
    """Build a JSON-safe diagnostic report for a failed QGIS discovery.

    Accepts the same keyword arguments as :func:`detect_qgis`.  It does not
    re-run discovery: it only inspects the declared sources (environment
    variable, ``CONDA_PREFIX``, ``PATH``) and reports how many scan bases were
    considered.
    """

    env = kwargs.get("env")
    env_map: Mapping[str, str] = os.environ if env is None else env
    platform = kwargs.get("platform")
    platform = sys.platform if platform is None else str(platform)
    explicit = kwargs.get("search_bases") is not None
    if explicit:
        try:
            base_count = len(list(kwargs["search_bases"]))
        except TypeError:
            base_count = 0
    else:
        try:
            base_count = len(_default_search_bases(platform, env_map))
        except Exception:
            base_count = 0
    path_lookup = kwargs.get("path_lookup")
    if path_lookup is None:
        path_lookup = not explicit

    root_value = env_map.get(ENV_VAR)
    root_text = str(root_value).strip() if root_value else ""
    root_exists = False
    root_error: str | None = None
    if root_text:
        try:
            root_exists = Path(root_text).expanduser().exists()
        except (OSError, RuntimeError) as exc:  # malformed/blocked path
            root_error = f"{exc.__class__.__name__}: {exc}"

    path_hits: list[str] = []
    if path_lookup:
        for name in _PATH_LOOKUP_BINARIES:
            try:
                located = shutil.which(name)
            except OSError:
                located = None
            if located:
                # Keep diagnostics useful without returning user-specific
                # executable paths (which commonly contain a home directory).
                path_hits.append(name)

    hints = _installation_hints(platform, root_text, root_exists)
    diagnostics = _discovery_checks(
        root_text, root_exists, root_error, base_count, explicit, path_hits, hints
    )
    return {
        "code": "QGIS_NOT_FOUND",
        "platform": platform,
        "python": {
            "executable": Path(sys.executable).name,
            "version": sys.version.split()[0],
        },
        "environment_variable": {
            "name": ENV_VAR,
            "present": bool(root_text),
            # Do not return arbitrary environment values or local paths from
            # MCP diagnostics. Presence and existence are enough to guide setup.
            "value": None,
            "value_redacted": bool(root_text),
            "path_exists": root_exists,
        },
        "conda_prefix": {"present": bool(env_map.get("CONDA_PREFIX"))},
        "path_lookup": {"enabled": bool(path_lookup), "found": path_hits},
        "search": {"explicit_bases": explicit, "base_count": base_count},
        "expected_layouts": [
            "Windows OSGeo4W/MSI: <root>\\apps\\qgis-ltr with <root>"
            "\\bin\\python-qgis-ltr.bat",
            "Linux/conda: <prefix>/share/qgis/python plus <prefix>/bin/qgis_process",
            "macOS: QGIS[-LTR].app/Contents/MacOS/bin/python3 with Contents/Resources",
        ],
        "worker_isolation": (
            "PyQGIS runs only in the worker subprocess; the MCP server itself never "
            "imports qgis, so only the worker needs the QGIS runtime."
        ),
        "diagnostics": diagnostics,
        "hints": hints,
    }


def _installation_hints(
    platform: str, root_value: str, root_exists: bool
) -> list[str]:
    """Return actionable install/configuration hints for *platform*."""

    if platform.startswith("win"):
        example = r"D:\Program Files\QGIS"
        setting = (
            f"Set {ENV_VAR} to the folder that contains apps\\qgis-ltr "
            f"(for example {example}); check that "
            f"{example}\\bin\\python-qgis-ltr.bat exists."
        )
    elif platform.startswith("darwin"):
        setting = (
            f"Set {ENV_VAR} to /Applications/QGIS-LTR.app (or QGIS.app); the "
            "bundle's Contents/MacOS and Contents/Resources must be readable."
        )
    else:
        setting = (
            f"Set {ENV_VAR} to the QGIS prefix that contains share/qgis "
            "(for example /usr or a conda prefix such as ~/miniconda3/envs/qgis)."
        )
    if root_value and not root_exists:
        first = (
            f"{ENV_VAR} points to a path that does not exist; correct the setting or "
            "unset it "
            "so registry/PATH/scan discovery can run."
        )
    elif root_value:
        first = (
            f"{ENV_VAR} exists but is not a usable QGIS root; {setting}"
        )
    else:
        first = setting
    return [
        first,
        (
            "Install QGIS Desktop LTR 3.28+ from https://qgis.org/download/ and "
            "restart the MCP server so it discovers the new installation."
        ),
        (
            "The worker must run under QGIS' own Python (python-qgis-ltr.bat), never "
            "the project virtualenv; never pip-install qgis/GDAL into the MCP venv."
        ),
    ]


_WORKER_STDERR_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"dll load failed|specified module could not be found|cannot load library",
            re.IGNORECASE,
        ),
        (
            "A QGIS/GDAL DLL could not be loaded. Re-run the worker through "
            "<QGIS root>/bin/python-qgis-ltr.bat; GISMAP_QGIS_ROOT must point at the "
            "QGIS installation that owns those DLLs."
        ),
    ),
    (
        re.compile(r"proj\.db|proj_create_from_database", re.IGNORECASE),
        (
            "PROJ data is missing. Set PROJ_DATA (and PROJ_LIB) to "
            "<QGIS root>/share/proj; qgis_env.build_env() does this automatically."
        ),
    ),
    (
        re.compile(r"no module named ['\"]?qgis", re.IGNORECASE),
        (
            "The worker imported the standard project virtualenv, not QGIS Python. "
            "Launch it via python-qgis-ltr.bat or set GISMAP_QGIS_ROOT correctly."
        ),
    ),
    (
        re.compile(r"_py_hashrandomization_init|fatal python error", re.IGNORECASE),
        (
            "Python failed during interpreter startup. On Windows keep "
            "SYSTEMROOT/WINDIR/COMSPEC in the worker environment "
            "(qgis_env.build_env preserves them)."
        ),
    ),
    (
        re.compile(r"permission denied|access is denied|errno 5", re.IGNORECASE),
        (
            "The worker process could not read/write a required path. Check "
            "temp-directory and output-folder permissions and any security software "
            "blocking python.exe."
        ),
    ),
    (
        re.compile(
            r"qgsapplication|initqgis|processing\.core\.processing", re.IGNORECASE
        ),
        (
            "QGIS initialization failed. Run the worker command manually from a "
            "terminal to see the full traceback, then compare against the current "
            "QGIS version."
        ),
    ),
)


def worker_failure_hints(stderr: str) -> list[str]:
    """Map a worker stderr tail to actionable setup hints.

    Used by :class:`gismap_mcp.backends.headless.HeadlessWorkerBackend` so the
    ``check_qgis_environment`` failure payload explains common startup failures
    (DLL path, PROJ data, wrong interpreter, missing system variables).
    """

    text = str(stderr or "")
    hints: list[str] = []
    for pattern, hint in _WORKER_STDERR_HINTS:
        if pattern.search(text) and hint not in hints:
            hints.append(hint)
    if not hints:
        hints.append(
            "The worker exited before answering. Re-run its launch command manually "
            "(<QGIS root>/bin/python-qgis-ltr.bat ... qgis_worker/runner.py) to "
            "capture "
            "the full traceback."
        )
    return hints


def _discovery_checks(
    root_text, root_exists, root_error, base_count, explicit, path_hits, hints
):
    diagnostics = [
        {
            "id": "qgis_env.root",
            "status": "warning",
            "message": (
                f"{ENV_VAR} is set, but no usable QGIS layout was detected there."
                if root_exists
                else (
                    f"{ENV_VAR} is set to a path that does not exist."
                    if root_text
                    else (
                        f"{ENV_VAR} is not set; relying on registry/PATH/scan "
                        "discovery."
                    )
                )
            ),
            "hint": hints[0],
        },
        {
            "id": "qgis_env.search",
            "status": "warning",
            "message": (
                f"No QGIS installation was found in {base_count} "
                + ("explicit " if explicit else "")
                + "search base(s) or launcher sources."
            ),
            "hint": hints[-1],
        },
        {
            "id": "qgis_env.path_lookup",
            "status": "pass" if path_hits else "warning",
            "message": (
                "QGIS launcher(s) found on PATH: " + ", ".join(path_hits) + "."
                if path_hits
                else "No qgis_process/qgis executable was found on PATH."
            ),
            "hint": hints[-1],
        },
    ]
    if root_error:
        diagnostics.append(
            {
                "id": "qgis_env.root_access",
                "status": "warning",
                "message": (
                    f"{ENV_VAR} could not be inspected ({root_error.split(':', 1)[0]})."
                ),
                "hint": hints[0],
            }
        )
    return diagnostics
