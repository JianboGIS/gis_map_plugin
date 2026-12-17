"""Bilingual Methods draft rendering (Chinese & English) for 0.9.0 B02."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from gismap_mcp.qgis_worker.analysis_mermaid import sanitize_text_paths

SOURCE_LABELS_ZH = {
    "actual_execution": "实际执行",
    "user_declared": "用户声明",
    "rule_recommended": "规则建议",
    "unknown": "未知",
}
SOURCE_LABELS_EN = {
    "actual_execution": "actual execution",
    "user_declared": "caller-declared",
    "rule_recommended": "rule-recommended",
    "unknown": "unknown",
}
STATUS_LABELS_ZH = {
    "completed": "已完成",
    "failed": "失败",
    "not_executed": "未执行",
    "measured": "已实测",
    "unverified": "待核实",
}
STATUS_LABELS_EN = {
    "completed": "completed",
    "failed": "failed",
    "not_executed": "not executed",
    "measured": "measured",
    "unverified": "unverified",
}


def md_escape(
    value: Any, *, known_paths: Sequence[str] = (), output_dir: str | None = None
) -> str:
    if value is None:
        return "—"
    text = sanitize_text_paths(
        str(value), known_paths=known_paths, output_dir=output_dir
    )
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    return text.strip() or "—"


def md_code(
    value: Any, *, known_paths: Sequence[str] = (), output_dir: str | None = None
) -> str:
    if value is None:
        return "`—`"
    text = sanitize_text_paths(
        str(value), known_paths=known_paths, output_dir=output_dir
    )
    text = text.replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return "`—`"
    return f"`` {text} ``" if "`" in text else f"`{text}`"


def fmt_num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value:,}"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(num):
        return "—"
    if num == 0:
        return "0"
    if abs(num) >= 1_000_000_000 or abs(num) < 0.001:
        return f"{num:.4g}"
    return f"{num:,.4f}".rstrip("0").rstrip(".") or "0"


def fmt_json_compact(
    value: Any,
    *,
    known_paths: Sequence[str] = (),
    output_dir: str | None = None,
    limit: int = 140,
) -> str:
    if value is None:
        return "—"
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    cleaned = sanitize_text_paths(raw, known_paths=known_paths, output_dir=output_dir)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def step_params_phrase(step: Mapping[str, Any], *, lang: str) -> str:
    eff = step.get("effective_params") or {}
    planned = step.get("planned_params") or {}
    bits: list[str] = []
    dist = (
        eff.get("distance_m")
        if eff.get("distance_m") is not None
        else planned.get("distance_m")
    )
    if dist is not None:
        unit = eff.get("distance_unit") or "metres"
        if lang == "zh" and str(unit).lower() in {
            "meter",
            "meters",
            "metre",
            "metres",
        }:
            unit_txt = "米（meters）"
        else:
            unit_txt = str(unit)
        bits.append(f"distance={fmt_num(dist)} {unit_txt}")
    if planned.get("segments") is not None:
        bits.append(f"segments={fmt_num(planned['segments'])}")
    if planned.get("dissolve") is not None:
        bits.append(f"dissolve={'true' if planned['dissolve'] else 'false'}")
    tcrs = eff.get("target_crs") or planned.get("target_crs")
    if tcrs:
        bits.append(f"target_crs={tcrs}")
    resamp = eff.get("resampling") or planned.get("resampling")
    if resamp:
        bits.append(f"resampling={resamp}")
    op = eff.get("operation") or planned.get("operation")
    if op:
        bits.append(f"operation={op}")
    stats = eff.get("statistics") or planned.get("statistics")
    if stats:
        bits.append(f"statistics={','.join(str(s) for s in stats)}")
    band = eff.get("band") or planned.get("band")
    if band is not None:
        bits.append(f"band={fmt_num(band)}")
    pred = eff.get("predicate") or planned.get("predicate")
    if pred:
        bits.append(f"predicate={pred}")
    return "; ".join(bits)


_EN_AREA_UNITS = {
    "平方米": "sq m",
    "平方千米": "sq km",
    "平方英尺": "sq ft",
    "平方度": "sq degrees",
    "平方地图单位": "sq map units",
}


def step_metrics_phrase(step: Mapping[str, Any], *, lang: str) -> str:
    m = step.get("metrics") or {}
    qa = step.get("qa_info") or {}
    bits: list[str] = []
    fc = (
        qa.get("feature_count")
        if qa.get("feature_count") is not None
        else m.get("feature_count")
    )
    if fc is not None:
        bits.append(
            f"要素数 {fmt_num(fc)}" if lang == "zh" else f"{fmt_num(fc)} features"
        )
    geom = qa.get("geometry") or {}
    if geom.get("total_area") is not None:
        au_raw = str(geom.get("area_unit") or "平方地图单位")
        au = _EN_AREA_UNITS.get(au_raw, au_raw) if lang == "en" else au_raw
        bits.append(
            f"总面积 {fmt_num(geom['total_area'])} {au}"
            if lang == "zh"
            else f"total area {fmt_num(geom['total_area'])} {au}"
        )
    elif m.get("total_area") is not None:
        bits.append(
            f"总面积 {fmt_num(m['total_area'])} 平方米"
            if lang == "zh"
            else f"total area {fmt_num(m['total_area'])} sq m"
        )
    if qa.get("width") and qa.get("height"):
        w_s, h_s = fmt_num(qa["width"]), fmt_num(qa["height"])
        vc_s = fmt_num(qa.get("valid_cells"))
        bits.append(
            f"栅格尺寸 {w_s}×{h_s}（有效像元 {vc_s}）"
            if lang == "zh"
            else f"grid {w_s}×{h_s} ({vc_s} valid cells)"
        )
    cols = m.get("statistics_columns")
    if cols:
        c_txt = ", ".join(str(c) for c in cols)
        bits.append(
            f"输出字段 {c_txt}" if lang == "zh" else f"output fields {c_txt}"
        )
    return "；".join(bits) if lang == "zh" else "; ".join(bits)


def _step_extras_zh(step: Mapping[str, Any], algo: str) -> list[str]:
    parts: list[str] = []
    accel = step.get("acceleration") or {}
    if accel.get("fallback_occurred"):
        reason = md_escape(accel.get("fallback_reason") or "未说明")
        parts.append(
            f"；注意：加速通道回退至 `{md_escape(algo)}`（原因：`{reason}`）"
        )
    for rep in step.get("geometry_reports") or ():
        if rep.get("repaired"):
            bef = fmt_num(rep.get("invalid_before"))
            aft = fmt_num(rep.get("invalid_after"))
            cnt = fmt_num(rep.get("repaired_count"))
            fix_a = md_escape(rep.get("fix_algorithm") or "native:fixgeometries")
            parts.append(
                f"；几何修复（副本）：无效几何 {bef} → {aft} 个"
                f"（修复 {cnt} 个，算法 `{fix_a}`）"
            )
    for k, al in (step.get("alignments") or {}).items():
        if isinstance(al, Mapping) and (
            al.get("changed") or al.get("auto_reprojected")
        ):
            alg = md_escape(al.get("algorithm_id") or "qgis")
            resamp = md_escape(al.get("resampling") or "n/a")
            parts.append(
                f"；运行时对齐 `{md_escape(k)}`（算法 `{alg}`，重采样 `{resamp}`）"
            )
    return parts


def _step_extras_en(step: Mapping[str, Any], algo: str) -> list[str]:
    parts: list[str] = []
    accel = step.get("acceleration") or {}
    if accel.get("fallback_occurred"):
        reason = md_escape(accel.get("fallback_reason") or "unspecified")
        parts.append(
            f"; acceleration fell back to `{md_escape(algo)}` (reason: `{reason}`)"
        )
    for rep in step.get("geometry_reports") or ():
        if rep.get("repaired"):
            bef = fmt_num(rep.get("invalid_before"))
            aft = fmt_num(rep.get("invalid_after"))
            cnt = fmt_num(rep.get("repaired_count"))
            fix_a = md_escape(rep.get("fix_algorithm") or "native:fixgeometries")
            parts.append(
                f"; geometry repair on copy: invalid {bef} -> {aft} "
                f"({cnt} repaired via `{fix_a}`)"
            )
    for k, al in (step.get("alignments") or {}).items():
        if isinstance(al, Mapping) and (
            al.get("changed") or al.get("auto_reprojected")
        ):
            alg = md_escape(al.get("algorithm_id") or "qgis")
            resamp = md_escape(al.get("resampling") or "n/a")
            parts.append(
                f"; runtime `{md_escape(k)}` on copy (`{alg}`, resampling=`{resamp}`)"
            )
    return parts


def _format_step_zh(
    step: Mapping[str, Any], kp: Sequence[str], out_dir: str | None
) -> str:
    sid = step["step_id"]
    decs = ", ".join(step["decision_ids"])
    cite = f"[step:{sid}" + (f"; dec:{decs}" if decs else "") + "]"
    status = step["status"]
    p_txt = step_params_phrase(step, lang="zh")
    if status == "completed":
        algo = step["actual_algorithm"] or step["planned_action"]
        m_txt = step_metrics_phrase(step, lang="zh")
        st_lbl = STATUS_LABELS_ZH["completed"]
        src_lbl = SOURCE_LABELS_ZH["actual_execution"]
        parts = [
            f"- **步骤 `{md_escape(sid)}`**（{st_lbl}，{src_lbl}）："
            f"计划动作 `{md_escape(step['planned_action'])}`，"
            f"实际执行算法 `{md_escape(algo)}`"
        ]
        if p_txt:
            parts.append(
                f"，参数：{md_escape(p_txt, known_paths=kp, output_dir=out_dir)}"
            )
        if step.get("output_label"):
            parts.append(f"，输出 `{md_escape(step['output_label'])}`")
        if m_txt:
            parts.append(
                f"（实测：{md_escape(m_txt, known_paths=kp, output_dir=out_dir)}）"
            )
        parts.extend(_step_extras_zh(step, algo))
        parts.append(f"。{cite}")
        return "".join(parts)
    if status == "failed":
        err = step.get("error") or {}
        st_lbl = STATUS_LABELS_ZH["failed"]
        src_lbl = SOURCE_LABELS_ZH["actual_execution"]
        code = md_escape(err.get("code") or "STEP_FAILED")
        msg = md_escape(
            err.get("message") or "未提供详细信息",
            known_paths=kp,
            output_dir=out_dir,
        )
        return (
            f"- **步骤 `{md_escape(sid)}`**（{st_lbl}，{src_lbl}）："
            f"计划动作 `{md_escape(step['planned_action'])}` 执行失败"
            f"（错误码 `{code}`：{msg}），未生成可用输出。{cite}"
        )
    reason = md_escape(
        step.get("not_executed_reason") or "未执行",
        known_paths=kp,
        output_dir=out_dir,
    )
    st_lbl = STATUS_LABELS_ZH["not_executed"]
    src_lbl = SOURCE_LABELS_ZH.get(step["source"], "规则建议")
    p_clause = (
        f"（计划参数：{md_escape(p_txt, known_paths=kp, output_dir=out_dir)}）"
        if p_txt
        else ""
    )
    return (
        f"- **步骤 `{md_escape(sid)}`**（{st_lbl}，{src_lbl}）："
        f"计划动作 `{md_escape(step['planned_action'])}`{p_clause}"
        f"；状态：{reason}，不得视为已执行。{cite}"
    )


def _format_step_en(
    step: Mapping[str, Any], kp: Sequence[str], out_dir: str | None
) -> str:
    sid = step["step_id"]
    decs = ", ".join(step["decision_ids"])
    cite = f"[step:{sid}" + (f"; dec:{decs}" if decs else "") + "]"
    status = step["status"]
    p_txt = step_params_phrase(step, lang="en")
    if status == "completed":
        algo = step["actual_algorithm"] or step["planned_action"]
        m_txt = step_metrics_phrase(step, lang="en")
        st_lbl = STATUS_LABELS_EN["completed"]
        src_lbl = SOURCE_LABELS_EN["actual_execution"]
        parts = [
            f"- **Step `{md_escape(sid)}`** ({st_lbl}, {src_lbl}): "
            f"planned `{md_escape(step['planned_action'])}`, "
            f"executed `{md_escape(algo)}`"
        ]
        if p_txt:
            parts.append(
                f" with {md_escape(p_txt, known_paths=kp, output_dir=out_dir)}"
            )
        if step.get("output_label"):
            parts.append(f", producing `{md_escape(step['output_label'])}`")
        if m_txt:
            parts.append(
                f" (measured: {md_escape(m_txt, known_paths=kp, output_dir=out_dir)})"
            )
        parts.extend(_step_extras_en(step, algo))
        parts.append(f". {cite}")
        return "".join(parts)
    if status == "failed":
        err = step.get("error") or {}
        st_lbl = STATUS_LABELS_EN["failed"]
        src_lbl = SOURCE_LABELS_EN["actual_execution"]
        code = md_escape(err.get("code") or "STEP_FAILED")
        msg = md_escape(
            err.get("message") or "no details", known_paths=kp, output_dir=out_dir
        )
        return (
            f"- **Step `{md_escape(sid)}`** ({st_lbl}, {src_lbl}): "
            f"planned `{md_escape(step['planned_action'])}` failed "
            f"(`{code}`: {msg}); no output produced. {cite}"
        )
    reason = md_escape(
        step.get("not_executed_reason") or "not executed",
        known_paths=kp,
        output_dir=out_dir,
    )
    st_lbl = STATUS_LABELS_EN["not_executed"]
    src_lbl = SOURCE_LABELS_EN.get(step["source"], "rule-recommended")
    p_clause = (
        f" (planned: {md_escape(p_txt, known_paths=kp, output_dir=out_dir)})"
        if p_txt
        else ""
    )
    return (
        f"- **Step `{md_escape(sid)}`** ({st_lbl}, {src_lbl}): "
        f"planned `{md_escape(step['planned_action'])}`{p_clause}"
        f"; status: {reason} (not treated as executed). {cite}"
    )


def _input_lines_zh(
    inputs: Sequence[Mapping[str, Any]], kp: Sequence[str], out_dir: str | None
) -> list[str]:
    out: list[str] = []
    for inp in inputs:
        sha = inp.get("sha256_prefix")
        sha_txt = f"，SHA-256 前缀 `{sha}`" if sha else ""
        if inp["upstream_source"] == "user_declared":
            decl = md_code(
                fmt_json_compact(
                    inp["upstream_declared"], known_paths=kp, output_dir=out_dir
                )
            )
            up_txt = (
                f"上游来源为**用户声明**（`options.upstream`={decl}，"
                "未经文件头独立核验）"
            )
        else:
            up_txt = "上游处理与重采样历史**未知**（未作推断，已列入待核实清单）"
        ru_txt = ""
        if inp["layer_type"] == "raster":
            ru_dec = (
                f" [dec:{inp['raster_unit_decision_id']}]"
                if inp.get("raster_unit_decision_id")
                else ""
            )
            if inp.get("raster_unit_source") == "user_declared":
                uv = md_escape(inp["raster_unit_value"])
                ru_txt = f"；像元物理单位由用户声明为 `{uv}`{ru_dec}"
            else:
                ru_txt = (
                    "；像元物理单位**未知**"
                    f"（按原始存储值使用，未做单位换算）{ru_dec}"
                )
        fn = md_escape(inp["filename"])
        lt = md_escape(inp["layer_type"])
        sc = md_escape(inp["source_crs"])
        cite = f"[step:{inp['step_id']}; dec:{inp['upstream_decision_id']}]"
        out.append(
            f"- 输入 `{fn}`（类型 `{lt}`，原坐标系 `{sc}`{sha_txt}）："
            f"{up_txt}{ru_txt}。{cite}"
        )
    return out


def _input_lines_en(
    inputs: Sequence[Mapping[str, Any]], kp: Sequence[str], out_dir: str | None
) -> list[str]:
    out: list[str] = []
    for inp in inputs:
        sha = inp.get("sha256_prefix")
        sha_txt = f", SHA-256 prefix `{sha}`" if sha else ""
        if inp["upstream_source"] == "user_declared":
            decl = md_code(
                fmt_json_compact(
                    inp["upstream_declared"], known_paths=kp, output_dir=out_dir
                )
            )
            up_txt = (
                f"upstream provenance was **caller-declared** via "
                f"`options.upstream`={decl} (not independently verified from headers)"
            )
        else:
            up_txt = (
                "upstream processing and resampling history is **unknown** "
                "(not inferred; listed for manual verification)"
            )
        ru_txt = ""
        if inp["layer_type"] == "raster":
            ru_dec = (
                f" [dec:{inp['raster_unit_decision_id']}]"
                if inp.get("raster_unit_decision_id")
                else ""
            )
            if inp.get("raster_unit_source") == "user_declared":
                uv = md_escape(inp["raster_unit_value"])
                ru_txt = f"; physical value unit caller-declared as `{uv}`{ru_dec}"
            else:
                ru_txt = (
                    "; physical value unit is **unknown** "
                    f"(stored values used without conversion){ru_dec}"
                )
        fn = md_escape(inp["filename"])
        lt = md_escape(inp["layer_type"])
        sc = md_escape(inp["source_crs"])
        cite = f"[step:{inp['step_id']}; dec:{inp['upstream_decision_id']}]"
        out.append(
            f"- Input `{fn}` (`{lt}`, source CRS `{sc}`{sha_txt}): "
            f"{up_txt}{ru_txt}. {cite}"
        )
    return out


def _map_lines_zh(m: Mapping[str, Any]) -> list[str]:
    lines = ["", "**4. 制图符号化**", ""]
    if not m["requested"]:
        lines.append(
            "- 本次未请求出版制图（`make_map=false`，状态：未执行）。"
            f"[step:{m['step_id']}; dec:{m['decision_id']}]"
        )
        return lines
    if not m["ok"]:
        err_txt = md_escape(m.get("error") or "未知错误")
        cite = f"[step:{m['step_id']}; dec:{m['decision_id']}]"
        lines.append(f"- 制图输出失败（{err_txt}）。{cite}")
        return lines
    ast, pst = m.get("actual_style") or {}, m.get("planned_style") or {}
    div_txt = (
        f"（计划分级 {fmt_num(pst.get('classes'))} 级"
        f" → 实际 {fmt_num(ast.get('classes'))} 级）"
        if m.get("diverged")
        else ""
    )
    preset = md_escape(m.get("preset") or "standard_a4_portrait")
    rend = md_escape(ast.get("renderer") or "—")
    fld = md_escape(ast.get("field") or "—")
    mode = md_escape(ast.get("mode") or "—")
    cls_n = fmt_num(ast.get("classes"))
    pal = md_escape(ast.get("palette") or "—")
    lines.append(
        f"- 使用预设 `{preset}` 导出出版地图，实际渲染 `{rend}`，"
        f"字段 `{fld}`，方法 `{mode}`，分级 `{cls_n}` 级{div_txt}，"
        f"色带 `{pal}`（实际执行）。[step:{m['step_id']}; dec:{m['decision_id']}]"
    )
    return lines


def _map_lines_en(m: Mapping[str, Any]) -> list[str]:
    lines = ["", "**4. Cartographic Symbology**", ""]
    if not m["requested"]:
        lines.append(
            "- Publication map styling was not requested (`make_map=false`; "
            f"status: not executed). [step:{m['step_id']}; dec:{m['decision_id']}]"
        )
        return lines
    if not m["ok"]:
        err_txt = md_escape(m.get("error") or "unknown error")
        lines.append(
            f"- Map generation failed ({err_txt}). "
            f"[step:{m['step_id']}; dec:{m['decision_id']}]"
        )
        return lines
    ast, pst = m.get("actual_style") or {}, m.get("planned_style") or {}
    div_txt = (
        f" (planned {fmt_num(pst.get('classes'))} classes"
        f" -> actual {fmt_num(ast.get('classes'))})"
        if m.get("diverged")
        else ""
    )
    preset = md_escape(m.get("preset") or "standard_a4_portrait")
    rend = md_escape(ast.get("renderer") or "—")
    fld = md_escape(ast.get("field") or "—")
    mode = md_escape(ast.get("mode") or "—")
    cls_n = fmt_num(ast.get("classes"))
    pal = md_escape(ast.get("palette") or "—")
    lines.append(
        f"- Exported layout `{preset}` with `{rend}` renderer, "
        f"field `{fld}`, method `{mode}`, `{cls_n}` classes{div_txt}, "
        f"palette `{pal}` (actual execution). "
        f"[step:{m['step_id']}; dec:{m['decision_id']}]"
    )
    return lines


def render_methods_zh(ctx: Mapping[str, Any]) -> str:
    """Render traceable Chinese Methods draft without leaking local paths."""
    kp, out_dir = ctx["known_paths"], ctx["output_dir"]
    c, state = ctx["counts"], ctx["execution_state"]
    state_banner = {
        "completed": f"全部计划步骤已执行（{c['completed']}/{c['planned']} 完成）。",
        "completed_with_qa_errors": (
            f"步骤已运行（{c['completed']}/{c['planned']}），"
            "但质量检查存在错误，需复核。"
        ),
        "partial_failed": (
            f"执行在失败步骤处中断（计划 {c['planned']} 步："
            f"已完成 {c['completed']} 步、失败 {c['failed']} 步、"
            f"未执行 {c['not_executed']} 步）。"
        ),
        "plan_only": (
            f"当前为仅规划模式（plan-only，零写盘）：计划 {c['planned']} 步均未执行。"
        ),
        "partial_executed": (
            f"仅部分步骤执行（已完成 {c['completed']}/{c['planned']} 步，"
            f"未执行 {c['not_executed']} 步）。"
        ),
    }[state]
    fp16 = ctx["context_fingerprint"][:16] or "—"
    sv, rv = md_escape(ctx["schema_version"]), md_escape(ctx["rule_version"])
    lines = [
        f"**执行状态**：{state_banner}"
        f"（决策版本 `{sv}` · 规则 `{rv}` · 上下文 `{fp16}`）",
        "",
    ]
    sw = ctx.get("software") or {}
    if any(sw.get(k) for k in ("qgis", "gdal", "proj", "python")):
        lines.extend(
            [
                "**软件环境**：QGIS {q} · GDAL {g} · PROJ {p} · Python {py}。".format(
                    q=md_escape(sw.get("qgis") or "未知"),
                    g=md_escape(sw.get("gdal") or "未知"),
                    p=md_escape(sw.get("proj") or "未知"),
                    py=md_escape(sw.get("python") or "未知"),
                ),
                "",
            ]
        )
    lines.extend(["**1. 输入数据与上游来源**", ""])
    lines.extend(_input_lines_zh(ctx["inputs"], kp, out_dir))
    crs = ctx["crs"]
    crs_src = SOURCE_LABELS_ZH.get(crs["source"], crs["source"])
    crs_act = (
        f"，实测输出坐标系 `{md_escape(crs['actual_crs'])}`（实际执行）"
        if crs.get("actual_crs")
        else "（尚未产生已核验输出坐标系）"
    )
    zone_txt = (
        f"，方法 `{md_escape(crs['method'])}`"
        + (f" 第 {fmt_num(crs['zone'])} 带" if crs.get("zone") else "")
        if crs.get("method")
        else ""
    )
    lines.extend(
        [
            "",
            "**2. 空间参考与单位**",
            "",
            f"- 目标坐标系 `{md_escape(crs['planned_crs'])}`"
            f"（来源：{crs_src}{zone_txt}）{crs_act}。"
            f"[step:{crs['step_id']}; dec:{crs['decision_id']}]",
            "",
            "**3. 空间分析流程（按步骤追踪）**",
            "",
        ]
    )
    lines.extend(_format_step_zh(step, kp, out_dir) for step in ctx["steps"])
    lines.extend(_map_lines_zh(ctx["map_styling"]))
    return "\n".join(lines) + "\n"


def render_methods_en(ctx: Mapping[str, Any]) -> str:
    """Render traceable English Methods draft without leaking local paths."""
    kp, out_dir = ctx["known_paths"], ctx["output_dir"]
    c, state = ctx["counts"], ctx["execution_state"]
    state_banner = {
        "completed": (
            f"All planned steps executed ({c['completed']}/{c['planned']} completed)."
        ),
        "completed_with_qa_errors": (
            f"Execution finished ({c['completed']}/{c['planned']} steps), "
            "but QA errors require review."
        ),
        "partial_failed": (
            f"Execution aborted on failure (planned {c['planned']}: "
            f"{c['completed']} completed, {c['failed']} failed, "
            f"{c['not_executed']} not executed)."
        ),
        "plan_only": (
            f"Plan-only dry run (zero disk writes): "
            f"0/{c['planned']} planned steps executed."
        ),
        "partial_executed": (
            f"Partial execution ({c['completed']}/{c['planned']} completed, "
            f"{c['not_executed']} not executed)."
        ),
    }[state]
    fp16 = ctx["context_fingerprint"][:16] or "—"
    sv, rv = md_escape(ctx["schema_version"]), md_escape(ctx["rule_version"])
    lines = [
        f"**Execution Status**: {state_banner} "
        f"(schema `{sv}` · rules `{rv}` · context `{fp16}`)",
        "",
    ]
    sw = ctx.get("software") or {}
    if any(sw.get(k) for k in ("qgis", "gdal", "proj", "python")):
        lines.extend(
            [
                "**Software Environment**: QGIS {q} · GDAL {g} · PROJ {p} · "
                "Python {py}.".format(
                    q=md_escape(sw.get("qgis") or "unknown"),
                    g=md_escape(sw.get("gdal") or "unknown"),
                    p=md_escape(sw.get("proj") or "unknown"),
                    py=md_escape(sw.get("python") or "unknown"),
                ),
                "",
            ]
        )
    lines.extend(["**1. Input Datasets and Upstream Provenance**", ""])
    lines.extend(_input_lines_en(ctx["inputs"], kp, out_dir))
    crs = ctx["crs"]
    crs_src = SOURCE_LABELS_EN.get(crs["source"], crs["source"])
    crs_act = (
        f"; measured output CRS `{md_escape(crs['actual_crs'])}` (actual execution)"
        if crs.get("actual_crs")
        else " (no verified output CRS yet)"
    )
    zone_txt = (
        f", method `{md_escape(crs['method'])}`"
        + (f" zone {fmt_num(crs['zone'])}" if crs.get("zone") else "")
        if crs.get("method")
        else ""
    )
    lines.extend(
        [
            "",
            "**2. Coordinate Reference System and Units**",
            "",
            f"- Target CRS `{md_escape(crs['planned_crs'])}` "
            f"({crs_src}{zone_txt}){crs_act}. "
            f"[step:{crs['step_id']}; dec:{crs['decision_id']}]",
            "",
            "**3. Analytical Workflow (Step-by-Step Traceability)**",
            "",
        ]
    )
    lines.extend(_format_step_en(step, kp, out_dir) for step in ctx["steps"])
    lines.extend(_map_lines_en(ctx["map_styling"]))
    return "\n".join(lines) + "\n"
