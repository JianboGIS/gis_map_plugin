"""Opt-in, deterministic layout search using rendered QGIS output."""

from collections import Counter
from dataclasses import replace
from html import escape
import json
from pathlib import Path
import shutil
from urllib.parse import quote
from uuid import uuid4

from gismap_mcp.utils.presets import load_presets

from .layout import LayoutError, _auto_preset_name, _canonical, _layer_path, export_map, safe_filename
from .render_plan import can_curated_have_alternative, candidate_signature


def _invalid(message):
    raise LayoutError(message, code="INVALID_PARAMETER")


def _continuous(layer):
    return (isinstance(layer, dict) and not _context(layer) and isinstance(layer.get("style"), dict)
            and layer["style"].get("renderer") in ("pseudocolor", "singleband_pseudocolor"))


def _context(layer):
    return isinstance(layer, dict) and layer.get("context_layer") is True


def _revise_layers(layers, design):
    revised = []
    for layer in layers:
        if "context_opacity" in design and _context(layer):
            layer = dict(layer, opacity=design["context_opacity"])
        elif design.get("palette") is not None and _continuous(layer):
            layer = dict(layer, style=dict(layer["style"], palette=design["palette"]))
        revised.append(layer)
    return revised


def plan(params):
    opts = params["quality_loop"]
    if not isinstance(opts, dict) or set(opts) - {"purpose", "dpi", "column", "visual_feedback", "reference_layout", "mode", "reuse", "compact", "paper_style", "print_width_mm", "design"}:
        _invalid("Unknown quality_loop option")
    if opts.get("mode", "publication") not in ("fast", "standard", "publication", "curated"):
        _invalid("mode must be fast, standard, curated or publication")
    if any(type(opts.get(k, False)) is not bool for k in ("reuse", "compact", "paper_style")):
        _invalid("reuse, compact and paper_style must be booleans")
    width = opts.get("print_width_mm", 180)
    if type(width) not in (int,float) or not 85 <= width <= 220:
        _invalid("print_width_mm must be between 85 and 220")
    geometry = opts.get("reference_layout", {})
    if isinstance(geometry, dict) and "grid" in geometry:
        geometry = dict(geometry)
        grid = geometry.pop("grid")
        if (not isinstance(grid, list) or len(grid) != 2 or
                any(type(v) is not int or not 1 <= v <= 3 for v in grid)
                or grid[0]*grid[1] != len(params.get("panel_layers") or [])
                or opts.get("purpose") != "series"):
            _invalid("reference grid must match the series panel count")
    limits = {"gap_mm": (2, 4), "frame_mm": (.14, .26), "legend_mm": (24, 30)}
    if not isinstance(geometry, dict) or any(k not in limits or type(v) not in (int, float)
            or not limits[k][0] <= v <= limits[k][1] for k,v in geometry.items()):
        _invalid("Invalid reference layout measurements")
    feedback = opts.get("visual_feedback", {})
    if (not isinstance(feedback, dict) or set(feedback) - {"north_arrow", "legend"}
            or feedback.get("north_arrow", "top-left") not in ("top-left", "top-right")
            or feedback.get("legend", "bottom-left") not in ("bottom-left", "bottom-right")):
        _invalid("visual_feedback accepts north_arrow top-left/top-right and legend bottom-left/bottom-right")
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
        elif params.get("panel_extents") and 2 <= len(params["panel_extents"]) <= 7 and any(params["panel_extents"][1:]):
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
    if (explicit == "auto" and purpose == "statistics" and
            isinstance(params.get("map_statistics"), dict) and params["map_statistics"].get("board")):
        preset = "auto"
    if preset == "auto":
        _auto_preset_name(params)
    if feedback and purpose not in ("regional", "terrain", "statistics"):
        _invalid("visual_feedback requires a regional, terrain or statistics map")
    if "design" in opts:
        from gismap_mcp.preferences import validate
        scope = {"regional": "zoning", "comparison": "series"}.get(purpose, purpose)
        try:
            if not isinstance(opts["design"], dict):
                _invalid("design must be an object")
            design = dict(opts["design"])
            if "context_opacity" in design:
                value = design.pop("context_opacity")
                if type(value) not in (int, float) or not .15 <= value <= .85:
                    _invalid("context_opacity must be between 0.15 and 0.85")
                if not any(_context(layer) for layer in layers):
                    _invalid("Mark background layers with context_layer=true")
            columns = design.pop("legend_columns", 1)
            if type(columns) is not int or not 1 <= columns <= 4:
                _invalid("legend_columns must be an integer between 1 and 4")
            palette = design.pop("palette", None)
            if palette is not None:
                validate("surface", {"palette": palette})
                if not any(_continuous(layer) for layer in layers):
                    _invalid("Palette revisions require explicit pseudocolor layers")
            validate(scope, design)
        except ValueError as exc:
            _invalid(str(exc))
    return {"purpose": purpose, "column": column, "preset": preset, "dpi": dpi, "visual_feedback": feedback}


def adjust(preset, variant):
    """Change layout geometry only. Never rewrite classes, weights or layer styles."""
    legend = dict(preset.legend)
    title = dict(preset.title)
    arrow = dict(preset.north_arrow)
    if variant.get("curated"):
        if "north_arrow" in variant:
            arrow["anchor"] = variant["north_arrow"]
        if "legend" in variant:
            legend.update(fit_space=True, external_only=False, inset_side=variant["legend"])
    elif variant["name"] == "visual":
        arrow.update(anchor=variant["preferences"]["north_arrow"], margin_mm=3)
        legend.update(fit_space=True, external_only=False, inset_side=variant["preferences"]["legend"])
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
    from .print_quality import composition, distribution, evaluate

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
    png = next((e["path"] for e in exported["exports"] if e["format"] == "png"), None)
    evidence = distribution(png) if png else {}
    quality, design = evaluate({**layout.get("typography", {}), **evidence})
    geometry, costs = composition(quality, layout)
    mixed = bool(layout.get("ranked") or layout.get("map_statistics"))
    penalties = {
        **design, **costs,
        "warnings": sum(n * (4 if code in ("high_whitespace", "similar_adjacent_colors") else 20)
                        for code, n in warnings.items()),
        "unused_page": 0 if mixed else round(max(0, .85 - coverage) * 30, 2),
        "font_reduction": round(max(reductions, default=0) * 25, 2),
        "changed_cells": round(drift * 50, 2),
    }
    series = {e["format"]: e["review"]["series"] for e in exported["exports"] if e["review"].get("series")}
    return dict(export_ok=bool(exported["ok"]), warnings=dict(warnings), labels=min(counts), series=series,
                print_quality=quality, composition=geometry,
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
    if not triggers:
        return None
    proposal = {"name": "repair", "triggers": triggers}
    if (isinstance(title, str) and len(title) >= 12 and "\n" not in title
            and ("text_overflow" in triggers or rows[0]["penalties"].get("font_reduction", 0) > 4)):
        mid = len(title) // 2
        breaks = [i for i, ch in enumerate(title) if ch.isspace() or "\u3400" <= ch <= "\u9fff"]
        if breaks:
            pos = min(breaks, key=lambda i: abs(i - mid) - (3 if title[i] in "与及和" else 0))
            if len(title) / 4 < pos < len(title) * .75:
                proposal["wrap"] = title[:pos].rstrip() + "\n" + title[pos:].lstrip()
    if proposal.get("wrap") or {"layout_overlap", "legend_overflow"}.intersection(triggers):
        return proposal
    return None


def _curated_alternative(baseline, design):
    """Only move visible, unlocked furniture to a different corner."""
    positions = baseline.get("visual", {}).get("positions", {})
    moves = {}
    for key, edge in (("north_arrow", "top"), ("legend", "bottom")):
        if key in design or key not in positions:
            continue
        side = "left" if positions[key].endswith("right") else "right"
        moves[key] = f"{edge}-{side}"
    return dict(name="alternative", curated=True, **moves) if moves else None


def review_page(report, target, title):
    """Offline, relocatable visual comparison alongside the machine-readable audit."""
    names = {"baseline": "基础版", "alternative": "备选版", "repair": "调整版", "visual": "留白优化版"}
    reasons = {"balance": "视觉重心偏离较多", "blank_asymmetry": "两侧留白差异较大",
               "proportions": "图饰比例偏离建议范围", "breathing_room": "图例周围空间较小",
               "failed_export_checks": "导出检查未通过", "tie_prefer_earlier": "同分，优先保留较早方案",
               "review_warnings": "存在审图提示", "unused_page": "图框占比较低",
               "font_reduction": "字号缩减较多", "lost_labels": "保留注记较少",
               "changed_cells": "改动像元较多", "warnings": "审图扣分较多",
               "placement": "图例或指北针位置未满足偏好", "density": "内容密度异常",
               "whitespace": "整页留白较多", "small_text": "小字过多", "hierarchy": "标题层级不足"}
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
        c = row.get("composition", {})
        if c.get("center"):
            x, y = c["center"]
            lr, tb = c["blank_delta"]
            image += (f'<p>重心（距左、距顶） {x:.1%}、{y:.1%}<br>留白差（左右、上下） {lr:+.1%}、{tb:+.1%}'
                      f'<br>指北针占短边 {"、".join(f"{v:.1%}" for v in c["arrow_ratios"]) or "—"}'
                      f'　标题字号比 {c.get("title_body_ratio") or "—"}</p>')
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
    q = report["final"].get("print_quality", {})
    if report.get("design"):
        design = report["design"]
        origin = {"request": "本次指定", "saved": "固定模板", "pinned": "个人设置", "learned": "反馈学习"}
        labels = {"title_pt": "标题字号", "panel_pt": "分图字号", "legend_pt": "图例字号",
                  "ramp": "分级色带", "stack_colors": "堆叠配色", "palette": "色带",
                  "legend": "图例位置", "north_arrow": "指北针", "ticks": "刻度", "captions": "分图标题",
                  "scale_fraction": "比例尺最大宽度占比", "arrow_fraction": "指北针与图框短边比例"}
        rows = []
        for key, value in design["values"].items():
            source = origin.get(design["sources"].get(key), "模板或自动排版")
            shown = " ".join(value) if isinstance(value, list) else str(value)
            rows.append(f"<li>{labels[key]}　{escape(shown)}　{source}</li>")
        if rows:
            audit += "<details><summary>查看实际版式与偏好来源</summary><ul>" + "".join(rows) + "</ul></details>"
    if "ink_fraction" in q:
        audit += (f"<p>空白网格 {q['blank_tile_fraction']:.1%}　非白像素 {q['ink_fraction']:.1%}　"
                  f"最小排版字号 {q.get('min_pt') or '—'} pt　标题与正文中位字号比 {q.get('title_body_ratio') or '—'}"
                  f"　{'、'.join(reasons[k] for k in q['flags']) or '未触发版式提示'}</p>")
    for fmt, group in report["final"].get("series", {}).items():
        audit += (f"<p>{escape(fmt.upper())}　{group['panels']} 幅联排　图框最大偏差 {group['frame_error_mm']} mm"
                  f"　共享注记最大偏移 {group['max_label_drift_mm']} mm　未匹配 {group['unmatched']} 组</p>")
    for key in report["final"].get("unmet_preferences", []):
        label = "指北针" if key == "north_arrow" else "图例"
        audit += f"<p>{label}位置未满足指定偏好，请复核。</p>"
    skipped = report.get("skipped_candidates") or []
    if skipped:
        skip_text = "；".join(
            f"{names.get(item['name'], item['name'])}（{escape(str(item.get('reason', '')))}"
            + (f" → {names.get(item['equivalent_to'], item['equivalent_to'])}" if item.get("equivalent_to") else "")
            + "）"
            for item in skipped
        )
        audit += f"<p>渲染前跳过候选：{skip_text}</p>"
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
<main>{''.join(cards)}</main><p>点击预览图可放大。预览采用 {report.get('preview_dpi') or report['plan']['dpi']} DPI。
先排除未通过导出检查的候选，再优先选择无审图提示的方案。分数仅供本轮比较。
请在正式使用前核对地理内容、色阶和注记位置。</p></html>"""


def run(params, create):
    from .render_budget import execute
    decision = plan(params)
    return execute(params, lambda: _render(params, create, decision))


def _render(params, create, decision):
    from . import turbo
    from .visual_review import inspect_print, mismatches, suggest

    mode = params["quality_loop"].get("mode", "publication")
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
    if params["quality_loop"].get("reference_layout"):
        base["_reference_layout"] = params["quality_loop"]["reference_layout"]
    if "print_width_mm" in params["quality_loop"]:
        base["_print_width"] = params["quality_loop"]["print_width_mm"]
    curated = mode == "curated"
    preview_dpi = min(decision["dpi"], 150) if curated else 180
    if params["quality_loop"].get("paper_style"):
        base["_paper_style"] = True
    if params["quality_loop"].get("design"):
        base["_design"] = {**base.get("_design", {}), **params["quality_loop"]["design"]}
        base["layers"] = _revise_layers(base["layers"], base["_design"])
    ranked = isinstance(base.get("map_statistics"), dict) and "ranked" in base["map_statistics"]
    if curated and decision["purpose"] in ("regional", "statistics", "terrain") and not ranked:
        base["_adaptive_furniture"] = True
        base["_design"] = {**base.get("_design", {}), **decision["visual_feedback"]}
    trial_layers = [{k: v for k, v in x.items() if k != "style_path"} if isinstance(x, dict) else x
                    for x in base["layers"]]
    library = load_presets()
    rows = []
    skipped = []
    seen_signatures = {}

    def record_skip(name, reason, *, equivalent_to=None):
        entry = {"name": name, "reason": reason}
        if equivalent_to:
            entry["equivalent_to"] = equivalent_to
        skipped.append(entry)

    # OGR may keep GeoPackages open after project.clear() on Windows. Keep the
    # candidates editable and separate from the selected project's dependencies.
    preview_dir = target.parent / (target.stem + "_candidates") / uuid4().hex[:10]
    requested = decision["visual_feedback"]
    if ranked and requested:
        _invalid("ranked uses fixed map furniture")
    direct_fast = ranked or (mode == "fast" and not requested)
    curated_can_alt, curated_alt_skip = (
        can_curated_have_alternative(decision, base, library=library)
        if curated and not ranked
        else (False, None)
    )
    curated_direct = curated and not ranked and not curated_can_alt
    preferences = requested if curated else (suggest({}, requested) if requested else None)
    actual_preview_count = 0
    final = None
    exported = None
    checked = None

    if direct_fast:
        skip_reason = "ranked_fixed_furniture" if ranked else "fast_direct"
        for skip_name in (("alternative", "repair") if curated else ("alternative", "repair", "visual")):
            record_skip(skip_name, skip_reason)
    elif curated_direct:
        record_skip("alternative", curated_alt_skip or "no_movable_furniture")
        baseline_variant = {"name": "baseline"}
        seen_signatures[candidate_signature(base, variant=None, library=library)] = "baseline"
        final = create(base, None)
        # Re-open from disk to check that saved layer and layout bindings survived.
        turbo.set_loaded_project_sig(None)
        exported = export_map(dict(project_path=str(target), layout_name=final["layout_name"],
                                   output_dir=str(target.parent), filename=target.stem,
                                   dpi=decision["dpi"], formats=["png", "pdf"]))
        checked = assessment(final, exported)
        baseline_row = {**checked, "variant": baseline_variant,
                        "preview": exported["exports"][0]["path"], "project_path": final["project_path"]}
        rows.append(baseline_row)
        repair_variant = _repair(rows, base.get("title"))
        if not repair_variant:
            record_skip("repair", "no_applicable_repair" if checked["warnings"] else "no_repair_triggers")
            if checked["export_ok"]:
                rank(rows)
            else:
                rows[0]["score"] = None
        else:
            repair_sig = candidate_signature(base, variant=repair_variant, library=library)
            if repair_sig in seen_signatures:
                record_skip("repair", "equivalent_layout_and_style", equivalent_to=seen_signatures[repair_sig])
                if checked["export_ok"]:
                    rank(rows)
                else:
                    rows[0]["score"] = None
            else:
                seen_signatures[repair_sig] = "repair"
                preview_dir.mkdir(parents=True, exist_ok=True)
                # Preserve baseline artifacts before repair may overwrite target.
                saved_base_png = preview_dir / "baseline.png"
                saved_base_qgz = preview_dir / "baseline.qgz"
                shutil.copy2(exported["exports"][0]["path"], saved_base_png)
                shutil.copy2(final["project_path"], saved_base_qgz)
                baseline_row["preview"] = str(saved_base_png)
                baseline_row["project_path"] = str(saved_base_qgz)
                options = dict(base, layers=trial_layers, project_path=str(preview_dir / "repair.qgz"),
                               export=dict(formats=["png"], dpi=preview_dpi, output_dir=str(preview_dir), filename="repair"))
                if "wrap" in repair_variant:
                    options["title"] = repair_variant["wrap"]
                try:
                    trial = create(options, repair_variant)
                except LayoutError as exc:
                    if not exc.code.startswith("EXPORT_"):
                        raise
                    rows.append(dict(variant=repair_variant, warnings={exc.code: 1}, export_ok=False,
                                     penalties={}, error=str(exc)))
                    actual_preview_count += 1
                else:
                    row = assessment(trial, trial["export"])
                    rows.append({**row, "variant": repair_variant,
                                 "preview": trial["export"]["exports"][0]["path"],
                                 "project_path": trial["project_path"]})
                    actual_preview_count += 1
                choice = rank(rows)["variant"]
                if choice["name"] != "baseline":
                    if "wrap" in choice:
                        base["title"] = choice["wrap"]
                    final = create(base, choice)
                    turbo.set_loaded_project_sig(None)
                    exported = export_map(dict(project_path=str(target), layout_name=final["layout_name"],
                                               output_dir=str(target.parent), filename=target.stem,
                                               dpi=decision["dpi"], formats=["png", "pdf"]))
                    checked = assessment(final, exported)
    else:
        preview_dir.mkdir(parents=True)
        if curated:
            sequence = ("baseline", "alternative", "repair")
        elif mode == "fast":
            record_skip("alternative", "fast_mode_skips_alternative")
            sequence = ("baseline", "repair", "visual")
        else:
            sequence = ("baseline", "alternative", "repair", "visual")
        for idx, name in enumerate(sequence):
            variant = _repair(rows, base.get("title")) if name == "repair" else {"name": name}
            if curated and name == "alternative":
                variant = _curated_alternative(rows[0], base.get("_design", {}))
                if not variant:
                    has_pos = bool(rows[0].get("visual", {}).get("positions"))
                    record_skip("alternative", "furniture_locked_by_design" if has_pos else "no_movable_furniture")
                    continue
            if name == "repair" and not variant:
                has_warn = any(row.get("warnings") for row in rows)
                record_skip("repair", "no_applicable_repair" if has_warn else "no_repair_triggers")
                continue
            if name == "visual":
                if not preferences:
                    record_skip("visual", "no_visual_preferences")
                    break
                variant["preferences"] = preferences
                if rows[-1]["variant"].get("wrap"):
                    variant["wrap"] = rows[-1]["variant"]["wrap"]
            if not variant:
                continue
            sig = candidate_signature(base, variant=None if name == "baseline" else variant, library=library)
            if sig in seen_signatures:
                record_skip(name, "equivalent_layout_and_style", equivalent_to=seen_signatures[sig])
                continue
            seen_signatures[sig] = name
            options = dict(base, layers=trial_layers, project_path=str(preview_dir / f"{name}.qgz"),
                           export=dict(formats=["png"], dpi=preview_dpi, output_dir=str(preview_dir), filename=name))
            if "wrap" in variant:
                options["title"] = variant["wrap"]
            try:
                trial = create(options, None if name == "baseline" else variant)
            except LayoutError as exc:
                if not exc.code.startswith("EXPORT_"):
                    raise
                rows.append(dict(variant=variant, warnings={exc.code: 1}, export_ok=False,
                                 penalties={}, error=str(exc)))
                actual_preview_count += 1
                continue
            actual_preview_count += 1
            row = assessment(trial, trial["export"])
            if (decision["purpose"] in ("regional", "terrain", "statistics") and len(trial["layout"]["maps"]) == 1
                    and trial["layout"]["maps"][0]["north_arrow"].get("visible")):
                evidence = inspect_print(trial, trial["export"])
                row["visual"] = evidence
                if not curated and name == "baseline" and evidence["available"]:
                    proposed = suggest(evidence, requested)
                    if requested or mismatches(evidence, proposed):
                        preferences = proposed
                if preferences:
                    missing = mismatches(evidence, preferences)
                    row["penalties"]["placement"] = sum(12 if k in decision["visual_feedback"] else 3 for k in missing)
            rows.append({**row, "variant": variant, "preview": trial["export"]["exports"][0]["path"],
                         "project_path": trial["project_path"]})
            matched = (base.get("_design") and requested and row.get("visual", {}).get("available")
                       and not mismatches(row["visual"], preferences or {}))
            if (mode == "standard" and name == "baseline" and (not preferences or matched)
                    and row["export_ok"] and not row["warnings"] and not row["layout_problems"]
                    and not trial["export"]["review_required"] and not row["penalties"]["font_reduction"]
                    and not row["print_quality"]["flags"] and row["frame_fraction"] >= .6):
                for remaining in sequence[idx + 1:]:
                    record_skip(remaining, "standard_early_exit")
                break
    if final is None:
        choice = rank(rows)["variant"] if rows else {"name": "baseline"}
        if "wrap" in choice:
            base["title"] = choice["wrap"]
        final = create(base, None if choice["name"] == "baseline" else choice)
        # Re-open from disk to check that saved layer and layout bindings survived.
        turbo.set_loaded_project_sig(None)
        exported = export_map(dict(project_path=str(target), layout_name=final["layout_name"],
                                   output_dir=str(target.parent), filename=target.stem,
                                   dpi=decision["dpi"], formats=["png", "pdf"]))
        checked = assessment(final, exported)
        if direct_fast:
            rows.append({**checked, "variant": choice, "preview": exported["exports"][0]["path"],
                         "project_path": final["project_path"]})
            if checked["export_ok"]:
                rank(rows)
            else:
                rows[0]["score"] = None
    else:
        choice = next((row["variant"] for row in rows if row.get("score") is not None), rows[0]["variant"])
        if len(rows) > 1:
            choice = rank(rows)["variant"]
    winner = next(row for row in rows if row["variant"] is choice)
    if (preferences or base.get("_adaptive_furniture")) and len(final["layout"]["maps"]) == 1:
        checked["visual"] = inspect_print(final, exported)
    if base.get("_adaptive_furniture"):
        for frame in final["layout"]["maps"]:
            for key in ("north_arrow", "scale_bar"):
                if frame[key].get("placement") in ("preset", "unverified"):
                    checked["warnings"][key + "_clearance_unverified"] = 1
    if any(frame.get("locator", {}).get("visible") is False for frame in final["layout"]["maps"]):
        checked["warnings"]["locator_clearance_unverified"] = 1
    checked["unmet_preferences"] = mismatches(checked.get("visual", {}), requested)
    checked["lost_labels"] = max(0, winner["labels"] - checked["labels"])
    if ranked:
        checked["lost_labels"] = max(0, len(final["layout"]["ranked"]["rows"]) - checked["labels"])
    checked["score"] = round(max(0, 100 - sum(checked["penalties"].values())), 2)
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
    report = dict(plan=decision, mode=mode, preview_dpi=None if actual_preview_count == 0 else preview_dpi,
                  preview_count=actual_preview_count, candidates=rows, skipped_candidates=skipped,
                  selected=choice["name"], rejected_because=reasons, final=checked,
                  review_required=bool(exported["review_required"] or checked["lost_labels"]
                                       or any(k.endswith("_clearance_unverified") for k in checked["warnings"])
                                       or checked["print_quality"]["flags"] or checked.get("unmet_preferences")))
    if params.get("_preference_scope") and exported["ok"]:
        from gismap_mcp.preferences import snapshot
        report["design"] = snapshot(params, final, exported, checked)
        final["preferences"] = report["design"]["sources"]
    audit = target.with_suffix(".quality.json")
    audit.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    html = target.with_suffix(".quality.html")
    html.write_text(review_page(report, target, params.get("title")), encoding="utf8")
    final.update(export=exported, quality_loop=report, review_required=report["review_required"],
                 ok=exported["ok"], quality_path=str(audit), comparison_path=str(html))
    return final
