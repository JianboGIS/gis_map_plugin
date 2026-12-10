# GISMap Desktop Bridge

Copy the `gismap_bridge` directory into the active QGIS profile's `python/plugins` directory. To find the active profile, choose **Settings → User Profiles → Open Active Profile Folder**. The usual locations for the default QGIS 3 profile are:

| Platform | Plugin directory |
| --- | --- |
| Windows | `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\gismap_bridge` |
| macOS | `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/gismap_bridge` |
| Linux | `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/gismap_bridge` |

On macOS or Linux, you can symlink the plugin directory to your checkout.
Replace `<repo>` with the absolute checkout path. Adjust the destination if
you use a profile other than `default`.

```bash
case "$(uname -s)" in
  Darwin) data_dir="$HOME/Library/Application Support" ;;
  Linux)  data_dir="${XDG_DATA_HOME:-$HOME/.local/share}" ;;
esac
plugins_dir="$data_dir/QGIS/QGIS3/profiles/default/python/plugins"
mkdir -p "$plugins_dir"
ln -s "<repo>/qgis_desktop_plugin/gismap_bridge" "$plugins_dir/gismap_bridge"
```

Enable **GISMap Desktop Bridge** in **Plugins → Manage and Install Plugins**, then choose **GISMap Bridge → Start Bridge** from the Plugins menu. To start the bridge when QGIS loads the plugin, set `GISMAP_BRIDGE_AUTOSTART=1` before launching QGIS.

Run the GISMap MCP server with `GISMAP_BACKEND=desktop` to use the bridge, or `GISMAP_BACKEND=auto` to use it when available. Both read the connection details and bearer token from `~/.gismap/bridge.json`. If you set `GISMAP_BRIDGE_STATE_FILE`, give QGIS and MCP the same path. Stopping the plugin removes its discovery file. See the [client setup guide](../docs/client-setup.md) for the MCP command on each platform.

The plugin uses QGIS's bundled Python. To enable the GISMap M1/M2/M3 worker actions, add this repository's `src` directory to QGIS's `PYTHONPATH`. If your QGIS launcher resets that variable, run the following in the QGIS Python Console with the path to your checkout:

```python
import sys
sys.path.insert(0, "<repo>/src")
```

Layout creation and export use a separate QGIS worker process to protect the open project. For a custom QGIS install, set `GISMAP_QGIS_ROOT` in the QGIS environment to the Windows installation root, macOS app bundle, or Conda environment prefix. See the [quick start](../README.md#1-install-the-mcp-server) for QGIS installation and discovery on each platform.

The bridge binds to loopback by default at `127.0.0.1:18765` and requires a bearer token for RPC calls. Keep the discovery file private. Use **Bridge Status / Copy Token** if you need the token for a manual request. Keep the bridge on loopback because its HTTP transport sends credentials and data without encryption.
