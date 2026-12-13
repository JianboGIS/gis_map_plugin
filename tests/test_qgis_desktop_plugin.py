"""QGIS desktop bridge contract tests with real HTTP and a fake desktop."""

from __future__ import annotations

import configparser
import json
import os
import queue
import re
import socket
import stat
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from qgis_desktop_plugin.gismap_bridge import PLUGIN_VERSION, classFactory
from qgis_desktop_plugin.gismap_bridge.actions import (
    DesktopActionRouter,
    _desktop_environment,
)
from qgis_desktop_plugin.gismap_bridge.bridge_server import (
    BridgeConfig,
    BridgeError,
    BridgeHTTPServer,
    QtMainThreadInvoker,
)

QGIS_VERSION = "3.44.15-Solothurn"


def http(server, method="GET", path="/health", body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.actual_port, timeout=5)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else None
    finally:
        connection.close()


def rpc(server, action, params=None):
    return http(
        server,
        "POST",
        "/rpc",
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "request-1",
                "action": action,
                "params": params if params is not None else {},
            }
        ),
        {"Content-Type": "application/json", "Authorization": f"Bearer {server.token}"},
    )


@pytest.fixture
def conf(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setenv("GISMAP_BRIDGE_PORT", "0")
    monkeypatch.setenv(
        "GISMAP_BRIDGE_STATE_FILE", str(tmp_path / "state" / "bridge.json")
    )
    monkeypatch.delenv("GISMAP_BRIDGE_ALLOW_REMOTE", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_TOKEN", raising=False)
    monkeypatch.delenv("GISMAP_BRIDGE_AUTOSTART", raising=False)
    return BridgeConfig(qgis_version=QGIS_VERSION)


@pytest.fixture
def server(conf):
    bridge = BridgeHTTPServer(conf, DesktopActionRouter(), lambda callback: callback())
    bridge.start()
    try:
        yield bridge
    finally:
        bridge.stop()


def test_metadata():
    path = (
        Path(__file__).resolve().parents[1]
        / "qgis_desktop_plugin"
        / "gismap_bridge"
        / "metadata.txt"
    )
    metadata = configparser.ConfigParser()
    metadata.read(path, encoding="utf-8")
    general = metadata["general"]
    expected = {
        "name": "GISMap Desktop Bridge",
        "qgisMinimumVersion": "3.28",
        "version": PLUGIN_VERSION,
        "author": "GISMap contributors",
        "category": "Plugins",
        "hasProcessingProvider": "no",
        "experimental": "False",
        "deprecated": "False",
        "repository": "https://github.com/JianboGIS/gis_map_plugin",
    }
    for key, value in expected.items():
        assert general[key] == value
    for key in ("description", "about", "email"):
        assert general[key].strip()


def test_headless_lifecycle(conf, monkeypatch):
    monkeypatch.setitem(sys.modules, "qgis", None)
    plugin = classFactory(SimpleNamespace())
    plugin._injected_invoker = lambda callback: callback()
    plugin.initGui()
    assert plugin.server is None
    server = plugin.start_bridge()
    assert server.is_running and server.state_path.is_file()
    assert plugin.start_bridge() is server
    plugin.stop_bridge()
    assert not server.is_running and not server.state_path.exists()

    monkeypatch.setenv("GISMAP_BRIDGE_AUTOSTART", "1")
    plugin.initGui()
    running = plugin.server
    assert running.is_running
    plugin.unload()
    assert not running.is_running and not running.state_path.exists()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.1", "::", "127.0.0.2"])
def test_loopback_guard(conf, host):
    conf.host = host
    server = BridgeHTTPServer(conf, None, lambda callback: callback())
    with pytest.raises(ValueError, match="loopback"):
        server.start()
    assert not server.state_path.exists()


def test_remote_override(conf, monkeypatch):
    monkeypatch.setenv("GISMAP_BRIDGE_ALLOW_REMOTE", "1")
    conf.host = "0.0.0.0"
    conf.allow_remote = BridgeConfig().allow_remote
    server = BridgeHTTPServer(conf, None, lambda callback: callback())
    try:
        server.start()
        assert http(server)[0] == 200
    finally:
        server.stop()


def test_discovery_and_health(server):
    state = json.loads(server.state_path.read_text(encoding="utf-8"))
    assert state == {
        "protocol_version": "1.0",
        "host": "127.0.0.1",
        "port": server.actual_port,
        "token": server.token,
        "pid": os.getpid(),
        "qgis_version": QGIS_VERSION,
        "plugin_version": PLUGIN_VERSION,
        "started_at": state["started_at"],
    }
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", state["started_at"])
    assert http(server) == (200, {
        "ok": True, "protocol_version": "1.0", "mode": "desktop", "auth_required": True,
        "qgis_version": QGIS_VERSION, "plugin_version": PLUGIN_VERSION,
    })
    server.stop()
    assert not server.state_path.exists()


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_restart_on_same_port(conf, host):
    if host == "::1":
        try:
            with socket.socket(socket.AF_INET6) as probe:
                probe.bind((host, 0))
        except OSError as exc:
            pytest.skip(f"IPv6 loopback is unavailable: {exc}")
    conf.host = host
    bridge = BridgeHTTPServer(conf, None, lambda callback: callback())
    try:
        bridge.start()
        port = bridge.actual_port
        # Let the server close first so its side can enter TIME_WAIT.
        with socket.create_connection((host, port), timeout=5) as client:
            client.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
            with client.makefile("rb") as response:
                assert response.read().startswith(b"HTTP/1.1 200")
        bridge.stop()
        conf.port = port
        bridge.start()
        assert bridge.actual_port == port
    finally:
        bridge.stop()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes required")
def test_discovery_mode_is_owner_only_even_with_restrictive_umask(conf):
    bridge = BridgeHTTPServer(conf, None, lambda callback: callback())
    bridge.state_path.parent.mkdir()
    try:
        previous_umask = os.umask(0o777)
        try:
            bridge.start()
        finally:
            os.umask(previous_umask)
        assert stat.S_IMODE(bridge.state_path.stat().st_mode) == 0o600
    finally:
        bridge.stop()


def test_discovery_cleanup_preserves_new_server(conf):
    first = BridgeHTTPServer(conf, None, lambda callback: callback())
    second = BridgeHTTPServer(conf, None, lambda callback: callback())
    try:
        first.start()
        second.start()
        first.stop()
        assert (
            json.loads(second.state_path.read_text(encoding="utf-8"))["token"]
            == second.token
        )
    finally:
        first.stop()
        second.stop()


def test_token_precedence(conf, monkeypatch):
    monkeypatch.setenv("GISMAP_BRIDGE_TOKEN", "from-env")
    assert BridgeHTTPServer(conf, None, lambda callback: callback()).token == "from-env"
    conf.token = "explicit"
    assert BridgeHTTPServer(conf, None, lambda callback: callback()).token == "explicit"


@pytest.mark.parametrize(
    "authorization", [None, "Bearer incorrect", "Basic token", "Bearer caf\u00e9"]
)
def test_unauthorized(server, authorization):
    headers = {"Content-Type": "application/json"}
    if authorization is not None:
        headers["Authorization"] = authorization
    assert http(server, "POST", "/rpc", "{}", headers) == (401, {
        "jsonrpc": "2.0", "id": None, "ok": False,
        "error": {
            "code": "BRIDGE_UNAUTHORIZED",
            "message": "Invalid or missing bearer token",
            "details": {},
        },
    })


@pytest.mark.parametrize("method,path", [
    ("GET", "/rpc"), ("DELETE", "/rpc"), ("PATCH", "/rpc"), ("POST", "/health"),
])
def test_wrong_method(server, method, path):
    status, response = http(server, method, path)
    assert status == 405
    assert response["error"]["code"] == "BRIDGE_PROTOCOL_ERROR"


@pytest.mark.parametrize("body", [
    "{", "[]", "{}", b"\xff",
    '{"jsonrpc":"2.0","id":"request-1","action":""}',
    '{"jsonrpc":"2.0","id":"request-1","action":"ping","params":{"bad":NaN}}',
])
def test_malformed_rpc(server, body):
    status, response = http(server, "POST", "/rpc", body, {
        "Authorization": f"Bearer {server.token}", "Content-Type": "application/json",
    })
    assert status == 400
    assert response["error"]["code"] == "BRIDGE_PROTOCOL_ERROR"


def test_oversized_body_rejected_before_reading(conf):
    conf.max_body_bytes = 128
    server = BridgeHTTPServer(conf, None, lambda callback: callback())
    server.start()
    try:
        status, response = http(server, "POST", "/rpc", "", {
            "Authorization": f"Bearer {server.token}",
            "Content-Type": "application/json", "Content-Length": "129",
        })
        assert status == 400
        assert response["error"]["code"] == "BRIDGE_PROTOCOL_ERROR"
    finally:
        server.stop()


def test_unexpected_dispatcher_failure_returns_500(conf):
    def broken_invoker(callback):
        raise RuntimeError("private diagnostics")

    server = BridgeHTTPServer(conf, DesktopActionRouter(), broken_invoker)
    server.start()
    try:
        status, response = rpc(server, "ping")
        assert status == 500
        assert response["error"]["message"] == "Internal bridge error"
    finally:
        server.stop()


class FakeCrs:
    def __init__(self, authid="EPSG:4326"):
        self.code = authid

    def authid(self):
        return self.code

    def isValid(self):
        return self.code.startswith("EPSG:")

    def __eq__(self, other):
        return self.code == other.code


class FakeRect:
    def __init__(self, xmin, ymin, xmax, ymax):
        self.bounds = (xmin, ymin, xmax, ymax)

    def xMinimum(self):
        return self.bounds[0]

    def yMinimum(self):
        return self.bounds[1]

    def xMaximum(self):
        return self.bounds[2]

    def yMaximum(self):
        return self.bounds[3]


class FakeTransform:
    def __init__(self, source, target, project):
        assert source.authid() == "EPSG:3857"
        assert target.authid() == "EPSG:4326"

    def transformBoundingBox(self, rect):
        return FakeRect(*(coordinate * 2 for coordinate in rect.bounds))


class FakeLayer:
    def __init__(self, path, name, provider):
        self.path = path
        self.label = name
        self.styled = None
        self.key = str(id(self))

    def name(self):
        return self.label

    def source(self):
        return self.path

    def id(self):
        return self.key

    def crs(self):
        return FakeCrs()

    def extent(self):
        return FakeRect(10, 20, 30, 40)

    def loadNamedStyle(self, path):
        self.styled = path
        return "", True


class FakeVector(FakeLayer):
    def isValid(self):
        return Path(self.path).suffix == ".geojson"


class FakeRaster(FakeLayer):
    def isValid(self):
        return Path(self.path).suffix == ".tif"


class FakeProject:
    def __init__(self):
        self.layers = {}
        self.filename = "already-open.qgz"
        self.layout = object()

    def fileName(self):
        return self.filename

    def crs(self):
        return FakeCrs()

    def layerTreeRoot(self):
        return SimpleNamespace(
            findLayer=lambda key: SimpleNamespace(isVisible=lambda: True)
        )

    def mapLayers(self):
        return self.layers

    def mapLayer(self, key):
        return self.layers.get(key)

    def mapLayersByName(self, name):
        return [layer for layer in self.layers.values() if layer.name() == name]

    def addMapLayer(self, layer):
        self.layers[layer.id()] = layer
        return layer

    def removeMapLayer(self, key):
        del self.layers[key]

    def layoutManager(self):
        return SimpleNamespace(
            layoutByName=lambda name: self.layout if name == "Test layout" else None
        )

    def read(self, filename):
        self.filename = filename
        return True


class FakeCanvas:
    def __init__(self, project):
        self.project = project
        self.rectangle = FakeRect(-180, -90, 180, 90)
        self.refreshes = 0

    def mapSettings(self):
        return SimpleNamespace(destinationCrs=self.project.crs)

    def extent(self):
        return self.rectangle

    def scale(self):
        return 42.0

    def layers(self):
        return list(self.project.layers.values())

    def setExtent(self, rect):
        self.rectangle = rect

    def zoomToFullExtent(self):
        self.rectangle = FakeRect(-180, -90, 180, 90)

    def refresh(self):
        self.refreshes += 1


@pytest.fixture
def desktop(monkeypatch):
    project = FakeProject()
    canvas = FakeCanvas(project)
    opened_layouts = []

    def project_instance():
        assert threading.current_thread() is threading.main_thread()
        return project

    package = ModuleType("qgis")
    core = ModuleType("qgis.core")
    core.Qgis = SimpleNamespace(QGIS_VERSION=QGIS_VERSION)
    core.QgsProject = SimpleNamespace(instance=project_instance)
    core.QgsVectorLayer = FakeVector
    core.QgsRasterLayer = FakeRaster
    core.QgsRectangle = FakeRect
    core.QgsCoordinateReferenceSystem = FakeCrs
    core.QgsCoordinateTransform = FakeTransform
    package.core = core
    monkeypatch.setitem(sys.modules, "qgis", package)
    monkeypatch.setitem(sys.modules, "qgis.core", core)
    iface = SimpleNamespace(
        mapCanvas=lambda: canvas, openLayoutDesigner=opened_layouts.append
    )
    return iface, project, canvas, opened_layouts


class TestDispatcher:
    __test__ = False

    def __init__(self):
        self.pending = queue.Queue()
        self.calls = 0

    def __call__(self, callback):
        assert threading.current_thread() is not threading.main_thread()
        future = Future()
        self.pending.put((callback, future))
        return future.result(timeout=3)

    def run_one(self):
        callback, future = self.pending.get(timeout=3)
        self.calls += 1
        try:
            future.set_result(callback())
        except Exception as exc:
            future.set_exception(exc)


def test_live_actions_are_dispatched_on_the_main_thread(conf, desktop, tmp_path):
    iface, project, canvas, opened_layouts = desktop
    dispatcher = TestDispatcher()
    vector = tmp_path / "input.geojson"
    raster = tmp_path / "result.tif"
    style = tmp_path / "test.qml"
    qgs = tmp_path / "test.qgz"
    for path in (vector, raster, style, qgs):
        path.write_text("test file", encoding="utf-8")

    def buffer(params):
        assert params == {"input_path": str(vector)}
        return {"output_path": str(raster), "buffered": True}

    class Router(DesktopActionRouter):
        def dispatch(self, action, params):
            assert threading.current_thread() is threading.main_thread()
            return super().dispatch(action, params)

    router = Router(iface, worker_actions={
        "buffer_layer": buffer,
        "check_environment": lambda params: {"processing_algorithm_count": 3},
    })
    server = BridgeHTTPServer(conf, router, dispatcher)
    server.start()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            def call(action, params=None, error=None):
                before = dispatcher.calls
                response = pool.submit(rpc, server, action, params)
                dispatcher.run_one()
                status, envelope = response.result(timeout=3)
                assert dispatcher.calls == before + 1
                assert status == 200
                assert envelope["jsonrpc"] == "2.0" and envelope["id"] == "request-1"
                if error:
                    assert envelope["ok"] is False
                    assert envelope["error"]["code"] == error
                    return envelope["error"]["details"]
                assert envelope["ok"] is True
                return envelope["result"]

            assert call("ping") == {
                "pong": True, "mode": "desktop", "protocol_version": "1.0",
                "plugin_version": PLUGIN_VERSION, "qgis_version": QGIS_VERSION,
            }
            assert call("desktop_get_state") == {
                "project_path": "already-open.qgz", "project_crs": "EPSG:4326",
                "extent": [-180, -90, 180, 90], "scale": 42.0, "layers": [],
            }
            first = call(
                "desktop_sync_layer", {"path": str(vector), "style_path": str(style)}
            )
            assert first["zoomed"] and first["type"] == "vector"
            assert project.mapLayer(first["id"]).styled == str(style)
            assert call("desktop_get_state")["extent"] == [10, 20, 30, 40]
            second = call("desktop_sync_layer", {
                "path": str(vector), "name": "renamed", "zoom_to": False,
                "replace_existing": True,
            })
            assert not second["zoomed"] and first["id"] not in project.layers
            assert call("desktop_get_state")["layers"] == [{
                "id": second["id"], "name": "renamed", "source": str(vector),
                "type": "vector", "visible": True, "crs": "EPSG:4326",
            }]
            assert call("check_environment") == {
                "processing_algorithm_count": 3,
                "backend_mode": "desktop",
                "active_project_path": "already-open.qgz",
                "canvas_layer_count": 1,
            }
            assert call("desktop_zoom_to", {
                "bbox": [1, 2, 3, 4], "crs": "EPSG:3857",
            })["extent"] == [2, 4, 6, 8]
            assert call("desktop_zoom_to", {"layer_id": second["id"]})["extent"] == [
                10,
                20,
                30,
                40,
            ]
            assert call("desktop_zoom_to", {"layer_name": "renamed"})["extent"] == [
                10,
                20,
                30,
                40,
            ]
            assert call("desktop_zoom_to", {"full_extent": True})["extent"] == [
                -180,
                -90,
                180,
                90,
            ]
            assert call("desktop_refresh_canvas", {"layout_name": "Test layout"})[
                "layout_opened"
            ]
            assert opened_layouts == [project.layout]
            assert call("desktop_load_project", {"path": str(qgs)})[
                "project_path"
            ] == str(qgs)
            delegated = call(
                "buffer_layer", {"input_path": str(vector), "sync_to_canvas": True}
            )
            assert (
                delegated["buffered"]
                and delegated["synced_layers"][0]["type"] == "raster"
            )
            assert second["id"] in project.layers
            assert vector.read_text(encoding="utf-8") == "test file"
            assert canvas.refreshes >= 8
            assert call("unknown", error="UNKNOWN_ACTION") == {}
            assert call("ping", [], error="INVALID_PARAMS") == {}
            assert (
                call("desktop_zoom_to", {"bbox": [0, 0]}, error="INVALID_PARAMS") == {}
            )
            assert (
                call(
                    "desktop_sync_layer",
                    {"path": str(tmp_path / "missing.tif")},
                    error="ACTION_ERROR",
                )
                == {}
            )
    finally:
        server.stop()


def test_environment_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "gismap_mcp.qgis_worker.runner", None)
    monkeypatch.setitem(sys.modules, "qgis", None)
    result = DesktopActionRouter().dispatch("check_environment", {})
    assert result["backend_mode"] == "desktop"
    assert result["active_project_path"] == ""
    assert result["canvas_layer_count"] == 0
    assert {
        "qgis_version",
        "proj_version",
        "gdal_version",
        "processing_providers",
        "chinese_fonts",
    } <= result.keys()


@pytest.mark.parametrize(
    ("qt6", "family"),
    [(False, "Hiragino Sans GB"), (True, "WenQuanYi Zen Hei")],
)
def test_desktop_environment_detects_cjk_fonts(monkeypatch, desktop, qt6, family):
    class FontDatabase:
        def families(self):
            return ["Unrelated Sans", family]

    if qt6:
        FontDatabase.families = staticmethod(lambda: ["Unrelated Sans", family])
    qtgui = ModuleType("qgis.PyQt.QtGui")
    qtgui.QFontDatabase = FontDatabase
    monkeypatch.setitem(sys.modules, qtgui.__name__, qtgui)

    report = _desktop_environment()
    assert report["chinese_fonts"] == [family]
    assert report["chinese_fonts_available"]
    assert report["layout_font_family"] == family


def test_sync_layer_replaces_symlinked_source_and_preserves_provider_uris(
    desktop, tmp_path
):
    iface, project, _, _ = desktop
    vector = tmp_path / "input.geojson"
    vector.touch()
    alias = tmp_path / "linked.geojson"
    try:
        alias.symlink_to(vector)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip(
                "Creating symlinks requires Developer Mode or elevated privileges"
            )
        raise

    linked = project.addMapLayer(FakeVector(str(alias), "input", "ogr"))
    selected = project.addMapLayer(
        FakeVector(f"{vector}|layername=selected", "input", "ogr")
    )
    memory = project.addMapLayer(FakeVector("Point?crs=EPSG:4326", "input", "memory"))
    result = DesktopActionRouter(iface).dispatch("desktop_sync_layer", {
        "path": str(vector), "replace_existing": True, "zoom_to": False,
    })
    assert project.mapLayer(linked.id()) is None
    assert set(project.layers) == {result["id"], selected.id(), memory.id()}


def test_real_layout_delegation_isolates_project(monkeypatch, desktop):
    iface, project, _, _ = desktop
    calls = []

    class Worker:
        def __init__(self, *, autostart):
            assert not autostart

        def execute(self, action, params):
            calls.append((action, params))
            return {"isolated": True}

        def close(self):
            calls.append("close")

    headless = ModuleType("gismap_mcp.backends.headless")
    headless.HeadlessWorkerBackend = Worker
    monkeypatch.setitem(sys.modules, headless.__name__, headless)
    router = DesktopActionRouter(iface)
    for action in ("create_map_layout", "export_map"):
        assert router.dispatch(action, {"project_path": "separate.qgz"}) == {
            "isolated": True
        }
        assert calls[-2:] == [(action, {"project_path": "separate.qgz"}), "close"]
    assert project.fileName() == "already-open.qgz"


def test_qt_dispatcher_posts_to_gui_and_cancels_queued_calls(monkeypatch):
    events = queue.Queue()
    qtcore = ModuleType("qgis.PyQt.QtCore")

    class Event:
        Type = int

        @staticmethod
        def registerEventType():
            return 1042

        def __init__(self, event_type):
            self.event_type = event_type

        def type(self):
            return self.event_type

    qtcore.QEvent = Event
    qtcore.QObject = object
    qtcore.QThread = SimpleNamespace(currentThread=threading.current_thread)
    qtcore.QCoreApplication = SimpleNamespace(
        instance=lambda: SimpleNamespace(thread=threading.main_thread),
        postEvent=lambda receiver, event: events.put((receiver, event)),
    )
    monkeypatch.setitem(sys.modules, "qgis.PyQt.QtCore", qtcore)
    dispatcher = QtMainThreadInvoker()
    with ThreadPoolExecutor(max_workers=1) as pool:
        answer = pool.submit(dispatcher, threading.current_thread)
        receiver, event = events.get(timeout=3)
        assert receiver.event(event)
        assert answer.result(timeout=3) is threading.main_thread()

        cancelled = pool.submit(dispatcher, pytest.fail)
        receiver, event = events.get(timeout=3)
        dispatcher.close()
        with pytest.raises(BridgeError) as error:
            cancelled.result(timeout=3)
        assert error.value.code == "BRIDGE_SHUTDOWN"
        assert receiver.event(event)
