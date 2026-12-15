# Nature & Science Parameter Calls & Custom Presets

## 1. Reference tool calls

1. Style layer (`style_layer`):
   ```json
   {
     "input_path": "inputs/study.gpkg",
     "style": {
       "renderer": "graduated",
       "field": "...",
       "mode": "jenks",
       "classes": 5,
       "palette": "crameri_batlow",
       "labels": {"field": "...", "font_size": 6, "halo": true}
     },
     "style_path": "outputs/styles/nature.qml"
   }
   ```
2. Build layout (`create_map_layout`):
   ```json
   {
     "layers": ["..."],
     "project_path": "outputs/nature/fig1.qgz",
     "preset": "nature_double",
     "title": "...",
     "subtitle": "...",
     "panel_labels": ["a", "b", "c"]
   }
   ```
   Use `["A", "B", "C"]` for Science.
3. Export (`export_map`):
   ```json
   {
     "project_path": "outputs/nature/fig1.qgz",
     "formats": ["pdf", "png"],
     "dpi": 600,
     "output_dir": "outputs/nature/exports"
   }
   ```

## 2. Multi-panel, series & PDF verification

- Panel letters sit top-left inside each map cell with a subtle white badge and must clear graticule ticks and the north arrow.
- Keep one representative scale bar plus a note when all panels share one scale; use per-panel scale bars only when scales differ.
- For long scenario series, tag layers as `scenario` in `quality_loop.paper` (deterministic 2/3/4/6-panel pages, continuous panel letters, shared range/palette across identical classes) and check `manifest.json` (`batch.outputs`, `batch.figures`) and `consistency.json`.
- Inspect the exported PDF structure: `/BaseFont` and `/FontFile` font embedding plus `BT` text objects must be present; QGIS outline-converted text is unacceptable for Nature/Science submission.

## 3. Custom Science 57 / 121 / 184 mm preset

Create `~/.gismap/presets/layout_presets.json` (or point `GISMAP_PRESETS_DIR` at the folder and restart the client/worker):

```json
{
  "presets": {
    "science_57": {
      "label": "Science single (57 mm)",
      "category": "academic",
      "page": {"width_mm": 57, "height_mm": 80, "orientation": "portrait"},
      "margins_mm": 2.5,
      "dpi": 600,
      "dpi_options": [300, 600],
      "fonts": {
        "title_pt": 7,
        "subtitle_pt": 6,
        "legend_pt": 5.5,
        "label_pt": 5.5,
        "grid_pt": 5,
        "scale_bar_pt": 5.5
      },
      "columns": 1,
      "rows": 1,
      "legend": {"visible": true, "position": "bottom", "width_mm": 52},
      "north_arrow": {"visible": true, "size_mm": 6},
      "scale_bar": {"visible": true},
      "grid": {"visible": true, "annotations": true},
      "panel_labels": ["A"],
      "panel_label_pt": 7
    }
  }
}
```

For journal-specific house colours, add entries to `~/.gismap/presets/palettes.json`; never edit Python source code.
