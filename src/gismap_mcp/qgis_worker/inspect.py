"""Structured metadata extraction for vector and raster layers.

Runs inside the PyQGIS worker.  All QGIS imports are function-local so the
module can be imported in the plain project virtualenv (unit tests, linting)
without PyQGIS/DLL side effects.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker import turbo
from gismap_mcp.qgis_worker.loader import load_layer
from gismap_mcp.utils.crs import recommendation_for_layer

MAX_SAMPLE_ROWS = 5


def inspect_dataset(
    path: str,
    *,
    sample_limit: int = MAX_SAMPLE_ROWS,
    profile: str = "off",
    include_invalid_geometry_count: bool = True,
) -> dict[str, Any]:
    """Open *path* read-only and return structured metadata."""

    loaded = load_layer(path)
    layer = loaded.layer
    sample_limit = max(0, min(int(sample_limit), MAX_SAMPLE_ROWS))

    if loaded.layer_type == "vector":
        metadata = _inspect_vector(
            layer, sample_limit, include_invalid_geometry_count, str(loaded.path)
        )
        if profile != "off":
            from .field_semantics import profile_layer
            metadata["profile"] = profile_layer(layer, profile)
    else:
        metadata = _inspect_raster(layer)

    metadata.update(
        {
            "path": str(loaded.path),
            "name": layer.name(),
            "layer_type": loaded.layer_type,
            "source_uri": loaded.source_uri,
            "encoding": loaded.encoding,
        }
    )
    crs = metadata.get("crs") or {}
    recommendation = recommendation_for_layer(
        crs.get("authid"),
        crs.get("is_geographic"),
        metadata.get("bbox_list"),
    )
    metadata["recommended_cgcs2000"] = recommendation
    metadata.pop("bbox_list", None)
    return _json_safe(metadata)


def _inspect_vector(
    layer,
    sample_limit: int,
    include_invalid_count: bool,
    source_path: str | None = None,
) -> dict[str, Any]:
    from qgis.core import QgsWkbTypes

    provider = layer.dataProvider()
    fields = [
        {
            "name": field.name(),
            "type": field.typeName(),
            "type_id": int(field.type()),
            "length": field.length(),
            "precision": field.precision(),
            "alias": field.alias() or None,
        }
        for field in layer.fields()
    ]

    crs = layer.crs()
    bbox = layer.extent()
    bbox_list = [bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum()]
    crs_info = _crs_info(crs)

    geometry_name = QgsWkbTypes.displayString(layer.wkbType())
    geometry_type = QgsWkbTypes.geometryDisplayString(
        QgsWkbTypes.geometryType(layer.wkbType())
    )
    single_type = QgsWkbTypes.isSingleType(layer.wkbType())

    sample_rows = _sample_rows(layer, sample_limit)
    metadata: dict[str, Any] = {
        "geometry_type": geometry_name,
        "geometry_class": geometry_type,
        "has_z": QgsWkbTypes.hasZ(layer.wkbType()),
        "has_m": QgsWkbTypes.hasM(layer.wkbType()),
        "is_single_type": single_type,
        "feature_count": int(layer.featureCount()),
        "fields": fields,
        "field_count": len(fields),
        "sample_rows": sample_rows,
        "bbox": _bbox_dict(bbox, crs_info),
        "bbox_list": bbox_list,
        "crs": crs_info,
        "provider": provider.name() if provider else None,
        "encoding": provider.encoding() if provider else None,
        "invalid_geometry_count": (
            _count_invalid_geometries(layer, source_path)
            if include_invalid_count
            else None
        ),
    }
    return metadata


def _inspect_raster(layer) -> dict[str, Any]:
    from .analysis_qa import _stat_value

    provider = layer.dataProvider()
    width = int(layer.width())
    height = int(layer.height())
    band_count = int(layer.bandCount())
    crs = layer.crs()
    extent = layer.extent()
    bbox_list = [
        extent.xMinimum(),
        extent.yMinimum(),
        extent.xMaximum(),
        extent.yMaximum(),
    ]

    bands = []
    for index in range(1, band_count + 1):
        # IMPORTANT: QgsRasterRenderer.inputBand() takes no args in PyQGIS 3.44.
        # Statistics are optional: requesting them on an all-nodata raster makes
        # GDAL print "Failed to compute statistics" to stderr.  That is safe for
        # the protocol but noisy; we only request when a provider is available
        # and degrade to None without failing inspection.
        stats = None
        try:
            if provider is not None:
                flags = provider.bandStatistics(index)
                if flags is not None and _statistics_available(flags):
                    stats = {
                        "minimum": _finite_or_none(_stat_value(flags, "minimumValue")),
                        "maximum": _finite_or_none(_stat_value(flags, "maximumValue")),
                        "mean": _finite_or_none(_stat_value(flags, "mean")),
                        "std_dev": _finite_or_none(_stat_value(flags, "stdDev")),
                    }
        except Exception:
            stats = None
        bands.append(
            {
                "index": index,
                "data_type": _data_type_name(provider, index),
                "no_data_value": _band_nodata(provider, index),
                "statistics": stats,
            }
        )

    return {
        "band_count": band_count,
        "dimensions": {"width": width, "height": height},
        "bands": bands,
        "pixel_size": {
            "x": _finite_or_none(layer.rasterUnitsPerPixelX()),
            "y": _finite_or_none(layer.rasterUnitsPerPixelY()),
        },
        "bbox": _bbox_dict(extent, _crs_info(crs)),
        "bbox_list": bbox_list,
        "crs": _crs_info(crs),
        "provider": provider.name() if provider else None,
        "invalid_geometry_count": None,
        "sample_rows": [],
    }


def _crs_info(crs) -> dict[str, Any]:
    if crs is None or not crs.isValid():
        return {
            "authid": None,
            "description": None,
            "is_geographic": None,
            "wkt": None,
            "valid": False,
        }
    return {
        "authid": crs.authid() or None,
        "description": crs.description() or None,
        "is_geographic": bool(crs.isGeographic()),
        "wkt": crs.toWkt(),
        "valid": True,
    }


def _bbox_dict(extent, crs_info: dict[str, Any]) -> dict[str, Any]:
    return {
        "min_x": _finite_or_none(extent.xMinimum()),
        "min_y": _finite_or_none(extent.yMinimum()),
        "max_x": _finite_or_none(extent.xMaximum()),
        "max_y": _finite_or_none(extent.yMaximum()),
        "crs_authid": crs_info.get("authid"),
        "is_empty": bool(extent.isEmpty()),
    }


def _sample_rows(layer, limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    rows: list[dict[str, Any]] = []
    field_names = [field.name() for field in layer.fields()]
    from qgis.core import QgsFeatureRequest

    request = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry).setLimit(limit)
    for feature in layer.getFeatures(request):
        values = {}
        for name, value in zip(field_names, feature.attributes()):
            values[name] = _json_safe(value)
        rows.append({"fid": int(feature.id()), "attributes": values})
        if len(rows) >= limit:
            break
    return rows


def _count_invalid_geometries(layer, source_path: str | None = None) -> int:
    if source_path and Path(source_path).suffix.lower() != ".shp":
        fast = turbo.fast_invalid_geometry_count(source_path)
        if fast is not None:
            return fast
    try:

        count = 0
        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if geometry is None or geometry.isNull() or not geometry.isGeosValid():
                count += 1
        return count
    except Exception:
        return -1


def _statistics_available(stats) -> bool:
    """QgsRasterBandStats exposes elementCount, not count(), in QGIS 3.44."""

    for attribute in ("elementCount", "count"):
        value = getattr(stats, attribute, None)
        if value is None:
            continue
        try:
            value = value() if callable(value) else value
            return int(value) > 0
        except Exception:
            return False
    return False


def _data_type_name(provider, band: int) -> str | None:
    """Return the GDAL data type name for a raster band.

    QGIS 3.44's PyQGIS bindings do not expose QgsRaster.DataTypeString, and
    provider.dataType() returns an opaque enum-like object.  The GDAL Python
    bindings are the authoritative source and are already bundled with QGIS.
    """

    try:
        from osgeo import gdal

        dataset_path = provider.dataSourceUri().split("|", 1)[0] if provider else None
        if not dataset_path:
            return None
        gdal.UseExceptions()
        dataset = gdal.Open(dataset_path)
        if dataset is None:
            return None
        try:
            band_obj = dataset.GetRasterBand(int(band))
            return gdal.GetDataTypeName(band_obj.DataType) if band_obj else None
        finally:
            dataset = None
    except Exception:
        return None


def _band_nodata(provider, band: int) -> Any:
    try:
        value = provider.sourceNoDataValue(band) if provider else None
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        return value
    except Exception:
        return None


def _finite_or_none(value: Any) -> Any:
    try:
        if value is None:
            return None
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return None
        return number
    except (TypeError, ValueError):
        return None


def _json_safe(value: Any) -> Any:
    """Convert QGIS/Qt/Python values to strict JSON-compatible types."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}

    # QGIS date/time/datetime and NULL wrappers.
    for method in ("isoformat", "toString"):
        method_obj = getattr(value, method, None)
        if callable(method_obj):
            try:
                return str(method_obj())
            except Exception:
                pass
    if hasattr(value, "isNull") and callable(value.isNull):
        try:
            if value.isNull():
                return None
        except Exception:
            pass
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)
