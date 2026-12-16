---
name: gis-cartography-layout
description: Design and export publication-grade thematic maps with GISMap presets, user-defined layout presets, reusable .qpt templates and multi-format export. Use for general cartography, custom lab/agency layouts, palette selection, Chinese labels, legends, graticules, scale bars and print-ready PNG/TIFF/PDF/SVG output.
---

# GISMap cartography

## Select data

Use create_map_layout with recipe="auto" and preset="auto". Resolve
MAP_INPUT_REQUIRED from the data. Use inspect_layer with profile=sample
when deciding between fields. Totals and rates need different symbols.
For custom styles use style_layer or inline styles. Use matrix_legend=true
with a bivariate polygon renderer and legend_format="zh" for graduated
Chinese labels. See [recipe options](references/recipes.md).

## Choose layout

Check list_cartography_presets. Keep original files and prior edits.
For ~/.gismap/presets/, GISMAP_PRESETS_DIR and .qpt templates,
read [layout guide](references/layout-guide.md). For multi-panel comparisons
use shared limits and preserve units. See [series](references/series-design.md)
for linked views, paper layouts, manifest.json and consistency.json.

## Review

Use quality_loop with compact=true for repeated reviews. max_response_bytes
limits single layouts without host vision. On truncation use quality_path.
Check layout_review, review_required, warnings and previews. Review
the China compliance notice. [Workflow details](references/procedure.md)
cover legends, statistics, print and export.

## Deliver

Use export_map for missing formats. Verify the exported PNG visually,
provide each editable .qgz alongside its figure and identify its layout.
Save user preferences only on request. See [preferences](references/preferences.md).
