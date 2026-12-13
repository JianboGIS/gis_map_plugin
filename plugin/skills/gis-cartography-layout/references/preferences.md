# Local design memory

Map generation only reads preferences. Use list_cartography_presets with
category="preferences" for current settings. Use the GISMap Python environment
and the same GISMAP_PRESETS_DIR as the server to record explicit user feedback.
The local SQLite file is preferences.sqlite3 under the active presets folder.
Each workflow has its own history. Do not invent votes from successful exports.

## Translate feedback

- A correction for this figure only goes in the recipe's design object.
  Example: {"name":"auto","design":{"title_pt":11}}. Use memory=false
  inside recipe to bypass learned and pinned defaults for this render.
- When the user asks to keep a rule for future work, pin only that setting.
- When a user specifically likes or dislikes an observed attribute of a PNG,
  approve or reject only those attributes from its .quality.json. The PNG
  must still match the report. Give a short explanation of what was recorded.
  For ambiguous feedback discuss the figure without recording a vote.
- A named or content-matched saved layout retains its frozen design unless
  the user explicitly overrides settings. For a fresh automatic layout use
  approved=false. Explicit recipe palette and quality_loop.visual_feedback
  take precedence. Placement is subject to the final layout checks.
- Feedback is not a substitute for data or research choices. Never store
  titles, paths, units, class semantics or numerical breaks as preferences.

## Commands

Run with the GISMap Python interpreter. Pass JSON as one argument or call
the preferences.change function from Python to avoid shell quoting issues.

```sh
python -m gismap_mcp.preferences show
python -m gismap_mcp.preferences show zoning
python -m gismap_mcp.preferences set zoning '{"north_arrow":"top-left","legend":"bottom-left"}'
python -m gismap_mcp.preferences approve ranked map.quality.json stack_colors title_pt
python -m gismap_mcp.preferences reject ranked map.quality.json stack_colors
python -m gismap_mcp.preferences unset zoning north_arrow
python -m gismap_mcp.preferences undo zoning
python -m gismap_mcp.preferences forget zoning
```

Undo removes the last event in one workflow. Unset releases a pinned key,
allowing learned values to apply. Forget permanently deletes that workflow's
history. Only use forget on explicit request.

## Learning and limits

Each distinct PNG fingerprint contributes its latest vote per setting.
A value needs a unique lead and at least two net positive votes. Ties
return to recipe defaults. A pin takes precedence over learned choices.
The database records the workflow, values, timestamp, event type and PNG
fingerprint for votes. No conversation, source image or dataset is stored.
The quality audit records observed properties after layout adjustment.
Fingerprints ignore PNG metadata and depend on the encoded raster.

All workflows support title_pt (9–15). Ranked has panel_pt (7–11), ramp
(six hex colors) and stack_colors (three hex colors). Other workflows
support legend_pt (6–10), ticks="interior_ticks". Detail and series
support captions="below" and panel_pt. For single maps use north_arrow
("top-left" or "top-right"), legend ("bottom-left" or "bottom-right") and scale_fraction
(maximum scale width as a fraction of the map width, 0.15–0.45). Terrain, surface,
series and choropleth allow a named palette or 2–32 hex colors.

For automatic insets, leave legend unset. Single-map workflows compare
clear rectangles on both sides of the lower frame. An explicit legend
side limits the search. The arrow_fraction setting (0.05–0.13) scales
the north arrow to the shorter frame dimension, bounded to 7–17 mm.
The scale bar tries shorter segments before leaving its preferred corner.
Review any clearance_unverified warning on the exported PNG.
