"""PyQGIS JSON-RPC worker entry point.

This file executes inside QGIS' own Python runtime (never inside the MCP
server's virtualenv).  It speaks newline-delimited JSON-RPC on stdout, with
every frame prefixed by ``@@GISMAP-RPC@@``.

Critical Windows detail: Qt/GDAL/plugins may write directly to the stdout file
descriptor during ``QgsApplication.initQgis()``.  We duplicate the original fd,
replace ``sys.stdout`` with ``sys.stderr`` for the duration of QGIS work, and
write protocol frames to the duplicated fd only.
"""

from __future__ import annotations

import os
import sys

# Running a file directly puts its own directory (qgis_worker/) on sys.path.
# That directory contains inspect.py, which would shadow the standard-library
# ``inspect`` module and break dataclasses/typing imports.  Remove it before
# importing anything else.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
for _entry in list(sys.path):
    if _entry and os.path.normcase(os.path.abspath(_entry)) == os.path.normcase(
        _SCRIPT_DIR
    ):
        sys.path.remove(_entry)

# Only the pure-Python package needs to cross the interpreter boundary.
# Its __path__ suffices for later submodule imports. Do not leave the MCP
# environment's site-packages on the QGIS interpreter's search path.
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
    try:
        import gismap_mcp  # noqa: F401
    finally:
        sys.path.pop(0)

import json  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from gismap_mcp.qgis_worker.protocol import encode_frame  # noqa: E402


class WorkerState:
    """Owns the QgsApplication lifecycle and loaded layers."""

    def __init__(self, prefix_path: str | None = None) -> None:
        self.prefix_path = prefix_path
        self.app = None
        self.processing_initialized = False
        self.layers: list[Any] = []
        self._font_report: dict[str, Any] = {}

    def initialize(self) -> None:
        from qgis.core import QgsApplication

        if self.prefix_path:
            os.environ.setdefault("QGIS_PREFIX_PATH", self.prefix_path)

        # PIT-001 / ISSUE-017: QgsLayoutExporter on QGIS 3.44.15 Windows needs a
        # GUI-enabled QApplication (with QT_QPA_PLATFORM=offscreen) to resolve
        # fonts, legends, scale bars and grid annotations.  With
        # QgsApplication([], False) QFontDatabase is empty, layout text renders
        # as tofu boxes and ruler/legend items can silently disappear.  The
        # backend always sets QT_QPA_PLATFORM=offscreen, so no window appears.
        self.app = QgsApplication([], True)
        self.app.initQgis()
        from gismap_mcp.qgis_worker import turbo

        turbo.configure_gdal_speed_options()
        self._font_report = {}
        try:
            from gismap_mcp.qgis_worker.styling import ensure_cjk_fonts

            self._font_report = ensure_cjk_fonts()
        except Exception as exc:  # diagnostic only; never block the worker
            self._font_report = {"error": f"{type(exc).__name__}: {exc}"}
        self._initialize_processing()

    def _initialize_processing(self) -> None:
        from qgis.core import QgsApplication as QgsApp

        try:
            from processing.core.Processing import Processing

            # ISSUE-009: QGIS 3.44 removed QgsProcessingRegistry.addAlgorithm();
            # Processing.initialize() is the supported way to register native,
            # GDAL, GRASS, SAGA and script providers.
            Processing.initialize()
            self.processing_initialized = True
        except Exception:
            self.processing_initialized = False
            return

        registry = QgsApp.processingRegistry()
        if registry is None or registry.providerById("native") is not None:
            return
        # Compatibility fallback for QGIS builds that still expose addAlgorithm.
        add_algorithm = getattr(registry, "addAlgorithm", None)
        if callable(add_algorithm):
            try:
                from qgis.analysis import QgsNativeAlgorithms

                add_algorithm(QgsNativeAlgorithms())
            except Exception:
                pass

    def shutdown(self) -> None:
        # PIT-002: drop layer references, clear the project, then exit QGIS.  The
        # explicit clear avoids Windows access-violation crashes on process exit.
        self.layers.clear()
        try:
            from qgis.core import QgsProject

            QgsProject.instance().clear()
        except Exception:
            pass
        if self.app is not None:
            try:
                self.app.exitQgis()
            except Exception:
                pass
            self.app = None


class WorkerProtocol:
    """Reads framed requests and writes framed responses to a private fd."""

    def __init__(self, out_fd: int) -> None:
        self.out_fd = out_fd

    def send(self, payload: dict[str, Any]) -> None:
        data = encode_frame(payload)
        try:
            os.write(self.out_fd, data)
        except OSError:
            # Last-resort fallback; keeping the process alive is more useful for
            # diagnostics than raising a secondary broken-pipe error.
            sys.stderr.write(data.decode("utf-8", errors="replace"))
            sys.stderr.flush()

    def send_error(
        self, request_id: Any, code: str, message: str, details: Any = None
    ) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "ok": False,
                "error": {"code": code, "message": message, "details": details},
            }
        )


M2_ACTIONS = (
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
)

M3_ACTIONS = (
    "list_cartography_presets",
    "style_layer",
    "create_map_layout",
    "export_map",
)


def _release_project() -> None:
    """Drop project-held layer references between calls (PIT-002 hygiene).

    Workers stay resident across many MCP calls, so a raster calculator or
    temporary overlay layer must not leak into the next request.
    """

    try:
        from gismap_mcp.qgis_worker import turbo
        from qgis.core import QgsProject

        turbo.set_loaded_project_sig(None)
        QgsProject.instance().clear()
    except Exception:
        pass


def _standalone_tiffs(value):
    """Only suppress PAM for self-contained TIFF requests in this worker."""
    if isinstance(value, dict):
        for child in value.values():
            yield from _standalone_tiffs(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _standalone_tiffs(child)
    elif isinstance(value, str) and value.lower().endswith(
        (".tif", ".tiff", ".vrt", ".asc", ".img", ".qgz", ".qgs")
    ):
        path = Path(value)
        if path.is_file():
            yield (path.suffix.lower() in (".tif", ".tiff")
                   and not Path(value + ".aux.xml").exists())


def _execute_readonly(state, action, params):
    inputs = list(_standalone_tiffs(params))
    if not inputs or not all(inputs):
        return _dispatch(state, action, params)
    # QGIS requests GDAL statistics even for zonal analysis. Without this
    # guard GDAL persists them next to the input when closing the dataset.
    from osgeo import gdal

    key = "GDAL_PAM_ENABLED"
    previous = gdal.GetConfigOption(key)
    gdal.SetConfigOption(key, "NO")
    try:
        return _dispatch(state, action, params)
    finally:
        gdal.SetConfigOption(key, previous)


def _dispatch(
    state: WorkerState, action: str, params: dict[str, Any]
) -> dict[str, Any]:
    if action == "ping":
        return {"pong": True}

    if action == "check_environment":
        return check_environment()

    if action == "inspect_layer":
        path = params.get("path")
        if not path:
            raise ValueError("inspect_layer requires a 'path' parameter")
        from gismap_mcp.qgis_worker.inspect import inspect_dataset

        return inspect_dataset(
            str(path),
            sample_limit=int(params.get("sample_limit", 5)),
            profile=params.get("profile", "off"),
            include_invalid_geometry_count=bool(
                params.get("include_invalid_geometry_count", True)
            ),
        )

    if action in M2_ACTIONS:
        from gismap_mcp.qgis_worker import processing

        handler = getattr(processing, action)
        return handler(params)

    if action == "list_cartography_presets":
        from gismap_mcp.qgis_worker import layout

        return layout.list_cartography_presets(params)

    if action == "style_layer":
        from gismap_mcp.qgis_worker import styling

        return styling.style_layer(params)

    if action in ("create_map_layout", "export_map"):
        from gismap_mcp.qgis_worker import layout

        handler = getattr(layout, action)
        return handler(params)

    if action == "shutdown":
        return {"shutdown": True}

    raise ValueError(f"Unknown worker action: {action}")


def _accelerator_report() -> dict[str, bool]:
    """Probe optional in-worker accelerators without importing QGIS."""

    report = {"numpy_gdal": False, "scipy": False, "vector_turbo": False}
    try:
        from gismap_mcp.qgis_worker import turbo

        report["numpy_gdal"] = bool(turbo.has_numpy_gdal())
        report["scipy"] = bool(turbo.has_scipy())
        report["vector_turbo"] = bool(turbo.has_vector_turbo())
    except Exception:
        pass
    return report


def check_environment() -> dict[str, Any]:
    """Return QGIS/PROJ/GDAL/Processing diagnostics.

    The payload is additive to the M1 contract.  ``health``/``diagnostics``/
    ``hints``/``next_steps`` turn the raw version dump into actionable checks so
    a failing or partially working runtime explains what to fix in one call.
    """

    # QGIS starts with stdout redirected to stderr, so importing osgeo and
    # QFontDatabase is safe here.
    from qgis.core import Qgis, QgsApplication, QgsProjUtils

    result: dict[str, Any] = {
        "qgis_version": Qgis.QGIS_VERSION,
        "qgis_version_int": int(Qgis.QGIS_VERSION_INT),
        "qgis_release_name": Qgis.QGIS_RELEASE_NAME,
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "prefix_path": QgsApplication.prefixPath(),
        "plugin_path": QgsApplication.pluginPath(),
        "proj_version": (
            f"{QgsProjUtils.projVersionMajor()}.{QgsProjUtils.projVersionMinor()}"
        ),
        "epsg_registry_version": QgsProjUtils.epsgRegistryVersion(),
        "platform": sys.platform,
        "worker": {
            "pid": os.getpid(),
            "isolated_process": True,
            "qt_platform": os.environ.get("QT_QPA_PLATFORM"),
        },
    }

    try:
        from osgeo import gdal

        result["gdal_version"] = gdal.VersionInfo("--version")
        result["gdal_release_name"] = gdal.VersionInfo("RELEASE_NAME")
    except Exception as exc:
        result["gdal_version"] = None
        result["gdal_error"] = str(exc)

    registry = QgsApplication.processingRegistry()
    algorithms = registry.algorithms() if registry is not None else []
    result["processing_algorithm_count"] = len(algorithms)
    result["processing_providers"] = sorted(
        {algorithm.provider().id() for algorithm in algorithms if algorithm.provider()}
    )

    from gismap_mcp.qgis_worker.styling import (
        CJK_FONT_CANDIDATES,
        CJK_FONT_FILES,
        ensure_cjk_fonts,
        font_file_candidates,
        platform_key,
        resolve_font_family,
    )

    families: set[str] = set()
    font_source = "QFontDatabase"
    try:
        from qgis.PyQt.QtGui import QFontDatabase

        # Qt5 exposes instance/staticmethod; Qt6 bindings refuse instantiation.
        try:
            database = QFontDatabase()
        except (TypeError, AttributeError):
            database = None
        if database is not None:
            try:
                families = {str(name) for name in database.families()}
            except TypeError:
                families = {str(name) for name in QFontDatabase.families()}
        else:
            families = {str(name) for name in QFontDatabase.families()}
    except Exception:
        families = set()

    # A headless QgsApplication may report an empty QFontDatabase even though
    # system CJK fonts are installed.  Reuse the styling module's font tables
    # and scanner so this diagnostic matches what map export will really use.
    try:
        installed_files: set[str] = {
            path.name.lower() for path in font_file_candidates()
        }
    except Exception:
        installed_files = set()

    if installed_files:
        font_source = "QFontDatabase+font_files" if families else "font_files"
    if not families:
        # ISSUE-018: QFontDatabase is empty under offscreen unless fonts are
        # registered explicitly.  Registering them here makes the diagnostic
        # match what the layout exporter will actually be able to use.
        try:
            registered = ensure_cjk_fonts()
            if registered.get("families"):
                families = {str(name) for name in registered["families"]}
                font_source = "QFontDatabase+addApplicationFont"
                installed_files.update(
                    Path(path).name.lower()
                    for path in registered.get("registered_fonts", [])
                )
        except Exception:
            pass

    chinese_fonts: list[str] = []
    for family in CJK_FONT_CANDIDATES[platform_key()]:
        filenames = CJK_FONT_FILES.get(family, ())
        if family in families or any(
            name.lower() in installed_files for name in filenames
        ):
            chinese_fonts.append(family)

    result["font_count"] = len(families) or len(installed_files)
    result["font_source"] = font_source
    result["chinese_fonts"] = chinese_fonts
    result["chinese_fonts_available"] = bool(chinese_fonts)
    result["layout_font_family"] = (
        resolve_font_family(families)
        or resolve_font_family(chinese_fonts)
        or (chinese_fonts[0] if chinese_fonts else "")
    )
    if not chinese_fonts:
        result["font_advice"] = (
            "Install a CJK font (e.g. Microsoft YaHei / Noto Sans CJK SC) before "
            "exporting maps with Chinese labels."
        )

    from gismap_mcp.qgis_worker.env_checks import (
        build_runtime_diagnostics,
        environment_snapshot,
    )

    result["accelerators"] = _accelerator_report()
    result["environment_variables"] = environment_snapshot()
    diagnostics = build_runtime_diagnostics(result)
    result["health"] = diagnostics["health"]
    result["diagnostics"] = diagnostics["checks"]
    result["hints"] = diagnostics["hints"]
    result["next_steps"] = diagnostics["next_steps"]
    return result


def _read_requests():
    """Yield JSON request objects from stdin, ignoring non-frame lines."""

    while True:
        line = sys.stdin.readline()
        if not line:
            return
        stripped = line.strip()
        if not stripped:
            continue
        # Requests have no prefix (only responses do), which keeps the
        # backend-to-worker channel human-debuggable with plain JSON lines.
        try:
            request = json.loads(stripped)
        except json.JSONDecodeError:
            sys.stderr.write(
                f"[gismap-worker] ignoring non-JSON stdin line: {stripped[:200]}\n"
            )
            sys.stderr.flush()
            continue
        if isinstance(request, dict) and request.get("action"):
            yield request
        else:
            sys.stderr.write("[gismap-worker] ignoring JSON without action\n")
            sys.stderr.flush()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    # Duplicate stdout before QGIS/Qt can touch it.  Everything written through
    # sys.stdout during QGIS work is redirected to stderr.
    try:
        out_fd = os.dup(sys.stdout.fileno())
        sys.stdout.flush()
    except (OSError, AttributeError):
        out_fd = 1

    sys.stdout = sys.stderr
    protocol = WorkerProtocol(out_fd)
    state = WorkerState()

    def fail(
        request_id: Any, exc: BaseException, *, default_code: str = "WORKER_ERROR"
    ) -> None:
        message = str(exc) or exc.__class__.__name__
        details = {"exception": exc.__class__.__name__}
        # Worker-side ProcessingError/LayerLoadError carry structured codes and
        # diagnostics; forward them so the MCP client can react without parsing
        # free-form text.
        if exp_code := getattr(exc, "code", None):
            details["code"] = str(exp_code)
        worker_details = getattr(exc, "details", None)
        if isinstance(worker_details, dict):
            # Flatten structured diagnostics so clients can read e.g.
            # details["recommendation"]["authid"] without extra nesting.
            for key, value in worker_details.items():
                details.setdefault(str(key), value)
        sys.stderr.write(
            f"[gismap-worker] {exc.__class__.__name__}: {message}\n"
            + traceback.format_exc()
            + "\n"
        )
        sys.stderr.flush()
        code = details.get("code", default_code)
        protocol.send_error(request_id, code, message, details)

    try:
        state.initialize()
    except BaseException as exc:  # noqa: BLE001 - report init failures to parent
        fail(None, exc, default_code="QGIS_INIT_ERROR")
        protocol.send({"jsonrpc": "2.0", "id": None, "ok": False, "fatal": True})
        return 2

    protocol.send(
        {
            "jsonrpc": "2.0",
            "id": None,
            "ok": True,
            "event": "ready",
            "qgis_version": __import__(
                "qgis.core", fromlist=["Qgis"]
            ).Qgis.QGIS_VERSION,
        }
    )

    try:
        for request in _read_requests():
            request_id = request.get("id")
            action = str(request.get("action", "")).strip()
            params = request.get("params") or {}
            if not isinstance(params, dict):
                protocol.send_error(
                    request_id, "INVALID_PARAMS", "params must be a JSON object"
                )
                continue
            try:
                result = _execute_readonly(state, action, params)
            except BaseException as exc:  # noqa: BLE001 - never kill the worker loop
                _release_project()
                fail(request_id, exc)
                continue
            finally:
                # Keep live project snapshot only across create_map_layout ->
                # export_map;
                # every other action releases QgsProject.instance() immediately.
                if action not in ("create_map_layout", "export_map"):
                    _release_project()

            protocol.send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "ok": True,
                    "result": result,
                }
            )
            if action == "shutdown":
                break
    finally:
        state.shutdown()
        try:
            os.close(out_fd)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
