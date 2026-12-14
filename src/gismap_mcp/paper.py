"""Plan a linked publication set from a research brief and role-tagged GIS data."""
import json
import re
import shutil
from copy import deepcopy
from .paper_index import add_layer_notes, add_statistics_notes, write_index
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import anyio

from . import gallery, publication
from .batch import (
    SCENARIO_META,
    audit_batch,
    batch_manifest,
    group_scale,
    normalize_ranges,
    paginate,
    panel_letter,
    scenario_groups,
)
from .reference_style import (
    grid_evidence,
    placement_design,
    reference_layout,
    transfer,
    typography_design,
)
from .vision import patch_loop, preview

INTENTS = {
    "terrain": r"研究区|地形|区位|terrain|study area",
    "series": r"情景|场景|对比|比较|scenario|compar",
    "zoning": r"分级|分区|分布|分类|zon(e|ing)|classif",
    "analysis": r"剖面|统计|占比|边际|分析|profile|statistic|share|analysis",
}


def _series_title(batch, region, metric, page, pages, *, multiple, english):
    # A single comparable group keeps the historical region+metric title so
    # existing briefs produce byte-identical titles; only a genuinely split set
    # (several indicators/regions) needs the group label to stay distinguishable.
    if multiple:
        prefix_region = batch["region"] or region
        prefix_metric = batch["indicator"] or metric
    else:
        prefix_region, prefix_metric = region, metric
    if english:
        base = " · ".join(
            filter(None, (prefix_region, prefix_metric, "Scenario comparison"))
        )
        return base + (f" (page {page}/{pages})" if pages > 1 else "")
    base = prefix_region + prefix_metric + "情景对比"
    return base + (f"（{page}/{pages}）" if pages > 1 else "")


def _project_name(
    figure, goal, *, pages=1, page=1, group_index=None, group=None, multiple=False
):
    parts = [f"fig{figure:02}", goal]
    if multiple and group_index is not None:
        parts.append(f"g{group_index}")
        slug = (
            re.sub(r"[^0-9a-zA-Z]+", "_", str((group or {}).get("label") or ""))
            .strip("_")
            .lower()
        )
        if slug:
            parts.append(slug[:32])
    if pages > 1:
        parts.append(f"p{page:02}")
    return "_".join(parts) + ".qgz"


def _series_jobs(*, args, layers, roles, design, palette, profile, loop, grid, ranges,
                 region, metric, figure_start):
    """Expand comparable scenario groups into ordered, paginated series jobs."""

    batches = scenario_groups(layers, roles["scenario"])
    known = {batch["indicator"] for batch in batches}
    unknown = [name for name in ranges if name not in known]
    if unknown:
        raise ValueError(
            "paper.ranges declares an indicator with no matching scenarios: "
            + ", ".join(sorted(unknown))
        )
    common = roles["base"] + roles["relief"]
    background = roles["background"]
    multiple = len(batches) > 1
    english = args.get("lang") == "en"
    jobs = []
    figure = figure_start
    for group_index, batch in enumerate(batches, 1):
        scale = group_scale(layers, batch, ranges)
        page_sizes = paginate(len(batch["members"]))
        figure += 1
        offset = 0
        for page, size in enumerate(page_sizes, 1):
            members = batch["members"][offset:offset + size]
            captions = batch["captions"][offset:offset + size]
            selected = common + members + background
            options = _panel_options(size, common, selected, grid, offset, captions)
            specs = _series_layers(selected, layers, palette, scale, profile)
            title = _series_title(batch, region, metric, page, len(page_sizes),
                                  multiple=multiple, english=english)
            project = _project_name(
                figure,
                "series",
                pages=len(page_sizes),
                page=page,
                group_index=group_index,
                group=batch,
                multiple=multiple,
            )
            job = dict(layers=specs, title=title, project_path=project,
                       quality_loop=dict(loop, purpose="series"), **options)
            if options.get("quality_grid"):
                job["quality_loop"]["reference_layout"] = {
                    **loop.get("reference_layout", {}),
                    "grid": list(options["quality_grid"]),
                }
            if args.get("lang") is not None:
                job["lang"] = args["lang"]
            if design:
                job["quality_loop"]["design"] = design
            if args.get("footer"):
                job["footer"] = args["footer"]
            job["_batch"] = dict(
                figure=figure,
                group=batch["label"],
                group_key=[batch["label"], batch["indicator"], batch["region"]],
                indicator=batch["indicator"],
                region=batch["region"],
                explicit_group=batch["explicit"],
                page=page,
                pages=len(page_sizes),
                page_size=size,
                panel_offset=offset,
                panels=[
                    dict(
                        index=offset + local,
                        label=options["panel_labels"][local],
                        scenario=captions[local],
                    )
                    for local in range(size)
                ],
                scenarios=list(batch["captions"]),
                scenario_indices=list(batch["members"]),
                range={"min": scale["min"], "max": scale["max"]},
                palette=scale["palette"],
                renderer=scale["renderer"],
                times=list(batch["times"]),
                expected_project=project,
            )
            jobs.append(job)
            offset += size
    return jobs, figure


def plan(args, profile):
    loop, brief, ranges = _paper_brief(args)
    from .preferences import show

    layers, groups = _group_layers(args)
    request = brief["request"]
    goals = _figure_goals(brief, request, groups)
    # Only measurements with enough evidence and accepted ranges are forwarded;
    # the strict quality_loop schema never sees inferred or invented keys.
    measured = reference_layout(profile) if profile else {}
    if measured:
        loop["reference_layout"] = measured
    reference_typography = typography_design(profile) if profile else {}
    reference_placement = placement_design(profile) if profile else {}
    region = str(brief.get("region", ""))
    metric = str(brief.get("metric", ""))
    jobs = []
    figure = 0
    for goal in goals:
        scope = "statistics" if goal == "analysis" else goal
        design = (
            dict(show(scope)[scope]["effective"]) if brief.get("memory", True) else {}
        )
        palette = design.pop("palette", None)
        # Inferred typography is a suggestion only: explicit memory declarations
        # (including user pins) were loaded first and always keep precedence.
        for key, value in reference_typography.items():
            design.setdefault(key, value)
        if goal == "series":
            usable_grid = _series_grid(groups, profile)
            series_jobs, figure = _series_jobs(
                args=args,
                layers=layers,
                roles=groups,
                design=design,
                palette=palette,
                profile=profile,
                loop=loop,
                grid=usable_grid,
                ranges=ranges,
                region=region,
                metric=metric,
                figure_start=figure,
            )
            jobs.extend(series_jobs)
            continue
        selected, options, title, purpose = _configure_thematic(
            region, goal, metric, groups, profile, brief, request,
        )
        for panel in options.get("panel_layers", []):
            panel.extend(
                range(len(selected), len(selected) + len(groups["background"]))
            )
        selected += groups["background"]
        specs = _figure_layers(selected, layers, palette, profile, goal)
        if args.get("lang") == "en":
            title = _english_title(brief, goal, region, metric)
        grid = options.pop("quality_grid", None)
        figure += 1
        job = dict(layers=specs, title=title, project_path=_project_name(figure, goal),
                   quality_loop=dict(loop, purpose=purpose), **options)
        _apply_figure_design(grid, job, loop, args, goal, reference_placement, design)
        jobs.append(job)
    return jobs


def _strip_job(job):
    return {key: value for key, value in job.items() if key != "_batch"}


def prepare(args, design):
    config = args["quality_loop"]["paper"]
    jobs = plan(args, design)
    names = [job["project_path"] for job in jobs]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError("Duplicate figure output paths: " + ", ".join(duplicates))
    target = Path(args["project_path"]).expanduser().resolve()
    out = target.parent / (target.stem + "_paper_" + uuid4().hex[:8])
    sources = {}
    for job in jobs:
        for layer in job["layers"]:
            src = Path(layer["path"]).expanduser().resolve(strict=True)
            if not src.is_file() or src.suffix.lower() not in (
                ".tif",
                ".tiff",
                ".gpkg",
                ".geojson",
            ):
                raise ValueError(
                    "Use self-contained GeoTIFF, GeoPackage or GeoJSON sources"
                )
            if any(Path(str(src) + ext).exists() for ext in ("-wal", "-journal")):
                raise ValueError(
                    "Save and close active GeoPackage edits before packaging"
                )
            if src not in sources:
                sources[src] = f"data/{len(sources)+1:02}_{src.name}"
            layer["path"] = sources[src]
    out.mkdir(parents=True)
    (out / "data").mkdir()
    for src, rel in sources.items():
        shutil.copyfile(src, out / rel)
        for ext in (".aux.xml", ".msk"):
            if Path(str(src) + ext).is_file():
                shutil.copyfile(str(src) + ext, str(out / rel) + ext)
    save(
        out / "plan.json",
        dict(
            request=config["request"],
            style=design,
            jobs=[_strip_job(job) for job in jobs],
            batch=[job["_batch"] for job in jobs if "_batch" in job],
        ),
    )
    shutil.copyfile(
        Path(__file__).with_name("reproduce_paper.py"), out / "reproduce.py"
    )
    (out / "README.md").write_text(
        (
            "# Figure collection\n\nExtract the archive before "
            "opening index.html. Keep data/ beside the "
            "QGIS projects. Edit each figure in Layout Manager. See "
            "captions.txt and plan.json for "
            "captions and rendering settings. With GISMap and QGIS "
            "installed, run reproduce.py to "
            "rebuild from the bundled data without an external vision "
            "model. Regenerate statistics "
            "and profiles after changes to the data, map extent or "
            "transect. A series longer than one "
            "grid is split into ordered pages; the manifest records "
            "page numbers and shared scales.\n"
        )
        if args.get("lang") == "en"
        else "# 科研图集\n\n完整解压，打开 index.html 浏览各图。"
        "保留 data 目录，使用 QGIS 布局管理器编辑对应 QGZ。"
        "图注见 captions.txt。制图方案 plan.json 记录参考图特征和实际渲染参数。"
        "在安装本版 GISMap 和 QGIS 的 Python 环境中运行 reproduce.py "
        "可从随附数据重新生成各图。"
        "脚本不调用外部视觉模型。超出一页网格的系列图会拆成有序分页，"
        "manifest.json 记录页码、"
        "连续面板字母与同一比较组共用的地图范围、色带和数值区间。"
        "修改数据、地图范围或样线后，"
        "请重新生成统计图和剖面。\n",
        encoding="utf8",
    )
    return out, design, jobs


def save(path, doc):
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf8")


def record(out, job, data):
    if not data.get("ok"):
        raise ValueError(str(data.get("error", "Export failed")))
    project = Path(data["project_path"])
    stem = project.stem
    image = project.with_suffix(".preview.png")
    image.write_bytes(preview(data))
    quality = data["quality_loop"]
    entry = dict(title=job["title"], project=project.name, image=image.name,
                 png=stem + ".png", pdf=stem + ".pdf", audit=stem + ".quality.html",
                 preset=data["preset"], labels=quality["final"]["labels"],
                 review_required=data["review_required"], selected=quality["selected"],
                 dpi=quality["plan"]["dpi"], page_mm=quality["final"]["page_mm"])
    entry["style"] = data["layout"].get("paper_style", {})
    entry["previews"] = quality.get("preview_count", 0)
    entry["composition"] = quality["final"].get("composition", {})
    batch = job.get("_batch")
    if isinstance(batch, dict):
        entry["batch"] = batch
    notes = []
    english = job.get("lang") == "en"
    add_layer_notes(job, batch, notes, english, quality)
    if data.get("vision_path"):
        entry["vision"] = Path(data["vision_path"]).name
    stats = data["layout"].get("map_statistics")
    if stats:
        entry["statistics"] = stem + ".statistics.json"
        save(out / entry["statistics"], stats)
        add_statistics_notes(notes, english, stats)
    entry["caption"] = (" " if english else "").join(notes)
    return entry


def consistency(entries, out=None):
    """Compare like roles only. Different map scales need different distances."""
    shared, issues, distances = {}, [], {}
    for entry in entries:
        style = entry.get("style", {})
        distances[entry["project"]] = style.get("scale_distances", [])

        def flag(key, entry=entry):
            issues.append(dict(project=entry["project"], field=key))
            entry["review_required"] = True
        if not style:
            flag("missing_style")
        for key in (
            "family",
            "title_pt",
            "legend_pt",
            "frame_mm",
            "scale_styles",
            "panel_pt",
        ):
            value = style.get(key)
            if value and (shared.setdefault(key, value) != value or
                          isinstance(value, list) and len(value) > 1):
                flag(key)
        for label, palette in style.get("palettes", {}).items():
            key = "palette/" + label
            if shared.setdefault(key, palette) != palette:
                flag(key)
        # Paginated figures continue their panel letters across pages, so their
        # sequence is audited with the batch metadata instead of restarting at
        # "(a)" on every page.
        if not isinstance(entry.get("batch"), dict):
            for i, label in enumerate(style.get("panels", [])):
                if not label.startswith(f"({chr(97+i)}) "):
                    flag("panels")
                    break
    thematic, completeness = audit_batch(entries, out)
    for row in thematic.get("issues", []) + completeness.get("issues", []):
        index = row.get("index")
        if isinstance(index, int) and 0 <= index < len(entries):
            entries[index]["review_required"] = True
        issues.append(dict(project=row.get("project"), field=row["field"]))
    return dict(
        shared=shared,
        scale_distances=distances,
        issues=issues,
        figures=len(entries),
        thematic=thematic,
        completeness=completeness,
        batch=batch_manifest(entries),
    )


def finish(out, design, entries, request, print_spec=None, lang="zh"):
    english = lang == "en"
    def label(zh, en):
        return en if english else zh
    check = consistency(entries, out)
    save(out / "consistency.json", check)
    if print_spec:
        save(
            out / "preflight.json",
            dict(
                target=print_spec,
                checks=[e["preflight"] for e in entries],
                consistency=check["issues"],
                manual=[
                    label(
                        "字体嵌入、版权、行政界线、期刊具体规范须另行核实",
                        "Check font embedding, copyright, "
                        "administrative boundaries and journal requirements.",
                    )
                ],
            ),
        )
    pending = any(e["review_required"] for e in entries)
    captions = [
        (
            f"Figure {i}. {e['title']}. {e['caption']}"
            if english
            else f"图 {i}　{e['title']}。{e['caption']}"
        )
        for i, e in enumerate(entries, 1)
    ]
    (out / "captions.txt").write_text("\n\n".join(captions), encoding="utf8")
    save(
        out / "manifest.json",
        dict(
            request=request,
            review_required=pending,
            figures=entries,
            consistency=check,
            style=design,
            batch=check["batch"],
        ),
    )
    write_index(
        entries, label, check, design, english, print_spec, out,
        request,
    )
    archive = Path(str(out) + ".zip")
    omitted = set()
    for audit in out.glob("*.quality.json"):
        report = json.loads(audit.read_text("utf8"))
        for row in report["candidates"]:
            if row.get("project_path") and row["variant"]["name"] != report["selected"]:
                omitted.add(Path(row["project_path"]).relative_to(out).as_posix())
    with ZipFile(archive, "x", ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if not p.is_file() or p.name.endswith(("-shm", "-wal")) or not p.exists():
                continue
            rel = p.relative_to(out).as_posix()
            if rel in omitted:
                continue
            if p.name.endswith(".quality.html"):
                page = p.read_text("utf8")
                for dropped in omitted:
                    page = page.replace(f'<a href="{quote(dropped)}">候选工程</a>', "")
                z.writestr(rel, page)
            elif p.name.endswith(".quality.json"):
                report = json.loads(p.read_text("utf8"))
                for row in report["candidates"]:
                    for k in ("preview", "project_path"):
                        if row.get(k):
                            row[k] = Path(row[k]).relative_to(out).as_posix()
                    if row.get("project_path") in omitted:
                        row.pop("project_path")
                z.writestr(rel, json.dumps(report, ensure_ascii=False, indent=2))
            else:
                z.write(p, rel)
    return dict(
        ok=True,
        review_required=pending,
        folder=str(out),
        index_path=str(out / "index.html"),
        archive=str(archive),
        consistency=check,
        figures=entries,
        reference_style=design,
        batch=check["batch"],
        map_deliverables=[
            dict(
                project_path=str(out / e["project"]),
                export_paths=[str(out / e[k]) for k in ("png", "pdf")],
            )
            for e in entries
        ],
    )


def _record_selected_changes(job, audit):
    """A review requests edits to the next render, never the current one."""
    rounds = audit["rounds"]
    selected = next(
        (i for i, row in enumerate(rounds) if row["project"] == audit["selected"]), None
    )
    if selected is None:
        raise ValueError("Selected vision project missing from review history")
    for row in rounds[:selected]:
        changes = dict(row.get("review", {}).get("changes", {}))
        if "chart_size" in changes:
            job["map_statistics"]["chart_size"] = changes.pop("chart_size")
        job["quality_loop"] = patch_loop(job["quality_loop"], changes)


async def publish(args, call, session=None, *, workers=1):
    args = deepcopy(args)
    brief = args["quality_loop"]["paper"]
    if not isinstance(brief, dict) or not isinstance(brief.get("request"), str):
        raise ValueError("paper.request needs a research question")
    if type(brief.get("memory", True)) is not bool or brief.get(
        "design_review", "local"
    ) not in (
        "local",
        "sampling",
    ):
        raise ValueError("Use boolean memory and local or sampling design_review")
    if "print" in brief and not isinstance(brief["print"], dict):
        raise ValueError("Use a print settings object")
    normalize_ranges(brief.get("ranges"))
    spec = (
        publication.target(
            {"dpi": args["quality_loop"].get("dpi", 600), **brief["print"]}
        )
        if "print" in brief
        else None
    )
    design, paths, votes = await anyio.to_thread.run_sync(gallery.select, brief)
    advice = {}
    if brief.get("design_review") == "sampling":
        if not paths or brief.get("board") is None:
            raise ValueError(
                "Reference sampling requires an analysis board and a reference image"
            )
        advice = await gallery.advise(session, paths[0], brief["request"])
        design["advice"] = advice
    if brief.get("board") is not None:
        brief["board"] = publication.compose(brief, design, votes, advice)
    out, design, jobs = await anyio.to_thread.run_sync(prepare, args, design)
    entries = [None] * len(jobs)
    previews = [[] for _ in jobs]
    parallel = workers > 1 and len(jobs) > 1 and "vision" not in args["quality_loop"]
    limiter = anyio.CapacityLimiter(workers)

    async def render(index, job):
        item = deepcopy(job)
        # Planning metadata never crosses the worker boundary.
        item.pop("_batch", None)
        item["project_path"] = str(out / item["project_path"])
        for layer in item["layers"]:
            layer["path"] = str(out / layer["path"])
        if parallel:
            # FastMCP executes synchronous tools inline. Dispatch independent
            # calls off the host event loop into the existing backend pool.
            content, data = await anyio.to_thread.run_sync(
                anyio.run, call, "create_map_layout", item, limiter=limiter)
        else:
            content, data = await call("create_map_layout", item)
        previews[index] = [c for c in content if c.type == "image"]
        if data.get("vision_review"):
            _record_selected_changes(job, data["vision_review"])
        entry = await anyio.to_thread.run_sync(record, out, job, data)
        if spec:
            entry["preflight"] = await anyio.to_thread.run_sync(
                publication.preflight, out, entry, data, spec
            )
            entry["review_required"] |= bool(entry["preflight"]["issues"])
        entries[index] = entry

    if parallel:
        async with anyio.create_task_group() as group:
            for index, job in enumerate(jobs):
                group.start_soon(render, index, job)
    else:
        for index, job in enumerate(jobs):
            await render(index, job)
    images = [image for group in previews for image in group]
    save(
        out / "plan.json",
        dict(
            request=args["quality_loop"]["paper"]["request"],
            style=design,
            jobs=[_strip_job(job) for job in jobs],
            batch=[job["_batch"] for job in jobs if "_batch" in job],
        ),
    )
    result = await anyio.to_thread.run_sync(
        finish, out, design, entries, brief["request"], spec, args.get("lang")
    )
    return result, images


def _series_layers(selected, layers, palette, scale, profile):
    specs = []
    for index in selected:
        spec = deepcopy(layers[index])
        role = spec.get("role")
        if palette and role in ("scenario", "dem"):
            style = spec.setdefault("style", {})
            if style.get("palette") in (None, "auto") and style.get(
                "renderer", "pseudocolor"
            ) in ("pseudocolor", "singleband_pseudocolor"):
                style.setdefault("renderer", "pseudocolor")
                style["palette"] = palette
        if role == "scenario":
            style = spec.setdefault("style", {})
            style["min_value"] = scale["min"]
            style["max_value"] = scale["max"]
        spec = transfer(spec, profile)
        spec.pop("role", None)
        for key in SCENARIO_META:
            spec.pop(key, None)
        spec.pop("caption", None)
        if role in ("context", "relief", "background"):
            spec["context_layer"] = True
        if role in ("relief", "background"):
            spec["legend"] = False
        specs.append(spec)
    return specs


def _panel_options(size, common, selected, grid, offset, captions):
    panel_layers = []
    for local in range(size):
        panel = list(range(len(common))) + [len(common) + local]
        panel.extend(range(len(common) + size, len(selected)))
        panel_layers.append(panel)
    labels = [
        f"({panel_letter(offset + local)}) {captions[local]}"
        for local in range(size)
    ]
    options = dict(panel_labels=labels, panel_layers=panel_layers)
    if grid and grid[0] * grid[1] == size:
        options["quality_grid"] = list(grid)
    return options


def _paper_brief(args):
    if args.get("lang") not in (None, "en", "zh"):
        raise ValueError("lang must be en or zh")
    loop = dict(args["quality_loop"])
    brief = loop.pop("paper")
    if (
        not isinstance(brief, dict)
        or not isinstance(brief.get("request"), str)
        or not brief["request"].strip()
    ):
        raise ValueError("paper.request needs a research question")
    if set(brief) - {
        "request",
        "region",
        "metric",
        "figures",
        "references",
        "values",
        "label",
        "line",
        "samples",
        "gallery",
        "example",
        "memory",
        "board",
        "print",
        "design_review",
        "ranges",
    }:
        raise ValueError("Unsupported paper option")
    if set(loop) - {"vision", "dpi", "mode"}:
        raise ValueError("paper manages purpose, column and layout")
    ranges = normalize_ranges(brief.get("ranges"))
    if "print" in brief:
        spec = publication.target({"dpi": loop.get("dpi", 600), **brief["print"]})
        loop.update(dpi=spec["dpi"], print_width_mm=spec["width_mm"])
    loop.setdefault("mode", "curated")
    loop["paper_style"] = True
    return loop, brief, ranges


def _group_layers(args):
    if any(
        v is not None
        and k not in ("layers", "project_path", "quality_loop", "footer", "lang")
        for k, v in args.items()
    ):
        raise ValueError(
            "Use layers, project_path, footer and quality_loop for a paper"
        )
    layers = args["layers"]
    if not isinstance(layers, list) or not layers:
        raise ValueError("Include role-tagged layers")
    groups = {
        k: []
        for k in (
            "base",
            "context",
            "dem",
            "relief",
            "scenario",
            "classes",
            "background",
        )
    }
    for i, layer in enumerate(layers):
        if (
            not isinstance(layer, dict)
            or layer.get("role") not in groups
            or not isinstance(layer.get("path"), str)
        ):
            raise ValueError("Each paper layer needs a path and role")
        if not isinstance(layer.get("style", {}), dict) or set(layer) - {
            "role",
            "path",
            "name",
            "style",
            "legend",
            "caption",
            "group",
            "time",
            "region",
        }:
            raise ValueError(
                "Paper layers accept name, caption, role, path, inline style and legend"
            )
        groups[layer["role"]].append(i)
    for role in ("classes", "dem", "relief"):
        if len(groups[role]) > 1:
            raise ValueError(f"Choose one {role} layer")
    return layers, groups


def _figure_goals(brief, request, groups):
    goals = brief.get("figures")
    if goals is None:
        goals = [
            key for key, pattern in INTENTS.items() if re.search(pattern, request, re.I)
        ]
        if re.search("整套|全套|full set", request, re.I):
            goals = [
                k
                for k, available in zip(
                    INTENTS,
                    (
                        groups["dem"],
                        groups["scenario"],
                        groups["classes"],
                        groups["classes"] and brief.get("values"),
                    ),
                )
                if available or k in goals
            ]
    if (
        not isinstance(goals, list)
        or not goals
        or any(k not in INTENTS for k in goals)
        or len(set(goals)) != len(goals)
    ):
        raise ValueError(
            "Supply paper.figures using terrain, series, zoning or analysis"
        )
    if brief.get("board") is not None and "analysis" not in goals:
        raise ValueError("paper.board requires an analysis figure")
    return goals


def _configure_thematic(region, goal, metric, groups, profile, brief, request):
    title = region + ("" if goal == "terrain" else metric)
    common = (
        groups["base"]
        + (groups["context"] if goal == "terrain" else [])
        + groups["relief"]
    )
    selected = list(common)
    options = {}
    purpose = goal
    if goal in ("zoning", "analysis"):
        if not groups["classes"]:
            raise ValueError("Zoning and analysis need a paletted classes layer")
        selected += groups["classes"]
        if goal == "zoning":
            title += "空间分布" if metric.endswith(("类型", "类别")) else "等级分区"
            purpose = "regional"
            if profile and profile.get("composition") and brief.get("values"):
                options["map_statistics"] = dict(
                    layer=len(common),
                    values=brief["values"],
                    label=brief.get("label"),
                    charts=["donut"],
                )
        else:
            purpose = "statistics"
            if not brief.get("values"):
                raise ValueError(
                    "Specify the class codes of interest via paper.values"
                )
            stats = dict(
                layer=len(common),
                values=brief["values"],
                charts=["marginals", "bars"],
                chart_size="large",
            )
            if brief.get("label"):
                stats["label"] = brief["label"]
            if brief.get("line") is not None:
                if not groups["dem"]:
                    raise ValueError("A transect requires a DEM")
                stats["profile"] = dict(layer=len(selected), line=brief["line"],
                                        samples=brief.get("samples", 301))
                selected += groups["dem"]
                stats["charts"].append("profile")
            elif re.search("剖面|profile", request, re.I):
                raise ValueError("Supply the two projected endpoints in paper.line")
            if brief.get("board") is not None:
                stats.update(charts=["board"], board=brief["board"])
                stats.pop("chart_size", None)
            options["map_statistics"] = stats
            title += "分区面积与地形剖面" if "profile" in stats else (
                "面积统计" if metric.endswith(("类型", "类别")) else "分区面积统计")
    elif goal == "terrain":
        if not groups["dem"]:
            raise ValueError("A study area map requires a DEM")
        selected += groups["dem"]
        title += "研究区地形与地理要素"
    return selected, options, title, purpose


def _figure_layers(selected, layers, palette, profile, goal):
    specs = []
    for index in selected:
        spec = deepcopy(layers[index])
        if palette and spec["role"] in ("scenario", "dem"):
            style = spec.setdefault("style", {})
            if style.get("palette") in (None, "auto") and style.get(
                "renderer", "pseudocolor"
            ) in ("pseudocolor", "singleband_pseudocolor"):
                style.setdefault("renderer", "pseudocolor")
                style["palette"] = palette
        spec = transfer(spec, profile)
        role = spec.pop("role")
        for key in SCENARIO_META:
            spec.pop(key, None)
        if role in ("context", "relief", "background"):
            spec["context_layer"] = True
        spec.pop("caption", None)
        if role == "dem" and goal == "analysis":
            spec.update(visible=False, legend=False)
        if role in ("relief", "background"):
            spec["legend"] = False
        specs.append(spec)
    return specs


def _english_title(brief, goal, region, metric):
    heading = {
        "terrain": "Study area and terrain",
        "series": "Scenario comparison",
        "zoning": "Spatial distribution",
        "analysis": "Area by class and elevation profile"
        if brief.get("line")
        else "Area by class",
    }[goal]
    title = " · ".join(
        filter(None, (region, metric if goal != "terrain" else "", heading))
    )
    return title


def _apply_figure_design(grid, job, loop, args, goal, reference_placement, design):
    if grid:
        job["quality_loop"]["reference_layout"] = {
            **loop.get("reference_layout", {}),
            "grid": grid,
        }
    if args.get("lang") is not None:
        job["lang"] = args["lang"]
    if goal != "series" and loop["mode"] == "curated":
        feedback = {
            k: design.pop(k) for k in ("north_arrow", "legend") if k in design
        }
        # Explicit design/feedback wins; the measured placement is only a fallback.
        feedback = {**reference_placement, **feedback}
        if feedback:
            job["quality_loop"]["visual_feedback"] = feedback
    if design:
        job["quality_loop"]["design"] = design
    if args.get("footer"):
        job["footer"] = args["footer"]


def _series_grid(groups, profile):
    scenarios = groups["scenario"]
    if len(scenarios) < 2:
        raise ValueError("Use 2 or more comparable scenario rasters")
    grid, grid_confidence, grid_source = grid_evidence(profile)
    usable_grid = None
    if (isinstance(grid, list) and len(grid) == 2
            and all(type(v) is int and 1 <= v <= 3 for v in grid)
            and (grid_source == "declared" or grid_confidence >= 0.5)):
        usable_grid = list(grid)
    return usable_grid
