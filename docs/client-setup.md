# Client setup

GISMap is a standard **stdio MCP server**. Install it in a virtual environment
as shown in the [quick start](../README.md#1-install-the-mcp-server).
Replace `<repo>` with the absolute path to your checkout in the examples below.

| Platform | MCP command |
| --- | --- |
| Windows | `<repo>/.venv/Scripts/gismap-mcp.exe` |
| macOS and Linux | `<repo>/.venv/bin/gismap-mcp` |
| Any platform with GISMap on the client's PATH | `gismap-mcp` |

The snippets show the macOS and Linux path. Substitute the Windows command when
needed. They set UTF-8 to protect Chinese labels.

Run the same command in a terminal to confirm it starts. Logs go to stderr and
MCP frames go to stdout.

For headless operation on macOS, install `QGIS-LTR.app` or `QGIS.app` in
`/Applications`. On Debian or Ubuntu, run
`sudo apt install qgis python3-qgis fonts-noto-cjk`. Set `GISMAP_QGIS_ROOT` in
the client environment for a custom install. Use the full macOS app bundle
path or the Conda environment prefix for a conda-forge installation.

## Install, verify, upgrade, roll back

### Install

```powershell
# Windows, from the checkout
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[dev]"
.venv/Scripts/python.exe -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

```bash
# macOS and Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

The local candidate is **0.8.1**. When the editable metadata looks stale (for
example an older version number after pulling the checkout), re-run the editable
install once; `pip show gismap-mcp` reads that metadata and is not the source of
truth for the code on disk. A wheel install should report `0.8.1` directly.

### Verify

1. Confirm the interpreter is the project venv, not a global Python.
2. Run the environment/case audit (read-only for user data):

   ```powershell
   .venv/Scripts/python.exe scripts/phase12_examples.py --cases env --out-dir <work>/phase12_env
   ```

   `check_qgis_environment` must return QGIS, GDAL and PROJ versions, a
   Processing algorithm count, and `chinese_fonts_available=true` (or a clear
   reason plus a font installation fix). The same run audits the client config
   locations listed below and never prints environment values.
3. Restart the client and confirm the tool list shows **17 tools** starting with
   `check_qgis_environment`.
4. Ask the client to call `check_qgis_environment`; then run the reproducible
   plan case: `python scripts/phase12_examples.py --cases plan`.

### Upgrade

These Windows commands assume the repository root and a dedicated venv.
For a fresh install use the same candidate wheel in an empty venv. Save the
previous wheel and client ZIP with their checksums before changing versions.
An explicit wheel path selects that version even on downgrade. Restore the
matching client ZIP separately if used. Restart and recheck after each change.

```powershell
# Stop the client first. Compare each wheel's SHA-256 with its saved SHA256SUMS.
Get-FileHash output_demo/phase125/release-0.8.1-verified/*.whl -Algorithm SHA256
.venv/Scripts/python.exe -m pip install --upgrade output_demo/phase125/release-0.8.1-verified/gismap_mcp-0.8.1-py3-none-any.whl
.venv/Scripts/python.exe -m pip check
.venv/Scripts/python.exe -m pip show gismap-mcp
# For developers with the test dependencies installed:
.venv/Scripts/python.exe -m pytest tests/test_plugin_bundle.py tests/test_phase12_examples.py -q
```

- Restart the client after upgrading. The MCP server caches the backend and the
  worker snapshots environment variables at spawn time, so a running process
  keeps the old version until restarted.
- Presets (`~/.gismap/presets/`), recipes, preferences and the local cache stay
  in place; the versioned cache is designed to be forward-compatible and old
  entries are evicted naturally.
- Record `check_qgis_environment` before and after the upgrade. Compare the
  17 tool names with the saved 0.8.0 installation. Use the matching
  `gismap-client-plugin-0.8.1.zip` if deploying the client bundle.

### Roll back

```powershell
# Stop the client. Verify the retained 0.8.0 wheel against its original SHA256SUMS.
Get-FileHash output_demo/phase125/release/*.whl -Algorithm SHA256
.venv/Scripts/python.exe -m pip install --upgrade output_demo/phase125/release/gismap_mcp-0.8.0-py3-none-any.whl
.venv/Scripts/python.exe -m pip check
.venv/Scripts/python.exe -m pip show gismap-mcp
```

- Prefer a new venv or a previous wheel over downgrading a live shared
  environment. Never install GISMap into the QGIS-bundled Python.
- User presets, recipes, preferences and client config are outside the package;
  do not delete them to roll back. Restart the client afterwards.
- After a rollback, repeat the verification steps and keep the
  `phase12_report.json` from the old and new runs for the release record.

## Environment diagnosis

`check_qgis_environment` is the first tool to call. Useful fields:

| Field | Meaning / action |
| --- | --- |
| `qgis_version`, `qgis_release_name` | Must be 3.28 or newer; 3.44 LTR is the verified line. |
| `python_executable`, `prefix_path` | Should point into the QGIS installation, not the project venv. |
| `gdal_version`, `proj_version`, `epsg_registry_version` | Confirms GDAL/PROJ are the bundled QGIS builds. |
| `processing_algorithm_count`, `processing_providers` | A count near zero means Processing initialization failed. |
| `chinese_fonts_available`, `layout_font_family`, `font_source` | `false` or a missing family means install YaHei/SimHei/Noto Sans CJK. |
| `QGIS_ENVIRONMENT_ERROR` | Set `GISMAP_QGIS_ROOT` to the install root, macOS bundle or Conda prefix. |

Useful checks outside the tool:

```powershell
# Which QGIS does the server discover?
.venv/Scripts/python.exe -c "from gismap_mcp.qgis_env import find_qgis; print(find_qgis())"

# Does the stdio entry point start without touching stdout?
.venv/Scripts/python.exe -c "import gismap_mcp.server; print('import ok')"

# Focused contract check (no QGIS required)
.venv/Scripts/python.exe -m pytest tests/test_plugin_bundle.py -q
```

If pytest itself fails with `PermissionError: [WinError 5]` around a temporary
`pytest-of-<user>` directory, the shell token cannot re-enter Python-created
temporary directories. Run the tests from a normal developer shell (the release
gate does), or point pytest at a writable pre-created base directory. This is a
sandbox/host artifact, not a GISMap defect. See the note in
[agent.md](../agent.md).

## Audit your client configuration

| Client | Location | Shape / notes |
| --- | --- | --- |
| DSH | `~/.dsh/mcp.json` | `mcpServers.gismap` with `type: "stdio"`, an absolute venv command and the UTF-8 env block. |
| Codex CLI | `~/.codex/config.toml` | `[mcp_servers.gismap]` plus `[mcp_servers.gismap.env]`; add `startup_timeout_sec = 60` so the first QGIS worker start is not cut off. |
| Cursor | `<repo>/.cursor/mcp.json` or user settings | Same `mcpServers` object; reload the window after editing. |
| Claude Desktop | `claude_desktop_config.json` (Settings -> Developer -> Edit Config) | Same `mcpServers` object; restart the app. |
| Claude Code | `claude mcp add ...` or `<repo>/.mcp.json` | Project scope is enough for a shared checkout. |
| Antigravity | `~/.antigravity/plugins/gismap/plugin.json` + `mcp_config.json` | Copy `plugin/`; the manifest declares six skills and the payload command. |

The Phase 12 audit reads the known locations and reports only
`present`/`configured`, the command path, the transport type and the **names** of
environment keys. It never prints token values. A read-only audit on one Windows
checkout found DSH and Codex already using the absolute
`<repo>/.venv/Scripts/gismap-mcp.exe` with `GISMAP_BACKEND`, `PYTHONUTF8` and
`PYTHONIOENCODING`; Cursor, Claude Desktop and Antigravity were not installed
there. Treat that as an example, not a requirement: the audit on your machine is
the source of truth.

---

| Task | Skill |
| --- | --- |
| Buffer / clip / overlay / join / KDE / zonal stats | `gis-spatial-analysis` |
| Generic thematic map or custom lab layout | `gis-cartography-layout` |
| Nature / Science figure | `gis-journal-nature-science` |
| Elsevier / AGU remote-sensing figure | `gis-journal-elsevier-agu` |
| Chinese core journal / surveying standard | `gis-china-standards` |
| Visual polish loop on an exported PNG | `gis-multimodal-critique` |

---

## Antigravity

Antigravity reads the plugin bundle in `plugin/`. Copy the bundle into your
Antigravity plugins directory (or open the repo as the workspace) and enable
**GISMap**:

1. Install the server and make `gismap-mcp` available on Antigravity's PATH.
2. Copy `plugin/` to the client's `gismap` plugin folder (on Windows,
   `%USERPROFILE%\.antigravity\plugins\gismap\`).
3. Enable the plugin. `plugin/mcp_config.json` launches `gismap-mcp`.
4. Select a skill from the six in `plugin/skills/`, or let the client match by
   description.

`plugin/plugin.json` declares `name: gismap`, `version: 0.1.0`, the logo, six
skills and three suggested prompts.

If you prefer a manual MCP entry:

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/bin/gismap-mcp",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

---

## Codex CLI

Add an MCP server to your Codex config (`~/.codex/config.toml`):

```toml
[mcp_servers.gismap]
command = "<repo>/.venv/bin/gismap-mcp"
args = []
# Cold start includes a real PyQGIS worker; do not cut it off too early.
startup_timeout_sec = 60

[mcp_servers.gismap.env]
PYTHONUTF8 = "1"
PYTHONIOENCODING = "utf-8"
```

Then ask Codex:

> Use the gis-spatial-analysis skill: inspect `data/study_area.shp`, reproject
> to CGCS2000, buffer 1 km, and verify the output.

To expose the skills, add `plugin/rules/AGENTS.md` to your project instructions
and reference `plugin/skills/<name>/SKILL.md` in the task.

---

## DSH (DeepSeek Harness)

Create `~/.dsh/mcp.json` (or merge into your existing config):

```json
{
  "mcpServers": {
    "gismap": {
      "type": "stdio",
      "command": "<repo>/.venv/bin/gismap-mcp",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

Restart DSH and verify the tool list shows 17 tools starting with
`check_qgis_environment`. Then run
`python scripts/phase12_examples.py --cases env --out-dir <work>/phase12_env`
and read the `clients` section of `phase12_report.json`; it names the config
files DSH found without printing any secret value.

---

## Claude Desktop

Edit `claude_desktop_config.json` (Settings -> Developer -> Edit Config):

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/bin/gismap-mcp",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

Restart Claude Desktop. In a chat, ask it to run `check_qgis_environment`, then
paste a skill body or say "use the gis-china-standards skill".

---

## Claude Code

```bash
claude mcp add gismap -- "<repo>/.venv/bin/gismap-mcp"
```

Or project-local `.mcp.json`:

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/bin/gismap-mcp",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

Add `plugin/rules/AGENTS.md` as project memory so the CRS guard and
no-overwrite rules are always on.

---

## Cursor

Create `.cursor/mcp.json` in the project (or Cursor Settings -> MCP):

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/bin/gismap-mcp",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

Open a new Agent chat; the 17 tools appear under MCP. For skills, add
`plugin/rules/AGENTS.md` to `.cursor/rules/` and reference the skill files in
your prompt.

---

## Desktop-live mode (optional)

To let the AI drive the QGIS window you already have open, follow the
[GISMap Desktop Bridge setup guide](../qgis_desktop_plugin/README.md) for Windows,
macOS, or Linux. Then add `GISMAP_BACKEND=auto` to the env block
of any snippet above and restart the client:

```json
"env": {
  "PYTHONUTF8": "1",
  "PYTHONIOENCODING": "utf-8",
  "GISMAP_BACKEND": "auto"
}
```

- `auto` uses the live window while QGIS is open and silently falls back to the
  headless worker when it is closed.
- `desktop` requires the bridge; every tool returns a structured
  `BRIDGE_UNAVAILABLE` / `BRIDGE_TIMEOUT` error if QGIS or the plugin is not
  running.
- The plugin advertises itself in `~/.gismap/bridge.json` (override with
  `GISMAP_BRIDGE_STATE_FILE`). `GISMAP_BRIDGE_HOST`/`_PORT`/`_TOKEN` override
  discovery only for unusual setups.
- The 17 tools and their results do not change between modes. Full contract:
  [desktop-bridge.md](desktop-bridge.md).

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `QGIS_ENVIRONMENT_ERROR` | Set `GISMAP_QGIS_ROOT` to the QGIS install root, macOS app bundle, or Conda environment prefix. |
| Chinese labels render as boxes | Install Microsoft YaHei / SimHei / Noto Sans CJK SC; re-run `check_qgis_environment`. |
| Custom preset not visible | Restart the client after changing `GISMAP_PRESETS_DIR`; the worker snapshots env at spawn. |
| PDF text not selectable | Keep `pdf_vector_text=True` (default); QGIS 3.44 otherwise flattens text to outlines. |
| `OUTPUT_OVERLAPS_INPUT` | Choose a new output directory; raw data is never overwritten. |
| Buffer silently wrong | The CRS guard blocks geographic CRS; pass `auto_reproject=True` or reproject first. |
| `BRIDGE_UNAVAILABLE` | QGIS is closed or the Desktop Bridge plugin is disabled. Start QGIS, or use `GISMAP_BACKEND=auto`/`headless`. |
| `BRIDGE_UNAUTHORIZED` | Stale discovery token (QGIS restarted) or `GISMAP_BRIDGE_TOKEN` points at an old value; remove the override or restart QGIS. |
| `BRIDGE_TIMEOUT` | Long QGIS action or a modal dialog blocking the GUI thread; close the dialog or raise `GISMAP_WORKER_TIMEOUT`. |
| `INVALID_BACKEND_MODE` | `GISMAP_BACKEND` must be `headless`, `desktop`, `desktop-live` or `auto`. |
| Client shows an old version or stale tool descriptions | Restart the client after installing; the backend and stdio process are cached for the session. |
| `Metadata-Version` / `pip show` reports an old version | Re-run `pip install -e ".[dev]"` so the editable metadata is regenerated; this does not change tool behaviour. |
| `PermissionError: [WinError 5]` in pytest temp directories | Run the tests from a normal developer shell or use a pre-created writable pytest base directory; see the environment note above. |
| First tool call times out while QGIS starts | Raise the client's startup timeout (Codex: `startup_timeout_sec = 60`) and `GISMAP_WORKER_STARTUP_TIMEOUT`; the first call initializes QGIS. |
| `QGIS_ENVIRONMENT_ERROR` after moving the checkout | The client still points at the old venv path; update the command in the client config and restart. |
| Analysis reports `OUTPUT_DIR_NOT_EMPTY` | `gismap:analysis` requires a fresh empty `output_dir`; create a new one per run. |
| `review_required=true` but `ok=true` | Read `layout_review` / `delivery.quality.checks`; China map compliance (`CHINA_MAP_COMPLIANCE`) or a map-review flag is a human check, not an analysis failure. |

See [agent.md](../agent.md) for the full ISSUE-XXX history.
