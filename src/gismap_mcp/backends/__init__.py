"""Pluggable execution backends for GISMap."""

from __future__ import annotations

from .base import BackendError, QGISBackend
from .desktop import DesktopBridgeBackend, HybridQGISBackend, create_backend
from .headless import HeadlessWorkerBackend

__all__ = [
    "BackendError",
    "DesktopBridgeBackend",
    "HeadlessWorkerBackend",
    "HybridQGISBackend",
    "QGISBackend",
    "create_backend",
]
