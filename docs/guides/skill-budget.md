# GISMap Skill Layering & Context Budget Guide

This guide documents the three-layer skill architecture introduced for GISMap `0.8.2`, the reproducible context-budget measurement method, and before/after file and proxy metrics.

## 1. Three-Layer Architecture & Read Routing

- **Layer 0 — Always-on (`~1,086 tok_proxy`)**:
  - [AGENTS.md](../../plugin/rules/AGENTS.md): non-negotiable hard constraints (inspect before processing, CRS guard, auto-fix geometries, raw-input immutability, output/PNG verification, 17-tool ceiling, China compliance, editable `.qgz` delivery) plus concise skill routing.
  - YAML frontmatter (`name` + `description`) across the six `SKILL.md` files.
- **Layer 1 — Skill Entrypoint (`SKILL.md`, loaded on skill trigger)**:
  - Preserves exact column widths, projection codes, palette names, SOP step order, 7 visual criteria, tool tables, safety rules, and checklists.
  - States **explicit read conditions** telling the agent which `references/*.md` file (or `##` heading in `layout-guide.md`) to load only when needed.
- **Layer 2 — Deep References (`references/*.md`, loaded per sub-task)**:
  - Holds long JSON parameter examples, CLI commands, custom preset schemas (`layout_presets.json`, `palettes.json`), `gismap:analysis` role-disambiguation/audit specs, `gismap:batch`/`gismap:workflow` DAG patterns, and `quality_loop.vision` (`"sampling"` / `"host"`) patch protocols.

### Explicit Reference Routing Table

| Skill | Entrypoint (`SKILL.md`) | Read `references/*.md` only when... |
| --- | --- | --- |
| `gis-spatial-analysis` | [SKILL.md](../../plugin/skills/gis-spatial-analysis/SKILL.md) | `analysis-runner.md`: running `gismap:analysis` (`execute=false`, role indices, `DELIVERY_*`). `advanced-pipelines.md`: `gismap:batch`, `gismap:workflow` DAGs, raster MCDA, `zone_width=6`. |
| `gis-cartography-layout` | [SKILL.md](../../plugin/skills/gis-cartography-layout/SKILL.md) | `recipes.md`: recipe schemas/saving/`fidelity`. `preferences.md`: `gismap_mcp.preferences` CLI. `series-design.md`: `paper` gallery/SqueezeNet/`board.modules`. `layout-guide.md`: read **only** the matching `##` section (`map_statistics`, generalization, `.qpt`, presets). |
| `gis-journal-nature-science` | [SKILL.md](../../plugin/skills/gis-journal-nature-science/SKILL.md) | `specs-and-presets.md`: copying JSON calls, checking PDF `/BaseFont`/`/FontFile`/`BT`, or adding `science_57` (57/121/184 mm) user presets. |
| `gis-journal-elsevier-agu` | [SKILL.md](../../plugin/skills/gis-journal-elsevier-agu/SKILL.md) | `plates-and-presets.md`: copying JSON calls, 45% badge/epoch/topo-bathy plate rules, or custom presets/palettes/`.qpt`. |
| `gis-china-standards` | [SKILL.md](../../plugin/skills/gis-china-standards/SKILL.md) | `standards-and-compliance.md`: zone formulas, journal list, full JSON calls, `gismap:analysis` audit details, or `.qpt` map-review footers. |
| `gis-multimodal-critique` | [SKILL.md](../../plugin/skills/gis-multimodal-critique/SKILL.md) | `vision-workflows.md`: `quality_loop.vision` (`"sampling"`/`"host"`), `quality_loop.patch`, `visual_feedback` markups, or per-criterion tuning recipes. |

## 2. Measurement Method & Evidence Classification

To keep measurements deterministic and offline-reproducible without proprietary tokenizer dependencies, sizes are reported in **UTF-8 bytes**, **lines**, and a deterministic CJK-aware token proxy:

```text
tok_proxy = ceil(ascii_chars / 4) + non_ascii_chars
```

Evidence classification for all figures in this document:
- **Verified (实测)**: exact UTF-8 byte counts, line counts, and `tok_proxy` values computed directly from files on disk in this workspace, plus bundle, hygiene, and release-allowlist checks executed in `.venv` (Python 3.12.14, Windows).
- **Partially verified (部分验证)**: skill contract, link-reachability, and non-QGIS bundle tests pass; live multi-turn LLM sessions and full QGIS-backed acceptance suites are outside the scope of this measurement guide.
- **Inferred (推断)**: tokenizer variance between `tok_proxy` and proprietary model tokenizers, and qualitative whole-session impact where unmeasured session components dominate.

## 3. Before / After Quantified Comparison (Verified File & Proxy Metrics)

### 3.1 Layer 0 (Always-On) & Layer 1 (Skill Entrypoints)

| File / Layer | Before (bytes / lines / `tok_proxy`) | After (bytes / lines / `tok_proxy`) | Delta (`tok_proxy`) |
| --- | --- | --- | --- |
| `plugin/rules/AGENTS.md` | 3,501 B / 51 L / 876 | 2,782 B / 25 L / 696 | -180 (-20.5%) |
| 6 `SKILL.md` frontmatters | 1,959 B / 24 L / 492 | 1,553 B / 24 L / 390 | -102 (-20.7%) |
| **Total Always-On (Layer 0)** | **5,460 B / 75 L / 1,368** | **4,335 B / 49 L / 1,086** | **-282 (-20.6%)** |
| `gis-spatial-analysis/SKILL.md` | 8,266 B / 147 L / 2,072 | 4,289 B / 60 L / 1,073 | -999 (-48.2%) |
| `gis-cartography-layout/SKILL.md` | 7,421 B / 126 L / 1,856 | 3,683 B / 41 L / 922 | -934 (-50.3%) |
| `gis-journal-nature-science/SKILL.md` | 5,080 B / 101 L / 1,270 | 2,912 B / 39 L / 729 | -541 (-42.6%) |
| `gis-journal-elsevier-agu/SKILL.md` | 4,967 B / 100 L / 1,242 | 3,053 B / 50 L / 764 | -478 (-38.5%) |
| `gis-china-standards/SKILL.md` | 5,490 B / 103 L / 1,379 | 3,350 B / 44 L / 842 | -537 (-38.9%) |
| `gis-multimodal-critique/SKILL.md` | 8,205 B / 147 L / 2,052 | 3,419 B / 39 L / 856 | -1,196 (-58.3%) |
| **Total 6 `SKILL.md` (Layer 1)** | **39,429 B / 724 L / 9,871** | **20,706 B / 273 L / 5,186** | **-4,685 (-47.5%)** |
| **Total `references/*.md` (Layer 2)** | **35,611 B / 639 L / 8,943** (4 files) | **50,809 B / 931 L / 12,758** (10 files) | +3,815 (on-demand only) |

### 3.2 Fixed-Task On-Demand Loading Scenarios

| Fixed Task Scenario | Before (`tok_proxy`) | After (`tok_proxy`) | Skill/Rule Savings |
| --- | --- | --- | --- |
| **T1: Basic buffer + clip** (`Layer 0` + `gis-spatial-analysis`) | 1,368 + 2,072 = **3,440** | 1,086 + 1,073 = **2,159** | -1,281 (-37.2%) |
| **T2: Bounded `gismap:analysis`** (`Layer 0` + `gis-spatial-analysis` + `analysis-runner.md`) | 1,368 + 2,072 = **3,440** | 1,086 + 1,073 + 627 = **2,786** | -654 (-19.0%) |
| **T3: Routine Nature 89 mm map + 7-criteria critique** (`Layer 0` + `nature-science` + `cartography` + `critique`) | 1,368 + 1,270 + 1,856 + 2,052 = **6,546** | 1,086 + 729 + 922 + 856 = **3,593** | -2,953 (-45.1%) |
| **T4: Science 57 mm custom preset + host vision patch** (`T3` + `specs-and-presets.md` + `vision-workflows.md`) | **6,546** | 3,593 + 694 + 798 = **5,085** | -1,461 (-22.3%) |
| **T5: Chinese journal + `map_statistics` + critique** (`Layer 0` + `china` + `cartography` + `layout-guide` [full vs Sec 6] + `critique`) | 1,368 + 1,379 + 1,856 + 5,331 + 2,052 = **11,986** | 1,086 + 842 + 922 + 475 + 856 = **4,181** | -7,805 (-65.1%) |

## 4. Skill Context Savings vs. Real Total Session Scope (Qualitative)

Do **not** equate the 19.0%–65.1% reduction in rule/skill context with a whole-session token percentage:
- A real GISMap session prompt stack also includes the 17 MCP tool schemas, multi-turn conversation history, tool call arguments/outputs (`inspect_layer`, `create_map_layout`, `layout_review`), and multimodal PNG review images.
- Layering reduces the measured rule/skill portion by **282 `tok_proxy`** always-on (Layer 0) and **654–7,805 `tok_proxy`** on the benchmarked tasks above. Because total session tokens depend on turn count, data payload size, and image attachments (none of which were measured on a live model billing endpoint here), no whole-session percentage is claimed.
- The verified benefits are: (1) lower fixed per-turn rule overhead (`Layer 0` -20.6%), (2) cleaner signal-to-noise ratio in `SKILL.md` entrypoints (-47.5%), and (3) avoiding loading unused JSON presets, vision-patch protocols, or 372-line guides until a task actually triggers them.
