# One-call maps

Use create_map_layout with layers, project_path, title and recipe. The server
builds panel indices, styles, and the export plan. Named presets still control
page geometry. For an overview use the first layer CRS for all detail boxes.

## Automatic choice

Use recipe="auto" or {"name":"auto","request":"村级面积排名"} with the
original layers. Request text is a goal, separate from the printed title.
The matcher uses bilingual keywords, `field_semantics` profiling, and
`style_prediction` rules. Inside recipe, set plan_only=true for read-only
planning or approved=false to ignore local bindings. Inspect match.workflow,
recipe, reasons, input_order (zero-based), evidence, warnings, ignored_fields,
and profile_summary. MAP_INPUT_REQUIRED means a substantive choice or low-
confidence/ambiguous field warning remains (IDs, codes, constants, uncoerced
numeric text, or unprojected geographic measures are excluded automatically).
Use explicit recipes for manual control. A plan does not verify render quality.

- A single thematic polygon layer can be accompanied by an outline. A
  single numeric measure or clear total selects choropleth. Provide field
  for ambiguity. Three additive fields with compatible unit suffixes and
  a unique name field can use ranked. Confirm the units and additivity.
- Integer rasters are scanned in blocks with validity masks. Supply classes
  if codes have no known labels. Unnamed categories retain numeric codes.
  For a detail request automatic windows favor dense, separated regions of
  valid data. Supply panel_extents for specific study locations.
- A single continuous raster uses surface unless the goal or filename
  indicates terrain. For scenario series supply metric, comparable rasters
  and panel_labels. Use role="background" for an extra context raster.
  Statistics require projected metres. Profiles need a line and DEM.

For a reviewed local recipe, optionally bind its name, workflow and
ordered source paths once in the GISMap Python environment.

```sh
python -m gismap_mcp.approved_maps local_name ranked outline.gpkg units.gpkg
```

Use stable GeoPackage, GeoJSON or TIFF files. A binding stores hashes
locally beside the recipe. Changes to input contents or the saved recipe
disable exact matching. A matching individual source can supply reviewed
class colors and labels or ranked field definitions. Confirm literal
captions and years when moving a project. Avoid registering competing
workflows with the same goal and inputs.

## Explicit choice

| recipe object | Thematic inputs in order | Other arguments |
| --- | --- | --- |
| {"name":"ranked","name_field":"place","components":{"a":"A","b":"B","c":"C"},"unit":"ha"} | projected polygon units then optional outline | top 1–12, four increasing positive breaks, metric, measure, map_label, entity, region |
| {"name":"choropleth","field":"mu","label_field":"place"} | numeric polygon layer | optional count (2–32, Jenks), palette |
| {"name":"terrain","metric":"Elevation (m)"} | DEM | optional range and palette |
| {"name":"surface","metric":"Index"} | continuous raster | optional range and palette |
| {"name":"zoning","classes":[[1,"A"],[2,"B","#2d795a"]]} | class raster | include every valid code, omit nodata |
| {"name":"series","metric":"Index","range":[0,100]} | one raster per scenario | top-level panel_labels with 2, 3, 4 or 6 distinct captions |
| {"name":"detail","classes":[[1,"A"],[2,"B"]]} | class raster | top-level panel_extents [null,boxA,boxB] and three panel_labels |
| {"name":"statistics","classes":[[1,"A"],[2,"B"]],"values":[1],"label":"A"} | class raster | projected metres, optional charts |

Use metric for the common legend name. Put count, palette, range, charts and
label_field inside recipe where applicable. Use explicit colors for fixed
class semantics. Rows are [number,label] or [number,label,"#RRGGBB"].
Check the raster mask before treating zero as a class.

Statistics default to bars for all classes and marginal area distributions
for the selected values. To add an elevation profile include line as two
projected coordinate pairs in recipe and supply the DEM as layer two.
The default charts then become bars and profile. Other choices include donut
and marginals. Use a shared projected metre CRS.

After the thematic inputs append boundary paths or objects with path, name
and optional inline style. Append a continuous raster with role="background"
for a muted basemap. These overlays are shared by all panels.

## Save a reviewed workflow

From the GISMap Python environment run the following once with an existing
create_map_layout request saved as UTF-8 JSON.

```sh
python -m gismap_mcp.recipes request.json local_name
```

The command prints the ordered path list and recipe name. Keep this list.
Use recipe="@local_name", the printed layers and a new project_path for the
next figure. The file lives under GISMAP_PRESETS_DIR/recipes or
~/.gismap/presets/recipes. Existing files are never overwritten. A custom
layout preset must also remain installed.

Input paths become numbered slots. Repeated paths share one slot. Titles,
class label text, filters, class codes and detail boxes remain literal.
Regenerate data-specific labels such as area totals for new data. Override
title, footer, panel_labels, panel_extents or preset at the top level.
Use quality_loop to change mode, dpi, compact and reuse. Inline styles only.
Use a separate request for paper sets and QPT templates.

## Linked ranks and visual checks

Use ranked for three nonnegative additive measures with the same units,
one polygon feature per unique named unit, projected in metres. The design
fits a portrait-shaped region with lower-right space for the map key.
Verify the key and scale clear the data. Provide short names. Map numbers
and bars use positive totals in descending order, ties by name. The summary
includes every unit. Zero is separate from positive classes. A fixed
194 × 150 mm page goes straight to export checks without alternative previews.
Re-run the recipe after changes to the data. Editable QGIS chart elements
are snapshots. Check years, literal labels, values in captions and extents.

Compare unchanged data to a reviewed PNG with the GISMap environment.

```sh
python -m gismap_mcp.fidelity ranked approved.png current.png
python -m gismap_mcp.fidelity detail approved.png current.png
```

The check tests aspect ratio and RGB differences by panel. Keep the approved
file unchanged. Inspect flagged regions. For changed data review the updated
statistics and the print_quality report instead of requiring the same pixels.
