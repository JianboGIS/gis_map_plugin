"""End-to-end interoperability tests between DesktopBridgeBackend and BridgeHTTPServer.

Exercises the real MCP client backend (``src/gismap_mcp/backends/desktop.py``)
against the real QGIS Desktop plugin HTTP server
(``qgis_desktop_plugin/gismap_bridge/bridge_server.py`` + ``actions.py``) over
live localhost HTTP, with zero mocks on the transport, discovery, auth, or
JSON-RPC layers.
"""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.backends.desktop import (
    DesktopBridgeBackend,
    HybridQGISBackend,
    create_backend,
)
from gismap_mcp.server import create_server

PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "qgis_desktop_plugin"
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from gismap_bridge.actions import DesktopActionRouter  # noqa: E402
from gismap_bridge.bridge_server import BridgeConfig, BridgeHTTPServer  # noqa: E402


# ---------------------------------------------------------------------------
# Minimal in-memory QGIS desktop stub (same shape as real PyQGIS objects)
# ---------------------------------------------------------------------------
class _FakeCRS:
    def __init__(self, authid: str = "EPSG:4326") -> None:
        self._authid = authid

    def authid(self) -> str:
        return self._authid

    def isValid(self) -> bool:
        return bool(self._authid) and self._authid.startswith("EPSG:")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _FakeCRS) and self._authid == other._authid


class _FakeRect:
    def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
        self._coords = (float(xmin), float(ymin), float(xmax), float(ymax))

    def xMinimum(self) -> float:
        return self._coords[0]

    def yMinimum(self) -> float:
        return self._coords[1]

    def xMaximum(self) -> float:
        return self._coords[2]

    def yMaximum(self) -> float:
        return self._coords[3]


class _FakeLayer:
    _seq = 0

    def __init__(self, source: str, name: str, provider: str) -> None:
        type(self)._seq += 1
        self._id = f"layer_{type(self)._seq}"
        self._source = source
        self._name = name
        self._provider = provider
        self._crs = _FakeCRS("EPSG:4326")
        self._extent = _FakeRect(100.0, 20.0, 120.0, 40.0)
        self.applied_styles: list[str] = []

    def id(self) -> str:
        return self._id

    def name(self) -> str:
        return self._name

    def source(self) -> str:
        return self._source

    def crs(self) -> _FakeCRS:
        return self._crs

    def extent(self) -> _FakeRect:
        return self._extent

    def isValid(self) -> bool:
        return Path(self._source).is_file()

    def loadNamedStyle(self, path: str) -> tuple[str, bool]:
        self.applied_styles.append(path)
        return ("", True)


class _FakeVectorLayer(_FakeLayer):
    def isValid(self) -> bool:
        return super().isValid() and Path(self._source).suffix.lower() != ".tif"


class _FakeRasterLayer(_FakeLayer):
    def isValid(self) -> bool:
        return super().isValid() and Path(self._source).suffix.lower() == ".tif"


class _FakeNode:
    def __init__(self, visible: bool = True) -> None:
        self._visible = visible

    def isVisible(self) -> bool:
        return self._visible


class _FakeLayerTreeRoot:
    def __init__(self, layers: dict[str, _FakeLayer]) -> None:
        self._layers = layers

    def findLayer(self, layer_id: str) -> _FakeNode | None:
        return _FakeNode(True) if layer_id in self._layers else None


class _FakeLayoutManager:
    def __init__(self) -> None:
        self.layouts: dict[str, object] = {"fig1": object()}

    def layoutByName(self, name: str) -> object | None:
        return self.layouts.get(name)


class _FakeProject:
    _instance: "_FakeProject | None" = None

    def __init__(self) -> None:
        self._file_name = "initial.qgz"
        self._crs = _FakeCRS("EPSG:4326")
        self._layers: dict[str, _FakeLayer] = {}
        self._layouts = _FakeLayoutManager()

    @classmethod
    def instance(cls) -> "_FakeProject":
        assert cls._instance is not None
        return cls._instance

    def fileName(self) -> str:
        return self._file_name

    def crs(self) -> _FakeCRS:
        return self._crs

    def mapLayers(self) -> dict[str, _FakeLayer]:
        return dict(self._layers)

    def mapLayer(self, layer_id: str) -> _FakeLayer | None:
        return self._layers.get(layer_id)

    def mapLayersByName(self, name: str) -> list[_FakeLayer]:
        return [layer for layer in self._layers.values() if layer.name() == name]

    def layerTreeRoot(self) -> _FakeLayerTreeRoot:
        return _FakeLayerTreeRoot(self._layers)

    def addMapLayer(self, layer: _FakeLayer) -> _FakeLayer:
        self._layers[layer.id()] = layer
        return layer

    def removeMapLayer(self, layer_id: str) -> None:
        self._layers.pop(layer_id, None)

    def layoutManager(self) -> _FakeLayoutManager:
        return self._layouts

    def read(self, path: str) -> bool:
        if not Path(path).is_file():
            return False
        self._file_name = str(path)
        return True


class _FakeMapSettings:
    def __init__(self, crs: _FakeCRS) -> None:
        self._crs = crs

    def destinationCrs(self) -> _FakeCRS:
        return self._crs


class _FakeCanvas:
    def __init__(self, project: _FakeProject) -> None:
        self._project = project
        self._extent = _FakeRect(73.0, 18.0, 135.0, 54.0)
        self._scale = 5000000.0
        self.refresh_count = 0

    def layers(self) -> list[_FakeLayer]:
        return list(self._project.mapLayers().values())

    def extent(self) -> _FakeRect:
        return self._extent

    def scale(self) -> float:
        return self._scale

    def mapSettings(self) -> _FakeMapSettings:
        return _FakeMapSettings(self._project.crs())

    def setExtent(self, rect: _FakeRect) -> None:
        self._extent = rect

    def zoomToFeatureExtent(self, rect: _FakeRect) -> None:
        self._extent = rect

    def zoomToFullExtent(self) -> None:
        self._extent = _FakeRect(-180.0, -90.0, 180.0, 90.0)

    def refresh(self) -> None:
        self.refresh_count += 1


class _FakeIface:
    def __init__(self, canvas: _FakeCanvas) -> None:
        self._canvas = canvas
        self.opened_layouts: list[object] = []

    def mapCanvas(self) -> _FakeCanvas:
        return self._canvas

    def openLayoutDesigner(self, layout: object) -> None:
        self.opened_layouts.append(layout)


class _FakeHeadlessBackend(QGISBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((action, params))
        if action == "check_environment":
            return {
                "qgis_version": "3.44.15-Headless",
                "processing_algorithm_count": 440,
            }
        return {"source": "headless", "action": action, "params": params}

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def live_bridge_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Spin up a real BridgeHTTPServer backed by an in-memory QGIS desktop stub."""

    project = _FakeProject()
    _FakeProject._instance = project
    canvas = _FakeCanvas(project)
    iface = _FakeIface(canvas)

    fake_core = types.ModuleType("qgis.core")
    fake_core.Qgis = types.SimpleNamespace(QGIS_VERSION="3.44.15-DesktopStub")
    fake_core.QgsProject = _FakeProject
    fake_core.QgsVectorLayer = _FakeVectorLayer
    fake_core.QgsRasterLayer = _FakeRasterLayer
    fake_core.QgsRectangle = _FakeRect
    fake_core.QgsCoordinateReferenceSystem = _FakeCRS
    fake_qgis = types.ModuleType("qgis")
    fake_qgis.core = fake_core
    monkeypatch.setitem(sys.modules, "qgis", fake_qgis)
    monkeypatch.setitem(sys.modules, "qgis.core", fake_core)

    invoker_calls: list[int] = []

    def tracking_invoker(fn):
        invoker_calls.append(threading.get_ident())
        return fn()

    def fake_check_env(_params: dict[str, Any]) -> dict[str, Any]:
        return {
            "qgis_version": "3.44.15-DesktopStub",
            "processing_algorithm_count": 440,
            "chinese_fonts": ["Microsoft YaHei"],
        }

    def fake_buffer(params: dict[str, Any]) -> dict[str, Any]:
        out = Path(params["output_path"])
        out.write_text(
            '{"type": "FeatureCollection", "features": []}', encoding="utf-8"
        )
        return {"output_path": str(out), "feature_count": 1}

    router = DesktopActionRouter(
        iface=iface,
        worker_actions={
            "check_environment": fake_check_env,
            "buffer_layer": fake_buffer,
        },
    )

    state_file = tmp_path / "bridge.json"
    server = BridgeHTTPServer(
        BridgeConfig(
            host="127.0.0.1",
            port=0,
            state_file=state_file,
            qgis_version="3.44.15-DesktopStub",
        ),
        router=router,
        main_thread_invoker=tracking_invoker,
    )
    server.start()
    try:
        yield {
            "server": server,
            "state_file": state_file,
            "project": project,
            "canvas": canvas,
            "iface": iface,
            "invoker_calls": invoker_calls,
            "tmp_path": tmp_path,
        }
    finally:
        server.stop()


def test_e2e_discovery_auth_and_desktop_actions(
    live_bridge_env, monkeypatch: pytest.MonkeyPatch
):
    """Real DesktopBridgeBackend auto-discovers and drives real BridgeHTTPServer."""

    state_file: Path = live_bridge_env["state_file"]
    tmp_path: Path = live_bridge_env["tmp_path"]
    invoker_calls: list[int] = live_bridge_env["invoker_calls"]

    # Even with a broken HTTP_PROXY configured, loopback bypass keeps bridge working.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("GISMAP_BRIDGE_HOST", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_PORT", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_TOKEN", raising=False)

    layer_file = tmp_path / "cities.geojson"
    layer_file.write_text(
        '{"type": "FeatureCollection", "features": []}', encoding="utf-8"
    )
    style_file = tmp_path / "cities.qml"
    style_file.write_text("<qgis/>", encoding="utf-8")
    project_file = tmp_path / "study.qgz"
    project_file.write_bytes(b"PK\x03\x04")

    with DesktopBridgeBackend(state_file=state_file) as client:
        assert client.is_available() is True
        health = client.health_check()
        assert health["ok"] is True
        assert health["mode"] == "desktop"
        assert "token" not in health

        pong = client.execute("ping", {})
        assert pong["pong"] is True
        assert pong["mode"] == "desktop"

        env = client.execute("check_environment", {})
        assert env["backend_mode"] == "desktop"
        assert env["qgis_version"] == "3.44.15-DesktopStub"

        # Convenience wrapper sends layer_path; server accepts both path and layer_path.
        synced = client.desktop_sync_layer(
            str(layer_file), name="Cities", style_path=str(style_file), zoom_to=True
        )
        assert synced["name"] == "Cities"
        assert synced["type"] == "vector"
        assert synced["zoomed"] is True

        state = client.desktop_get_state()
        assert len(state["layers"]) == 1
        assert state["layers"][0]["name"] == "Cities"

        zoomed = client.desktop_zoom_to([105.0, 25.0, 115.0, 35.0])
        assert zoomed["zoomed"] is True
        assert zoomed["extent"] == [105.0, 25.0, 115.0, 35.0]

        refreshed = client.desktop_refresh_canvas(layout_name="fig1")
        assert refreshed["refreshed"] is True
        assert refreshed["layout_opened"] is True

        # Convenience wrapper sends project_path; server accepts both path and
        # project_path.
        loaded = client.desktop_load_project(str(project_file))
        assert loaded["loaded"] is True
        assert loaded["project_path"] == str(project_file.resolve())

        # Delegated worker action with sync_to_canvas adds output directly to live
        # project.
        buffered_out = tmp_path / "buffered.geojson"
        buffered = client.execute(
            "buffer_layer",
            {"output_path": str(buffered_out), "sync_to_canvas": True},
        )
        assert buffered["output_path"] == str(buffered_out)
        assert len(buffered["synced_layers"]) == 1
        assert len(live_bridge_env["project"].mapLayers()) == 2

        with pytest.raises(BackendError) as exc_info:
            client.execute("no_such_action", {})
        assert exc_info.value.code == "UNKNOWN_ACTION"

    # Every RPC action executed through the Qt main-thread invoker.
    assert len(invoker_calls) >= 8


def test_e2e_wrong_token_rejected_with_bridge_unauthorized(live_bridge_env):
    server: BridgeHTTPServer = live_bridge_env["server"]
    with DesktopBridgeBackend(
        host="127.0.0.1",
        port=server.actual_port,
        token="definitely-wrong-token",
        auto_discover=False,
    ) as client:
        for _ in range(20):
            with pytest.raises(BackendError) as exc_info:
                client.execute("ping", {})
            assert exc_info.value.code == "BRIDGE_UNAUTHORIZED"
        assert not live_bridge_env["invoker_calls"]


def test_e2e_hybrid_auto_uses_desktop_then_falls_back_when_stopped(live_bridge_env):
    server: BridgeHTTPServer = live_bridge_env["server"]
    state_file: Path = live_bridge_env["state_file"]
    headless = _FakeHeadlessBackend()

    with HybridQGISBackend(
        desktop_factory=lambda: DesktopBridgeBackend(
            state_file=state_file,
            health_timeout=0.5,
            timeout=2.0,
        ),
        headless_factory=lambda: headless,
    ) as backend:
        # While live desktop plugin is running -> routes to DesktopBridgeBackend.
        env_live = backend.execute("check_environment", {})
        assert env_live["backend_mode"] == "desktop"
        assert env_live["qgis_version"] == "3.44.15-DesktopStub"
        assert headless.calls == []

        # Stop QGIS Desktop plugin -> discovery file removed and port closed ->
        # falls back!
        server.stop()
        assert not state_file.exists()

        env_fallback = backend.execute("check_environment", {})
        assert env_fallback["backend_mode"] == "headless"
        assert env_fallback["desktop_bridge_available"] is False
        assert env_fallback["qgis_version"] == "3.44.15-Headless"
        assert len(headless.calls) == 1


def test_e2e_mcp_server_in_desktop_mode_serves_tool_over_bridge(
    live_bridge_env, monkeypatch: pytest.MonkeyPatch
):
    """create_server() with GISMAP_BACKEND=desktop serves check_qgis_environment
    via real HTTP bridge."""

    state_file: Path = live_bridge_env["state_file"]
    monkeypatch.setenv("GISMAP_BACKEND", "desktop")
    monkeypatch.setenv("GISMAP_BRIDGE_STATE_FILE", str(state_file))
    monkeypatch.delenv("GISMAP_BRIDGE_HOST", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_PORT", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_TOKEN", raising=False)

    mcp_server = create_server()
    tool_names = {t.name for t in mcp_server._tool_manager.list_tools()}
    assert len(tool_names) == 17

    result = mcp_server._tool_manager.get_tool("check_qgis_environment").fn()
    assert result["ok"] is True
    assert result["backend_mode"] == "desktop"
    assert result["qgis_version"] == "3.44.15-DesktopStub"
    assert isinstance(
        create_backend("desktop", state_file=state_file), DesktopBridgeBackend
    )
