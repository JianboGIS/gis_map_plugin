"""Attribute-only, bounded column statistics for inspection and map routing."""

import re
from .analysis_qa import _MAX_DISTINCT_VALUES, _is_null, _as_finite_float
from .analysis_report import infer_field_unit

SAMPLE_LIMIT = 2048
MAX_DISTINCT = _MAX_DISTINCT_VALUES
_PADDED = re.compile(r"0\d+$")


class Column:
    def __init__(self, name, numeric):
        self.name = name
        self.numeric = numeric
        self.known = set()
        self.truncated = False
        self.nulls = self.count = self.numbers = 0
        self.low = self.high = self.last = None
        self.sequence = True
        self.padded = False

    def add(self, value):
        if _is_null(value) or (isinstance(value, str) and not value.strip()):
            self.nulls += 1
            return
        self.count += 1
        if self.numeric:
            number = _as_finite_float(value)
            if number is None:
                return
            key = value
        else:
            key = str(value)
            text = key.strip()
            self.padded |= bool(_PADDED.fullmatch(text))
            number = _as_finite_float(text)
        if len(self.known) < MAX_DISTINCT:
            self.known.add(key)
        elif key not in self.known:
            self.truncated = True
        if number is not None:
            self.numbers += 1
            self.low = min(self.low, number) if self.low is not None else number
            self.high = max(self.high, number) if self.high is not None else number
            if self.last is not None and number != self.last + 1:
                self.sequence = False
            self.last = number

    def finish(self, complete):
        comparable = self.numeric or (self.numbers == self.count and not self.padded)
        return diagnose(
            dict(
                name=self.name,
                unit=infer_field_unit(self.name),
                count=self.count,
                null_count=self.nulls,
                min=self.low if comparable else None,
                max=self.high if comparable else None,
                invalid_count=self.count - self.numbers if self.numeric else 0,
                distinct=len(self.known),
                distinct_truncated=self.truncated,
                numeric_text=not self.numeric and comparable and self.count > 0,
                zero_padded=self.padded,
                sequence=self.sequence and self.numbers >= 3,
                complete=complete,
            ),
            self.numeric,
        )


def profile_layer(layer, mode):
    from qgis.core import QgsFeatureRequest

    if mode not in ("sample", "full"):
        raise ValueError("profile must be sample or full")
    columns = [Column(f.name(), f.isNumeric()) for f in layer.fields()]
    request = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry)
    if mode == "sample":
        request.setLimit(SAMPLE_LIMIT)
    rows = 0
    for feature in layer.getFeatures(request):
        rows += 1
        for column, value in zip(columns, feature.attributes()):
            column.add(value)
    complete = mode == "full" or rows < SAMPLE_LIMIT
    return {
        "mode": mode,
        "strategy": "provider_order",
        "rows_read": rows,
        "truncated": not complete,
        "fields": [c.finish(complete) for c in columns],
    }


_ROLES = [
    (
        "identifier",
        r"(?:^|_)(?:id|gid|oid|fid|adcode|objectid|code|index|uuid|rank|fnode|tnode|lpoly|rpoly)(?:_|$)|编码|编号|代码|区号|序号",
    ),
    ("error", r"(?:^|_)(?:error|rms|rmse|gap|stderr)(?:_|$)|误差|标准误"),
    (
        "category",
        r"类别|等级|级别|类型|土地利用|(?:^|_)(?:class|type|grade|landuse|land_use)(?:_|$)",
    ),
    ("change", r"变化|增速|增长|增减|change|growth|delta"),
    ("density", r"density|密度"),
    ("rate", r"率|占比|(?:^|_)(?:rate|pct|percent|percentage)(?:_|$)"),
    ("ratio", r"比$|比值|ratio"),
    ("measurement", r"人均|_pc$|per_capita"),
    (
        "total",
        r"总[人量面产数收]|合计|(?:^|_)(?:total|sum)(?:_|$)|^(?:pop|population|gdp|人口)$",
    ),
]
_RECOMMEND = {
    "identifier": ("join", "标识符适合关联，避免连续分级"),
    "category": ("categorized", "离散类别使用定性色带"),
    "numeric_text": ("confirm_conversion", "确认数字含义后在派生副本转换"),
    "total": ("proportional_symbols", "总量优先用比例符号，面填色前核实分母"),
    "density": ("graduated", "密度可用顺序色带"),
    "rate": ("graduated", "比例采用有序分级，核实百分数单位"),
    "change": ("diverging", "正负变化建议以零为中心"),
    "ratio": ("confirm_reference", "确认比值基准后再选择发散中心"),
    "error": ("uncertainty", "疑似误差指标，核实后表达不确定性"),
    "measurement": ("graduated", "核实单位后按数量分级"),
    "empty": ("none", "无有效观测"),
    "constant": ("none", "全列只有一个非空取值"),
}


def diagnose(stats, numeric):
    name = stats["name"]
    match = next(
        (
            (r, m.group())
            for r, pattern in _ROLES
            if (m := re.search(pattern, name, re.I))
        ),
        None,
    )
    role = match[0] if match else ("measurement" if numeric else "category")
    warnings = []
    if stats["zero_padded"] and stats["distinct"]:
        role = "identifier"
    elif not numeric and role != "identifier":
        role = "numeric_text" if stats["numeric_text"] else "category"
    if role != "identifier" and stats["distinct"] < 2:
        if stats["complete"]:
            role = "constant" if stats["distinct"] else "empty"
        else:
            warnings.append("样本差异不足，请全量核对")
    if stats["sequence"]:
        warnings.append("样本连续递增，核实是否为序号")
    if role == "error":
        warnings.append("请确认是否将误差作为主题")
    if name.casefold() in {"length", "area", "shape_length", "shape_area"}:
        warnings.append("字段单位未知，不能由图层坐标系推断")
    if stats["invalid_count"]:
        warnings.append("存在非有限数值")
    method, why = _RECOMMEND[role]
    eligible = (
        numeric
        and stats["distinct"] >= 2
        and role in {"density", "measurement", "rate", "change", "ratio", "total"}
        and not stats["sequence"]
        and not warnings
    )
    return dict(
        stats,
        role=role,
        evidence={
            "name_hint": match[1] if match else None,
            "source": "full" if stats["complete"] else "sample",
        },
        confidence="low" if warnings else ("high" if match else "medium"),
        warnings=warnings,
        auto_numeric=eligible,
        recommendation=dict(
            method=method, why=why, center=0 if role == "change" else None
        ),
    )
