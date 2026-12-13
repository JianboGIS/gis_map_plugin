"""Linked choropleth, ranked stacks and whole-region composition, in print mm."""
import math

INK = "#183548"
GREY = "#506976"
RAMP = ["#f1f1ed", "#dceeea", "#a9dcd5", "#65b7b5", "#27828c", "#124663"]
COLORS = ["#00776e", "#eb9a38", "#9465a9"]


def settings(raw):
    required = {"components", "name_field", "unit"}
    if (
        not isinstance(raw, dict)
        or not required <= raw.keys()
        or set(raw)
        - required
        - {
            "top",
            "breaks",
            "region",
            "metric",
            "entity",
            "map_label",
            "measure",
            "lang",
        }
    ):
        raise ValueError(
            "ranked needs name_field, unit and three components {field: label}"
        )
    lang = raw.get("lang", "zh")
    if lang not in ("zh", "en"):
        raise ValueError("Choose zh or en for ranked.lang")
    defaults = (
        dict(entity="regions", region="All regions", metric="Total", measure="Total")
        if lang == "en"
        else dict(entity="地区", region="全域", metric="合计", measure="合计")
    )
    cfg = {"top": 12, "lang": lang, **defaults, **raw}
    cfg.setdefault("map_label", cfg["metric"])
    components = cfg["components"]
    if not isinstance(components, dict) or len(components) != 3:
        raise ValueError("Supply exactly three additive components")
    strings = [
        cfg[k]
        for k in (
            "unit",
            "name_field",
            "entity",
            "region",
            "metric",
            "map_label",
            "measure",
        )
    ]
    if not all(
        isinstance(s, str) and s.strip()
        for s in [*strings, *components, *components.values()]
    ):
        raise ValueError("Fields and labels must be nonempty")
    if len(set(components.values())) < 3 or cfg["name_field"] in components:
        raise ValueError("Component labels and fields must be distinct")
    if type(cfg["top"]) is not int or not 1 <= cfg["top"] <= 12:
        raise ValueError("top must be 1–12")
    if "breaks" in cfg:
        cuts = cfg["breaks"]
        if (not isinstance(cuts, list) or len(cuts) != 4 or not all(
                type(x) in (int, float) and math.isfinite(x) and x > 0 for x in cuts)
                or sorted(set(cuts)) != cuts):
            raise ValueError("Specify four increasing positive breaks")
    return cfg


def summarize(features, config):
    """One deterministic sort drives the map labels, ranks and totals."""
    cfg = settings(config)
    rows, names = [], set()
    for feature in features:
        key = feature[cfg["name_field"]]
        if not isinstance(key, str) or not key.strip() or key.strip() in names:
            raise ValueError("Supply a unique, nonempty name for every polygon")
        names.add(key.strip())
        values = [feature[field] for field in cfg["components"]]
        if not all(
            type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in values
        ):
            raise ValueError(f"Missing or invalid numeric component for {key}")
        rows.append([key, *values, math.fsum(values)])
    rows.sort(key=lambda r: (-r[-1], r[0]))
    if not rows or not rows[0][-1]:
        raise ValueError("No positive totals")
    totals = [math.fsum(r[i] for r in rows) for i in range(1, 5)]
    peak = rows[0][-1]
    step = 10 ** math.floor(math.log10(peak / 5))
    tick = next(m * step for m in (1, 2, 2.5, 5, 10) if m * step * 5 >= peak * .995)
    cuts = cfg.get("breaks", [tick * i for i in range(1, 5)])
    selected = [r for r in rows[:cfg["top"]] if r[-1] > 0]
    return dict(rows=selected, totals=totals, count=len(rows), cuts=cuts, tick=tick,
                fields=list(cfg["components"]), labels=list(cfg["components"].values()))


def _style(layer, cfg, data, ramp):
    from qgis.core import (
        Qgis,
        QgsExpression,
        QgsCategorizedSymbolRenderer,
        QgsFillSymbol,
        QgsRendererCategory,
        QgsPalLayerSettings,
        QgsTextFormat,
        QgsTextBufferSettings,
        QgsVectorLayerSimpleLabeling,
    )
    from qgis.PyQt.QtGui import QColor
    from .layout import cjk_font

    field = QgsExpression.quotedColumnRef
    total = " + ".join(field(k) for k in data["fields"])
    limits = [0, *data["cuts"]]
    expr = (
        "CASE "
        + " ".join(f"WHEN ({total}) <= {x} THEN {i}" for i, x in enumerate(limits))
        + " ELSE 5 END"
    )
    bins = [
        "0",
        *[f"({a:,}, {b:,}]" for a, b in zip(limits, limits[1:])],
        f"> {limits[-1]:,}",
    ]
    symbols = [
        QgsFillSymbol.createSimple(
            dict(color=c, outline_color="#748e97", outline_width="0.105")
        )
        for c in ramp
    ]
    layer.setRenderer(QgsCategorizedSymbolRenderer(expr, [
        QgsRendererCategory(i, symbol, bins[i]) for i, symbol in enumerate(symbols)]))
    s = QgsPalLayerSettings()
    s.isExpression = True
    s.fieldName = (
        "CASE "
        + " ".join(
            f"WHEN {field(cfg['name_field'])} = {QgsExpression.quotedString(row[0])} "
            f"THEN '{i:02d}'"
            for i, row in enumerate(data["rows"], 1)
        )
        + " END"
    )
    s.geometryGeneratorEnabled = True
    s.geometryGenerator = "pole_of_inaccessibility($geometry, 5)"
    s.geometryGeneratorType = Qgis.GeometryType.Point
    s.placement = Qgis.LabelPlacement.OverPoint
    s.displayAll = True
    fmt = QgsTextFormat()
    fmt.setFont(cjk_font(7.6, bold=True))
    fmt.setSize(7.6)
    fmt.setColor(QColor("#102d41"))
    buf = QgsTextBufferSettings()
    buf.setEnabled(True)
    buf.setSize(.52)
    buf.setColor(QColor("white"))
    fmt.setBuffer(buf)
    s.setFormat(fmt)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(s))
    layer.setLabelsEnabled(True)
    return bins


def build(project, layers, config, layout_name, title, footer, design=None):
    from qgis.core import (
        Qgis,
        QgsFillSymbol,
        QgsLayoutItemLabel,
        QgsLayoutItemMap,
        QgsLayoutItemShape,
        QgsLayoutMeasurement,
        QgsLayoutPoint,
        QgsLayoutSize,
        QgsPrintLayout,
        QgsUnitTypes,
    )
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QColor
    from .layout import cjk_font, _text_format

    cfg = settings(config)
    design = design or {}
    en = cfg["lang"] == "en"
    ramp = design.get("ramp", RAMP)
    colors = design.get("stack_colors", COLORS)
    panel_pt = design.get("panel_pt", 8.8)
    layer = layers[-1]
    if (not 1 <= len(layers) <= 2 or not hasattr(layer, "geometryType")
            or layer.geometryType() != Qgis.GeometryType.Polygon
            or layer.crs().mapUnits() != QgsUnitTypes.DistanceMeters
            or project.crs() != layer.crs()):
        raise ValueError("Use projected polygons in metres with a matching outline CRS")
    if not {cfg["name_field"], *cfg["components"]} <= set(layer.fields().names()):
        raise ValueError("Missing name or component fields")
    data = summarize(layer.getFeatures(), cfg)
    bins = _style(layer, cfg, data, ramp)
    rows, totals, tick = data["rows"], data["totals"], data["tick"]
    unit, metric = cfg["unit"], cfg["metric"]
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    layout.pageCollection().pages()[0].setPageSize(QgsLayoutSize(194, 150))

    def add(item, x, y, w, h, key):
        layout.addLayoutItem(item)
        item.setId(key)
        item.attemptResize(QgsLayoutSize(w, h))
        item.attemptMove(QgsLayoutPoint(x, y))
        return item

    def text(x, y, w, msg, size=7, bold=False, color=INK, align=0, h=5):
        item = QgsLayoutItemLabel(layout)
        item.setText(msg)
        item.setTextFormat(
            _text_format(
                cjk_font(size, bold=bold, family="Arial" if en else None), color
            )
        )
        item.setHAlign([Qt.AlignLeft, Qt.AlignHCenter, Qt.AlignRight][align])
        item.setVAlign(Qt.AlignVCenter)
        return add(item, x, y, w, h, msg)

    def box(x, y, w, h, color, key=""):
        item = QgsLayoutItemShape(layout)
        item.setShapeType(QgsLayoutItemShape.Rectangle)
        item.setSymbol(
            QgsFillSymbol.createSimple(dict(color=color, outline_style="no"))
        )
        return add(item, x, y, w, h, key)

    frame = add(
        QgsLayoutItemMap(layout), 5, 21, 79, 117, "Distribution" if en else "地理分布"
    )
    frame.setLayers(layers)
    frame.setKeepLayerSet(True)
    frame.setCustomProperty("gismap/ranks", len(rows))
    extent = layer.extent()
    extent.scale(1.055)
    frame.zoomToExtent(extent)
    frame.setFrameEnabled(True)
    frame.setFrameStrokeWidth(QgsLayoutMeasurement(.16))
    frame.setFrameStrokeColor(QColor("#8198a0"))
    text(
        5,
        2,
        184,
        title or metric + (" by category" if en else "与类型构成"),
        design.get("title_pt", 11.7),
        True,
        h=8,
    )
    box(5, 11, 184, .26, INK)
    text(5, 13, 80, "(a)  " + cfg["map_label"], panel_pt, True)
    heading = (f"Top {len(rows)} {cfg['entity']} by {metric}" if en
               else f"{metric}前 {len(rows)} 位{cfg['entity']}的类型构成")
    text(90, 13, 100, "(b)  " + heading, panel_pt, True)
    text(8, 24, 6, "N", 8, True, align=1)
    text(8, 29, 6, "▲", 10, True, align=1)
    width = frame.extent().width() / 1000
    power = 10 ** math.floor(math.log10(width * .16))
    scale = min(
        (m * power for m in (1, 2, 2.5, 5, 10)), key=lambda x: abs(x - width * 0.16)
    )
    length = scale * 79 / width
    for j, color in enumerate([INK, "#b2c6ca"]):
        box(9 + j*length/2, 132, length/2, 1.1, color, "Scale" if en else "比例尺")
    for j, label in enumerate(["0", f"{scale/2:g}", f"{scale:g} km"]):
        text(4 + j*length/2, 127, 10, label, 6.3, align=1)
    text(
        62,
        92,
        22,
        f"{cfg['measure']} ({unit})" if en else f"{cfg['measure']}（{unit}）",
        6.9,
        True,
    )
    for i in range(6):
        y = 99 + i*5.5
        box(62, y, 4, 3.1, ramp[5-i], bins[5-i])
        text(67, y-1, 17, bins[5-i], 6.5)
    for i, x in enumerate([90, 118, 154]):
        box(x, 22, 4, 3, colors[i], data["labels"][i])
        text(x+5, 21, 27, data["labels"][i], 7.4)
    for j in range(6):
        x = 112 + j*63/5
        box(x, 30, .12, 66, "#d5dfe2")
        text(x-6, 96, 12, f"{tick*j:,.8g}", 6.3, color=GREY, align=1)
    text(178, 96, 11, unit, 6.4, color=GREY, align=1)
    for i, row in enumerate(rows):
        y = 29.9 + (i+.5)*66/len(rows) - 1.65
        text(90, y-.85, 5, f"{i+1:02}", 6.8, True, "#1a6c78")
        text(95, y-.85, 15.5, row[0], 7.1, align=2)
        x = 112
        for val, color, label in zip(row[1:4], colors, data["labels"]):
            w = val*63/(tick*5)
            if w:
                box(x, y, w, 3.3, color, row[0]+label)
            x += w
        text(x+1, y-.85, 14, f"{row[-1]:,.2f}", 6.45, True)
    box(90, 104, 99, .16, "#b6c9cd")
    caption = cfg["region"] + (" by category" if en else cfg["measure"] + "构成")
    text(90, 107, 51, "(c)  " + caption, panel_pt, True)
    text(
        141,
        107,
        48,
        ("Total" if en else "合计") + f"  {totals[-1]:,.2f} {unit}",
        7.6,
        True,
        align=2,
    )
    x = 90
    for i, (a, color) in enumerate(zip(totals, colors)):
        w = a/totals[-1]*99
        if w:
            box(x, 115, w, 8, color, data["labels"][i]+(" share" if en else "占比"))
        if w >= 13:
            lum = sum(weight * (channel / 255)**2.2 for weight, channel in
                      zip((.2126, .7152, .0722), QColor(color).getRgb()[:3]))
            contrast = (INK if lum > .32 else "#101010" if lum > .18 else "white")
            if colors == COLORS:
                contrast = INK if i == 1 else "white"
            text(x, 115, w, f"{a/totals[-1]:.2%}", 7.6, True, contrast, 1, 8)
        x += w
        xx = 90 + i*34
        box(xx, 127, 2.6, 2.6, color)
        text(xx+4, 125.7, 27, data["labels"][i], 7.2)
        text(xx, 131, 31, f"{a:,.2f} {unit}", 7.5, True)
        if w < 13:
            text(xx, 135.6, 30, f"{a/totals[-1]:.2%}", 6.8)
    box(5, 141, 184, .16, "#96adb6")
    note = (f"Numbers on the map indicate rank among {data['count']} units." if en
            else f"统计覆盖 {data['count']} 个单元。图中编号对应排名。")
    text(5, 142, 185, footer or note, 6.55, color=GREY)
    return layout, dict(
        page=dict(width_mm=194, height_mm=150),
        adjustments=[],
        ranked=data,
        observed=dict(
            title_pt=design.get("title_pt", 11.7),
            panel_pt=panel_pt,
            stack_colors=colors,
            ramp=ramp,
        ),
        maps=[
            dict(
                rect_mm=dict(x_mm=5, y_mm=21, width_mm=79, height_mm=117),
                north_arrow=dict(visible=True),
            )
        ],
    )
