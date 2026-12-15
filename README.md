# GISMap

**Version 0.9.0** | [简体中文](README_zh.md) | 17 MCP tools | Windows x64 · QGIS 3.44.15 | MIT License

**Publication-grade spatial analysis and journal cartography for QGIS, exposed through the Model Context Protocol (MCP).**

GISMap lets AI assistants (Codex CLI, Claude Code/Desktop, Cursor, Antigravity, DSH) drive a real local **QGIS / PyQGIS** engine over stdio MCP—running Processing algorithms, building editable `.qgz` projects and `.qpt` print templates, and exporting print-ready PNG, TIFF, PDF, and SVG figures at journal column widths and DPI.

> **v0.9.0 Scope & Verified Baselines (`0.8.2` / `0.8.1`)**
> Version **0.9.0** targets **Windows 11 x64** (`CPython 3.12.14`) against **QGIS 3.44.15-Solothurn** (`GDAL 3.13.3`, `PROJ 9.8`) in **headless mode**; see [0.9.0 Acceptance Record](docs/acceptance-0.9.0.md). Previous releases **0.8.2** ([0.8.2 Acceptance Record](docs/acceptance-0.8.2.md)) and **0.8.1** remain documented in the historical baseline records below. Support for macOS, Linux, additional QGIS versions, and live QGIS Desktop Bridge GUI integration is planned for follow-up updates.
>
> Release evidence: [0.9.0 Acceptance Record](docs/acceptance-0.9.0.md) · [0.8.2 Acceptance Record](docs/acceptance-0.8.2.md) · [0.8.1/0.8.0 Baseline](docs/phase125-acceptance.md) · [Install & Rollback Report](docs/phase125-install.md) · [Release Build Guide](docs/phase12-release.md) · [Chinese Operator Guide](docs/phase12-guide.md)

---

## Showcase

All figures below were generated end-to-end by GISMap's headless QGIS 3.44.15 worker (`create_map_layout` + `export_map`), preserving editable `.qgz` projects and `.qpt` layouts.

**180 mm Journal Figure with Class Area Breakdown & Distribution Histogram**

![Journal Suitability Map and Statistics](docs/assets/showcase_journal_stats_en.png)

**Multi-Panel Scenario Plate with Shared Crameri Batlow Colorbar (`v0.8.1`)**

![Three-Panel Scenario Comparison](docs/assets/showcase_scenario_series.png)

| Complex Chinese Thematic Map (`v0.8.1` In-Frame Legend) | Multi-Scale Overview & Detail Insets (`b`, `c`) |
| :---: | :---: |
| ![Complex Chinese Thematic Map](docs/assets/showcase_thematic_zh.png) | ![Multi-Scale Overview and Detail Insets](docs/assets/showcase_multiscale_detail.png) |
| *Crameri Batlow raster + 23 haloed Chinese county labels + automatic bottom-left in-frame legend tucked above the scale bar.* | *Synthetic overview paired with zoomed inset panels, callout leader lines, and per-panel scale bars.* |

**Map + Native Statistical Plots Board (Scatter Regression, KDE Violin, Histogram)**

![Map and Statistical Plots Board](docs/assets/showcase_stats_board.png)

> *Note: Figures above are technical demonstrations of GISMap's cartography pipeline. Sub-provincial China thematic examples omit standard national boundaries and require standard basemaps and official map review (`CHINA_MAP_COMPLIANCE`) before public publication; the multi-scale and statistical-plot boards use synthetic data.*

---

## Why GISMap

- **17 MCP tools, zero tool explosion**: A focused 17-tool contract (`check_qgis_environment` through `export_map`), paired with `search_qgis_algorithms` and `run_qgis_algorithm` (`gismap:analysis`, `gismap:workflow`, `gismap:batch`) for long-tail algorithms and multi-step pipelines.
- **Real PyQGIS in an isolated worker**: The MCP server stays inside a standard Python `.venv`, while PyQGIS runs in QGIS's own Python process (`QT_QPA_PLATFORM=offscreen`) with duplicated-fd JSON-RPC framing so Qt/GDAL output never corrupts MCP stdio.
- **Safety rails by default**: Inputs are never overwritten (`OUTPUT_OVERLAPS_INPUT`), metric buffers/KDE reject geographic CRS unless `auto_reproject=True` (with CGCS2000 3°/6° Gauss-Kruger zone recommendation in China), invalid geometries are auto-repaired, and `.qgz` projects store relative datasources.
- **Publication cartography + automated review**: 23 built-in palettes (including 6 Crameri CVD-safe ramps), 34 journal & comparison presets, selectable-text CJK PDFs, and page-space `layout_review` collision/overflow checks with bounded auto-repair.
- **6 domain Skills + client bundles**: Ready-to-use SOPs and rules under `plugin/` so AI clients apply consistent spatial analysis and journal styling conventions out of the box.

---

## Productized Capabilities (Phase 8.5 – Phase 11)

All new capabilities since `0.7.x` live cleanly behind the original **17 MCP tools** without breaking the MCP schema:

| Phase | Capability | Public Entry & Output |
| :--- | :--- | :--- |
| **Phase 8.5** | Page-space `layout_review` (collisions, overflow, missing labels) with up to 2 regression-guarded layout repairs | `create_map_layout`, `export_map` (`layout_review`, `review_required`) |
| **Phase 9.0** | Adaptive `preset="auto"` layout geometry, legend placement & title wrapping; 0.8.1 places single-map legends inside clear frame space before reserving a side column | `create_map_layout(..., preset="auto")` |
| **Phase 9.5** | Offline reference-image layout measurement with confidence gating (`low_confidence` / `ambiguous` fallback) | `quality_loop.reference_layout`, `design`, `visual_feedback` |
| **Phase 10** | 2/3/4/6-panel journal plates and deterministic multi-page paper batches with continuous panel letters and shared scales | `quality_loop.paper`, `panel_layers`, `manifest.json`, `consistency.json` |
| **Phase 11** | Goal-based bilingual spatial analysis (`plan` -> `execute` -> measured `QA` -> Chinese report/audit -> optional publication map) | `run_qgis_algorithm(algorithm_id="gismap:analysis")` |

### Example: Goal-based spatial analysis (`gismap:analysis`)

Pass `"execute": false` for a zero-disk plan preview, or run directly inside a fresh, empty absolute `output_dir`:

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "Buffer points by 1000 m and clip to the study area",
    "inputs": ["D:/data/points.geojson", "D:/data/study.geojson"],
    "output_dir": "D:/work/analysis_run_001",
    "make_map": true
  }
}
```

`gismap:analysis` verifies that `output_dir` exists, is absolute, and is empty; checks input immutability; enforces metric CRS; and writes `analysis_report.md`, `analysis_audit.json`, `quality.verdict`, and an optional editable `.qgz` map. Any China extent preserves the `CHINA_MAP_COMPLIANCE` notice and marks `review_required=true` for manual map compliance review.

### What's New in 0.9.0

- **Statistical vector field profiling (`field_semantics` / `field_semantics_rules`)**: Pure-statistics vector profiling across 15 semantic roles (`identifier`, `code`, `constant`, `empty`, `sequence`, `numeric_text`, `error`, `geographic_measure`, `total`, `density`, `ratio`, `change`, `continuous`, `category`, `text`) with unit grouping and zero-geometry scanning. Default `field_profile="auto"` switches to representative sampling on large layers (`feature_count > 5000`; pass `field_profile="full"` for exact full-table scans) ([Field Semantics Guide](docs/guides/field-semantics.md)).
- **Smart `inspect_layer` (`field_profile`, `request`, `style_suggestions`)**: Optional `field_profile` (`"auto"` / `"none"` / `"sample"` / `"full"`) and cartographic intent `request` return structured `field_profile` summaries and executable `style_suggestions` (`recommended_fields`, `ignored_fields`, `warnings`, `styles`) while preserving read-only behavior. Setting `sample_limit=0` suppresses raw sample rows (`sample_rows=[]`), while aggregate summary values (`min`/`max`/counts) still appear in `field_profile` unless `field_profile="none"` ([Smart Inspect Guide](docs/guides/smart-inspect.md)).
- **Confidence-gated `recipe="auto"` & native 3×3 bivariate legend (`style_prediction`, `bivariate_legend`)**: Automatic cartography consumes semantic profiles to select renderers/palettes, blocks unsafe coercion of IDs/codes/numeric text/unprojected measures, emits `warnings`, `ignored_fields`, and `MAP_INPUT_REQUIRED` diagnostics when confidence is low, and renders 9-rule bivariate themes as native vector 3×3 matrix legends (`bivariate_spec.py` / `bivariate_legend.py`). Because the matrix legend uses static layout shapes and labels, manually editing bivariate symbols or breaks in QGIS requires rebuilding the layout via `create_map_layout` ([Style Prediction Guide](docs/guides/style-prediction.md)).

### Previous Highlights in 0.8.2

- **Chinese & bilingual algorithm search (`search_qgis_algorithms`)**: Offline synonym index (`76` Chinese GIS intents) with live availability tiers (`direct`, `workflow`, `filtered_out`, `related_only`, `missing_provider`) and multi-step guidance ([Chinese Search Guide](docs/guides/chinese-search.md)).
- **Unified smart styling validation & diverging/ratio checks**: Pre-render validation for `style_layer` and inline `create_map_layout` styles (`UNKNOWN_PARAMETER`, `UNKNOWN_FIELD`, `GEOMETRY_MISMATCH`), plus `semantics`/`center` checks (`PALETTE_SEMANTIC_CONFLICT`, `override_warnings`, `strict`) ([Smart Styling Guide](docs/guides/smart-styling.md)).
- **Chinese legend scaling (`万`/`亿`) & tiny-polygon strokes**: `"number_format": "zh"` keeps uniform scale units and non-colliding break labels across vector and continuous legends, and optional `tiny_polygon_stroke` applies `@map_scale` physical-mm strokes without altering source geometry ([Smart Styling Guide](docs/guides/smart-styling.md)).
- **Layered skill & rule context optimization**: `plugin/rules/AGENTS.md` and the six `plugin/skills/*/SKILL.md` entrypoints separate concise hard constraints/routing from on-demand `references/*.md` with automated link and budget checks ([Skill Budget Guide](docs/guides/skill-budget.md)).

---

## Quick Start (Windows x64)

**Prerequisites**:
- Windows 11 / 10 x64 with **Python 3.10+** (verified on **CPython 3.12.14**)
- **QGIS 3.28+** installed locally (verified on **QGIS 3.44.15-Solothurn**). Do **not** `pip install qgis` into your project `.venv`, and do **not** install GISMap into QGIS's bundled Python.

### 1. Install the MCP server

**Option A — Install from the 0.9.0 release wheel (recommended for users):**

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install gismap_mcp-0.9.0-py3-none-any.whl
.venv\Scripts\python.exe -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

**Option B — Editable install from a local git checkout (for contributors):**

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

GISMap auto-detects standard Windows QGIS and OSGeo4W installations. If QGIS is in a custom directory, set `GISMAP_QGIS_ROOT` to the installation root (or `bin` / `apps\qgis-ltr`).

> **macOS / Linux note**: Cross-platform `qgis_env` discovery and CI support exist in the codebase, and `python3 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]"` follows the same pattern, though 0.8.1 release testing was scoped exclusively to Windows x64 + QGIS 3.44.15.

### 2. Verify the local QGIS environment

Check that the MCP server binary starts cleanly (`<repo>\.venv\Scripts\gismap-mcp.exe`) and verify QGIS discovery:

```powershell
.venv\Scripts\python.exe -c "from gismap_mcp.qgis_env import find_qgis; print(find_qgis())"
```

When connected from an AI client, ask it to call `check_qgis_environment` first. On a healthy Windows + QGIS 3.44.15 setup it reports `qgis_version`, `gdal_version`, `proj_version`, `440` Processing algorithms, `chinese_fonts_available=true` (`Microsoft YaHei`, `SimHei`, `SimSun`), and `health.status="ok"` (`16/16` checks passed).

### 3. Connect your AI client

Point your client at the virtual environment's `gismap-mcp.exe` (keep `PYTHONUTF8=1` so CJK paths and labels stay intact):

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/Scripts/gismap-mcp.exe",
      "args": [],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

First-time QGIS worker startup initializes PyQGIS and Qt offscreen, so clients with strict startup timeouts (such as Codex CLI) should set `startup_timeout_sec = 60` or higher. Full copy-paste configs for **Codex CLI, Claude Code, Claude Desktop, Cursor, Antigravity, and DSH**, plus upgrade/rollback procedures, are in [docs/client-setup.md](docs/client-setup.md).

### 4. Run the reproducible case library & demo gallery

Run the self-contained synthetic validation suite through the real public 17-tool MCP interface (requires no external data):

```powershell
.venv\Scripts\python.exe scripts/phase12_examples.py --cases all --dpi 150
```

This creates a fresh `output_demo/phase12_examples/run_NNN/` directory and runs `env` (environment + read-only client audit), `plan` (`execute=false`), `analysis` (execution + QA + Chinese report/audit; add `--make-map` for a publication map), and `batch` (5-period synthetic NDVI -> 2 paginated pages with continuous `(a)`–`(e)` labels). See [docs/phase12-guide.md](docs/phase12-guide.md#5-案例库) for details.

To render the journal demo gallery (`elsevier_double_dem_cities`, `elsevier_compare_2x1`, `cn_journal_double`) or run the synthetic map checklist:

```powershell
.venv\Scripts\python.exe scripts/render_journal_gallery.py --out-dir output_demo/gallery
```

### 5. Optional: Desktop-Live mode (preview / deferred)

| `GISMAP_BACKEND` | Backend | Behaviour |
| :--- | :--- | :--- |
| `headless` *(default)* | Private PyQGIS worker | No QGIS window required; verified in `0.8.1`. |
| `auto` | Bridge first, worker fallback | Uses an open QGIS Desktop plugin when running, otherwise falls back to headless. |
| `desktop` / `desktop-live` | Open QGIS + plugin | Requires the Desktop Bridge plugin; fails with `BRIDGE_*` if QGIS is closed. |

> Note: Live QGIS Desktop Bridge GUI runs were deferred for the 0.8.1 Windows headless release (`gismap-desktop-bridge-0.1.0.zip` remains available via the compatibility builder). See [docs/desktop-bridge.md](docs/desktop-bridge.md) and [qgis_desktop_plugin/README.md](qgis_desktop_plugin/README.md).

---

## The 17 MCP Tools

| # | Tool | Purpose |
| ---: | :--- | :--- |
| 1 | `check_qgis_environment` | QGIS/GDAL/PROJ versions, Processing providers, CJK fonts, runtime diagnostics (`16` checks). |
| 2 | `inspect_layer` | Read-only vector/raster metadata: geometry/bands, fields, up to 5 sample rows, bbox, CRS, invalid count, encoding, CGCS2000 hint, plus optional `field_profile` (`auto`/`none`/`sample`/`full`), `request`, and `style_suggestions`. |
| 3 | `reproject_layer` | Vector/raster reprojection; `auto_cgcs2000` selects the 3°/6° Gauss-Kruger zone. |
| 4 | `fix_geometries` | Repair invalid geometries with `native:fixgeometries`; reports before/after counts. |
| 5 | `buffer_layer` | Metric buffer with geographic CRS guard and `auto_reproject`; optional dissolve. |
| 6 | `clip_layer` | Vector or raster clip with automatic mask CRS alignment and geometry repair. |
| 7 | `overlay_layers` | Vector `intersection`, `union`, `difference`, and `dissolve`. |
| 8 | `spatial_join` | Join attributes by location with selectable geometric predicates. |
| 9 | `kernel_density` | Metric kernel density estimation (KDE) with geographic CRS guard. |
| 10 | `zonal_statistics` | Raster statistics inside polygons (`count`, `sum`, `mean`, `median`, `std`, `min`, `max`, ...). |
| 11 | `raster_calculator` | Vectorized / QGIS raster algebra with named input bands. |
| 12 | `search_qgis_algorithms` | Search the local Processing registry (plus `gismap:analysis`, `gismap:workflow`, `gismap:batch`) and inspect parameter schemas. |
| 13 | `run_qgis_algorithm` | Execute any QGIS Processing algorithm, or run `gismap:analysis`, `gismap:workflow` (parallel RAM DAG), `gismap:batch`, and `gismap:preferences`. |
| 14 | `list_cartography_presets` | Inspect built-in and user palettes, layout presets, `.qpt` templates, recipes, and saved preferences. |
| 15 | `style_layer` | Single, categorized, graduated, heatmap, pseudocolor, paletted, and RGB styling with CJK labels and `.qml` output. |
| 16 | `create_map_layout` | Build editable `.qgz` + `.qpt` layouts (legend, north arrow, scale bar, graticule, adaptive `auto`, multi-panel/multi-page, `layout_review`). |
| 17 | `export_map` | Export PNG/TIFF/PDF/SVG at target DPI with selectable PDF text, pixel/ink/overflow diagnostics, and `layout_review`. |

---

## Six Selectable Domain Skills

Client bundle assets live in `plugin/` (manifest in [plugin/plugin.json](plugin/plugin.json) and always-on rules in [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md)):

| Skill | Focus |
| :--- | :--- |
| `gis-spatial-analysis` | `Inspect -> CRS guard -> auto-fix -> process -> verify` SOP and `gismap:analysis` workflow rules. |
| `gis-cartography-layout` | General thematic cartography, user presets (`~/.gismap/presets/`, `GISMAP_PRESETS_DIR`), `.qpt` reuse, `layout_review`. |
| `gis-journal-nature-science` | Nature (`89 / 120 / 183 mm`) and Science widths, `5–7 pt` sans-serif typography, lowercase/uppercase panel badges, vector PDF. |
| `gis-journal-elsevier-agu` | Elsevier (`90 / 140 / 190 mm`), AGU (`95 / 190 mm`), Crameri Scientific Colour Maps, spatiotemporal plates. |
| `gis-china-standards` | Chinese core journals (`80 / 165 mm`), CGCS2000 3°/6° zones, CJK fonts, GB18030 Shapefiles, `CHINA_MAP_COMPLIANCE`. |
| `gis-multimodal-critique` | Export PNG -> vision inspection -> 7 visual criteria -> bounded iteration until pass. |

---

## Cartography: Palettes, Journal Presets & Custom User Presets

### Scientific Colour Maps & Built-in Palettes (`23` total)

Built-ins include `viridis`, `cividis`, `plasma`, `magma`, `inferno`, `okabe_ito`, ColorBrewer ramps, relief/terrain ramps, `lulc_standard`, and six 17-stop perceptually uniform **Fabio Crameri Scientific Colour Maps**:

| Palette | Kind | Typical Use |
| :--- | :--- | :--- |
| `crameri_batlow` | sequential | Universal rainbow replacement, DEM / elevation |
| `crameri_roma` | diverging | Anomalies, topography–bathymetry |
| `crameri_vik` | diverging | Blue–white–red change detection maps |
| `crameri_lajolla` | sequential | Warm density / intensity |
| `crameri_oslo` | sequential | Ocean / blue elevation gradients |
| `crameri_bamako` | sequential | Vegetation / terrain |
| `lulc_standard` | qualitative | Land use / land cover classes |

### Built-in Layout Presets (`34` total)

| Family | Key Presets | Widths (mm) | DPI |
| :--- | :--- | :--- | :--- |
| **Generic** | `standard_a4_landscape`, `standard_a4_portrait`, `compare_2x1`, `compare_2x2` | `297` / `210` | `300` |
| **Nature** | `nature_single`, `nature_1_5col`, `nature_double` | `89` / `120` / `183` | `300`, `600` |
| **Science** | `science_single`, `science_double` | `55` / `120` | `300`, `600` |
| **IEEE** | `ieee_single`, `ieee_double` | `88.9` / `181.9` | `300` |
| **Elsevier** | `elsevier_single`, `elsevier_1_5col`, `elsevier_double`, `elsevier_compare_2x1`, `elsevier_compare_2x1_portrait` | `90` / `140` / `190` | `300`, `500` |
| **AGU** | `agu_single`, `agu_double`, `agu_compare_2x2` | `95` / `190` | `300`, `600` |
| **Chinese core** | `cn_journal_single`, `cn_journal_double`, `cn_journal_double_portrait`, `cn_journal_compare_2x1`, `cn_journal_compare_2x1_portrait` | `80` / `165` | `300`, `600` |
| **Auto / Atlas** | `journal_compact`, `journal_study_area`, `journal_series_2/3/4/6`, `journal_statistics`, `atlas_detail_2`, `atlas_compare_2x2` | `89`–`182` | `600` / auto |

Each panel supports independent layer assignment via `panel=0` / `panel="a"` or `panel_layers=[[0], [1]]` (with `setKeepLayerSet(True)` so panels never fall back to the full project layer set):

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

### Custom User Presets

User presets are merged from `GISMAP_PRESETS_DIR` (checked first) or `~/.gismap/presets/` (same-name entries override built-ins):

```text
~/.gismap/presets/
  palettes.json          # {"palettes": {"my_ramp": {...}}}
  layout_presets.json    # {"presets": {"lab_a3": {...}}}
  my_lab.qpt             # reusable QGIS print layout template
```

Restart the MCP client after setting `GISMAP_PRESETS_DIR`, as the worker snapshots environment variables at spawn time.

---

## Architecture & Guarantees

- **Dual-process isolation**: MCP server runs in `.venv`; PyQGIS worker runs inside QGIS's bundled Python with complete GDAL/PROJ/Qt DLL paths.
- **Interchangeable backends**: `HeadlessWorkerBackend`, `DesktopBridgeBackend`, and `auto` all implement `QGISBackend.execute()`.
- **Protocol-clean stdout**: Worker RPC frames (`@@GISMAP-RPC@@`) write only to a duplicated stdout fd; logs and Qt/GDAL messages go to `stderr`.
- **Config-driven**: Palettes, layout presets, and CRS zone tables live in `src/gismap_mcp/templates/`.
- **Contributor guide**: Read [agent.md](agent.md) and [docs/history/engineering-log.md](docs/history/engineering-log.md) before modifying worker or PyQGIS code.

---

## Verification & Release Packaging

Run static checks, source budgets, unit/contract tests, and real Windows PyQGIS integration tests:

```powershell
# Lint & source hygiene (UTF-8 without BOM, LF, file <= 1000 LOC, function budgets)
.venv\Scripts\python.exe -m ruff check src tests qgis_desktop_plugin scripts
.venv\Scripts\python.exe scripts/check_hygiene.py

# Fast unit, contract, and bundle tests (951 passed, 3 expected Windows skips)
.venv\Scripts\python.exe -m pytest -m "not integration" -q

# Local Windows PyQGIS integration suite (153 passed against QGIS 3.44.15)
.venv\Scripts\python.exe -m pytest -m integration -q
```

Build and validate reproducible release artifacts:

```powershell
# Windows 0.9.0 3-artifact release set (wheel, sdist, client plugin ZIP)
.venv\Scripts\python.exe scripts/phase125_release.py --out output_demo/0.9.0/release

# Compatibility 4-artifact build (adds Desktop Bridge ZIP) + archive validation + clean-venv MCP stdio check
.venv\Scripts\python.exe scripts/phase12_release.py build --out-dir output_demo/phase12/release
.venv\Scripts\python.exe scripts/phase12_release.py validate --out-dir output_demo/phase12/release
.venv\Scripts\python.exe scripts/phase12_release.py verify --out-dir output_demo/phase12/release
```

All runtime modules and templates entering the wheel/sdist are explicitly tracked in [scripts/release_inputs.py](scripts/release_inputs.py).

---

## Documentation Map

- **Start & Operations**: [Chinese Phase 12 Operator Guide](docs/phase12-guide.md) · [Client Setup & Upgrade/Rollback](docs/client-setup.md) · [Runtime Diagnostics](docs/phase12-runtime.md) · [Synthetic Maps Tutorial](docs/synthetic-maps.md)
- **0.9.0 & Historical Windows Release Evidence**: [0.9.0 Acceptance Record](docs/acceptance-0.9.0.md) · [0.8.2 Acceptance Record](docs/acceptance-0.8.2.md) · [Release Build & Verification](docs/phase12-release.md) · [0.8.1/0.8.0 Baseline Record](docs/phase125-acceptance.md) · [5-Stage Install/Rollback Log](docs/phase125-install.md) · [CZT Complex Maps Check](docs/phase125-maps.md) · [CZT Stress & Soak Report](docs/phase125-stress.md)
- **0.9.0 & 0.8.2 Feature Guides**: [Field Semantics](docs/guides/field-semantics.md) · [Smart Inspect](docs/guides/smart-inspect.md) · [Style Prediction](docs/guides/style-prediction.md) · [Chinese Algorithm Search](docs/guides/chinese-search.md) · [Smart Styling, Chinese Legends & Tiny Strokes](docs/guides/smart-styling.md) · [Skill Layering & Context Budget](docs/guides/skill-budget.md)
- **Feature Guides (Phases 7–11)**: [Spatial Analysis (`gismap:analysis`)](docs/guides/phase11-analysis.md) · [Analysis Delivery & QA](docs/guides/phase11-delivery.md) · [Multi-Page Batch Figures](docs/guides/phase10-batch.md) · [Multi-Panel Layouts](docs/guides/phase10-layout.md) · [Adaptive Layout (`auto`)](docs/guides/phase90-layout.md) · [Reference Measurement](docs/guides/phase95-reference.md) · [Layout Review (`8.5`)](docs/guides/phase85-review.md)
- **Cartography & Compute References**: [Styling](docs/guides/phase7-styling.md) · [Compute](docs/guides/phase8-compute.md) · [Prepress](docs/guides/phase8-prepress.md) · [Reference Index](docs/guides/phase8-reference.md) · [Visual Review](docs/guides/phase8-review.md) · [Map Statistics](docs/map-statistics.md) · [Raster Parity](docs/raster-parity.md) · [Performance](docs/cartography-performance.md)
- **Desktop Bridge & History**: [Desktop Bridge Protocol](docs/desktop-bridge.md) · [QGIS Plugin Guide](qgis_desktop_plugin/README.md) · [Engineering Issue Log (`ISSUE-001`–`072`)](docs/history/engineering-log.md) · [Original PRD (Archive)](docs/history/PRD.md)

---

## License

MIT.
