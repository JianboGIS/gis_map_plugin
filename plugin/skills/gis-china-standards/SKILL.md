---
name: gis-china-standards
description: Produce Chinese core-journal and surveying-standard maps with CGCS2000 3/6-degree Gauss-Kruger zones, 80/165 mm column widths, CJK fonts, GB18030 Shapefile handling, official standard basemaps and map-review compliance.
---

# Chinese Core Journals & Surveying Standards

## 1. Projection: CGCS2000 Gauss-Kruger

- Geographic datum: CGCS2000 `EPSG:4490`.
- 3-degree zones: `EPSG:4513`-`4533` (zone 25-45), central meridian 75E-135E.
- 6-degree zones: `EPSG:4491`-`4512` (zone 13-23), central meridian 75E-135E.
- Zone formula (3-degree): `zone = floor((lon + 1.5) / 3) + 1`.
- Zone formula (6-degree): `zone = floor(lon / 6) + 1`.
- Use `reproject_layer(target_crs="auto_cgcs2000", zone_width=3,
  easting_convention="zone")`; switch to `zone_width=6` when the study area
  spans more than one 3-degree zone. Outside China the tool falls back to UTM.
- Never compute metre buffers/KDE on `EPSG:4326`/`EPSG:4490`; the CRS guard
  blocks it unless `auto_reproject=True`.

## 2. Column widths and typography

| Preset | Width | DPI | CJK type |
| --- | --- | --- | --- |
| `cn_journal_single` | 80 mm | 300/600 | 6.5-7.5 pt |
| `cn_journal_double` | 165 mm | 300/600 | 7.5-8.5 pt |
| `cn_journal_compare_2x1` | 165 mm | 300/600 | 7.5-8.5 pt, `(a), (b)` |

Target journals: 《地理学报》 (Acta Geographica Sinica), 《遥感学报》 (National Remote Sensing Bulletin), 《测绘学报》 (Acta Geodaetica et Cartographica Sinica).
Use a CJK family resolved at runtime (Microsoft YaHei -> SimHei -> SimSun ->
Noto Sans CJK SC). Never hard-code a family name. Latin numerals may use a
paired sans-serif but must match the CJK x-height visually.

## 3. Shapefile encoding

- Old Shapefiles without `.cpg` are frequently GBK/GB18030. `inspect_layer`
  probes the DBF bytes; `loader` sets provider encoding explicitly because QGIS
  3.44 ignores `|encoding=GB18030` in the URI.
- When exporting Shapefile, write `.cpg` = `GB18030` if the journal/agency
  requires it, and keep field names <= 10 characters. Prefer GeoPackage for all
  intermediates.
- Check sampled attribute values for replacement characters; if present, re-open
  with the correct encoding before styling or labelling.

## 4. Workflow

1. `check_qgis_environment()` and `inspect_layer` on every layer.
2. `reproject_layer(target_crs="auto_cgcs2000", zone_width=3)` before metric
   operations; record the resulting EPSG.
3. `style_layer` with `crameri_batlow`/`crameri_lajolla`/`lulc_standard` and
   Chinese labels: `{"field": "name", "font_size": 7, "halo": true}`.
4. `create_map_layout(..., preset="cn_journal_double", title="...",
   subtitle="data source ...", footer="map review number ...",
   panel_labels=["(a)", "(b)"])`.
5. `export_map(formats=["pdf","png","svg"], dpi=300/600)`. Keep PDF text
   selectable; journals often require vector figures.
6. Run the `gis-multimodal-critique` loop on the PNG.
7. For a bounded analysis (buffer + clip, overlay, spatial join, zonal
   statistics), call `run_qgis_algorithm(algorithm_id="gismap:analysis")` with a
   Chinese `request` and an existing empty `output_dir`, then read
   `delivery.quality`, `analysis_report.md` and `analysis_audit.json`. A
   `make_map=true` delivery reuses this compliance notice; `review_required`
   may be true because of map review, not because the analysis failed.

### Analysis delivery and the compliance flag

`gismap:analysis` never edits inputs (SHA-256 is recorded in
`analysis_audit.json`), rejects a geographic target CRS, and writes only inside
`output_dir`. Its `quality.verdict` covers real vector/raster QA; the Chinese
`analysis_report.md` lists input hashes, methods, per-result statistics, review
items and limitations. When the delivered map extent intersects China, the
`CHINA_MAP_COMPLIANCE` notice and `map_review_required` remain in
`delivery.map.compliance_notice` and the report. Keep the standard basemap,
complete national boundary, South China Sea inset and 审图号 requirement even
when the numeric QA says `pass`.

## 5. Official basemap and map-review compliance

- China-extent maps must use an official standard basemap from the Ministry of
  Natural Resources standard map service. Do not trace or invent boundary lines.
- Keep the South China Sea islands inset, Taiwan, Tibet and Aksai Chin complete.
- Show the 审图号 (map-review number) in the footer when required. The worker returns a
  `CHINA_MAP_COMPLIANCE` notice whenever the extent intersects China; relay its
  requirements to the user.
- Do not publish a map with an unclear or missing boundary source. If the user
  has no standard basemap, state the limitation rather than fabricating one.

## 6. Customisation

- Add `~/.gismap/presets/layout_presets.json` entries with exact widths from the
  target journal's author guide; set `GISMAP_PRESETS_DIR` for a shared lab pack.
- Add a CJK-first palette or house colour in `palettes.json`.
- For a reusable map-review footer, save a `.qpt` with the notice and pass
  `template_path=`; the title/subtitle slots are rebound automatically.

## 7. Checklist

- [ ] CRS is CGCS2000 3-degree (or 6-degree) Gauss-Kruger for metric work.
- [ ] Width 80/165 mm; CJK type 6.5-8.5 pt; no tofu boxes.
- [ ] Shapefile encoding correct (GB18030 where required), field names <= 10.
- [ ] Standard basemap, complete national boundary, South China Sea inset.
- [ ] Map-review footer and compliance notice surfaced.
- [ ] PDF/PNG inspected against the 7 criteria.
