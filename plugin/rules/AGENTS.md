# GISMap workflow

- Inspect before processing. Check the environment, layer types, CRS, units,
  fields and geometry. The auto recipe may inspect map inputs internally.
- Enforce the CRS guard. Use a projected CRS for metre operations or request
  auto_reproject. Report geometry repairs and check output extents and counts.
- Never overwrite raw data or prior edits. Choose fresh paths. Keep .qgz
  references relative. Remain offline unless host review is explicitly requested.
- Use the 17 documented MCP tools. Route analyses and raster algebra to
  gis-spatial-analysis. Use search_qgis_algorithms before run_qgis_algorithm.
  A suggested workflow is not an installed algorithm.
- For symbols, templates, statistics and multi-panel layouts use gis-cartography-layout.
  Load GISMAP_PRESETS_DIR overrides. Check units, NoData and shared breaks.
  Route journal widths to gis-journal-nature-science or gis-journal-elsevier-agu.
- Preserve CHINA_MAP_COMPLIANCE and human review. Use gis-china-standards for
  Chinese boundaries and official basemap requirements.
- Visually inspect exported PNGs when possible using gis-multimodal-critique.
  Check clipping, fonts, labels, warnings and review_required. If details are
  truncated read the audit before publishing. Never repeat an uncertain write.
- Link each figure and its editable .qgz from map_deliverables unless declined.
  Include layout names for shared projects and disclose unresolved issues.
