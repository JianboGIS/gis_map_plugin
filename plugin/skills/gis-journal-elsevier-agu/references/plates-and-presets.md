# Elsevier & AGU Plate Composition, Tool Calls & Customisation

## 1. Reference tool calls

1. Raster styling (`style_layer`):
   ```json
   {
     "input_path": "dem.tif",
     "style": {
       "renderer": "singleband_pseudocolor",
       "palette": "crameri_batlow",
       "stretch": "minmax",
       "classes": 10
     },
     "style_path": "outputs/styles/dem.qml"
   }
   ```
2. Multi-panel plate (`create_map_layout`):
   ```json
   {
     "layers": ["dem", "cities", "change"],
     "project_path": "outputs/rse/fig2.qgz",
     "preset": "elsevier_compare_2x1",
     "title": "...",
     "subtitle": "...",
     "legend_title": "...",
     "panel_labels": ["a", "b"]
   }
   ```
   For four epochs use `preset="agu_compare_2x2"` and `panel_labels=["a", "b", "c", "d"]`.
3. Export (`export_map`):
   ```json
   {
     "project_path": "outputs/rse/fig2.qgz",
     "formats": ["pdf", "png"],
     "dpi": 500,
     "pdf_vector_text": true,
     "output_dir": "outputs/rse/exports"
   }
   ```
   Use `dpi=500` for Elsevier raster/high-DPI requests and `dpi=600` for AGU.

## 2. Plate composition rules

- Keep identical geographic extent and projection across comparison panels; share one legend for identical classes.
- Place panel letters top-left inside each cell, north arrow top-right, and scale bar bottom-left; cap badge width at 45% of cell width.
- Label epochs/time in the subtitle or footer rather than overprinting map content.
- Use `crameri_roma` symmetric about `0` for topography-bathymetry; use `crameri_oslo` or `crameri_batlow` for elevation-only.

## 3. Series pagination & custom presets

- For >6 epochs, pass role-tagged `scenario` layers to `quality_loop.paper`: deterministic pagination, continuous panel letters across pages, and locked ranges/palettes per comparable group; inspect `manifest.json` and `consistency.json`.
- Override panel letters per call via `panel_labels=["A", "B"]` or `"A,B"`.
- Add journal presets in `~/.gismap/presets/layout_presets.json` or `GISMAP_PRESETS_DIR` (include `page`, `margins_mm`, `dpi`, `dpi_options`, `fonts`, `legend`, `north_arrow`, `scale_bar`, `grid`, and optional `panel_labels`).
- Adjust colour stops in `~/.gismap/presets/palettes.json` keeping >= 9 stops for smooth rasters, or pass a reusable house `.qpt` via `template_path=`.
