# Synthetic map verification

From the checkout with GISMap installed and QGIS discoverable, run
`python scripts/synthetic_maps.py output_demo/synthetic`. Choose a new
directory on each run. The script generates 48 WGS84 points on an 8 by 6
grid at 0.125 degree intervals starting at 116 E, 30 N. These invented
observations exercise rendering only. No downloads or random seed are needed.

| Field | Interpretation | Sum across sites for regression checks |
| --- | --- | ---: |
| rain_mm | Rainfall in mm | 936 |
| canopy_pct | Canopy cover in percent | 3120 |
| trips_day | Daily trip count | 5160 |

## Python API

Run from the repository root with another unused destination.

```python
from pathlib import Path
from scripts.synthetic_maps import publish, passed
from gismap_mcp.prepress import inspect_pdf

folder = Path("output_demo/api-example")
reports = publish(folder)
assert all(passed(report) for report in reports.values())
print(inspect_pdf(folder / "rain_mm.pdf"))
```

`publish` calls the headless worker's `create_map_layout` and `export_map`
for each field using four Jenks classes. Keep observations.geojson with the
editable QGZ projects. The CLI exits nonzero on export errors, PDF parsing
errors, absent fonts, missing font embedding or zero vector paths.

## Verification checklist

- [x] Windows QGIS exported all three A4 maps at 300 dpi. The
  [automatic report](synthetic-prepress.json) records two embedded fonts,
  142 vector paths and a 0.0232 mm minimum stroke per map. Fonts and path
  counts may vary by platform. Review thin strokes against printer requirements
  and check label collisions visually before publication.
- [x] Rotated grid bounds use all four corners. GDAL distinguishes two
  custom transverse Mercator definitions and accepts equivalent WKT formatting.
- [x] The west-facing unit slope receives full illumination for pixel
  spacing 1 and 5e-7.
- [ ] At spacing 1e-13 the baseline Horn calculation substitutes unit spacing
  and returns 0.707107 instead of 1. The regression assertion remains active.
- [x] Local collection selected 109 of 659 tests using
  `python -m pytest --strict-markers --collect-only -q -m integration`.
- [ ] Linux CI execution remains unverified. CI checks QGIS, GDAL, SciPy
  and NumPy in the worker interpreter. Vector Turbo also needs GeoPandas,
  Pyogrio, Shapely and PyProj there. Check skip reasons when Pyogrio is
  unavailable. The server environment uses the visual extra for OpenCV tests.

Repeat focused checks with
`python -m pytest -q tests/test_synthetic_maps.py tests/test_turbo_parity.py`.
