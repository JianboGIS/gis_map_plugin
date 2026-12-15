"""Rule-based cartographic style prediction from layer semantic profiles.

Pure-Python module (no PyQGIS imports) consumed by ``auto_map.py`` and unit
tests. All emitted ``style`` dicts strictly conform to ``styling_validation``
and existing ``style_layer`` renderers/palettes.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

SUPPORTED_GEOMETRIES = ("polygon", "point", "line")

_GEOMETRY_ALIASES = {
    "polygon": "polygon",
    "multipolygon": "polygon",
    "polygonz": "polygon",
    "point": "point",
    "multipoint": "point",
    "pointz": "point",
    "line": "line",
    "linestring": "line",
    "multilinestring": "line",
    "linestringz": "line",
}

_HARD_EXCLUDED_ROLES = {
    "identifier": (
        "系统标识/主键字段（role=identifier），仅作记录标识，"
        "不用于专题分级或设色。"
    ),
    "code": (
        "编码/区划代码字段（role=code），数值大小不代表真实数量级，"
        "禁止直接做连续分级。"
    ),
    "constant": (
        "常量字段（role=constant，仅单一有效取值），无空间分异，"
        "不适合制图展示。"
    ),
    "empty": "空字段（role=empty），所有要素均为空值，无可用观测数据。",
    "sequence": (
        "流水号/序号字段（role=sequence），仅反映顺序排列"
        "而非空间属性差异。"
    ),
    "numeric_text": (
        "数字文本字段（role=numeric_text），不进行静默强制类型转换；"
        "如需数值分级请先显式转为数值列。"
    ),
}

_SHARE_RE = re.compile(
    r"占比|比重|份额|百分比|百分率|覆盖率|占有率|比例(?!尺)|"
    r"(?<![a-z0-9_])(?:share|pct|percent|percentage|proportion|"
    r"prop|coverage|fraction|rate)(?![a-z0-9_])",
    re.I,
)
_RATIO_CENTER1_RE = re.compile(
    r"比值|倍数|倍率|区位熵|指数比|相对比|"
    r"(?<![a-z0-9_])(?:ratio|fold|lq|odds|relative|rel)(?![a-z0-9_])",
    re.I,
)
_SHARE_UNITS = frozenset({"%", "％", "‰", "百分比", "占比", "share", "percent"})
_GENERIC_NAME_RE = re.compile(
    r"^(?:[a-z]|v\d+|col_?\d+|field_?\d+|val(?:ue)?_?\d*|attr_?\d*)$",
    re.I,
)

_UNITS = {
    "mu": "亩",
    "亩": "亩",
    "ha": "ha",
    "公顷": "ha",
    "km2": "km²",
    "km²": "km²",
    "m2": "m²",
    "m²": "m²",
    "元": "元",
    "人": "人",
    "万元": "万元",
    "亿元": "亿元",
    "万人": "万人",
}
_UNIT_SUFFIX_RE = re.compile(
    r"(?:_|[（( ]|(?<=[\u4e00-\u9fff]))("
    + "|".join(re.escape(k) for k in _UNITS)
    + r")[）)]?$",
    re.I,
)

_INTENT_PATTERNS = {
    "ranked": re.compile(
        r"排序|排名|排行|前\s*\d+|构成|结构|堆叠|rank|top\s*\d+|stacked|composition",
        re.I,
    ),
    "bivariate": re.compile(
        r"双变量|协同|关系|耦合|联合|bivariate|joint|correlation", re.I
    ),
    "categorized": re.compile(
        r"分类|类别|类型|分区|土地利用|种植|categor|zoning|class|type", re.I
    ),
    "diverging": re.compile(
        r"发散|增减|变化|增长|异常|差值|净|diverg|change|growth|anomaly|diff", re.I
    ),
    "ratio": re.compile(r"比值|倍数|区位熵|ratio|fold|lq", re.I),
    "share": re.compile(
        r"占比|比重|份额|百分比|share|pct|percent|proportion", re.I
    ),
    "density": re.compile(r"密度|人均|强度|density|per_capita", re.I),
    "heatmap": re.compile(r"热力图?|核密度|heatmap|kde", re.I),
    "hotspot_stat": re.compile(r"热点|冷热点|聚集统计|hotspot", re.I),
    "graduated": re.compile(r"分级|设色|choropleth|graduated", re.I),
    "area": re.compile(r"面积|周长|长度|area|perimeter|length", re.I),
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _normalize_geometry(geometry: str) -> str:
    if not isinstance(geometry, str) or not geometry.strip():
        raise ValueError("geometry must be one of 'polygon', 'point', or 'line'")
    key = geometry.strip().lower()
    if key in _GEOMETRY_ALIASES:
        return _GEOMETRY_ALIASES[key]
    raise ValueError(
        f"Unsupported geometry {geometry!r}; expected polygon, point, or line"
    )


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _parse_intent(request: str) -> dict[str, bool]:
    text = request or ""
    return {name: bool(pat.search(text)) for name, pat in _INTENT_PATTERNS.items()}


def _matches_request(field_name: str, request: str) -> bool:
    if not request or not field_name:
        return False
    escaped = re.escape(field_name)
    if re.search(
        r"(?<![0-9A-Za-z_])" + escaped + r"(?![0-9A-Za-z_])", request, re.I
    ):
        return True
    if _CJK_RE.search(field_name) and field_name in request:
        return True
    tokens = [t for t in re.split(r"[_\-\s]+", field_name.lower()) if len(t) >= 3]
    req_low = request.lower()
    return len(tokens) >= 2 and any(tok in req_low for tok in tokens)


def _canonical_unit(field: Mapping[str, Any]) -> str | None:
    unit = field.get("unit")
    if isinstance(unit, str) and unit.strip():
        raw = unit.strip()
        return _UNITS.get(raw.lower(), raw)
    match = _UNIT_SUFFIX_RE.search(str(field.get("name") or ""))
    if match:
        return _UNITS.get(match.group(1).lower(), match.group(1))
    return None


def _classify_ratio_subtype(field: Mapping[str, Any], request: str) -> str:
    name = str(field.get("name") or "")
    unit = str(field.get("unit") or "").strip().lower()
    fmin = _finite_number(field.get("min"))
    fmax = _finite_number(field.get("max"))
    if _SHARE_RE.search(name) or unit in _SHARE_UNITS:
        return "share"
    if _RATIO_CENTER1_RE.search(name):
        if fmin is not None and fmax is not None and 0.0 <= fmin and fmax <= 1.0:
            if not re.search(r"比值|倍数|区位熵|fold|lq|relative", name, re.I):
                return "share"
        return "ratio_1"
    if fmin is not None and fmax is not None:
        if 0.0 <= fmin and fmax <= 1.0:
            return "share"
        if fmin > 0.0 and fmin < 1.0 < fmax:
            return "ratio_1"
    has_ratio = bool(_INTENT_PATTERNS["ratio"].search(request))
    has_share = bool(_INTENT_PATTERNS["share"].search(request))
    if has_ratio and not has_share:
        return "ratio_1"
    return "share"


def _effective_classes(distinct: int, default_count: int = 5) -> int:
    if distinct <= 1:
        return 2
    return min(default_count, max(2, distinct))


def _maybe_zh_number_format(field: Mapping[str, Any], request: str) -> str | None:
    fmin = _finite_number(field.get("min"))
    fmax = _finite_number(field.get("max"))
    mag = max((abs(v) for v in (fmin, fmax) if v is not None), default=0.0)
    if mag < 10_000.0:
        return None
    name = str(field.get("name") or "")
    unit = str(field.get("unit") or "")
    if _CJK_RE.search(request) or _CJK_RE.search(name) or _CJK_RE.search(unit):
        return "zh"
    return None


def _detect_ranked_group(
    fields: Sequence[Mapping[str, Any]],
    geometry: str,
    request: str,
) -> dict[str, Any] | None:
    if geometry != "polygon":
        return None
    by_unit: dict[str, list[str]] = {}
    totals_by_unit: dict[str, list[str]] = {}
    skip_roles = {
        "identifier",
        "code",
        "empty",
        "sequence",
        "numeric_text",
        "error",
        "text",
        "category",
    }
    t_pat = re.compile(r"合计|总量|总面积|总计|^total(?:_|$)|^sum(?:_|$)", re.I)
    for raw in fields:
        name = str(raw.get("name") or "")
        role = str(raw.get("role") or "").strip().lower()
        if not name or role in skip_roles or not raw.get("numeric"):
            continue
        if not raw.get("eligible") and role != "constant":
            continue
        unit = _canonical_unit(raw)
        if not unit:
            continue
        fmin = _finite_number(raw.get("min"))
        if fmin is not None and fmin < 0:
            continue
        if t_pat.search(name):
            totals_by_unit.setdefault(unit, []).append(name)
        else:
            by_unit.setdefault(unit, []).append(name)
    for unit, comp_names in by_unit.items():
        if len(comp_names) == 3:
            total_names = totals_by_unit.get(unit, [])
            return {
                "unit": unit,
                "components": comp_names,
                "total_field": total_names[0] if len(total_names) == 1 else None,
                "requested": bool(_INTENT_PATTERNS["ranked"].search(request)),
            }
    return None


def _evaluate_special_role(
    raw: Mapping[str, Any],
    name: str,
    role: str,
    geometry: str,
    explicit: bool,
    intents: Mapping[str, bool],
) -> tuple[dict[str, Any] | None, dict[str, str] | None, list[str]]:
    numeric = bool(raw.get("numeric", False))
    eligible = bool(raw.get("eligible", False))
    distinct = int(raw.get("distinct") or 0)
    warnings: list[str] = []

    if role in _HARD_EXCLUDED_ROLES:
        reason = _HARD_EXCLUDED_ROLES[role]
        if role == "numeric_text":
            warnings.append(
                f"字段 '{name}' 为数字文本（numeric_text），"
                "不会静默强转为数值；如需分级请先转为数值列。"
            )
        elif explicit:
            warnings.append(
                f"请求提及字段 '{name}'（{role}），"
                f"但该字段不可作为专题分级依据：{reason}"
            )
        return None, {"field": name, "reason": reason}, warnings

    if role == "error":
        warnings.append(
            f"字段 '{name}' 为误差/不确定性指标（role=error），"
            "默认不作为主专题指标，仅建议用于不确定性核查。"
        )
        if not (explicit and numeric and eligible):
            return (
                None,
                {
                    "field": name,
                    "reason": "误差/不确定性字段（role=error），"
                    "默认排除以免误作主专题分级。",
                },
                warnings,
            )
        rec = {
            "field": name,
            "role": role,
            "confidence": 0.52,
            "why": (
                f"用户显式请求误差字段 '{name}'，"
                "按不确定性指标生成分级样式（需结合主指标解读）。"
            ),
            "subkind": "error",
        }
        return rec, None, warnings

    if role == "geographic_measure":
        if not (explicit or intents["area"]) or not (numeric and eligible):
            return (
                None,
                {
                    "field": name,
                    "reason": "几何量测字段（role=geographic_measure），"
                    "默认优先采用专题属性列而非几何面积/长度。",
                },
                warnings,
            )
        if geometry == "polygon":
            warnings.append(
                f"字段 '{name}' 为多边形几何量测值，直接分级仅反映图斑大小分布。"
            )
        rec = {
            "field": name,
            "role": role,
            "confidence": 0.68 if explicit else 0.58,
            "why": f"按请求匹配几何量测字段 '{name}' 进行顺序分级。",
            "subkind": "sequential",
        }
        return rec, None, warnings

    if role == "text":
        return (
            None,
            {
                "field": name,
                "reason": (
                    f"文本描述字段（role=text，共 {distinct} 个取值），"
                    "适合用于地图标注或名称关联，不用于设色。"
                ),
            },
            warnings,
        )

    if role == "category":
        return _evaluate_category_role(
            name, role, distinct, explicit, intents, warnings
        )

    return _evaluate_total_role(
        name, role, geometry, numeric, eligible, explicit, warnings
    )


def _evaluate_category_role(
    name: str,
    role: str,
    distinct: int,
    explicit: bool,
    intents: Mapping[str, bool],
    warnings: list[str],
) -> tuple[dict[str, Any] | None, dict[str, str] | None, list[str]]:
    if distinct < 2:
        return (
            None,
            {"field": name, "reason": "分类字段有效类别少于 2 个，无法区分空间类别。"},
            warnings,
        )
    if distinct > 20:
        warnings.append(
            f"分类字段 '{name}' 含 {distinct} 个类别，超过 20 类难以通过色彩清晰区分。"
        )
        return (
            None,
            {
                "field": name,
                "reason": f"分类字段取值过多（{distinct} 类 > 20），"
                "建议合并类别后再制图。",
            },
            warnings,
        )
    if distinct > 12:
        warnings.append(
            f"分类字段 '{name}' 含 {distinct} 个类别（> 12），"
            "色板将循环复用颜色，建议精简合并。"
        )
    base = 0.77 if distinct <= 8 else (0.71 if distinct <= 12 else 0.58)
    cat_boost = 0.18 if intents["categorized"] else 0.0
    score = base + cat_boost + (0.14 if explicit else 0.0)
    rec = {
        "field": name,
        "role": role,
        "confidence": round(min(0.96, score), 3),
        "why": (
            f"分类字段 '{name}' 含 {distinct} 个离散类别，"
            "适合采用色盲友好分类设色。"
        ),
        "subkind": "categorical",
    }
    return rec, None, warnings


def _evaluate_total_role(
    name: str,
    role: str,
    geometry: str,
    numeric: bool,
    eligible: bool,
    explicit: bool,
    warnings: list[str],
) -> tuple[dict[str, Any] | None, dict[str, str] | None, list[str]]:
    if geometry == "polygon":
        warnings.append(
            f"字段 '{name}' 为总量指标（role=total），直接用于面域分级设色"
            "易受行政区面积或基数大小偏差影响，建议归一化为密度或占比后再分级。"
        )
        if not (explicit and numeric and eligible):
            return (
                None,
                {
                    "field": name,
                    "reason": (
                        "总量字段（role=total）未归一化，默认不直接生成面域分级；"
                        "建议转为密度/占比或用于 ranked 构成图。"
                    ),
                },
                warnings,
            )
        rec = {
            "field": name,
            "role": role,
            "confidence": 0.64,
            "why": (
                f"按请求显式选用总量字段 '{name}' 分级，"
                "但仍建议结合面积或人口归一化解读。"
            ),
            "subkind": "sequential",
        }
        return rec, None, warnings

    warnings.append(
        f"字段 '{name}' 为总量指标（role=total），建议结合基数归一化解释绝对规模差异。"
    )
    if not (numeric and eligible):
        return (
            None,
            {
                "field": name,
                "reason": "总量字段当前不满足数值分级条件（eligible=false）。",
            },
            warnings,
        )
    score = 0.72 + (0.14 if explicit else 0.0)
    rec = {
        "field": name,
        "role": role,
        "confidence": round(min(0.92, score), 3),
        "why": (
            f"非面域图层上的总量字段 '{name}' 可反映点/线规模，"
            "同时提示按需归一化。"
        ),
        "subkind": "sequential",
    }
    return rec, None, warnings


def _score_ratio_or_change(
    raw: Mapping[str, Any],
    name: str,
    role: str,
    request: str,
    intents: Mapping[str, bool],
    warnings: list[str],
) -> tuple[float, str, str]:
    fmin = _finite_number(raw.get("min"))
    fmax = _finite_number(raw.get("max"))
    if role == "change":
        if fmin is not None and fmax is not None and not (fmin < 0.0 < fmax):
            score = 0.72
            warnings.append(
                f"变化量字段 '{name}' 范围为 [{fmin:g}, {fmax:g}]（未跨越 0），"
                "已保留发散中心 center=0，必要时可改用顺序色带。"
            )
            why = (
                f"变化量/增长率字段 '{name}' 采用以 0 为中心的发散色带，"
                "但当前样本呈单侧分布。"
            )
        else:
            score = 0.85
            why = (
                f"变化量/增长率字段 '{name}' 跨越 0 值，"
                "采用以 0 为中心的发散色带区分正负增减。"
            )
        if intents["diverging"]:
            score += 0.13
        return score, why, "diverging_0"

    subkind = _classify_ratio_subtype(raw, request)
    if subkind == "ratio_1":
        if fmin is not None and fmax is not None and not (0.0 < fmin < 1.0 < fmax):
            score = 0.70
            if fmin <= 0.0:
                warnings.append(
                    f"比值字段 '{name}' 存在非正值（min={fmin:g}），"
                    "以 center=1 作比值发散时需核对定义域。"
                )
            why = (
                f"比值字段 '{name}' 采用以 1 为中心的发散色带"
                "（当前分布偏离双侧）。"
            )
        else:
            score = 0.84
            why = (
                f"比值字段 '{name}' 以 1 为中性基准，"
                "采用 center=1 的比值发散色带。"
            )
        if intents["ratio"]:
            score += 0.13
        return score, why, "ratio_1"

    score = 0.82 + (0.13 if intents["share"] else 0.0)
    why = (
        f"占比/比例字段 '{name}' 属于 0–100% 顺序尺度，"
        "采用顺序色带（不以 1 作为发散中心）。"
    )
    return score, why, "share"


def _evaluate_numeric_thematic(
    raw: Mapping[str, Any],
    name: str,
    role: str,
    feature_count: int,
    request: str,
    explicit: bool,
    intents: Mapping[str, bool],
) -> tuple[dict[str, Any] | None, dict[str, str] | None, list[str]]:
    numeric = bool(raw.get("numeric", False))
    eligible = bool(raw.get("eligible", False))
    distinct = int(raw.get("distinct") or 0)
    null_count = int(raw.get("null_count") or 0)
    warnings: list[str] = []

    if role not in ("density", "ratio", "change", "continuous"):
        return (
            None,
            {"field": name, "reason": f"未识别语义角色 '{role}'，已安全降权排除。"},
            warnings,
        )
    if not (numeric and eligible):
        return (
            None,
            {
                "field": name,
                "reason": (
                    f"字段 '{name}'（{role}）不满足自动数值分级条件"
                    f"（numeric={numeric}, eligible={eligible}）。"
                ),
            },
            warnings,
        )

    subkind = "sequential"
    if role == "density":
        boost = 0.11 if intents["density"] else 0.0
        score = 0.86 + boost
        why = (
            f"密度/强度指标 '{name}' 已完成尺度归一化，"
            "最适合采用顺序色带进行分级设色。"
        )
    elif role in ("change", "ratio"):
        score, why, subkind = _score_ratio_or_change(
            raw, name, role, request, intents, warnings
        )
    else:
        score = 0.76 + (0.08 if intents["graduated"] else 0.0)
        why = f"连续数值字段 '{name}' 适合采用顺序色带进行分级设色。"
        if _GENERIC_NAME_RE.match(name) or (distinct <= 4 and feature_count <= 6):
            score -= 0.18
            why = (
                f"字段 '{name}' 命名较为泛化或样本区分度有限（{distinct} 个值），"
                "需人工确认后再自动选用。"
            )

    if explicit:
        score += 0.12
    if feature_count > 0 and (null_count / feature_count) > 0.30:
        score -= 0.12
        warnings.append(
            f"字段 '{name}' 缺失率较高（{null_count}/{feature_count}），"
            "自动制图置信度已下调。"
        )
    if distinct < 4:
        score -= 0.10
        warnings.append(
            f"字段 '{name}' 仅有 {distinct} 个不同取值，分级区间区分度有限。"
        )

    rec = {
        "field": name,
        "role": role,
        "confidence": round(max(0.05, min(0.98, score)), 3),
        "why": why,
        "subkind": subkind,
    }
    return rec, None, warnings


def _evaluate_field(
    raw: Mapping[str, Any],
    geometry: str,
    feature_count: int,
    request: str,
    intents: Mapping[str, bool],
) -> tuple[dict[str, Any] | None, dict[str, str] | None, list[str]]:
    name = str(raw.get("name") or "").strip()
    if not name:
        return None, None, []
    role = str(raw.get("role") or "text").strip().lower()
    explicit = _matches_request(name, request)
    special = set(_HARD_EXCLUDED_ROLES) | {
        "error",
        "geographic_measure",
        "text",
        "category",
        "total",
    }
    if role in special:
        rec, ign, warns = _evaluate_special_role(
            raw, name, role, geometry, explicit, intents
        )
    else:
        rec, ign, warns = _evaluate_numeric_thematic(
            raw, name, role, feature_count, request, explicit, intents
        )
    if rec is not None:
        for w in raw.get("warnings") or ():
            if isinstance(w, str) and w.strip():
                warns.append(w.strip())
    return rec, ign, warns


def _build_field_style(
    rec: Mapping[str, Any],
    field_info: Mapping[str, Any],
    geometry: str,
    request: str,
) -> dict[str, Any]:
    name = rec["field"]
    distinct = int(field_info.get("distinct") or 0)
    subkind = rec.get("subkind", "sequential")
    geom_extra: dict[str, Any]
    if geometry == "polygon":
        geom_extra = {"stroke_color": "#617881", "stroke_width": 0.12}
    elif geometry == "point":
        geom_extra = {"size": 3.2, "stroke_color": "#ffffff", "stroke_width": 0.25}
    else:
        geom_extra = {"width": 0.9}

    if subkind == "categorical":
        palette = "okabe_ito" if distinct <= 8 else "brewer_paired"
        cat_extra = (
            {"stroke_color": "#5c6b73", "stroke_width": 0.15}
            if geometry == "polygon"
            else geom_extra
        )
        style: dict[str, Any] = {
            "renderer": "categorized",
            "field": name,
            "palette": palette,
            **cat_extra,
        }
        return {
            "style": style,
            "why": rec["why"],
            "confidence": rec["confidence"],
            "field": name,
            "role": rec["role"],
        }

    default_cls = 6 if subkind in ("diverging_0", "ratio_1") else 5
    classes = _effective_classes(distinct, default_cls)
    mode = "jenks" if distinct >= classes else "equal_interval"
    style = {
        "renderer": "graduated",
        "field": name,
        "mode": mode,
        "classes": classes,
        **geom_extra,
    }
    if subkind == "diverging_0":
        style.update({"semantics": "diverging", "center": 0, "palette": "crameri_vik"})
    elif subkind == "ratio_1":
        style.update({"semantics": "ratio", "center": 1, "palette": "crameri_vik"})
    else:
        style.update({"semantics": "sequential", "palette": "crameri_batlow"})

    zh_fmt = _maybe_zh_number_format(field_info, request)
    if zh_fmt:
        style["number_format"] = zh_fmt
    return {
        "style": style,
        "why": rec["why"],
        "confidence": rec["confidence"],
        "field": name,
        "role": rec["role"],
    }


def _build_bivariate_style(
    recommended: Sequence[Mapping[str, Any]],
    field_map: Mapping[str, Mapping[str, Any]],
    geometry: str,
    feature_count: int,
    intents: Mapping[str, bool],
) -> dict[str, Any] | None:
    if geometry != "polygon":
        return None
    candidates = [
        r
        for r in recommended
        if r["role"] in ("density", "change", "ratio", "continuous")
        and field_map[r["field"]].get("numeric")
        and field_map[r["field"]].get("eligible")
        and int(field_map[r["field"]].get("distinct") or 0) >= 3
    ]
    if len(candidates) < 2 or (feature_count > 0 and feature_count < 4):
        return None
    first = candidates[0]
    second = next(
        (c for c in candidates[1:] if c["role"] != first["role"]), candidates[1]
    )
    avg = (first["confidence"] + second["confidence"]) / 2 - 0.14
    score = 0.89 if intents["bivariate"] else round(min(0.72, avg), 3)
    return {
        "style": {
            "renderer": "bivariate",
            "fields": [first["field"], second["field"]],
        },
        "why": (
            f"存在两个互补专题数值字段 '{first['field']}' 与 '{second['field']}'，"
            "支持 3×3 真实双变量分位数协同设色。"
        ),
        "confidence": score,
        "fields": [first["field"], second["field"]],
        "role": "bivariate",
    }


def _build_heatmap_style(
    recommended: Sequence[Mapping[str, Any]],
    field_map: Mapping[str, Mapping[str, Any]],
    geometry: str,
    feature_count: int,
    intents: Mapping[str, bool],
    warnings: list[str],
) -> dict[str, Any] | None:
    if geometry != "point":
        return None
    if intents["hotspot_stat"] and not intents["heatmap"]:
        return None
    if not intents["heatmap"] and feature_count < 15:
        return None
    weight = None
    for rec in recommended:
        info = field_map.get(rec["field"], {})
        fmin = _finite_number(info.get("min"))
        if info.get("numeric") and info.get("eligible") and (fmin is None or fmin >= 0):
            weight = rec["field"]
            break
    style: dict[str, Any] = {
        "renderer": "heatmap",
        "palette": "inferno",
        "radius": 12.0,
        "radius_unit": "millimeters",
    }
    if weight and intents["heatmap"]:
        style["weight_field"] = weight
        score = 0.88
    elif intents["heatmap"]:
        score = 0.72
        warnings.append(
            "未检测到正值权重字段，无权重热力图仅按点位空间密集度渲染，"
            "不等同于加权密度或空间热点统计。"
        )
    else:
        score = 0.66
    suffix = (
        f"（按 '{weight}' 加权）"
        if "weight_field" in style
        else "（无权重，仅按点位空间密度）"
    )
    return {
        "style": style,
        "why": f"点要素图层支持核密度热力图渲染{suffix}。",
        "confidence": score,
        "role": "heatmap",
    }


def _build_fallback_single_style(geometry: str) -> dict[str, Any]:
    if geometry == "point":
        style = {
            "renderer": "single",
            "color": "#2b6cb0",
            "size": 2.8,
            "stroke_color": "#ffffff",
            "stroke_width": 0.25,
            "marker_shape": "circle",
        }
        why = "未检出高置信专题属性列，提供点状要素默认单一符号样式。"
    elif geometry == "line":
        style = {
            "renderer": "single",
            "color": "#1f78b4",
            "width": 0.7,
            "casing_mm": 0.25,
            "casing_color": "#ffffff",
        }
        why = "未检出高置信专题属性列，提供线要素默认双层描边（casing）样式。"
    else:
        style = {
            "renderer": "single",
            "color": "#a9dcd5",
            "stroke_color": "#253f4b",
            "stroke_width": 0.25,
        }
        why = "未检出高置信专题属性列，提供多边形基础单一符号样式。"
    return {"style": style, "why": why, "confidence": 0.35, "role": "single"}


def predict_styles(
    profile: Mapping[str, Any],
    geometry: str,
    request: str = "",
) -> dict[str, Any]:
    """Recommend thematic fields and executable ``style_layer`` styles."""
    geom = _normalize_geometry(geometry)
    req = str(request or "")
    intents = _parse_intent(req)
    fields = list(profile.get("fields") or [])
    feature_count = int(
        profile.get("feature_count") or profile.get("rows_scanned") or 0
    )
    field_map = {str(f.get("name")): f for f in fields if f.get("name")}

    recommended: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    warnings: list[str] = []

    if intents["heatmap"] and geom != "point":
        warnings.append(
            f"当前几何类型为 {geom}，热力图（heatmap）仅适用于 point 点图层。"
        )
    if intents["hotspot_stat"] and not intents["heatmap"]:
        warnings.append(
            "热点统计/聚集分析（如 Getis-Ord Gi*）不等同于无权重热力图（heatmap），"
            "请先计算统计量或显式指定专题字段/权重。"
        )
    if intents["bivariate"] and geom != "polygon":
        warnings.append(
            f"当前几何类型为 {geom}，双变量设色（bivariate）仅适用于 polygon 面图层。"
        )

    for raw in fields:
        rec, ign, fwarns = _evaluate_field(raw, geom, feature_count, req, intents)
        warnings.extend(fwarns)
        if rec is not None:
            recommended.append(rec)
        if ign is not None:
            ignored.append(ign)

    recommended.sort(key=lambda item: (-float(item["confidence"]), item["field"]))
    styles: list[dict[str, Any]] = [
        _build_field_style(rec, field_map[rec["field"]], geom, req)
        for rec in recommended
    ]

    biv = _build_bivariate_style(recommended, field_map, geom, feature_count, intents)
    if biv is not None:
        styles.append(biv)
    hmap = _build_heatmap_style(
        recommended, field_map, geom, feature_count, intents, warnings
    )
    if hmap is not None:
        styles.append(hmap)
    if not styles:
        styles.append(_build_fallback_single_style(geom))

    styles.sort(
        key=lambda item: (
            -float(item["confidence"]),
            str(item.get("field") or item.get("fields") or ""),
        )
    )
    dedup_warnings = list(dict.fromkeys(warnings))
    clean_recommended = [
        {k: v for k, v in item.items() if k != "subkind"}
        for item in recommended
    ]

    result: dict[str, Any] = {
        "recommended_fields": clean_recommended,
        "ignored_fields": ignored,
        "warnings": dedup_warnings,
        "styles": styles,
    }
    ranked_group = _detect_ranked_group(fields, geom, req)
    if ranked_group is not None:
        result["ranked_group"] = ranked_group
    return result
