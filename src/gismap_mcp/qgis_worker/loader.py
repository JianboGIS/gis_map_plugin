"""Unified vector/raster loader for the PyQGIS worker.

Loading is strictly read-only.  No function here writes to, repairs in place, or
overwrites a user's source dataset.
"""

from __future__ import annotations

import codecs
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VECTOR_EXTENSIONS = {
    ".shp",
    ".gpkg",
    ".geojson",
    ".json",
    ".kml",
    ".csv",
    ".gdb",
    ".gml",
    ".fgb",
    ".tab",
    ".mif",
    ".map",
    ".sqlite",
    ".db",
}
RASTER_EXTENSIONS = {".tif", ".tiff", ".img", ".vrt", ".jp2", ".asc", ".nc"}


class LayerLoadError(RuntimeError):
    """Raised when QGIS cannot open a dataset."""


@dataclass(frozen=True)
class LoadedLayer:
    layer: Any
    path: Path
    layer_type: str
    source_uri: str
    encoding: str | None = None


def classify_extension(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in RASTER_EXTENSIONS:
        return "raster"
    if suffix in VECTOR_EXTENSIONS:
        return "vector"
    raise LayerLoadError(
        f"Unsupported layer extension '{suffix or '<none>'}'. "
        f"Supported vector: {', '.join(sorted(VECTOR_EXTENSIONS))}; "
        f"supported raster: {', '.join(sorted(RASTER_EXTENSIONS))}."
    )


def read_cpg(path: Path) -> str | None:
    """Read the ESRI ``.cpg`` codepage file next to a shapefile."""

    lower = path.with_suffix(".cpg")
    upper = path.with_suffix(".CPG")
    if not lower.exists() and not upper.exists():
        return None
    actual = lower if lower.exists() else upper
    try:
        raw = actual.read_bytes()
    except OSError:
        return None
    text = raw.decode("ascii", errors="ignore").strip()
    return text or None


def normalize_encoding(cpg_value: str | None) -> str | None:
    """Map ESRI codepage labels to codecs QGIS/GDAL understand."""

    if not cpg_value:
        return None
    label = cpg_value.strip().strip('"').strip("'")
    if not label:
        return None
    upper = label.upper().replace("_", "").replace("-", "")
    aliases = {
        "UTF8": "UTF-8",
        "65001": "UTF-8",
        "936": "GB18030",
        "CP936": "GB18030",
        "GBK": "GB18030",
        "GB2312": "GB18030",
        "GB18030": "GB18030",
        "ANSI": "GB18030",
        "BIG5": "BIG5",
        "CP950": "BIG5",
    }
    if upper in aliases:
        return aliases[upper]

    candidate = (
        "cp" + upper[2:] if upper.startswith("CP") and upper[2:].isdigit() else label
    )
    try:
        codecs.lookup(candidate)
    except LookupError:
        return None
    return candidate


def _read_dbf_bytes(path: Path, limit: int = 256 * 1024) -> bytes:
    try:
        with path.with_suffix(".dbf").open("rb") as handle:
            return handle.read(limit)
    except OSError:
        return b""


def _dbf_text_payload(data: bytes) -> bytes:
    """Extract record text from a dBASE III file.

    Decoding the raw header is unreliable because field descriptors contain
    binary.  We read the header lengths and return only the record region.
    """

    if len(data) < 33:
        return b""
    header_length = int.from_bytes(data[8:10], "little")
    record_count = int.from_bytes(data[4:8], "little")
    record_length = int.from_bytes(data[10:12], "little")
    if header_length <= 0 or record_length <= 0 or record_count <= 0:
        return b""
    end = header_length + record_count * record_length
    return data[header_length:end]


def detect_legacy_shp_encoding(path: Path) -> str | None:
    """Best-effort encoding probe for legacy shapefiles without a ``.cpg``.

    Returns ``"GB18030"`` when the DBF record text is valid GB18030 but not
    valid UTF-8, otherwise ``None`` (let GDAL use its default/UTF-8 handling).
    """

    data = _read_dbf_bytes(path)
    if not data:
        return None
    payload = _dbf_text_payload(data)
    if not payload:
        return None
    if not any(byte >= 0x80 for byte in payload):
        return None
    try:
        payload.decode("utf-8")
        return "UTF-8"
    except UnicodeDecodeError:
        pass
    try:
        payload.decode("gb18030")
        return "GB18030"
    except UnicodeDecodeError:
        return None


def shapefile_encoding(path: Path) -> str | None:
    """Determine the explicit encoding for a shapefile.

    An existing ``.cpg`` wins; without one the DBF records are probed so legacy
    GBK/GB18030 data is not silently decoded as UTF-8.
    """

    if path.suffix.lower() != ".shp":
        return None
    return normalize_encoding(read_cpg(path)) or detect_legacy_shp_encoding(path)


def build_uri(path: Path, encoding: str | None = None) -> str:
    """Build a QGIS data source URI for a filesystem dataset."""

    uri = str(path)
    if encoding:
        uri = f"{uri}|encoding={encoding}"
    return uri


def _load_vector(path: Path, encoding: str | None):
    from qgis.core import QgsVectorLayer

    # NOTE (QGIS 3.44 / Windows): OGR shapefile URIs such as
    # "<path>.shp|encoding=GB18030" are rejected as invalid by QgsVectorLayer,
    # even though GDAL understands the option.  Open the plain path, then use
    # setProviderEncoding() to re-decode the DBF reliably.
    layer = QgsVectorLayer(str(path), path.stem, "ogr")
    if not layer.isValid():
        provider = layer.dataProvider()
        detail = provider.error().message() if provider else "invalid layer"
        raise LayerLoadError(
            f"Could not open vector layer {path}: {detail or 'unknown error'}"
        )

    if encoding:
        current = (
            layer.dataProvider().encoding() if layer.dataProvider() else ""
        ) or ""
        if current.upper() != encoding.upper():
            try:
                layer.setProviderEncoding(encoding)
            except Exception as exc:
                raise LayerLoadError(
                    f"Could not apply encoding {encoding} to {path}: {exc}"
                ) from exc
            if not layer.isValid():
                raise LayerLoadError(
                    f"Layer became invalid after applying encoding {encoding}: {path}"
                )
    return layer


def _load_raster(path: Path):
    from qgis.core import QgsRasterLayer

    layer = QgsRasterLayer(str(path), path.stem, "gdal")
    if not layer.isValid():
        provider = layer.dataProvider()
        detail = provider.error().message() if provider else "invalid layer"
        raise LayerLoadError(
            f"Could not open raster layer {path}: {detail or 'unknown error'}"
        )
    return layer


def load_layer(
    path: str | os.PathLike[str], *, layer_name: str | None = None
) -> LoadedLayer:
    """Load a vector or raster layer read-only."""

    resolved = Path(path).expanduser()
    if not resolved.exists():
        raise LayerLoadError(f"Layer path does not exist: {resolved}")
    resolved = resolved.resolve()
    layer_type = classify_extension(resolved)

    if layer_type == "vector":
        encoding = shapefile_encoding(resolved)
        layer = _load_vector(resolved, encoding)
        if layer_name:
            layer.setName(layer_name)
        provider = layer.dataProvider()
        return LoadedLayer(
            layer=layer,
            path=resolved,
            layer_type="vector",
            source_uri=layer.source(),
            encoding=(provider.encoding() if provider else None) or encoding,
        )

    layer = _load_raster(resolved)
    if layer_name:
        layer.setName(layer_name)
    return LoadedLayer(
        layer=layer,
        path=resolved,
        layer_type="raster",
        source_uri=layer.source(),
        encoding=None,
    )
