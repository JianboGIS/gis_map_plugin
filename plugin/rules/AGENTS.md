# GISMap Agent Rules (always on)

These rules apply to every GISMap task, regardless of which skill is loaded.

1. **Inspect before processing.** Call `check_qgis_environment` once, then
   `inspect_layer` on every input before choosing an algorithm. Read the CRS,
   geometry type, feature count, field names, encoding and invalid-geometry
   count; never guess them. For cartography alone, recipe="auto" performs
   map input inspection or checks a previously reviewed data binding inside
   create_map_layout. Read match instead of duplicating those inspections.
2. **Obey the CRS guard.** Never run metres-based buffers, KDE, area or distance
   calculations on a geographic CRS (EPSG:4326/4490). Pass
   `auto_reproject=True` (China defaults to CGCS2000 3-degree Gauss-Kruger) or
   reproject explicitly first.
3. **Repair before overlay.** Enable `auto_fix_geometries=True` (default) for
   clip/overlay, and report how many features were repaired.
4. **Never overwrite raw data.** Write all outputs to a fresh directory. Never
   use an input path as `output_path`, `style_path`, `project_path`, or an
   export destination. Keep `.qgz` datasources relative.
5. **Verify every result.** After processing, inspect the output (feature count,
   CRS, bbox, non-empty). Use the export returned by `create_map_layout`
   with quality_loop. Call `export_map` only for missing formats or changes.
   Check `ok`, `layout_ok`, `raster_checks_ok`, `review_required` and warnings
   (compact results use quality_loop.final.warnings). Expand flagged diagnostics.
6. **Always visually inspect exported PNGs when multimodal capability is
   available.** Start with a thumbnail, zoom into uncertain regions and apply
   the seven-criteria critique from
   `gis-multimodal-critique`; iterate parameters and re-export until all seven
   pass. Reuse a prior visual review only for a verified unchanged PNG.
7. **Prefer presets over hard-coded numbers.** Select layouts and palettes by
   name from `list_cartography_presets`. User presets live in
   `GISMAP_PRESETS_DIR` or `~/.gismap/presets`.
8. **China maps need compliance.** If the extent intersects China, keep the
   South China Sea inset, Taiwan, Tibet and Aksai Chin complete, use an official
   standard basemap, and surface the `CHINA_MAP_COMPLIANCE` notice to the user.
9. **Use only the 17 documented MCP tools.** Long-tail QGIS operations and
   multi-step parallel pipelines go through `search_qgis_algorithms` +
   `run_qgis_algorithm` (`gismap:workflow`, `gismap:batch`), not new tools.
10. **Deliver the editable QGIS project by default.** For each final map,
    link its saved `.qgz` alongside the requested exports, including revisions,
    workflows and batches. Use `map_deliverables` or the final `project_path`.
    Check that the project and referenced data exist. Keep shared projects
    in place and identify the layout for each figure. Honor explicit opt-outs.
11. **Choose the layout from the comparison.** Prefer `atlas_detail_2` for
    a region with two known focus areas and `atlas_compare_2x2` for paired
    sites and scenarios. Derive focus boxes from the supplied geography.
    Match the colour scale across comparable panels and check the saved
    overview links against the fitted extents.
12. For requests about mapped class shares or directional area distributions,
    use `map_statistics` on a classified projected raster. Verify the selected
    values, units and NoData handling, and report the area denominator.
