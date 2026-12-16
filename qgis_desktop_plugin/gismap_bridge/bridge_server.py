"""Loopback HTTP transport and Qt main-thread dispatch."""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import socket
import tempfile
import threading
import weakref
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import PLUGIN_VERSION

LOGGER = logging.getLogger("gismap_bridge")
PROTOCOL_VERSION = "1.0"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
Invoker = Callable[[Callable[[], Any]], Any]


class BridgeError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = {} if details is None else details


def _shutdown_error():
    return BridgeError("BRIDGE_SHUTDOWN", "The desktop bridge is stopping")


class QtMainThreadInvoker:
    """Post callables to a QObject and return results to the calling thread."""

    def __init__(self):
        from qgis.PyQt.QtCore import QCoreApplication, QEvent, QObject, QThread

        app = QCoreApplication.instance()
        if app is None or QThread.currentThread() != app.thread():
            raise RuntimeError("Create the bridge dispatcher on the QGIS main thread")

        event_type = QEvent.Type(QEvent.registerEventType())
        self._lock = threading.Lock()
        self._pending: set[Future] = set()
        self._closed = False

        class CallEvent(QEvent):
            def __init__(self, callback, future):
                super().__init__(event_type)
                self.callback = callback
                self.future = future

        owner_ref = weakref.ref(self)

        class Receiver(QObject):
            def event(self, event):
                if event.type() != event_type:
                    return super().event(event)
                owner = owner_ref()
                if owner is None:
                    return True
                with owner._lock:
                    if event.future not in owner._pending:
                        return True
                    owner._pending.remove(event.future)
                try:
                    event.future.set_result(event.callback())
                except BaseException as exc:
                    event.future.set_exception(exc)
                return True

        self._receiver = Receiver()
        self._post_event = QCoreApplication.postEvent
        self._event = CallEvent
        self._is_main_thread = lambda: QThread.currentThread() == app.thread()

    def __call__(self, callback):
        future = Future()
        on_main_thread = self._is_main_thread()
        with self._lock:
            if self._closed:
                raise _shutdown_error()
            if not on_main_thread:
                self._pending.add(future)
                try:
                    self._post_event(self._receiver, self._event(callback, future))
                except BaseException:
                    self._pending.remove(future)
                    raise
        if on_main_thread:
            return callback()
        return future.result()

    def close(self):
        with self._lock:
            self._closed = True
            for future in self._pending:
                future.set_exception(_shutdown_error())
            self._pending.clear()


@dataclass
class BridgeConfig:
    host: str = field(
        default_factory=lambda: os.environ.get("GISMAP_BRIDGE_HOST", "127.0.0.1")
    )
    port: int = field(
        default_factory=lambda: int(os.environ.get("GISMAP_BRIDGE_PORT", "18765"))
    )
    token: str | None = field(default=None, repr=False)
    state_file: str | Path = field(
        default_factory=lambda: os.environ.get(
            "GISMAP_BRIDGE_STATE_FILE", str(Path.home() / ".gismap" / "bridge.json")
        )
    )
    allow_remote: bool = field(
        default_factory=lambda: os.environ.get("GISMAP_BRIDGE_ALLOW_REMOTE") == "1"
    )
    max_body_bytes: int = 16 * 1024 * 1024
    qgis_version: str = "unknown"
    plugin_version: str = PLUGIN_VERSION


class _IPv4HTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


class _IPv6HTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    allow_reuse_address = True


def _error_payload(request_id, code, message, details=None):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "ok": False,
        "error": {
            "code": code,
            "message": message,
            "details": {} if details is None else details,
        },
    }


def _reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, format, *args):
        LOGGER.debug("HTTP %s", format % args)

    def _send_json(self, status, data, *, allow=None):
        body = json.dumps(data, allow_nan=False, ensure_ascii=True).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler uses 501 when a method has no do_* handler.
        if code == 501:
            self._method_not_allowed()
            return
        self._send_json(
            code,
            _error_payload(
                None, "BRIDGE_PROTOCOL_ERROR", message or "Invalid HTTP request"
            ),
        )

    def _method_not_allowed(self):
        allow = "GET" if self.path.partition("?")[0] == "/health" else "POST"
        self._send_json(
            405,
            _error_payload(None, "BRIDGE_PROTOCOL_ERROR", "Method not allowed"),
            allow=allow,
        )

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/health":
            self._send_json(200, self.server.bridge.health())
        elif path == "/rpc":
            self._method_not_allowed()
        else:
            self.send_error(404, "Unknown bridge endpoint")

    def do_POST(self):
        path = self.path.partition("?")[0]
        if path == "/health":
            self._method_not_allowed()
            return
        if path != "/rpc":
            self.send_error(404, "Unknown bridge endpoint")
            return

        bridge = self.server.bridge
        authorization = self.headers.get_all("Authorization", [])
        bearer = authorization[0] if len(authorization) == 1 else ""
        scheme, _, provided = bearer.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            provided.encode("utf-8"), bridge.token.encode("utf-8")
        ):
            # WinSock can reset a connection closed with unread POST bytes
            # before the client sees our 401. Discard only a bounded body,
            # never parse it or submit an unauthenticated action to Qt.
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) == 1 and "Transfer-Encoding" not in self.headers:
                length = lengths[0]
                if length.isascii() and length.isdigit() and len(length) <= 8:
                    limit = min(bridge.config.max_body_bytes, 65536)
                    if 0 < int(length) <= limit:
                        self.request.settimeout(0.25)
                        try:
                            self.rfile.read(int(length))
                        except OSError:
                            pass
                        finally:
                            self.request.settimeout(10)
            self._send_json(
                401,
                _error_payload(
                    None, "BRIDGE_UNAUTHORIZED", "Invalid or missing bearer token"
                ),
            )
            return

        request_id = None
        try:
            request = self._read_request(bridge.config.max_body_bytes)
            request_id = request.get("id")
            if isinstance(request_id, bool) or not isinstance(
                request_id, (str, int, type(None))
            ):
                request_id = None
                raise ValueError("id must be a string, integer, or null")
            if request.get("jsonrpc") != "2.0" or "id" not in request:
                raise ValueError("jsonrpc must be 2.0 and id is required")
            action = request.get("action")
            if not isinstance(action, str) or not action.strip():
                raise ValueError("action must be a non-empty string")
            params = request.get("params", {})
        except (ValueError, RecursionError, TimeoutError) as exc:
            self._send_json(
                400, _error_payload(request_id, "BRIDGE_PROTOCOL_ERROR", str(exc))
            )
            return

        try:
            result = bridge._dispatch(self.server.stopping, action, params)
            self._send_json(
                200, {"jsonrpc": "2.0", "id": request_id, "ok": True, "result": result}
            )
        except BridgeError as exc:
            self._send_json(
                200, _error_payload(request_id, exc.code, str(exc), exc.details)
            )
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            LOGGER.debug("HTTP client disconnected while receiving a bridge response")
        except Exception:
            LOGGER.exception("Unexpected failure handling a desktop bridge request")
            self._send_json(
                500, _error_payload(request_id, "ACTION_ERROR", "Internal bridge error")
            )

    def _read_request(self, max_body_bytes):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Content-Type must be application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
        ):
            raise ValueError("A valid Content-Length header is required")
        length = int(lengths[0])
        if not 0 < length <= max_body_bytes:
            raise ValueError(
                f"Body length must be between 1 and {max_body_bytes} bytes"
            )
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("Incomplete request body")
        request = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")
        return request


class BridgeHTTPServer:
    def __init__(self, config: BridgeConfig, router, main_thread_invoker: Invoker):
        self.config = config
        self.router = router
        self._invoke = main_thread_invoker
        self._lock = threading.Lock()
        self._httpd = None
        self._thread = None
        self._state_identity = None
        self._state_path = Path(config.state_file).expanduser().absolute()
        self._token = config.token
        if self._token is None:
            self._token = os.environ.get(
                "GISMAP_BRIDGE_TOKEN"
            ) or secrets.token_urlsafe(32)
        if not self._token or any(not 33 <= ord(char) <= 126 for char in self._token):
            raise ValueError(
                "The bearer token must contain visible ASCII characters only"
            )

    @property
    def state_path(self):
        return self._state_path

    @property
    def token(self):
        return self._token

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def actual_port(self):
        httpd = self._httpd
        return httpd.server_port if httpd is not None else None

    def health(self):
        return {
            "ok": True,
            "protocol_version": PROTOCOL_VERSION,
            "mode": "desktop",
            "auth_required": True,
            "qgis_version": self.config.qgis_version,
            "plugin_version": self.config.plugin_version,
        }

    def start(self):
        with self._lock:
            if self.is_running:
                return
            host = self.config.host.lower()
            if host not in LOOPBACK_HOSTS and not self.config.allow_remote:
                raise ValueError(
                    "The bridge only binds to loopback unless allow_remote is enabled"
                )
            if not 0 <= self.config.port <= 65535 or self.config.max_body_bytes <= 0:
                raise ValueError("Invalid bridge port or body size limit")
            bind_host = "127.0.0.1" if host == "localhost" else host
            server_type = _IPv6HTTPServer if ":" in bind_host else _IPv4HTTPServer
            httpd = server_type((bind_host, self.config.port), _RequestHandler)
            httpd.bridge = self
            httpd.stopping = threading.Event()
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="gismap-bridge-http",
                daemon=True,
            )
            try:
                self._write_state(httpd.server_port)
                thread.start()
            except BaseException:
                httpd.server_close()
                self._remove_state()
                raise
            self._httpd = httpd
            self._thread = thread
            LOGGER.info("Desktop bridge started on %s:%d", bind_host, httpd.server_port)

    def _write_state(self, port):
        path = self.state_path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        state = {
            "protocol_version": PROTOCOL_VERSION,
            "host": self.config.host,
            "port": port,
            "token": self.token,
            "pid": os.getpid(),
            "qgis_version": self.config.qgis_version,
            "plugin_version": self.config.plugin_version,
            "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        fd, temporary = tempfile.mkstemp(prefix=".bridge-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(state, stream)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            stat = os.stat(temporary)
            os.replace(temporary, path)
            self._state_identity = (stat.st_dev, stat.st_ino)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _remove_state(self):
        if self._state_identity is None:
            return
        try:
            stat = self.state_path.stat()
            if (stat.st_dev, stat.st_ino) == self._state_identity:
                self.state_path.unlink()
        except FileNotFoundError:
            pass
        self._state_identity = None

    def _dispatch(self, stopping, action, params):
        def execute():
            if stopping.is_set():
                raise _shutdown_error()
            if not isinstance(params, dict):
                raise BridgeError("INVALID_PARAMS", "params must be a JSON object")
            return self.router.dispatch(action, params)

        if stopping.is_set():
            raise _shutdown_error()
        return self._invoke(execute)

    def stop(self):
        with self._lock:
            if self._httpd is None:
                return
            self._httpd.stopping.set()
            self._httpd.shutdown()
            self._httpd.server_close()
            self._thread.join()
            self._httpd = None
            self._thread = None
            try:
                self._remove_state()
            finally:
                close_router = getattr(self.router, "close", None)
                if callable(close_router):
                    try:
                        close_router()
                    except Exception:
                        LOGGER.debug(
                            "Ignoring error closing bridge router", exc_info=True
                        )
                LOGGER.info("Desktop bridge stopped")
