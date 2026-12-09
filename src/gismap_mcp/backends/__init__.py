"""Pluggable execution backends for GISMap."""

from __future__ import annotations

from .base import BackendError, QGISBackend
from .headless import HeadlessWorkerBackend

__all__ = ["BackendError", "HeadlessWorkerBackend", "QGISBackend"]
