"""One-worker map routing. Keep raw records and rasters out of the model context."""
from copy import deepcopy
from pathlib import Path
import re

from gismap_mcp import approved_maps, recipes
from .layout import LayoutError
from .style_prediction import predict_styles

_HIGH_CONFIDENCE = 0.76
_AMBIGUITY_MARGIN = 0.08
_MIN_COMPETITOR = 0.70
_MAX_REPORT_CANDIDATES = 5
_MAX_REPORT_IGNORED = 8
_MAX_REPORT_WARNINGS = 6
_VECTOR_STYLE_OPTS = frozenset({
    "field", "count", "classes", "mode", "palette", "semantics", "center",
    "number_format", "stroke_color", "stroke_width", "size", "width",
    "radius", "radius_unit", "weight_field", "fields", "colors",
    "marker_shape", "casing_mm", "casing_color", "label_field", "metric",
})
_BIV_RE = re.compile(
    r"双变量|协同|关系|耦合|联合|bivariate|joint|correlation", re.I
)
_HM_RE = re.compile(r"热力图?|核密度|heatmap|kde", re.I)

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


def _profile_vector(layer):
    from .field_semantics import profile_layer

    return profile_layer(layer, mode="auto")


def _vector(layer, role=None):
    from qgis.core import QgsWkbTypes

    geom = QgsWkbTypes.geometryDisplayString(layer.geometryType()).lower()
    count = layer.featureCount()
    numeric, strings = [], []
    for f in layer.fields():
        if _EXCLUDE.fullmatch(f.name()):
            continue
        if f.isNumeric():
            numeric.append(f.name())
        elif f.typeName().casefold() in ("string", "text", "varchar"):
            strings.append(f.name())
    info = dict(geometry=geom, count=count, numeric=numeric, strings=strings)
    if role not in ("boundary", "background") and count > 1:
        info["profile"] = _profile_vector(layer)
    return info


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
        info.update(_vector(layer, role=spec.get("role")))
    elif info["role"] != "background":
        info.update(_raster(path, details))
    return info


def _style_summary(entry):
    style = entry["style"]
    summary = {
        "renderer": style["renderer"],
        "confidence": entry["confidence"],
        "why": entry["why"],
    }
    if "field" in entry:
        summary["field"] = entry["field"]
    if "fields" in entry:
        summary["fields"] = list(entry["fields"])
    if "role" in entry:
        summary["role"] = entry["role"]
    return summary


def _bounded_diagnostics(prediction):
    styles = prediction.get("styles") or []
    ignored = prediction.get("ignored_fields") or []
    warnings = prediction.get("warnings") or []
    return {
        "candidates": [_style_summary(s) for s in styles[:_MAX_REPORT_CANDIDATES]],
        "candidate_count": len(styles),
        "ignored_fields": ignored[:_MAX_REPORT_IGNORED],
        "ignored_field_count": len(ignored),
        "warnings": warnings[:_MAX_REPORT_WARNINGS],
        "warning_count": len(warnings),
    }


def _ranked_label_prefix(name, unit):
    match = _UNIT.search(name)
    if match:
        return name[:match.start()]
    suffix = "_" + unit
    return name[:-len(suffix)] if name.lower().endswith(suffix.lower()) else name


def _resolve_ranked_profile(info, profile, prediction, request, kind, opts, reasons):
    ranked_group = prediction.get("ranked_group")
    rec_fields = prediction.get("recommended_fields") or []
    explicit_ranked = kind == "ranked" or "components" in opts or "top" in opts
    comp_intent = bool(re.search("构成|结构|composition", request, re.I))
    other_recs = (
        [r for r in rec_fields if r["field"] not in ranked_group["components"]]
        if ranked_group is not None
        else rec_fields
    )
    auto_ranked = (
        not request
        and ranked_group is not None
        and ranked_group.get("total_field")
        and not other_recs
    )
    if not (
        explicit_ranked
        or (kind in (None, "statistics") and (comp_intent or auto_ranked))
    ):
        return False
    if not info["metres"] or info["geometry"] != "polygon":
        need("Ranked maps require projected polygon units in metres")
    all_numeric = [f["name"] for f in profile.get("fields", []) if f.get("numeric")]
    if "components" not in opts:
        if ranked_group is None:
            need(
                "Specify three additive fields via components and unit",
                numeric=info["numeric"],
            )
        comps = ranked_group["components"]
        unit = ranked_group["unit"]
        opts["components"] = {k: _ranked_label_prefix(k, unit) for k in comps}
        if opts.setdefault("unit", unit) != unit:
            need("Provided unit conflicts with component fields", inferred=unit)
        total_field = ranked_group.get("total_field")
        if total_field and "path" in info:
            _verify_totals(info["path"], comps, total_field)
            reasons.append("已逐行核对分项之和与合计字段")
    if not isinstance(opts["components"], dict) or not (
        set(opts["components"]) <= set(all_numeric)
    ):
        need("Choose numeric component fields", numeric=all_numeric)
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
    return True


def _need_diag(msg, diag, reason):
    need(msg, **diag, reasons=[reason])


def _select_predicted_style(prediction, request, geom):
    styles = prediction["styles"]
    diag = _bounded_diagnostics(prediction)
    if _BIV_RE.search(request):
        pool = [s for s in styles if s["style"]["renderer"] == "bivariate"]
        if geom != "polygon" or not pool or pool[0]["confidence"] < _HIGH_CONFIDENCE:
            _need_diag(
                "Bivariate mapping requires polygon geometry and 2 numeric fields",
                diag,
                "明确请求双变量设色（bivariate），但当前图层几何或可用数值字段"
                "不支持双变量制图，禁止回退为普通单变量分级。",
            )
    elif _HM_RE.search(request):
        pool = (
            [s for s in styles if s["style"]["renderer"] == "heatmap"]
            if geom == "point"
            else []
        )
        if geom != "point" or not pool or pool[0]["confidence"] < _HIGH_CONFIDENCE:
            _need_diag(
                "Heatmap requires a point layer with an eligible weight field",
                diag,
                "明确请求热力图（heatmap），但当前图层不是点要素或缺少正值"
                "权重依据，禁止回退为普通分级。",
            )
    else:
        pool = [
            s for s in styles if s["style"]["renderer"] in ("graduated", "categorized")
        ]

    top = pool[0] if pool else None
    if top is None or top["confidence"] < _HIGH_CONFIDENCE:
        reasons = diag["warnings"] or [
            "未找到高置信且明确的专题字段，需人工指定字段或制图目标。"
        ]
        need(
            "No unique high-confidence thematic field selected",
            **diag,
            reasons=reasons,
        )
    competitors = [
        s for s in pool[1:]
        if s.get("field") != top.get("field")
        and top["confidence"] - s["confidence"] < _AMBIGUITY_MARGIN
        and s["confidence"] >= _MIN_COMPETITOR
    ]
    if competitors:
        names = ", ".join(
            str(s.get("field") or s["style"]["renderer"]) for s in [top, *competitors]
        )
        _need_diag(
            f"Multiple candidate fields have close scores ({names}); specify field",
            diag,
            f"候选字段（{names}）得分接近，存在制图歧义，请明确目标字段或制图意图。",
        )
    return top


def _explicit_bivariate_style(profile, focused, finfo, field, geom, diag):
    if geom != "polygon":
        _need_diag(
            "Bivariate mapping requires polygon geometry",
            diag,
            "明确请求双变量设色（bivariate），但当前图层不是多边形面图层，"
            "禁止回退为普通分级。",
        )
    fmap = {f["name"]: f for f in profile.get("fields", []) if f.get("name")}
    partner = next(
        (
            r["field"]
            for r in focused.get("recommended_fields") or ()
            if r["field"] != field
            and fmap.get(r["field"], {}).get("numeric")
            and fmap.get(r["field"], {}).get("eligible")
            and r["role"] in ("density", "change", "ratio", "continuous")
        ),
        None,
    )
    if not (finfo.get("numeric") and finfo.get("eligible")) or partner is None:
        _need_diag(
            "Bivariate mapping requires two eligible numeric polygon fields",
            diag,
            f"明确请求双变量设色（bivariate），但字段 '{field}' 或图层"
            "缺少第二个有效数值专题字段，禁止回退为普通分级。",
        )
    return {
        "style": {"renderer": "bivariate", "fields": [field, partner]},
        "why": f"按显式字段 '{field}' 与 '{partner}' 构造 3×3 双变量协同设色。",
        "confidence": 0.92,
        "fields": [field, partner],
        "role": "bivariate",
    }


def _explicit_heatmap_style(finfo, field, geom, diag):
    if geom != "point":
        _need_diag(
            "Heatmap requires point geometry",
            diag,
            "明确请求热力图（heatmap），但当前图层不是点要素图层，"
            "禁止回退为普通分级。",
        )
    fmin = finfo.get("min")
    valid = (
        bool(finfo.get("numeric"))
        and bool(finfo.get("eligible"))
        and (fmin is None or fmin >= 0)
    )
    if not valid:
        _need_diag(
            f"Field '{field}' cannot be used as a positive heatmap weight",
            diag,
            f"明确请求热力图（heatmap），但字段 '{field}' 非正值可分级"
            "数值列，不能作为核密度权重，禁止回退为普通分级。",
        )
    return {
        "style": {
            "renderer": "heatmap",
            "palette": "inferno",
            "radius": 12.0,
            "radius_unit": "millimeters",
            "weight_field": field,
        },
        "why": f"点要素图层按显式字段 '{field}' 加权生成核密度热力图。",
        "confidence": 0.92,
        "role": "heatmap",
    }


def _select_explicit_field_style(profile, focused, finfo, field, request, geom):
    diag = _bounded_diagnostics(focused)
    if _BIV_RE.search(request):
        return _explicit_bivariate_style(profile, focused, finfo, field, geom, diag)
    if _HM_RE.search(request):
        return _explicit_heatmap_style(finfo, field, geom, diag)
    chosen = next((s for s in focused["styles"] if s.get("field") == field), None)
    if chosen is not None:
        return chosen
    return dict(
        style=dict(
            renderer="graduated", field=field, mode="jenks",
            classes=5, palette="crameri_batlow",
        ),
        why=f"按显式指定字段 {field} 分级设色。",
        confidence=0.95,
        field=field,
    )


def _vector_job_profiled(info, request, kind, opts, reasons):
    profile = info["profile"]
    geom = info["geometry"]
    prediction = predict_styles(profile, geom, request=request)
    if _resolve_ranked_profile(info, profile, prediction, request, kind, opts, reasons):
        return "ranked", prediction, None
    share_vec = (
        kind == "statistics"
        and re.search(
            r"占比|比重|份额|比例|百分比|share|pct|percent|proportion",
            request,
            re.I,
        )
        and not re.search(r"剖面|边缘分布|profile|marginal|donut", request, re.I)
    )
    if share_vec:
        kind = None
    if kind not in (None, "choropleth", "zoning"):
        need(
            "The requested workflow needs raster data or explicit ranked components",
            requested=kind,
        )
    field_map = {f["name"]: f for f in profile.get("fields", []) if f.get("name")}
    if "field" in opts:
        field = opts["field"]
        finfo = field_map.get(field)
        bad_roles = (
            "identifier", "code", "constant", "empty", "sequence", "numeric_text"
        )
        if (
            not finfo
            or (not finfo.get("numeric") and finfo.get("role") != "category")
            or finfo.get("role") in bad_roles
        ):
            diag = _bounded_diagnostics(prediction)
            need(
                "Specify a valid thematic field",
                numeric=info["numeric"],
                ignored_fields=diag["ignored_fields"],
                ignored_field_count=diag["ignored_field_count"],
            )
        focused = predict_styles(profile, geom, request=f"{request} {field}".strip())
        chosen = _select_explicit_field_style(
            profile, focused, finfo, field, request, geom
        )
        prediction = focused
    else:
        chosen = _select_predicted_style(prediction, request, geom)
        if chosen.get("field"):
            opts["field"] = chosen["field"]
    if chosen.get("field"):
        opts.setdefault("metric", chosen["field"])
    reasons.append(chosen["why"])
    if prediction["ignored_fields"]:
        skipped = ", ".join(x["field"] for x in prediction["ignored_fields"][:4])
        suffix = " 等" if len(prediction["ignored_fields"]) > 4 else ""
        cnt = len(prediction["ignored_fields"])
        reasons.append(f"已排除 {cnt} 个非专题字段（{skipped}{suffix}）")
    non_single = [s for s in prediction["styles"] if s["style"]["renderer"] != "single"]
    other_cnt = max(0, len(non_single) - 1)
    if other_cnt:
        reasons.append(f"另有 {other_cnt} 个候选样式可供显式切换")
    renderer = chosen["style"]["renderer"]
    is_poly_grad = geom == "polygon" and renderer == "graduated"
    workflow = "choropleth" if is_poly_grad else renderer
    return workflow, prediction, chosen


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
    matched = [k for k in numeric if re.search(
        r"(?<![a-z0-9_])" + re.escape(k) + r"(?![a-z0-9_])", request, re.I)]
    field = opts.get("field")
    if not field:
        pool = matched or totals or numeric
        if len(pool) != 1:
            need("Choose one thematic field", numeric=numeric)
        field = pool[0]
    if field not in numeric:
        need("Specify a numeric thematic field", numeric=numeric)
    opts["field"] = field
    opts.setdefault("metric", field)
    reasons.append("按数值字段 " + field + " 分级设色")
    return "choropleth"


def _choose_vector(layers, info, vectors, kind, request, opts, reasons):
    mains = [
        i for i in vectors if info[i]["count"] > 1 and info[i]["role"] != "boundary"
    ]
    if len(mains) != 1:
        need("Identify one thematic vector layer. Tag outlines with role=boundary.")
    first = mains[0]
    if kind == "zoning" and "构成" in request:
        kind = "ranked"
    if "profile" in info[first]:
        selected, prediction, chosen = _vector_job_profiled(
            info[first], request, kind, opts, reasons
        )
        info[first]["_prediction"] = prediction
        info[first]["_chosen_style"] = chosen
    else:
        if info[first]["geometry"] != "polygon":
            need(
                "Automatic map matching supports polygon, single-band raster "
                "and DEM inputs"
            )
        selected = vector_job(info[first], request, kind, opts, reasons)
    if selected == "ranked":
        for layer in layers:
            if layer.get("role") == "boundary":
                layer.pop("role")
    return selected, [first]


def choose(params, info, kind, request, opts, reasons):
    layers = params["layers"]
    rasters = [
        i
        for i, m in enumerate(info)
        if m["kind"] == "raster" and m["role"] != "background"
    ]
    vectors = [i for i, m in enumerate(info) if m["kind"] == "vector"]
    if not rasters:
        geoms = ("polygon", "point", "line")
        if any(info[i]["geometry"] not in geoms for i in vectors):
            need(
                "Automatic map matching supports polygon, point, line, "
                "single-band raster and DEM inputs"
            )
        if len({m["crs"] for m in info}) != 1:
            need("Align all automatic map layers to a shared CRS")
        return _choose_vector(layers, info, vectors, kind, request, opts, reasons)
    if any(info[i]["geometry"] != "polygon" for i in vectors):
        need(
            "Automatic map matching supports polygon, single-band raster and DEM inputs"
        )
    if len({m["crs"] for m in info}) != 1:
        need("Align all automatic map layers to a shared CRS")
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


def _preferred_choropleth_palette(preferences):
    from gismap_mcp import preferences as pref_mod

    memory = preferences.get("memory", True)
    override = preferences.get("design", {})
    if type(memory) is not bool or not isinstance(override, dict):
        return None
    if "palette" in override:
        return override["palette"], "request"
    if not memory:
        return None
    state = pref_mod.show("choropleth").get("choropleth", {})
    effective = state.get("effective") or {}
    if "palette" in effective:
        src = "pinned" if "palette" in state.get("pinned", {}) else "learned"
        return effective["palette"], src
    return None


def _validate_predicted_style(style, main_info):
    from gismap_mcp.utils.presets import load_presets
    from .styling_breaks import StylingError
    from .styling_validation import validate_style_spec

    geom = main_info.get("geometry")
    if geom != "polygon" and style.get("renderer") in ("bivariate", "significance"):
        raise ValueError(f"{style.get('renderer')} requires polygon geometry")
    if geom != "point" and (
        style.get("renderer") == "heatmap" or style.get("marker_shape") is not None
    ):
        raise ValueError("heatmap and marker_shape require point geometry")
    if geom != "line" and (
        style.get("casing_mm") is not None or style.get("casing_color") is not None
    ):
        raise ValueError("casing_mm and casing_color require line geometry")
    try:
        validate_style_spec(style, library=load_presets(), allow_auto_palette=False)
    except StylingError as exc:
        raise LayoutError(str(exc), code=exc.code, details=exc.details) from exc


def _expand_vector_prediction(params, opts, preferences, selected, info, first):
    main_info = info[first[0]] if first else {}
    chosen = main_info.get("_chosen_style")
    prediction = main_info.get("_prediction")
    if chosen is None:
        recipe = dict(name=selected, **opts)
        job = recipes.expand(params, {**recipe, **preferences})
        return job, recipe, prediction, None
    style = deepcopy(chosen["style"])
    thematic_pos = sum(
        1 for lr in params["layers"][1:] if lr.get("role", "boundary") == "boundary"
    )
    pref_pal = _preferred_choropleth_palette(preferences)
    work_opts = dict(opts)
    if selected == "choropleth":
        if "classes" in work_opts and "count" not in work_opts:
            work_opts["count"] = work_opts.pop("classes")
        recipe = dict(
            name="choropleth",
            field=work_opts.pop("field", style["field"]),
            count=work_opts.pop("count", style["classes"]),
            mode=work_opts.pop("mode", style["mode"]),
        )
        allow_pref = pref_pal is not None and (
            pref_pal[1] == "request"
            or style.get("semantics") not in ("diverging", "ratio")
        )
        if "palette" in work_opts:
            recipe["palette"] = work_opts.pop("palette")
        elif not allow_pref:
            recipe["palette"] = style["palette"]
        for k in (
            "semantics", "center", "number_format", "stroke_color", "stroke_width"
        ):
            if k in work_opts:
                recipe[k] = work_opts.pop(k)
            elif k in style:
                recipe[k] = style[k]
        recipe.update(work_opts)
        job = recipes.expand(params, {**recipe, **preferences})
        effective = deepcopy(job["layers"][thematic_pos]["style"])
        _validate_predicted_style(effective, main_info)
        recipe["palette"] = effective["palette"]
        return job, recipe, prediction, effective

    unknown = set(work_opts) - _VECTOR_STYLE_OPTS
    if unknown:
        raise ValueError(f"Unused recipe parameters: {sorted(unknown)}")
    if "count" in work_opts and "classes" not in work_opts:
        work_opts["classes"] = work_opts.pop("count")
    metric = work_opts.pop("metric", None)
    label_field = work_opts.pop("label_field", None)
    if style.get("renderer") in ("bivariate", "heatmap"):
        work_opts.pop("field", None)
    if "palette" not in work_opts and pref_pal is not None:
        if (
            style.get("renderer") in ("graduated", "categorized")
            and style.get("semantics") not in ("diverging", "ratio")
        ):
            work_opts["palette"] = pref_pal[0]
    style.update(work_opts)
    if label_field is not None:
        style["labels"] = dict(
            field=label_field, placement="horizontal", font_size=7.5, halo_size=0.48
        )
    _validate_predicted_style(style, main_info)
    placeholder = {
        "name": "choropleth",
        "field": style.get("field") or main_info.get("stem") or "thematic",
        "palette": "crameri_batlow",
    }
    job = recipes.expand(params, {**placeholder, **preferences})
    job["layers"][thematic_pos]["style"] = deepcopy(style)
    fb = (
        ", ".join(style["fields"])
        if "fields" in style
        else main_info.get("stem", "thematic")
    )
    job["layers"][thematic_pos]["name"] = metric or style.get("field") or fb
    res_recipe = dict(name=selected, style=deepcopy(style))
    return job, res_recipe, prediction, deepcopy(style)


def _apply_source_priors(layers, info, opts, kind, reasons):
    rasters = [
        i for i, m in enumerate(info)
        if m["kind"] == "raster" and m["role"] != "background"
    ]
    polygons = [
        i for i, m in enumerate(info)
        if m.get("geometry") == "polygon" and m["count"] > 1
    ]
    if (not rasters and len(polygons) == 1 and kind in (None, "ranked")
            and "components" not in opts):
        prior = approved_maps.source_style(layers[polygons[0]]["path"], "ranked")
        if prior:
            opts, kind = {**prior, **opts}, "ranked"
            reasons.append("沿用相同面数据已审核的字段与单位")
    if (len(rasters) == 1 and info[rasters[0]]["codes"]
            and kind in (None, "zoning", "statistics", "detail")
            and "classes" not in opts):
        prior = approved_maps.source_style(layers[rasters[0]]["path"], "statistics")
        if prior:
            opts = {**prior, **opts}
            reasons.append("沿用相同栅格已审核的分类名称和配色")
    return opts, kind


def _build_report(
    selected, recipe, order, reasons, evidence, exact, job, info, first,
    prediction, chosen_style,
):
    report = dict(
        workflow=selected, recipe=recipe, input_order=order, reasons=reasons,
        evidence=evidence, approved=bool(exact),
    )
    if chosen_style is not None:
        report["style"] = chosen_style
    if prediction is not None:
        report.update(_bounded_diagnostics(prediction))
        prof = info[first[0]].get("profile") or {}
        report["profile_summary"] = {
            k: prof.get(k)
            for k in ("scan", "rows_scanned", "feature_count")
            if k in prof
        }
    if job.get("_preference_sources"):
        report["preferences"] = job["_preference_sources"]
    if not exact and selected == "detail":
        report["panel_extents"] = job.get("panel_extents")
    if selected == "statistics":
        report["statistics"] = job["map_statistics"]
    return report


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
    reasons, info, first, prediction, chosen_style = [], [], [], None, None
    no_override = not any(
        k in params
        for k in ("preset", "panel_extents", "panel_labels", "scale_adaptive")
    )
    exact = (
        approved_maps.lookup([s["path"] for s in layers], kind)
        if approved and not opts and all(set(s) == {"path"} for s in layers)
        and no_override
        else None
    )
    if exact:
        name, selected, order = exact
        recipe, evidence = "@" + name, []
        reasons.append("输入文件内容与已审核模板一致，按模板槽位恢复图层顺序")
        params["layers"] = [layers[i] for i in order]
        job = recipes.expand(params, {**{"name": recipe}, **preferences})
    else:
        want_det = kind == "detail" and not params.get("panel_extents")
        info = [dict(inspect(s, want_det), path=s["path"]) for s in layers]
        if approved:
            opts, kind = _apply_source_priors(layers, info, opts, kind, reasons)
        selected, first = choose(params, info, kind, request, opts, reasons)
        order = first + [i for i in range(len(layers)) if i not in first]
        ev_keys = ("kind", "crs", "geometry", "count", "codes", "limits")
        evidence = [{k: v for k, v in m.items() if k in ev_keys} for m in info]
        params["layers"] = [layers[i] for i in order]
        job, recipe, prediction, chosen_style = _expand_vector_prediction(
            params, opts, preferences, selected, info, first
        )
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
    report = _build_report(
        selected, recipe, order, reasons, evidence, exact, job, info, first,
        prediction, chosen_style,
    )
    return job, report, dry
