# Chinese Standards: Formulas, Tool Calls & Compliance Details

## 1. Zone formulas & target journals

- 3-degree zone formula: `zone = floor((lon + 1.5) / 3) + 1` (`EPSG:4513`–`4533`, zones 25–45, central meridian 75E–135E).
- 6-degree zone formula: `zone = floor(lon / 6) + 1` (`EPSG:4491`–`4512`, zones 13–23, central meridian 75E–135E).
- Target journals: 《地理学报》 (Acta Geographica Sinica), 《遥感学报》 (National Remote Sensing Bulletin), 《测绘学报》 (Acta Geodaetica et Cartographica Sinica).
- Latin numerals may use a paired sans-serif font, visually matched to the CJK x-height.

## 2. Reference tool calls

1. Style Chinese labels (`style_layer`):
   ```json
   {
     "input_path": "inputs/regions.gpkg",
     "style": {
       "renderer": "single",
       "palette": "crameri_batlow",
       "labels": {"field": "name", "font_size": 7, "halo": true}
     }
   }
   ```
2. Build layout (`create_map_layout`):
   ```json
   {
     "layers": ["..."],
     "project_path": "outputs/cn/fig1.qgz",
     "preset": "cn_journal_double",
     "title": "...",
     "subtitle": "data source ...",
     "footer": "map review number ...",
     "panel_labels": ["(a)", "(b)"]
   }
   ```
3. Export (`export_map`):
   `export_map(project_path="outputs/cn/fig1.qgz", formats=["pdf", "png", "svg"], dpi=300, output_dir="outputs/cn/exports")` — keep PDF text selectable (`pdf_vector_text=True`); journals commonly require vector figures.

## 3. Bounded analysis delivery (`gismap:analysis`)

- `gismap:analysis` never edits inputs (SHA-256 hashes recorded in `analysis_audit.json`), rejects geographic target CRSs, and writes exclusively inside `output_dir`.
- `delivery.quality.verdict` reflects real vector/raster QA; `analysis_report.md` records input hashes, methods, per-result statistics, review items, and limitations.
- When `make_map=true` and the extent intersects China, `delivery.map.compliance_notice` preserves `CHINA_MAP_COMPLIANCE` and `map_review_required`. Even when numeric QA reports `pass`, retain the standard basemap, complete national boundary, South China Sea inset, and 审图号 requirement. A `review_required` map flag does not mean the analysis failed.

## 4. Customisation

- Add `~/.gismap/presets/layout_presets.json` entries with exact widths from the target journal's author guide, or set `GISMAP_PRESETS_DIR` for a shared lab pack.
- Add CJK-first palettes or house colours in `palettes.json`.
- For a reusable map-review footer, save a `.qpt` containing the notice and pass `template_path=`; title and subtitle slots rebind automatically.
