# GISMap

**Version 0.8.1** | 17 MCP tools | Windows x64 | QGIS 3.44.15

GISMap runs spatial analysis and builds editable print layouts through a local QGIS worker.
See the [release guide](docs/phase12-release.md) and [Windows acceptance record](docs/phase125-acceptance.md).

New to GISMap? Read the [Chinese Phase 12 operator guide](docs/phase12-guide.md)
for installation, upgrade/rollback, environment diagnosis, client onboarding and
a three-case reproducibility library. To validate a machine end to end, run
`python scripts/phase12_examples.py --cases all`; it generates clearly labelled
synthetic fixtures, drives the public 17 tools through the real local QGIS and
writes a machine-readable `phase12_report.json`.

Try the [synthetic map API example, PDF report and verification checklist](docs/synthetic-maps.md)
with a local QGIS installation and no external datasets.

For editable journal figures, see [statistical plots](docs/history/p75-plots.md),
[locator and detail maps](docs/history/p75-multiscale.md) and the
[offline print verification examples](docs/history/p75-benchmark.md).

See [reference matching](docs/guides/phase8-reference.md), [visual review](docs/guides/phase8-review.md),
[print checks](docs/guides/phase8-prepress.md), [raster and cache limits](docs/history/p78-engine.md)
and [QGIS benchmarks](docs/history/p78-benchmark.md).

Publication-grade GIS analysis and journal cartography for **QGIS**, exposed
through the Model Context Protocol (MCP). GISMap runs real QGIS Processing
algorithms headlessly (PyQGIS worker, qgis_process), writes editable .qgz
projects and .qpt templates, and exports print-ready PNG/TIFF/PDF/SVG at
journal column widths and DPI.

- **17 MCP tools** (15-25 budget), no per-algorithm tool explosion.
- **Real QGIS**, not a mock: every analysis and export runs in a separate
  PyQGIS worker process with clean stdout framing.
- **Dual execution mode**: headless by default; `GISMAP_BACKEND=auto` can drive
  an open QGIS Desktop window through the loopback Desktop Bridge plugin, with
  the same 17 tools and result shapes.
- **Selectable skills**: six domain SOPs that teach the agent the right
  sequence, journal numbers and visual review loop.
- **Multi-client**: Antigravity, Codex CLI, DSH, Claude Desktop/Code, Cursor.

---

## Quick start

### 1. Install the MCP server

From your checkout, create a virtual environment and install GISMap.

```bash
# macOS and Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

```powershell
# Windows
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[dev]"
```

GISMap auto-detects standard QGIS installations. QGIS 3.28 or newer is required.

- **Windows**. Install QGIS Desktop or OSGeo4W. Point `GISMAP_QGIS_ROOT` at the installation root if automatic discovery misses it.
- **macOS**. Install `QGIS-LTR.app` or `QGIS.app` in `/Applications`. For a custom location, set `GISMAP_QGIS_ROOT` to the full app bundle path.
- **Linux**. On Debian or Ubuntu, run `sudo apt install qgis python3-qgis fonts-noto-cjk`. This installs PyQGIS under `/usr`, where GISMap looks for it automatically. For QGIS installed with Conda (conda-forge), set `GISMAP_QGIS_ROOT` to the QGIS environment prefix.

### 2. Verify

Start the server with `<repo>/.venv/Scripts/gismap-mcp.exe` on Windows or
`<repo>/.venv/bin/gismap-mcp` on macOS and Linux. Replace `<repo>` with the
absolute checkout path. Use `gismap-mcp` directly if it is on the client's PATH.
The server speaks stdio MCP. Ask your client to call
`check_qgis_environment`; it returns the QGIS/GDAL/PROJ versions, Processing
algorithm count and CJK font status.

### 3. Point your AI client at it

See [docs/client-setup.md](docs/client-setup.md) for copy-paste snippets for
Antigravity, Codex CLI, DSH, Claude Desktop / Claude Code and Cursor.

### 4. Optional: drive an open QGIS window

Install and enable the companion **GISMap Desktop Bridge** plugin in QGIS, then
add `GISMAP_BACKEND=auto` to the MCP client environment and restart it. The
server discovers the plugin through `~/.gismap/bridge.json`, uses the live
project and canvas while QGIS is open, and falls back to the headless worker
when it is not. Use `GISMAP_BACKEND=desktop` to require the bridge instead.
See the [plugin setup guide](qgis_desktop_plugin/README.md) for Windows, macOS,
and Linux installation, and [docs/desktop-bridge.md](docs/desktop-bridge.md)
for the protocol and security model.

### 5. Render the demo gallery

```bash
python scripts/render_journal_gallery.py --out-dir output_demo/gallery
```

Run this with your virtual environment active. It produces
`elsevier_double_dem_cities`, `elsevier_compare_2x1` and
`cn_journal_double` as PNG + PDF + `.qgz` + `.qpt`.

### 6. Run the reproducible case library

```bash
python scripts/phase12_examples.py --cases all --dpi 150
```

This creates a fresh `output_demo/phase12_examples/run_NNN` directory with
synthetic GeoJSON/GeoTIFF inputs, then runs environment diagnosis, plan-only
analysis, real execution + QA + Chinese report, and a five-panel two-page batch
map. Use `--make-map` to add the Phase 11 publication map, `--fixtures-only` to
generate data without rendering, or `--cases plan` for a fast first check. Every
case is validated through the public MCP tool surface and summarised in
`phase12_report.json`; see the [case library walkthrough](docs/phase12-guide.md#5-案例库).

GitHub Actions runs unit, contract, and desktop bridge tests on Windows, macOS,
and Ubuntu with Python 3.10 and 3.12. Separate jobs check the installed wheel and
run the integration suite against QGIS on Ubuntu.

---

## The 17 MCP tools

| # | Tool | What it does |
| --- | --- | --- |
| 1 | `check_qgis_environment` | QGIS/GDAL/PROJ versions, Processing providers, CJK fonts. |
| 2 | `inspect_layer` | Read-only metadata: type, geometry, fields, sample rows, bbox, CRS, invalid geometry count, encoding. |
| 3 | `reproject_layer` | Vector/raster reprojection; `auto_cgcs2000` picks the 3/6-degree Gauss-Kruger zone. |
| 4 | `fix_geometries` | Repair invalid geometries with `native:fixgeometries`; reports before/after counts. |
| 5 | `buffer_layer` | Metric buffer with CRS guard and `auto_reproject`; optional dissolve. |
| 6 | `clip_layer` | Vector or raster clip with automatic mask CRS alignment and geometry repair. |
| 7 | `overlay_layers` | Intersection, union, difference, dissolve. |
| 8 | `spatial_join` | Join attributes by location with selectable predicate. |
| 9 | `kernel_density` | KDE in metres with CRS guard. |
| 10 | `zonal_statistics` | Raster statistics inside polygons (count/sum/mean/median/std/min/max/...). |
| 11 | `raster_calculator` | Raster algebra with named layers. |
| 12 | `search_qgis_algorithms` | Search the Processing registry, optionally with full parameter schema. |
| 13 | `run_qgis_algorithm` | Generic long-tail fallback for any Processing algorithm; also `gismap:analysis` (plan/execute/QA), `gismap:workflow` and `gismap:batch`. |
| 14 | `list_cartography_presets` | Palettes, layout presets and `.qpt` templates (built-in + user). |
| 15 | `style_layer` | Single/categorized/graduated/heatmap/raster pseudocolor styling, CJK labels, `.qml` output. |
| 16 | `create_map_layout` | `.qgz` + `.qpt` with title, legend, north arrow, scale bar, graticule, panel labels, adaptive `auto` layouts, multi-panel plates, paper batches and compliance notice. |
| 17 | `export_map` | PNG/TIFF/PDF/SVG with blank-page, page-overflow and `layout_review` diagnostics. |

Safety rails baked into the tools: outputs never overwrite inputs, analysis
outputs are written to a new path, geographic CRS buffers/KDE are rejected unless
`auto_reproject=True`, and every operation returns structured errors.

---

## Productized analysis, layout and delivery (Phases 8.5-11)

The 17-tool surface is unchanged; these phases add deterministic, measured
behaviour behind the existing tools.

| Phase | What became productized | Where to see it |
| --- | --- | --- |
| 8.5 | Page-space `layout_review` (collisions, overflow, missing labels) with at most two regression-guarded layout-only repairs. | `create_map_layout`, `export_map` responses; `review_required`. |
| 9.0 | Adaptive `preset="auto"` planning from data aspect and legend density; explicit `design` / `reference_layout` / template locks always win. | `create_map_layout(..., preset="auto")`. |
| 9.5 | Reference-image measurement with confidence and `low_confidence` / `ambiguous` fallback; only supported keys migrate. | `quality_loop.reference_layout`, `design`, `visual_feedback`. |
| 10 | 2/3/4/6-panel plates plus deterministic multi-page paper series with continuous letters, per-group ranges and `manifest.json` / `consistency.json`. | `quality_loop.paper`, `panel_layers`, `map_statistics`. |
| 11 | `gismap:analysis` plan → execute → measured QA → Chinese report/audit → optional publication map, with immutable inputs. | `run_qgis_algorithm(algorithm_id="gismap:analysis")`. |

Phase 11 in one request (plan-only is the same call with `execute=false`):

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": ["D:/data/points.geojson", "D:/data/study.geojson"],
    "output_dir": "D:/work/analysis_run_001",
    "make_map": true
  }
}
```

`output_dir` must exist, be absolute and be empty. The delivery returns
`quality.verdict` (`pass` / `pass_with_warnings` / `review_required` / `fail`),
measured check counts, `analysis_report.md` and `analysis_audit.json`. A China
extent keeps the `CHINA_MAP_COMPLIANCE` notice and may set `review_required`
through map review even when every numeric QA check passed.

---

## Six selectable skills

Skills live in `plugin/skills/` and are declared in `plugin/plugin.json`. Load
the one that matches the task (or let the client choose from the description):

| Skill | Use it for |
| --- | --- |
| `gis-spatial-analysis` | Inspect -> CRS guard -> auto-fix -> process -> verify SOP for buffers, clips, overlays, joins, KDE, zonal stats, raster algebra. |
| `gis-cartography-layout` | General thematic cartography, user presets (`~/.gismap/presets/`, `GISMAP_PRESETS_DIR`), `.qpt` reuse, export workflow. |
| `gis-journal-nature-science` | Nature 89/120/183 mm and Science 57/121/184 mm, 5-7 pt sans-serif, lowercase `a,b` vs uppercase `A,B`, editable vector PDF. |
| `gis-journal-elsevier-agu` | Elsevier RSE/ISPRS/LUP 90/140/190 mm, AGU GRL/JGR/WRR 95/190 mm, Crameri Scientific Colour Maps, spatiotemporal plates. |
| `gis-china-standards` | Chinese core journals and surveying standards: CGCS2000 3/6-degree zones, 80/165 mm, CJK, GB18030 SHP, standard basemap and map review. |
| `gis-multimodal-critique` | Export PNG -> vision inspection -> seven visual criteria -> iterate until all pass. |

Always-on rules for any skill are in `plugin/rules/AGENTS.md`.

---

## Palettes

Built-ins include the 14 original ramps plus the Fabio Crameri Scientific
Colour Maps and a qualitative land-use palette:

| Palette | Kind | Typical use |
| --- | --- | --- |
| `crameri_batlow` | sequential | universal rainbow replacement, DEM/elevation |
| `crameri_roma` | diverging | anomalies, topography-bathymetry |
| `crameri_vik` | diverging | blue-white-red change maps |
| `crameri_lajolla` | sequential | warm density/heat |
| `crameri_oslo` | sequential | ocean/elevation blues |
| `crameri_bamako` | sequential | vegetation/terrain |
| `lulc_standard` | qualitative | land use / land cover classes |

All Crameri ramps are 17-stop, perceptually uniform and CVD-safe. Use them by
name in `style_layer` (`"palette": "crameri_batlow"`).

---

## Layout presets

| Family | Presets | Widths | DPI |
| --- | --- | --- | --- |
| Generic | `standard_a4_landscape`, `standard_a4_portrait`, `compare_2x1`, `compare_2x2` | 297x210 / 210x297 mm | 300 |
| Nature | `nature_single`, `nature_1_5col`, `nature_double` | 89 / 120 / 183 mm | 300, 600 |
| Science | `science_single`, `science_double` | 55 / 120 mm | 300, 600 |
| IEEE | `ieee_single`, `ieee_double` | 88.9 / 181.9 mm | 300 |
| Elsevier | `elsevier_single`, `elsevier_1_5col`, `elsevier_double`, `elsevier_compare_2x1` | 90 / 140 / 190 mm | 300, 500 |
| AGU | `agu_single`, `agu_double`, `agu_compare_2x2` | 95 / 190 mm | 300, 600 |
| Chinese core | `cn_journal_single`, `cn_journal_double`, `cn_journal_compare_2x1` | 80 / 165 mm | 300, 600 |

Multi-panel presets render bold top-left panel badges (`a,b`; `a,b,c,d`;
`(a),(b)`) with a translucent white background. Override at call time:
`panel_labels=["A", "B"]` or `panel_labels="A,B"`.

Each panel can also draw its own layers (e.g. a palette comparison). Tag a
layer object with `panel=0` / `panel="a"` (or a list for shared panels), or pass
an exact per-panel mapping `panel_layers=[[0], [1]]` (indices, names or path
stems). Panels call `setKeepLayerSet(True)` so they never fall back to the
whole project layer set:

```python
create_map_layout(
    layers=[
        {"path": "a.geojson", "name": "Batlow", "panel": 0, "style": {...}},
        {"path": "b.geojson", "name": "Vik", "panel": 1, "style": {...}},
    ],
    preset="elsevier_compare_2x1",
    project_path="compare.qgz",
)
```

---

## Custom user presets

GISMap merges built-in presets with a user directory, resolved from
`GISMAP_PRESETS_DIR` first, then `~/.gismap/presets`. Same-name entries win.

```text
~/.gismap/presets/
  palettes.json          # {"palettes": {"my_ramp": {...}}}
  layout_presets.json    # {"presets": {"lab_a3": {...}}}
  my_lab.qpt             # reusable QGIS print layout
```

Minimal layout override:

```json
{"presets": {"lab_a3": {
  "label": "Lab A3", "category": "custom",
  "page": {"width_mm": 420, "height_mm": 297, "orientation": "landscape"},
  "margins_mm": 12, "dpi": 300, "dpi_options": [300, 600],
  "fonts": {"title_pt": 20, "subtitle_pt": 11, "legend_pt": 9,
            "label_pt": 9, "grid_pt": 7, "scale_bar_pt": 8},
  "columns": 1, "rows": 1,
  "legend": {"visible": true, "position": "right", "width_mm": 70},
  "north_arrow": {"visible": true, "size_mm": 12},
  "scale_bar": {"visible": true},
  "grid": {"visible": true, "annotations": true},
  "panel_labels": ["a"], "panel_label_pt": 12
}}}
```

Set `GISMAP_PRESETS_DIR` to a shared lab directory before starting the client;
the worker snapshots the environment at spawn time, so restart the client after
changing it.

---

## Desktop-live mode (Phase 2)

The optional **Desktop Bridge** plugin turns an open QGIS window into the
execution backend. Analysis output is added to the live project, the canvas
zooms and refreshes, and the user can keep editing without reopening a `.qgz`.

| `GISMAP_BACKEND` | Backend | Behaviour |
| --- | --- | --- |
| `headless` (default) | Private PyQGIS worker | No QGIS window needed; best for batch/CI. |
| `desktop` / `desktop-live` | Open QGIS + plugin | Fails with a structured `BRIDGE_*` error when QGIS is closed. |
| `auto` | Bridge first, worker fallback | Live editing when QGIS is open, never blocked when it is not. |

Key variables: `GISMAP_BRIDGE_HOST` (default `127.0.0.1`),
`GISMAP_BRIDGE_PORT` (`18765`), `GISMAP_BRIDGE_TOKEN` (normally read from the
plugin's discovery file) and `GISMAP_BRIDGE_STATE_FILE`
(`~/.gismap/bridge.json`). `GISMAP_WORKER_TIMEOUT` also bounds bridge requests.

The bridge is loopback-only, bearer-token authenticated, and never closes or
clears the user's QGIS project. The MCP tool contract is unchanged in both
modes. Full wire protocol, discovery-file format, plugin checklist and
troubleshooting: [docs/desktop-bridge.md](docs/desktop-bridge.md).

---

## Architecture & guarantees

- **Dual-process isolation**: the MCP server runs in a normal Python venv; the
  PyQGIS worker runs inside QGIS' own Python with a complete GDAL/PROJ/Qt env.
- **Interchangeable backends**: `HeadlessWorkerBackend`, `DesktopBridgeBackend`
  and the `auto` hybrid all implement `QGISBackend.execute()`, so tools and
  skills are identical in headless and desktop-live mode.
- **stdout is protocol-only**: worker frames are prefixed and written to a
  duplicated fd; logs go to stderr.
- **Backend abstraction**: every tool delegates to `QGISBackend.execute()`.
- **Config-driven**: palettes, layouts, `.qpt` templates and CRS zone tables are
  external files, not hard-coded branches.
- **Non-destructive**: raw data is never overwritten; `.qgz` uses relative
  datasources.

Known PyQGIS pitfalls and their fixes are recorded as `ISSUE-XXX` entries in
[agent.md](agent.md) - read it before extending the worker.

---

## Verification

```powershell
# Focused Phase 12 gate (docs, client audit, case library and real QGIS cases)
.venv/Scripts/python.exe -m pytest tests/test_phase12_examples.py tests/test_plugin_bundle.py -v

# Full suite for the final release gate
.venv/Scripts/python.exe -m pytest -v
```

The suite covers unit contracts, plugin-bundle validation, desktop bridge
protocol/transport (against a real loopback HTTP fake plugin), real QGIS
integration (styling, layouts, exports, CJK, PDF fonts) and stdout cleanliness.
The Phase 12 cases additionally assert input immutability, delivery QA/report
contracts, ordered multi-page pagination and `layout_review`/`review_required`
semantics. `scripts/phase125_release.py` builds the Windows 0.8.1 release set
(wheel, sdist and client ZIP). For compatibility checks, `scripts/phase12_release.py`
builds and validates all four artifacts, including the Desktop Bridge ZIP, and
verifies the wheel and sdist in clean virtual environments over MCP stdio.

## Documentation map

- [Chinese Phase 12 operator guide](docs/phase12-guide.md) - install, upgrade,
  rollback, diagnosis, clients, case library and limitations.
- [Client setup](docs/client-setup.md) - copy-paste snippets for every client.
- [Desktop bridge](docs/desktop-bridge.md) - live QGIS window mode.
- [Phase 11 analysis](docs/guides/phase11-analysis.md) and
  [delivery](docs/guides/phase11-delivery.md) - `gismap:analysis` contract.
- [Phase 10 batch](docs/guides/phase10-batch.md) and
  [layout](docs/guides/phase10-layout.md) - multi-panel and multi-page figures.
- [Phase 9 layout](docs/guides/phase90-layout.md) and
  [reference matching](docs/guides/phase95-reference.md).
- [Phase 8.5 review](docs/guides/phase85-review.md) - `layout_review` and auto repair.

## License

MIT.
