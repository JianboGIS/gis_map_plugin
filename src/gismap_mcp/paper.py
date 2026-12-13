"""Plan a linked publication set from a research brief and role-tagged GIS data."""
from copy import deepcopy
from html import escape
import json
from pathlib import Path
import re
import shutil
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import anyio

from .reference_style import transfer
from .vision import preview
from . import gallery, publication

INTENTS = {
    "terrain": r"研究区|地形|区位|terrain|study area",
    "series": r"情景|场景|对比|比较|scenario|compar",
    "zoning": r"分级|分区|分布|分类|zon(e|ing)|classif",
    "analysis": r"剖面|统计|占比|边际|分析|profile|statistic|share|analysis",
}


def plan(args, profile):
    loop = dict(args["quality_loop"])
    brief = loop.pop("paper")
    if not isinstance(brief,dict) or not isinstance(brief.get("request"),str) or not brief["request"].strip():
        raise ValueError("paper.request needs a research question")
    if set(brief) - {"request","region","metric","figures","references","values","label","line","samples","gallery","example","memory","board","print","design_review"}:
        raise ValueError("Unsupported paper option")
    if set(loop) - {"vision","dpi","mode"}:
        raise ValueError("paper manages purpose, column and layout")
    if "print" in brief:
        spec = publication.target({"dpi":loop.get("dpi",600), **brief["print"]})
        loop.update(dpi=spec["dpi"], print_width_mm=spec["width_mm"])
    loop.setdefault("mode", "curated")
    loop["paper_style"] = True
    from .preferences import show
    anchor = show("zoning")["zoning"]["effective"].get("north_arrow", "top-left")
    if any(v is not None and k not in ("layers","project_path","quality_loop","footer") for k,v in args.items()):
        raise ValueError("Use layers, project_path, footer and quality_loop for a paper")
    layers = args["layers"]
    if not isinstance(layers,list) or not layers:
        raise ValueError("Include role-tagged layers")
    groups = {k:[] for k in ("base","context","dem","relief","scenario","classes","background")}
    for i, layer in enumerate(layers):
        if not isinstance(layer,dict) or layer.get("role") not in groups or not isinstance(layer.get("path"),str):
            raise ValueError("Each paper layer needs a path and role")
        if not isinstance(layer.get("style",{}),dict) or set(layer)-{"role","path","name","style","legend","caption"}:
            raise ValueError("Paper layers accept name, caption, role, path, inline style and legend")
        groups[layer["role"]].append(i)
    for role in ("classes","dem","relief"):
        if len(groups[role])>1:
            raise ValueError(f"Choose one {role} layer")
    request = brief["request"]
    goals = brief.get("figures")
    if goals is None:
        goals = [key for key,pattern in INTENTS.items() if re.search(pattern,request,re.I)]
        if re.search("整套|全套|full set",request,re.I):
            goals = [k for k,available in zip(INTENTS,(groups["dem"],groups["scenario"],groups["classes"],
                     groups["classes"] and brief.get("values"))) if available or k in goals]
    if not isinstance(goals,list) or not goals or any(k not in INTENTS for k in goals) or len(set(goals))!=len(goals):
        raise ValueError("Supply paper.figures using terrain, series, zoning or analysis")
    if brief.get("board") is not None and "analysis" not in goals:
        raise ValueError("paper.board requires an analysis figure")
    if profile and "frame_mm" in profile:
        loop["reference_layout"] = {k:profile[k] for k in ("frame_mm","gap_mm","legend_mm")}
    region = str(brief.get("region",""))
    metric = str(brief.get("metric",""))
    jobs = []
    for number,goal in enumerate(goals,1):
        title = region + ("" if goal=="terrain" else metric)
        common = groups["base"] + (groups["context"] if goal=="terrain" else []) + groups["relief"]
        selected = list(common)
        options = {}
        purpose = goal
        if goal=="terrain":
            if not groups["dem"]:
                raise ValueError("A study area map requires a DEM")
            selected += groups["dem"]
            title += "研究区地形与地理要素"
        elif goal=="series":
            scenarios = groups["scenario"]
            if len(scenarios) not in (2,3,4,6):
                raise ValueError("Use 2, 3, 4 or 6 comparable scenario rasters")
            selected += scenarios
            title += "情景对比"
            labels = [layers[i].get("caption") for i in scenarios]
            labels = [re.sub(r"^\s*[（(][a-zA-Z][）)]\s*", "", s).strip() if isinstance(s,str) else s for s in labels]
            if not all(isinstance(s,str) and s.strip() for s in labels) or len(set(labels))!=len(labels):
                raise ValueError("Provide distinct scenario captions")
            styles = [layers[i].get("style",{}) for i in scenarios]
            if any(s.get("renderer") not in ("pseudocolor","singleband_pseudocolor")
                   or s.get("min_value") is None or s.get("max_value") is None for s in styles):
                raise ValueError("Comparable scenarios need pseudocolor and explicit min_value/max_value")
            if len({layers[i].get("name") for i in scenarios})!=1 or not layers[scenarios[0]].get("name"):
                raise ValueError("Use a shared indicator name including units and separate scenario captions")
            for k in ("min_value","max_value","classes","palette","gamma","discrete"):
                if any(s.get(k)!=styles[0].get(k) for s in styles):
                    raise ValueError(f"Scenarios must agree on {k}")
            options["panel_labels"] = [f"({chr(97+i)}) {label}" for i,label in enumerate(labels)]
            options["panel_layers"] = [list(range(len(common)))+[len(common)+i] for i in range(len(scenarios))]
        else:
            if not groups["classes"]:
                raise ValueError("Zoning and analysis need a paletted classes layer")
            selected += groups["classes"]
            if goal=="zoning":
                title += "空间分布" if metric.endswith(("类型", "类别")) else "等级分区"
                purpose = "regional"
                if profile and profile.get("composition") and brief.get("values"):
                    options["map_statistics"] = dict(layer=len(common),values=brief["values"],
                                                     label=brief.get("label"),charts=["donut"])
            else:
                purpose = "statistics"
                if not brief.get("values"):
                    raise ValueError("Specify the class codes of interest via paper.values")
                stats = dict(layer=len(common),values=brief["values"],charts=["marginals","bars"],chart_size="large")
                if brief.get("label"):
                    stats["label"] = brief["label"]
                if brief.get("line") is not None:
                    if not groups["dem"]:
                        raise ValueError("A transect requires a DEM")
                    stats["profile"] = dict(layer=len(selected),line=brief["line"],samples=brief.get("samples",301))
                    selected += groups["dem"]
                    stats["charts"].append("profile")
                elif re.search("剖面|profile",request,re.I):
                    raise ValueError("Supply the two projected endpoints in paper.line")
                if brief.get("board") is not None:
                    stats.update(charts=["board"], board=brief["board"])
                    stats.pop("chart_size", None)
                options["map_statistics"] = stats
                title += "分区面积与地形剖面" if "profile" in stats else ("面积统计" if metric.endswith(("类型", "类别")) else "分区面积统计")
        for panel in options.get("panel_layers", []):
            panel.extend(range(len(selected), len(selected)+len(groups["background"])))
        selected += groups["background"]
        specs = []
        for index in selected:
            spec = transfer(deepcopy(layers[index]),profile)
            role = spec.pop("role")
            spec.pop("caption",None)
            if role=="dem" and goal=="analysis":
                spec.update(visible=False,legend=False)
            if role in ("relief","background"):
                spec["legend"] = False
            specs.append(spec)
        job = dict(layers=specs, title=title, project_path=f"fig{number:02}_{goal}.qgz",
                   quality_loop=dict(loop,purpose=purpose),**options)
        if goal != "series" and loop["mode"] == "curated":
            job["quality_loop"]["visual_feedback"] = {"north_arrow": anchor}
        if args.get("footer"):
            job["footer"]=args["footer"]
        jobs.append(job)
    return jobs


def prepare(args, design):
    config = args["quality_loop"]["paper"]
    jobs = plan(args,design)
    target = Path(args["project_path"]).expanduser().resolve()
    out = target.parent/(target.stem+"_paper_"+uuid4().hex[:8])
    sources = {}
    for job in jobs:
        for layer in job["layers"]:
            src = Path(layer["path"]).expanduser().resolve(strict=True)
            if not src.is_file() or src.suffix.lower() not in (".tif",".tiff",".gpkg",".geojson"):
                raise ValueError("Use self-contained GeoTIFF, GeoPackage or GeoJSON sources")
            if any(Path(str(src)+ext).exists() for ext in ("-wal","-journal")):
                raise ValueError("Save and close active GeoPackage edits before packaging")
            if src not in sources:
                sources[src] = f"data/{len(sources)+1:02}_{src.name}"
            layer["path"] = sources[src]
    out.mkdir(parents=True)
    (out/"data").mkdir()
    for src,rel in sources.items():
        shutil.copyfile(src,out/rel)
        for ext in (".aux.xml",".msk"):
            if Path(str(src)+ext).is_file():
                shutil.copyfile(str(src)+ext,str(out/rel)+ext)
    save(out/"plan.json",dict(request=config["request"],style=design,jobs=jobs))
    shutil.copyfile(Path(__file__).with_name("reproduce_paper.py"),out/"reproduce.py")
    (out/"README.md").write_text(
        "# 科研图集\n\n完整解压，打开 index.html 浏览各图。保留 data 目录，使用 QGIS 布局管理器编辑对应 QGZ。"
        "图注见 captions.txt。制图方案 plan.json 记录参考图特征和实际渲染参数。"
        "在安装本版 GISMap 和 QGIS 的 Python 环境中运行 reproduce.py 可从随附数据重新生成各图。"
        "脚本不调用外部视觉模型。修改数据、地图范围或样线后，请重新生成统计图和剖面。\n",
        encoding="utf8")
    return out,design,jobs


def save(path,doc):
    path.write_text(json.dumps(doc,indent=2,ensure_ascii=False),encoding="utf8")


def record(out,job,data):
    if not data.get("ok"):
        raise ValueError(str(data.get("error","Export failed")))
    project = Path(data["project_path"])
    stem = project.stem
    image = project.with_suffix(".preview.png")
    image.write_bytes(preview(data))
    quality = data["quality_loop"]
    entry = dict(title=job["title"], project=project.name, image=image.name,
                 png=stem+".png",pdf=stem+".pdf",audit=stem+".quality.html",
                 preset=data["preset"],labels=quality["final"]["labels"],
                 review_required=data["review_required"],selected=quality["selected"],
                 dpi=quality["plan"]["dpi"],page_mm=quality["final"]["page_mm"])
    entry["style"] = data["layout"].get("paper_style", {})
    entry["previews"] = quality.get("preview_count", 0)
    entry["composition"] = quality["final"].get("composition", {})
    notes = []
    if "panel_labels" in job:
        notes.append("、".join(job["panel_labels"])+"。各情景采用相同的地图范围、色带和数值上下限。")
    if quality["plan"]["purpose"]=="terrain":
        notes.append("底图采用数字高程模型。")
    if data.get("vision_path"):
        entry["vision"] = Path(data["vision_path"]).name
    stats = data["layout"].get("map_statistics")
    if stats:
        entry["statistics"] = stem+".statistics.json"
        save(out/entry["statistics"],stats)
        notes.append(f'{stats["label"]}面积为 {stats["selected_km2"]:,.2f} km²，占图内有效栅格投影面积的 {stats["selected_percent"]:.2f}%。')
        if "marginals" in stats["charts"]:
            notes.append("上方与左侧分别沿东西、南北方向等分 100 带，统计各带内所选等级面积。")
        if "profile" in stats:
            p = stats["profile"]
            notes.append(f'A–B 剖面长 {p["distance_km"]:g} km，等距取样 {len(p["elevations_m"])} 次，其中缺失 {p["missing"]} 次。')
    entry["caption"] = "".join(notes)
    return entry


def consistency(entries):
    """Compare like roles only. Different map scales need different distances."""
    shared, issues, distances = {}, [], {}
    for entry in entries:
        style = entry.get("style", {})
        distances[entry["project"]] = style.get("scale_distances", [])

        def flag(key):
            issues.append(dict(project=entry["project"], field=key))
            entry["review_required"] = True
        if not style:
            flag("missing_style")
        for key in ("family", "title_pt", "legend_pt", "frame_mm", "scale_styles", "panel_pt"):
            value = style.get(key)
            if value and (shared.setdefault(key, value) != value or
                          isinstance(value, list) and len(value) > 1):
                flag(key)
        for label, palette in style.get("palettes", {}).items():
            key = "palette/" + label
            if shared.setdefault(key, palette) != palette:
                flag(key)
        for i, label in enumerate(style.get("panels", [])):
            if not label.startswith(f"({chr(97+i)}) "):
                flag("panels")
                break
    return dict(shared=shared, scale_distances=distances, issues=issues, figures=len(entries))


def finish(out,design,entries,request,print_spec=None):
    check = consistency(entries)
    save(out/"consistency.json", check)
    if print_spec:
        save(out/"preflight.json", dict(target=print_spec, checks=[e["preflight"] for e in entries],
             consistency=check["issues"], manual=["字体嵌入、版权、行政界线、期刊具体规范须另行核实"]))
    pending = any(e["review_required"] for e in entries)
    captions = [f'图 {i}　{e["title"]}。{e["caption"]}' for i,e in enumerate(entries,1)]
    (out/"captions.txt").write_text("\n\n".join(captions),encoding="utf8")
    save(out/"manifest.json",dict(request=request,review_required=pending,figures=entries,consistency=check,style=design))
    cards = []
    for i,e in enumerate(entries,1):
        links = "　".join(f'<a href="{escape(e[k])}">{title}</a>' for k,title in
                         (("png","PNG"),("pdf","PDF"),("project","QGIS 工程"),("audit","候选版"),
                          ("statistics","统计数据"),("vision","视觉审图")) if k in e)
        state = "需复核" if e["review_required"] else "导出检查通过"
        cards.append(f'<article><small>FIG. {i:02}　{state}</small><h2>{escape(e["title"])}</h2>'
                     f'<a href="{escape(e["png"])}"><img src="{escape(e["image"])}"></a>'
                     f'<p>{escape(e["caption"])}</p><p>{links}</p></article>')
    palette = next((p for k,p in check["shared"].items() if k.startswith("palette/")), [])
    colors = "".join(f'<i style="background:{c}"></i> {escape(str(label))}　'
                     for _,label,c in palette if re.fullmatch(r"#[0-9a-fA-F]{6}", c))
    if design and design.get("matches"):
        chosen = design["matches"][0]
        colors += f'<p>构图参考　{escape(chosen["id"])}　{escape(chosen["title"])}</p>'
    html = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>科研图集</title><style>body{max-width:1360px;margin:auto;padding:3%;background:#f1f5f3;color:#163833;font:16px/1.6 system-ui}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(510px,100%),1fr));gap:18px}
article{padding:4%;background:white;border-top:3px solid #38776e}img{width:100%;height:58vh;object-fit:contain}
i{display:inline-block;width:38px;height:14px}h2{font-size:19px}a{color:#216259}</style>"""
    if print_spec:
        html += '<a href="preflight.json">投稿前检查</a>　'
    (out/"index.html").write_text(html+f'<h1>科研图集</h1><p>{escape(request)}</p>{colors}　'
        '<a href="consistency.json">系列一致性报告</a>　<a href="plan.json">制图方案</a>　<a href="manifest.json">交付清单</a>　<a href="captions.txt">图注</a><main>'
        +''.join(cards)+'</main></html>',encoding="utf8")
    archive = Path(str(out)+".zip")
    with ZipFile(archive,"x",ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if not p.is_file() or p.name.endswith(("-shm","-wal")):
                continue
            rel = p.relative_to(out).as_posix()
            if p.name.endswith(".quality.json"):
                report = json.loads(p.read_text("utf8"))
                for row in report["candidates"]:
                    for k in ("preview","project_path"):
                        if row.get(k):
                            row[k] = Path(row[k]).relative_to(out).as_posix()
                z.writestr(rel,json.dumps(report,ensure_ascii=False,indent=2))
            else:
                z.write(p,rel)
    return dict(ok=True,review_required=pending,folder=str(out),index_path=str(out/"index.html"),
                archive=str(archive),consistency=check,figures=entries,reference_style=design,
                map_deliverables=[dict(project_path=str(out/e["project"]),
                export_paths=[str(out/e[k]) for k in ("png","pdf")]) for e in entries])


async def publish(args,call,session=None):
    args = deepcopy(args)
    brief = args["quality_loop"]["paper"]
    if not isinstance(brief, dict) or not isinstance(brief.get("request"),str):
        raise ValueError("paper.request needs a research question")
    if type(brief.get("memory",True)) is not bool or brief.get("design_review","local") not in ("local","sampling"):
        raise ValueError("Use boolean memory and local or sampling design_review")
    if "print" in brief and not isinstance(brief["print"],dict):
        raise ValueError("Use a print settings object")
    spec = publication.target({"dpi":args["quality_loop"].get("dpi",600), **brief["print"]}) if "print" in brief else None
    design, paths, votes = await anyio.to_thread.run_sync(gallery.select,brief)
    advice = {}
    if brief.get("design_review") == "sampling":
        if not paths or brief.get("board") is None:
            raise ValueError("Reference sampling requires an analysis board and a reference image")
        advice = await gallery.advise(session, paths[0], brief["request"])
        design["advice"] = advice
    if brief.get("board") is not None:
        brief["board"] = publication.compose(brief,design,votes,advice)
    out,design,jobs = await anyio.to_thread.run_sync(prepare,args,design)
    entries,images = [],[]
    for job in jobs:
        item = deepcopy(job)
        item["project_path"] = str(out/item["project_path"])
        for layer in item["layers"]:
            layer["path"] = str(out/layer["path"])
        content,data = await call("create_map_layout",item)
        images.extend(c for c in content if c.type=="image")
        if data.get("vision_review"):
            for row in data["vision_review"]["rounds"][:-1]:
                changes = dict(row.get("review",{}).get("changes",{}))
                if "chart_size" in changes:
                    job["map_statistics"]["chart_size"] = changes.pop("chart_size")
                if changes:
                    job["quality_loop"].setdefault("visual_feedback",{}).update(changes)
        entry = await anyio.to_thread.run_sync(record,out,job,data)
        if spec:
            entry["preflight"] = await anyio.to_thread.run_sync(publication.preflight,out,entry,data,spec)
            entry["review_required"] |= bool(entry["preflight"]["issues"])
        entries.append(entry)
    save(out/"plan.json",dict(request=args["quality_loop"]["paper"]["request"],style=design,jobs=jobs))
    result = await anyio.to_thread.run_sync(finish,out,design,entries,brief["request"],spec)
    return result,images
