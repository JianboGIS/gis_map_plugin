"""Shared print conventions and evidence from rendered QGIS items."""
from dataclasses import replace


def harmonize(preset):
    pen = preset.map.get("reference_pen_mm", .22)
    return replace(preset,
        fonts=dict(preset.fonts, title_pt=11.5, legend_pt=8, grid_pt=6.5, scale_bar_pt=6.5, footer_pt=7),
        panel_label_pt=8.5, panel_label_style=dict(preset.panel_label_style, position="below"),
        map=dict(preset.map, reference_pen_mm=pen),
        grid=dict(preset.grid, frame_pen_mm=pen),
        north_arrow=dict(preset.north_arrow, fraction=.09),
        scale_bar=dict(preset.scale_bar, style="Single Box", segments=2, height_mm=1.8,
                       line_color="#253f4b", fill_color="#253f4b", alternate_fill_color="#ffffff"),
        legend=dict(preset.legend, symbol_width_mm=4, symbol_height_mm=2.6))


def observe(layout, preset, report):
    from qgis.core import QgsLayoutItemScaleBar, QgsLayoutItemMap, QgsPalettedRasterRenderer
    from qgis.core import QgsSingleBandPseudoColorRenderer
    scales, frames, palettes = set(), set(), {}
    ramps = {}
    distances = []
    for item in layout.items():
        if not item.isVisible():
            continue
        if isinstance(item, QgsLayoutItemScaleBar):
            distances.append(dict(unit=item.unitLabel(), segments=item.numberOfSegments(),
                                  step=item.unitsPerSegment()))
            scales.add((item.style(), round(item.height(), 2), item.textFormat().size()))
        if isinstance(item, QgsLayoutItemMap):
            if item.frameEnabled():
                frames.add(round(item.frameStrokeWidth().length(), 3))
            for layer in item.layers():
                renderer = layer.renderer()
                if isinstance(renderer, QgsPalettedRasterRenderer):
                    palettes[layer.name()] = [[c.value, c.label, c.color.name()] for c in renderer.classes()]
                elif isinstance(renderer, QgsSingleBandPseudoColorRenderer):
                    entries = renderer.shader().rasterShaderFunction().colorRampItemList()
                    # Measure visible stops separately from nominal swatches.
                    if len(entries) >= 2:
                        indices = sorted({round(i*(len(entries)-1)/8) for i in range(9)})
                        ramps[layer.name()] = [[entries[i].value, entries[i].color.name()] for i in indices]
    legends = [m.get("legend", {}) for m in report["maps"]] + [report["legend"] or {}]
    return dict(grid_pt=preset.font("grid_pt", 6.5), scale_distances=distances, family=report.get("font_family"), title_pt=report["typography"]["title_pt"],
                legend_pt=sorted({l["legend_pt"] for l in legends if l.get("legend_pt")}),
                frame_mm=sorted(frames), scale_styles=[list(s) for s in sorted(scales)],
                panels=[p["text"] for p in report["panel_labels"] if p.get("visible")],
                panel_pt=preset.panel_label_pt, palettes=palettes, ramps=ramps)
