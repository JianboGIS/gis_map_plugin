---
name: gis-journal-nature-science
description: Prepare Nature- and Science-portfolio figure maps with exact column widths (Nature 89/120/183 mm, Science 57/121/184 mm), 5-7 pt sans-serif type, lowercase vs uppercase panel labels, editable vector PDF and CVD-safe Scientific Colour Maps.
---

# Nature & Science Portfolio Cartography

## 1. Exact specifications

| Portfolio | Single | 1.5 column | Double | Type | Panel labels |
| --- | --- | --- | --- | --- | --- |
| Nature | 89 mm | 120 mm | 183 mm | 5-7 pt sans-serif | lowercase bold `a, b, c` |
| Science | 57 mm | 121 mm | 184 mm | 5-7 pt sans-serif | uppercase bold `A, B, C` |

Built-in presets today: `nature_single` (89x120), `nature_1_5col` (120x150),
`nature_double` (183x150), `science_single` (55x75) and `science_double`
(120x150). For a Science 57 mm / 121 mm / 184 mm figure, create or override a
user preset with those exact widths (see Customisation). Keep page height
proportional to the figure content, typically 0.8-1.3x the width.

## 2. Typography and colours

- Use a sans-serif family (Arial/Helvetica/Microsoft YaHei for CJK); titles
  7-9 pt, panel labels 7-8 pt bold, axis/legend text 5-7 pt. Never below 5 pt.
- Use CVD-safe ramps: `crameri_batlow`, `crameri_vik`, `crameri_roma`,
  `crameri_lajolla`, `crameri_oslo`, `crameri_bamako`, `viridis`, `cividis`,
  `okabe_ito`. Avoid rainbow/jet for continuous fields.
- Nature uses lowercase panel letters; Science uses uppercase. Set them
  explicitly so a preset default never leaks into the wrong journal.

## 3. Workflow

1. `check_qgis_environment()` and `inspect_layer(path=...)` for all inputs.
2. `list_cartography_presets()` and confirm the chosen preset and palette.
3. `style_layer(input_path=..., style={"renderer": "graduated", "field": "...",
   "mode": "jenks", "classes": 5, "palette": "crameri_batlow",
   "labels": {"field": "...", "font_size": 6, "halo": true}},
   style_path="outputs/styles/nature.qml")`
4. `create_map_layout(layers=[...], project_path="outputs/nature/fig1.qgz",
   preset="nature_double", title="...", subtitle="...",
   panel_labels=["a", "b", "c"])` (or `["A","B","C"]` for Science).
5. `export_map(project_path=..., formats=["pdf","png"], dpi=600,
   output_dir="outputs/nature/exports")`. Keep PDF as the editable vector
   deliverable and 600 DPI PNG for review.
6. Inspect the PDF: fonts must be embedded (`/BaseFont`, `/FontFile`) and text
   objects (`BT`) present; QGIS outlines are not acceptable. Inspect the PNG with
   `gis-multimodal-critique` and iterate.

## 4. Multi-panel rules

- Panel letters sit top-left inside each map cell with a subtle white badge;
  they must not collide with graticule ticks or the north arrow.
- Share one legend when classes are identical; use per-panel legends only when
  the symbology truly differs.
- Keep a single scale bar per panel only if scales differ; otherwise one
  representative bar plus a note is cleaner.
- Align panel extents and class breaks across panels so visual comparison is
  valid.

## 5. Series pages and automated review

- For a study with more than one printable plate (long scenario series), put
  role-tagged `scenario` layers in `quality_loop.paper`. Pages are deterministic
  (2/3/4/6 panels), panel letters continue across pages, and identical classes
  keep one shared range/palette. Read `manifest.json` (`batch.outputs`,
  `batch.figures`) and `consistency.json` before sending the figure set.
- `create_map_layout` and `export_map` return `layout_review` with
  `collision_count`, `overflow`, `missing_labels`, `score` and `coverage`.
  Clear objective defects before the visual critique; `review_required` is the
  delivery gate. Graticule annotations and decorative primitives are outside the
  collision coverage, so still open the PNG.

## 6. Customisation

To add a Science 57/121/184 mm preset, create
`~/.gismap/presets/layout_presets.json`:
```json
{"presets": {"science_57": {
  "label": "Science single (57 mm)", "category": "academic",
  "page": {"width_mm": 57, "height_mm": 80, "orientation": "portrait"},
  "margins_mm": 2.5, "dpi": 600, "dpi_options": [300, 600],
  "fonts": {"title_pt": 7, "subtitle_pt": 6, "legend_pt": 5.5,
            "label_pt": 5.5, "grid_pt": 5, "scale_bar_pt": 5.5},
  "columns": 1, "rows": 1,
  "legend": {"visible": true, "position": "bottom", "width_mm": 52},
  "north_arrow": {"visible": true, "size_mm": 6},
  "scale_bar": {"visible": true}, "grid": {"visible": true, "annotations": true},
  "panel_labels": ["A"], "panel_label_pt": 7
}}}
```
Set `GISMAP_PRESETS_DIR` to the folder or restart the client after writing to
`~/.gismap/presets`. For journal-specific house colours, add a palette entry to
`palettes.json`; do not edit Python.

## 7. Delivery checklist

- [ ] Width exactly 89/120/183 mm (Nature) or 57/121/184 mm (Science).
- [ ] Type >= 5 pt, sans-serif, panel labels bold and correctly cased.
- [ ] CVD-safe continuous palette, no red-green-only encoding.
- [ ] PDF editable/selectable, fonts embedded; 600 DPI PNG inspected.
- [ ] 7-criteria visual critique passed.
