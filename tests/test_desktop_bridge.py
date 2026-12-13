"""Tests for the QGIS Desktop Bridge backend (protocol v1.0) and factory.

Unit tests cover the wire-protocol helpers; integration tests spin up a real
``ThreadingHTTPServer`` on ``127.0.0.1`` so the client exercises genuine sockets,
headers, timeouts and connection failures -- no mocks of ``urllib`` itself.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gismap_mcp import server as server_module
from gismap_mcp.backends import (
    BackendError,
    DesktopBridgeBackend,
    HeadlessWorkerBackend,
    HybridQGISBackend,
    QGISBackend,
    create_backend,
)
from gismap_mcp.backends.bridge_protocol import (
    BRIDGE_PROTOCOL_ERROR,
    BRIDGE_PROTOCOL_VERSION,
    BRIDGE_TIMEOUT,
    BRIDGE_UNAUTHORIZED,
    BRIDGE_UNAVAILABLE,
    BRIDGE_UNSAFE_HOST,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_BRIDGE_TIMEOUT_SECONDS,
    DEFAULT_HEALTH_TIMEOUT_SECONDS,
    ENV_BRIDGE_ALLOW_REMOTE,
    ENV_BRIDGE_HOST,
    ENV_BRIDGE_PORT,
    ENV_BRIDGE_STATE_FILE,
    ENV_BRIDGE_TOKEN,
    build_rpc_request,
    default_bridge_state_path,
    is_loopback_host,
    parse_rpc_response,
    read_bridge_state,
    validate_bridge_host,
)
from gismap_mcp.server import BackendManager, create_server

SERVER_TOKEN = "secret-token"

BRIDGE_ENV_VARS = (
    "GISMAP_BACKEND",
    ENV_BRIDGE_HOST,
    ENV_BRIDGE_PORT,
    ENV_BRIDGE_TOKEN,
    ENV_BRIDGE_STATE_FILE,
    ENV_BRIDGE_ALLOW_REMOTE,
    "GISMAP_WORKER_TIMEOUT",
    "GISMAP_WORKER_STARTUP_TIMEOUT",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)


@pytest.fixture(autouse=True)
def isolated_bridge_env(monkeypatch):
    """Keep tests independent of a real bridge/plugin on the developer machine."""

    for name in BRIDGE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def error_payload(code: str, message: str, details: dict | None = None) -> dict:
    return {"code": code, "message": message, "details": details or {}}


# ---------------------------------------------------------------------------
# Mock desktop bridge (real loopback HTTP server)
# ---------------------------------------------------------------------------


class BridgeConfig:
    def __init__(
        self,
        *,
        token: str | None = SERVER_TOKEN,
        require_auth_on_health: bool = False,
        health_payload: dict | None = None,
        health_status: int = 200,
        health_raw: bytes | None = None,
        health_delay: float = 0.0,
        rpc_status: int = 200,
        rpc_raw: bytes | None = None,
        rpc_delay: float = 0.0,
        bad_id: bool = False,
        results: dict | None = None,
        action_errors: dict | None = None,
        action_error_status: int = 200,
        non_dict_result_actions: tuple[str, ...] = (),
    ) -> None:
        self.token = token
        self.require_auth_on_health = require_auth_on_health
        self.health_payload = health_payload or {
            "ok": True,
            "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "mode": "desktop",
            "auth_required": True,
        }
        self.health_status = health_status
        self.health_raw = health_raw
        self.health_delay = health_delay
        self.rpc_status = rpc_status
        self.rpc_raw = rpc_raw
        self.rpc_delay = rpc_delay
        self.bad_id = bad_id
        self.results = results or {}
        self.action_errors = action_errors or {}
        self.action_error_status = action_error_status
        self.non_dict_result_actions = tuple(non_dict_result_actions)
        self.requests: list[dict] = []


class MockBridgeHandler(BaseHTTPRequestHandler):
    server_version = "MockBridge/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def config(self) -> BridgeConfig:
        return self.server.config  # type: ignore[attr-defined]

    def log_message(self, *args, **kwargs) -> None:  # noqa: D102 - silence test noise
        pass

    def _write(self, status: int, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _json(self, status: int, payload: dict) -> None:
        self._write(status, json.dumps(payload).encode("utf-8"))

    def _authorised(self) -> bool:
        if self.config.token is None:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.config.token}"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        self.config.requests.append(
            {
                "method": "GET",
                "path": path,
                "headers": dict(self.headers),
                "payload": None,
            }
        )
        if path != "/health":
            self._json(
                404, {"ok": False, "error": error_payload("NOT_FOUND", "no route")}
            )
            return
        if self.config.health_delay:
            time.sleep(self.config.health_delay)
        if self.config.require_auth_on_health and not self._authorised():
            self._json(
                401,
                {"ok": False, "error": error_payload(BRIDGE_UNAUTHORIZED, "bad token")},
            )
            return
        if self.config.health_raw is not None:
            self._write(self.config.health_status, self.config.health_raw)
            return
        self._json(200, self.config.health_payload)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            payload = None
        self.config.requests.append(
            {
                "method": "POST",
                "path": path,
                "headers": dict(self.headers),
                "raw": raw,
                "payload": payload,
            }
        )
        if path != "/rpc":
            self._json(
                404, {"ok": False, "error": error_payload("NOT_FOUND", "no route")}
            )
            return
        if self.config.rpc_delay:
            time.sleep(self.config.rpc_delay)
        if not self._authorised():
            self._json(
                401,
                {"ok": False, "error": error_payload(BRIDGE_UNAUTHORIZED, "bad token")},
            )
            return
        if self.config.rpc_raw is not None:
            self._write(self.config.rpc_status, self.config.rpc_raw)
            return
        if not isinstance(payload, dict):
            self._json(
                400,
                {
                    "ok": False,
                    "error": error_payload(BRIDGE_PROTOCOL_ERROR, "bad envelope"),
                },
            )
            return

        action = payload.get("action")
        params = payload.get("params") or {}
        request_id = payload.get("id")
        error = self.config.action_errors.get(action)
        if error is not None:
            self._json(
                self.config.action_error_status,
                {"jsonrpc": "2.0", "id": request_id, "ok": False, "error": error},
            )
            return
        if action in self.config.non_dict_result_actions:
            self._json(
                self.config.action_error_status,
                {"jsonrpc": "2.0", "id": request_id, "ok": True, "result": ["nope"]},
            )
            return
        result = self._result_for(action, params)
        response_id = "mismatched-id" if self.config.bad_id else request_id
        self._json(
            self.config.rpc_status,
            {"jsonrpc": "2.0", "id": response_id, "ok": True, "result": result},
        )

    def _result_for(self, action, params):
        custom = self.config.results.get(action)
        if callable(custom):
            return custom(params)
        if custom is not None:
            return custom
        if action == "ping":
            return {"pong": True}
        if action == "check_environment":
            return {
                "mode": "desktop",
                "qgis_version": "3.44.15-Solothurn",
                "gdal_version": "3.9.3",
                "processing_algorithm_count": 440,
            }
        return {"action": action, "params": params}


class MockBridge:
    """A loopback desktop-bridge stand-in for integration tests."""

    def __init__(self, **config_kwargs) -> None:
        self.config = BridgeConfig(**config_kwargs)
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockBridgeHandler)
        self._httpd.daemon_threads = True
        self._httpd.config = self.config  # type: ignore[attr-defined]
        self._httpd.handle_error = lambda *args, **kwargs: None  # type: ignore[method-assign]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="mock-bridge", daemon=True
        )

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def start(self) -> "MockBridge":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> "MockBridge":
        return self.start()

    def __exit__(self, *exc_info) -> None:
        self.stop()

    @property
    def rpc_requests(self) -> list[dict]:
        return [
            entry
            for entry in self.config.requests
            if entry["method"] == "POST" and entry["path"] == "/rpc"
        ]

    @property
    def actions(self) -> list[str]:
        return [
            (entry["payload"] or {}).get("action") for entry in self.rpc_requests
        ]

    def state(self, *, token: str | None = SERVER_TOKEN, **overrides) -> dict:
        payload = {
            "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "host": self.host,
            "port": self.port,
            "token": SERVER_TOKEN if token is None else token,
            "pid": 4242,
            "qgis_version": "3.44.15-Solothurn",
            "plugin_version": "0.1.0",
            "started_at": "2026-12-09T13:30:00Z",
        }
        payload.update(overrides)
        return payload


@pytest.fixture()
def bridge():
    server = MockBridge(token=SERVER_TOKEN).start()
    try:
        yield server
    finally:
        server.stop()


def make_backend(
    bridge: MockBridge, tmp_path: Path, **overrides
) -> DesktopBridgeBackend:
    options = {
        "host": bridge.host,
        "port": bridge.port,
        "token": SERVER_TOKEN,
        "timeout": 5.0,
        "health_timeout": 2.0,
        "state_file": tmp_path / "bridge.json",
    }
    options.update(overrides)
    return DesktopBridgeBackend(**options)


def write_state(path: Path, state: dict) -> Path:
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Protocol helpers
# ---------------------------------------------------------------------------


def test_protocol_constants_match_frozen_contract():
    assert BRIDGE_PROTOCOL_VERSION == "1.0"
    assert DEFAULT_BRIDGE_HOST == "127.0.0.1"
    assert DEFAULT_BRIDGE_PORT == 18765
    assert DEFAULT_BRIDGE_TIMEOUT_SECONDS == 120.0
    assert DEFAULT_HEALTH_TIMEOUT_SECONDS == 2.0


def test_default_state_path_uses_env_override(monkeypatch, tmp_path):
    target = tmp_path / "custom" / "bridge.json"
    monkeypatch.setenv(ENV_BRIDGE_STATE_FILE, str(target))
    assert default_bridge_state_path() == target
    monkeypatch.delenv(ENV_BRIDGE_STATE_FILE)
    assert default_bridge_state_path() == Path.home() / ".gismap" / "bridge.json"


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "LOCALHOST", " localhost ", "::1", "[::1]"],
)
def test_is_loopback_host_accepts_loopback(host):
    assert is_loopback_host(host) is True


@pytest.mark.parametrize(
    "host", ["0.0.0.0", "192.168.1.5", "10.0.0.1", "example.com", "", "::"]
)
def test_is_loopback_host_rejects_remote(host):
    assert is_loopback_host(host) is False


def test_validate_bridge_host_rejects_non_loopback_by_default():
    with pytest.raises(BackendError) as excinfo:
        validate_bridge_host("192.168.1.5")
    assert excinfo.value.code == BRIDGE_UNSAFE_HOST
    assert excinfo.value.details["host"] == "192.168.1.5"
    with pytest.raises(BackendError) as excinfo:
        validate_bridge_host("0.0.0.0")
    assert excinfo.value.code == BRIDGE_UNSAFE_HOST


def test_validate_bridge_host_allows_remote_only_when_opted_in(monkeypatch):
    assert validate_bridge_host("192.168.1.5", allow_remote=True) == "192.168.1.5"
    monkeypatch.setenv(ENV_BRIDGE_ALLOW_REMOTE, "1")
    assert validate_bridge_host("192.168.1.5") == "192.168.1.5"
    assert validate_bridge_host("") == DEFAULT_BRIDGE_HOST


def test_read_bridge_state_handles_missing_and_invalid_files(tmp_path):
    missing = tmp_path / "missing.json"
    assert read_bridge_state(missing) is None

    invalid = tmp_path / "invalid.json"
    invalid.write_text("{not json", encoding="utf-8")
    assert read_bridge_state(invalid) is None

    non_object = tmp_path / "list.json"
    non_object.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_bridge_state(non_object) is None

    good = tmp_path / "bridge.json"
    state = {"host": "127.0.0.1", "port": 18765, "token": "t"}
    good.write_text(json.dumps(state), encoding="utf-8")
    assert read_bridge_state(good) == state


def test_build_rpc_request_envelope():
    request = build_rpc_request("abc-123", "ping", {"x": 1})
    assert request == {
        "jsonrpc": "2.0",
        "id": "abc-123",
        "action": "ping",
        "params": {"x": 1},
    }


def test_parse_rpc_response_success_roundtrip():
    raw = json.dumps(
        {"jsonrpc": "2.0", "id": "abc-123", "ok": True, "result": {"pong": True}}
    ).encode("utf-8")
    payload = parse_rpc_response(raw, expected_id="abc-123")
    assert payload["result"] == {"pong": True}


def test_parse_rpc_response_rejects_invalid_payloads():
    with pytest.raises(BackendError) as excinfo:
        parse_rpc_response(b"<html>not json</html>", expected_id="abc")
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR

    with pytest.raises(BackendError) as excinfo:
        parse_rpc_response(b'["not", "an", "object"]', expected_id="abc")
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR

    with pytest.raises(BackendError) as excinfo:
        parse_rpc_response(b'{"ok": true, "id": "abc"}', expected_id="abc")
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR

    with pytest.raises(BackendError) as excinfo:
        parse_rpc_response(
            b'{"jsonrpc": "2.0", "id": "other", "ok": true, "result": {}}',
            expected_id="abc",
        )
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR


def test_parse_rpc_response_passes_through_error_without_id():
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "ok": False,
            "error": {"code": "BRIDGE_UNAUTHORIZED", "message": "nope", "details": {}},
        }
    ).encode("utf-8")
    payload = parse_rpc_response(raw, expected_id="abc")
    assert payload["ok"] is False
    assert payload["error"]["code"] == "BRIDGE_UNAUTHORIZED"


# ---------------------------------------------------------------------------
# DesktopBridgeBackend construction & discovery
# ---------------------------------------------------------------------------


def test_constructor_rejects_remote_host(tmp_path):
    with pytest.raises(BackendError) as excinfo:
        DesktopBridgeBackend(
            host="0.0.0.0", port=18765, state_file=tmp_path / "missing.json"
        )
    assert excinfo.value.code == BRIDGE_UNSAFE_HOST

    # Explicit opt-in is allowed (no connection is attempted here).
    backend = DesktopBridgeBackend(
        host="192.168.1.5",
        port=18765,
        allow_remote=True,
        auto_discover=False,
    )
    assert backend.host == "192.168.1.5"


def test_constructor_rejects_invalid_port(tmp_path):
    with pytest.raises(BackendError) as excinfo:
        DesktopBridgeBackend(port=99999, state_file=tmp_path / "missing.json")
    assert excinfo.value.code == "INVALID_BRIDGE_PORT"


def test_discovery_file_provides_host_port_and_token(bridge, tmp_path):
    state_file = write_state(tmp_path / "bridge.json", bridge.state())
    backend = DesktopBridgeBackend(
        state_file=state_file, timeout=5.0, health_timeout=2.0
    )
    assert backend.host == "127.0.0.1"
    assert backend.port == bridge.port
    assert backend.token == SERVER_TOKEN
    assert backend.health_check()["ok"] is True
    assert backend.execute("ping", {}) == {"pong": True}


def test_env_values_override_discovery_file(bridge, tmp_path, monkeypatch):
    state_file = write_state(
        tmp_path / "bridge.json", bridge.state(port=1, token="file-token")
    )
    monkeypatch.setenv(ENV_BRIDGE_HOST, "127.0.0.1")
    monkeypatch.setenv(ENV_BRIDGE_PORT, str(bridge.port))
    monkeypatch.setenv(ENV_BRIDGE_TOKEN, SERVER_TOKEN)
    backend = DesktopBridgeBackend(state_file=state_file)
    assert backend.port == bridge.port
    assert backend.token == SERVER_TOKEN
    assert backend.execute("ping", {}) == {"pong": True}


def test_explicit_arguments_override_env_and_discovery(bridge, tmp_path, monkeypatch):
    state_file = write_state(
        tmp_path / "bridge.json", bridge.state(port=1, token="file-token")
    )
    monkeypatch.setenv(ENV_BRIDGE_TOKEN, "env-token")
    backend = DesktopBridgeBackend(
        host="127.0.0.1",
        port=bridge.port,
        token=SERVER_TOKEN,
        state_file=state_file,
    )
    assert backend.token == SERVER_TOKEN
    assert backend.port == bridge.port
    # env token still wins over the discovery file when no explicit token exists.
    env_only = DesktopBridgeBackend(state_file=state_file)
    assert env_only.token == "env-token"
    env_only.close()


def test_auto_discover_false_ignores_state_file(bridge, tmp_path):
    state_file = write_state(tmp_path / "bridge.json", bridge.state())
    backend = DesktopBridgeBackend(state_file=state_file, auto_discover=False)
    assert backend.port == DEFAULT_BRIDGE_PORT
    assert backend.token == ""


def test_rediscovery_after_state_file_change_on_connection_error(bridge, tmp_path):
    state_file = tmp_path / "bridge.json"
    write_state(
        state_file, {"host": "127.0.0.1", "port": free_port(), "token": "stale"}
    )
    backend = DesktopBridgeBackend(
        state_file=state_file, timeout=0.5, health_timeout=0.5
    )
    try:
        with pytest.raises(BackendError) as excinfo:
            backend.execute("ping", {})
        # A closed port is refused on most hosts and reported as a connect
        # timeout on network-filtered/virtualised hosts: both are structured.
        assert excinfo.value.code in {BRIDGE_UNAVAILABLE, BRIDGE_TIMEOUT}
        assert backend.port != bridge.port

        write_state(state_file, bridge.state())
        assert backend.execute("ping", {}) == {"pong": True}
        assert backend.port == bridge.port
        assert backend.token == SERVER_TOKEN
    finally:
        backend.close()


# ---------------------------------------------------------------------------
# DesktopBridgeBackend transport: health / rpc round-trips
# ---------------------------------------------------------------------------


def test_health_check_roundtrip_sends_bearer_token(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        payload = backend.health_check()
    finally:
        backend.close()
    assert payload["ok"] is True
    assert payload["mode"] == "desktop"
    assert payload["protocol_version"] == BRIDGE_PROTOCOL_VERSION
    health_requests = [r for r in bridge.config.requests if r["path"] == "/health"]
    assert health_requests
    assert (
        health_requests[0]["headers"].get("Authorization") == f"Bearer {SERVER_TOKEN}"
    )


def test_execute_ping_roundtrip(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        assert backend.execute("ping", {}) == {"pong": True}
    finally:
        backend.close()
    entry = bridge.rpc_requests[-1]
    assert entry["payload"]["jsonrpc"] == "2.0"
    assert entry["payload"]["action"] == "ping"
    assert isinstance(entry["payload"]["id"], str) and entry["payload"]["id"]
    assert entry["headers"]["Content-Type"] == "application/json; charset=utf-8"
    assert entry["headers"]["Authorization"] == f"Bearer {SERVER_TOKEN}"


def test_execute_check_environment_roundtrip(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        result = backend.execute("check_environment", {})
    finally:
        backend.close()
    assert result["qgis_version"] == "3.44.15-Solothurn"
    assert bridge.actions == ["check_environment"]


def test_desktop_convenience_actions_delegate(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        assert backend.desktop_get_state()["action"] == "desktop_get_state"
        assert (
            backend.desktop_sync_layer("/data/layer.gpkg")["params"]["layer_path"]
            == "/data/layer.gpkg"
        )
        assert backend.desktop_zoom_to(bbox=[1, 2, 3, 4])["params"]["bbox"] == [
            1.0,
            2.0,
            3.0,
            4.0,
        ]
        assert backend.desktop_refresh_canvas()["action"] == "desktop_refresh_canvas"
        assert (
            backend.desktop_load_project("/data/project.qgz")["params"][
                "project_path"
            ]
            == "/data/project.qgz"
        )
    finally:
        backend.close()
    assert bridge.actions == [
        "desktop_get_state",
        "desktop_sync_layer",
        "desktop_zoom_to",
        "desktop_refresh_canvas",
        "desktop_load_project",
    ]


def test_is_available_reflects_health(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        assert backend.is_available() is True
    finally:
        backend.close()

    down = DesktopBridgeBackend(
        host="127.0.0.1",
        port=free_port(),
        state_file=tmp_path / "missing.json",
        health_timeout=0.5,
    )
    assert down.is_available() is False
    down.close()


# ---------------------------------------------------------------------------
# DesktopBridgeBackend failure modes
# ---------------------------------------------------------------------------


def test_rpc_auth_failure_is_structured(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path, token="wrong-token")
    try:
        assert backend.health_check()["ok"] is True  # health is unauthenticated here
        with pytest.raises(BackendError) as excinfo:
            backend.execute("ping", {})
    finally:
        backend.close()
    assert excinfo.value.code == BRIDGE_UNAUTHORIZED
    assert excinfo.value.details["endpoint"] == "/rpc"


def test_health_auth_failure_is_structured(tmp_path):
    with MockBridge(token=SERVER_TOKEN, require_auth_on_health=True) as bridge:
        backend = make_backend(bridge, tmp_path, token="wrong-token")
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.health_check()
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_UNAUTHORIZED
    assert excinfo.value.details["endpoint"] == "/health"


def test_missing_token_is_unauthorized(tmp_path):
    with MockBridge(token=SERVER_TOKEN) as bridge:
        backend = DesktopBridgeBackend(
            host=bridge.host,
            port=bridge.port,
            token="",
            state_file=tmp_path / "missing.json",
        )
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_UNAUTHORIZED


def test_unreachable_port_is_structured(tmp_path):
    port = free_port()
    backend = DesktopBridgeBackend(
        host="127.0.0.1",
        port=port,
        state_file=tmp_path / "missing.json",
        timeout=0.5,
        health_timeout=0.5,
    )
    try:
        with pytest.raises(BackendError) as excinfo:
            backend.execute("ping", {})
        # Native Windows reports RST as "refused", but sandboxed/virtualised
        # loopback stacks drop the SYN and report a connect timeout instead.
        assert excinfo.value.code in {BRIDGE_UNAVAILABLE, BRIDGE_TIMEOUT}
        assert excinfo.value.details["host"] == "127.0.0.1"
        assert excinfo.value.details["port"] == port
        assert excinfo.value.details["phase"] == "connect"
        with pytest.raises(BackendError) as excinfo:
            backend.health_check()
        assert excinfo.value.code in {BRIDGE_UNAVAILABLE, BRIDGE_TIMEOUT}
    finally:
        backend.close()


def test_connection_failure_classification(tmp_path):
    backend = DesktopBridgeBackend(
        host="127.0.0.1",
        port=18765,
        state_file=tmp_path / "missing.json",
        auto_discover=False,
    )
    try:
        url = "http://127.0.0.1:18765/health"
        refused = backend._connection_error(
            url, ConnectionRefusedError(10061, "connection refused"), timeout=2.0
        )
        assert refused.code == BRIDGE_UNAVAILABLE
        assert refused.details["phase"] == "connect"

        reset = backend._connection_error(
            url, ConnectionResetError(10054, "connection reset"), timeout=2.0
        )
        assert reset.code == BRIDGE_UNAVAILABLE

        timed_out = backend._connection_error(
            url, TimeoutError("timed out"), timeout=2.0, phase="connect"
        )
        assert timed_out.code == BRIDGE_TIMEOUT
        assert timed_out.details["timeout_seconds"] == 2.0
        assert backend._should_retry_after_rediscovery(timed_out) is True

        read_timeout = backend._timeout_error(
            url, 2.0, TimeoutError("timed out"), phase="response"
        )
        assert backend._should_retry_after_rediscovery(read_timeout) is False
        assert (
            backend._should_retry_after_rediscovery(
                BackendError("bad token", code=BRIDGE_UNAUTHORIZED)
            )
            is False
        )
    finally:
        backend.close()


def test_socket_timeout_is_bridge_timeout(tmp_path):
    with MockBridge(token=SERVER_TOKEN, rpc_delay=1.0) as bridge:
        backend = make_backend(bridge, tmp_path, timeout=0.2)
        started = time.monotonic()
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
        elapsed = time.monotonic() - started
    assert excinfo.value.code == BRIDGE_TIMEOUT
    assert excinfo.value.details["timeout_seconds"] == 0.2
    assert elapsed < 1.0


def test_invalid_json_body_is_protocol_error(tmp_path):
    with MockBridge(token=SERVER_TOKEN, rpc_raw=b"<html>not json</html>") as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR


def test_mismatched_response_id_is_protocol_error(tmp_path):
    with MockBridge(token=SERVER_TOKEN, bad_id=True) as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR


def test_non_dict_result_is_protocol_error(tmp_path):
    with MockBridge(
        token=SERVER_TOKEN, non_dict_result_actions=("ping",)
    ) as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR


def test_non_json_health_body_is_protocol_error(tmp_path):
    with MockBridge(token=SERVER_TOKEN, health_raw=b"<html>down</html>") as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.health_check()
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_PROTOCOL_ERROR


def test_unhealthy_health_payload_is_unavailable(tmp_path):
    with MockBridge(
        token=SERVER_TOKEN, health_payload={"ok": False, "reason": "not loaded"}
    ) as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.health_check()
        finally:
            backend.close()
    assert excinfo.value.code == BRIDGE_UNAVAILABLE


def test_application_error_is_passed_through(tmp_path):
    desired = error_payload(
        "ACTION_ERROR", "layer not found in project", {"layer_id": "abc"}
    )
    with MockBridge(
        token=SERVER_TOKEN, action_errors={"buffer_layer": desired}
    ) as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("buffer_layer", {"input_path": "/x"})
        finally:
            backend.close()
    assert excinfo.value.code == "ACTION_ERROR"
    assert str(excinfo.value) == "layer not found in project"
    assert excinfo.value.details == {"layer_id": "abc"}


def test_application_error_with_http_500_is_passed_through(tmp_path):
    desired = error_payload("INTERNAL_ERROR", "bridge crashed", {"trace": "..."})
    with MockBridge(
        token=SERVER_TOKEN,
        action_errors={"ping": desired},
        action_error_status=500,
    ) as bridge:
        backend = make_backend(bridge, tmp_path)
        try:
            with pytest.raises(BackendError) as excinfo:
                backend.execute("ping", {})
        finally:
            backend.close()
    assert excinfo.value.code == "INTERNAL_ERROR"
    assert excinfo.value.details == {"trace": "..."}


def test_execute_after_close_raises_backend_closed(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    backend.close()
    backend.close()  # idempotent
    with pytest.raises(BackendError) as excinfo:
        backend.execute("ping", {})
    assert excinfo.value.code == "BACKEND_CLOSED"
    with pytest.raises(BackendError) as excinfo:
        backend.health_check()
    assert excinfo.value.code == "BACKEND_CLOSED"
    assert backend.is_available() is False


def test_invalid_action_and_params_rejected(bridge, tmp_path):
    backend = make_backend(bridge, tmp_path)
    try:
        with pytest.raises(BackendError) as excinfo:
            backend.execute("", {})
        assert excinfo.value.code == "INVALID_ACTION"
        with pytest.raises(BackendError) as excinfo:
            backend.execute("ping", ["not", "a", "dict"])  # type: ignore[arg-type]
        assert excinfo.value.code == "INVALID_PARAMS"
    finally:
        backend.close()


def test_proxy_environment_is_bypassed_for_loopback(bridge, tmp_path, monkeypatch):
    dead_proxy = f"http://127.0.0.1:{free_port()}"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, dead_proxy)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    # Force urllib to consider the proxy for every host; a client that relies on
    # the ambient environment instead of ProxyHandler({}) would hit the dead
    # proxy and fail.
    monkeypatch.setattr(
        urllib.request, "proxy_bypass", lambda host: False, raising=False
    )

    backend = make_backend(bridge, tmp_path)
    try:
        assert backend.execute("ping", {}) == {"pong": True}
        assert backend.is_available() is True
    finally:
        backend.close()
    assert bridge.actions == ["ping"]


# ---------------------------------------------------------------------------
# Hybrid backend (GISMAP_BACKEND=auto)
# ---------------------------------------------------------------------------


class FakeHeadless(QGISBackend):
    def __init__(self, *, result=None, error: Exception | None = None) -> None:
        self.result = result or {"qgis_version": "3.44.15-Solothurn", "worker": True}
        self.error = error
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def execute(self, action, params):
        self.calls.append((action, params))
        if self.error is not None:
            raise self.error
        return dict(self.result)

    def close(self):
        self.closed = True


class ScriptedDesktop:
    """Minimal desktop-bridge stand-in used to script edge-case behaviour."""

    def __init__(self, *, health=None, execute_error: Exception | None = None) -> None:
        self.health = {"ok": True} if health is None else health
        self.execute_error = execute_error
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def health_check(self):
        if isinstance(self.health, Exception):
            raise self.health
        return self.health

    def execute(self, action, params):
        self.calls.append((action, params))
        if self.execute_error is not None:
            raise self.execute_error
        return {"from": "desktop", "action": action}

    def close(self):
        self.closed = True


def test_hybrid_routes_to_desktop_when_available(bridge, tmp_path):
    desktop = make_backend(bridge, tmp_path)
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    try:
        result = hybrid.execute("check_environment", {})
        assert result["backend_mode"] == "desktop"
        assert result["qgis_version"] == "3.44.15-Solothurn"
        ping = hybrid.execute("ping", {})
        assert ping == {"pong": True}
        assert "backend_mode" not in ping
    finally:
        hybrid.close()
    assert headless.calls == []
    assert headless.closed is False  # never instantiated, so nothing to close
    assert desktop.is_available() is False  # closed by hybrid


def test_hybrid_falls_back_to_headless_when_bridge_down(tmp_path):
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        headless_factory=lambda: headless,
        host="127.0.0.1",
        port=free_port(),
        state_file=tmp_path / "missing.json",
        health_timeout=0.5,
    )
    try:
        result = hybrid.execute("check_environment", {})
        assert result["backend_mode"] == "headless"
        assert result["desktop_bridge_available"] is False
        assert result["qgis_version"] == "3.44.15-Solothurn"
        assert headless.calls == [("check_environment", {})]
        assert hybrid.execute("ping", {}) == {
            "qgis_version": "3.44.15-Solothurn",
            "worker": True,
        }
    finally:
        hybrid.close()
    assert headless.closed is True


def test_hybrid_falls_back_when_bridge_drops_mid_request(tmp_path):
    desktop = ScriptedDesktop(
        execute_error=BackendError("bridge died", code=BRIDGE_UNAVAILABLE)
    )
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    try:
        result = hybrid.execute("check_environment", {})
    finally:
        hybrid.close()
    assert result["backend_mode"] == "headless"
    assert result["desktop_bridge_available"] is False
    assert headless.calls == [("check_environment", {})]


def test_hybrid_close_closes_instantiated_backends():
    desktop = ScriptedDesktop(health={"ok": True})
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    assert hybrid.execute("ping", {}) == {"from": "desktop", "action": "ping"}
    desktop.health = {"ok": False}
    assert hybrid.execute("ping", {}) == {
        "qgis_version": "3.44.15-Solothurn",
        "worker": True,
    }
    assert headless.calls == [("ping", {})]

    hybrid.close()
    assert desktop.closed is True
    assert headless.closed is True
    assert hybrid.desktop_backend is None
    assert hybrid.headless_backend is None


def test_hybrid_does_not_swallow_unauthorized(bridge, tmp_path):
    desktop = make_backend(bridge, tmp_path, token="wrong-token")
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    try:
        with pytest.raises(BackendError) as excinfo:
            hybrid.execute("ping", {})
    finally:
        hybrid.close()
    assert excinfo.value.code == BRIDGE_UNAUTHORIZED
    assert headless.calls == []


def test_hybrid_does_not_swallow_unauthorized_health(tmp_path):
    desktop = ScriptedDesktop(
        health=BackendError("bad token", code=BRIDGE_UNAUTHORIZED)
    )
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    try:
        with pytest.raises(BackendError) as excinfo:
            hybrid.execute("ping", {})
    finally:
        hybrid.close()
    assert excinfo.value.code == BRIDGE_UNAUTHORIZED
    assert headless.calls == []


def test_hybrid_does_not_swallow_action_errors(tmp_path):
    desired = error_payload("ACTION_ERROR", "domain failure", {"step": "buffer"})
    mock = MockBridge(token=SERVER_TOKEN, action_errors={"buffer_layer": desired})
    with mock:
        desktop = make_backend(mock, tmp_path)
        headless = FakeHeadless()
        hybrid = HybridQGISBackend(
            desktop_factory=lambda: desktop, headless_factory=lambda: headless
        )
        try:
            with pytest.raises(BackendError) as excinfo:
                hybrid.execute("buffer_layer", {"distance_m": 10})
        finally:
            hybrid.close()
    assert excinfo.value.code == "ACTION_ERROR"
    assert excinfo.value.details == {"step": "buffer"}
    assert headless.calls == []


def test_hybrid_does_not_swallow_invalid_params(tmp_path):
    desktop = ScriptedDesktop(
        execute_error=BackendError("bad params", code="INVALID_PARAMS")
    )
    headless = FakeHeadless()
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: desktop, headless_factory=lambda: headless
    )
    try:
        with pytest.raises(BackendError) as excinfo:
            hybrid.execute("buffer_layer", {})
    finally:
        hybrid.close()
    assert excinfo.value.code == "INVALID_PARAMS"
    assert headless.calls == []


def test_hybrid_execute_after_close(bridge, tmp_path):
    hybrid = HybridQGISBackend(
        desktop_factory=lambda: make_backend(bridge, tmp_path),
        headless_factory=FakeHeadless,
    )
    hybrid.close()
    hybrid.close()
    with pytest.raises(BackendError) as excinfo:
        hybrid.execute("ping", {})
    assert excinfo.value.code == "BACKEND_CLOSED"


# ---------------------------------------------------------------------------
# create_backend factory
# ---------------------------------------------------------------------------


def test_create_backend_headless():
    backend = create_backend("headless", autostart=False)
    assert isinstance(backend, HeadlessWorkerBackend)
    try:
        assert backend.timeout == 300.0
        assert backend.startup_timeout == 180.0
    finally:
        backend.close()


def test_create_backend_desktop_aliases(tmp_path):
    for mode in ("desktop", "desktop-live", "desktop_live", " DESKTOP "):
        backend = create_backend(
            mode,
            host="127.0.0.1",
            port=18765,
            state_file=tmp_path / "missing.json",
            timeout=1.0,
        )
        assert isinstance(backend, DesktopBridgeBackend), mode
        assert backend.timeout == 1.0
        backend.close()


def test_create_backend_auto(tmp_path):
    backend = create_backend(
        "auto",
        host="127.0.0.1",
        port=18765,
        state_file=tmp_path / "missing.json",
        timeout=1.0,
        startup_timeout=2.0,
        autostart=False,
    )
    assert isinstance(backend, HybridQGISBackend)
    try:
        desktop = backend.desktop_factory()
        headless = backend.headless_factory()
        assert isinstance(desktop, DesktopBridgeBackend)
        assert desktop.timeout == 1.0
        assert isinstance(headless, HeadlessWorkerBackend)
        assert headless.timeout == 1.0
        assert headless.startup_timeout == 2.0
        assert headless._process is None  # autostart=False, lazily spawned
        desktop.close()
        headless.close()
    finally:
        backend.close()


def test_create_backend_default_is_headless(tmp_path):
    backend = create_backend(autostart=False)
    assert isinstance(backend, HeadlessWorkerBackend)
    assert backend.timeout == 300.0
    assert backend.startup_timeout == 180.0
    backend.close()


def test_create_backend_uses_env_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_BACKEND", "desktop")
    backend = create_backend(
        host="127.0.0.1", port=18765, state_file=tmp_path / "missing.json"
    )
    assert isinstance(backend, DesktopBridgeBackend)
    backend.close()

    monkeypatch.setenv("GISMAP_BACKEND", "auto")
    hybrid = create_backend(state_file=tmp_path / "missing.json", autostart=False)
    assert isinstance(hybrid, HybridQGISBackend)
    hybrid.close()


def test_create_backend_rejects_unknown_mode():
    with pytest.raises(BackendError) as excinfo:
        create_backend("not-a-mode")
    assert excinfo.value.code == "INVALID_BACKEND_MODE"
    assert excinfo.value.details["mode"] == "not-a-mode"
    assert "auto" in excinfo.value.details["supported"]


# ---------------------------------------------------------------------------
# server.py wiring
# ---------------------------------------------------------------------------


def _server_manager(server) -> BackendManager | None:
    fn = server._tool_manager.get_tool("check_qgis_environment").fn
    for cell in getattr(fn, "__closure__", ()) or ():
        try:
            value = cell.cell_contents
        except ValueError:  # pragma: no cover - empty cells
            continue
        if isinstance(value, BackendManager):
            return value
    return None  # pragma: no cover - defensive


def test_server_uses_desktop_backend_end_to_end(bridge, tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_BACKEND", "desktop")
    monkeypatch.setenv(ENV_BRIDGE_HOST, bridge.host)
    monkeypatch.setenv(ENV_BRIDGE_PORT, str(bridge.port))
    monkeypatch.setenv(ENV_BRIDGE_TOKEN, SERVER_TOKEN)
    monkeypatch.setenv(ENV_BRIDGE_STATE_FILE, str(tmp_path / "missing.json"))

    server = create_server()
    names = {tool.name for tool in server._tool_manager.list_tools()}
    assert len(names) == 17
    assert "check_qgis_environment" in names

    manager = _server_manager(server)
    assert manager is not None
    try:
        result = server._tool_manager.get_tool("check_qgis_environment").fn()
        assert result["ok"] is True
        assert result["qgis_version"] == "3.44.15-Solothurn"
        assert bridge.actions == ["check_environment"]
        entry = bridge.rpc_requests[-1]
        assert entry["headers"]["Authorization"] == f"Bearer {SERVER_TOKEN}"
    finally:
        manager.close()


def test_default_backend_passes_worker_timeouts(monkeypatch):
    captured: dict = {}

    def fake_create_backend(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("GISMAP_WORKER_TIMEOUT", "42")
    monkeypatch.setenv("GISMAP_WORKER_STARTUP_TIMEOUT", "7")
    monkeypatch.setattr(server_module, "create_backend", fake_create_backend)
    assert server_module._default_backend() is not None
    assert captured == {"timeout": 42.0, "startup_timeout": 7.0}


def test_default_backend_uses_env_mode(monkeypatch):
    calls: list = []

    def fake_create_backend(**kwargs):
        calls.append(kwargs)
        return object()

    monkeypatch.setenv("GISMAP_BACKEND", "auto")
    monkeypatch.setattr(server_module, "create_backend", fake_create_backend)
    server_module._default_backend()
    assert len(calls) == 1
