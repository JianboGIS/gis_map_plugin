---
name: gis-spatial-analysis
description: Run a safe, reproducible QGIS spatial-analysis pipeline (inspect, CRS guard, repair geometries, process, verify) with the 17 GISMap MCP tools, including bounded gismap:analysis and parallel gismap:workflow/batch pipelines.
---

# GIS Spatial Analysis SOP

Use this skill for every analysis task, even a "simple" buffer. Keep raw data immutable and write measured, traceable outputs to a fresh output directory.

## 1. Inspect

1. Call `check_qgis_environment()` once per session (QGIS/GDAL/PROJ versions, algorithm count, CJK fonts).
2. Call `inspect_layer(path=...)` on **every** input and record `layer_type`, geometry type, feature/band count, `crs.authid`, `crs.is_geographic`, bbox, fields/dtypes, sample rows, encoding issues, and `invalid_geometry_count`.
3. For Shapefiles without `.cpg`, inspect sampled names for replacement characters and rely on `inspect_layer`'s GB18030 vs UTF-8 probe.

## 2. CRS guard

- Never run metre-based operations (buffer, KDE, area, distance) directly when `crs.is_geographic` is true.
- Reproject first via `reproject_layer(input_path=..., target_crs="auto_cgcs2000", zone_width=3, easting_convention="zone")` (China) or UTM elsewhere, or pass `auto_reproject=True` to `buffer_layer` / `kernel_density`.
- Record the target EPSG (`EPSG:4490` geographic; China 3-degree Gauss-Kruger `EPSG:4513`–`4533`, zones 25–45).

## 3. Auto-fix geometries

- Leave `auto_fix_geometries=True` on clip/overlay calls.
- For standalone repairs, call `fix_geometries(input_path=...)`, compare before/after invalid counts, and use the repaired GeoPackage as input—never overwrite the original `.shp`/`.gpkg`.

## 4. Process

| Goal | Tool | Key parameters |
| --- | --- | --- |
| Buffer | `buffer_layer` | `distance_m`, `segments=5`, `dissolve`, `auto_reproject` |
| Clip | `clip_layer` | `mask_path`, `auto_fix_geometries=True` |
| Intersect / union / difference / dissolve | `overlay_layers` | `operation`, `overlay_path`, `auto_fix_geometries` |
| Attribute join by location | `spatial_join` | `predicate` (`intersects`, `contains`, `within`, ...) |
| Kernel density | `kernel_density` | `radius_m`, `pixel_size`, `auto_reproject` |
| Zonal statistics | `zonal_statistics` | `polygon_path`, `raster_path`, `statistics` list |
| Raster algebra | `raster_calculator` | named `layers`, `expression` (e.g. `"dem@1 * 0.1"`) |
| Bounded end-to-end analysis | `run_qgis_algorithm(algorithm_id="gismap:analysis")` | `request` or `goal`, `inputs`, empty `output_dir`, `execute`, `make_map` |
| Parallel batch / DAG | `run_qgis_algorithm(algorithm_id="gismap:batch" / "gismap:workflow")` | `items` / `steps` (`$step_id.output_path`, `persist`, `use_cache`) |
| Long-tail QGIS algorithm | `search_qgis_algorithms` -> `run_qgis_algorithm` | inspect schema (`include_parameters=True`) first |

Rules:
- Use explicit paths under `outputs/<task>/` (`.gpkg` for vectors, `.tif` for rasters); never pass an input path as `output_path`.
- Prefer GeoPackage over Shapefile for intermediates (UTF-8, >10-char field names, single file).
- For `run_qgis_algorithm`, put the main output in `output_path`, not inside `parameters`.

## 5. Verify

1. Call `inspect_layer(path=<each output>)` to confirm feature/band count > 0, expected CRS, bbox, and fields.
2. Check count semantics (buffer preserves features; clip/intersect reduces; dissolve groups) and confirm outputs differ from all inputs.
3. For `gismap:analysis`, plan with `execute=false` in an empty `output_dir`, then execute and verify `quality_verdict`, `review_required`, `analysis_report.md`, and `analysis_audit.json` input SHA-256 hashes.

## 6. Reference routing (load only when needed)

- Read [analysis-runner.md](references/analysis-runner.md) when running `gismap:analysis` (role indices, `execute=false` plan JSON, `delivery.quality` fields, `DELIVERY_*` error recovery).
- Read [advanced-pipelines.md](references/advanced-pipelines.md) when running `gismap:batch`, `gismap:workflow` DAGs, raster suitability/MCDA chains, custom predicates, or custom CRS zones (`zone_width=6`).

## 7. Output contract

Return a compact table (`input -> operation -> output path -> CRS -> count`) plus a `warnings` list for repaired geometries, encoding fallbacks, or empty results.
