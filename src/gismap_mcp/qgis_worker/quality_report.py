"""Offline HTML quality reports."""

from html import escape
from pathlib import Path
from urllib.parse import quote

from .layout import safe_filename


def _design_summary(design):
    origin = {
        "request": "本次指定",
        "saved": "固定模板",
        "pinned": "个人设置",
        "learned": "反馈学习",
    }
    labels = {
        "title_pt": "标题字号",
        "panel_pt": "分图字号",
        "legend_pt": "图例字号",
        "ramp": "分级色带",
        "stack_colors": "堆叠配色",
        "palette": "色带",
        "legend": "图例位置",
        "north_arrow": "指北针",
        "ticks": "刻度",
        "captions": "分图标题",
        "scale_fraction": "比例尺最大宽度占比",
        "arrow_fraction": "指北针与图框短边比例",
    }
    rows = []
    for key, value in design["values"].items():
        source = origin.get(design["sources"].get(key), "模板或自动排版")
        shown = " ".join(value) if isinstance(value, list) else str(value)
        rows.append(f"<li>{labels[key]}　{escape(shown)}　{source}</li>")
    if rows:
        return (
            "<details><summary>查看实际版式与偏好来源</summary><ul>"
            + "".join(rows)
            + "</ul></details>"
        )
    return ""


def _candidate_cards(report, target, names, reasons, words):
    cards = []
    for row in report["candidates"]:
        name = row["variant"]["name"]
        label = names.get(name, name)
        selected = name == report["selected"]
        status = (
            "已选用"
            if selected
            else reasons.get(report["rejected_because"].get(name, ""), "未选用")
        )
        score = "淘汰" if row["score"] is None else f'{row["score"]:.2f} 分'
        image = ""
        if row.get("preview"):
            path = quote(Path(row["preview"]).relative_to(target.parent).as_posix())
            project = quote(
                Path(row["project_path"]).relative_to(target.parent).as_posix()
            )
            image = (
                f'<a href="{path}"><img src="{path}" alt="{escape(label)}"></a>'
                f'<a href="{project}">候选工程</a>'
            )
        c = row.get("composition", {})
        if c.get("center"):
            x, y = c["center"]
            lr, tb = c["blank_delta"]
            image += (
                f"<p>重心（距左、距顶） {x:.1%}、{y:.1%}"
                f"<br>留白差（左右、上下） {lr:+.1%}、{tb:+.1%}"
                f"<br>指北针占短边 "
                f"{'、'.join(f'{v:.1%}' for v in c['arrow_ratios']) or '—'}"
                f"　标题字号比 {c.get('title_body_ratio') or '—'}</p>"
            )
        warnings = escape(" · ".join(row["warnings"]))
        lr = row.get("layout_review")
        if isinstance(lr, dict) and lr.get("available"):
            image += (
                f"<p>自动版面评估 {lr['score']:.1f} 分　碰撞 "
                f"{lr['collision_count']} 处　"
                f"越界 {len(lr.get('overflow') or [])} 项　缺失注记 "
                f"{lr['missing_labels']} 条</p>"
            )
        al = row.get("adaptive_layout")
        if isinstance(al, dict) and al.get("map_occupancy") is not None:
            image += (f'<p>自适应有效图幅占比 {al["map_occupancy"]:.1%}　'
                      f'纵横比贴合 {al.get("aspect_match_ratio", 1.0):.1%}</p>')
        positions = row.get("visual", {}).get("positions", {})
        if positions:
            image += (
                f"<p>指北针 {words.get(positions.get('north_arrow'), '—')}　图例 "
                f"{words.get(positions.get('legend'), '图外')}</p>"
            )
        cards.append(
            f'<article class="{"chosen" if selected else ""}">'
            f'<h2>{escape(label)} ｜ {score}</h2>'
            f"<p>{status}</p>{image}<p>注记 {row.get('labels', '—')}　图框占比 "
            f"{row.get('frame_fraction', 0):.1%}</p><small>{warnings}</small></article>"
        )
    return cards


def _audit_summary(report, words, reasons, names):
    clear = report["candidates"][0].get("visual", {}).get("clear_fraction", {})
    fractions = "　".join(f"{words[k]} {value:.1%}" for k, value in clear.items())
    audit = (
        f"<p>基础版四角留白率（剔除图饰后采样）　{fractions}</p>" if fractions else ""
    )
    q = report["final"].get("print_quality", {})
    if report.get("design"):
        audit += _design_summary(report["design"])
    if "ink_fraction" in q:
        audit += (
            f"<p>空白网格 {q['blank_tile_fraction']:.1%}　非白像素 "
            f"{q['ink_fraction']:.1%}　"
            f"最小排版字号 {q.get('min_pt') or '—'}"
            f" pt　标题与正文中位字号比 {q.get('title_body_ratio') or '—'}"
            f"　{'、'.join(reasons[k] for k in q['flags']) or '未触发版式提示'}</p>"
        )
    for fmt, group in report["final"].get("series", {}).items():
        audit += (
            f"<p>{escape(fmt.upper())}　{group['panels']} 幅联排　图框最大偏差 "
            f"{group['frame_error_mm']} mm"
            f"　共享注记最大偏移 {group['max_label_drift_mm']} mm　未匹配 "
            f"{group['unmatched']} 组</p>"
        )
    for key in report["final"].get("unmet_preferences", []):
        label = "指北针" if key == "north_arrow" else "图例"
        audit += f"<p>{label}位置未满足指定偏好，请复核。</p>"
    skipped = report.get("skipped_candidates") or []
    if skipped:
        skip_text = "；".join(
            f"{names.get(item['name'], item['name'])}（"
            f"{escape(str(item.get('reason', '')))}"
            + (
                f" → {names.get(item['equivalent_to'], item['equivalent_to'])}"
                if item.get("equivalent_to")
                else ""
            )
            + "）"
            for item in skipped
        )
        audit += f"<p>渲染前跳过候选：{skip_text}</p>"
    return audit


def review_page(report, target, title):
    """Offline, relocatable visual comparison alongside the machine-readable audit."""
    names = {
        "baseline": "基础版",
        "alternative": "备选版",
        "repair": "调整版",
        "visual": "留白优化版",
        "review85_fix_1": "自动避让版 1",
        "review85_fix_2": "自动避让版 2",
    }
    reasons = {
        "balance": "视觉重心偏离较多",
        "blank_asymmetry": "两侧留白差异较大",
        "proportions": "图饰比例偏离建议范围",
        "breathing_room": "图例周围空间较小",
        "failed_export_checks": "导出检查未通过",
        "tie_prefer_earlier": "同分，优先保留较早方案",
        "review_warnings": "存在审图提示",
        "unused_page": "图框占比较低",
        "font_reduction": "字号缩减较多",
        "lost_labels": "保留注记较少",
        "changed_cells": "改动像元较多",
        "warnings": "审图扣分较多",
        "placement": "图例或指北针位置未满足偏好",
        "density": "内容密度异常",
        "whitespace": "整页留白较多",
        "small_text": "小字过多",
        "hierarchy": "标题层级不足",
        "layout_review": "版面碰撞或越界扣分较多",
        "regression_guard": "触发回归保护，保留原方案",
    }
    words = {
        "top-left": "左上",
        "top-right": "右上",
        "bottom-left": "左下",
        "bottom-right": "右下",
        "middle-right": "右侧",
        "middle-left": "左侧",
    }
    cards = _candidate_cards(report, target, names, reasons, words)
    stem = quote(safe_filename(target.stem))
    state = "需人工复核" if report["review_required"] else "导出检查通过"
    audit = _audit_summary(report, words, reasons, names)
    return (
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">"""
        f"""<title>候选图比较</title>
<style>body{{background:#f2f5f5;color:#183442;"""
        f"""max-width:1250px;margin:auto;padding:3%;font:16px/1.5 sans-serif}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px}}
article{{background:white;padding:18px;border:2px solid #d5dfe1;border-radius:12px}}
.chosen{{border-color:#008674}} img{{width:100%;height:45vh;object-fit:contain}}"""
        f""" a{{color:#00695f}}
small{{color:#924021}}h2{{font-size:19px}}</style>
<h1>{escape(str(title or target.stem))}</h1>
{audit}
<p>{state}　{report["plan"]["dpi"]} DPI　最终注记 {report["final"]["labels"]} 条
<a href="{stem}.png">PNG</a>　<a href="{stem}.pdf">PDF</a>　"""
        f"""<a href="{quote(target.name)}">QGIS 工程</a>
<a href="{quote(target.with_suffix(".quality.json").name)}">评分明细</a></p>
<main>{"".join(cards)}</main><p>点击预览图可放大。预览采用 """
        f"""{report.get("preview_dpi") or report["plan"]["dpi"]} DPI。
先排除未通过导出检查的候选，再优先选择无审图提示的方案。分数仅供本轮比较。
请在正式使用前核对地理内容、色阶和注记位置。</p></html>"""
    )
