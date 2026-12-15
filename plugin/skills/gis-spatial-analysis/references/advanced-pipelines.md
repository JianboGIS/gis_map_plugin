# Advanced Pipelines, Custom Parameters & Parallel Execution

## 1. Custom CRS & long-tail parameters

- Override default CGCS2000 zone width with `zone_width=6`, or force an explicit projected CRS such as `target_crs="EPSG:4547"`.
- For custom predicate lists or advanced algorithm arguments, inspect the parameter schema first with `search_qgis_algorithms(algorithm_id="native:joinattributesbylocation", include_parameters=True)` and pass schema-typed values to `run_qgis_algorithm`.
- Store long parameter sets in a JSON file and reuse them across runs rather than hard-coding them in prose.

## 2. Raster suitability / MCDA pipeline

Execute multi-factor suitability workflows via documented MCP tools without leaving projected metric space:

1. Align all rasters to one projected metric grid via `gdal:warpreproject`.
2. Compute metric distance rasters via `gdal:rasterize` followed by `gdal:proximity` (`UNITS=0` metres).
3. Fill sparse KDE NoData cells via `native:fillnodata` (`FILL_VALUE=0`).
4. Standardize factors using `raster_calculator` (`exp(...)`, `ln(...)`, piecewise comparisons) or `native:reclassifybytable`.
5. Aggregate factor/suitability scores by zone via `zonal_statistics`.

## 3. High-speed parallel execution (`gismap:batch` & `gismap:workflow`)

Prefer fused execution over 20–80 sequential MCP calls on multi-step jobs:

- **Batch independent reads/checks:**
  `run_qgis_algorithm(algorithm_id="gismap:batch", parameters={"action": "...", "items": [...]})`
- **Fuse multi-step DAGs:**
  `run_qgis_algorithm(algorithm_id="gismap:workflow", parameters={"steps": [...]})`
  - Link downstream steps using `$step_id.output_path`.
  - Set `persist=false` on intermediate steps to chain layers in RAM.
  - Set `use_cache=true` when iterating downstream weights or map styling without changing upstream inputs.
