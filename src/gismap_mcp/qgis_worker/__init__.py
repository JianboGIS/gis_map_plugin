"""PyQGIS worker package.

These modules are imported only inside QGIS' own Python runtime.  Keep imports
from ``qgis`` out of module scope so the files can be inspected/unit-tested in
the project virtualenv without PyQGIS.
"""

from __future__ import annotations
