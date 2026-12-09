"""Filesystem locations used by the MCP server and the PyQGIS worker."""

from __future__ import annotations

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
QGIS_WORKER_DIR = PACKAGE_ROOT / "qgis_worker"
WORKER_RUNNER = QGIS_WORKER_DIR / "runner.py"
CRS_ZONE_TEMPLATE = TEMPLATES_DIR / "crs_zones.json"
