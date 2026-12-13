"""Bilingual captions and HTML for published figure collections."""

import re
from html import escape


_INDEX_HEADER = (
    '<!doctype html><html lang="zh"><meta charset="utf-8"><meta '
    'name="viewport" '
    'content="width=device-width,initial-scale=1">\n'
    '<title>科研图集</title><style>body{max-width:1360px;'
    'margin:auto;padding:3%;background:#f1f5f3;color:#163833;'
    'font:16px/1.6 system-ui}\n'
    'main{display:grid;'
    'grid-template-columns:repeat(auto-fit,minmax(min('
    '510px,100%),1fr));gap:18px}\n'
    'article{padding:4%;background:white;border-top:3px solid '
    '#38776e}img{width:100%;height:58vh;object-fit:contain}\n'
    'i{display:inline-block;width:38px;height:14px}'
    'h2{font-size:19px}a{color:#216259}</style>'
)


def _figure_cards(entries, label):
    cards = []
    for i, e in enumerate(entries, 1):
        links = "　".join(
            f'<a href="{escape(e[k])}">{title}</a>'
            for k, title in (
                ("png", "PNG"),
                ("pdf", "PDF"),
                ("project", label("QGIS 工程", "QGIS project")),
                ("audit", label("候选版", "Candidates")),
                ("statistics", label("统计数据", "Statistics")),
                ("vision", label("视觉审图", "Visual review")),
            )
            if k in e
        )
        state = (
            label("需复核", "Review required")
            if e["review_required"]
            else label("导出检查通过", "Export checks passed")
        )
        batch = e.get("batch") if isinstance(e.get("batch"), dict) else {}
        pages = batch.get("pages", 1)
        page_note = (
            label(f"　第 {batch['page']}/{pages} 页", f"　page {batch['page']}/{pages}")
            if pages > 1
            else ""
        )
        cards.append(
            f"<article><small>FIG. {i:02}　{state}{page_note}</small>"
            f"<h2>{escape(e['title'])}</h2>"
            f'<a href="{escape(e["png"])}"><img src="{escape(e["image"])}"></a>'
            f"<p>{escape(e['caption'])}</p><p>{links}</p></article>"
        )
    return cards


def write_index(
    entries, label, check, design, english, print_spec, out, request,
):
    cards = _figure_cards(entries, label)
    palette = next(
        (p for k, p in check["shared"].items() if k.startswith("palette/")), []
    )
    colors = "".join(f'<i style="background:{c}"></i> {escape(str(label))}　'
                     for _, label, c in palette if re.fullmatch(r"#[0-9a-fA-F]{6}", c))
    if design and design.get("matches"):
        chosen = design["matches"][0]
        colors += (
            f"<p>{label('构图参考', 'Reference')}　"
            f"{escape(chosen['id'])}　{escape(chosen['title'])}</p>"
        )
    html = _INDEX_HEADER
    title = label("科研图集", "Figure collection")
    if english:
        html = html.replace('lang="zh"', 'lang="en"').replace("科研图集", title)
    if print_spec:
        html += f'<a href="preflight.json">{label("投稿前检查","Preflight")}</a>　'
    (out / "index.html").write_text(
        html + f"<h1>{title}</h1><p>{escape(request)}</p>{colors}　"
        f'<a href="consistency.json">{label("系列一致性报告", "Consistency")}</a>　'
        f'<a href="plan.json">{label("制图方案", "Plan")}</a>　'
        f'<a href="manifest.json">{label("交付清单", "Manifest")}</a>　'
        f'<a href="captions.txt">{label("图注", "Captions")}</a><main>'
        + "".join(cards)
        + "</main></html>",
        encoding="utf8",
    )


def add_layer_notes(job, batch, notes, english, quality):
    if "panel_labels" in job:
        if isinstance(batch, dict) and batch.get("pages", 1) > 1:
            notes.append(
                f"第 {batch['page']}/{batch['pages']} 页，面板 "
                f"{'、'.join(panel['label'] for panel in batch['panels'])}。"
                "同一比较组各页共用地图范围、色带与数值区间，面板字母跨页连续编号。"
                if not english
                else f"Page {batch['page']}/{batch['pages']}, panels "
                f"{', '.join(panel['label'] for panel in batch['panels'])}. "
                "Every page of this comparable "
                "group shares one extent, palette and range; panel "
                "letters continue across pages."
            )
        else:
            notes.append(
                ", ".join(job["panel_labels"])
                + ". All scenarios share an extent, palette and range."
                if english
                else "、".join(job["panel_labels"])
                + "。各情景采用相同的地图范围、色带和数值上下限。"
            )
    if quality["plan"]["purpose"] == "terrain":
        notes.append(
            "The base map uses a digital elevation model."
            if english
            else "底图采用数字高程模型。"
        )


def add_statistics_notes(notes, english, stats):
    notes.append(
        f"{stats['label']} covers {stats['selected_km2']:,.2f} km² "
        f"({stats['selected_percent']:.2f}% of the valid raster area)."
        if english
        else f"{stats['label']}面积为 {stats['selected_km2']:,.2f} "
        f"km²，占图内有效栅格面积的 {stats['selected_percent']:.2f}%。"
    )
    if "marginals" in stats["charts"]:
        notes.append(
            "The top and left plots show selected area in 100 "
            "east–west and north–south bins, respectively."
            if english
            else "上方与左侧分别沿东西、南北方向等分 100 带，统计各带内所选等级面积。"
        )
    if "profile" in stats:
        p = stats["profile"]
        notes.append(
            f"Transect A–B spans {p['distance_km']:g} km with "
            f"{len(p['elevations_m'])} equally spaced "
            f"samples, including {p['missing']} missing values."
            if english
            else f"A–B 剖面长 {p['distance_km']:g} km，等距取样 "
            f"{len(p['elevations_m'])} 次，其中缺失 {p['missing']} 次。"
        )
