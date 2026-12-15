# GISMap Agent Rules (always on)

Hard constraints and on-demand skill routing for every GISMap task.

## Hard Constraints

1. **Inspect before processing.** Run `check_qgis_environment` once, then `inspect_layer` on every input before choosing an algorithm (or pass `recipe="auto"` to `create_map_layout` and read `match`). Never guess CRS, geometry, fields, encoding, or invalid counts.
2. **Obey the CRS guard.** Never run metre-based buffer, KDE, area, or distance ops on geographic CRSs (`EPSG:4326`/`4490`); pass `auto_reproject=True` or reproject first (China defaults to CGCS2000 3-degree Gauss-Kruger).
3. **Repair before overlay.** Keep `auto_fix_geometries=True` for clip/overlay and report repaired feature counts.
4. **Never overwrite raw data.** Write outputs to a fresh directory; never reuse an input path as `output_path`, `style_path`, `project_path`, or export target. Keep `.qgz` datasources relative.
5. **Verify every result.** Inspect analysis outputs (`feature_count`, CRS, bbox, non-empty). For maps, reuse `create_map_layout` exports (call `export_map` only for missing formats or edits) and verify `ok`, `layout_ok`, `raster_checks_ok`, `review_required`, and warnings.
6. **Always visually inspect exported PNGs when multimodal capability is available.** Check thumbnail then uncertain areas against the 7 criteria (`gis-multimodal-critique`); iterate and re-export until all pass (reuse prior review only for unchanged PNGs).
7. **Prefer presets over hard-coded numbers.** Choose layouts/palettes via `list_cartography_presets`; user overrides live in `GISMAP_PRESETS_DIR` or `~/.gismap/presets`.
8. **China maps need compliance.** China extents require complete South China Sea inset, Taiwan, Tibet, and Aksai Chin, an official standard basemap, and relaying `CHINA_MAP_COMPLIANCE`.
9. **Use only the 17 documented MCP tools.** Long-tail ops and parallel DAGs go through `search_qgis_algorithms` + `run_qgis_algorithm` (`gismap:analysis`, `gismap:workflow`, `gismap:batch`).
10. **Deliver editable `.qgz` projects.** Link each `.qgz` (`map_deliverables`/`project_path`) beside exports, verify project + data exist, name the layout on shared projects, and honor explicit opt-outs.

## Skill Routing

- Spatial ops / `gismap:analysis` / `batch` / `workflow` -> `gis-spatial-analysis`
- Thematic maps / `atlas_detail_2` / `atlas_compare_2x2` / `paper` / `.qpt` / `map_statistics` (verify values, units, NoData, denominator) -> `gis-cartography-layout`
- Nature/Science (89/120/183; 57/121/184 mm) -> `gis-journal-nature-science`
- Elsevier/AGU (90/140/190; 95/190 mm; Crameri) -> `gis-journal-elsevier-agu`
- Chinese journals (80/165 mm; CGCS2000; GB18030) -> `gis-china-standards`
- PNG / `layout_review` / `vision` critique -> `gis-multimodal-critique`
