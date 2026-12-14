# Phase 8.5 Automated Layout Review & Bounded Correction

Phase 8.5 wires the pure-Python page-space layout assessor (`gismap_mcp.review85.assess_layout`) directly into GISMap's headless QGIS export review (`cartography_review` / `export_map`) and bounded `quality_loop` correction pipeline. No new MCP tools are added (the tool surface stays at 17).

## 1. Contract & Geometry Semantics

`src/gismap_mcp/review85.py::assess_layout(items, page_mm, *, missing_labels=0)` evaluates page-space boxes in millimetres (origin at top-left, `+x` right, `+y` down):

- **Input `items`**: list of dicts with unique `id: str`, `kind: str` (`text`, `label`, `title`, `legend`, `map`, `scale`, `north`, `inset`, `other`), `bbox_mm: [x, y, width, height]`, and optional `parent_id: str`.
- **Input `page_mm`**: `[width_mm, height_mm]`.
- **Output (JSON-safe)**: `score` (`0..100`, higher is better), `collisions` (list of `[id, id]`, capped at `MAX_COLLISIONS = 200`), `collision_count` (true total overlapping pair count), `overflow` (list of out-of-page item IDs), and `missing_labels` (`int`).
- **0.05 mm tolerance (`TOUCH_TOLERANCE_MM = 0.05`)**: rectangles that merely touch or overlap by `<= 0.05 mm` on either axis—and edges within `0.05 mm` of the page boundary—are not flagged. This absorbs sub-pixel print rounding and hairline frame alignment.
- **Backdrop & family rules**: `kind="map"` is treated as a backdrop (foreground items placed on a map frame do not collide with the map, while map overflow is still checked). Ancestor/descendant overlaps linked via `parent_id` are ignored; sibling items sharing the same parent still collide.
- **Comparison rule**: all defect checks, penalties, and regression guards compare **`collision_count`** (never `len(collisions)`), because `collisions` is capped at 200 pairs. `layout_review.collisions_truncated` flags when `collision_count > len(collisions)`.

## 2. QGIS Element & Label Collection Coverage

`cartography_review._collect_review85_inputs()` collects real page-space geometry from the live `QgsPrintLayout` and `QgsLayoutExporter` on every export:

| QGIS Source | `review85` `kind` | Bounds Source | `parent_id` |
| --- | --- | --- | --- |
| `QgsLayoutItemMap` (main frame) | `map` | `mapRectToScene(rect())` | — |
| `QgsLayoutItemMap` (`Locator` / `gismap/role="inset"`) | `inset` | `mapRectToScene(rect())` | Containing `map` ID (when inside) |
| `QgsLayoutItemLegend` | `legend` | `mapRectToScene(rect())`, expanded to `QgsLegendRenderer.minimumSize()` if content overflows by `> 0.5 mm` | — |
| `QgsLayoutItemScaleBar` | `scale` | `mapRectToScene(rect())` | — |
| `QgsLayoutItemPicture` (north arrow) | `north` | `mapRectToScene(rect())` | — |
| `QgsLayoutItemPicture` (other image) | `other` | `mapRectToScene(rect())` | — |
| `QgsLayoutItemLabel` (title) | `title` | Actual rendered text box (`_text_box_for_review`), expanded when `sizeForText()` overflows by `> 0.4 mm` | — |
| `QgsLayoutItemLabel` (subtitle, footer, panel label, chart text) | `text` | Actual rendered text box (`_text_box_for_review`), expanded on `> 0.4 mm` overflow | — |
| `QgsLayoutExporter.labelingResults()` placed labels | `label` | `cornerPoints` projected via `frame.mapToScene(frame.mapToItemCoords(...))`; multi-glyph curved labels merged per `(layerID, groupedLabelId)` | Owning `map` / `inset` ID |
| `QgsLayoutExporter.labelingResults()` unplaced labels + `gismap/ranks` gaps | `missing_labels` | Count of distinct `isUnplaced` label groups plus missing ranked labels | — |

GISMap tags created layout items with `gismap/role` custom properties (`map`, `inset`, `legend`, `scale`, `north`, `title`, `subtitle`, `footer`, `panel_label`). Custom `.qpt` templates or older `.qgz` projects without `gismap/role` fall back to QGIS item classes and `id()` / `picturePath()` heuristics.

### Coverage Metadata & Known Gaps

Each `layout_review.coverage` object reports exact collection scope for that export:

- `layout_items` (`bool`), `text_bounds` (`bool`), `map_labels` (`bool`), `labeled_map_count`, `placed_labels`, `unplaced_labels`, `rank_missing_labels`, `grid_annotations`, and `excluded_primitives`.
- **Map graticule annotations (`grid_annotations: false`)**: QGIS paints coordinate grid ticks and degree/metre labels internally inside `QgsLayoutItemMapGrid`; PyQGIS does not expose per-tick annotation bounding boxes as layout items or in `QgsLabelingResults`.
- **Decorative / chart vector primitives (`excluded_primitives`)**: `QgsLayoutItemShape`, `QgsLayoutItemPolygon`, and `QgsLayoutItemPolyline` (used for chart tracks/bars, donut wedges, panel badge backdrops, and diagonal leader lines) are excluded from AABB collision checks because their bounding boxes intentionally overlap by design. Their page containment remains verified by `export_map.layout_items` and `layout_problems`.
- **Unplaced label visibility**: `missing_labels` counts labels explicitly marked `isUnplaced` by QGIS PAL plus missing `gismap/ranks` entries. For arbitrary dense vector layers where PAL intentionally thins labels without emitting `isUnplaced` records, GISMap does not guess expected label counts per feature.

## 3. Exposed Diagnostics

- **`export_map`**:
  - `exports[i].review.layout_review`: full `assess_layout` output plus `available`, `tolerance_mm` (`0.05`), `collisions_truncated`, `page_mm`, `item_count`, `item_kinds`, `flagged_items` (compact `{kind, bbox_mm, role?, text?}` only for colliding/overflowing IDs), and `coverage`.
  - Top-level `layout_review`: primary export's `layout_review` (preferring PNG).
  - `review_required` becomes `true` when `layout_review` reports `collision_count > 0`, non-empty `overflow`, or `missing_labels > 0`. `ok` and `layout_ok` keep their existing semantics for backward compatibility.
- **`create_map_layout(quality_loop=...)`**:
  - `quality_loop.candidates[i].layout_review` and `quality_loop.final.layout_review` (persisted in `.quality.json` and summarized on `.quality.html`).
  - `quality_loop.auto_review`: `{enabled, max_rounds, attempted_rounds, locked_options, baseline_score, final_score, improved, regression_rejected}`.
- **Compact mode (`quality_loop.compact=True`)**: `render_budget._brief()` includes compact `layout_review` (`available`, `score`, `collision_count`, `collisions`, `overflow`, `missing_labels`) and `auto_review` when present.
- **Vision review (`vision.diagnostics()`)**: surfaces `layout_review` alongside `warnings`, `layout_problems`, `design_flags`, `lost_labels`, and `unmet_preferences`.

## 4. Bounded Automatic Correction

Inside `quality_loop._render()`:

1. **Trigger & Bound**: runs automatically in `standard`, `curated`, `publication`, and `fast`+`visual_feedback` modes only when `review85` reports defects (`collision_count > 0`, non-empty `overflow`, or `missing_labels > 0`). Capped at **`MAX_REVIEW85_REPAIRS = 2`** rounds (`review85_fix_1`, `review85_fix_2`), deduplicated by `candidate_signature`, and stops early as soon as defects clear.
2. **Overlap-Avoiding, Layout-Only Edits**: adjusts only unlocked layout geometry and typography—such as moving an unlocked legend outside the map frame (`external_only=True`), updating unlocked legend columns/height/font size, relocating or scaling an unlocked north arrow or scale bar, or wrapping/resizing an unlocked title. Layer paths, data files, styles, classification breaks, fields, statistics, and extents are never modified.
3. **Locked Options Respected**: options pinned by `quality_loop.design`, `quality_loop.visual_feedback`, `quality_loop.reference_layout` (`legend_mm`, `gap_mm`, `grid`), or `map_statistics.ranked` are enforced at proposal (`propose_review85_repair`), geometry adjustment (`adjust`), and responsive typography (`configure_preset`). When all applicable controls are locked, correction skips cleanly with reason `all_applicable_controls_locked`.
4. **Original Preservation & Regression Guards**: the original `baseline` candidate (`.qgz` and `.png`) is always preserved in the candidates folder before any correction runs. A correction candidate is rejected (`rejected_because = "regression_guard"`) if it fails export checks, loses placed labels (`labels < baseline.labels`), increases `layout_problems`, increases `collision_count`, increases `len(overflow)`, increases `missing_labels`, lowers `review85` score, or introduces warnings on a warning-free baseline. The same regression guard is re-checked after final high-DPI export, falling back to `baseline` if final export regresses.
5. **Default Compatibility**: clean layouts trigger `0` extra correction renders (preserving `standard` early-exit and direct `curated` single-build paths). `mode="fast"` without `visual_feedback` remains single-pass (`preview_count == 0`) while still exposing `layout_review` diagnostics.
