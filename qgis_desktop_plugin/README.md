# GISMap Desktop Bridge

Copy the `gismap_bridge` directory into the active QGIS profile's `python/plugins` directory. To find the active profile, choose **Settings → User Profiles → Open Active Profile Folder**. The usual locations for the default QGIS 3 profile are:

| Platform | Plugin directory |
| --- | --- |
| Windows | `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\gismap_bridge` |
| macOS | `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/gismap_bridge` |
| Linux | `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/gismap_bridge` |

Enable **GISMap Desktop Bridge** in **Plugins → Manage and Install Plugins**, then choose **GISMap Bridge → Start Bridge** from the Plugins menu. To start the bridge when QGIS loads the plugin, set `GISMAP_BRIDGE_AUTOSTART=1` before launching QGIS.

Run the GISMap MCP server with `GISMAP_BACKEND=desktop` to use the bridge, or `GISMAP_BACKEND=auto` to use it when available. Both read the connection details and bearer token from `~/.gismap/bridge.json`. If you set `GISMAP_BRIDGE_STATE_FILE`, give QGIS and MCP the same path. Stopping the plugin removes its discovery file.

The plugin uses QGIS's bundled Python. To enable the GISMap M1/M2/M3 worker actions, add this repository's `src` directory to QGIS's `PYTHONPATH`. If your QGIS launcher resets that variable, run the following in the QGIS Python Console with the path to your checkout:

```python
import sys
sys.path.insert(0, r"C:\path\to\gis_map_plugin\src")
```

Layout creation and export use a separate QGIS worker process to protect the open project. If QGIS discovery needs a custom installation root, set `GISMAP_QGIS_ROOT` in the QGIS environment.

The bridge binds to loopback by default at `127.0.0.1:18765` and requires a bearer token for RPC calls. Keep the discovery file private. Use **Bridge Status / Copy Token** if you need the token for a manual request. Keep the bridge on loopback because its HTTP transport sends credentials and data without encryption.
