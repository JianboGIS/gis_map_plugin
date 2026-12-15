"""FastMCP entry point for GISMap.

Architecture rule: this module never imports PyQGIS and never manipulates the
worker subprocess.  The tools delegate to ``QGISBackend.execute(action, params)``
so a Phase 2 DesktopBridgeBackend can be swapped in without changing the MCP
tool contract.

stdout is reserved for JSON-RPC.  Logging is explicitly configured to stderr.
"""

from __future__ import annotations

import atexit
import logging
import os
import sys
import threading
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.backends.desktop import create_backend
from gismap_mcp.backends.headless import (
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
)

from . import analysis_tools, cartography_tools
from .qgis_worker.inspect import normalize_field_profile, normalize_inspect_request
from .qgis_worker.processing_inputs import ProcessingError
from .tool_inputs import _error_payload, _validate_layer_path

LOGGER = logging.getLogger("gismap_mcp.server")

class BackendManager:
    """Lazily creates one backend and closes it exactly once."""

    def __init__(self, factory: Callable[[], QGISBackend] | None = None) -> None:
        self._factory = factory or _default_backend
        self._backend: QGISBackend | None = None
        self._lock = threading.Lock()
        self._closed = False

    def get(self) -> QGISBackend:
        with self._lock:
            if self._closed:
                raise BackendError("Server backend is closed", code="BACKEND_CLOSED")
            if self._backend is None:
                self._backend = self._factory()
            return self._backend

    def prewarm(self) -> None:
        """Start warming the backend on a daemon thread without blocking callers."""

        def _warm() -> None:
            try:
                backend = self.get()
                prewarm_fn = getattr(backend, "prewarm", None)
                if callable(prewarm_fn):
                    prewarm_fn()
                else:
                    start_fn = getattr(backend, "start", None)
                    if callable(start_fn):
                        start_fn()
            except Exception:
                LOGGER.debug("Background backend prewarm failed", exc_info=True)

        thread = threading.Thread(target=_warm, name="gismap-prewarm", daemon=True)
        thread.start()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                LOGGER.exception("Error while closing QGIS backend")


def _default_backend() -> QGISBackend:
    """Build the configured backend (``GISMAP_BACKEND``; default ``headless``).

    ``GISMAP_WORKER_TIMEOUT`` / ``GISMAP_WORKER_STARTUP_TIMEOUT`` still tune the
    headless worker, including when ``auto`` mode falls back to it.
    """

    timeout = float(os.environ.get("GISMAP_WORKER_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
    startup_timeout = float(
        os.environ.get("GISMAP_WORKER_STARTUP_TIMEOUT", DEFAULT_STARTUP_TIMEOUT_SECONDS)
    )
    return create_backend(timeout=timeout, startup_timeout=startup_timeout)


def _map_deliverables(action: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    if action in ("create_map_layout", "export_map") and result.get("project_path"):
        export = result.get("export") or result
        return [{
            "project_path": result["project_path"],
            "layout_name": result.get("layout_name"),
            "export_paths": [item["path"] for item in export.get("exports", [])],
        }]
    if action != "run_qgis_algorithm":
        return []
    maps = []
    if result.get("algorithm_id") == "gismap:analysis":
        map_report = result.get("map")
        if isinstance(map_report, dict) and map_report.get("project_path"):
            maps.append(
                {
                    "project_path": map_report["project_path"],
                    "layout_name": map_report.get("layout_name"),
                    "export_paths": [
                        entry.get("path")
                        for entry in (map_report.get("exports") or [])
                        if isinstance(entry, dict) and entry.get("path")
                    ],
                }
            )
        return maps
    if result.get("algorithm_id") == "gismap:workflow":
        for step in result["steps"].values():
            maps.extend(_map_deliverables(step["action"], step["result"]))
    elif result.get("algorithm_id") == "gismap:batch":
        for item in result["results"]:
            maps.extend(_map_deliverables(result["action"], item))
    return maps


def _register_inspection(server: FastMCP, manager: BackendManager) -> None:
    @server.tool(
        name="check_qgis_environment",
        description=(
            "Check the local QGIS/PyQGIS worker: QGIS, GDAL and PROJ versions, "
            "Processing provider/algorithm counts, and CJK font availability."
        ),
    )
    def check_qgis_environment() -> dict[str, Any]:
        try:
            result = manager.get().execute("check_environment", {})
        except BackendError as exc:
            LOGGER.warning("check_qgis_environment failed: %s", exc)
            return _error_payload(exc)
        except Exception as exc:  # e.g. QGISEnvironmentError on a machine without QGIS
            LOGGER.warning("check_qgis_environment failed: %s", exc)
            return _error_payload(
                BackendError(str(exc), code="QGIS_ENVIRONMENT_ERROR")
            )
        return {"ok": True, **result}

    @server.tool(
        name="inspect_layer",
        description=(
            "Inspect a vector or raster layer read-only. Returns layer type, "
            "geometry/band metadata, fields, up to 5 sample rows, bbox, CRS, "
            "a CGCS2000 projection recommendation for geographic data in China, "
            "and for vector layers (unless field_profile='none') semantic field "
            "profiling (field_profile: auto/none/sample/full) and style_layer "
            "suggestions (style_suggestions)."
        ),
    )
    def inspect_layer(
        path: str,
        sample_limit: int = 5,
        include_invalid_geometry_count: bool = True,
        field_profile: str = "auto",
        request: str | None = None,
    ) -> dict[str, Any]:
        try:
            validated = _validate_layer_path(path)
            profile_mode = normalize_field_profile(field_profile)
            normalized_request = normalize_inspect_request(request)
            params: dict[str, Any] = {
                "path": validated,
                "sample_limit": max(0, min(int(sample_limit), 5)),
                "include_invalid_geometry_count": bool(
                    include_invalid_geometry_count
                ),
            }
            if profile_mode != "auto":
                params["field_profile"] = profile_mode
            if normalized_request:
                params["request"] = normalized_request
            result = manager.get().execute("inspect_layer", params)
        except BackendError as exc:
            LOGGER.warning("inspect_layer failed: %s", exc)
            return _error_payload(exc)
        except ProcessingError as exc:
            LOGGER.warning("inspect_layer validation failed: %s", exc)
            return _error_payload(
                BackendError(str(exc), code=exc.code, details=exc.details)
            )
        except Exception as exc:
            LOGGER.warning("inspect_layer failed: %s", exc)
            return _error_payload(
                BackendError(str(exc), code="QGIS_ENVIRONMENT_ERROR")
            )
        return {"ok": True, **result}


def create_server(
    *,
    backend_factory: Callable[[], QGISBackend] | None = None,
    name: str = "gismap-mcp",
) -> FastMCP:
    """Build the FastMCP server.

    A custom *backend_factory* is used by unit tests; production callers get the
    lazily started headless PyQGIS backend.
    """

    manager = BackendManager(backend_factory)
    atexit.register(manager.close)

    from .vision import VisionServer

    server = VisionServer(
        name=name,
        instructions=(
            "GISMap runs real QGIS Processing algorithms headlessly. Inspection "
            "tools are read-only; analysis tools always write to a new output "
            "path and never overwrite an input dataset. Distance/area/KDE "
            "operations reject geographic CRS inputs unless auto_reproject=True. "
            "Cartography tools produce .qml styles, .qgz projects, .qpt layout "
            "templates and publication PNG/TIFF/PDF/SVG exports. By default, "
            "include a clickable link to each final editable .qgz project beside "
            "its map exports in the reply. Use map_deliverables for every figure."
        ),
    )

    _register_inspection(server, manager)

    def _execute(action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Single backend entry point shared by every M2 tool."""

        try:
            result = manager.get().execute(action, params)
            maps = _map_deliverables(action, result)
            if maps:
                result = {**result, "map_deliverables": maps}
        except BackendError as exc:
            LOGGER.warning("%s failed: %s", action, exc)
            return _error_payload(exc)
        except Exception as exc:  # e.g. QGISEnvironmentError
            LOGGER.warning("%s failed: %s", action, exc)
            if exc.__class__.__name__ == "QGISEnvironmentError":
                code = "QGIS_ENVIRONMENT_ERROR"
            else:
                code = "INTERNAL_ERROR"
            return _error_payload(BackendError(str(exc), code=code))
        return {"ok": True, **result}


    analysis_tools.register_vector(server, _execute)
    analysis_tools.register_geometry(server, _execute)
    analysis_tools.register_overlay(server, _execute)
    analysis_tools.register_join(server, _execute)
    analysis_tools.register_statistics(server, _execute)
    analysis_tools.register_raster(server, _execute)
    analysis_tools.register_processing(server, _execute)
    cartography_tools.register_styles(server, _execute)
    server.render_layout = cartography_tools.register_layout(server, _execute)
    cartography_tools.register_export(server, _execute)
    server.paper_workers = lambda: getattr(manager.get(), "pool_size", 1)
    server._gismap_manager = manager  # type: ignore[attr-defined]
    return server


server = create_server()


def configure_logging() -> None:
    """Send every log record to stderr (never stdout)."""

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point (stdio MCP transport)."""

    configure_logging()
    LOGGER.info("Starting gismap-mcp (stdio transport)")
    if os.environ.get("GISMAP_PREWARM", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }:
        manager = getattr(server, "_gismap_manager", None)
        if manager is not None:
            manager.prewarm()
    # FastMCP.run() is synchronous and reads stdin/writes stdout exclusively for
    # JSON-RPC.  No direct stdout writes are permitted anywhere in this process.
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
