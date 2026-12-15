---
name: gis-multimodal-critique
description: Export a map to PNG, check layout_review diagnostics, inspect the image with vision against seven visual criteria (balance, hierarchy, labels, legend, harmony, CVD contrast, print legibility), and iterate until all pass.
---

# Multimodal Visual Critique & Iterative Polish

Automated diagnostics catch blank pages and overflow—not ugly maps. Combine `layout_review` with vision inspection.

## 1. Machine review before vision

Every `create_map_layout` and `export_map` response returns `layout_review` (`collision_count`, `overflow`, `missing_labels`, `score`, `flagged_items`, `coverage`). `review_required` stays true while defects remain, even when `ok` and `layout_ok` are true.

1. Expand `flagged_items` by `kind`/`bbox_mm` and apply layout-only repairs (legend side/columns/height, title wrap/size, north-arrow/scale-bar anchor, panel badge, extent padding)—never change data, breaks, or locked settings.
2. Re-render until `collision_count == 0`, `overflow == []`, and `missing_labels == 0`.
3. `coverage` excludes graticule annotations, decorative chart primitives, and PAL-thinned labels without `isUnplaced`—always inspect the PNG for those.

## 2. Export & inspect with vision

- Reuse `create_map_layout`'s PNG or call `export_map(project_path=..., formats=["png","pdf"], dpi=300, output_dir="outputs/review")`; verify `ok`, `layout_ok`, `raster_checks_ok`, and non-blank output first.
- Open the PNG with a vision tool (never infer appearance from JSON). If the client lacks image viewing, report the limitation and ask the user to inspect—never claim an unseen pass.
- Read [vision-workflows.md](references/vision-workflows.md) when using `quality_loop.vision` (`"sampling"` or `"host"`), translating user markups via `quality_loop.patch`/`visual_feedback`, reading `exports[].review`, or looking up tuning recipes.

## 3. The seven criteria

Score each **pass / fail** with a one-line reason:

1. **Map area balance.** Dominant share (~55–75% content height for single map); no empty band or crushed map.
2. **Title / panel hierarchy.** Title > subtitle > panel labels > legend text; panel letters clear without competing with title.
3. **Label legibility & collision.** Readable labels with halo over busy fill; no overlaps with labels, panel badge, legend, or north arrow; no clipped glyphs/tofu boxes.
4. **Legend overflow / cleanliness.** Fits box without cut-off or duplicate/hidden layers; preset point sizes.
5. **Graticule / scalebar / north-arrow harmony.** Complete ticks/labels on intended sides; scale bar clears bottom ticks; unobstructed north arrow; consistent weights.
6. **CVD-safe contrast.** Perceptually uniform continuous ramps (greyscale-readable); categorical colours distinct for deuteranopia/protanopia; no red-green-only encoding.
7. **Print legibility at target column width.** At 100% print width (89/90/95/165/190 mm), body >= 5 pt (>= 6.5 pt CJK), non-hairline strokes, smallest legend symbol identifiable.

## 4. Iterate & report

- Change one parameter per failure, **re-export**, and re-inspect after every change until all seven pass (save winning presets in `~/.gismap/presets/`; verify changes via `list_cartography_presets` / `inspect_layer`).
- Return: a seven-criteria pass/fail table with evidence, iteration count, export paths, a link to each editable `.qgz` by default, and any remaining limitations.
