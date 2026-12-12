"""Opt-in, deterministic layout search using rendered QGIS output."""

from collections import Counter
from dataclasses import replace
from html import escape
import json
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from .layout import LayoutError, _auto_preset_name, _canonical, _layer_path, export_map, safe_filename


def _invalid(message):
    raise LayoutError(message, code="INVALID_PARAMETER")


def plan(params):
    opts = params["quality_loop"]
    if not isinstance(opts, dict) or set(opts) - {"purpose", "dpi", "column", "visual_feedback"}:
        _invalid("quality_loop accepts purpose, column, dpi and visual_feedback")
    feedback = opts.get("visual_feedback", {})
    if (not isinstance(feedback, dict) or set(feedback) - {"north_arrow", "legend"}
            or feedback.get("north_arrow", "top-left") not in ("top-left", "top-right")
            or feedback.get("legend", "bottom-left") != "bottom-left"):
        _invalid("visual_feedback accepts north_arrow top-left/top-right and legend bottom-left")
    if any(params.get(k) for k in ("template_path", "template", "qpt_path", "export")):
        _invalid("quality_loop manages preset layouts and exports. Omit QPT templates and export overrides")
    dpi = opts.get("dpi", 600)
    if type(dpi) is not int or not 72 <= dpi <= 1200:
        _invalid("quality_loop.dpi must be an integer between 72 and 1200")
    layers = params.get("layers")
    if not isinstance(layers, (list, tuple)) or not layers:
        _invalid("quality_loop needs a nonempty layer list")
    purpose = opts.get("purpose", "auto")
    column = opts.get("column", "auto")
    if column not in ("auto", "single", "double"):
        _invalid("column must be auto, single or double")
    explicit = params.get("preset") or params.get("layout_preset") or "auto"
    raw_labels = params.get("panel_labels") or []
    if isinstance(raw_labels, str):
        raw_labels = [x for x in raw_labels.replace(";", ",").split(",") if x.strip()]
    counts = [len(raw_labels), len(params.get("panel_layers") or []), len(params.get("panel_extents") or [])]
    if purpose == "auto":
        if params.get("map_statistics") is not None:
            purpose = "statistics"
        elif params.get("panel_extents") and len(params["panel_extents"]) == 3 and any(params["panel_extents"][1:]):
            purpose = "detail"
        elif (max(counts) > 1
              or any(isinstance(x, dict) and any(k in x for k in ("panel", "panel_index", "map_index"))
                     for x in layers)):
            purpose = "comparison"
        elif any(isinstance(x, dict) and isinstance(x.get("style"), dict)
                 and x["style"].get("palette") in ("terrain_dem", "journal_relief") for x in layers):
            purpose = "terrain"
        else:
            purpose = "regional"
    if purpose not in ("regional", "terrain", "comparison", "series", "detail", "statistics"):
        _invalid("Unknown quality_loop purpose")
    if purpose == "statistics" and params.get("map_statistics") is None:
        _invalid("Provide map_statistics with explicit class codes")
    if column == "single" and purpose not in ("regional", "terrain"):
        _invalid("Single-column search supports regional and terrain maps")
    preset = explicit
    if explicit == "auto":
        if column == "single":
            preset = "journal_compact"
        elif purpose == "series" or (purpose == "comparison" and max(counts) == 6):
            if max(counts) not in (2, 3, 4, 6):
                _invalid("Series needs 2, 3, 4 or 6 panels")
            preset = f"journal_series_{max(counts)}"
        elif purpose == "comparison":
            preset = "journal_series_3" if max(counts) == 3 else "auto"
        elif purpose == "regional" and column == "double":
            preset = "cn_journal_double_portrait"
        else:
            preset = {"statistics": "journal_statistics", "terrain": "journal_study_area",
                      "detail": "journal_detail_pair"}.get(purpose, "auto")
    if preset == "auto":
        _auto_preset_name(params)
    if feedback and purpose not in ("regional", "terrain"):
        _invalid("visual_feedback requires a regional or terrain map")
    return {"purpose": purpose, "column": column, "preset": preset, "dpi": dpi, "visual_feedback": feedback}


def adjust(preset, variant):
    """Change layout geometry only. Never rewrite classes, weights or layer styles."""
    legend = dict(preset.legend)
    title = dict(preset.title)
    arrow = dict(preset.north_arrow)
    if variant["name"] == "visual":
        arrow.update(anchor=variant["preferences"]["north_arrow"], margin_mm=3)
        legend.update(fit_space=True, external_only=False)
    elif variant["name"] == "alternative":
        legend.update(columns=1 if legend.get("columns", 1) != 1 else 2,
                      column_space_mm=2.5, horizontal_align="center")
        arrow["anchor"] = "bottom-right" if arrow.get("anchor") != "bottom-right" else "top-right"
    elif not variant.get("wrap") or any(k in variant["triggers"] for k in ("legend_overflow", "layout_overlap")):
        legend.update(horizontal_align="center", vertical_align="center")
        if legend.get("position") == "bottom":
            legend.update(external_only=True, columns=2, column_space_mm=5)
            if "legend_overflow" in variant["triggers"]:
                legend["min_height_mm"] = float(legend.get("min_height_mm", 20)) + 9
        else:
            legend["width_mm"] = float(legend.get("width_mm", 30)) + 5
    if variant.get("wrap"):
        title["height_mm"] = float(title.get("height_mm", 8)) + 5
    return replace(preset, legend=legend, north_arrow=arrow, title=title)


def assessment(created, exported):
    """Score layout evidence, keeping export failures separate from aesthetic penalties."""
    layout = created["layout"]
    page = layout["page"]
    coverage = sum(m["rect_mm"]["height_mm"] * m["rect_mm"]["width_mm"]
                   for m in layout["maps"]) / (page["height_mm"] * page["width_mm"])
    warnings = Counter()
    counts = []
    for entry in exported["exports"]:
        review = entry["review"]
        warnings |= Counter(w["code"] for w in review["warnings"])
        counts.append(sum(m["label_count"] or 0 for m in review["maps"]))
    reductions = [1 - a["to_pt"] / a["from_pt"] for a in layout["adjustments"]
                  if a["action"] == "fit_text" and a["from_pt"] > 0]
    drift = max((l.get("generalization", {}).get("changed_fraction", 0) for l in created["layers"]), default=0)
    penalties = {
        "warnings": sum(n * (4 if code in ("high_whitespace", "similar_adjacent_colors") else 20)
                        for code, n in warnings.items()),
        "unused_page": round(max(0, .85 - coverage) * 30, 2),
        "font_reduction": round(max(reductions, default=0) * 25, 2),
        "changed_cells": round(drift * 50, 2),
    }
    series = {e["format"]: e["review"]["series"] for e in exported["exports"] if e["review"].get("series")}
    return dict(export_ok=bool(exported["ok"]), warnings=dict(warnings), labels=min(counts), series=series,
                frame_fraction=round(coverage, 4), penalties=penalties, page_mm=page,
                layout_problems=exported["layout_problems"], preset=created["preset"])


def rank(rows):
    for row in rows:
        row["score"] = None
    eligible = [row for row in rows if row["export_ok"]]
    if not eligible:
        raise LayoutError("No candidate passed export checks", code="NO_VALID_LAYOUT", details={"candidates": rows})
    best_count = max(row["labels"] for row in eligible)
    for row in eligible:
        row["penalties"]["lost_labels"] = round(20 * (best_count - row["labels"]) / max(1, best_count), 2)
        row["score"] = round(max(0, 100 - sum(row["penalties"].values())), 2)
    return max(eligible, key=lambda row: (not row["warnings"], row["score"]))


def _repair(rows, title):
    triggers = sorted({code for row in rows for code in row["warnings"]})
    proposal = {"name": "repair", "triggers": triggers}
    if (isinstance(title, str) and len(title) >= 12 and "\n" not in title
            and ("text_overflow" in triggers or rows[0]["penalties"].get("font_reduction", 0) > 4)):
        mid = len(title) // 2
        breaks = [i for i, ch in enumerate(title) if ch.isspace() or "\u3400" <= ch <= "\u9fff"]
        if breaks:
            pos = min(breaks, key=lambda i: abs(i - mid) - (3 if title[i] in "与及和" else 0))
            if len(title) / 4 < pos < len(title) * .75:
                proposal["wrap"] = title[:pos].rstrip() + "\n" + title[pos:].lstrip()
    return proposal


def review_page(report, target, title):
    """Offline, relocatable visual comparison alongside the machine-readable audit."""
    names = {"baseline": "基础版", "alternative": "备选版", "repair": "调整版", "visual": "留白优化版"}
    reasons = {"failed_export_checks": "导出检查未通过", "tie_prefer_earlier": "同分，优先保留较早方案",
               "review_warnings": "存在审图提示", "unused_page": "图框占比较低",
               "font_reduction": "字号缩减较多", "lost_labels": "保留注记较少",
               "changed_cells": "改动像元较多", "warnings": "审图扣分较多",
               "placement": "图例或指北针位置未满足偏好"}
    words = {"top-left": "左上", "top-right": "右上", "bottom-left": "左下", "bottom-right": "右下",
             "middle-right": "右侧", "middle-left": "左侧"}
    cards = []
    for row in report["candidates"]:
        name = row["variant"]["name"]
        selected = name == report["selected"]
        status = "已选用" if selected else reasons[report["rejected_because"][name]]
        score = "淘汰" if row["score"] is None else f'{row["score"]:.2f} 分'
        image = ""
        if row.get("preview"):
            path = quote(Path(row["preview"]).relative_to(target.parent).as_posix())
            project = quote(Path(row["project_path"]).relative_to(target.parent).as_posix())
            image = f'<a href="{path}"><img src="{path}" alt="{names[name]}"></a><a href="{project}">候选工程</a>'
        warnings = escape(" · ".join(row["warnings"]))
        positions = row.get("visual", {}).get("positions", {})
        if positions:
            image += f'<p>指北针 {words.get(positions.get("north_arrow"), "—")}　图例 {words.get(positions.get("legend"), "图外")}</p>'
        cards.append(f'<article class="{"chosen" if selected else ""}"><h2>{names[name]} ｜ {score}</h2>'
                     f'<p>{status}</p>{image}<p>注记 {row.get("labels", "—")}　图框占比 '
                     f'{row.get("frame_fraction", 0):.1%}</p><small>{warnings}</small></article>')
    stem = quote(safe_filename(target.stem))
    state = "需人工复核" if report["review_required"] else "导出检查通过"
    clear = report["candidates"][0].get("visual", {}).get("clear_fraction", {})
    fractions = "　".join(f"{words[k]} {value:.1%}" for k, value in clear.items())
    audit = f"<p>基础版四角留白率（剔除图饰后采样）　{fractions}</p>" if fractions else ""
    for fmt, group in report["final"].get("series", {}).items():
        audit += (f"<p>{escape(fmt.upper())}　{group['panels']} 幅联排　图框最大偏差 {group['frame_error_mm']} mm"
                  f"　共享注记最大偏移 {group['max_label_drift_mm']} mm　未匹配 {group['unmatched']} 组</p>")
    for key in report["final"].get("unmet_preferences", []):
        label = "指北针" if key == "north_arrow" else "图例"
        audit += f"<p>{label}位置未满足指定偏好，请复核。</p>"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>候选图比较</title>
<style>body{{background:#f2f5f5;color:#183442;max-width:1250px;margin:auto;padding:3%;font:16px/1.5 sans-serif}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px}}
article{{background:white;padding:18px;border:2px solid #d5dfe1;border-radius:12px}}
.chosen{{border-color:#008674}} img{{width:100%;height:45vh;object-fit:contain}} a{{color:#00695f}}
small{{color:#924021}}h2{{font-size:19px}}</style>
<h1>{escape(str(title or target.stem))}</h1>
{audit}
<p>{state}　{report['plan']['dpi']} DPI　最终注记 {report['final']['labels']} 条　
<a href="{stem}.png">PNG</a>　<a href="{stem}.pdf">PDF</a>　<a href="{quote(target.name)}">QGIS 工程</a>　
<a href="{quote(target.with_suffix('.quality.json').name)}">评分明细</a></p>
<main>{''.join(cards)}</main><p>点击预览图可放大。预览按 180 DPI 排版。
先排除未通过导出检查的候选，再优先选择无审图提示的方案。分数仅供本轮比较。
请在正式使用前核对地理内容、色阶和注记位置。</p></html>"""


def run(params, create):
    from . import turbo
    from .visual_review import inspect_print, mismatches, suggest

    decision = plan(params)
    path = params.get("project_path") or params.get("output_path")
    if not path:
        _invalid("quality_loop needs project_path")
    target = Path(path).expanduser().resolve().with_suffix(".qgz")
    inputs = {_canonical(_layer_path(x)[0]) for x in params["layers"]}
    outputs = [target.with_suffix(ext) for ext in (".qgz", ".qpt", ".quality.json", ".quality.html")]
    outputs += [target.parent / (safe_filename(target.stem) + ext) for ext in (".png", ".pdf")]
    if any(_canonical(p) in inputs for p in outputs):
        _invalid("Quality loop output overlaps an input")
    target.parent.mkdir(parents=True, exist_ok=True)
    base = {**params, "preset": decision["preset"], "project_path": str(target)}
    base.pop("quality_loop")
    trial_layers = [{k: v for k, v in x.items() if k != "style_path"} if isinstance(x, dict) else x
                    for x in base["layers"]]
    rows = []
    # OGR may keep GeoPackages open after project.clear() on Windows. Keep the
    # candidates editable and separate from the selected project's dependencies.
    preview_dir = target.parent / (target.stem + "_candidates") / uuid4().hex[:10]
    preview_dir.mkdir(parents=True)
    requested = decision["visual_feedback"]
    preferences = suggest({}, requested) if requested else None
    for name in ("baseline", "alternative", "repair", "visual"):
        variant = _repair(rows, base.get("title")) if name == "repair" else {"name": name}
        if name == "visual":
            if not preferences:
                break
            variant["preferences"] = preferences
            if rows[2]["variant"].get("wrap"):
                variant["wrap"] = rows[2]["variant"]["wrap"]
        options = dict(base, layers=trial_layers, project_path=str(preview_dir / f"{name}.qgz"),
                       export=dict(formats=["png"], dpi=180, output_dir=str(preview_dir), filename=name))
        if "wrap" in variant:
            options["title"] = variant["wrap"]
        try:
            trial = create(options, None if name == "baseline" else variant)
        except LayoutError as exc:
            if not exc.code.startswith("EXPORT_"):
                raise
            rows.append(dict(variant=variant, warnings={exc.code: 1}, export_ok=False,
                             penalties={}, error=str(exc)))
            continue
        row = assessment(trial, trial["export"])
        if (decision["purpose"] in ("regional", "terrain") and len(trial["layout"]["maps"]) == 1
                and trial["layout"]["maps"][0]["north_arrow"].get("visible")):
            evidence = inspect_print(trial, trial["export"])
            row["visual"] = evidence
            if name == "baseline" and evidence["available"]:
                proposed = suggest(evidence, requested)
                if requested or mismatches(evidence, proposed):
                    preferences = proposed
            if preferences:
                missing = mismatches(evidence, preferences)
                row["penalties"]["placement"] = sum(12 if k in decision["visual_feedback"] else 3 for k in missing)
        rows.append({**row, "variant": variant, "preview": trial["export"]["exports"][0]["path"],
                     "project_path": trial["project_path"]})
    winner = rank(rows)
    choice = winner["variant"]
    if "wrap" in choice:
        base["title"] = choice["wrap"]
    final = create(base, None if choice["name"] == "baseline" else choice)
    # Re-open from disk to check that saved layer and layout bindings survived.
    turbo.set_loaded_project_sig(None)
    exported = export_map(dict(project_path=str(target), layout_name=final["layout_name"],
                               output_dir=str(target.parent), filename=target.stem,
                               dpi=decision["dpi"], formats=["png", "pdf"]))
    checked = assessment(final, exported)
    if preferences and len(final["layout"]["maps"]) == 1:
        checked["visual"] = inspect_print(final, exported)
    checked["unmet_preferences"] = mismatches(checked.get("visual", {}), requested)
    checked["lost_labels"] = max(0, winner["labels"] - checked["labels"])
    reasons = {}
    for row in rows:
        if row is winner:
            continue
        if not row["export_ok"]:
            cause = "failed_export_checks"
        elif row["warnings"] and not winner["warnings"]:
            cause = "review_warnings"
        elif row["score"] == winner["score"]:
            cause = "tie_prefer_earlier"
        else:
            cause = max(row["penalties"], key=lambda k: row["penalties"][k] - winner["penalties"].get(k, 0))
        reasons[row["variant"]["name"]] = cause
    report = dict(plan=decision, preview_dpi=180, candidates=rows, selected=choice["name"],
                  rejected_because=reasons, final=checked,
                  review_required=bool(exported["review_required"] or checked["lost_labels"] or checked.get("unmet_preferences")))
    audit = target.with_suffix(".quality.json")
    audit.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    html = target.with_suffix(".quality.html")
    html.write_text(review_page(report, target, params.get("title")), encoding="utf8")
    final.update(export=exported, quality_loop=report, review_required=report["review_required"],
                 ok=exported["ok"], quality_path=str(audit), comparison_path=str(html))
    return final
