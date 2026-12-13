"""Actionable, dependency-free runtime diagnostics for ``check_qgis_environment``.

This module is imported both by the MCP server virtualenv (unit tests and the
headless backend) and by the PyQGIS worker.  It must therefore never import
PyQGIS, GDAL or Qt: every fact it inspects is either already in the worker's
``check_environment`` report or a plain ``os.environ`` / filesystem lookup.

The output is intentionally additive to the existing ``check_environment``
payload so the 17-tool MCP contract is unchanged::

    {"health": {...}, "checks": [...], "hints": [...], "next_steps": [...]}

``checks`` uses stable ids (``qgis.version``, ``processing.native_provider``,
...) so clients and tests can react without parsing prose.  Every non-passing
check carries a concrete ``hint`` instead of a generic "something is wrong".
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from typing import Any

# Keep in sync with ``qgisMinimumVersion`` in the desktop plugin metadata and
# the platform support matrix in README.md.
MINIMUM_QGIS_VERSION = (3, 28)

# Environment variables a headless worker depends on.  Reporting their values
# makes a failed deployment reproducible without guessing the launcher.
RUNTIME_ENV_VARS = (
    "GISMAP_QGIS_ROOT",
    "QGIS_PREFIX_PATH",
    "OSGEO4W_ROOT",
    "GDAL_DATA",
    "GDAL_DRIVER_PATH",
    "PROJ_DATA",
    "PROJ_LIB",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM",
    "PYTHONPATH",
)

_STATUS_ORDER = {"error": 0, "warning": 1, "info": 2, "pass": 3}


def version_tuple(value: Any) -> tuple[int, ...]:
    """Return the leading numeric version components of *value*."""

    numbers = re.findall(r"\d+", str(value or ""))
    return tuple(int(number) for number in numbers[:3]) if numbers else (0,)


def environment_snapshot(
    environ: Mapping[str, str] | None = None,
) -> dict[str, str | None]:
    """Return the runtime-relevant environment variables (JSON-safe)."""

    source = os.environ if environ is None else environ
    return {name: source.get(name) for name in RUNTIME_ENV_VARS}


def build_runtime_diagnostics(
    report: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    path_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Derive actionable checks from a worker ``check_environment`` report.

    ``path_probe`` is injectable so the unit tests never depend on the host's
    QGIS/GDAL installation layout.
    """

    source_env = os.environ if environ is None else environ
    probe = path_probe if path_probe is not None else os.path.exists
    checks: list[dict[str, Any]] = []

    def add(
        check_id: str,
        status: str,
        message: str,
        hint: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {"id": check_id, "status": status, "message": message}
        if hint and status != "pass":
            entry["hint"] = hint
        checks.append(entry)

    _check_versions(report, add)
    _check_data_paths(source_env, probe, add)
    _check_processing(report, add)
    _check_display(report, source_env, add)
    _check_worker(report, probe, add)
    ordered = sorted(checks, key=lambda item: _STATUS_ORDER.get(item["status"], 9))
    errors = [item for item in checks if item["status"] == "error"]
    warnings = [item for item in checks if item["status"] == "warning"]
    infos = [item for item in checks if item["status"] == "info"]
    passed = [item for item in checks if item["status"] == "pass"]
    hints: list[str] = []
    for item in [*errors, *warnings, *infos]:
        hint = item.get("hint")
        if hint and hint not in hints:
            hints.append(str(hint))

    health_status = "error" if errors else ("warning" if warnings else "ok")
    ready = not errors
    next_steps = (
        [
            "Call inspect_layer on a representative dataset before running analysis.",
            (
                "Set GISMAP_TURBO=0 to force native QGIS algorithms when validating "
                "fast-path parity on large data."
            ),
            (
                "Use scripts/phase12_benchmark.py to re-measure raster memory/time on "
                "this machine."
            ),
        ]
        if ready
        else [
            "Fix the error checks above, then call check_qgis_environment again.",
            "Read docs/phase12-runtime.md for the per-platform QGIS paths and env "
            "vars.",
        ]
    )
    return {
        "health": {
            "status": health_status,
            "ready": ready,
            "counts": {
                "checks": len(checks),
                "passed": len(passed),
                "warnings": len(warnings),
                "errors": len(errors),
                "info": len(infos),
            },
        },
        "checks": ordered,
        "hints": hints,
        "next_steps": next_steps,
    }




def _check_versions(report, add):
    # --- QGIS / GDAL / PROJ ------------------------------------------------
    qgis_text = str(report.get("qgis_version") or "").strip()
    qgis_version = version_tuple(qgis_text)
    if qgis_text and qgis_version >= MINIMUM_QGIS_VERSION:
        add(
            "qgis.version",
            "pass",
            f"QGIS {qgis_text} is new enough (minimum "
            f"{'.'.join(str(part) for part in MINIMUM_QGIS_VERSION)}).",
        )
    elif qgis_text:
        minimum = ".".join(str(part) for part in MINIMUM_QGIS_VERSION)
        add(
            "qgis.version",
            "error",
            f"QGIS {qgis_text} is older than the supported {minimum}.",
            f"Install QGIS LTR {minimum}+ and point GISMAP_QGIS_ROOT at it; API "
            "differences below 3.28 break layout export and Processing.",
        )
    else:
        add(
            "qgis.version",
            "error",
            "The worker did not report a QGIS version.",
            "The worker is not running under QGIS' own Python. Launch it through "
            "<QGIS root>/bin/python-qgis-ltr.bat (or GISMAP_QGIS_ROOT).",
        )

    gdal_text = str(report.get("gdal_version") or "").strip()
    if gdal_text:
        add(
            "gdal.bindings", "pass", f"GDAL {gdal_text} Python bindings are importable."
        )
    else:
        add(
            "gdal.bindings",
            "error",
            "GDAL Python bindings are unavailable in the worker: "
            f"{report.get('gdal_error') or 'no reason reported'}.",
            "Never pip-install GDAL into the MCP venv. Run the worker inside QGIS' "
            "Python runtime (OSGeo4W python-qgis-ltr.bat) so GDAL matches QGIS.",
        )


def _check_data_paths(source_env, probe, add):
    proj_dirs = [
        value
        for value in (
            source_env.get("PROJ_DATA"),
            source_env.get("PROJ_LIB"),
        )
        if value
    ]
    if not proj_dirs:
        add(
            "proj.data",
            "warning",
            "Neither PROJ_DATA nor PROJ_LIB is set; CRS transforms may fail with "
            "'Cannot find proj.db'.",
            "Set PROJ_DATA (and PROJ_LIB for older GDAL) to <QGIS root>/share/proj. "
            "qgis_env.build_env() does this automatically; a missing value means the "
            "worker was started outside the GISMap launcher.",
        )
    else:
        proj_db = next(
            (os.path.join(directory, "proj.db") for directory in proj_dirs if probe(
                os.path.join(directory, "proj.db")
            )),
            None,
        )
        if proj_db is not None:
            add("proj.data", "pass", f"PROJ database found: {proj_db}.")
        else:
            add(
                "proj.data",
                "error",
                "PROJ_DATA/PROJ_LIB is set but proj.db was not found in "
                + ", ".join(str(directory) for directory in proj_dirs)
                + ".",
                "Point PROJ_DATA at the directory that actually contains proj.db "
                "(QGIS 3.44: <root>/share/proj). A stale path silently breaks every "
                "reprojection.",
            )

    gdal_data = source_env.get("GDAL_DATA")
    if gdal_data:
        if probe(gdal_data):
            add("gdal.data", "pass", f"GDAL_DATA directory exists: {gdal_data}.")
        else:
            add(
                "gdal.data",
                "warning",
                f"GDAL_DATA points to a missing directory: {gdal_data}.",
                "Set GDAL_DATA to <QGIS root>/apps/gdal/share/gdal (Windows) or "
                "<prefix>/share/gdal; a wrong value breaks raster drivers.",
            )
    else:
        add(
            "gdal.data",
            "warning",
            "GDAL_DATA is not set.",
            "Set GDAL_DATA to the QGIS-bundled GDAL data directory; GDAL falls back "
            "to compiled defaults, which may not match this QGIS build.",
        )


def _check_processing(report, add):
    # --- Processing --------------------------------------------------------
    try:
        algorithm_count = int(report.get("processing_algorithm_count") or 0)
    except (TypeError, ValueError):
        algorithm_count = 0
    if algorithm_count > 0:
        add(
            "processing.algorithms",
            "pass",
            f"{algorithm_count} QGIS Processing algorithms are registered.",
        )
    else:
        add(
            "processing.algorithms",
            "error",
            "No QGIS Processing algorithms are registered; analysis tools cannot run.",
            "The worker initializes Processing with "
            "processing.core.Processing.initialize(). "
            "Confirm QGIS' Processing plugin is installed in the QGIS Python used by "
            "the "
            "worker (not the MCP venv) and check the worker stderr for an import "
            "error.",
        )

    providers = sorted(
        str(provider) for provider in (report.get("processing_providers") or [])
    )
    if "native" in providers:
        add("processing.native_provider", "pass", "The 'native' provider is available.")
    else:
        add(
            "processing.native_provider",
            "error",
            "The QGIS 'native' Processing provider is missing (providers: "
            + (", ".join(providers) or "none")
            + ").",
            "Reproject/buffer/clip/overlay rely on native algorithms. Reinstall QGIS "
            "or run Processing.initialize() in a clean QGIS session; report the worker "
            "stderr tail if the provider import fails.",
        )
    if "gdal" in providers:
        add("processing.gdal_provider", "pass", "The 'gdal' provider is available.")
    else:
        add(
            "processing.gdal_provider",
            "warning",
            "The QGIS 'gdal' Processing provider is missing (providers: "
            + (", ".join(providers) or "none")
            + ").",
            "GDAL algorithms (warp, clip, slope, hillshade) fall back to slower paths. "
            "Reinstall QGIS' GDAL provider if those tools fail.",
        )


def _check_display(report, source_env, add):
    # --- Qt / headless -----------------------------------------------------
    qt_platform = str(source_env.get("QT_QPA_PLATFORM") or "").strip().lower()
    if qt_platform == "offscreen":
        add(
            "qt.offscreen",
            "pass",
            "QT_QPA_PLATFORM=offscreen keeps the headless worker window-free.",
        )
    else:
        add(
            "qt.offscreen",
            "warning",
            "QT_QPA_PLATFORM is "
            + (repr(qt_platform) if qt_platform else "unset")
            + "; layout export may need a display and can hang on servers.",
            "Start the worker through GISMap's launcher (qgis_env.build_env sets "
            "QT_QPA_PLATFORM=offscreen). Keep QgsApplication([], True) as in "
            "runner.py.",
        )

    # --- Fonts -------------------------------------------------------------
    chinese_fonts = [str(name) for name in (report.get("chinese_fonts") or [])]
    if report.get("chinese_fonts_available") and chinese_fonts:
        add(
            "fonts.cjk",
            "pass",
            "CJK fonts available: " + ", ".join(chinese_fonts[:5]) + ".",
        )
    else:
        add(
            "fonts.cjk",
            "warning",
            "No CJK font was detected; Chinese labels may render as boxes.",
            "Install Microsoft YaHei / SimHei (Windows) or Noto Sans CJK SC "
            "(Linux/macOS); the worker registers fonts explicitly under offscreen Qt.",
        )
    layout_font = str(report.get("layout_font_family") or "").strip()
    if layout_font:
        add("fonts.layout", "pass", f"Layout text will use '{layout_font}'.")
    else:
        add(
            "fonts.layout",
            "warning",
            "No layout font family could be resolved.",
            "Install a CJK font; layout export otherwise emits tofu boxes and the "
            "quality loop flags blank text.",
        )


def _check_worker(report, probe, add):
    # --- Paths / worker isolation -----------------------------------------
    python_exe = str(report.get("python_executable") or "").strip()
    if python_exe and probe(python_exe):
        add("python.executable", "pass", f"Worker Python exists: {python_exe}.")
    elif python_exe:
        add(
            "python.executable",
            "warning",
            f"The reported worker Python does not exist: {python_exe}.",
            "The QGIS installation may have been moved after the worker was spawned; "
            "restart the MCP server and re-check GISMAP_QGIS_ROOT.",
        )
    else:
        add(
            "python.executable",
            "warning",
            "The worker did not report its Python executable.",
            "Run check_qgis_environment again after restarting the MCP server; if it "
            "persists, launch the worker manually to capture its stderr.",
        )

    prefix_path = str(report.get("prefix_path") or "").strip()
    if prefix_path and probe(prefix_path):
        add("qgis.prefix", "pass", f"QGIS prefix exists: {prefix_path}.")
    elif prefix_path:
        add(
            "qgis.prefix",
            "warning",
            f"QgsApplication.prefixPath() does not exist: {prefix_path}.",
            "Set QGIS_PREFIX_PATH/GISMAP_QGIS_ROOT to the real QGIS prefix when QGIS "
            "was relocated or installed from a portable archive.",
        )

    accelerators = report.get("accelerators")
    if isinstance(accelerators, Mapping):
        if accelerators.get("numpy_gdal"):
            add(
                "accelerators.numpy_gdal",
                "pass",
                "NumPy + GDAL are available for in-worker fast paths.",
            )
        else:
            add(
                "accelerators.numpy_gdal",
                "warning",
                "NumPy + GDAL accelerators are unavailable; every request uses native "
                "QGIS Processing.",
                "Fast paths are optional and stay correct by falling back, but large "
                "rasters will be slower. Use QGIS' bundled Python (it ships NumPy).",
            )
        if accelerators.get("scipy"):
            add(
                "accelerators.scipy",
                "pass",
                "SciPy raster/vector accelerators available.",
            )
        else:
            add(
                "accelerators.scipy",
                "info",
                "SciPy is not installed; FFT density/EDT proximity fall back to QGIS.",
                "Optional: install SciPy into the QGIS Python runtime only if you need "
                "the accelerated density/proximity paths.",
            )
        if accelerators.get("vector_turbo"):
            add(
                "accelerators.vector_turbo",
                "pass",
                "GeoPandas/Shapely accelerators available.",
            )
        else:
            add(
                "accelerators.vector_turbo",
                "info",
                "GeoPandas/Pyogrio/Shapely/Proj accelerators are unavailable; vector "
                "analysis uses native QGIS Processing.",
                "Optional: these wheels must match the QGIS Python ABI; do not install "
                "them into the MCP venv and expect the worker to see them.",
            )

    worker = report.get("worker") if isinstance(report.get("worker"), Mapping) else {}
    add(
        "worker.isolation",
        "pass",
        "PyQGIS runs only in the isolated worker process "
        f"(pid {worker.get('pid') or 'unknown'}); the MCP server never imports qgis.",
    )


def check_ids(checks: list[Mapping[str, Any]]) -> list[str]:
    """Small helper used by tests and clients that need stable check ids."""

    return [str(item.get("id")) for item in checks]
