"""QGIS plugin lifecycle and menu actions."""

from __future__ import annotations

import logging
import os

from .actions import DesktopActionRouter, _qgis_version
from .bridge_server import BridgeConfig, BridgeHTTPServer, QtMainThreadInvoker

LOGGER = logging.getLogger("gismap_bridge")
MENU = "GISMap Bridge"


class GISMapBridgePlugin:
    def __init__(self, iface, *, main_thread_invoker=None):
        self.iface = iface
        self.server = None
        self._injected_invoker = main_thread_invoker
        self._qt_invoker = None
        self._actions = []

    def initGui(self):
        if self._actions:
            return
        try:
            from qgis.PyQt.QtWidgets import QAction
        except ImportError:
            try:
                from qgis.PyQt.QtGui import QAction
            except ImportError:
                QAction = None
        if QAction is not None:
            for label, callback in (
                ("Start Bridge", self.start_bridge),
                ("Stop Bridge", self.stop_bridge),
                ("Bridge Status / Copy Token", self.show_status),
            ):
                action = QAction(label, self.iface.mainWindow())
                action.triggered.connect(
                    lambda checked=False, callback=callback: callback()
                )
                self.iface.addPluginToMenu(MENU, action)
                self.iface.addToolBarIcon(action)
                self._actions.append(action)

        if os.environ.get("GISMAP_BRIDGE_AUTOSTART") == "1":
            self.start_bridge()

    def start_bridge(self):
        if self.server is not None and self.server.is_running:
            return self.server
        qt_invoker = None
        try:
            invoker = self._injected_invoker
            if invoker is None:
                qt_invoker = invoker = QtMainThreadInvoker()
            config = BridgeConfig(qgis_version=_qgis_version())
            server = BridgeHTTPServer(
                config,
                DesktopActionRouter(self.iface, reuse_isolated_worker=True),
                invoker,
            )
            server.start()
        except Exception as exc:
            if qt_invoker is not None:
                qt_invoker.close()
            LOGGER.exception("Could not start the GISMap bridge")
            self._notify(f"Could not start the bridge. {exc}", warning=True)
            return None
        self.server = server
        self._qt_invoker = qt_invoker
        self._notify(f"Bridge listening on port {server.actual_port}")
        return server

    def stop_bridge(self):
        if self.server is None:
            return
        server, self.server = self.server, None
        try:
            if self._qt_invoker is not None:
                self._qt_invoker.close()
                self._qt_invoker = None
            server.stop()
        except Exception as exc:
            LOGGER.exception("Could not stop the GISMap bridge cleanly")
            self._notify(f"Could not stop the bridge cleanly. {exc}", warning=True)
        else:
            self._notify("Bridge stopped")

    def show_status(self):
        server = self.server
        if server is None or not server.is_running:
            self._notify("Bridge is stopped")
            return
        status = f"Bridge listening on port {server.actual_port}"
        try:
            from qgis.PyQt.QtWidgets import QApplication
        except ImportError:
            pass
        else:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(server.token)
                status += ". Bearer token copied to clipboard."
        self._notify(status)

    def _notify(self, message, *, warning=False):
        message_bar = getattr(self.iface, "messageBar", None)
        if message_bar is not None:
            bar = message_bar()
            if bar is not None:
                callback = bar.pushWarning if warning else bar.pushMessage
                callback(MENU, message)

    def unload(self):
        self.stop_bridge()
        for action in self._actions:
            self.iface.removePluginMenu(MENU, action)
            self.iface.removeToolBarIcon(action)
            action.deleteLater()
        self._actions.clear()
