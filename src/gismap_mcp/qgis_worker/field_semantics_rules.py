"""Rule tables, tokenization, unit parsing and semantic classification helpers.

Pure Python (no PyQGIS dependency) so unit tests can import directly in the
standard virtual environment.
"""

from __future__ import annotations

import re
from typing import Any

VALID_ROLES = frozenset({
    "identifier",
    "code",
    "constant",
    "empty",
    "sequence",
    "numeric_text",
    "error",
    "geographic_measure",
    "total",
    "density",
    "ratio",
    "change",
    "continuous",
    "category",
    "text",
})

FULL_SCAN_ROW_LIMIT = 5000
SAMPLE_ROW_LIMIT = 2000
MAX_SCAN_BUDGET = 100_000
DISTINCT_CAP = 2048

_SPLIT_RE = re.compile(r"[\s_\-./\\|()（）\[\]【】:：,，;；]+")
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CJK_BOUNDARY_RE = re.compile(
    r"(?<=[\u4e00-\u9fff])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])(?=[\u4e00-\u9fff])"
)

_IDENTIFIER_EXACT = frozenset({
    "id", "fid", "oid", "gid", "uid", "uuid", "guid", "rowid",
    "objectid", "orig_fid", "target_fid", "join_fid",
    "fnode", "tnode", "lpoly", "rpoly",
    "feat_id", "feature_id", "poly_id", "node_id", "line_id",
    "parcel_id", "grid_id", "sort_id", "bh", "bianhao",
})
_IDENTIFIER_TOKENS = frozenset({
    "id", "fid", "oid", "gid", "uid", "uuid", "guid", "rowid",
    "objectid", "fnode", "tnode", "lpoly", "rpoly",
})
_IDENTIFIER_ZH = (
    "唯一标识", "对象id", "要素id", "要素编号", "图斑编号",
    "图斑id", "主键", "标识码", "编号",
)

_CODE_EXACT = frozenset({
    "adcode", "code", "gbcode", "gb_code", "xzqhdm", "pac",
    "zipcode", "zip_code", "postal_code", "postcode",
    "gridcode", "grid_code", "dlbm", "daima", "bianma",
})
_CODE_TOKENS = frozenset({
    "adcode", "code", "gbcode", "xzqhdm", "pac",
    "zipcode", "postcode", "gridcode", "dlbm",
})
_CODE_ZH = (
    "行政区划代码", "区划代码", "行政代码", "分类代码", "地类编码",
    "地类代码", "类别编码", "邮政编码", "邮编", "国标码",
    "区划码", "编码", "代码",
)

_ERROR_TOKENS = frozenset({
    "err", "error", "errors", "rms", "rmse", "mae", "mse",
    "mape", "smape", "stderr", "residual", "residuals", "resid",
    "gap", "gaps", "bias", "uncertainty", "uncert", "moe",
})
_ERROR_ZH = (
    "均方根误差", "均方根", "绝对误差", "相对误差",
    "标准误", "不确定度", "置信区间", "误差", "残差", "偏差", "缺口",
)

_SYSTEM_GEOM_EXACT = frozenset({
    "shape_area", "shape_length", "shape_leng", "shape_len",
    "st_area", "st_length", "st_perimeter",
    "geom_area", "geom_length", "f_area", "f_length",
})
_GENERIC_AREA_TOKENS = frozenset({"area", "面积"})
_GENERIC_LEN_TOKENS = frozenset({
    "length", "leng", "len", "perimeter", "perim", "长度", "周长",
})

_SEQ_TOKENS = frozenset({
    "seq", "sequence", "idx", "index", "rownum", "row_num", "row_id",
    "row_no", "seq_no", "order_no", "serial", "sn", "sort", "rank",
    "ranking",
})
_SEQ_PHRASES = ("row_no", "seq_no", "order_no", "row_num", "row_id")
_SEQ_ZH = ("序号", "行号", "序列号", "顺序号", "流水号", "排名", "名次", "位次")

_CHANGE_TOKENS = frozenset({
    "change", "chg", "delta", "diff", "difference", "anomaly", "anom",
    "departure", "growth", "increase", "decrease", "gain", "loss",
    "trend", "yoy", "mom", "qoq",
})
_CHANGE_PHRASES = (
    "change_rate", "growth_rate", "pct_change", "rate_of_change",
    "temp_anomaly",
)
_CHANGE_ZH = (
    "变化率", "变化量", "增长率", "变化", "变动", "增长", "增幅",
    "降幅", "涨幅", "跌幅", "同比", "环比", "距平", "差值",
    "增量", "减量", "净增", "净变化",
)

_DENSITY_TOKENS = frozenset({
    "density", "dens", "percapita", "popdens", "rkmd", "intensity",
})
_DENSITY_PHRASES = (
    "per_capita", "per_person", "per_km2", "per_ha", "per_mu",
    "pop_density", "pop_dens", "population_density",
    "gdp_per_capita", "gdp_pc", "pc_gdp", "income_per_capita",
)
_DENSITY_ZH = (
    "人口密度", "人均gdp", "人均产值", "人均收入", "人均消费",
    "人均耕地", "人均面积", "每平方公里", "每公顷", "单位面积",
    "密度", "人均", "亩产", "单产", "浓度", "强度",
)

_RATIO_TOKENS = frozenset({
    "ratio", "share", "proportion", "prop", "pct", "percent",
    "percentage", "fraction", "quotient", "rate", "lq",
})
_RATIO_PHRASES = (
    "baseline_ratio", "relative_ratio", "odds_ratio", "location_quotient",
    "rel_base1", "ratio_to_base",
)
_RATIO_ZH = (
    "相对比值", "相对基准", "百分比", "百分率", "构成比", "占有率",
    "覆盖率", "普及率", "达标率", "完成率", "合格率", "区位熵",
    "城镇化率", "城市化率", "绿化率", "就业率", "失业率", "入学率",
    "利用率", "转化率", "贡献率", "出生率", "死亡率", "抚养比",
    "占比", "比重", "比例", "份额", "比率", "比值", "倍数",
)

_TOTAL_TOKENS = frozenset({
    "total", "tot", "sum", "count", "cnt", "pop", "population",
    "gdp", "output", "revenue", "income", "sales", "volume", "vol",
    "yield", "production", "capacity", "stock", "fund", "budget",
    "cost", "expense", "amount", "amt",
})
_TOTAL_ZH = (
    "地区生产总值", "生产总值", "常住人口", "户籍人口", "总人口",
    "建设用地面积", "耕地面积", "林地面积", "财政收入", "总产值",
    "总面积", "总产量", "消费量", "用水量", "用电量", "排放量",
    "销售额", "总量", "总计", "合计", "人口数", "人口", "人数",
    "户数", "产值", "收入", "产量", "金额", "总额", "数量", "总数",
)

_CATEGORY_TOKENS = frozenset({
    "landuse", "land_use", "landcover", "land_cover", "lulc", "dlmc",
    "type", "category", "cat", "class", "zone", "grade", "level",
    "tier", "status", "group", "province", "city", "county",
    "district", "town", "village", "valid",
})
_CATEGORY_ZH = (
    "土地利用", "土地覆被", "土地类别", "用地类型", "用地类别",
    "地类名称", "地类", "类型", "类别", "分类", "等级", "级别",
    "分区", "状态",
)
_TEXT_TOKENS = frozenset({
    "note", "notes", "remark", "remarks", "desc", "description",
    "comment", "comments", "detail", "details", "address", "addr",
    "url", "link", "text", "memo", "summary",
})
_TEXT_ZH = ("备注", "说明", "描述", "注释", "详情", "地址", "摘要")

_TIME_TOKENS = frozenset({"year", "yr", "month", "day", "date", "年份", "年度"})
_BUSINESS_SAFE_TOKENS = (
    _TOTAL_TOKENS | _DENSITY_TOKENS | _RATIO_TOKENS | _CHANGE_TOKENS | _TIME_TOKENS
)

_LAND_USE_HINTS = (
    "landuse", "land_use", "landcover", "land_cover", "lulc", "dlbm",
    "dlmc", "cropland", "forest", "grassland", "wetland", "urban",
    "土地利用", "土地覆被", "土地类别", "地类", "耕地", "林地",
    "草地", "建设用地", "水域", "用地",
)

_COMPOUND_UNITS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"(?:人|persons?|pop)\s*/\s*(?:km2|km²|平方公里|平方千米)", re.I),
        "人/km²",
        "density",
    ),
    (
        re.compile(r"(?:人|persons?)\s*/\s*(?:ha|公顷)", re.I),
        "人/ha",
        "density",
    ),
    (
        re.compile(r"(?:万元|元|yuan|rmb|\$)\s*/\s*(?:人|cap|person)", re.I),
        "元/人",
        "density",
    ),
    (
        re.compile(r"(?:t|吨|kg|公斤|g)\s*/\s*(?:ha|公顷|亩|m2|m²)", re.I),
        "mass/area",
        "density",
    ),
)

_EXPLICIT_UNITS: tuple[tuple[str, str, str], ...] = (
    ("km2", "km²", "area"),
    ("km²", "km²", "area"),
    ("sqkm", "km²", "area"),
    ("sq_km", "km²", "area"),
    ("平方公里", "km²", "area"),
    ("平方千米", "km²", "area"),
    ("m2", "m²", "area"),
    ("m²", "m²", "area"),
    ("sqm", "m²", "area"),
    ("sq_m", "m²", "area"),
    ("平方米", "m²", "area"),
    ("平米", "m²", "area"),
    ("hm2", "ha", "area"),
    ("hm²", "ha", "area"),
    ("ha", "ha", "area"),
    ("公顷", "ha", "area"),
    ("万亩", "万亩", "area"),
    ("mu", "亩", "area"),
    ("亩", "亩", "area"),
    ("km", "km", "length"),
    ("kilometer", "km", "length"),
    ("kilometers", "km", "length"),
    ("千米", "km", "length"),
    ("公里", "km", "length"),
    ("meter", "m", "length"),
    ("meters", "m", "length"),
    ("公尺", "m", "length"),
    ("米", "m", "length"),
    ("cm", "cm", "length"),
    ("厘米", "cm", "length"),
    ("mm", "mm", "length"),
    ("毫米", "mm", "length"),
    ("万人", "万人", "population"),
    ("人", "人", "population"),
    ("persons", "人", "population"),
    ("people", "人", "population"),
    ("万户", "万户", "population"),
    ("户", "户", "population"),
    ("households", "户", "population"),
    ("亿元", "亿元", "currency"),
    ("万元", "万元", "currency"),
    ("元", "元", "currency"),
    ("cny", "元", "currency"),
    ("rmb", "元", "currency"),
    ("yuan", "元", "currency"),
    ("usd", "USD", "currency"),
    ("pct", "%", "ratio"),
    ("percent", "%", "ratio"),
    ("百分比", "%", "ratio"),
    ("千分比", "‰", "ratio"),
    ("permille", "‰", "ratio"),
    ("万吨", "万吨", "mass"),
    ("tons", "t", "mass"),
    ("ton", "t", "mass"),
    ("吨", "t", "mass"),
    ("kg", "kg", "mass"),
    ("千克", "kg", "mass"),
    ("公斤", "kg", "mass"),
    ("kwh", "kWh", "energy"),
    ("千瓦时", "kWh", "energy"),
    ("m3", "m³", "volume"),
    ("m³", "m³", "volume"),
    ("立方米", "m³", "volume"),
    ("摄氏度", "℃", "temperature"),
    ("celsius", "℃", "temperature"),
    ("degc", "℃", "temperature"),
)

_UNIT_MAP = {raw: (norm, grp) for raw, norm, grp in _EXPLICIT_UNITS}
_M_CONTEXT = frozenset({
    "length", "leng", "len", "dist", "distance", "width", "height",
    "depth", "elev", "elevation", "dem", "perimeter", "perim", "alt",
    "altitude", "area", "长度", "周长", "面积", "高程", "海拔",
    "距离", "深度", "宽度", "高度",
})


def tokenize_identifier(text: str | None) -> list[str]:
    """Split field names or aliases on delimiters, camelCase and CJK."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _SPLIT_RE.split(text.strip()):
        if not raw:
            continue
        for cjk_part in _CJK_BOUNDARY_RE.split(raw):
            if not cjk_part:
                continue
            for part in _CAMEL_RE.split(cjk_part):
                cleaned = part.strip().lower()
                if cleaned:
                    tokens.append(cleaned)
    return tokens


def _extract_single_text_unit(text: str | None) -> tuple[str | None, str | None]:
    if not text:
        return None, None
    cleaned = text.strip()
    for pattern, norm, grp in _COMPOUND_UNITS:
        if pattern.search(cleaned):
            return norm, grp
    if "%" in cleaned or "％" in cleaned:
        return "%", "ratio"
    if "‰" in cleaned:
        return "‰", "ratio"
    if "℃" in cleaned or "°c" in cleaned.lower():
        return "℃", "temperature"
    if "$" in cleaned:
        return "USD", "currency"
    tokens = tokenize_identifier(cleaned)
    for tok in reversed(tokens):
        if tok in _UNIT_MAP:
            return _UNIT_MAP[tok]
    if tokens and tokens[-1] == "m":
        in_parens = bool(re.search(r"[(\[（【]\s*m\s*[)\]）】]", cleaned, re.I))
        has_measure = any(t in _M_CONTEXT for t in tokens[:-1])
        if in_parens or has_measure:
            return "m", "length"
    for raw, norm, grp in _EXPLICIT_UNITS:
        if any("\u4e00" <= ch <= "\u9fff" for ch in raw) and cleaned.endswith(raw):
            return norm, grp
    return None, None


def extract_unit_and_group(
    name: str, alias: str | None
) -> tuple[str | None, str | None, list[str]]:
    """Extract normalized unit and unit_group from alias and name."""
    warnings: list[str] = []
    u_name, g_name = _extract_single_text_unit(name)
    u_alias, g_alias = _extract_single_text_unit(alias)
    if u_alias and u_name and g_alias != g_name:
        warnings.append(
            f"字段名单位({u_name})与别名单位({u_alias})所属分组冲突，"
            "优先保守保留别名单位"
        )
        return u_alias, g_alias, warnings
    if u_alias:
        return u_alias, g_alias, warnings
    return u_name, g_name, warnings


def _has_zh(text: str, terms: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(term in low for term in terms)


def _detect_domain(name: str, alias: str | None) -> str | None:
    combined = f"{name} {alias or ''}".lower()
    tokens = set(tokenize_identifier(combined))
    if any(h in combined for h in _LAND_USE_HINTS):
        return "land_use"
    if tokens & {"pop", "population", "rkmd"} or any(
        w in combined for w in ("人口", "户数", "居民")
    ):
        return "population"
    if tokens & {"gdp", "income", "revenue", "sales", "output"} or any(
        w in combined for w in ("产值", "收入", "财政", "经济")
    ):
        return "economy"
    if tokens & {"adcode", "xzqhdm", "province", "city", "county", "district"} or (
        any(w in combined for w in ("行政区", "区划"))
    ):
        return "admin"
    if tokens & {"temp", "precip", "rainfall", "elev", "dem", "slope", "ndvi"} or (
        any(w in combined for w in ("高程", "海拔", "气温", "降水", "温度", "坡度"))
    ):
        return "environment"
    return None


def _detect_safety_signals(
    low: str, norm_key: str, tok_set: set[str], has_explicit_unit: bool
) -> tuple[set[str], bool, bool, bool]:
    safety: set[str] = set()
    if (
        norm_key in _IDENTIFIER_EXACT
        or (tok_set & _IDENTIFIER_TOKENS)
        or _has_zh(low, _IDENTIFIER_ZH)
    ):
        safety.add("identifier")
    if (
        norm_key in _CODE_EXACT
        or (tok_set & _CODE_TOKENS)
        or _has_zh(low, _CODE_ZH)
    ):
        safety.add("code")
    if (tok_set & _ERROR_TOKENS) or _has_zh(low, _ERROR_ZH):
        safety.add("error")

    system_geom = norm_key in _SYSTEM_GEOM_EXACT
    generic_area = bool(tok_set & _GENERIC_AREA_TOKENS) or low.endswith("面积")
    generic_len = bool(tok_set & _GENERIC_LEN_TOKENS) or low.endswith(
        ("长度", "周长")
    )
    if system_geom or ((generic_area or generic_len) and not has_explicit_unit):
        safety.add("geographic_measure")
    return safety, system_geom, generic_area, generic_len


def _detect_quant_signals(
    low: str,
    norm_key: str,
    tok_set: set[str],
    safety: set[str],
    unit_group: str | None,
) -> tuple[set[str], set[str]]:
    quant: set[str] = set()
    explicit_quant: set[str] = set()
    if (
        any(p in norm_key for p in _CHANGE_PHRASES)
        or (tok_set & _CHANGE_TOKENS)
        or _has_zh(low, _CHANGE_ZH)
    ):
        quant.add("change")
        explicit_quant.add("change")
    if (
        any(p in norm_key for p in _DENSITY_PHRASES)
        or (tok_set & _DENSITY_TOKENS)
        or _has_zh(low, _DENSITY_ZH)
        or unit_group == "density"
    ):
        quant.add("density")
        explicit_quant.add("density")
    has_explicit_ratio = (
        any(p in norm_key for p in _RATIO_PHRASES)
        or bool(tok_set & (_RATIO_TOKENS - {"rate", "pct", "percent", "percentage"}))
        or _has_zh(low, tuple(t for t in _RATIO_ZH if t not in {"百分比", "百分率"}))
        or ("rate" in tok_set and "change" not in quant and "error" not in safety)
    )
    has_pct_ratio = (
        bool(tok_set & {"pct", "percent", "percentage"})
        or _has_zh(low, ("百分比", "百分率"))
        or (unit_group == "ratio")
    )
    if has_explicit_ratio:
        quant.add("ratio")
        explicit_quant.add("ratio")
    elif has_pct_ratio and "change" not in quant:
        quant.add("ratio")

    explicit_total = bool(
        tok_set & {"total", "tot", "sum", "count", "cnt", "amount", "amt"}
    ) or _has_zh(low, ("总量", "总计", "合计", "总额", "总数", "总面积", "总产量"))
    inferred_total = (
        bool(tok_set & _TOTAL_TOKENS)
        or _has_zh(low, _TOTAL_ZH)
        or unit_group in {"area", "population", "currency", "mass", "volume", "energy"}
    )
    if explicit_total:
        quant.add("total")
        explicit_quant.add("total")
    elif inferred_total and not (quant & {"density", "change", "ratio"}):
        quant.add("total")
    return quant, explicit_quant


def _detect_text_signals(
    text: str | None, *, has_explicit_unit: bool, unit_group: str | None
) -> dict[str, Any]:
    """Detect non-thematic and thematic role signals from a single label."""
    if not text or not text.strip():
        return {
            "safety": set(),
            "quant": set(),
            "explicit_quant": set(),
            "category": False,
            "text_hint": False,
            "sequence": False,
            "business_safe": False,
            "system_geom": False,
            "generic_area": False,
            "generic_len": False,
        }

    low = text.strip().lower()
    norm_key = re.sub(r"[^a-z0-9_]+", "_", low).strip("_")
    tok_set = set(tokenize_identifier(text))
    safety, system_geom, generic_area, generic_len = _detect_safety_signals(
        low, norm_key, tok_set, has_explicit_unit
    )
    quant, explicit_quant = _detect_quant_signals(
        low, norm_key, tok_set, safety, unit_group
    )
    seq_hit = (
        any(p in norm_key for p in _SEQ_PHRASES)
        or bool(tok_set & _SEQ_TOKENS)
        or _has_zh(low, _SEQ_ZH)
    )
    cat_hit = bool(tok_set & _CATEGORY_TOKENS) or _has_zh(low, _CATEGORY_ZH)
    text_hit = bool(tok_set & _TEXT_TOKENS) or _has_zh(low, _TEXT_ZH)
    biz_safe = bool(tok_set & _BUSINESS_SAFE_TOKENS) or bool(quant) or has_explicit_unit
    return {
        "safety": safety,
        "quant": quant,
        "explicit_quant": explicit_quant,
        "category": cat_hit,
        "text_hint": text_hit,
        "sequence": seq_hit,
        "business_safe": biz_safe,
        "system_geom": system_geom,
        "generic_area": generic_area,
        "generic_len": generic_len,
    }


def _resolve_measure_unit(
    unit: str | None,
    unit_group: str | None,
    is_area: bool,
    is_len: bool,
    crs_info: dict[str, Any],
) -> tuple[str | None, str | None]:
    if unit is not None:
        return unit, unit_group
    if crs_info.get("is_geographic") is False and crs_info.get("unit") == "meters":
        if is_area:
            return "m²", "area"
        if is_len:
            return "m", "length"
    return None, None


def _classify_non_numeric(
    stats: dict[str, Any],
    name_sig: dict[str, Any],
    alias_sig: dict[str, Any],
    scan: str,
    rows_scanned: int,
) -> tuple[str, list[str], list[str]]:
    reasons: list[str] = []
    warnings: list[str] = []
    safety = name_sig["safety"] | alias_sig["safety"]
    non_null = stats["non_null_count"]
    distinct = stats["distinct"]
    parse_rate = stats["numeric_text_rate"]
    lz_count = stats["leading_zero_count"]

    if rows_scanned == 0 or non_null == 0:
        reasons.append("扫描行内全部为空值，判定为空列")
        if scan == "sample":
            warnings.append("抽样行全为空值，全表可能存在非空记录")
        return "empty", reasons, warnings

    if scan == "full" and rows_scanned >= 2 and distinct == 1:
        reasons.append("全表扫描所有非空取值完全相同，判定为常量列")
        if stats["null_count"] > 0:
            warnings.append(f"存在 {stats['null_count']} 个空值")
        return "constant", reasons, warnings

    if "identifier" in safety:
        reasons.append("字段名称或别名匹配唯一标识规则")
        return "identifier", reasons, warnings
    if "code" in safety:
        reasons.append("字段名称或别名匹配编码/区划代码规则")
        if lz_count > 0:
            warnings.append("编码文本含前导零，切勿直接转为整数以免丢失前导零")
        return "code", reasons, warnings
    if "error" in safety:
        reasons.append("字段名称或别名匹配误差/残差规则，已安全降权")
        return "error", reasons, warnings

    if parse_rate is not None and parse_rate >= 0.8 and not stats["is_boolean"]:
        pct = f"{parse_rate * 100:.1f}%"
        reasons.append(f"文本列中可解析为数值的比例达 {pct}，判定为数值文本（不强转）")
        warnings.append(
            f"原生类型为文本且数值解析率为 {pct}，未强转为数值列且不可自动分级"
        )
        if lz_count > 0:
            warnings.append(
                "检测到前导零数值文本（存在编号/区划码风险），禁止自动数值强转"
            )
        if stats["comma_number_count"] > 0:
            warnings.append("检测到千分位逗号格式数字文本")
        return "numeric_text", reasons, warnings

    if parse_rate is not None and 0.2 <= parse_rate < 0.8 and not stats["is_boolean"]:
        pct = f"{parse_rate * 100:.1f}%"
        warnings.append(f"混合包含数值文本与普通文本（解析率 {pct}），不可自动分级")

    if scan == "sample" and distinct == 1:
        warnings.append(
            "抽样行内取值全部相同，未做全表扫描不能断言为常量，已保守降权"
        )

    is_text_name = name_sig["text_hint"] or alias_sig["text_hint"]
    is_cat_name = (name_sig["category"] or alias_sig["category"]) and not is_text_name
    low_card = (
        not is_text_name
        and distinct <= 20
        and (distinct < non_null or (distinct <= 2 and stats["max_str_len"] <= 20))
        and stats["max_str_len"] <= 40
    )
    if stats["is_boolean"] or (is_cat_name and distinct <= 64) or low_card:
        reasons.append("离散类别或低基数枚举字段，适合分类而非数值分级")
        return "category", reasons, warnings

    reasons.append("高基数或自由文本字段，判定为普通文本")
    return "text", reasons, warnings


def _check_sequence_numeric(
    stats: dict[str, Any],
    name_sig: dict[str, Any],
    alias_sig: dict[str, Any],
    scan: str,
) -> tuple[bool, list[str], list[str]]:
    """Distinguish true row sequence columns from increasing business metrics."""
    seq_name = name_sig["sequence"] or alias_sig["sequence"]
    biz_safe = name_sig["business_safe"] or alias_sig["business_safe"]
    finite = stats["finite_count"]
    distinct = stats["distinct"]
    is_int = stats["all_integers"]
    mono = stats["is_strictly_monotonic"]
    step1 = stats["is_unit_step_sequence"]
    start01 = stats["min"] in (0, 1)
    pos_match = stats.get("matches_row_position", False)

    if seq_name and not biz_safe and is_int and distinct >= 2 and (mono or step1):
        return True, ["字段名匹配序号/排名特征且为单调整数序列"], []
    if not biz_safe and scan == "full" and finite >= 5 and is_int and step1 and start01:
        return (
            True,
            ["全表为从0或1开始的连续自增整数且无业务指标语义，判定为序列号"],
            [],
        )
    if (
        not biz_safe
        and scan == "sample"
        and finite >= 3
        and is_int
        and distinct == finite
        and pos_match
    ):
        return (
            True,
            ["抽样中从0或1开始且取值与行位置完全对应、无业务语义，保守判定为可疑自增序列"],
            ["抽样行数值与行位置一一对应且无业务指标语义，已保守降权避免误荐"],
        )
    if (
        biz_safe
        and is_int
        and finite >= 5
        and (step1 or (scan == "sample" and pos_match))
    ):
        return False, [], ["数值呈连续自增或与行位置一致，已结合字段语义保留为业务指标"]
    if scan == "sample" and not seq_name and mono and finite >= 5:
        return (
            False,
            [],
            ["抽样数值呈单调递增趋势，可能受数据物理顺序影响（顺序偏差）"],
        )
    return False, [], []


def _check_geographic_measure(
    name_sig: dict[str, Any],
    alias_sig: dict[str, Any],
    unit: str | None,
    unit_group: str | None,
    crs_info: dict[str, Any],
    quant: set[str],
) -> tuple[bool, str | None, str | None, list[str], list[str]]:
    """Evaluate GIS geometry measure fields under geographic vs projected CRS."""
    is_system = name_sig["system_geom"] or alias_sig["system_geom"]
    is_area = name_sig["generic_area"] or alias_sig["generic_area"]
    is_len = name_sig["generic_len"] or alias_sig["generic_len"]
    is_geog_crs = crs_info.get("is_geographic")
    u_res, g_res = _resolve_measure_unit(unit, unit_group, is_area, is_len, crs_info)

    if is_geog_crs is True:
        return (
            True,
            None,
            None,
            ["地理坐标系下未标明物理单位的几何量测字段，疑似以度为单位"],
            ["经纬度坐标系下疑似度单位 LENGTH/AREA，已禁止自动数值分级"],
        )
    if is_geog_crs is None:
        return (
            True,
            None,
            None,
            ["图层坐标系未知且几何字段未标明单位，已安全降权"],
            ["坐标系未知且几何量测字段未标明物理单位，不可自动数值分级"],
        )
    if is_system:
        return (
            True,
            u_res,
            g_res,
            ["GIS系统自动生成的几何量测字段，已降权避免误作专题指标"],
            ["系统几何属性字段默认不参与自动专题分级"],
        )
    if is_area:
        quant.add("total")
    return False, u_res, g_res, [], []


def _resolve_quant_role(
    quant: set[str],
    alias_quant: set[str],
    stats: dict[str, Any],
    scan: str,
    reasons: list[str],
    warnings: list[str],
) -> tuple[str, bool]:
    if len(quant) > 1:
        conflict_list = "、".join(sorted(quant))
        warnings.append(
            f"字段名/别名语义冲突({conflict_list})，已安全降权为 continuous"
        )
        role = "continuous"
        reasons.append("存在多重统计语义冲突，安全降权为一般连续数值")
    elif len(quant) == 1:
        role = next(iter(quant))
        reasons.append(_role_reason(role, alias_quant))
    else:
        role = "continuous"
        reasons.append("连续型定量数值指标")

    eligible = stats["finite_count"] >= 2 and stats["distinct"] >= 2
    if scan == "sample" and stats["distinct"] == 1:
        eligible = False
        warnings.append(
            "抽样行内有效数值全部相同，未做全表扫描不能断言为常量，已设为不可分级"
        )
    elif not eligible:
        warnings.append("有效唯一值少于2个，不满足自动数值分级条件")
    return role, eligible


def _classify_numeric_quant(
    stats: dict[str, Any],
    name_sig: dict[str, Any],
    alias_sig: dict[str, Any],
    unit_info: tuple[str | None, str | None],
    crs_info: dict[str, Any],
    scan: str,
    rows_scanned: int,
) -> tuple[str, bool, str | None, str | None, list[str], list[str]]:
    """Classify a native numeric field with safety downgrades."""
    reasons: list[str] = []
    warnings: list[str] = []
    unit, unit_group = unit_info
    safety = name_sig["safety"] | alias_sig["safety"]
    explicit_quant = name_sig["explicit_quant"] | alias_sig["explicit_quant"]
    if explicit_quant & {"density", "ratio", "change"}:
        quant = set(explicit_quant)
    elif explicit_quant:
        quant = set(explicit_quant) | (
            (name_sig["quant"] | alias_sig["quant"]) - {"total"}
        )
    else:
        quant = name_sig["quant"] | alias_sig["quant"]
    finite, distinct = stats["finite_count"], stats["distinct"]

    if rows_scanned == 0 or stats["non_null_count"] == 0 or finite == 0:
        if stats["nan_count"] > 0 or stats["inf_count"] > 0:
            warnings.append("非空值全为 NaN/Inf，无有效有限数值")
        reasons.append("无有效有限数值，判定为空列")
        return "empty", False, unit, unit_group, reasons, warnings

    if scan == "full" and rows_scanned >= 2 and distinct == 1:
        reasons.append("全表扫描有限取值完全相同，判定为常量列")
        return "constant", False, unit, unit_group, reasons, warnings

    for key, msg in (
        ("identifier", "唯一标识"),
        ("code", "编码/区划代码"),
        ("error", "误差/残差/不确定性或间隙(gap/rms)"),
    ):
        if key in safety:
            if quant:
                warnings.append(
                    f"字段同时包含业务指标词与{msg}特征，已安全降权为 {key}"
                )
            reasons.append(f"字段匹配{msg}规则，不可自动数值分级")
            return key, False, unit, unit_group, reasons, warnings

    if "geographic_measure" in safety:
        downgrade, unit, unit_group, g_reasons, g_warns = _check_geographic_measure(
            name_sig, alias_sig, unit, unit_group, crs_info, quant
        )
        reasons.extend(g_reasons)
        warnings.extend(g_warns)
        if downgrade:
            return "geographic_measure", False, unit, unit_group, reasons, warnings

    is_area_or_len = (
        name_sig["generic_area"]
        or alias_sig["generic_area"]
        or name_sig["generic_len"]
        or alias_sig["generic_len"]
    )
    if unit is not None and crs_info.get("is_geographic") is True and is_area_or_len:
        warnings.append(
            f"图层为经纬度坐标系，但字段已显式标明物理单位({unit})，按专题量测处理"
        )

    is_seq, seq_reasons, seq_warnings = _check_sequence_numeric(
        stats, name_sig, alias_sig, scan
    )
    warnings.extend(seq_warnings)
    if is_seq:
        return "sequence", False, unit, unit_group, seq_reasons, warnings

    is_cat = (name_sig["category"] or alias_sig["category"]) and not quant
    if is_cat and stats["all_integers"] and distinct <= 16:
        reasons.append("低基数离散整数分类编码/等级字段，适合分类设色而非连续分级")
        return "category", False, unit, unit_group, reasons, warnings

    role, eligible = _resolve_quant_role(
        quant, alias_sig["quant"], stats, scan, reasons, warnings
    )
    return role, eligible, unit, unit_group, reasons, warnings


def _role_reason(role: str, from_alias: set[str]) -> str:
    prefix = "依据字段别名及名称特征，" if from_alias else "依据字段名称及单位特征，"
    mapping = {
        "total": "识别为总量/绝对量指标",
        "density": "识别为密度/人均强度指标",
        "ratio": "识别为占比/比值指标",
        "change": "识别为变化率/距平/增减指标",
    }
    return prefix + mapping.get(role, "识别为连续数值指标")


def _append_numeric_risk_warnings(
    role: str, stats: dict[str, Any], warnings: list[str]
) -> None:
    if stats["nan_count"] > 0:
        warnings.append(f"存在 {stats['nan_count']} 个 NaN 值，已从 min/max 统计中排除")
    if stats["inf_count"] > 0:
        warnings.append(
            f"存在 {stats['inf_count']} 个 Inf/-Inf 无穷值，已从 min/max 统计中排除"
        )
    if stats["negative_count"] > 0:
        if role in {"total", "density"}:
            warnings.append(
                f"总量/密度指标包含 {stats['negative_count']} 个负值，"
                "可能存在缺失哨兵值或异常数据"
            )
        elif role == "ratio" and stats["min"] is not None and stats["min"] <= 0:
            warnings.append("比值/占比指标包含<=0的非正值，用于比值基准映射时需核查")
    if role == "change" and stats["min"] is not None and stats["max"] is not None:
        if stats["min"] < 0 < stats["max"]:
            warnings.append("包含正负双向数值（跨越0值），适合零中心发散色带表达")
    if role == "ratio" and stats["min"] is not None and stats["max"] is not None:
        if 0 < stats["min"] < 1.0 < stats["max"] and stats["max"] <= 10.0:
            warnings.append("数值围绕基准 1.0 上下分布，具备相对基准1的比值特征")


def classify_field(
    stats: dict[str, Any],
    crs_info: dict[str, Any],
    scan: str,
    rows_scanned: int,
) -> dict[str, Any]:
    """Produce final role, eligibility, unit, reasons and warnings for one field."""
    name = stats["name"]
    alias = stats["alias"]
    unit, unit_group, unit_warnings = extract_unit_and_group(name, alias)
    has_unit = unit is not None

    name_sig = _detect_text_signals(
        name, has_explicit_unit=has_unit, unit_group=unit_group
    )
    alias_sig = _detect_text_signals(
        alias, has_explicit_unit=has_unit, unit_group=unit_group
    )

    if stats["numeric"]:
        role, eligible, unit, unit_group, reasons, warnings = _classify_numeric_quant(
            stats,
            name_sig,
            alias_sig,
            (unit, unit_group),
            crs_info,
            scan,
            rows_scanned,
        )
        _append_numeric_risk_warnings(role, stats, warnings)
    else:
        role, reasons, warnings = _classify_non_numeric(
            stats, name_sig, alias_sig, scan, rows_scanned
        )
        eligible = False

    all_warnings = list(dict.fromkeys([*unit_warnings, *warnings]))
    if stats["distinct_capped"]:
        all_warnings.append(
            f"唯一值达到统计上限({DISTINCT_CAP})，distinct 为下界估计"
        )
    if scan == "sample" and role not in {"empty"}:
        all_warnings.append("基于抽样行统计，极值与唯一值可能存在抽样偏差")

    precision = (
        "exact" if scan == "full" and not stats["distinct_capped"] else "lower_bound"
    )
    return {
        "name": name,
        "alias": alias,
        "type_name": stats["type_name"],
        "role": role,
        "numeric": bool(stats["numeric"]),
        "eligible": bool(eligible),
        "min": stats["min"] if stats["numeric"] else None,
        "max": stats["max"] if stats["numeric"] else None,
        "distinct": int(stats["distinct"]),
        "distinct_capped": bool(stats["distinct_capped"]),
        "distinct_precision": precision,
        "null_count": int(stats["null_count"]),
        "nan_count": int(stats["nan_count"]),
        "inf_count": int(stats["inf_count"]),
        "negative_count": int(stats["negative_count"]),
        "zero_count": int(stats["zero_count"]),
        "finite_count": int(stats["finite_count"]),
        "numeric_text_rate": stats["numeric_text_rate"],
        "leading_zero_count": int(stats["leading_zero_count"]),
        "leading_zero_risk": bool(stats["leading_zero_count"] > 0),
        "unit": unit,
        "unit_group": unit_group,
        "domain": _detect_domain(name, alias),
        "reasons": reasons,
        "warnings": all_warnings,
    }
