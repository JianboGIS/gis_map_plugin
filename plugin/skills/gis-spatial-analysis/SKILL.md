---
name: gis-spatial-analysis
description: Run a safe, reproducible QGIS spatial-analysis pipeline (inspect, CRS guard, repair geometries, process, verify) with the 17 GISMap MCP tools. Use for buffering, clipping, overlays, spatial joins, KDE, zonal statistics, raster algebra, or any multi-step analysis that must not overwrite source data.
---

# GISMap analysis

## 1. Inspect

Run check_qgis_environment once. Use inspect_layer on each input. For field
selection use profile=sample, sample_limit=0. The first 2048 rows may miss
rare values. Confirm with profile=full when needed. Keep IDs for joins.

## 2. CRS guard

For planar metres, require a suitable projection. Use auto_reproject only
when appropriate. For area, verify the area units and projection.

## 3. Auto-fix geometries

Check invalid counts. Use fix_geometries on a copy or enable overlay repair.
Record the counts and any changes.

## 4. Process

Use run_qgis_algorithm with gismap:analysis and execute=false to plan.
Check roles and parameters before execution in a fresh empty output_dir.
For other tasks, search_qgis_algorithms accepts Chinese terms. A recipe
requires several steps. Verify bands, masks and units before raster algebra.
Use exact algorithm_id for the schema. See [workflow and parameters](references/procedure.md).

## 5. Verify

Compare counts, extent, CRS, bounds and NoData. Read quality_verdict,
review_required and analysis_report.md. Link outputs and audit. Do not
claim an unrecorded method. Preserve raw inputs and sidecars.
