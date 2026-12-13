# Phase 7.5 Scientific Composite Plot Engine

Extends the native QGIS analysis board (`map_statistics.board.modules` and
`map_statistics.board.plots`) so every statistical panel is composed as editable
QGIS layout items (`.qgz` / `.qpt`) at final print millimetres without hiding
elements or occluding labels across 89 mm, 120 mm, and 180 mm layouts.

## Modules and Schema

All plot modules retain required `title`, `xlabel`, and `ylabel` (with units)
and preserve backward-compatible defaults.

| Module | Required fields | Optional extensions | Output metadata (`sections[*].plot`) |
| --- | --- | --- | --- |
| `histogram` | `edges` (1–40 equally spaced bins), `counts` | `colors`: list of hex colors (`#RGB` / `#RRGGBB`), one per bin | `colors` (normalized `#rrggbb`), `bounds` |
| `box` | `groups` (1–5 short names ≤ 6 chars → numeric list) | — | `boxes` (`[min, q25, median, q75, max]`), `whiskers="min-max"`, `bounds` |
| `violin` | `groups` (same schema as `box`) | `bandwidth`: `"silverman"` (default), `"scott"`, or positive float | `violins[group]` (`n`, `dropped_nonfinite`, `quartiles`, `mean`, `bandwidth`, `bandwidth_method`, `degenerate`, `degenerate_reason`, `grid`, `density`, `max_density`), `boxes`, `bounds` |
| `scatter` | `x`, `y` (equal length, 1–256 finite numbers) | `regression="linear"` | `slope`, `intercept`, `r_squared`, `regression_line`, `bounds` |
| `error` | `x`, `y`, `low`, `high`, `interval` | — | `bounds` (covering `[min(low), max(high)]`) |
| `time` | strictly increasing `x`, `y` | `low`, `high`, `interval` | `bounds` |

Built-in map-derived modules `summary` (west-to-east area profile), `bars`
(class area in `km²` and share `%`), and `workflow` remain unchanged in schema.

## Statistical Details and Edge-Case Handling

### Scatter Linear Regression (`regression="linear"`)
- Implemented in `src/gismap_mcp/qgis_worker/plot_stats.py` (`linear_regression`)
  using ordinary least squares ($y = \text{slope}\cdot x + \text{intercept}$).
- Outputs `slope`, `intercept`, `r_squared` ($R^2 \in [0, 1]$; $R^2 = 1.0$ when
  $y$ is constant and residual sum of squares is zero), and `regression_line`.
- Rejects `n < 2` or zero-variance `x` with `ValueError`.
- Expands `bounds` if necessary to include the fitted line endpoints, renders a
  CVD-safe vermilion (`#b5452a`) fitted line beneath data points, and annotates
  the panel subtitle with the equation and $R^2$ (or compact `R²=...` on narrow
  panels).

### Violin KDE (`violin`)
- Uses Gaussian kernel density estimation (`gaussian_kde_profile`) evaluated on
  a 49-point grid over `[min, max]`. Each grid point uses all observations
  in blocks of 4,096, up to 100,000 per group. A bandwidth much smaller than
  the grid spacing can still hide peaks between plotted samples.
- Explicit bandwidth selection:
  - `"silverman"` (default): $h = 0.9 \min(\hat{\sigma}, \text{IQR}/1.34) n^{-1/5}$.
  - Zero-IQR non-constant fallback (`bandwidth_method="silverman_std_fallback"`):
    uses $\hat{\sigma}$ when $\text{IQR} = 0$ and $\hat{\sigma} > 0$, preventing
    zero-bandwidth division.
  - `"scott"`: $h = 1.06 \hat{\sigma} n^{-1/5}$.
  - Fixed numeric `bandwidth > 0`: `bandwidth_method="fixed"`.
- Degenerate and non-finite handling:
  - Non-finite values (`NaN`, `±inf`) are filtered out and counted in
    `dropped_nonfinite`; groups with zero remaining finite values raise
    `ValueError`.
  - Single-sample (`n == 1`) and constant (`min == max`) groups set
    `degenerate=True` (`degenerate_reason="insufficient_samples"` or
    `"constant"`), `bandwidth=0.0`, and render an explicit diamond-and-bar
    marker so no group is ever hidden.
- Non-degenerate violins render a filled symmetric KDE polygon, crisp outline,
  embedded min–max whisker, IQR bar, and ringed median dot.

### Colorbar-Coupled Histogram (`histogram.colors`)
- Validates one `#RGB` or `#RRGGBB` hex color per bin and normalizes to
  `#rrggbb`.
- Bins whose WCAG relative luminance exceeds `0.70` automatically receive a thin
  `0.14 mm` outline (`#6b7e88`) so light map-palette bins remain legible on
  white print stock.

## Layout and Print Fidelity (89 / 120 / 180 mm)

- **Dynamic y-tick gutter**: `render_plot` computes the left axis margin from
  formatted y-tick widths (`9.5–15.5 mm`) so negative and large values never
  clip or collide with the y-axis.
- **Responsive bottom grid**: on `placement="bottom"`, widths `>= 116 mm` with
  3+ modules automatically arrange into a balanced 2-column grid (e.g., 2×2 on
  180 mm, 2+1 on 120 mm), while 89 mm single-column figures stack cleanly at
  full `77 mm` panel span.
- **Area table (`bars`) & `summary` gutters**: explicit column gutters prevent
  `km²` and `%` numbers from touching class labels or each other, and `summary`
  scales its `W / Peak / E` footer for narrow `52 mm` right rails.
- **PDF prepress checks**: all strokes are `>= 0.14 mm` (above the `0.08 mm`
  minimum), all fonts are embedded, and every figure saves an editable `.qgz`
  project alongside PNG and vector PDF exports.

## Verification

```powershell
$env:PYTHONPATH="$PWD\src"
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe -m pytest tests/test_p75_plots.py tests/test_board_plots.py tests/test_map_chart_area.py -q
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe -m pytest tests/test_p75_plots_render.py -q
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe tests/test_p75_plots_render.py
```

The real QGIS acceptance run writes `.qgz`, `.png`, `.pdf`, and
`acceptance_summary.json` for 89 mm (`bottom`, zh), 120 mm (`bottom`, en),
180 mm (`right`, en), and 180 mm (`bottom` 2×2 grid, en) under
`output_demo/p75/plots_neon/`.
