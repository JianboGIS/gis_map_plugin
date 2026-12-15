---
name: gis-cartography-layout
description: Design and export publication-grade thematic maps with GISMap presets, recipes, user presets, reusable .qpt templates, multi-panel/paper series, and multi-format export.
---

# GISMap Cartography & Layout

## 1. Prepare and route

- Start polygon/single-band maps with `create_map_layout` using `recipe={"name":"auto","request":"<research question>"}`, ordered layer paths, and `project_path` ending in `.qgz` (use `plan_only=true` inside `recipe` for read-only planning; resolve `MAP_INPUT_REQUIRED` from metadata).
- Inspect unsupported layers via `inspect_layer` (CRS, units, class codes, NoData). Prefer inline styles over separate `style_layer` calls unless saving reusable `.qml` files. Never overwrite raw data; use a new `project_path` for revisions.
- Call `list_cartography_presets`; user presets and `.qpt` templates live in `GISMAP_PRESETS_DIR` or `~/.gismap/presets/`.

## 2. Routine maps and `quality_loop`

- Order layers top-most first (thematic -> optional profile DEM -> boundaries; `role="background"` for a raster beneath thematic layers). Recipes: `auto`, `choropleth`, `zoning`, `terrain`, `surface`, `detail`, `statistics`, `ranked`, `series`, or `"@saved_name"`.
- Manual `preset="auto"` layouts should pass `quality_loop` explicitly:

```json
{"mode":"standard","dpi":600,"compact":true,"reuse":true}
```

- Modes: `standard` (1 clean preview), `fast` (no preview search), `publication` (full comparison; manual single-map default), `curated` (3 local 150 DPI previews + winner export; `quality_loop.paper` default). Disable `reuse` for dynamic expressions/changed fonts; omit `compact` for full diagnostics.

## 3. Multi-panel and paper series

- **Multi-panel plates (2/3/4/6 panels):** pass `panel_layers`, `panel_labels`, `panel_extents`. `journal_series_{2,3,4,6}` share compatible legends and reject mismatched units/breaks. Prefer `atlas_detail_2` (2 focus areas) or `atlas_compare_2x2` (paired sites/scenarios) with data-derived focus boxes and matched scales.
- **Long series (`quality_loop.paper`):** tag `scenario` layers; verify `manifest.json` (`batch.outputs`, `batch.unique`, `batch.figures`) and `consistency.json` (`completeness`, `thematic.groups`).

## 4. Review and deliver

- Check `layout_review` (`collision_count`, `overflow`, `missing_labels`, `score`, `coverage`), `review_required`, warnings, `unmet_preferences`, and `compliance_notice`. Inspect a PNG thumbnail even when `coverage` is clean (graticules, chart primitives, and PAL-thinned labels are outside `coverage`).
- Record explicit user feedback only via [preferences.md](references/preferences.md); link each editable `.qgz` beside exports and call `export_map` only for extra formats or edited projects.

## 5. Reference routing (load only the needed file/section)

- [recipes.md](references/recipes.md) — `auto` / `@name` / explicit recipe schemas, saving recipes, `fidelity` checks.
- [preferences.md](references/preferences.md) — `gismap_mcp.preferences` CLI and `design` bounds.
- [series-design.md](references/series-design.md) — `quality_loop.paper` gallery/SqueezeNet search, `board.modules`, `gismap_mcp.gallery`.
- [layout-guide.md](references/layout-guide.md) — read **only the needed `##` heading**:
  - `## Paper sets and reference images` | `## 1. Prepare the data and style` | `## 2. Choose a built-in preset` (`atlas_detail_2`, `atlas_compare_2x2`) | `## 3. Build the layout` & `## 4. User customization` (`~/.gismap/presets/`, `GISMAP_PRESETS_DIR`, `.qpt`) | `## 5. Geographic labels and display generalization` | `## 6. Combine a map with class areas` (`map_statistics`) | `## 7. Export and review`.
