---
name: gis-china-standards
description: Produce Chinese core-journal and surveying-standard maps with CGCS2000 3/6-degree Gauss-Kruger zones, 80/165 mm column widths, CJK fonts, GB18030 Shapefile handling, official standard basemaps, and map-review compliance.
---

# Chinese Core Journals & Surveying Standards

## 1. Projection: CGCS2000 Gauss-Kruger

- Geographic datum: CGCS2000 `EPSG:4490`.
- Projected zones: 3-degree `EPSG:4513`–`4533` (zones 25–45, 75E–135E); 6-degree `EPSG:4491`–`4512` (zones 13–23).
- Call `reproject_layer(target_crs="auto_cgcs2000", zone_width=3, easting_convention="zone")`; switch to `zone_width=6` when spanning multiple 3-degree zones (falls back to UTM outside China). Never run metre ops on `EPSG:4326`/`EPSG:4490` without `auto_reproject=True`.

## 2. Column widths, typography & Shapefile encoding

| Preset | Width | DPI | CJK type |
| --- | --- | --- | --- |
| `cn_journal_single` | 80 mm | 300/600 | 6.5–7.5 pt |
| `cn_journal_double` | 165 mm | 300/600 | 7.5–8.5 pt |
| `cn_journal_compare_2x1` | 165 mm | 300/600 | 7.5–8.5 pt, `(a), (b)` |

- Runtime CJK fallback chain: `Microsoft YaHei` -> `SimHei` -> `SimSun` -> `Noto Sans CJK SC` (never hard-code a single font).
- Shapefile without `.cpg`: `inspect_layer` probes DBF bytes and `loader` calls `setProviderEncoding` (QGIS 3.44 ignores `|encoding=GB18030` in URIs). Check sampled strings for replacement chars; prefer GeoPackage for intermediates and write `.cpg` = `GB18030` + <= 10-char field names only when SHP export is requested.

## 3. Official basemap & map-review compliance

- Extents intersecting China **must** use an official Ministry of Natural Resources standard basemap—never trace or invent boundary lines.
- Keep the South China Sea islands inset, Taiwan, Tibet, and Aksai Chin complete, and show 审图号 in the footer when required.
- Always surface `CHINA_MAP_COMPLIANCE` to the user; if no standard basemap is supplied, state the limitation rather than fabricating one.

## 4. Workflow

1. `check_qgis_environment()`, `inspect_layer` on every input, then `reproject_layer(target_crs="auto_cgcs2000", zone_width=3)` before metric ops.
2. `style_layer` (`crameri_batlow`/`crameri_lajolla`/`lulc_standard`, CJK labels with halo), `create_map_layout(..., preset="cn_journal_double", ...)`, and `export_map(formats=["pdf","png","svg"], dpi=300/600)` (selectable vector PDF text).
3. Run `gis-multimodal-critique` on the PNG.
4. For bounded analysis, call `run_qgis_algorithm(algorithm_id="gismap:analysis")` in an empty `output_dir`, then inspect `delivery.quality`, `analysis_report.md`, `analysis_audit.json`, and `delivery.map.compliance_notice` (`CHINA_MAP_COMPLIANCE` + `map_review_required` remain mandatory even when numeric QA passes).

## 5. Reference routing & checklist

- Read [standards-and-compliance.md](references/standards-and-compliance.md) for 3/6-degree zone formulas, target journal list, full `style_layer`/`create_map_layout` snippets, `gismap:analysis` delivery audit rules, and custom `layout_presets.json`/`palettes.json`/`.qpt` footer setup.

Checklist:
- [ ] CGCS2000 Gauss-Kruger CRS; 80/165 mm width; CJK 6.5–8.5 pt without tofu boxes.
- [ ] GB18030 / `.cpg` verified; standard basemap, South China Sea inset, 审图号 & `CHINA_MAP_COMPLIANCE` surfaced; 7-criteria critique passed.
