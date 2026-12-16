"""One-worker map routing. Keep raw records and rasters out of the model context."""
from pathlib import Path
import re

from gismap_mcp import approved_maps, recipes
from .layout import LayoutError

_GOALS = (
    ("detail", r"放大|局部|详图|zoom|detail|inset"),
    ("ranked", r"排序|排名|排行|前\s*\d+|堆叠|rank|top\s*\d+|stacked"),
    ("statistics", r"统计|占比|剖面|边缘分布|statistic|profile|marginal|share"),
    ("series", r"情景|多期|对比|比较|scenario|series|compar"),
    ("terrain", r"地形|海拔|高程|elevation|terrain|\bdem\b"),
    ("choropleth", r"分级设色|分村总量|choropleth"),
    ("zoning", r"分区|分类|土地利用|种植类型|classif|zoning"),
    ("surface", r"连续表面|连续栅格|surface"),
)
_UNITS = {"mu": "亩", "亩": "亩", "ha": "ha", "公顷": "ha", "km2": "km²",
          "km²": "km²", "m2": "m²", "m²": "m²", "元": "元", "人": "人"}
_UNIT = re.compile(
    r"(?:_|[（( ]|(?<=[\u4e00-\u9fff]))(" + "|".join(_UNITS) + r")[）)]?$", re.I
)
_TOTAL = re.compile(r"合计|总量|总面积|总计|^total(?:_|$)|^sum(?:_|$)", re.I)
_EXCLUDE = re.compile(
    r"^(?:fid|id|gid|objectid|code|index|grade|rank(?:_no)?|shape_.*|编号|序号|编码|等级)$",
    re.I,
)


def need(message, **data):
    raise LayoutError(message, code="MAP_INPUT_REQUIRED", details=data)


def goal(request, opts, params):
    if params.get("panel_extents"):
        return "detail"
    if "components" in opts or "top" in opts:
        return "ranked"
    if "field" in opts:
        return "choropleth"
    if any(k in opts for k in ("charts", "line", "values")):
        return "statistics"
    if params.get("panel_labels"):
        return "series"
    if "classes" in opts and not re.search(
        r"放大|局部|详图|zoom|detail|inset|统计|占比|剖面|profile|statistic",
        request,
        re.I,
    ):
        return "zoning"
    return next(
        (name for name, pattern in _GOALS if re.search(pattern, request, re.I)), None
    )


def _vector(layer):
    from qgis.core import QgsWkbTypes

    from .field_semantics import profile_layer

    profiles = {c["name"]: c for c in profile_layer(layer, "sample")["fields"]}
    numeric, strings = [], []
    for f in layer.fields():
        if _EXCLUDE.fullmatch(f.name()):
            continue
        if f.isNumeric():
            numeric.append(f.name())
        elif f.typeName().casefold() in ("string", "text", "varchar"):
            strings.append(f.name())
    return dict(
        geometry=QgsWkbTypes.geometryDisplayString(layer.geometryType()).lower(),
        count=layer.featureCount(),
        numeric=numeric,
        candidates=[k for k in numeric if profiles[k]["auto_numeric"]],
        hints={k:profiles[k] for k in numeric},
        strings=strings,
    )


def _verify_totals(path, components, total):
    import math
    from qgis.core import QgsFeatureRequest
    from .loader import load_layer

    layer = load_layer(path).layer
    fields = [*components, total]
    query = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry)
    query.setSubsetOfAttributes(fields, layer.fields())
    for feature in layer.getFeatures(query):
        values = [feature[k] for k in fields]
        if not all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values
        ) or not math.isclose(
            math.fsum(values[:-1]), values[-1], rel_tol=1e-7, abs_tol=1e-6
        ):
            need(
                "Components do not reconcile to the total. Specify fields and units.",
                fields=fields,
            )


def _raster(path, details):
    from osgeo import gdal
    import numpy as np

    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None or ds.RasterCount != 1:
        need("Select a single-band raster", layer=Path(path).name)
    b = ds.GetRasterBand(1)
    mask = b.GetMaskBand()
    codes, lo, hi = set(), float("inf"), float("-inf")
    w, h = ds.RasterXSize, ds.RasterYSize
    # Exact class inventory including rare codes. Stop counting after 32 codes.
    # A bounded grid of valid pixel counts also supplies reproducible zoom targets.
    cells = np.zeros(96*96, dtype="int64")
    for y in range(0, h, 1024):
        for x in range(0, w, 1024):
            window = x, y, min(1024, w-x), min(1024, h-y)
            a = b.ReadAsArray(*window)
            if a is None or np.iscomplexobj(a):
                need("Use a readable real-valued raster")
            valid = np.isfinite(a) & (mask.ReadAsArray(*window) != 0)
            if not valid.any():
                continue
            values = a[valid]
            lo, hi = min(lo, float(values.min())), max(hi, float(values.max()))
            if codes is not None:
                codes.update(np.unique(values).tolist()[:33])
                if len(codes) > 32 or any(not float(v).is_integer() for v in codes):
                    codes = None
            if details:
                iy, ix = np.nonzero(valid)
                cells += np.bincount(
                    (iy + y) * 96 // h * 96 + (ix + x) * 96 // w, minlength=cells.size
                )
    if lo > hi:
        need("No valid raster pixels", layer=Path(path).name)
    names = b.GetCategoryNames() or []
    result = dict(
        codes=sorted(codes) if codes else None,
        limits=[lo, hi],
        unit=b.GetUnitType(),
        categories={
            v: names[int(v)]
            for v in codes or []
            if 0 <= v < len(names) and names[int(v)]
        },
    )
    if details:
        x0, dx, rx, y0, ry, dy = ds.GetGeoTransform()
        if rx or ry or dx <= 0 or dy >= 0:
            need("Provide panel_extents for rotated rasters")
        result["windows"] = windows(cells.reshape(96, 96).tolist(), x0, y0, dx*w, -dy*h)
    return result


def windows(counts, x0, y0, width, height):
    """Score sliding squares by valid-pixel sums in projected map space."""
    n = len(counts)
    step_x, step_y = width/n, height/n
    table = [[0]*(n+1) for _ in range(n+1)]
    for i, row in enumerate(counts, 1):
        for j, count in enumerate(row, 1):
            table[i][j] = count + table[i-1][j] + table[i][j-1] - table[i-1][j-1]
    side = min(width, height) / 7
    nx, ny = max(1, round(side/step_x)), max(1, round(side/step_y))
    scores = []
    for r in range(1, n-ny):
        for c in range(1, n-nx):
            total = table[r+ny][c+nx] - table[r+ny][c] - table[r][c+nx] + table[r][c]
            if total > 0:
                scores.append((-total, r, c))
    picks, boxes = [], []
    for neg, r, c in sorted(scores):
        if neg > scores[0][0] * .15:
            break
        x, y = x0 + (c+nx/2)*step_x, y0 - (r+ny/2)*step_y
        if any(max(abs(x-a), abs(y-b)) < 1.2*side for a, b in picks):
            continue
        picks.append((x, y))
        boxes.append([x-side/2, y-side/2, x+side/2, y+side/2])
        if len(boxes) == 2:
            return [None, *boxes]
    need("No two separated valid-data windows. Provide panel_extents.")


def inspect(spec, details=False):
    from qgis.core import QgsUnitTypes
    from .loader import load_layer

    path = spec["path"]
    loaded = load_layer(path)
    layer = loaded.layer
    crs = layer.crs()
    if not crs.isValid():
        need("Define the source CRS", layer=Path(path).name)
    info = dict(kind=loaded.layer_type, crs=crs.authid(),
                metres=crs.mapUnits() == QgsUnitTypes.DistanceMeters,
                stem=Path(path).stem, role=spec.get("role"))
    if loaded.layer_type == "vector":
        info.update(_vector(layer))
    elif info["role"] != "background":
        info.update(_raster(path, details))
    return info


def vector_job(info, request, kind, opts, reasons):
    numeric = info["numeric"]
    totals = [k for k in numeric if _TOTAL.search(k)]
    candidates = [k for k in numeric if k not in totals]
    units = [_UNIT.search(k) for k in candidates]
    additive = len(candidates) == 3 and all(units) and len({
        _UNITS[m.group(1).lower()] for m in units if m}) == 1
    rank = kind == "ranked" or (
        kind in (None, "statistics")
        and (
            re.search("构成|结构|composition", request, re.I)
            or (not request and additive and len(totals) == 1)
        )
    )
    if rank:
        if not info["metres"]:
            need("Ranked maps require projected polygon units in metres")
        if "components" not in opts:
            if not additive:
                need(
                    "Specify three additive fields via components and unit",
                    numeric=numeric,
                )
            opts["components"] = {k: k[:m.start()] for k, m in zip(candidates, units)}
            unit = _UNITS[units[0].group(1).lower()]
            if opts.setdefault("unit", unit) != unit:
                need("Provided unit conflicts with component fields", inferred=unit)
            if len(totals) == 1 and "path" in info:
                _verify_totals(info["path"], candidates, totals[0])
                reasons.append("已逐行核对分项之和与合计字段")
        if not isinstance(opts["components"], dict) or not set(
            opts["components"]
        ) <= set(numeric):
            need("Choose numeric component fields", numeric=numeric)
        names = info["strings"]
        if "name_field" not in opts:
            known = [
                s
                for s in names
                if s.lower()
                in ("name", "place", "village", "村名", "名称", "地名", "行政区名")
            ]
            if len(known or names) != 1:
                need("Specify name_field for map-to-chart linkage", fields=names)
            opts["name_field"] = (known or names)[0]
        if opts["name_field"] not in names or not opts.get("unit"):
            need("Confirm name_field and unit", fields=names)
        reasons.append("按三项同单位数值之和排序，地图和条形图共享编号")
        return "ranked"
    if kind not in (None, "choropleth"):
        need(
            "The requested workflow needs raster data or explicit ranked components",
            requested=kind,
        )
    if not opts.get("field"):
        numeric = info.get("candidates", numeric)
    matched = [k for k in numeric if re.search(
        r"(?<![a-z0-9_])" + re.escape(k) + r"(?![a-z0-9_])", request, re.I)]
    field = opts.get("field")
    if not field:
        hints = info.get("hints", {})
        thematic = [
            k for k in numeric if hints.get(k, {}).get("role") in ("density", "rate")
        ]
        pool = matched or thematic or numeric
        if len(pool) == 1 and not matched:
            profile = hints.get(pool[0], {})
            if profile.get("role") in {"total", "ratio"} and not kind:
                need("Confirm a suitable denominator or reference before mapping",
                     field=pool[0], recommendation=profile["recommendation"])
        if len(pool) != 1:
            need("Choose one thematic field", numeric=pool,
                 recommendations={k:v["recommendation"] for k,v in hints.items()})
        field = pool[0]
    if field not in numeric:
        need("Specify a numeric thematic field", numeric=numeric)
    hint = info.get("hints", {}).get(field)
    if hint:
        reasons.extend([hint["recommendation"]["why"], *hint["warnings"]])
    opts["field"] = field
    opts.setdefault("metric", field)
    reasons.append("按数值字段 " + field + " 分级设色")
    return "choropleth"


def choose(params, info, kind, request, opts, reasons):
    layers = params["layers"]
    rasters = [
        i
        for i, m in enumerate(info)
        if m["kind"] == "raster" and m["role"] != "background"
    ]
    vectors = [i for i, m in enumerate(info) if m["kind"] == "vector"]
    if any(info[i]["geometry"] != "polygon" for i in vectors):
        need(
            "Automatic map matching supports polygon, single-band raster and DEM inputs"
        )
    if len({m["crs"] for m in info}) != 1:
        need("Align all automatic map layers to a shared CRS")
    if not rasters:
        mains = [
            i for i in vectors if info[i]["count"] > 1 and info[i]["role"] != "boundary"
        ]
        if len(mains) != 1:
            need(
                "Identify one thematic polygon layer. Tag outlines with role=boundary."
            )
        first = mains[0]
        if kind == "zoning" and "构成" in request:
            kind = "ranked"
        selected = vector_job(info[first], request, kind, opts, reasons)
        if selected == "ranked":
            for layer in layers:
                if layer.get("role") == "boundary":
                    layer.pop("role")
        return selected, [first]
    if "line" in opts:
        candidates = [i for i in rasters if info[i]["codes"] is not None]
        if len(rasters) != 2 or len(candidates) != 1:
            need("Profile requires a class raster and a continuous DEM")
        rasters.sort(key=lambda i: i != candidates[0])
    elif len(rasters) > 1 and (kind == "series" or (kind is None and "metric" in opts)):
        if not opts.get("metric"):
            need("Confirm the common metric and unit before combining raster scales")
        if any(info[i]["codes"] is not None for i in rasters):
            need("Confirm a common continuous scale with the explicit series recipe")
        params.setdefault("panel_labels", [info[i]["stem"] for i in rasters])
        opts.setdefault("range", [min(info[i]["limits"][0] for i in rasters),
                                  max(info[i]["limits"][1] for i in rasters)])
        reasons.append("使用同一指标的联合范围和共享色阶")
        return "series", rasters
    elif len(rasters) != 1:
        need(
            "Specify a single thematic raster, mark backgrounds or give a comparison "
            "metric"
        )
    main = info[rasters[0]]
    codes = main["codes"]
    if kind in ("terrain", "surface") or (
        not kind and codes is None and "classes" not in opts
    ):
        dem = re.search(
            r"(^|[_ -])(dem|dtm|elevation)([_ -]|$)|高程|地形", main["stem"], re.I
        )
        selected = kind or ("terrain" if dem else "surface")
        reasons.append(
            "单波段连续数值，使用地形色带"
            if selected == "terrain"
            else "单波段连续数值，使用顺序色带"
        )
        return selected, rasters
    if kind not in (None, "zoning", "detail", "statistics"):
        need("Input does not support this workflow", requested=kind)
    if codes is None:
        need("Provide a classified raster with at most 32 integer codes")
    if "classes" not in opts:
        if len(codes) > len(recipes.COLORS):
            need("Supply class labels and colors", codes=codes)
        opts["classes"] = [[c, main["categories"].get(c, f"编码 {c:g}")] for c in codes]
    if {row["value"] for row in recipes._classes(opts["classes"])} != set(codes):
        need("Class definitions must match all valid raster codes", codes=codes)
    reasons.append("已排除无效像元并核对全部分类编码")
    if kind == "detail":
        if not params.get("panel_extents"):
            params["panel_extents"] = main["windows"]
            reasons.append("按有效像元数量选择两个相隔的局部窗口")
        overview, detail = (
            ("Overview", "Detail") if params.get("lang") == "en" else ("全域", "局部")
        )
        params.setdefault(
            "panel_labels",
            [f"(a) {overview}"]
            + [
                f"({chr(97 + i)}) {detail} {i}"
                for i in range(1, len(params["panel_extents"]))
            ],
        )
    if kind == "statistics":
        if not main["metres"]:
            need("Use a projected CRS in metres for area statistics")
        focal = [
            row for row in opts["classes"] if row[1].casefold() in request.casefold()
        ]
        if "values" not in opts and len(focal) == 1:
            opts.update(values=[focal[0][0]])
            opts.setdefault("label", focal[0][1])
        if "values" not in opts:
            if "marginals" in opts.get("charts", []) or "donut" in opts.get(
                "charts", []
            ):
                need("Specify focal class values", codes=codes)
            opts["values"] = codes
            opts.setdefault(
                "charts", ["bars", "profile"] if "line" in opts else ["bars"]
            )
        reasons.append("按分类栅格统计各类面积")
    return kind or "zoning", rasters


def resolve(params):
    params = dict(params, layers=[dict(x) for x in params["layers"]])
    opts = dict(params.pop("auto_recipe"))
    preferences = {k: opts.pop(k) for k in ("memory", "design") if k in opts}
    dry = opts.pop("plan_only", False)
    request = opts.pop("request", params.get("title", ""))
    approved = opts.pop("approved", True)
    if (
        not isinstance(request, str)
        or type(dry) is not bool
        or type(approved) is not bool
    ):
        raise ValueError(
            "request must be text; plan_only and approved must be booleans"
        )
    kind = goal(request, opts, params)
    if (
        kind == "statistics"
        and "line" not in opts
        and re.search(r"剖面|profile", request, re.I)
    ):
        need("Provide line endpoints and a DEM for a profile")
    number = re.search(r"(?:前|top)\s*(\d+)", request, re.I)
    if number and kind == "ranked":
        opts.setdefault("top", int(number.group(1)))
    layers = params["layers"]
    reasons = []
    exact = None
    if (
        approved
        and not opts
        and all(set(s) == {"path"} for s in layers)
        and not any(
            k in params
            for k in ("preset", "panel_extents", "panel_labels", "scale_adaptive")
        )
    ):
        exact = approved_maps.lookup([s["path"] for s in layers], kind)
    if exact:
        name, selected, order = exact
        recipe = "@" + name
        reasons.append("输入文件内容与已审核模板一致，按模板槽位恢复图层顺序")
        evidence = []
    else:
        info = [
            dict(
                inspect(s, kind == "detail" and not params.get("panel_extents")),
                path=s["path"],
            )
            for s in layers
        ]
        rasters = [
            i
            for i, m in enumerate(info)
            if m["kind"] == "raster" and m["role"] != "background"
        ]
        polygons = [
            i
            for i, m in enumerate(info)
            if m.get("geometry") == "polygon" and m["count"] > 1
        ]
        if (approved and not rasters and len(polygons) == 1 and kind in (None, "ranked")
                and "components" not in opts):
            prior = approved_maps.source_style(layers[polygons[0]]["path"], "ranked")
            if prior:
                opts = {**prior, **opts}
                kind = "ranked"
                reasons.append("沿用相同面数据已审核的字段与单位")
        if (
            approved
            and len(rasters) == 1
            and info[rasters[0]]["codes"]
            and kind in (None, "zoning", "statistics", "detail")
            and "classes" not in opts
        ):
            prior = approved_maps.source_style(layers[rasters[0]]["path"], "statistics")
            if prior:
                opts = {**prior, **opts}
                reasons.append("沿用相同栅格已审核的分类名称和配色")
        selected, first = choose(params, info, kind, request, opts, reasons)
        order = first + [i for i in range(len(layers)) if i not in first]
        recipe = dict(name=selected, **opts)
        evidence = [{k: v for k, v in m.items() if k in (
            "kind", "crs", "geometry", "count", "codes", "limits")} for m in info]
    params["layers"] = [layers[i] for i in order]
    spec = {"name": recipe} if isinstance(recipe, str) else recipe
    job = recipes.expand(params, {**spec, **preferences})
    if selected == "statistics" and exact:
        stats = job["map_statistics"]
        classes = job["layers"][stats["layer"]]["style"]["classes"]
        focal = [c for c in classes if c["label"].casefold() in request.casefold()]
        if len(focal) == 1:
            stats.update(values=[focal[0]["value"]], label=focal[0]["label"])
            reasons.append("按需求匹配统计类别 " + focal[0]["label"])
        elif request:
            stats.update(values=[c["value"] for c in classes], charts=["bars"])
            stats.pop("label", None)
            reasons.append("未明确单一类别，仅展示各类别面积占比")
    job.setdefault("preset", "auto")
    report = dict(workflow=selected, recipe=recipe, input_order=order, reasons=reasons,
                  evidence=evidence, approved=bool(exact))
    if job.get("_preference_sources"):
        report["preferences"] = job["_preference_sources"]
    if not exact and selected == "detail":
        report["panel_extents"] = params["panel_extents"]
    if selected == "statistics":
        report["statistics"] = job["map_statistics"]
    return job, report, dry
