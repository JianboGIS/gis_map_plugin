"""Backend abstraction for GISMap.

``server.py`` must never know whether a request is served by a headless PyQGIS
worker or (in Phase 2) by a live QGIS Desktop bridge.  Every tool therefore goes
through ``QGISBackend.execute(action, params)``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Mapping


class BackendError(RuntimeError):
    """Structured backend failure surfaced to the MCP client.

    ``code`` is a stable, machine-readable identifier (for example
    ``QGIS_NOT_FOUND`` or ``WORKER_TIMEOUT``) so clients can react without
    parsing free-form text.  ``details`` carries JSON-serialisable diagnostics.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "BACKEND_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": self.details}


class QGISBackend(ABC):
    """Abstract execution backend."""

    @abstractmethod
    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Execute *action* with JSON-serialisable *params* and return a dict."""

    @abstractmethod
    def close(self) -> None:
        """Release any resources (subprocesses, sockets, ...)."""

    def __enter__(self) -> "QGISBackend":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        self.close()
