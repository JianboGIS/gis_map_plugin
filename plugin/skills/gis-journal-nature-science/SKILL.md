---
name: gis-journal-nature-science
description: Prepare Nature- and Science-portfolio figure maps with exact column widths (Nature 89/120/183 mm, Science 57/121/184 mm), 5-7 pt sans-serif type, lowercase vs uppercase panel labels, editable vector PDF, and CVD-safe palettes.
---

# Nature & Science Portfolio Cartography

## 1. Exact specifications

| Portfolio | Single | 1.5 column | Double | Type | Panel labels |
| --- | --- | --- | --- | --- | --- |
| Nature | 89 mm | 120 mm | 183 mm | 5-7 pt sans-serif | lowercase bold `a, b, c` |
| Science | 57 mm | 121 mm | 184 mm | 5-7 pt sans-serif | uppercase bold `A, B, C` |

Built-in presets: `nature_single` (89x120), `nature_1_5col` (120x150), `nature_double` (183x150), `science_single` (55x75), `science_double` (120x150). For exact 57/121/184 mm Science widths, override via a user preset (see reference). Keep height ~0.8–1.3x width.

## 2. Typography, colour & panel rules

- Sans-serif family (Arial/Helvetica/Microsoft YaHei for CJK): titles 7–9 pt, panel labels 7–8 pt bold, axis/legend 5–7 pt (never < 5 pt).
- CVD-safe palettes only (`crameri_batlow`, `crameri_vik`, `crameri_roma`, `crameri_lajolla`, `crameri_oslo`, `crameri_bamako`, `viridis`, `cividis`, `okabe_ito`); never rainbow/jet.
- Always pass `panel_labels` explicitly (`["a","b"]` for Nature; `["A","B"]` for Science) so preset defaults never leak. Share one legend when classes match; align panel extents and breaks.

## 3. Workflow & automated review

1. `check_qgis_environment()`, `inspect_layer(path=...)`, and `list_cartography_presets()`.
2. Apply CVD-safe symbology via `style_layer` (or inline styles in `create_map_layout`).
3. Build layout with `create_map_layout(..., preset=..., panel_labels=...)`. For >1 printable plate, use `quality_loop.paper` with `scenario` layers and verify `manifest.json` + `consistency.json`.
4. Clear `layout_review` defects (`collision_count`, `overflow`, `missing_labels`) so `review_required` is false before visual review; still inspect the PNG because graticule annotations and decorative primitives fall outside `coverage`.
5. `export_map(..., formats=["pdf","png"], dpi=600)`: deliver editable vector PDF (embedded fonts, selectable text) + 600 DPI PNG inspected via `gis-multimodal-critique`.

## 4. Reference routing (load only when needed)

- Read [specs-and-presets.md](references/specs-and-presets.md) when copying exact `style_layer`/`create_map_layout`/`export_map` JSON calls, checking PDF `/BaseFont`/`/FontFile`/`BT` embedding, or creating `~/.gismap/presets/layout_presets.json` (`science_57`, 121/184 mm).

## 5. Delivery checklist

- [ ] Width 89/120/183 mm (Nature) or 57/121/184 mm (Science); sans-serif >= 5 pt.
- [ ] Lowercase (Nature) vs uppercase (Science) bold panel labels; CVD-safe palette.
- [ ] `layout_review` clean; vector PDF embedded/selectable; 600 DPI PNG passed 7-criteria critique; `.qgz` linked.
