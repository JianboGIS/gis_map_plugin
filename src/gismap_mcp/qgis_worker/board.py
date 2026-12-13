"""Compose native QGIS graphics alongside a live map, in print millimetres."""
from dataclasses import replace

RAIL = 59


def validate(board):
    if not isinstance(board, dict) or set(board) - {"placement", "modules", "steps"}:
        raise ValueError("Invalid analysis board")
    order = board.get("modules")
    if (not isinstance(order, list) or not order or any(k not in ("summary", "bars", "workflow")
            for k in order) or len(set(order)) != len(order)):
        raise ValueError("Use unique modules from summary, bars, workflow")
    if board.get("placement") not in ("right", "bottom"):
        raise ValueError("Choose right or bottom for the analysis board")
    steps = board.get("steps", [])
    if "workflow" in order and (not isinstance(steps, list) or not 2 <= len(steps) <= 5 or
            any(not isinstance(s, str) or not s.strip() or len(s) > 18 or not s.isprintable() for s in steps)):
        raise ValueError("Provide 2–5 workflow steps, each at most 18 characters")
    return board


def reserve(preset, width, stats):
    board = stats.get("board") if isinstance(stats, dict) else None
    if board is not None:
        validate(board)
        if stats.get("charts") != ["board"] or preset.map_count != 1:
            raise ValueError("An analysis board needs charts=['board'] and one map")
        width = width or 180
        if board["placement"] == "right":
            width -= RAIL
        if width < 85:
            raise ValueError("Print width too small for selected board modules")
    elif width and isinstance(stats, dict) and "marginals" in stats.get("charts", []):
        width -= 26
    if not width:
        return preset
    if width < 80 or width/preset.columns < 48:
        raise ValueError("Print width too small for this preset")
    return replace(preset, page=dict(preset.page, width_mm=width))


def draw(layout, preset, rect, summary, config):
    from .layout import _add_label, _size, LayoutError
    from .map_charts import _polygon

    order = config["modules"]
    steps = config.get("steps", [])
    side = config["placement"] == "right"
    step_gap = 12 if side else 9
    row_gap = 15 if side else 11
    heights = {"summary": 32, "workflow": 10+step_gap*len(steps), "bars": 12+row_gap*len(summary["classes"])}
    base = "#193847"
    teal = summary["accent"]
    width, height = preset.width_mm, preset.height_mm
    stack = not side and width < 48*len(order)+10
    if side:
        x, y, span = width+1, rect["y_mm"], RAIL-8
        width += RAIL
        extra = rect["height_mm"]-sum(heights[m] for m in order)
        gap = max(5, min(21, extra/max(1,len(order)-1)))
        height += max(0, gap*(len(order)-1)-extra)
    else:
        x, y = 6, height-4
        gap = 6
        if stack:
            gap = 2
            heights = {"summary":19, "bars":9+6*len(summary["classes"]),
                       "workflow":9+7*((len(steps)+1)//2)}
            span = width-12
            height += sum(heights[m]+gap for m in order)+3
        else:
            span = (width-12-gap*(len(order)-1))/len(order)
            height += max(heights[m] for m in order)+6
    if height > 400:
        raise LayoutError("Too many classes for this board", code="INVALID_PARAMETER")
    layout.pageCollection().pages()[0].setPageSize(_size(width, height))
    sections = []

    def text(value, dx, dy, wide, pt=7.5, bold=False, color=base, align="left", high=5):
        item = _add_label(layout, value, dict(x_mm=x+dx,y_mm=y+dy,width_mm=wide,height_mm=high),
                          pt, align=align, color=color, bold=bold)
        item.setId(f"board-{key}-{dx}-{dy}")

    def rule(name, dx, dy, length, thick, color):
        a,b = x+dx, y+dy
        _polygon(layout, "board-"+key+"-"+name, [(a,b),(a+length,b),(a+length,b+thick),(a,b+thick)], color)

    for index,key in enumerate(order):
        sections.append(dict(module=key, x_mm=x, y_mm=y, width_mm=span, height_mm=heights[key]))
        rule("rule",0,0,span,.25,base)
        heading = {"summary":summary["label"]+"面积", "bars":"种植面积占比" if "稻" in summary["label"]
                   else "分类面积占比", "workflow":"分析流程"}[key]
        text(f"({chr(97+index)})  {heading}",0,2,span,8.5,True)
        if stack:
            if key == "summary":
                text(f'{summary["selected_km2"]:,.2f} km²',0,8,span*.42,12,True,high=7)
                text(f'占有效面积的 {summary["selected_percent"]:.2f}%',span*.42,9,span*.58,align="right")
            if key == "bars":
                for i,c in enumerate(summary["classes"]):
                    dy = 9+6*i
                    text(c["label"],0,dy,21,7)
                    text(f'{c["percent"]:.2f}%',span-14,dy,14,7,align="right")
                    length = (span-37)*c["percent"]/100
                    if length > 0:
                        rule(str(i),21,dy+.8,length,2.2,c["color"])
            if key == "workflow":
                for i,label in enumerate(steps):
                    dx,dy = (i%2)*span/2,9+7*(i//2)
                    text(f"{i+1:02}",dx,dy,5,7,True,teal)
                    text(label,dx+5,dy,span/2-6,7)
            y += heights[key]+gap
            continue
        if key == "summary":
            text(f'{summary["selected_km2"]:,.2f} km²',0,8,span,14,True,base,high=8)
            text(f'占有效栅格面积的 {summary["selected_percent"]:.2f}%',0,17,span,7.5)
            text(f'有效栅格总面积  {summary["area_km2"]:,.2f} km²',0,24,span,7,color="#49636d")
        if key == "bars":
            for i,c in enumerate(summary["classes"]):
                dy = 10+row_gap*i
                text(c["label"],0,dy,span-15)
                if side:
                    area = summary["area_km2"]*c["percent"]/100
                    text(f"{area:,.2f} km²",0,dy+8.1,span,6.8,color="#49636d")
                text(f'{c["percent"]:.2f}%',span-15,dy,15,align="right")
                length = span*c["percent"]/100
                if length > 0:
                    rule(str(i),0,dy+5,length,2.6,c["color"])
                if span-length > .3:
                    rule("rest"+str(i),length,dy+5,span-length,2.6,"#e8eff0")
        if key == "workflow":
            for i,label in enumerate(steps):
                dy = 10+step_gap*i
                text(f"{i+1:02}",0,dy,6,8,True,base)
                text(label,8,dy,span-8)
                if i+1 < len(steps):
                    rule("link"+str(i),1.7,dy+4.5,.35,step_gap-6,teal)
        if side:
            y += heights[key]+gap
        else:
            x += span+gap
    summary["sections"] = sections
    return replace(preset, page=dict(preset.page, width_mm=width, height_mm=height,
                                     orientation="portrait" if height > width else "landscape"))
