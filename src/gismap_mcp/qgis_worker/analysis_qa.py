"""Measured quality assurance for Phase 11.0 analysis results.

Runs inside the PyQGIS worker.  Every QGIS import is function-local so the
module can be imported (and its pure helpers unit-tested) in the project
virtualenv without PyQGIS/DLL side effects.

The QA layer never repairs, rewrites or opens datasets for writing: it opens
every result read-only, measures feature/geometry/field/raster facts, and
records structured checks.  A dataset that cannot be read becomes an explicit
``error`` check for that result; the remaining results are still measured so
that successful analyses survive a single delivery failure.
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker import analysis_checks as _analysis_checks
from gismap_mcp.qgis_worker.analysis_checks import (
    _check,
    _cross_checks,
    _finite,
    _metrics_checks,
    _raster_checks,
    _safe_int,
    _vector_checks,
)

# Preserve existing imports from this module.
_normalize_authid = _analysis_checks._normalize_authid

_MAX_DISTINCT_VALUES = 500
_MAX_TOP_VALUES = 5

_NUMERIC_TYPE_NAMES = {
    "int",
    "integer",
    "int2",
    "int4",
    "int8",
    "uint",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "longlong",
    "ulonglong",
    "short",
    "double",
    "float",
    "real",
    "decimal",
    "numeric",
}

_MAP_UNIT_SYMBOLS = {
    "meters": "米",
    "metres": "米",
    "meter": "米",
    "metre": "米",
    "feet": "英尺",
    "foot": "英尺",
    "degrees": "度",
    "degree": "度",
}

_AREA_UNIT_SYMBOLS = {
    "米": "平方米",
    "英尺": "平方英尺",
    "度": "平方度",
}

_UNIT_EXACT_NAMES = {
    "pop": "人",
    "population": "人",
    "people": "人",
    "persons": "人",
    "count": "个",
    "num": "个",
    "number": "个",
}

_UNIT_SUFFIXES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("_km2", "_sqkm", "_km²"), "平方千米"),
    (("_m2", "_sqm", "_m²"), "平方米"),
    (("_ha", "_hectare", "_hectares"), "公顷"),
    (("_km", "_kilometer", "_kilometers"), "千米"),
    (("_mm",), "毫米"),
    (("_cm",), "厘米"),
    (("_m", "_meter", "_meters", "_metre", "_metres"), "米"),
    (("_degc", "_celsius", "temp_c", "temperature_c"), "摄氏度"),
    (("_pct", "_percent", "_percentage"), "%"),
    (("_kg",), "千克"),
    (("_pop", "_population"), "人"),
    (("_count", "_cnt", "_num"), "个"),
)


# ---------------------------------------------------------------------------
# Streaming numeric statistics
# ---------------------------------------------------------------------------


class StreamingMedian:
    """Exact online median with two heaps (memory independent of sample size)."""

    __slots__ = ("_high", "_low")

    def __init__(self) -> None:
        self._low: list[float] = []  # max-heap via negation
        self._high: list[float] = []  # min-heap

    def add(self, value: float) -> None:
        if not self._low or value <= -self._low[0]:
            heapq.heappush(self._low, -value)
        else:
            heapq.heappush(self._high, value)
        if len(self._low) > len(self._high) + 1:
            heapq.heappush(self._high, -heapq.heappop(self._low))
        elif len(self._high) > len(self._low):
            heapq.heappush(self._low, -heapq.heappop(self._high))

    def value(self) -> float | None:
        if not self._low:
            return None
        if len(self._low) == len(self._high):
            return (-self._low[0] + self._high[0]) / 2.0
        return -self._low[0]


class NumberAccumulator:
    """Single-pass numeric descriptive statistics for one field."""

    __slots__ = ("_median", "count", "maximum", "minimum", "total", "total_sq")

    def __init__(self) -> None:
        self.count = 0
        self.total = 0.0
        self.total_sq = 0.0
        self.minimum: float | None = None
        self.maximum: float | None = None
        self._median = StreamingMedian()

    def add(self, value: Any) -> bool:
        number = _as_finite_float(value)
        if number is None:
            return False
        self.count += 1
        self.total += number
        self.total_sq += number * number
        if self.minimum is None or number < self.minimum:
            self.minimum = number
        if self.maximum is None or number > self.maximum:
            self.maximum = number
        self._median.add(number)
        return True

    def result(self) -> dict[str, Any]:
        if not self.count:
            return {
                "count": 0,
                "min": None,
                "max": None,
                "mean": None,
                "median": None,
                "std_dev": None,
                "std_dev_kind": "population",
                "sum": None,
            }
        mean = self.total / self.count
        variance = max(0.0, self.total_sq / self.count - mean * mean)
        return {
            "count": self.count,
            "min": self.minimum,
            "max": self.maximum,
            "mean": mean,
            "median": self._median.value(),
            "std_dev": math.sqrt(variance),
            "std_dev_kind": "population",
            "sum": self.total,
        }


def _as_finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def qa_results(
    plan: Mapping[str, Any], results: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Measure every result and derive per-result and cross-result checks."""

    checks: list[dict[str, Any]] = []
    planned_actions = {
        str(step.get("id")): str(step.get("action") or "")
        for step in plan.get("steps") or []
    }
    referenced_fields = _referenced_field_names(plan)

    for warning_index, warning in enumerate(plan.get("warnings") or [], start=1):
        checks.append(
            _check(
                f"plan_warning_{warning_index}",
                "warning",
                str(warning),
                requires_review=False,
            )
        )

    result_qa: list[dict[str, Any]] = []
    for result in results:
        info = _qa_one_result(result, planned_actions, referenced_fields)
        result_qa.append(info)
        checks.extend(info["checks"])

    checks.extend(_cross_checks(plan, results, result_qa, planned_actions))

    primary = result_qa[-1]
    if not primary.get("readable"):
        checks.append(
            _check(
                "primary_result_readable",
                "error",
                f"主结果「{primary['id']}」不可读取，无法作为交付主结果。",
                requires_review=True,
                result_id=primary["id"],
            )
        )
    else:
        checks.append(
            _check(
                "primary_result_readable",
                "pass",
                f"主结果「{primary['id']}」可读取并已完成实测质量检查。",
                requires_review=False,
                result_id=primary["id"],
            )
        )

    return {
        "results": result_qa,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# One result
# ---------------------------------------------------------------------------


def _qa_one_result(
    result: Mapping[str, Any],
    planned_actions: Mapping[str, str],
    referenced_fields: set[str],
) -> dict[str, Any]:
    result_id = str(result["id"])
    path = Path(str(result["path"]))
    info: dict[str, Any] = {
        "id": result_id,
        "action": str(result["action"]),
        "path": str(path),
        "primary": bool(result.get("primary")),
        "path_exists": path.is_file(),
        "readable": False,
        "layer_type": None,
        "error": None,
        "crs": {},
        "feature_count": None,
        "geometry_type": None,
        "geometry": None,
        "fields": [],
        "band_count": None,
        "width": None,
        "height": None,
        "valid_cells": None,
        "valid_fraction": None,
        "bands": [],
        "pixel_size": None,
        "checks": [],
        "warnings": [],
        "issues": [],
        "metrics": result.get("metrics"),
    }
    checks: list[dict[str, Any]] = info["checks"]

    if not info["path_exists"]:
        message = f"结果数据集不存在：{path}"
        info["error"] = message
        checks.append(
            _check(
                "dataset_exists",
                "error",
                message,
                requires_review=True,
                result_id=result_id,
            )
        )
        info["warnings"].append(message)
        info["issues"].append(message)
        return info

    planned_action = planned_actions.get(result_id)
    if planned_action is not None and planned_action != info["action"]:
        message = (
            f"结果动作「{info['action']}」与计划步骤动作「{planned_action}」不一致。"
        )
        checks.append(
            _check(
                "result_action_matches_plan",
                "warning",
                message,
                requires_review=True,
                result_id=result_id,
            )
        )
        info["warnings"].append(message)

    if _read_dataset(path, info, referenced_fields, checks, result_id) is not None:
        return info

    if info["layer_type"] == "vector":
        _vector_checks(result_id, info, checks, referenced_fields)
    elif info["layer_type"] == "raster":
        _raster_checks(result_id, info, checks)
    _metrics_checks(result_id, info, checks)
    for check in checks:
        if check["status"] == "warning" and check["message"] not in info["warnings"]:
            info["warnings"].append(check["message"])
            if not check.get("requires_review"):
                info["issues"].append(check["message"])
    return info


# ---------------------------------------------------------------------------
# Vector measurement
# ---------------------------------------------------------------------------


def _qa_vector(layer, info: dict[str, Any], referenced_fields: set[str]) -> None:
    from qgis.core import QgsWkbTypes

    info["geometry_type"] = QgsWkbTypes.displayString(layer.wkbType())
    geometry_class = int(QgsWkbTypes.geometryType(layer.wkbType()))
    fields = list(layer.fields())
    field_meta: list[dict[str, Any]] = []
    numeric: list[bool] = []
    accumulators: list[Any] = []
    null_counts = [0] * len(fields)
    distinct: list[set[str] | None] = [None] * len(fields)
    counters: list[Counter[str] | None] = [None] * len(fields)
    distinct_truncated = [False] * len(fields)
    invalid_numeric = [0] * len(fields)
    for index, field in enumerate(fields):
        is_numeric = _is_numeric_field(field)
        numeric.append(is_numeric)
        name = field.name()
        field_meta.append(
            {
                "name": name,
                "type": _field_type_name(field),
                "alias": field.alias() or None,
                "length": _safe_int(field.length()),
                "precision": _safe_int(field.precision()),
                "kind": "numeric" if is_numeric else "categorical",
                "unit": infer_field_unit(name),
                "unit_source": "field_suffix" if infer_field_unit(name) else "unknown",
                "null_count": 0,
                "count": 0,
                "statistics": None,
                "distinct": None,
                "distinct_truncated": False,
                "top_values": None,
            }
        )
        if is_numeric:
            accumulators.append(NumberAccumulator())
        else:
            accumulators.append(None)
            distinct[index] = set()
            counters[index] = Counter()

    checked = 0
    null_geometry = 0
    empty_geometry = 0
    invalid_geometry = 0
    total_area = 0.0
    total_length = 0.0
    measure_area = geometry_class == 2
    measure_length = geometry_class == 1

    for feature in layer.getFeatures():
        checked += 1
        _count_attributes(
            feature,
            fields,
            null_counts,
            numeric,
            accumulators,
            invalid_numeric,
            distinct,
            counters,
            distinct_truncated,
        )
        geometry = feature.geometry()
        if geometry is None or geometry.isNull():
            null_geometry += 1
            continue
        if _empty_geometry(geometry):
            empty_geometry += 1
            continue
        try:
            if not geometry.isGeosValid():
                invalid_geometry += 1
        except Exception:
            invalid_geometry += 1
        try:
            if measure_area:
                area = float(geometry.area())
                if math.isfinite(area):
                    total_area += area
            elif measure_length:
                length = float(geometry.length())
                if math.isfinite(length):
                    total_length += length
        except Exception:
            pass

    _summarize_fields(
        field_meta,
        checked,
        null_counts,
        numeric,
        accumulators,
        invalid_numeric,
        distinct,
        distinct_truncated,
        counters,
    )

    crs = info.get("crs") or {}
    map_symbol = _map_unit_symbol(crs.get("map_units"))
    info["feature_count"] = checked
    info["fields"] = field_meta
    info["geometry"] = {
        "checked": checked,
        "null": null_geometry,
        "empty": empty_geometry,
        "invalid": invalid_geometry,
        "total_area": total_area if measure_area else None,
        "area_unit": _AREA_UNIT_SYMBOLS.get(map_symbol or "", "平方地图单位")
        if measure_area
        else None,
        "total_length": total_length if measure_length else None,
        "length_unit": map_symbol if measure_length else None,
    }


def _qa_raster(layer, info: dict[str, Any]) -> None:
    from qgis.core import QgsUnitTypes

    width = int(layer.width())
    height = int(layer.height())
    band_count = int(layer.bandCount())
    crs = layer.crs()
    info["width"] = width
    info["height"] = height
    info["band_count"] = band_count
    info["pixel_size"] = {
        "x": _finite(layer.rasterUnitsPerPixelX()),
        "y": _finite(layer.rasterUnitsPerPixelY()),
        "unit": _map_unit_symbol(QgsUnitTypes.toString(crs.mapUnits()))
        if crs.isValid()
        else None,
    }
    provider = layer.dataProvider()
    total_cells = max(1, width * height)
    bands: list[dict[str, Any]] = []
    primary_valid: int | None = None
    for band_index in range(1, band_count + 1):
        stats = None
        valid_cells: int | None = None
        try:
            if provider is not None:
                flags = provider.bandStatistics(band_index)
                if flags is not None:
                    count = _element_count(flags)
                    if count is not None:
                        valid_cells = count
                        if count > 0:
                            stats = {
                                "min": _finite(_stat_value(flags, "minimumValue")),
                                "max": _finite(_stat_value(flags, "maximumValue")),
                                "mean": _finite(_stat_value(flags, "mean")),
                                "std_dev": _finite(_stat_value(flags, "stdDev")),
                            }
        except Exception:
            stats = None
        if band_index == 1:
            primary_valid = valid_cells
        bands.append(
            {
                "index": band_index,
                "data_type": _raster_data_type(provider, band_index),
                "no_data_value": _band_nodata(provider, band_index),
                "valid_cells": valid_cells,
                "nodata_cells": (total_cells - valid_cells)
                if valid_cells is not None
                else None,
                "statistics": stats,
            }
        )
    info["bands"] = bands
    info["valid_cells"] = primary_valid
    info["valid_fraction"] = (
        round(primary_valid / total_cells, 6) if primary_valid is not None else None
    )
    info["read_probe"] = _raster_read_probe(layer)


def _raster_read_probe(layer) -> dict[str, Any]:
    """Read a small block with GDAL to prove the raster is actually decodable."""

    provider = layer.dataProvider()
    source = provider.dataSourceUri().split("|", 1)[0] if provider else None
    if not source:
        return {"ok": None, "error": "no data source"}
    try:
        from osgeo import gdal

        gdal.UseExceptions()
        dataset = gdal.Open(source)
        if dataset is None:
            return {"ok": False, "error": "GDAL Open returned None"}
        band = dataset.GetRasterBand(1)
        if band is None:
            return {"ok": False, "error": "band 1 is unavailable"}
        width = min(4, int(band.XSize))
        height = min(4, int(band.YSize))
        payload = band.ReadRaster(0, 0, max(1, width), max(1, height))
        dataset = None
        if not payload:
            return {"ok": False, "error": "empty raster block"}
        return {"ok": True, "sample_bytes": len(payload)}
    except Exception as exc:
        return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}


def _crs_info(crs) -> dict[str, Any]:
    if crs is None or not crs.isValid():
        return {
            "authid": None,
            "description": None,
            "is_geographic": None,
            "map_units": None,
            "valid": False,
        }
    map_units = None
    try:
        from qgis.core import QgsUnitTypes

        map_units = QgsUnitTypes.toString(crs.mapUnits())
    except Exception:
        pass
    return {
        "authid": crs.authid() or None,
        "description": crs.description() or None,
        "is_geographic": bool(crs.isGeographic()),
        "map_units": map_units,
        "valid": True,
    }


def _field_type_name(field) -> str | None:
    try:
        return field.typeName() or None
    except Exception:
        return None


def _is_numeric_field(field) -> bool:
    try:
        return bool(field.isNumeric())
    except Exception:
        pass
    try:
        type_name = str(field.typeName() or "").strip().lower()
        if type_name in _NUMERIC_TYPE_NAMES:
            return True
    except Exception:
        pass
    try:
        from qgis.PyQt.QtCore import QVariant

        return field.type() in {
            QVariant.Int,
            QVariant.UInt,
            QVariant.LongLong,
            QVariant.ULongLong,
            QVariant.Double,
        }
    except Exception:
        return False


def _statistics_available(stats) -> bool:
    count = _element_count(stats)
    return count is not None and count > 0


def _stat_value(stats, name: str) -> Any:
    """QGIS 3.44 exposes QgsRasterBandStats fields as attributes, not methods."""

    value = getattr(stats, name, None)
    if value is None:
        return None
    try:
        return value() if callable(value) else value
    except Exception:
        return None


def _element_count(stats) -> int | None:
    for attribute in ("elementCount", "count"):
        value = getattr(stats, attribute, None)
        if value is None:
            continue
        try:
            return int(value() if callable(value) else value)
        except (TypeError, ValueError):
            return None
    return None


def _raster_data_type(provider, band: int) -> str | None:
    try:
        from osgeo import gdal

        source = provider.dataSourceUri().split("|", 1)[0] if provider else None
        if not source:
            return None
        gdal.UseExceptions()
        dataset = gdal.Open(source)
        if dataset is None:
            return None
        band_obj = dataset.GetRasterBand(int(band))
        name = gdal.GetDataTypeName(band_obj.DataType) if band_obj else None
        dataset = None
        return name
    except Exception:
        return None


def _band_nodata(provider, band: int) -> Any:
    try:
        value = provider.sourceNoDataValue(band) if provider else None
        if value is None:
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    except Exception:
        return None


def _is_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    is_null = getattr(value, "isNull", None)
    if callable(is_null):
        try:
            return bool(is_null())
        except Exception:
            return False
    return False


def _category_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return str(int(value))
    return str(value)


def _referenced_field_names(plan: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()
    for step in plan.get("steps") or []:
        _collect_strings(step.get("params"), names)
    return names


def _collect_strings(value: Any, sink: set[str]) -> None:
    if isinstance(value, str):
        sink.add(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            _collect_strings(item, sink)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _collect_strings(item, sink)


def _map_unit_symbol(map_units: Any) -> str | None:
    if not isinstance(map_units, str):
        return None
    return _MAP_UNIT_SYMBOLS.get(map_units.strip().lower())


def infer_field_unit(name: str) -> str | None:
    if not isinstance(name, str):
        return None
    lower = name.strip().lower()
    if not lower:
        return None
    if lower in _UNIT_EXACT_NAMES:
        return _UNIT_EXACT_NAMES[lower]
    for suffixes, unit in _UNIT_SUFFIXES:
        if any(lower.endswith(suffix) for suffix in suffixes):
            return unit
    return None


def _read_dataset(path, info, referenced_fields, checks, result_id):
    try:
        from gismap_mcp.qgis_worker.loader import load_layer

        loaded = load_layer(path)
        layer = loaded.layer
        info["layer_type"] = loaded.layer_type
        info["crs"] = _crs_info(layer.crs())
        if loaded.layer_type == "vector":
            _qa_vector(layer, info, referenced_fields)
        else:
            _qa_raster(layer, info)
        info["readable"] = True
        checks.append(
            _check(
                "dataset_readable",
                "pass",
                f"数据集可读取：{path.name}（{info['layer_type']}）。",
                requires_review=False,
                result_id=result_id,
            )
        )
    except Exception as exc:  # noqa: BLE001 - one bad result must not hide others
        message = f"数据集无法读取（{exc.__class__.__name__}）：{exc}"
        info["readable"] = False
        info["error"] = message
        checks.append(
            _check(
                "dataset_readable",
                "error",
                message,
                requires_review=True,
                result_id=result_id,
            )
        )
        info["warnings"].append(message)
        info["issues"].append(message)
        return info
    return None


def _count_attributes(
    feature,
    fields,
    null_counts,
    numeric,
    accumulators,
    invalid_numeric,
    distinct,
    counters,
    distinct_truncated,
):
    attributes = feature.attributes()
    for index in range(len(fields)):
        value = attributes[index] if index < len(attributes) else None
        if _is_null(value):
            null_counts[index] += 1
            continue
        if numeric[index]:
            if accumulators[index].add(value):
                pass
            else:
                invalid_numeric[index] += 1
        else:
            text = _category_text(value)
            known = distinct[index]
            if known is not None and text in known:
                counters[index][text] += 1
            elif known is not None and len(known) < _MAX_DISTINCT_VALUES:
                known.add(text)
                counters[index][text] += 1
            else:
                if known is not None:
                    distinct_truncated[index] = True
                if counters[index] is not None:
                    counters[index][text] += 1


def _summarize_fields(
    field_meta,
    checked,
    null_counts,
    numeric,
    accumulators,
    invalid_numeric,
    distinct,
    distinct_truncated,
    counters,
):
    for index, meta in enumerate(field_meta):
        meta["count"] = checked - null_counts[index]
        meta["null_count"] = null_counts[index]
        if numeric[index]:
            stats = accumulators[index].result()
            stats["invalid_values"] = invalid_numeric[index]
            meta["statistics"] = stats
        else:
            meta["distinct"] = len(distinct[index] or ())
            meta["distinct_truncated"] = bool(distinct_truncated[index])
            top = (counters[index] or Counter()).most_common(_MAX_TOP_VALUES)
            meta["top_values"] = [
                {
                    "value": value,
                    "count": count,
                    "fraction": round(count / meta["count"], 6)
                    if meta["count"]
                    else None,
                }
                for value, count in top
            ]


def _empty_geometry(geometry) -> bool:
    try:
        return bool(geometry.isEmpty())
    except Exception:
        return True
