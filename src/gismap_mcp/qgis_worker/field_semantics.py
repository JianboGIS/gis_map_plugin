"""Pure statistical and semantic profiling for vector layers.

Runs inside the PyQGIS worker (with function-local QGIS imports so unit tests
can import and run in the plain virtualenv without PyQGIS).  Produces strictly
JSON-serializable summary statistics with no raw attribute samples and no style
recommendations.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from .field_semantics_rules import (
    DISTINCT_CAP,
    FULL_SCAN_ROW_LIMIT,
    MAX_SCAN_BUDGET,
    SAMPLE_ROW_LIMIT,
    classify_field,
)

_NUM_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_COMMA_NUM_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d+(?:\.\d+)?$")
_BOOL_TYPES = frozenset({"bool", "boolean"})
_NUMERIC_TYPES = frozenset({
    "int", "integer", "integer64", "int2", "int4", "int8",
    "real", "double", "float", "float4", "float8", "numeric", "decimal",
})


def _qgis_null_sentinel() -> Any:
    try:
        from qgis.core import NULL
    except ImportError:
        return None
    return NULL


def _is_null_value(value: Any, qgis_null: Any) -> bool:
    if value is None:
        return True
    if qgis_null is not None and value is qgis_null:
        return True
    is_null_fn = getattr(value, "isNull", None)
    if callable(is_null_fn):
        try:
            if is_null_fn():
                return True
        except Exception:
            pass
    if qgis_null is not None:
        try:
            if value == qgis_null:
                return True
        except Exception:
            pass
    return False


def _value_to_text(value: Any) -> str:
    to_string = getattr(value, "toString", None)
    if callable(to_string):
        try:
            return str(to_string())
        except Exception:
            pass
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _hash_token(payload: bytes) -> bytes:
    return hashlib.blake2b(payload, digest_size=16).digest()


def _analyze_numeric_text(text: str) -> tuple[bool, bool, bool]:
    """Return (is_numeric_text, has_leading_zero, is_comma_grouped)."""
    if _NUM_TEXT_RE.match(text):
        try:
            val = float(text)
        except ValueError:
            return False, False, False
        if not math.isfinite(val):
            return False, False, False
        return True, bool(_LEADING_ZERO_RE.match(text)), False
    if _COMMA_NUM_RE.match(text):
        try:
            val = float(text.replace(",", ""))
        except ValueError:
            return False, False, False
        return math.isfinite(val), False, True
    return False, False, False


class _FieldAccumulator:
    """Streaming, bounded-memory statistical accumulator for one field."""

    def __init__(
        self, name: str, alias: str | None, type_name: str, numeric: bool
    ) -> None:
        self.name = name
        self.alias = alias or None
        self.type_name = type_name
        self.numeric = bool(numeric)
        self.is_boolean = type_name.strip().lower() in _BOOL_TYPES
        self.non_null_count = 0
        self.null_count = 0
        self.nan_count = 0
        self.inf_count = 0
        self.finite_count = 0
        self.negative_count = 0
        self.zero_count = 0
        self.min_val: int | float | None = None
        self.max_val: int | float | None = None
        self.all_integers = True
        self.numeric_parse_count = 0
        self.leading_zero_count = 0
        self.comma_number_count = 0
        self.max_str_len = 0
        self._distinct_hashes: set[bytes] = set()
        self.distinct_capped = False
        self._prev_num: int | float | None = None
        self._mono_dir: int | None = None  # 1=inc, -1=dec, 0=broken
        self._unit_step = True
        self._pos_match_0 = True
        self._pos_match_1 = True
        self._pos_seen = False

    def _add_distinct(self, key: bytes) -> None:
        if self.distinct_capped:
            return
        digest = _hash_token(key)
        if digest in self._distinct_hashes:
            return
        if len(self._distinct_hashes) >= DISTINCT_CAP:
            self.distinct_capped = True
            return
        self._distinct_hashes.add(digest)

    def _update_numeric(self, num: int | float, row_pos: int | None) -> None:
        if isinstance(num, int):
            is_int = True
            norm_val: int | float = num
        else:
            if math.isnan(num):
                self.nan_count += 1
                self._pos_match_0 = False
                self._pos_match_1 = False
                return
            if math.isinf(num):
                self.inf_count += 1
                self._pos_match_0 = False
                self._pos_match_1 = False
                return
            is_int = num.is_integer()
            norm_val = int(num) if is_int else num
            if not is_int:
                self.all_integers = False

        self.finite_count += 1
        if norm_val < 0:
            self.negative_count += 1
        elif norm_val == 0:
            self.zero_count += 1
        if self.min_val is None or norm_val < self.min_val:
            self.min_val = norm_val
        if self.max_val is None or norm_val > self.max_val:
            self.max_val = norm_val

        key = f"i:{norm_val}".encode() if is_int else f"f:{norm_val!r}".encode()
        self._add_distinct(key)
        self._track_sequence(norm_val, is_int, row_pos)

    def _track_sequence(
        self, norm_val: int | float, is_int: bool, row_pos: int | None
    ) -> None:
        if not is_int or row_pos is None:
            self._pos_match_0 = False
            self._pos_match_1 = False
        else:
            self._pos_seen = True
            if norm_val != row_pos:
                self._pos_match_0 = False
            if norm_val != row_pos + 1:
                self._pos_match_1 = False

        if not is_int:
            self._mono_dir = 0
            self._unit_step = False
            self._prev_num = norm_val
            return
        if self._prev_num is None:
            self._prev_num = norm_val
            return
        if not isinstance(self._prev_num, int):
            self._mono_dir = 0
            self._unit_step = False
            self._prev_num = norm_val
            return
        diff = norm_val - self._prev_num
        if diff == 1:
            if self._mono_dir is None:
                self._mono_dir = 1
            elif self._mono_dir != 1:
                self._mono_dir = 0
                self._unit_step = False
        elif diff == -1:
            if self._mono_dir is None:
                self._mono_dir = -1
            elif self._mono_dir != -1:
                self._mono_dir = 0
                self._unit_step = False
        elif diff > 0:
            self._unit_step = False
            self._mono_dir = 1 if self._mono_dir in (None, 1) else 0
        elif diff < 0:
            self._unit_step = False
            self._mono_dir = -1 if self._mono_dir in (None, -1) else 0
        else:
            self._mono_dir = 0
            self._unit_step = False
        self._prev_num = norm_val

    def observe(
        self, value: Any, qgis_null: Any, *, row_pos: int | None = None
    ) -> None:
        if _is_null_value(value, qgis_null):
            self.null_count += 1
            self._pos_match_0 = False
            self._pos_match_1 = False
            return
        if isinstance(value, bool):
            self.non_null_count += 1
            self._pos_match_0 = False
            self._pos_match_1 = False
            self._add_distinct(b"b:1" if value else b"b:0")
            return
        if self.numeric:
            if isinstance(value, (int, float)):
                self.non_null_count += 1
                self._update_numeric(value, row_pos)
                return
            raw_text = _value_to_text(value).strip()
            try:
                parsed: int | float = int(raw_text)
            except ValueError:
                try:
                    parsed = float(raw_text)
                except ValueError:
                    self.non_null_count += 1
                    self.all_integers = False
                    self._pos_match_0 = False
                    self._pos_match_1 = False
                    return
            self.non_null_count += 1
            self._update_numeric(parsed, row_pos)
            return

        text = _value_to_text(value).strip()
        if not text:
            self.null_count += 1
            return
        self.non_null_count += 1
        if len(text) > self.max_str_len:
            self.max_str_len = len(text)
        self._add_distinct(b"s:" + text.encode("utf-8", errors="replace"))
        is_num, has_lz, is_comma = _analyze_numeric_text(text)
        if is_num:
            self.numeric_parse_count += 1
            if has_lz:
                self.leading_zero_count += 1
            if is_comma:
                self.comma_number_count += 1

    def snapshot(self) -> dict[str, Any]:
        parse_rate = None
        if not self.numeric and not self.is_boolean and self.non_null_count > 0:
            parse_rate = round(self.numeric_parse_count / self.non_null_count, 4)
        is_mono = (
            self.finite_count >= 2
            and self._mono_dir in (1, -1)
            and len(self._distinct_hashes) == min(self.finite_count, DISTINCT_CAP)
        )
        is_step1 = is_mono and self._unit_step
        matches_pos = bool(
            self._pos_seen and (self._pos_match_0 or self._pos_match_1)
        )
        return {
            "name": self.name,
            "alias": self.alias,
            "type_name": self.type_name,
            "numeric": self.numeric,
            "is_boolean": self.is_boolean,
            "non_null_count": self.non_null_count,
            "null_count": self.null_count,
            "nan_count": self.nan_count,
            "inf_count": self.inf_count,
            "finite_count": self.finite_count,
            "negative_count": self.negative_count,
            "zero_count": self.zero_count,
            "min": self.min_val,
            "max": self.max_val,
            "distinct": len(self._distinct_hashes),
            "distinct_capped": self.distinct_capped,
            "all_integers": self.all_integers if self.finite_count > 0 else False,
            "is_strictly_monotonic": is_mono,
            "is_unit_step_sequence": is_step1,
            "matches_row_position": matches_pos,
            "numeric_text_rate": parse_rate,
            "leading_zero_count": self.leading_zero_count,
            "comma_number_count": self.comma_number_count,
            "max_str_len": self.max_str_len,
        }


def _extract_crs_info(layer: Any) -> dict[str, Any]:
    crs = layer.crs() if hasattr(layer, "crs") else None
    if crs is None or (hasattr(crs, "isValid") and not crs.isValid()):
        return {"authid": None, "is_geographic": None, "unit": None}
    authid = crs.authid() or None if hasattr(crs, "authid") else None
    is_geog = bool(crs.isGeographic()) if hasattr(crs, "isGeographic") else None
    unit = None
    if is_geog is True:
        unit = "degrees"
    elif is_geog is False:
        try:
            from qgis.core import QgsUnitTypes

            if crs.mapUnits() == QgsUnitTypes.DistanceMeters:
                unit = "meters"
            elif crs.mapUnits() == QgsUnitTypes.DistanceKilometers:
                unit = "kilometers"
        except ImportError:
            unit = getattr(crs, "unit_name", "meters")
    return {"authid": authid, "is_geographic": is_geog, "unit": unit}


def _extract_field_specs(layer: Any) -> list[tuple[str, str | None, str, bool]]:
    specs: list[tuple[str, str | None, str, bool]] = []
    for fld in layer.fields():
        name = fld.name() if callable(getattr(fld, "name", None)) else str(fld.name)
        alias_attr = getattr(fld, "alias", None)
        alias = alias_attr() if callable(alias_attr) else alias_attr
        tname_attr = getattr(fld, "typeName", None)
        tname = tname_attr() if callable(tname_attr) else str(tname_attr or "Unknown")
        is_num_attr = getattr(fld, "isNumeric", None)
        if callable(is_num_attr):
            is_num = bool(is_num_attr())
        elif is_num_attr is not None:
            is_num = bool(is_num_attr)
        else:
            is_num = tname.strip().lower() in _NUMERIC_TYPES
        specs.append((name, alias or None, tname, is_num))
    return specs


def _build_request() -> Any:
    try:
        from qgis.core import QgsFeatureRequest
    except ImportError:
        return None
    req = QgsFeatureRequest()
    flag_ns = getattr(QgsFeatureRequest, "Flag", QgsFeatureRequest)
    no_geom = getattr(flag_ns, "NoGeometry", QgsFeatureRequest.NoGeometry)
    req.setFlags(no_geom)
    return req


def _iter_features(layer: Any, req: Any) -> Any:
    if req is not None:
        try:
            return layer.getFeatures(req)
        except TypeError:
            pass
    return layer.getFeatures()


def _known_feature_count(layer: Any) -> int | None:
    fc_attr = getattr(layer, "featureCount", None)
    if fc_attr is None:
        return None
    raw = fc_attr() if callable(fc_attr) else fc_attr
    if raw is None:
        return None
    val = int(raw)
    return val if val >= 0 else None


def _endpoint_sample_indices(window: int, count: int) -> set[int]:
    """Return deterministic evenly spaced indices in [0, window - 1] with endpoints."""
    if window <= 0 or count <= 0:
        return set()
    if window == 1 or count == 1:
        return {0}
    k = min(window, max(2, count))
    if k == window:
        return set(range(window))
    return {(i * (window - 1)) // (k - 1) for i in range(k)}


def _scan_known_sample(
    layer: Any,
    req: Any,
    consume: Any,
    mode: str,
    known_count: int,
) -> tuple[str, int, int, int | None, str, bool, list[str]]:
    """Run bounded endpoint-inclusive deterministic sampling for a known count."""
    window = min(known_count, MAX_SCAN_BUDGET)
    raw_target = (
        SAMPLE_ROW_LIMIT
        if mode == "auto"
        else min(SAMPLE_ROW_LIMIT, max(2, window // 4))
    )
    sample_count = min(window - 1, max(2, raw_target))
    sample_indices = _endpoint_sample_indices(window, sample_count)
    rows_iterated = 0
    scanned = 0
    for idx, feat in enumerate(_iter_features(layer, req)):
        rows_iterated += 1
        if idx in sample_indices:
            consume(feat, idx)
            scanned += 1
        if rows_iterated >= window:
            break
    truncated = known_count > MAX_SCAN_BUDGET
    if truncated:
        warnings = [
            f"要素总数({known_count})超过扫描预算({MAX_SCAN_BUDGET})，"
            "仅在预算窗口内等距代表抽样（含首尾行），可能存在尾部截断与顺序偏差"
        ]
        strategy = "bounded_strided"
    elif mode == "sample":
        warnings = [
            "按显式抽样模式执行全表等距代表抽样（含首尾行），统计量为抽样估计值"
        ]
        strategy = "explicit_strided"
    else:
        warnings = ["大表已采用全表等距代表抽样（含首尾行），统计量为抽样估计值"]
        strategy = "strided"
    return (
        "sample",
        scanned,
        rows_iterated,
        known_count,
        strategy,
        truncated,
        warnings,
    )


def _scan_features(
    layer: Any,
    accumulators: list[_FieldAccumulator],
    mode: str,
    known_count: int | None,
) -> tuple[str, int, int, int | None, str, bool, list[str]]:
    """Stream features with NoGeometry using full or representative sampling."""
    req = _build_request()
    qgis_null = _qgis_null_sentinel()
    warnings: list[str] = []
    n_fields = len(accumulators)

    def _consume(feat: Any, row_pos: int) -> None:
        attrs = feat.attributes()
        for idx in range(min(n_fields, len(attrs))):
            accumulators[idx].observe(attrs[idx], qgis_null, row_pos=row_pos)

    if (
        mode == "full"
        or (
            mode == "auto"
            and known_count is not None
            and known_count <= FULL_SCAN_ROW_LIMIT
        )
        or (mode == "sample" and known_count is not None and known_count <= 2)
    ):
        scanned = 0
        for feat in _iter_features(layer, req):
            _consume(feat, scanned)
            scanned += 1
        resolved = scanned if known_count is None else known_count
        if known_count is not None and scanned != known_count:
            warnings.append("图层声明要素数与实际扫描行数不一致，以实际扫描为准")
            resolved = scanned
        if mode == "sample" and resolved <= 2:
            warnings.append("图层要素总数不超过2行，已完整保留首尾行执行全量扫描")
        return "full", scanned, scanned, resolved, "full", False, warnings

    if known_count is not None:
        return _scan_known_sample(layer, req, _consume, mode, known_count)

    # Unknown total feature count: stream up to cap; if exhausted early, scan was full.
    cap = FULL_SCAN_ROW_LIMIT if mode == "auto" else SAMPLE_ROW_LIMIT
    scanned = 0
    rows_iterated = 0
    truncated = False
    for idx, feat in enumerate(_iter_features(layer, req)):
        rows_iterated += 1
        if scanned >= cap:
            truncated = True
            break
        _consume(feat, idx)
        scanned += 1
    if not truncated:
        return (
            "full",
            scanned,
            rows_iterated,
            scanned,
            "full_unknown_count",
            False,
            warnings,
        )
    warnings.append(
        f"图层总要素数未知，按前 {cap} 行上限截断抽样，可能存在顺序偏差"
    )
    return "sample", scanned, rows_iterated, None, "prefix_capped", True, warnings


def profile_layer(layer: Any, *, mode: str = "auto") -> dict[str, Any]:
    """Profile vector layer fields purely statistically without recommendations."""
    if mode not in {"auto", "full", "sample"}:
        raise ValueError(f"Unsupported profiling mode: {mode!r}")
    if layer is None:
        raise ValueError("layer must not be None")
    if hasattr(layer, "isValid") and not layer.isValid():
        raise ValueError("layer is not valid")
    if not hasattr(layer, "fields") or not hasattr(layer, "getFeatures"):
        raise ValueError("profile_layer requires a vector layer")

    specs = _extract_field_specs(layer)
    accumulators = [_FieldAccumulator(*spec) for spec in specs]
    known_count = _known_feature_count(layer)
    crs_info = _extract_crs_info(layer)

    (
        scan,
        rows_scanned,
        rows_iterated,
        feature_count,
        strategy,
        truncated_by_budget,
        layer_warnings,
    ) = _scan_features(layer, accumulators, mode, known_count)
    if rows_scanned == 0:
        layer_warnings.append("图层无有效要素记录")

    field_profiles: list[dict[str, Any]] = []
    unit_groups: dict[str, list[str]] = {}
    domains: dict[str, list[str]] = {}
    for acc in accumulators:
        profile = classify_field(acc.snapshot(), crs_info, scan, rows_scanned)
        field_profiles.append(profile)
        grp = profile.get("unit_group")
        if grp:
            unit_groups.setdefault(grp, []).append(profile["name"])
        dom = profile.get("domain")
        if dom:
            domains.setdefault(dom, []).append(profile["name"])

    return {
        "scan": scan,
        "rows_scanned": int(rows_scanned),
        "feature_count": int(feature_count) if feature_count is not None else None,
        "mode": mode,
        "sampling": {
            "strategy": strategy,
            "rows_iterated": int(rows_iterated),
            "rows_sampled": int(rows_scanned),
            "full_scan_limit": FULL_SCAN_ROW_LIMIT,
            "sample_limit": SAMPLE_ROW_LIMIT,
            "max_scan_budget": MAX_SCAN_BUDGET,
            "distinct_cap": DISTINCT_CAP,
            "feature_count_known": feature_count is not None,
            "truncated_by_budget": bool(truncated_by_budget),
            "precision": "exact" if scan == "full" else "sampled",
        },
        "crs": crs_info,
        "unit_groups": unit_groups,
        "domains": domains,
        "warnings": list(dict.fromkeys(layer_warnings)),
        "fields": field_profiles,
    }
