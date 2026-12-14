# Editable map statistics

Use a single smart layout and a paletted raster in the map CRS. Both need the
same projection in metres. The worker counts valid cell centres inside the map
extent, excludes the raster mask and NoData, and reports planar pixel areas.
Check `layout.map_statistics.area_crs`, `area_method` and `area_warning`.
Ordinary and Web Mercator are rejected. For area comparisons, prepare an
equal-area raster first with nearest-neighbour resampling of class codes.

For a north-up grid, each counted cell contributes
`pixel_width_m * abs(pixel_height_m) / 1_000_000` square kilometres.
The counting window includes the west and north edges and excludes the
east and south edges. The sum of each directional profile equals the
selected area. A cell intersecting the frame contributes its full area
only when its centre is inside. No fractional edge weighting is applied.
The Changsha, Zhuzhou and Xiangtan example uses EPSG:4526, so its areas
are projected estimates. They have no ellipsoidal correction.

Supply the following structure as `map_statistics` in `create_map_layout`.
This small example illustrates the schema. Replace the bin counts and edges
with measurements from your dataset.

```json
{
  "layer": 0,
  "values": [1],
  "label": "Forest",
  "lang": "en",
  "charts": ["board"],
  "board": {
    "placement": "right",
    "modules": ["bars", "histogram"],
    "plots": {
      "histogram": {
        "title": "Canopy height",
        "xlabel": "Height (m)",
        "ylabel": "Cells",
        "edges": [0, 10, 20, 30],
        "counts": [8, 16, 4]
      }
    }
  }
}
```

Set `placement` to `bottom` for single-column output. Right-hand panels need
at least 144 mm total width. Use short titles, units and group names.
`lang` accepts `en` or `zh` and controls generated text, including ranked
layouts. The caller supplies class names, titles, steps and scientific units.
The board or ranked settings may override the statistics language.

The worker computes `bars` from the class raster. Bar length scales to the
largest class. `summary` plots selected area across 100 equal-width west-to-east
strips and reports the maximum strip area. `workflow` accepts 2–5 short
`board.steps`. Other modules take externally supplied measurements from
`board.plots`, one entry per requested module. Provide a title and both axis
labels for each. These series are independent of the map extent.

| Module | Data fields |
| --- | --- |
| histogram | Equally spaced ascending `edges` and integer `counts` for 1–40 bins. Optional `colors` supplies one hex color per bin |
| scatter | Equal-length `x`, `y` vectors of up to 256 finite values. Optional `regression="linear"` fits an ordinary least-squares line |
| violin | Raw samples in `groups`. Set `bandwidth` to `silverman`, `scott` or a positive value in the measurement units |
| error | As for scatter, with absolute `low`, `high` bounds and an `interval` label defining them |
| time | Strictly increasing numeric `x` and corresponding `y` values. Optional interval as above |
| box | `groups` maps up to five short names to raw sample arrays. Whiskers are minimum and maximum. Boxes show the quartiles and median |

See [plot statistics and validation](history/p75-plots.md) for numerical conventions.
The QGIS project contains editable shapes, lines, and labels. Inspect
`layout.map_statistics.sections` for panel geometry and plot data.
Run `scripts/phase7_boards.py` with the CZT results directory as its argument
to reproduce two examples from the existing 200 m suitability rasters.
The sample uses EPSG:4526 planar areas and prints the projection warning.
