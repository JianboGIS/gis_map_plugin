# QGIS Desktop Bridge (Phase 2)

GISMap normally runs QGIS headlessly in a background PyQGIS worker. The
**Desktop Bridge** lets the same MCP server drive a QGIS Desktop window that the
user already has open: layers are added to the live project, the canvas zooms
and refreshes, and the user can edit the result immediately.

The MCP tool contract does not change. Both execution paths implement
`QGISBackend.execute(action, params)`, so the 17 tools, their schemas and their
result shapes are identical in headless and desktop-live mode.

| Mode | `GISMAP_BACKEND` | Executes in | Use when |
| --- | --- | --- | --- |
| Headless (default) | `headless` or unset | Private PyQGIS worker process | Batch analysis, CI, exports, or no QGIS window is open |
| Desktop live | `desktop` / `desktop-live` | The opened QGIS Desktop plugin | You want to see and edit each step in QGIS |
| Auto | `auto` | Bridge when healthy, otherwise headless | Daily use: live editing when QGIS is open, never blocked when it is not |

The bridge is a **loopback-only HTTP/JSON-RPC endpoint** served by the companion
QGIS plugin. This document is the frozen v1.0 contract that both sides
implement:

- MCP server client: `src/gismap_mcp/backends/desktop.py`
- Shared wire helpers: `src/gismap_mcp/backends/bridge_protocol.py`
- Contract tests: `tests/test_desktop_bridge.py`

---

## 1. Architecture

```text
AI client (Antigravity / Codex / DSH / Claude / Cursor)
        │  MCP over stdio (17 tools, unchanged)
        ▼
gismap-mcp (normal Python venv)
        │  QGISBackend.execute(action, params)
        ├── headless ──► PyQGIS worker subprocess (stdin/stdout JSON-RPC)
        └── desktop-live ──► HTTP 127.0.0.1:<port> ──► QGIS Desktop plugin
                                                        │ GUI thread
                                                        ▼
                                                   QGIS project, canvas,
                                                   layouts and Processing
```

The desktop plugin starts the endpoint when QGIS starts, writes a discovery
file, and stops the endpoint when the plugin is unloaded. The MCP server
discovers it lazily and never needs to be reconfigured when QGIS restarts on a
new port.

---

## 2. Enabling desktop-live mode

1. Install/enable the **GISMap Desktop Bridge** plugin in QGIS 3.28+.
2. Start QGIS. The plugin listens on `127.0.0.1:18765` by default and writes
   `~/.gismap/bridge.json`.
3. Configure the MCP client environment and restart it:

```json
{
  "mcpServers": {
    "gismap": {
      "command": "gismap-mcp",
      "args": [],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "GISMAP_BACKEND": "auto"
      }
    }
  }
}
```

`auto` is recommended. With `desktop` the server never falls back: if QGIS is
closed, every tool returns a structured `BRIDGE_UNAVAILABLE` error instead of
silently running out of sight.

Verify with `check_qgis_environment`: the reply contains the live QGIS version
and the Processing algorithm count. In `auto` mode it also adds
`backend_mode: "desktop"` or `"headless"`; in strict `desktop` mode the plugin
reports `mode: "desktop"` itself.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `GISMAP_BACKEND` | `headless` | `headless`, `desktop`, `desktop-live` or `auto`. Case-insensitive; `_` and `-` are equivalent. |
| `GISMAP_BRIDGE_HOST` | `127.0.0.1` | Bridge host. Non-loopback values are rejected unless `GISMAP_BRIDGE_ALLOW_REMOTE=1`. |
| `GISMAP_BRIDGE_PORT` | `18765` | Bridge TCP port. |
| `GISMAP_BRIDGE_TOKEN` | from discovery file | Bearer token. Overrides the token in the discovery file. |
| `GISMAP_BRIDGE_STATE_FILE` | `~/.gismap/bridge.json` | Discovery file written by the plugin. |
| `GISMAP_BRIDGE_ALLOW_REMOTE` | unset | Set to `1` to allow a non-loopback `GISMAP_BRIDGE_HOST`. This weakens the security model; keep it unset. |
| `GISMAP_WORKER_TIMEOUT` | `300` | Request timeout in seconds, shared by the headless worker and the bridge. |
| `GISMAP_WORKER_STARTUP_TIMEOUT` | `180` | Headless worker startup only. |

Configuration precedence is **explicit constructor arguments > environment >
discovery file**. Values taken from the discovery file stay reloadable: if a
request fails with `BRIDGE_UNAVAILABLE`, the client re-reads the file once, and
retries only if host, port or token changed (for example after a QGIS restart).
Locked values (explicit/env) are never overwritten by rediscovery.

`auto` semantics:

- Every tool call first probes `GET /health`.
- Only `BRIDGE_UNAVAILABLE`, `BRIDGE_TIMEOUT` and `BRIDGE_PROTOCOL_ERROR` route
  to the headless worker.
- `BRIDGE_UNAUTHORIZED` and domain/action errors are always surfaced. A wrong
  token is a configuration bug, not a reason to run somewhere else.
- If the bridge dies mid-request with `BRIDGE_UNAVAILABLE`, that one call is
  re-run headlessly and later calls probe the bridge again.

---

## 3. Discovery file

Written by the plugin after it starts listening, removed on unload. The client
only relies on `host`, `port` and `token`; the rest is diagnostic and may be
shown in `check_qgis_environment`/logs.

```json
{
  "protocol_version": "1.0",
  "host": "127.0.0.1",
  "port": 18765,
  "token": "Gc3...urlsafe-32-bytes...",
  "pid": 12345,
  "qgis_version": "3.44.15-Solothurn",
  "plugin_version": "0.1.0",
  "started_at": "2026-12-09T13:30:00Z"
}
```

Requirements for the plugin:

- Write to the path from `GISMAP_BRIDGE_STATE_FILE` when set, otherwise
  `~/.gismap/bridge.json`. Create the directory if needed.
- Write atomically (temp file + `os.replace`) so the client never reads a
  half-written file. A corrupt/missing file is treated as "no bridge", never as
  an error.
- Restrict the file to the current user (`0600`); it contains the token.
- If port 18765 is busy, bind port 0 and advertise the real port. Do not require
  the user to set `GISMAP_BRIDGE_PORT` in that case, because an environment port
  overrides discovery.
- Only one QGIS instance may own the file. A second instance should refuse to
  start the bridge (or take over deliberately); last write wins otherwise, and
  the previous window's clients will receive `401`.

---

## 4. Wire protocol v1.0

- Transport: HTTP/1.1 over TCP, loopback only, UTF-8 JSON bodies.
- The client opens a fresh connection per request (no keep-alive reuse) and sets
  `Connection: close`. The plugin may close after every response.
- The client ignores system proxy settings for loopback traffic.
- Request headers: `Accept: application/json`; for `/rpc` also
  `Content-Type: application/json; charset=utf-8`; and
  `Authorization: Bearer <token>` whenever a token is configured.
- Bodies must be a single JSON object. `jsonrpc` is `"2.0"`.

### 4.1 `GET /health`

Cheap readiness probe. Reply `200` with a JSON object:

```json
{
  "ok": true,
  "protocol_version": "1.0",
  "mode": "desktop",
  "auth_required": true,
  "qgis_version": "3.44.15-Solothurn",
  "plugin_version": "0.1.0",
  "project_path": "D:/work/study.qgz",
  "project_title": "study",
  "pid": 12345,
  "capabilities": ["execute", "canvas", "layouts"],
  "queue_depth": 0
}
```

- `ok` is required and must be a boolean. `protocol_version` is required by this
  contract; the client currently returns it for diagnostics and future version
  gating.
- Authentication failures **must** use HTTP `401` with the error envelope below
  (a `200` body with `ok:false` is reported as `BRIDGE_UNAVAILABLE`, not as an
  auth error).
- Any other `4xx/5xx`, a non-JSON body, or `ok:false` makes the probe fail.
- If the plugin is loaded but QGIS is blocked by a modal dialog, returning
  `ok:false` with a reason is better than hanging; the client uses a 2 s health
  timeout by default.

### 4.2 `POST /rpc`

Request:

```json
{
  "jsonrpc": "2.0",
  "id": "3f0d9c2e6b1a4f8e9c7d5a2b1e0f4c6d",
  "action": "buffer_layer",
  "params": {"input_path": "D:/data/roads.gpkg", "distance_m": 1000}
}
```

Success (`200`):

```json
{
  "jsonrpc": "2.0",
  "id": "3f0d9c2e6b1a4f8e9c7d5a2b1e0f4c6d",
  "ok": true,
  "result": {"output_path": "D:/work/roads_buffer.gpkg", "feature_count": 42}
}
```

Failure (any status, usually `200` for domain errors):

```json
{
  "jsonrpc": "2.0",
  "id": "3f0d9c2e6b1a4f8e9c7d5a2b1e0f4c6d",
  "ok": false,
  "error": {
    "code": "GEOGRAPHIC_CRS_REQUIRES_PROJECTION",
    "message": "buffer distance needs a projected CRS",
    "details": {"recommendation": {"authid": "EPSG:4548"}}
  }
}
```

Server rules:

1. Echo the request `id` on success. The client rejects a success response with
   a different id as `BRIDGE_PROTOCOL_ERROR`.
2. On failures the id may be `null` (for example if the envelope itself was
   invalid); the structured error is passed through.
3. `result` must be a JSON object. Domain errors use the same codes as the
   headless worker (`INVALID_PARAMS`, `LAYER_NOT_FOUND`,
   `GEOGRAPHIC_CRS_REQUIRES_PROJECTION`, `OUTPUT_OVERLAPS_INPUT`, ...), so
   skills and clients behave identically in both modes.
4. Use HTTP `401` + the error envelope for a missing/wrong bearer token.
5. Unknown actions return `ok:false` with `code: "UNKNOWN_ACTION"` and the
   supported action list in `details`.
6. Never write anything except the JSON response body. Logs go to the QGIS
   message log / stderr, not to the HTTP response.

Client status handling:

| Response | Client result |
| --- | --- |
| `401` | `BRIDGE_UNAUTHORIZED` (`details.endpoint` = `/health` or `/rpc`) |
| `200` + `ok:true` + object `result` | Returned to the tool |
| any status + `ok:false` | `BackendError` with the server's `code`/`message`/`details` |
| non-`200` + `ok:true` | `BRIDGE_PROTOCOL_ERROR` |
| invalid JSON / missing `ok` / non-object `result` | `BRIDGE_PROTOCOL_ERROR` |
| connect failure / connection dropped | `BRIDGE_UNAVAILABLE` |
| read/connect timeout | `BRIDGE_TIMEOUT` |

`BRIDGE_TIMEOUT` vs `BRIDGE_UNAVAILABLE` on Windows is best-effort: a refused
loopback connect can surface as a timeout when a firewall or sandbox drops the
RST. Treat both as "bridge not running" when diagnosing.

### 4.3 Error codes

Client-side codes (frozen):

| Code | Meaning |
| --- | --- |
| `BRIDGE_UNAVAILABLE` | Nothing listening, connection dropped, or health reports down. |
| `BRIDGE_UNAUTHORIZED` | Missing/wrong bearer token (`401`). |
| `BRIDGE_TIMEOUT` | `GET /health` or `POST /rpc` exceeded its timeout. |
| `BRIDGE_PROTOCOL_ERROR` | Malformed HTTP/JSON envelope, wrong id, or a non-object result. |
| `BRIDGE_UNSAFE_HOST` | Non-loopback host without `GISMAP_BRIDGE_ALLOW_REMOTE=1`. |
| `BACKEND_CLOSED` | The backend was closed (server shutdown). |
| `INVALID_BACKEND_MODE` | `GISMAP_BACKEND` is not one of the supported modes. |

Server-side codes are passed through unchanged.

---

## 5. Actions

The action set and result shapes are exactly the headless worker's
(`src/gismap_mcp/qgis_worker/runner.py`), plus desktop-only controls.

### 5.1 Core actions (same as headless)

| Action | MCP tool | Notes |
| --- | --- | --- |
| `ping` | — | `{"pong": true}`; used by smoke tests. |
| `check_environment` | `check_qgis_environment` | Add `mode: "desktop"`, `project_path`, `project_title`, `plugin_version`. |
| `inspect_layer` | `inspect_layer` | `path`, `sample_limit`, `include_invalid_geometry_count`. |
| `reproject_layer`, `fix_geometries`, `buffer_layer`, `clip_layer`, `overlay_layers`, `spatial_join`, `kernel_density`, `zonal_statistics`, `raster_calculator` | matching tools | Parameters and results are defined by `server.py`; run Processing on the GUI thread. |
| `search_qgis_algorithms`, `run_qgis_algorithm` | matching tools | Use the live `QgsApplication.processingRegistry()`. |
| `list_cartography_presets`, `style_layer`, `create_map_layout`, `export_map` | matching tools | `export_map` should refresh the live layout before exporting. |
| `shutdown` | — | The server never sends it. If received, ignore it and reply `{"shutdown": false, "reason": "desktop mode keeps QGIS running"}`. Never call `QgsApplication.exitQgis()`. |

### 5.2 Desktop controls (Phase 2)

These are already implemented in `DesktopBridgeBackend` as convenience wrappers
(`desktop_get_state()`, `desktop_sync_layer()`, ...). They are intentionally not
separate MCP tools in v0.1 (17-tool budget); a future `desktop` tool or skill
can expose them without changing the protocol.

| Action | Params | Suggested result |
| --- | --- | --- |
| `desktop_get_state` | — | `{project_path, project_title, layer_count, layers: [{id, name, type, source, visible}], canvas: {extent, crs, scale}, layout_count}` |
| `desktop_sync_layer` | `layer_path`, `layer_name?`, `add_to_project?` (default true), `zoom_to?` (default false), `style_path?` | `{layer_id, added, zoomed, layer_count}` |
| `desktop_zoom_to` | `bbox` `[xmin, ymin, xmax, ymax]`, `crs?` (default project CRS), `margin?` (default 0.0) | `{extent, scale}` |
| `desktop_refresh_canvas` | — | `{refreshed: true, layer_count}` |
| `desktop_load_project` | `project_path`, `save_current?` (default true) | `{project_path, loaded}` |

All write outside the user's source data lives under the paths the caller
provides. Never overwrite an input dataset, exactly as in headless mode.

---

## 6. Plugin implementation checklist

The companion plugin lives in its own repository/worktree. Its server MUST:

1. Bind `127.0.0.1` only. Generate a fresh 32-byte urlsafe token per start and
   write the discovery file. Never log the token or put it in a URL.
2. Require `Authorization: Bearer <token>` on `/health` and `/rpc`
   (constant-time compare). Return `401` for missing/wrong tokens. Do not enable
   CORS and reject requests that carry an `Origin` header: no browser client is
   expected, and this blocks drive-by localhost requests from web pages.
3. Run the HTTP server on a background thread, but execute every PyQGIS action
   on the **Qt GUI thread**. A safe pattern is a thread-safe job queue drained by
   a GUI-thread `QTimer` (or `QMetaObject.invokeMethod` with
   `Qt.QueuedConnection`); the HTTP thread waits on a `Future` with a timeout.
4. Serialize actions. QGIS project/canvas/layout APIs are not thread-safe, and
   algorithms should not race each other. The MCP client already serializes per
   backend.
5. Reuse the headless action handlers where possible, **but do not call
   `runner._release_project()`**: it clears `QgsProject.instance()` after each
   action, which would wipe the user's open project. Remove only temporary
   layers created by the action. Never call `exitQgis()`.
6. Never modify or delete the user's raw datasets. Write analysis outputs to the
   requested `output_path`; save `.qgz` projects with relative datasources.
7. Refresh the canvas/layout after actions that add layers or change styles:
   `iface.mapCanvas().refresh()`, and refresh open layout designer windows.
8. Keep the GUI responsive enough for the health probe: do not block the GUI
   thread while the HTTP thread is waiting on a long closure if that would also
   block `GET /health` (which runs on the HTTP thread and may read cached state
   instead of the GUI thread).
9. On unload: stop accepting connections, close the socket, wait for the worker
   thread, and delete the discovery file only if it still advertises this
   instance (matching pid/port).
10. Use `check_environment` to report `mode: "desktop"` and the project path so
   the AI knows it is editing a live project.

### Minimal threading skeleton

```python
import queue, threading
from concurrent.futures import Future
from PyQt5.QtCore import QTimer
from qgis.utils import iface

class GuiDispatcher:
    """Run jobs on the Qt GUI thread; HTTP threads wait on a Future."""

    def __init__(self):
        self._jobs: queue.Queue = queue.Queue()
        self._timer = QTimer()
        self._timer.timeout.connect(self._drain)
        self._timer.start(20)  # 20 ms latency, negligible for tool calls

    def submit(self, action, params, timeout=120.0):
        future: Future = Future()
        self._jobs.put((action, params, future))
        return future.result(timeout=timeout)

    def _drain(self):
        while True:
            try:
                action, params, future = self._jobs.get_nowait()
            except queue.Empty:
                return
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(dispatch(action, params))  # PyQGIS here
                except BaseException as exc:  # forward structured errors
                    future.set_exception(exc)

iface is not None  # import only after QGIS is up
```

`dispatch(action, params)` is the plugin's equivalent of
`gismap_mcp.qgis_worker.runner._dispatch`; unknown actions raise with
`code="UNKNOWN_ACTION"` and `details["supported"]`.

---

## 7. Security model

- **Loopback + bearer token** are both required. Binding a LAN interface is
  never supported by the plugin; `GISMAP_BRIDGE_ALLOW_REMOTE` only relaxes the
  *client* check and exists for unusual SSH-tunnel setups.
- The token file is user-private. Rotate on every QGIS start; a stale token
  yields `BRIDGE_UNAUTHORIZED`, never a fallback.
- No CORS, no cookies, no unauthenticated write endpoints. A malicious web page
  must not be able to drive QGIS through `http://127.0.0.1`.
- All GIS data stays local. The bridge only listens on loopback and makes no
  outbound calls.

---

## 8. Compatibility and versioning

- `protocol_version` is `"1.0"` for this contract. Additive fields are allowed;
  removing/renaming a field or changing a status-code rule requires `"2.0"`.
- The client sends `params` objects from the 17 MCP tools. The plugin must not
  require extra wrapper fields.
- Unknown actions/parameters should fail with a structured error, not crash the
  HTTP thread.
- The MCP server's `close()` only drops the token and stops using the bridge; it
  does not send `shutdown`, so closing an AI client never closes QGIS.

---

## 9. Troubleshooting

| Symptom | Diagnosis / fix |
| --- | --- |
| `BRIDGE_UNAVAILABLE` in `desktop` mode | QGIS or the plugin is not running, or the discovery file is stale. Start QGIS, check the plugin log, confirm `~/.gismap/bridge.json` exists. |
| `BRIDGE_UNAUTHORIZED` | Token mismatch (stale discovery file, second QGIS instance, or `GISMAP_BRIDGE_TOKEN` set to an old value). Restart QGIS or unset the env override. |
| `BRIDGE_TIMEOUT` | The action is still running or QGIS is blocked by a modal dialog. Raise `GISMAP_WORKER_TIMEOUT` or close the dialog. |
| `BRIDGE_PROTOCOL_ERROR` | Plugin replies with HTML/an invalid envelope, a mismatched `id`, or a non-object `result`; check the plugin version and its log. |
| `BRIDGE_UNSAFE_HOST` | `GISMAP_BRIDGE_HOST` is not loopback. Use `127.0.0.1` or explicitly opt in with `GISMAP_BRIDGE_ALLOW_REMOTE=1`. |
| `INVALID_BACKEND_MODE` | Typo in `GISMAP_BACKEND`; valid values are `headless`, `desktop`, `desktop-live`, `auto`. |
| Tool works but QGIS canvas does not change | Plugin executed on a non-GUI thread or did not call `iface.mapCanvas().refresh()`; see checklist item 3/7. |
| `auto` keeps using headless | `/health` is failing; call `check_qgis_environment` and inspect `backend_mode`. Fix the bridge rather than assuming auto is broken. |

---

## 10. Testing

Contract tests use a real `ThreadingHTTPServer` on loopback with a fake QGIS
plugin, so no QGIS install is required:

```powershell
.venv/Scripts/pytest.exe tests/test_desktop_bridge.py -v
```

Manual smoke test with QGIS open:

```powershell
$env:GISMAP_BACKEND = "desktop"
@'
from gismap_mcp.backends.desktop import DesktopBridgeBackend
b = DesktopBridgeBackend()
print(b.health_check())
print(b.execute("ping", {}))
print(b.execute("check_environment", {}))
b.close()
'@ | .venv/Scripts/python.exe -
```
