---
name: gis-multimodal-critique
description: Export a map to PNG, inspect it with vision/image-reading capability, score seven visual criteria (map balance, hierarchy, label legibility/collision, legend cleanliness, graticule/scalebar/north-arrow harmony, CVD-safe contrast, print legibility), then iterate parameters and re-export until all seven pass.
---

# Multimodal Visual Critique & Iterative Polish

Automated export diagnostics catch blank pages and page overflow. They do **not**
catch ugly maps. This skill adds a human-style visual review loop.

## 1. Export a review image

Call `export_map(project_path=..., formats=["png","pdf"], dpi=300,
output_dir="outputs/review")`. Use 300 DPI for review and the journal DPI for
delivery. Confirm `ok`, `layout_ok`, `raster_checks_ok` and that the PNG is not
blank before looking at it. If the project needs rebuilding after a change,
re-run `create_map_layout` with the same layers and preset, then export again.

## 2. Inspect with vision

Open the PNG with an image-reading/vision tool (or ask the user to attach it).
Do not infer appearance from JSON alone. Describe what you actually see:
map coverage, white space, text sizes, overlaps, colours, legend, decorations.

## 3. The seven criteria

Score each **pass / fail** with a one-line reason.

1. **Map area balance.** The map occupies the dominant share of the page; no
   huge empty band, no map crushed by title/legend. Target roughly 55-75% of the
   content height for a single map.
2. **Title / panel hierarchy.** Title > subtitle > panel labels > legend text.
   Panel letters are clearly visible but do not compete with the title.
3. **Label legibility & collision.** Every place label is readable, has a halo
   over busy fill, and does not overlap another label, the panel badge, the
   legend, or the north arrow. No clipped glyphs/tofu boxes.
4. **Legend overflow / cleanliness.** Legend fits its box, no scrollbar/cut-off,
   no duplicate or hidden layers, title and entries at the preset point size.
5. **Graticule / scalebar / north-arrow harmony.** Ticks and degree labels are
   complete on the intended sides, the scale bar sits clear of the bottom ticks,
   the north arrow is unobstructed, and all three use consistent line weights.
6. **CVD-safe contrast.** Continuous ramps are perceptually uniform and readable
   in greyscale; categorical colours remain distinguishable for deuteranopia
   and protanopia. No red-green-only encoding.
7. **Print legibility at target column width.** At 100% print size (89/90/95/
   165/190 mm), body text is >= 5 pt (>= 6.5 pt for CJK), strokes are not
   hairline, and the smallest legend symbol is still identifiable.

## 4. Iterate

For each failure, change one thing and re-export:
- Balance -> adjust title/subtitle height, legend position/size, page height or
  map extent padding.
- Hierarchy -> change `title_pt`, `subtitle_pt`, `panel_label_pt`.
- Label collision -> reduce label count, lower `label_pt`, enable halo, change
  placement, or increase map extent.
- Legend -> switch `position` right/bottom, increase `columns`, shrink
  `legend_pt`, hide unused layers.
- Graticule/decorations -> change `annotation_sides`, `interval_deg`,
  `bottom_clearance_mm`, north-arrow anchor/size.
- Contrast -> switch palette (`crameri_batlow`, `crameri_vik`, `okabe_ito`) or
  class breaks.
- Print legibility -> raise type size or DPI, simplify classes.

Re-export and re-inspect after **every** change. Stop only when all seven pass.
Record the final parameter set so the result is reproducible.

## 5. Report

Return a compact table of the seven criteria with pass/fail and evidence, the
number of iterations, the final export paths, and any remaining limitation
(e.g. "legend uses 2 columns to fit 12 classes at 190 mm").

## 6. Customisation

- If the client cannot view images, say so and fall back to diagnostics plus a
  request for the user to inspect; never claim a visual pass you did not see.
- Save winning parameter combinations as user presets under
  `~/.gismap/presets/` so the loop converges faster next time.
- Start from `list_cartography_presets` to confirm which preset and palette
  names are available, and use `inspect_layer` when a data change may have
  altered the class breaks.
