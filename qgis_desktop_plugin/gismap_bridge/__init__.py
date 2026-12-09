"""QGIS plugin entry point."""

PLUGIN_VERSION = "0.1.0"


def classFactory(iface):
    from .plugin import GISMapBridgePlugin

    return GISMapBridgePlugin(iface)
