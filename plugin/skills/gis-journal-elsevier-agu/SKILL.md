---
name: gis-journal-elsevier-agu
description: Build Elsevier (RSE, ISPRS JPRS, LUP) and AGU (GRL, JGR, WRR) geoscience/remote-sensing figures at 90/140/190 mm and 95/190 mm widths using Crameri Scientific Colour Maps and multi-panel plates.
---

# Elsevier & AGU Geoscience / Remote-Sensing Cartography

## 1. Exact specifications

| Publisher / journals | Preset | Width | DPI | Body type |
| --- | --- | --- | --- | --- |
| Elsevier - RSE, ISPRS JPRS, LUP | `elsevier_single` | 90 mm | 300/500 | 7 pt |
| Elsevier | `elsevier_1_5col` | 140 mm | 300/500 | 7.5 pt |
| Elsevier | `elsevier_double` | 190 mm | 300/500 | 8 pt |
| Elsevier comparison | `elsevier_compare_2x1` | 190 mm | 300/500 | 8 pt, `a, b` |
| AGU - GRL, JGR, WRR | `agu_single` | 95 mm | 300/600 | 7.5 pt |
| AGU | `agu_double` | 190 mm | 300/600 | 8 pt |
| AGU 2x2 plate | `agu_compare_2x2` | 190 mm | 300/600 | 8 pt, `a, b, c, d` |

Deliver vector PDF with embedded fonts + 300/600 DPI PNG for review (use 500 DPI only when raster is requested).

## 2. Crameri Scientific Colour Maps

Use perceptually uniform, CVD-safe Crameri ramps (17-stop hex):
- `crameri_batlow` (universal sequential, rainbow replacement)
- `crameri_roma` (diverging, anomalies & topo-bathymetry)
- `crameri_vik` (diverging blue-white-red)
- `crameri_lajolla` (warm sequential)
- `crameri_oslo` (ocean/elevation blue sequential)
- `crameri_bamako` (vegetation/terrain sequential)
- `lulc_standard` (qualitative land-use/land-cover)

Never mix two non-diverging ramps in one panel; centre diverging ramps on a meaningful zero.

## 3. Workflow & plate rules

1. `check_qgis_environment()` and `inspect_layer` on DEM/imagery and vectors; reproject to metric CRS (`auto_cgcs2000` in China, UTM elsewhere) before area/distance work.
2. Style rasters (`style_layer` `singleband_pseudocolor` + Crameri) and vectors (`graduated` + `crameri_vik` or `categorized` + `lulc_standard`).
3. Build matching-extent/projection plates with `create_map_layout` (`elsevier_compare_2x1` with `["a","b"]`, or `agu_compare_2x2` with `["a","b","c","d"]`). For >6 epochs, use `quality_loop.paper` with `scenario` layers and verify `manifest.json` + `consistency.json`.
4. Clear `layout_review` defects (`collision_count`, `overflow`, `missing_labels`, `coverage`) so `review_required` is false, then `export_map(..., formats=["pdf","png"], dpi=500/600, pdf_vector_text=True)` and run `gis-multimodal-critique`.

## 4. Reference routing (load only when needed)

- Read [plates-and-presets.md](references/plates-and-presets.md) when setting up full JSON call payloads, plate corner-element rules (45% badge cap, epoch labels, topo-bathy zero-centering), or custom `~/.gismap/presets/` / `.qpt` overrides.

## 5. Delivery checklist

- [ ] Width 90/140/190 mm (Elsevier) or 95/190 mm (AGU); 7–8 pt type; lowercase `a, b` for Elsevier.
- [ ] Variable-matched Crameri palette with unit-labelled colour bar; matching extents across comparison panels.
- [ ] Embedded vector PDF + inspected PNG (7-criteria critique passed) + `.qgz` linked.
