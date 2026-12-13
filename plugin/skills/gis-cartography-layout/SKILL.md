---
name: gis-cartography-layout
description: Design and export publication-grade thematic maps with GISMap presets, user-defined layout presets, reusable .qpt templates and multi-format export. Use for general cartography, custom lab/agency layouts, palette selection, Chinese labels, legends, graticules, scale bars and print-ready PNG/TIFF/PDF/SVG output.
---

# GISMap cartography

## Prepare

For polygon and single-band map requests start with create_map_layout,
recipe={"name":"auto","request":"the research question"}. Supply paths,
project_path and any known field or class definitions. Read match and the
final checks. Use plan_only=true inside recipe to inspect without rendering
when a decision is needed. Resolve MAP_INPUT_REQUIRED from project metadata.
For unsupported layers inspect_layer first. Check CRS, units, class codes
and nodata. Prefer inline styles to separate style_layer calls. Keep original
data unchanged. Use a new project_path for revisions to preserve edited projects.

## Routine maps

Prefer one create_map_layout call with project_path ending in .qgz, title,
layers and recipe. Use recipe={"name":"choropleth","field":"area"} for a
numeric polygon field. Other names are zoning, terrain, detail, statistics
and series. For area rankings with three additive fields prefer ranked
(linked map IDs, horizontal stacks, region shares). Use statistics with
marginals only when the question involves spatial gradients. Put thematic
layers first, then the optional profile DEM, then
boundaries. For a saved recipe use "@name" and ordered paths only.
Call list_cartography_presets(category="recipes") for the short catalog.
See [recipes.md](references/recipes.md) for parameters and saving.

Recipes already include the following quality_loop defaults. For manual
layouts use layers top first, preset="auto" and these options explicitly.

```json
{"mode":"standard","dpi":600,"compact":true,"reuse":true}
```

This exports editable QGZ, QPT, PNG, PDF and review files. Standard stops
after one clean preview when placement needs no changes. Use fast for a
known layout without preview search, publication for full candidate comparison.
Use curated for three local previews up to 150 DPI and a single final PNG/PDF
export of the winner. Compare the HTML cards for visual center, whitespace,
proportions and hierarchy. Fixed ranked layouts skip search. Paper sets default
to curated with shared typography, frame and scale styling. Check consistency.json
and use role background for a raster beneath thematic layers. For AI judgment,
inspect the winning previews or request vision on the host.
All modes reopen the project and check final exports. Explicit visual_feedback
keeps the placement search. Manual single maps default to publication.

Reuse checks exact request, local data, sidecars, presets and generated files
within one running worker. Use only for stable local inputs. Disable for dynamic
expressions, changed fonts or external dependencies. Reuse does not save model
calls made by vision sampling. Omit compact when full diagnostics are needed.

## Multi-panel and batch series (Phase 10)

- Single-page multi-panel plates support 2, 3, 4 and 6 panels. Use
  `panel_layers` for an exact per-panel mapping, `panel_labels` for letters and
  `panel_extents` when panels must keep different focus boxes. The
  `journal_series_{2,3,4,6}` layouts share compatible legends; incompatible
  units, class breaks or variables are refused rather than silently merged.
- For any longer series put role-tagged `scenario` layers in
  `quality_loop.paper`. Pages are deterministic (`[6,4,3]`, `[3,2]`, ...),
  panel letters continue across pages (`(a)` ... `(e)` ... `(aa)`), and
  comparable groups split by metric/region. Declare shared numeric ranges with
  `paper.ranges` when the data does not already carry identical `min_value` /
  `max_value`; never merge different units.
- Expected files are `fig02_series.qgz` for one page or
  `fig02_series_p01.qgz`, `fig02_series_p02.qgz` for multiple pages, with
  PNG/PDF beside each project. Read `manifest.json` (`batch.outputs`,
  `batch.unique`, `batch.figures`) and `consistency.json`
  (`completeness`, `thematic.groups`); a missing page or colour-scale drift sets
  `review_required` but keeps the package for inspection.

## Automated layout review and adaptive planning (Phases 8.5-9.5)

- `preset="auto"` (and `recipe="auto"`) plans page proportions, legend
  placement and title wrapping from the real data aspect and legend density.
  Explicit `design`, `reference_layout`, `visual_feedback`, `template_path`,
  `panel_extents` and `map_statistics.ranked` stay locked.
- Every render returns `layout_review`: page-space `collision_count`,
  `overflow`, `missing_labels`, `score`, per-item `flagged_items` and
  `coverage`. `review_required` becomes true when defects remain. Phase 8.5
  performs at most two layout-only repair rounds and always preserves a
  baseline; `quality_loop.auto_review` reports the rounds and regression guard.
- Treat coverage as evidence, not proof: graticule annotations and decorative
  chart primitives are not in the collision set, and PAL-thinned labels without
  `isUnplaced` records are not counted. Open the PNG for those cases.
- Reference images only migrate supported measured keys into
  `quality_loop.reference_layout`, `design` and `visual_feedback`, with
  confidence thresholds and a `low_confidence` / `ambiguous` fallback; explicit
  user preferences always win. No image is uploaded.

## Review and deliver

Use personal defaults for new recipes. Use recipe.design for a one-off edit,
memory=false to skip defaults. Keep approved templates intact. On explicit
user feedback, record only the named visual choices using the GISMap Python
CLI in [preferences.md](references/preferences.md). Never treat generating,
exporting, an automated review or a generic "continue" as a vote.
For a single map leave the legend side open for automatic placement.
Use design={"legend":"bottom-right","arrow_fraction":0.09} when requested.
Check final positions, scale labels and clearance on the exported figure.

Read review_required, warning counts, lost_labels, design_flags, unmet_preferences and
compliance_notice. Inspect a thumbnail of the selected PNG. Open quality_path
or comparison_path only for issues or a requested comparison. Provide the
editable project with the figure. Use export_map for other formats or to
export an already edited project. Keep relative data paths when packaging.
For a repeat of a reviewed figure check the same-data visual baseline
before accepting a cheaper template. See references/recipes.md.

## Specialized work

Read only the relevant heading of [layout-guide.md](references/layout-guide.md).

- Paper sets and reference images for role-tagged layers and quality_loop.paper.
  Paper jobs manage their own options. Use dpi, optional mode and optional vision.
  For local reference search, a map with statistics and workflow, journal sizing,
  or explicit case feedback, see [series-design.md](references/series-design.md).
- Sections 1–3 for layer styles, journal presets, panel_layers and captions.
- Section 4 for ~/.gismap/presets/, GISMAP_PRESETS_DIR and .qpt templates.
- Section 5 for labels and display-only scale generalization.
- Section 6 for map_statistics with bars, marginals or terrain profiles.
- Section 7 for export details and visual checks.
