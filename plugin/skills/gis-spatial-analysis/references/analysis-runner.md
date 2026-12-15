# Bounded End-to-End Analysis (`gismap:analysis`)

Use `run_qgis_algorithm(algorithm_id="gismap:analysis")` for a complete bounded workflow (real QGIS algorithms, same 17-tool surface) instead of orchestrating 10–20 sequential turns.

## 1. Plan first (`execute=false`)

Pass `execute=false` (or `plan_only=true`), an existing empty `output_dir`, and absolute `inputs`:

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": ["D:/data/points.geojson", "D:/data/study.geojson"],
    "output_dir": "D:/work/analysis_run_001",
    "execute": false
  }
}
```

- Plan mode creates zero files.
- Inspect `plan.goal_kind`, `plan.crs`, `plan.crs_reason`, `plan.steps`, `plan.warnings`, and `plan.input_summary`.
- Supported `goal_kind` values: `buffer`, `clip`, `overlay`, `proximity_clip`, `proximity_overlay`, `spatial_join`, `zonal_statistics`, `reproject`.
- Resolve ambiguous input roles explicitly with 0-based `feature_index`, `mask_index`, `raster_index`, `polygon_index`, `target_index`, or `join_index`. Watch for `UNUSED_INPUTS` warnings indicating an ignored input.

## 2. Execute and inspect delivery

- Keep `inputs` untouched, reuse the same empty `output_dir`, and set `make_map=true` only if a publication map is requested. Distances are always metres; geographic target CRSs are refused.
- Do not stop at `ok`: read `delivery.quality.verdict` (`pass`, `pass_with_warnings`, `review_required`, or `fail`; surfaced as `quality_verdict`), `delivery.quality.counts`, `delivery.quality.checks`, `review_required`, and `delivery.summary` (measured findings and limitations).
- Delivered artifacts:
  - `analysis_report.md`: Chinese research report.
  - `analysis_audit.json`: machine-readable provenance with input/output SHA-256 hashes, software versions, and step metadata.
  - `delivery.map`: editable `.qgz` / `.qpt` / PNG / PDF when `make_map=true` (a `review_required` map flag does not mean the analysis failed).
- After execution, call `inspect_layer` on the primary output, compare its feature count and CRS against `plan` and `results[*].metrics`, and confirm input SHA-256 hashes in `analysis_audit.json` are unchanged.

## 3. Failure handling

- `DELIVERY_*` errors preserve already-written results so you can fix delivery parameters and re-run; never delete intermediate outputs silently.
- Re-running the full analysis always requires a **new empty** `output_dir`.
