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
`check_qgis_environment`.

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

See [agent.md](../agent.md) for the full ISSUE-XXX history.
