---
name: gis-spatial-analysis
description: Run a safe, reproducible QGIS spatial-analysis pipeline (inspect, CRS guard, repair geometries, process, verify) with the 17 GISMap MCP tools. Use for buffering, clipping, overlays, spatial joins, KDE, zonal statistics, raster algebra, or any multi-step analysis that must not overwrite source data.
---

# GIS Spatial Analysis SOP

Use this skill for every analysis task, even a "simple" buffer. The goal is a
measured, traceable result in a fresh output directory, never an in-place edit of
the user's raw data.

## 1. Inspect (never skip)

1. `check_qgis_environment()` once per session. Confirm QGIS/GDAL/PROJ versions,
   Processing algorithm count and CJK font availability.
2. `inspect_layer(path=...)` for **each** input. Record:
   - `layer_type` (vector/raster), geometry type, feature/band count;
   - `crs.authid`, `crs.is_geographic`, bbox;
   - fields and dtypes, sample rows, encoding problems;
   - `invalid_geometry_count` for vectors.
3. If the layer is a Shapefile without a `.cpg`, treat attributes as suspect:
   inspect sampled names for replacement characters and let
   `inspect_layer`'s encoding probe decide GB18030 vs UTF-8.

## 2. CRS guard (hard stop)

- If the operation takes metres (buffer, KDE, area, distance) and
  `crs.is_geographic` is true, do **not** run it directly.
- Preferred: `reproject_layer(input_path=..., target_crs="auto_cgcs2000",
  zone_width=3, easting_convention="zone")` for China, or a suitable projected
  CRS elsewhere.
- Alternative: pass `auto_reproject=True` to `buffer_layer` / `kernel_density`;
  the worker reprojects to CGCS2000 Gauss-Kruger (China) or UTM first.
- Record the target EPSG in the final report. For China use CGCS2000
  `EPSG:4490` as geographic and 3-degree zones `EPSG:4513`-`4533` (zone 25-45)
  as projected.

## 3. Auto-fix geometries

- For clip/overlay, leave `auto_fix_geometries=True`.
- For a standalone repair call `fix_geometries(input_path=...)`; compare the
  reported before/after invalid counts and keep the repaired GeoPackage as the
  processing input.
- Never write a repaired layer back over the original `.shp`/`.gpkg`.

## 4. Process (one documented tool per step)

| Goal | Tool | Key parameters |
| --- | --- | --- |
| Buffer | `buffer_layer` | `distance_m`, `segments=5`, `dissolve`, `auto_reproject` |
| Clip | `clip_layer` | `mask_path`, `auto_fix_geometries=True` |
| Intersect / union / difference / dissolve | `overlay_layers` | `operation`, `overlay_path`, `auto_fix_geometries` |
| Attribute join by location | `spatial_join` | `predicate` (`intersects`, `contains`, `within`, ...) |
| Kernel density | `kernel_density` | `radius_m`, `pixel_size`, `auto_reproject` |
| Zonal statistics | `zonal_statistics` | `polygon_path`, `raster_path`, `statistics` list |
| Raster algebra | `raster_calculator` | named `layers`, `expression` such as `"dem@1 * 0.1"` |
| Bounded end-to-end analysis | `run_qgis_algorithm(algorithm_id="gismap:analysis")` | Chinese/English `request` or structured `goal`, `inputs`, empty `output_dir`, `execute`, `make_map` |
| Anything else | `search_qgis_algorithms` then `run_qgis_algorithm` | inspect the schema first with `include_parameters=True` / `algorithm_id` |

Rules for processing:
- Give every output an explicit path under `outputs/<task>/` (`.gpkg` for
  vectors, `.tif` for rasters). Never pass the input as `output_path`.
- Prefer GeoPackage over Shapefile for intermediates (field names > 10 chars,
  UTF-8, one file).
- For `run_qgis_algorithm`, inspect parameters first, then pass only real
  values. Put the result path in `output_path`, not inside `parameters`.

## 5. Verify

1. `inspect_layer(path=<each output>)`. Confirm feature/band count > 0, expected
   CRS, expected bbox and expected fields.
2. Compare counts: buffer should not lose features; clip/intersect must report
   the reduced count; dissolve may reduce to one feature per group.
3. Check that output paths differ from every input path.
4. Summarise: inputs, CRS decisions, algorithms, repaired counts, outputs,
   caveats. Never claim success without an inspect result.

## 6. Plan → execute → deliver with `gismap:analysis` (Phase 11)

For a complete bounded analysis, call the synthetic runner once instead of
orchestrating 10-20 tool turns by hand. It still uses the real QGIS algorithms
and the same 17-tool surface.

1. **Plan only.** Pass `execute=false` (or `plan_only=true`), an existing empty
   `output_dir`, and absolute `inputs`. Read `plan.goal_kind`, `plan.crs`,
   `plan.crs_reason`, `plan.steps`, `plan.warnings` and `plan.input_summary`.
   Plan mode creates no files.
2. **Confirm the plan.** The supported goal kinds are `buffer`, `clip`,
   `overlay`, `proximity_clip`, `proximity_overlay`, `spatial_join`,
   `zonal_statistics` and `reproject`. Resolve ambiguous roles explicitly with
   0-based `feature_index` / `mask_index` / `raster_index` / `polygon_index` /
   `target_index` / `join_index`; `UNUSED_INPUTS` means an input would be ignored.
3. **Execute.** Keep `inputs` untouched, reuse the same empty `output_dir`, and
   set `make_map=true` only when a publication map is wanted. Distances are
   always metres; a geographic CRS target is refused.
4. **Read the delivery, not just `ok`.** `delivery.quality.verdict` is
   `pass`, `pass_with_warnings`, `review_required` or `fail` (the summary also
   exposes `quality_verdict`). Check `delivery.quality.counts` and
   `delivery.quality.checks`, then `review_required`. `delivery.summary` has the
   measured findings and limitations; `delivery.quality` keeps the real QA numbers.
5. **Deliver the evidence.** `analysis_report.md` is the Chinese research
   report, `analysis_audit.json` is the machine-readable audit with input/output
   SHA-256, versions and step provenance. `delivery.map` points at the editable
   `.qgz` / `.qpt` / PNG / PDF when requested; a map-review flag is not an
   analysis failure.
6. **Failures.** `DELIVERY_*` keeps the already-written results so you can fix
   delivery and re-run; never silently delete them. Re-running the analysis
   always needs a **new empty** `output_dir`.

```json
{"algorithm_id": "gismap:analysis",
 "parameters": {"request": "对点做1000米缓冲区并裁剪到研究区多边形内",
                "inputs": ["D:/data/points.geojson", "D:/data/study.geojson"],
                "output_dir": "D:/work/analysis_run_001",
                "execute": false}}
```

After execution, inspect the primary result with `inspect_layer`, compare its
feature count/CRS with `plan` and `results[*].metrics`, and confirm the input
hashes in `analysis_audit.json` did not change.

## 7. Customisation

- Change the default zone with `zone_width=6`, or force a CRS with
  `target_crs="EPSG:4547"`.
- For a custom predicate list, call `search_qgis_algorithms(algorithm_id=
  "native:joinattributesbylocation", include_parameters=True)` and pass the
  schema-shaped values to `run_qgis_algorithm`.
- Keep long parameter sets in a JSON file and reuse them across runs; do not
  hard-code them in prose.
- For raster suitability / MCDA pipelines via MCP tools: align rasters to a
  projected metric grid (`gdal:warpreproject`), compute distance rasters with
  `gdal:rasterize` + `gdal:proximity` (`UNITS=0` metres), fill sparse KDE
  NoData with `native:fillnodata` (`FILL_VALUE=0`), standardize factors via
  `raster_calculator` (supports `exp(...)`, `ln(...)`, piecewise comparisons) or
  `native:reclassifybytable`, then summarize with `zonal_statistics`.
- **High-speed parallel execution (strongly recommended for multi-step jobs):**
  Instead of 20–80 sequential MCP turns, batch independent reads with
  `run_qgis_algorithm(algorithm_id="gismap:batch", parameters={"action": ..., "items": [...]})`
  and fuse multi-step DAGs with `run_qgis_algorithm(algorithm_id="gismap:workflow", parameters={"steps": [...]})`,
  linking steps via `$step_id.output_path`, setting `persist=false` on intermediate
  steps to chain in RAM, and `use_cache=true` when iterating downstream weights/maps.

## 8. Output contract

Return a short table: input -> operation -> output path -> CRS -> count. Add a
"warnings" list for repaired geometries, encoding fallbacks, or empty results.
