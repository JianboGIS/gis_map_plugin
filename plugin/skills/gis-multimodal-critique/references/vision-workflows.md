# Vision Review Modes, Markup Feedback & Tuning Recipes

## 1. Opt-in sampling & host review modes

- **Client sampling (`quality_loop={"vision":"sampling","dpi":600}`):**
  - Sends a PNG preview to the host's selected model (only when the client supports sampling and the user asks for model review; the plugin never configures external providers).
  - Up to two revisions allowed (chart size, north arrow, legend location), each producing a new `.qgz`. Always switch to the returned `project_path` and check `vision_review`, `vision_path`, selected round, preview digest, and `review_required`.
  - An unavailable model, malformed response, repeated image, missing labels, missing sampling support, or exhausted budget requires manual review—never claim model acceptance.
- **Host manual review (`quality_loop={"vision":"host"}`):**
  - Returns the PNG inline and `vision_review.rounds` diagnostics.
  - Submit the same inputs with `quality_loop.patch` drawn strictly from `allowed_changes`.
  - Set `context_layer: true` on background layers before adjusting `context_opacity`. Keep thematic classes and explicit user settings fixed.

## 2. User-annotated screenshots & `visual_feedback`

- Inspect user arrows/notes visually and translate supported placements into `quality_loop`, e.g.:
  `{"column":"single","visual_feedback":{"north_arrow":"top-left","legend":"bottom-left"}}`
  Omit unspecified keys (`north_arrow` supports `top-left` / `top-right`). The worker reads rendered PNG and layout geometry locally; it does not interpret drawing markups.
- Compare the selected PNG against the original screenshot and candidate previews (scale bar, all legend entries, map labels, title).
- If `quality_loop.final.unmet_preferences` is nonempty, inspect the obstruction, try a suitable preset in a new `.qgz` when safe, and report unresolved requests without changing source data or class breaks.
- Re-running `create_map_layout` with adjusted `map_statistics.chart_size` or `visual_feedback` uses a new `.qgz`; re-running `export_map` on an existing `.qgz` leaves layout unchanged.

## 3. Export diagnostics & screening signals

- Read `review_required`, `exports[].review`, and `layout.adjustments` (font reductions, arrow moves) before delivery.
- RGB distance and sampled white space are screening signals—verify visually on continuous ramps and sparse point maps.
- A `null` label count means the export supplied no usable label placement records.

## 4. Per-criterion tuning reference

- **Balance:** adjust `title`/`subtitle` height, legend position/size, page height, or map extent padding.
- **Hierarchy:** tune `title_pt`, `subtitle_pt`, `panel_label_pt`.
- **Label collision:** reduce label limit, lower `label_pt`, enable halo, change placement, or widen map extent.
- **Legend:** switch `position` (`right`/`bottom`), increase `columns`, shrink `legend_pt`, hide unused layers.
- **Graticule / decorations:** adjust `annotation_sides`, `interval_deg`, `bottom_clearance_mm`, north-arrow anchor/size.
- **Contrast:** switch to `crameri_batlow`, `crameri_vik`, or `okabe_ito`, or adjust class breaks.
- **Print legibility:** increase font sizes or DPI, simplify classes.
