"""Markdown analysis reports and display units."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

_MAX_REPORT_TEXT = 400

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

_VERDICT_LABELS = {
    "pass": "通过",
    "pass_with_warnings": "通过（含提示）",
    "review_required": "需人工复核",
    "fail": "未通过",
}


def _as_finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def infer_field_unit(name: str) -> str | None:
    """Return a unit only when a field name suffix makes it unambiguous."""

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


def map_unit_symbol(map_units: Any) -> str | None:
    if not isinstance(map_units, str):
        return None
    return _MAP_UNIT_SYMBOLS.get(map_units.strip().lower())


def _area_unit_for(map_units: Any) -> str:
    symbol = map_unit_symbol(map_units)
    return _AREA_UNIT_SYMBOLS.get(symbol or "", "平方地图单位")


# ---------------------------------------------------------------------------
# Report helpers
# ---------------------------------------------------------------------------


def _fmt_number(value: Any, *, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return f"{value:,}"
    number = _as_finite_float(value)
    if number is None:
        return _md(str(value))
    if number == 0:
        return "0"
    magnitude = abs(number)
    if magnitude >= 1_000_000_000 or magnitude < 0.001:
        return f"{number:.4g}"
    text = f"{number:,.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_bytes(value: Any) -> str:
    number = _as_finite_float(value)
    if number is None:
        return "—"
    size = float(number)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} TB"


def _md(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    return text.strip()


def _truncate(value: Any, limit: int = _MAX_REPORT_TEXT) -> str:
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _render_report(
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    qa: Mapping[str, Any],
    quality: Mapping[str, Any],
    summary: Mapping[str, Any],
    map_report: Mapping[str, Any] | None,
    provenance: Mapping[str, Any],
    decision_records: Mapping[str, Any] | None = None,
    methods_bundle: Mapping[str, Any] | None = None,
) -> str:
    lines: list[str] = []
    lines.append(f"# {_md(plan['goal'])}")
    lines.append("")
    lines.append(
        "> 智能空间分析研究报告（Phase 11.0 自动生成，可由 `analysis_audit.json` 复核）"
    )
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{provenance['generated_at_utc']}")
    lines.append(f"- 目标坐标系：`{_md(plan['crs'])}`")
    lines.append(f"- 输出目录：`{_md(provenance['output_dir'])}`")
    software = provenance.get("software") or {}
    lines.append(
        "- 运行环境：QGIS {qgis} · GDAL {gdal} · PROJ {proj} · Python {python}".format(
            qgis=_md(software.get("qgis") or "未知"),
            gdal=_md(software.get("gdal") or "未知"),
            proj=_md(software.get("proj") or "未知"),
            python=_md(software.get("python") or "未知"),
        )
    )
    lines.append(f"- 质量结论：**{_md(quality['verdict_label'])}**")
    lines.append("")

    lines.append("## 1. 研究目标")
    lines.append("")
    lines.append(_md(plan["goal"]))
    lines.append("")

    _append_method(lines, plan, provenance)
    _append_decisions(lines, decision_records, quality.get("audit_path"))
    _append_b02_methods(
        lines,
        methods_bundle=methods_bundle,
        plan=plan,
        results=results,
        qa=qa,
        map_report=map_report,
        provenance=provenance,
        decision_records=decision_records,
    )

    lines.append("## 4. 结果与质量检查")
    lines.append("")
    for index, (result, info) in enumerate(zip(results, qa["results"]), start=1):
        _append_result(result, lines, index, info)

    _append_conclusions(lines, quality, summary)

    _append_map(lines, map_report)

    lines.append("## 8. 可复现性")
    lines.append("")
    lines.append(f"- 计划指纹（SHA-256）：`{provenance['plan_fingerprint_sha256']}`")
    lines.append(f"- 结果指纹（SHA-256）：`{provenance['results_fingerprint_sha256']}`")
    lines.append(f"- 完整审计 JSON：`{_md(quality['audit_path'])}`")
    lines.append(
        "- 独立方法草稿与流程图：`workflow.mmd`、`methods_zh.md`、`methods_en.md`"
        "（均已脱敏本机绝对路径）。"
    )
    lines.append("- 输入/输出文件大小与完整 SHA-256 见审计 JSON 的 `provenance` 段。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _yes_no(value: Any) -> str:
    return "是" if value else "否"


def _status_label(status: str) -> str:
    return {"pass": "通过", "warning": "提示", "error": "错误"}.get(status, status)


def _flatten_metrics(
    metrics: Mapping[str, Any], prefix: str = ""
) -> Iterable[tuple[str, Any]]:
    for key, value in metrics.items():
        name = f"{prefix}{key}" if not prefix else f"{prefix}.{key}"
        if isinstance(value, Mapping):
            yield from _flatten_metrics(value, name)
        elif isinstance(value, (list, tuple, set)):
            if len(value) <= 8 and all(
                isinstance(item, (str, int, float, bool)) or item is None
                for item in value
            ):
                yield name, ", ".join(str(item) for item in value)
        else:
            yield name, value


def _metric_unit(key: str, metrics: Mapping[str, Any]) -> str | None:
    units = metrics.get("units")
    if isinstance(units, Mapping):
        for candidate in (key, key.split(".")[-1]):
            if isinstance(units.get(candidate), str):
                return str(units[candidate])
    unit = metrics.get("unit")
    if isinstance(unit, str) and "." not in key:
        return unit
    return infer_field_unit(key.split(".")[-1])


def _append_vector_details(lines, info):
    lines.append(
        f"- 要素数：{_fmt_number(info.get('feature_count'))}；"
        f"几何类型：{_md(info.get('geometry_type') or '未知')}"
    )
    geometry = info.get("geometry") or {}
    lines.append(
        "- 几何检查：空几何 {empty} 个，空值几何 {null} 个，无效几何 {invalid} 个，"
        "已检查 {checked} 个要素".format(
            empty=_fmt_number(geometry.get("empty")),
            null=_fmt_number(geometry.get("null")),
            invalid=_fmt_number(geometry.get("invalid")),
            checked=_fmt_number(geometry.get("checked")),
        )
    )
    if geometry.get("total_area") is not None:
        lines.append(
            f"- 总面积（地图单位）：{_fmt_number(geometry['total_area'])} "
            f"{_md(geometry.get('area_unit') or '平方地图单位')}"
        )
    if geometry.get("total_length") is not None:
        lines.append(
            f"- 总长度（地图单位）：{_fmt_number(geometry['total_length'])} "
            f"{_md(geometry.get('length_unit') or '地图单位')}"
        )
    fields = info.get("fields") or []
    numeric = [field for field in fields if field.get("kind") == "numeric"]
    categorical = [field for field in fields if field.get("kind") != "numeric"]
    if numeric:
        lines.append("")
        lines.append("**数值字段描述性统计（总体标准差）**")
        lines.append("")
        lines.append(
            "| 字段 | 类型 | 单位 | 非空 | 空值 | 最小值 | 最大值 | 均值 | 中位数 | 标"
            "准差 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for field in numeric:
            stats = field.get("statistics") or {}
            lines.append(
                f"| `{_md(field.get('name'))}` | {_md(field.get('type'))} | "
                f"{_md(field.get('unit') or '未标注单位')} | "
                f"{_fmt_number(stats.get('count'))} | "
                f"{_fmt_number(field.get('null_count'))} | "
                f"{_fmt_number(stats.get('min'))} | {_fmt_number(stats.get('max'))} | "
                f"{_fmt_number(stats.get('mean'))} | {_fmt_number(stats.get('median'))}"
                " | "
                f"{_fmt_number(stats.get('std_dev'))} |"
            )
    if categorical:
        lines.append("")
        lines.append("**分类/文本字段概况**")
        lines.append("")
        lines.append("| 字段 | 类型 | 非空 | 空值 | 不同取值 | 主要取值（计数） |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for field in categorical:
            top = "、".join(
                f"{entry.get('value')}（{_fmt_number(entry.get('count'))}）"
                for entry in (field.get("top_values") or [])
            ) or "—"
            distinct = field.get("distinct")
            if field.get("distinct_truncated"):
                distinct = f"≥{_fmt_number(distinct)}"
                top = "仅跟踪前若干类别，省略全表排名"
            lines.append(
                f"| `{_md(field.get('name'))}` | {_md(field.get('type'))} | "
                f"{_fmt_number(field.get('count'))} | "
                f"{_fmt_number(field.get('null_count'))} | "
                f"{_fmt_number(distinct)} | {_md(top)} |"
            )


def _append_result(result, lines, index, info):
    primary_badge = "（主结果）" if result["primary"] else ""
    lines.append(f"### 4.{index} `{_md(result['id'])}` {primary_badge}")
    lines.append("")
    lines.append(f"- 动作：`{_md(result['action'])}`")
    lines.append(f"- 数据集：`{_md(result['path'])}`")
    lines.append(f"- 可读取：{_md(_yes_no(info.get('readable')))}")
    layer_type = {"vector": "矢量", "raster": "栅格"}.get(
        info.get("layer_type"), info.get("layer_type") or "未知"
    )
    lines.append(f"- 数据类型：{_md(layer_type)}")
    crs = info.get("crs") or {}
    if crs:
        lines.append(
            f"- 坐标系：`{_md(crs.get('authid') or '未定义')}` "
            f"{_md(crs.get('description') or '')}"
        )
    if info.get("layer_type") == "vector":
        _append_vector_details(lines, info)
    elif info.get("layer_type") == "raster":
        lines.append(
            f"- 尺寸：{_fmt_number(info.get('width'))} × "
            f"{_fmt_number(info.get('height'))} 像元；"
            f"波段数：{_fmt_number(info.get('band_count'))}"
        )
        lines.append(
            f"- 有效像元（第 1 波段）：{_fmt_number(info.get('valid_cells'))}；"
            f"有效比例：{_fmt_number(info.get('valid_fraction'))}"
        )
        pixel = info.get("pixel_size") or {}
        pixel_unit = pixel.get("unit") or "地图单位"
        lines.append(
            f"- 像元大小：{_fmt_number(pixel.get('x'))} × "
            f"{_fmt_number(pixel.get('y'))} {_md(pixel_unit)}"
        )
        bands = info.get("bands") or []
        if bands:
            lines.append("")
            lines.append("**波段统计**")
            lines.append("")
            lines.append(
                "| 波段 | 数据类型 | 有效像元 | 空值像元 | 最小值 | 最大值 | 均值 | 标"
                "准差 | NoData |"
            )
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
            for band in bands:
                stats = band.get("statistics") or {}
                lines.append(
                    f"| {_fmt_number(band.get('index'))} | "
                    f"{_md(band.get('data_type') or '未知')} | "
                    f"{_fmt_number(band.get('valid_cells'))} | "
                    f"{_fmt_number(band.get('nodata_cells'))} | "
                    f"{_fmt_number(stats.get('min'))} | {_fmt_number(stats.get('max'))}"
                    " | "
                    f"{_fmt_number(stats.get('mean'))} | "
                    f"{_fmt_number(stats.get('std_dev'))} | "
                    f"{_fmt_number(band.get('no_data_value'))} |"
                )
    metrics = result.get("metrics")
    if isinstance(metrics, Mapping) and metrics:
        lines.append("")
        lines.append("**步骤指标**")
        lines.append("")
        lines.append("| 指标 | 数值 | 单位 |")
        lines.append("| --- | --- | --- |")
        for key, value in _flatten_metrics(metrics):
            unit = _metric_unit(key, metrics)
            lines.append(
                f"| `{_md(key)}` | "
                f"{_fmt_number(value) if not isinstance(value, str) else _md(value)} | "
                f"{_md(unit or '未声明')} |"
            )
    lines.append("")
    if info.get("warnings"):
        lines.append("检查提示：")
        lines.append("")
        for warning in info["warnings"]:
            lines.append(f"- {_md(warning)}")
        lines.append("")


def _append_method(lines, plan, provenance):
    lines.append("## 2. 输入数据")
    lines.append("")
    if plan["inputs"]:
        lines.append("| # | 路径 | 大小 | SHA-256（前 16 位） |")
        lines.append("| --- | --- | --- | --- |")
        digest_by_path = {
            os.path.normcase(str(item["path"])): item
            for item in provenance.get("inputs") or []
        }
        for index, raw in enumerate(plan["inputs"], start=1):
            entry = digest_by_path.get(os.path.normcase(str(Path(raw)))) or {}
            lines.append(
                f"| {index} | `{_md(raw)}` | {_fmt_bytes(entry.get('size_bytes'))} | "
                f"`{str(entry.get('sha256') or '—')[:16]}` |"
            )
    else:
        lines.append("未提供输入数据路径。")
    lines.append("")

    lines.append("## 3. 分析方法与执行步骤")
    lines.append("")
    if plan["steps"]:
        lines.append("| 步骤 | 动作 | 参数 |")
        lines.append("| --- | --- | --- |")
        for step in plan["steps"]:
            lines.append(
                f"| `{_md(step['id'])}` | `{_md(step['action'])}` | "
                f"`{_md(_truncate(json.dumps(step['params'], ensure_ascii=False)))}` |"
            )
    else:
        lines.append("计划未包含步骤。")
    lines.append("")
    crs_reason = plan.get("crs_reason")
    if isinstance(crs_reason, str) and crs_reason.strip():
        lines.append(f"目标坐标系说明：{_md(crs_reason)}")
        lines.append("")
    declared_units = plan.get("units")
    if isinstance(declared_units, Mapping) and declared_units:
        parts = [
            f"`{_md(key)}` = {_md(value)}"
            for key, value in declared_units.items()
            if value not in (None, "")
        ]
        if parts:
            lines.append("计划声明单位：" + "；".join(parts))
            lines.append("")
    if plan["warnings"]:
        lines.append("执行阶段警告：")
        lines.append("")
        for warning in plan["warnings"]:
            lines.append(f"- {_md(warning)}")
        lines.append("")


def _append_decisions(
    lines: list[str],
    decision_records: Mapping[str, Any] | None,
    audit_path: Any,
) -> None:
    if not isinstance(decision_records, Mapping) or not decision_records:
        return
    source_labels = {
        "actual_execution": "实际执行",
        "user_declared": "用户声明",
        "rule_recommended": "规则建议",
        "unknown": "未知",
    }
    status_labels = {
        "completed": "已完成",
        "failed": "失败",
        "not_executed": "未执行",
        "measured": "已实测",
        "unverified": "待核实",
    }
    counts = decision_records.get("summary_counts") or {}
    lines.append("### 3.1 决策追溯与计划/实际差异")
    lines.append("")
    lines.append(
        "- 决策记录版本：`{sv}` · 规则版本：`{rv}` · 上下文指纹：`{fp}`".format(
            sv=_md(decision_records.get("schema_version") or "—"),
            rv=_md(decision_records.get("rule_version") or "—"),
            fp=_md(str(decision_records.get("context_fingerprint") or "—")[:16]),
        )
    )
    lines.append(
        "- 步骤执行情况：计划 {p} 步，已完成 {c} 步，失败 {f} 步，未执行 {n} 步；"
        "计划与实际差异 {d} 项，待核实 {u} 项。".format(
            p=_fmt_number(counts.get("planned_steps", 0)),
            c=_fmt_number(counts.get("completed_steps", 0)),
            f=_fmt_number(counts.get("failed_steps", 0)),
            n=_fmt_number(counts.get("not_executed_steps", 0)),
            d=_fmt_number(counts.get("divergent_decisions", 0)),
            u=_fmt_number(counts.get("unverified_items", 0)),
        )
    )
    if audit_path:
        lines.append(f"- 完整逐步决策、事件与差异见审计 JSON：`{_md(audit_path)}`。")
    lines.append("")
    _append_decision_table(
        lines, decision_records.get("records") or [], status_labels, source_labels
    )
    unverified = decision_records.get("unverified_items") or []
    if unverified:
        lines.append("待核实项：")
        lines.append("")
        for item in unverified:
            step = _md(item.get("step_id") or "—")
            param = _md(item.get("parameter") or "—")
            reason = _md(item.get("reason") or "证据不足，需人工核实。")
            lines.append(f"- `{step}`（{param}）：{reason}")
        lines.append("")


def _append_decision_table(
    lines: list[str],
    records: Sequence[Mapping[str, Any]],
    status_labels: Mapping[str, str],
    source_labels: Mapping[str, str],
) -> None:
    if not records:
        return
    lines.append("| 决策项 | 步骤 | 状态 | 来源 | 计划 | 实际 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for rec in records:
        planned_val = rec.get("planned")
        actual_val = rec.get("actual")
        planned_txt = (
            "—"
            if planned_val is None
            else _truncate(json.dumps(planned_val, ensure_ascii=False), 80)
        )
        actual_txt = (
            "—"
            if actual_val is None
            else _truncate(json.dumps(actual_val, ensure_ascii=False), 80)
        )
        st = status_labels.get(
            str(rec.get("step_status")), str(rec.get("step_status") or "—")
        )
        src = source_labels.get(
            str(rec.get("source")), str(rec.get("source") or "未知")
        )
        lines.append(
            "| `{cat}:{param}` | `{step}` | {st} | {src} | `{pl}` | `{ac}` |".format(
                cat=_md(rec.get("category") or "—"),
                param=_md(rec.get("parameter") or "—"),
                step=_md(rec.get("step_id") or "—"),
                st=_md(st),
                src=_md(src),
                pl=_md(planned_txt),
                ac=_md(actual_txt),
            )
        )
    lines.append("")


def _append_b02_methods(
    lines: list[str],
    *,
    methods_bundle: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    qa: Mapping[str, Any],
    map_report: Mapping[str, Any] | None,
    provenance: Mapping[str, Any],
    decision_records: Mapping[str, Any] | None,
) -> None:
    if methods_bundle is None:
        from gismap_mcp.qgis_worker.analysis_methods import generate_methods_bundle

        methods_bundle = generate_methods_bundle(
            plan=plan,
            decision_records=decision_records,
            results=results,
            qa=qa,
            map_report=map_report,
            provenance=provenance,
            output_dir=str(provenance.get("output_dir") or "") or None,
        )
    val = methods_bundle.get("mermaid_validation") or {}
    patterns = ", ".join(methods_bundle.get("patterns") or ()) or "serial"
    status_txt = "通过" if val.get("valid") else "未通过"
    lines.extend(
        [
            "### 3.2 工作流依赖图（Mermaid）",
            "",
            (
                f"- 依赖解析状态：**{status_txt}** · 拓扑模式：`{patterns}` · "
                f"节点 {_fmt_number(val.get('node_count'))} 个 · "
                f"边 {_fmt_number(val.get('edge_count'))} 条 · "
                "独立源文件：`workflow.mmd`"
            ),
            "",
            "```mermaid",
            str(methods_bundle.get("mermaid") or "").rstrip(),
            "```",
            "",
            "### 3.3 可追溯步骤索引",
            "",
            str(methods_bundle.get("step_trace_table") or "").rstrip(),
            "",
            "### 3.4 方法草稿（中文 Methods）",
            "",
            str(methods_bundle.get("methods_zh_body") or "").rstrip(),
            "",
            "### 3.5 方法草稿（English Methods）",
            "",
            str(methods_bundle.get("methods_en_body") or "").rstrip(),
            "",
            "### 3.6 人工待确认清单",
            "",
            str(methods_bundle.get("checklist_zh") or "").rstrip(),
            "",
        ]
    )


def _append_conclusions(lines, quality, summary):
    lines.append("## 5. 质量结论与复核事项")
    lines.append("")
    counts = quality["counts"]
    lines.append(
        f"共 {counts['checks']} 项检查：通过 {counts['passed']} 项，"
        f"提示 {counts['warnings']} 项，错误 {counts['errors']} 项；"
        f"质量结论 **{_md(quality['verdict_label'])}**。"
    )
    lines.append("")
    problems = [
        check for check in quality["checks"] if check["status"] in ("error", "warning")
    ]
    if problems:
        lines.append("| 检查 | 状态 | 对象 | 说明 |")
        lines.append("| --- | --- | --- | --- |")
        for check in problems:
            lines.append(
                f"| `{_md(check['id'])}` | {_md(_status_label(check['status']))} | "
                f"{_md(check.get('result_id') or '全局')} | {_md(check['message'])} |"
            )
    else:
        lines.append("未发现需要复核的质量问题。")
    lines.append("")
    if summary.get("review_items"):
        lines.append("需要人工复核的事项：")
        lines.append("")
        for item in summary["review_items"]:
            lines.append(f"- {_md(item)}")
        lines.append("")

    lines.append("## 6. 解释与局限")
    lines.append("")
    for finding in summary.get("key_findings") or []:
        lines.append(f"- {_md(finding)}")
    lines.append("")
    for limitation in summary.get("limitations") or []:
        lines.append(f"- {_md(limitation)}")
    lines.append("")


def _append_map(lines, map_report):
    lines.append("## 7. 制图输出")
    lines.append("")
    if map_report is None:
        lines.append("本次未请求出版级地图输出（`make_map=False`）。")
    else:
        lines.append(
            f"- 制图结果：{_md('成功' if map_report.get('ok') else '未通过完整检查')}"
        )
        for label, key in (
            ("可编辑工程", "project_path"),
            ("布局模板", "qpt_path"),
            ("PNG", "png_path"),
            ("PDF", "pdf_path"),
        ):
            if map_report.get(key):
                lines.append(f"- {label}：`{_md(map_report[key])}`")
        if map_report.get("page_mm"):
            page = map_report["page_mm"] or {}
            lines.append(
                f"- 页面尺寸：{_fmt_number(page.get('width'))} × "
                f"{_fmt_number(page.get('height'))} mm"
            )
        if map_report.get("problems"):
            lines.append("- 诊断问题：")
            for problem in map_report["problems"]:
                lines.append(f"  - {_md(problem)}")
        notice = map_report.get("compliance_notice")
        if isinstance(notice, Mapping) and notice:
            lines.append(
                "- 地图合规提示："
                + _md(
                    notice.get("message")
                    or notice.get("text")
                    or "地图范围涉及中国，请按地图审核规定复核并标注审图号。"
                )
            )
        if map_report.get("error"):
            error = map_report["error"]
            lines.append(
                f"- 制图错误：{_md(error.get('type'))}: {_md(error.get('message'))}"
            )
    lines.append("")
