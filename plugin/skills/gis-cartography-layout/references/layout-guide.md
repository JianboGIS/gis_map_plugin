# General Thematic Cartography & Layout

## Paper sets and reference images

For a paper, first identify the study region, indicator, scenario definitions,
class codes, available DEM and the research claims the figures should support.
Use the existing MCP tool `create_map_layout` with `layers`, `project_path`,
optional `footer` and this form of `quality_loop`.

```json
{
  "dpi": 600,
  "paper": {
    "request": "展示研究区地形，比较三种情景，绘制等级分区并分析面积与地形剖面",
    "region": "长株潭",
    "metric": "休闲空间适宜性",
    "references": ["D:/references/map.png"],
    "values": [4, 5],
    "label": "Ⅳ–Ⅴ级",
    "line": [[38330000, 3106000], [38496000, 3106000]],
    "samples": 501
  }
}
```

Replace the example inputs. The planner matches Chinese and English keywords.
For precise control set `paper.figures` to an ordered subset of `terrain`,
`series`, `zoning`, `analysis`. Titles and captions use Chinese. Set
`quality_loop.vision` to `sampling` only when the user wants host model review.
Do not mix per-map templates or export overrides with a paper request.

Paper sets default to `quality_loop.mode="curated"`. Single maps can opt in.
Three PNG previews at up to 150 DPI compete locally before the final export.
For large batches use `standard` to stop at a clean first preview, or `fast`
to skip previews when no placement feedback is supplied. Fixed ranked maps
retain their dedicated geometry. The optional vision stage can request revisions.

Read the per-figure comparison page when layout choices are close. The center
is a weighted position on a 16 by 12 grid, measured from the left and top.
The blank differences compare left minus right and top minus bottom.
These are soft preferences. Preserve asymmetric geography and scientific meaning.
Use `visual_feedback` on a single map to specify an anchor after review.

Check `consistency.json` for shared typography, frame width, class colors,
scale bar style and panel numbering. Scale distances are recorded individually,
since different geographic extents can require different steps. Verify the
effective legend size when labels shrink to fit. Numbering restarts with (a)
in each scenario figure. Keep the bundled plan and data with the QGIS projects.

Each layer needs a local path and a role. Use inline styles, as follows.

* `base` includes shared city boundaries and labels. `context` adds study-area features.
* `background` draws below thematic data and stays out of the legend.
* `relief` is an optional shaded raster, typically multiply at low opacity.
* `dem` supplies elevation in metres, with a pseudocolor renderer for the terrain map.
* `scenario` needs 2, 3, 4 or 6 rasters with one common indicator name, unit,
  explicit pseudocolor limits, identical classification and distinct `caption` fields.
* `classes` uses a paletted raster. List ordinal entries in increasing order.
  Fix colors for water or special categories. Supply class codes for area statistics
  and two endpoints in projected metres for any profile. Never infer class values
  from a reference image or generate unreported scenarios.

Reference images are optional. Up to eight PNG, JPEG or WebP files provide
measured color, frame spacing, ring chart and shared color scale cues.
Explicit colors and palettes take precedence. Check the output visually for
false detections and adjust the brief if needed. The project path provides
the parent directory and stem for a new run. The archive includes complete
source files, including all tables in each supplied GeoPackage. Use standalone
GeoTIFF, GeoPackage or GeoJSON inputs and close active edits before running.
Return `index_path`, `archive` and the QGZ links in `map_deliverables`.
The exported plan records the chosen styles. Run the packaged `reproduce.py`
in a GISMap environment to rebuild without the original reference images.

## 1. Prepare the data and style

1. `check_qgis_environment()`.
2. `inspect_layer(path=..., field_profile="auto", request="...")` for every layer;
   note geometry types, CRS, fields, bbox, `field_profile`, and executable
   `style_suggestions` (`recommended_fields`, `ignored_fields`, `warnings`,
   `styles[i].style`). Pass `field_profile="none"` to skip profiling or
   `sample_limit=0` when no attribute examples may leave the worker. Reproject
   geographic data before any metric analysis.
3. `list_cartography_presets()` to discover palettes, layouts and `.qpt`
   templates, including user overrides.
4. `style_layer(input_path=..., style={...}, style_path="outputs/styles/x.qml")`
   for each layer. Keep the `.qml` so the style is reusable.
   - Renderers: `single`, `categorized`, `graduated`
     (`jenks`/`equal_interval`/`quantile`/`pretty`/`custom`), `heatmap`,
     `singleband_pseudocolor`, `paletted` (labeled discrete raster classes via
     `classes=[{"value": 0, "color": "...", "label": "..."}]`). Vector
     `single` also accepts `color: "transparent"` and `stroke_width`.
   - Labels: `{"field": "name", "font_size": 8, "halo": true,
     "placement": "around_point"}`. A runtime CJK fallback is applied.
   - CVD-safe palettes: `okabe_ito`, `viridis`, `cividis`, `crameri_batlow`,
     `crameri_vik`, `crameri_roma`, `crameri_lajolla`, `crameri_oslo`,
     `crameri_bamako`; qualitative land cover: `lulc_standard`.

## 2. Choose a built-in preset

### Compare and verify publication layouts

For an automated publication pass, call `create_map_layout` with
`quality_loop={"purpose":"auto","column":"auto","dpi":600}`. Omit the preset or
use `auto` to route by panel inputs, statistics and terrain palettes. A named
preset stays fixed. Purpose may be regional, terrain, comparison, series, detail or
statistics. A single column supports regional or terrain maps. Provide
real panel labels, class values and cutoffs. QPT inputs and separate export
overrides belong to the normal workflow.

The loop renders baseline, alternative and repair candidates at 180 DPI.
For single regional and terrain maps it can render a fourth candidate using
corner whitespace sampled from the PNG. For an annotated request, translate
the user's marks into optional preferences within `quality_loop`, for example
`"visual_feedback":{"north_arrow":"top-left","legend":"bottom-left"}`.
The arrow also supports `top-right`. Use a smart preset such as
`journal_compact` for an inset legend. If the legend cannot safely fit,
keep all entries and check `quality_loop.final.unmet_preferences`.
It checks export success first, then prefers candidates without review warnings.
Within that group it penalizes page space outside the frames, reduced type,
changed display cells and lost labels. Ties retain the earlier layout.
The score is a relative heuristic for one dataset and brief. The selected
project is rebuilt, reopened and exported to PNG and PDF at the delivery DPI.

Read `quality_loop.rejected_because`, `quality_loop.final` and the top-level
`review_required`. Inspect final PNGs even after automated checks pass. Report
missing labels or unresolved issues. Link `comparison_path` (offline HTML),
`quality_path` (JSON), the final QGZ and both exports. Preserve the candidate
directory and relative layer paths when packaging. The HTML includes failed
trial layouts for comparison. Use the final project for publication.

For Chinese journal maps without a fixed page requirement, prefer `preset="auto"`.
It uses panel assignments, labels and extents to choose a layout. One and two
panels adapt their frame height to the visible extent. Four panels use a 2x2
atlas. Three require an overview and two explicit detail extents. Check the
returned `preset`, `automatic_layout` and `layout.page` for the actual choice.
For declared continuous and categorical renderers, missing palettes default to
Batlow and Okabe-Ito respectively. Specify a palette for terrain or change maps.
Only request `map_statistics` with known class values. In auto mode, omitting
`charts` chooses a donut for up to six classes and marginal profiles otherwise.
An explicit chart list, style palette or QPT template retains priority.

Use `list_cartography_presets(category="journal")` for the 600 DPI journal
layouts. Choose `journal_study_area` for a DEM with separate boundary and
hillshade layers. Clip the display DEM first if surrounding terrain is unwanted.
Use `journal_detail_pair` with `panel_extents=[None, site_a, site_b]` in map CRS.
Supply one to six detail extents at 180 mm. Check each detail's `leader` record.
When `reason="no_clear_path"`, match the colored frames or reorder the details.
For a locator, supply a regional layer and set `locator={"auto":true,"layers":[1]}`
when the regional layer is second. Check `layout.maps[0].locator.visible` before
describing the inset as present. Confirm that the regional features cover the study area.
Use `map_statistics.board.plots` with `scatter.regression="linear"`,
`violin.groups` or `histogram.colors` for measured data supplied by the caller.
Do not infer observations or interval meanings from map colors.
For comparable dates or scenarios use `quality_loop={"purpose":"series","dpi":600}`
with one nonempty `panel_layers` list and caption per panel, in row-major order.
The corresponding presets are `journal_series_2`, `journal_series_3`,
`journal_series_4` and `journal_series_6`. Keep the same extent, metric, units,
numeric limits, palette and raster order. Use the same layer index for shared
city names, boundaries and rivers. Raster breaks, colors and labels must match.
For different variables or units use independent legends or separate figures.
Read `quality_loop.final.series` for PNG and PDF alignment checks. Inspect
unmatched labels or drift over 0.5 mm. Check that map furniture clears all panels.
For `journal_statistics`, supply a paletted layer and
`map_statistics={"layer": 0, "values": [4,5], "label": "IV–V"}` with the actual
class codes of interest. This adds marginal profiles and a composition chart.

The study-area DEM defaults to a gamma of 0.6 with the journal relief palette.
For continuous pseudocolor layers, set `style.gamma=1` for uniform stops or
use a value below one to distinguish lower elevations. Class codes and source
pixels are unchanged. The detail template draws editable leader lines when a
clear route is available. Inspect `layout.maps[i].leader` and regenerate after
changing detail extents, since these polylines use page coordinates.

On matching projected maps, facing ticks use the central meridian for latitude
and central parallel for longitude. Read coordinates at the outer
graticules. Rebuild the layout after changing its geographic extent manually.

| Preset | Page | DPI options | Typical use |
| --- | --- | --- | --- |
| `standard_a4_landscape` / `standard_a4_portrait` | 297x210 / 210x297 mm | 300 | reports, posters, annexes |
| `compare_2x1` / `compare_2x2` | 297x210 mm | 300 | generic multi-map comparison |
| `nature_single` / `nature_1_5col` / `nature_double` | 89 / 120 / 183 mm | 300,600 | Nature portfolio |
| `science_single` / `science_double` | 55 / 120 mm | 300,600 | Science portfolio |
| `ieee_single` / `ieee_double` | 88.9 / 181.9 mm | 300 | IEEE |
| `elsevier_single` / `elsevier_1_5col` / `elsevier_double` | 90 / 140 / 190 mm | 300,500 | RSE, ISPRS JPRS, LUP |
| `agu_single` / `agu_double` | 95 / 190 mm | 300,600 | GRL, JGR, WRR |
| `cn_journal_single` / `cn_journal_double` / `cn_journal_double_portrait` | 80 / 165 / 165x220 mm | 300,600 | Chinese core GIS/RS journals |
| `elsevier_compare_2x1`, `elsevier_compare_2x1_portrait`, `agu_compare_2x2`, `cn_journal_compare_2x1`, `cn_journal_compare_2x1_portrait` | see above | 300/500 or 300/600 | multi-panel plates (use `_portrait` for tall north-south study areas) |
| `atlas_detail_2` | 182 mm | 600 | Overview with two linked detail frames |
| `atlas_compare_2x2` | 182 mm | 600 | Four maps with one right-hand legend |

For regional detail plates, set `panel_extents=[None, box_a, box_b]` and
`panel_labels=["Overview", "A  Site one", "B  Site two"]`. Each box is
`[xmin, ymin, xmax, ymax]` in the first layer's CRS. QGIS expands each box
to the panel aspect ratio. Both fitted boxes must lie inside the overview.
The two coloured overview frames track the detail maps in the saved project.

For two sites and two scenarios, use `atlas_compare_2x2` with row-major
`panel_extents=[box_a, box_a, box_b, box_b]` and `panel_layers=[[0],[1],[0],[1]]`.
Use identical class breaks and palettes. Set `legend: false` on the duplicate
scenario layer. Omitting extents uses the full region in every panel.

Multi-panel presets already carry `panel_labels` (`a,b`; `a,b,c,d`;
`(a),(b)`). Override at call time with `panel_labels=["A", "B"]` or
`panel_labels="A,B"`.

## 3. Build the layout

`create_map_layout` accepts an ordered layer list (top-most first):
```
create_map_layout(
  layers=[
    {"path": ".../dem.tif", "name": "Elevation", "style": {"renderer": "singleband_pseudocolor", "palette": "crameri_batlow"}},
    {"path": ".../cities.gpkg", "name": "Cities", "style": "outputs/styles/cities.qml"}
  ],
  project_path="outputs/map/map.qgz",
  preset="elsevier_double",
  title="...", subtitle="...", footer="...", legend_title="...",
  panel_labels=["a", "b"]
)
```
It writes a `.qgz` with relative datasources plus a matching `.qpt`, and returns
`layout.maps`, `layout.panel_labels`, `layout.items`, `layout.all_items_within_page`
and `compliance_notice`.

## 4. User customization

**Option A - JSON presets (recommended).** Put files in
`~/.gismap/presets/` or point `GISMAP_PRESETS_DIR` at a directory:
```
~/.gismap/presets/palettes.json
~/.gismap/presets/layout_presets.json
~/.gismap/presets/my_lab.qpt
```
Same-name entries override built-ins; new names append. Minimal layout entry:
```json
{"presets": {"lab_a3": {
  "label": "Lab A3", "category": "custom",
  "page": {"width_mm": 420, "height_mm": 297, "orientation": "landscape"},
  "margins_mm": 12, "dpi": 300,
  "fonts": {"title_pt": 20, "subtitle_pt": 11, "legend_pt": 9,
            "label_pt": 9, "grid_pt": 7, "scale_bar_pt": 8},
  "columns": 1, "rows": 1,
  "legend": {"visible": true, "position": "right", "width_mm": 70},
  "north_arrow": {"visible": true, "size_mm": 12},
  "scale_bar": {"visible": true}, "grid": {"visible": true, "annotations": true},
  "panel_labels": ["a"], "panel_label_pt": 12
}}}
```
The worker environment is captured at process start, so restart the MCP client
(or worker) after changing `GISMAP_PRESETS_DIR`.

**Option B - `.qpt` reuse.** Save a styled QGIS print layout as `.qpt`; pass
`template_path="~/.gismap/presets/my_lab.qpt"` with `create_map_layout`. Map
items are rebound to the supplied layers, and the two tallest labels receive
your `title` and `subtitle`.

## 5. Geographic labels and display generalization

Use `style.labels.role` for named features: `city`, `district`, `river`, `tributary` or
`peak`. Explicit style keys take precedence. Check the detected name field
and set `field` for ambiguous data. Clip to the study region before ranking.
For example, `labels={"role":"district","limit":8}` selects up to eight
distinct names by polygon area. For lines the default rank is length.
For peaks use `{"role":"peak","limit":6,"rank_field":"elevation"}`.
The limit applies to candidates after filtering, before QGIS collision
avoidance. Rebuild after editing feature IDs or changing the study region.

Use verified city center points with `labels={"role":"city","spread_points":true}`
to place adjacent city names on opposite sides. Keep administrative boundaries
in their own polygon layer. Add `group_field="city_adcode"` and a positive
`limit` to district labels to rank one candidate per parent in each round.
Repeated names in different parents remain eligible. Use projected layers
for geometry ranking and nearest-neighbor placement.

For river lines, `labels={"role":"river","line_side":"either","distance_mm":0.8,
"repeat_mm":60}` uses curved names beside the centerline. The allowed sides
are `on`, `above`, `below`, and `either`. Zero disables repetition. Apply
`casing_mm` and `casing_color` in a single-symbol line style for a contrasting
edge on each side. Use thinner lines and the tributary role for secondary
waterways. Single-symbol peaks default to triangles. Override with
`marker_shape` set to circle, diamond, square or triangle. Do not infer
surveyed summit heights from DEM samples.

Compare `exports[].review.maps[].label_layers[].placed` across delivery formats.
These are placed labels, with curved glyphs grouped and repeated labels counted
separately. Inspect the map for adjoining names that read as a single label.

For a single-band integer-coded paletted layer, add a layer-level
`generalize={"min_pixels":3,"protected_values":[0]}` when 0 denotes water.
The display copy uses a four-neighbour sieve for patches smaller than the
threshold. Choose protected codes from the actual class table. Keep the
display TIFF in the project directory, report the changed pixel count and
state the threshold in the caption. Compute statistics on the original.

### Print-scale generalization

For one map with a common projected CRS in metres, use `scale_adaptive=true`
with `journal_compact` (89 mm) or `journal_study_area` (178 mm). This scales
inline stroke widths, point sizes, geographic label type and supplied secondary
label limits by the printed frame width. It leaves external QML intact.
Choose generalization separately for each layer.

- Set `generalize={"tolerance_mm":0.075}` on a line layer. For polygon
  boundaries give all selected levels the same tolerance, e.g. 0.105 mm.
  The worker nodes the edges together and simplifies the shared faces with
  Shapely 2.1 and GEOS 3.12 or newer. It retries at lower tolerances if a
  polygon becomes invalid or its area changes by over 1%. Original overlaps
  can remain. Use the original layers for analysis.
- For classified rasters, `generalize={"min_area_mm2":0.018,"protected_values":[0],
  "max_changed_fraction":0.065}` translates paper area to a pixel threshold.
  The fraction is a cap on changed valid pixels. The worker halves the threshold
  and retries from the source if needed. A final threshold of one means no sieve.
- Check `layout.print_scale` and each layer's `generalization` report. Deliver
  linked display files with the QGZ. Regenerate after changing the map extent
  or page dimensions. Changing only export DPI does not require rebuilding.

## 6. Combine a map with class areas

For a single smart Chinese journal map, pass a paletted raster using the same
projected metre CRS as the map. For example, with the raster at index 2:

```python
map_statistics={"layer": 2, "values": [4, 5], "label": "Ⅳ–Ⅴ级",
                "charts": ["donut", "marginals"]}
```

To add a profile and class bars, use a hidden DEM layer with `visible=False`
and `legend=False`, in the same projected metre CRS. Use elevation in metres
in band 1. With the DEM at layer 3 and classes at layer 2, an example is

```python
quality_loop = {"purpose": "statistics", "vision": "sampling", "dpi": 600}
map_statistics = {
    "layer": 2, "values": [4, 5], "label": "Ⅳ–Ⅴ级",
    "charts": ["marginals", "bars", "profile"], "chart_size": "large",
    "profile": {"layer": 3, "line": [[38330000, 3106000], [38496000, 3106000]], "samples": 501},
}
```

Replace the two endpoints with real map coordinates. State any assumed line.
Use 10 to 1000 evenly spaced samples. The profile uses projected distance,
includes both endpoints, and leaves gaps at NoData. Check
`layout.map_statistics.profile.elevations_m` and `missing`. Geometry and
text are native layout items. Rebuild them after changing extent or data.
For manual review use `"vision":"host"`. See gis-multimodal-critique.

Choose the charts that suit the analysis. Use a short label. The ring uses the raster
palette and all valid cells in the frame. Its centre shows the selected
classes' combined share. Zero counts as data unless masked or NoData.
The top and left profiles sum selected projected area in km² across
100 equal strips per map axis using cell centres. State the denominator and
strip definition in the caption. Check both sums against
`layout.map_statistics.selected_km2`. The graphics are editable layout
items. Rebuild after changing the source, class breaks or extent.

## 7. Export and review

Chinese journal presets use inward ticks and look for space inside each
rendered map for the scale bar, north arrow and legend. If an inset legend
cannot fit, the layout keeps a shared legend below the maps. Supply full
captions in `panel_labels` (e.g. `["(a) 都市服务", "(b) 生态保育"]`).
Omit explanatory subtitles unless requested. Set `map.smart_layout` to
`false` in a custom preset for fixed placement.

`export_map(project_path="outputs/map/map.qgz", formats=["png","pdf","svg"],
dpi=300, output_dir="outputs/map/exports")`. Check `ok`, `layout_ok`,
`raster_checks_ok`, `exports`, and every diagnostic. PDF text stays selectable
and fonts embedded by default (`pdf_vector_text=True`). Then open the PNG and run
the seven-criteria critique from `gis-multimodal-critique`. If a criterion fails,
adjust `title`/`subtitle` heights, legend position/columns, font sizes, palette,
or panel labels, rebuild and re-export.

By default, include a clickable link to the final editable `.qgz` beside each
map's exports. Use `map_deliverables` or `project_path` for each figure, including
workflow and batch results. Keep the project with its relative data sources.
