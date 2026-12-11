---
name: gis-cartography-layout
description: Design and export publication-grade thematic maps with GISMap presets, user-defined layout presets, reusable .qpt templates and multi-format export. Use for general cartography, custom lab/agency layouts, palette selection, Chinese labels, legends, graticules, scale bars and print-ready PNG/TIFF/PDF/SVG output.
---

# General Thematic Cartography & Layout

## 1. Prepare the data and style

1. `check_qgis_environment()`.
2. `inspect_layer(path=...)` for every layer; note geometry types, CRS, fields
   and bbox. Reproject geographic data before any metric analysis.
3. `list_cartography_presets()` to discover palettes, layouts and `.qpt`
   templates, including user overrides.
4. `style_layer(input_path=..., style={...}, style_path="outputs/styles/x.qml")`
   for each layer. Keep the `.qml` so the style is reusable.
   - Renderers: `single`, `categorized`, `graduated`
     (`jenks`/`equal_interval`/`quantile`/`pretty`/`custom`), `heatmap`,
     `singleband_pseudocolor`, `paletted` (labeled discrete raster classes via
     `classes=[{"value": 0, "color": "...", "label": "..."}]`). Vector
     `single` also accepts `color: "transparent"` and `stroke_width`.
   - Labels: `{"field": "name", "font_size": 8, "halo": true,
     "placement": "around_point"}`. A runtime CJK fallback is applied.
   - CVD-safe palettes: `okabe_ito`, `viridis`, `cividis`, `crameri_batlow`,
     `crameri_vik`, `crameri_roma`, `crameri_lajolla`, `crameri_oslo`,
     `crameri_bamako`; qualitative land cover: `lulc_standard`.

## 2. Choose a built-in preset

| Preset | Page | DPI options | Typical use |
| --- | --- | --- | --- |
| `standard_a4_landscape` / `standard_a4_portrait` | 297x210 / 210x297 mm | 300 | reports, posters, annexes |
| `compare_2x1` / `compare_2x2` | 297x210 mm | 300 | generic multi-map comparison |
| `nature_single` / `nature_1_5col` / `nature_double` | 89 / 120 / 183 mm | 300,600 | Nature portfolio |
| `science_single` / `science_double` | 55 / 120 mm | 300,600 | Science portfolio |
| `ieee_single` / `ieee_double` | 88.9 / 181.9 mm | 300 | IEEE |
| `elsevier_single` / `elsevier_1_5col` / `elsevier_double` | 90 / 140 / 190 mm | 300,500 | RSE, ISPRS JPRS, LUP |
| `agu_single` / `agu_double` | 95 / 190 mm | 300,600 | GRL, JGR, WRR |
| `cn_journal_single` / `cn_journal_double` / `cn_journal_double_portrait` | 80 / 165 / 165x220 mm | 300,600 | Chinese core GIS/RS journals |
| `elsevier_compare_2x1`, `elsevier_compare_2x1_portrait`, `agu_compare_2x2`, `cn_journal_compare_2x1`, `cn_journal_compare_2x1_portrait` | see above | 300/500 or 300/600 | multi-panel plates (use `_portrait` for tall north-south study areas) |

Multi-panel presets already carry `panel_labels` (`a,b`; `a,b,c,d`;
`(a),(b)`). Override at call time with `panel_labels=["A", "B"]` or
`panel_labels="A,B"`.

## 3. Build the layout

`create_map_layout` accepts an ordered layer list (top-most first):
```
create_map_layout(
  layers=[
    {"path": ".../dem.tif", "name": "Elevation", "style": {"renderer": "singleband_pseudocolor", "palette": "crameri_batlow"}},
    {"path": ".../cities.gpkg", "name": "Cities", "style": "outputs/styles/cities.qml"}
  ],
  project_path="outputs/map/map.qgz",
  preset="elsevier_double",
  title="...", subtitle="...", footer="...", legend_title="...",
  panel_labels=["a", "b"]
)
```
It writes a `.qgz` with relative datasources plus a matching `.qpt`, and returns
`layout.maps`, `layout.panel_labels`, `layout.items`, `layout.all_items_within_page`
and `compliance_notice`.

## 4. User customization

**Option A - JSON presets (recommended).** Put files in
`~/.gismap/presets/` or point `GISMAP_PRESETS_DIR` at a directory:
```
~/.gismap/presets/palettes.json
~/.gismap/presets/layout_presets.json
~/.gismap/presets/my_lab.qpt
```
Same-name entries override built-ins; new names append. Minimal layout entry:
```json
{"presets": {"lab_a3": {
  "label": "Lab A3", "category": "custom",
  "page": {"width_mm": 420, "height_mm": 297, "orientation": "landscape"},
  "margins_mm": 12, "dpi": 300,
  "fonts": {"title_pt": 20, "subtitle_pt": 11, "legend_pt": 9,
            "label_pt": 9, "grid_pt": 7, "scale_bar_pt": 8},
  "columns": 1, "rows": 1,
  "legend": {"visible": true, "position": "right", "width_mm": 70},
  "north_arrow": {"visible": true, "size_mm": 12},
  "scale_bar": {"visible": true}, "grid": {"visible": true, "annotations": true},
  "panel_labels": ["a"], "panel_label_pt": 12
}}}
```
The worker environment is captured at process start, so restart the MCP client
(or worker) after changing `GISMAP_PRESETS_DIR`.

**Option B - `.qpt` reuse.** Save a styled QGIS print layout as `.qpt`; pass
`template_path="~/.gismap/presets/my_lab.qpt"` with `create_map_layout`. Map
items are rebound to the supplied layers, and the two tallest labels receive
your `title` and `subtitle`.

## 5. Export and review

`export_map(project_path="outputs/map/map.qgz", formats=["png","pdf","svg"],
dpi=300, output_dir="outputs/map/exports")`. Check `ok`, `layout_ok`,
`raster_checks_ok`, `exports`, and every diagnostic. PDF text stays selectable
and fonts embedded by default (`pdf_vector_text=True`). Then open the PNG and run
the seven-criteria critique from `gis-multimodal-critique`. If a criterion fails,
adjust `title`/`subtitle` heights, legend position/columns, font sizes, palette,
or panel labels, rebuild and re-export.
