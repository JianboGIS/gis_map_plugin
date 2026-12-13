---
name: gis-journal-elsevier-agu
description: Build Elsevier (Remote Sensing of Environment, ISPRS JPRS, Landscape & Urban Planning) and AGU (GRL, JGR, Water Resources Research) geoscience/remote-sensing figures at 90/140/190 mm and 95/190 mm widths, using Crameri Scientific Colour Maps and multi-panel spatiotemporal plates.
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

AGU and Elsevier both accept vector PDF/EPS; deliver PDF with embedded fonts and
a 300/600 DPI PNG for review. Use 500 DPI only when the journal asks for raster.

## 2. Crameri Scientific Colour Maps

Use the perceptually uniform, CVD-safe Crameri ramps (17-stop accurate hex):
- `crameri_batlow` - universal sequential, default rainbow replacement.
- `crameri_roma` - diverging, anomalies and topography-bathymetry.
- `crameri_vik` - diverging blue-white-red.
- `crameri_lajolla` - warm sequential.
- `crameri_oslo` - ocean/elevation blue sequential.
- `crameri_bamako` - vegetation/terrain sequential.
- `lulc_standard` - qualitative land-use/land-cover classes.

Do not combine two non-diverging ramps in one panel; diverging ramps must be
centred on a meaningful zero (anomaly, change, residual).

## 3. Remote-sensing workflow

1. `check_qgis_environment()`; `inspect_layer` on DEM/imagery and vectors.
2. Reproject to a metric CRS before area/distance products:
   `reproject_layer(target_crs="auto_cgcs2000")` in China, or the local UTM.
3. Raster styling:
   `style_layer(input_path="dem.tif", style={"renderer": "singleband_pseudocolor",
   "palette": "crameri_batlow", "stretch": "minmax", "classes": 10}, style_path="...")`.
4. Vector overlay:
   `style_layer` with `graduated` + `crameri_vik` for change/anomaly, or
   `categorized` + `lulc_standard` for land cover.
5. Build a plate:
   ```
   create_map_layout(layers=[dem, cities, change],
     project_path="outputs/rse/fig2.qgz", preset="elsevier_compare_2x1",
     title="...", subtitle="...", legend_title="...",
     panel_labels=["a", "b"])
   ```
   For four epochs use `agu_compare_2x2` and `panel_labels=["a","b","c","d"]`.
6. `export_map(formats=["pdf","png"], dpi=500, pdf_vector_text=True)` for
   Elsevier, `dpi=600` for AGU. Check `layout_ok` and all diagnostics.

## 4. Plate composition

- Make every panel the same geographic extent and projection so the comparison
  is honest; use a shared legend for identical classes.
- Put the panel letter top-left inside the cell; keep the north arrow top-right
  and the scale bar bottom-left. The badge is capped at 45% of the cell width.
- For spatiotemporal plates, label time/epoch in the subtitle or footer, not by
  overprinting the map.
- For topography-bathymetry, use `crameri_roma` with a symmetric range about 0;
  for elevation-only, `crameri_oslo` or `crameri_batlow`.

## 5. Series pages and automated review

- For spatiotemporal plates longer than six epochs, use
  `quality_loop.paper` with role-tagged `scenario` layers. Pages paginate
  deterministically, letters continue across pages, and each comparable group
  keeps one declared range/palette. Check `manifest.json` and
  `consistency.json` before submission.
- Every `create_map_layout` / `export_map` result carries `layout_review`
  (`collision_count`, `overflow`, `missing_labels`, `score`, `coverage`).
  Fix flagged items first; `review_required` must be false (or explicitly
  explained) before the seven-criteria visual pass.

## 6. Customisation

- Override panel letters per call: `panel_labels=["A","B"]` or `"A,B"`.
- Add a journal-specific preset under `~/.gismap/presets/layout_presets.json`
  or a directory named by `GISMAP_PRESETS_DIR`; same-name entries win. Include
  `page`, `margins_mm`, `dpi`, `dpi_options`, `fonts`, `legend`,
  `north_arrow`, `scale_bar`, `grid` and optional `panel_labels`.
- To tweak a ramp, copy the palette entry into
  `~/.gismap/presets/palettes.json` and adjust `colors`; keep at least 9 stops
  for smooth rasters.
- For a reusable house style, save a `.qpt` and pass `template_path=`.

## 7. Delivery checklist

- [ ] Width 90/140/190 mm (Elsevier) or 95/190 mm (AGU).
- [ ] 7/7.5/8 pt body type; panel labels lowercase for Elsevier.
- [ ] Crameri palette appropriate to the variable, colour bar labelled with units.
- [ ] Vector PDF with embedded fonts; PNG at 300/500/600 DPI inspected.
- [ ] 7-criteria visual critique passed.
