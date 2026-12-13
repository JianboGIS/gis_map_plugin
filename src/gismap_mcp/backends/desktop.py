"""Live QGIS Desktop bridge backend and the dual-mode backend factory.

``DesktopBridgeBackend`` speaks the GISMap Desktop Bridge Protocol v1.0 to the
QGIS Desktop Plugin over loopback HTTP.  It is a drop-in ``QGISBackend``: the
MCP server keeps calling ``execute(action, params)`` and neither the 17 MCP
tools nor the tool payloads change.

``HybridQGISBackend`` implements ``GISMAP_BACKEND=auto``: prefer the live
desktop bridge when healthy, otherwise lazily start the headless PyQGIS worker.
Only *unavailability* triggers the fallback -- authentication failures and
domain/action errors are always surfaced to the caller.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.backends.bridge_protocol import (
    BRIDGE_PROTOCOL_ERROR,
    BRIDGE_TIMEOUT,
    BRIDGE_UNAUTHORIZED,
    BRIDGE_UNAVAILABLE,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_BRIDGE_TIMEOUT_SECONDS,
    DEFAULT_HEALTH_TIMEOUT_SECONDS,
    ENV_BRIDGE_ALLOW_REMOTE,
    ENV_BRIDGE_HOST,
    ENV_BRIDGE_PORT,
    ENV_BRIDGE_TOKEN,
    build_rpc_request,
    default_bridge_state_path,
    parse_rpc_response,
    read_bridge_state,
    validate_bridge_host,
)
from gismap_mcp.backends.headless import (
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    HeadlessWorkerBackend,
)

LOGGER = logging.getLogger(__name__)

ENV_BACKEND_MODE = "GISMAP_BACKEND"
DEFAULT_BACKEND_MODE = "headless"
SUPPORTED_BACKEND_MODES = ("headless", "desktop", "desktop-live", "auto")

#: Health-probe failures that mean "the bridge is not usable right now" and are
#: therefore safe to route around in auto mode.
_FALLBACK_ERROR_CODES = frozenset(
    {BRIDGE_UNAVAILABLE, BRIDGE_TIMEOUT, BRIDGE_PROTOCOL_ERROR}
)


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip() == "1"


def _is_timeout_reason(reason: Any) -> bool:
    """Return ``True`` when an OS/urllib failure reason describes a timeout."""

    if isinstance(reason, TimeoutError):
        return True
    text = str(reason).lower()
    return "timed out" in text or "timeout" in text


def _coerce_port(value: Any) -> int | None:
    """Best-effort conversion of a discovery/env port to a valid TCP port."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        return None
    if 1 <= port <= 65535:
        return port
    return None


def _format_host_for_url(host: str) -> str:
    """Bracket bare IPv6 literals so they can be used in an HTTP URL."""

    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _filter_kwargs(
    target: Callable[..., Any], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Keep only keyword arguments *target*'s signature accepts.

    This lets ``create_backend`` forward one options dict to several backend
    constructors with different parameters (``timeout`` is shared; ``host`` only
    applies to the desktop bridge, ``startup_timeout`` only to the worker).
    """

    if not kwargs:
        return {}
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins only
        return dict(kwargs)
    if any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    ):
        return dict(kwargs)
    return {key: value for key, value in kwargs.items() if key in parameters}


class DesktopBridgeBackend(QGISBackend):
    """HTTP client for the live QGIS Desktop bridge (protocol v1.0)."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        token: str | None = None,
        *,
        timeout: float = DEFAULT_BRIDGE_TIMEOUT_SECONDS,
        health_timeout: float = DEFAULT_HEALTH_TIMEOUT_SECONDS,
        state_file: str | Path | None = None,
        allow_remote: bool = False,
        auto_discover: bool = True,
    ) -> None:
        self.timeout = float(timeout)
        self.health_timeout = float(health_timeout)
        self.state_file = (
            Path(state_file).expanduser()
            if state_file is not None
            else default_bridge_state_path()
        )
        self.auto_discover = bool(auto_discover)
        self.allow_remote = bool(allow_remote) or _env_flag(ENV_BRIDGE_ALLOW_REMOTE)

        env_host = os.environ.get(ENV_BRIDGE_HOST, "").strip() or None
        env_port = _coerce_port(os.environ.get(ENV_BRIDGE_PORT))
        env_token = os.environ.get(ENV_BRIDGE_TOKEN, "").strip() or None

        # Explicit constructor arguments win over env vars, which win over the
        # discovery file.  Anything supplied by the caller or the environment is
        # "locked in" and never overwritten by a later discovery re-read.
        self._host_locked = host is not None or env_host is not None
        self._port_locked = port is not None or env_port is not None
        self._token_locked = token is not None or env_token is not None

        self._host = (
            str(host).strip() if host is not None else (env_host or DEFAULT_BRIDGE_HOST)
        )
        self._port = (
            _coerce_port(port) if port is not None else None
        ) or env_port or DEFAULT_BRIDGE_PORT
        if port is not None and _coerce_port(port) is None:
            raise BackendError(
                f"Invalid bridge port: {port!r}",
                code="INVALID_BRIDGE_PORT",
                details={"port": port},
            )
        self._token = token if token is not None else (env_token or "")

        state = read_bridge_state(self.state_file) if self.auto_discover else None
        self._state_signature = self._signature(state)
        if state:
            self._apply_state(state)

        self._lock = threading.RLock()
        self._closed = False

        # Fail fast on a non-loopback target (from args, env or discovery data).
        self._connection_target()

    # -- configuration -----------------------------------------------------
    @staticmethod
    def _signature(state: dict[str, Any] | None) -> str | None:
        if state is None:
            return None
        try:
            return json.dumps(state, sort_keys=True, default=str)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return repr(state)

    def _apply_state(self, state: dict[str, Any]) -> bool:
        """Merge discovery values into fields that are not explicitly locked."""

        changed = False
        if not self._host_locked:
            value = state.get("host")
            if isinstance(value, str) and value.strip() and value.strip() != self._host:
                self._host = value.strip()
                changed = True
        if not self._port_locked:
            value = _coerce_port(state.get("port"))
            if value is not None and value != self._port:
                self._port = value
                changed = True
        if not self._token_locked:
            value = state.get("token")
            if isinstance(value, str) and value and value != self._token:
                self._token = value
                changed = True
        return changed

    def _refresh_from_discovery(self) -> bool:
        """Re-read the discovery file; return ``True`` if the target changed."""

        if not self.auto_discover:
            return False
        if self._host_locked and self._port_locked and self._token_locked:
            return False
        state = read_bridge_state(self.state_file)
        signature = self._signature(state)
        if signature == self._state_signature:
            return False
        self._state_signature = signature
        if not state:
            return False
        return self._apply_state(state)

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def token(self) -> str:
        return self._token

    def _connection_target(self) -> tuple[str, int]:
        """Validate loopback safety and return ``(host, port)``."""

        host = validate_bridge_host(self._host, allow_remote=self.allow_remote)
        port = _coerce_port(self._port)
        if port is None:  # pragma: no cover - constructor validates
            raise BackendError(
                f"Invalid bridge port: {self._port!r}",
                code="INVALID_BRIDGE_PORT",
                details={"port": self._port},
            )
        return host, port

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise BackendError("Backend is closed", code="BACKEND_CLOSED")

    # -- transport ---------------------------------------------------------
    def _http_request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        """Perform one HTTP request, bypassing any system proxy.

        ``urllib`` honours ``HTTP_PROXY``/``HTTPS_PROXY`` from the environment
        by default; an empty :class:`urllib.request.ProxyHandler` guarantees
        loopback traffic can never be hijacked by a corporate proxy.
        """

        host, port = self._connection_target()
        url = f"http://{_format_host_for_url(host)}:{port}{path}"

        headers = {"Accept": "application/json"}
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=timeout) as response:
                return int(response.status), response.read()
        except urllib.error.HTTPError as exc:
            # 4xx/5xx responses still carry the structured protocol envelope.
            try:
                body = exc.read()
            except Exception:  # pragma: no cover - defensive
                body = b""
            return int(exc.code), body
        except urllib.error.URLError as exc:
            # urllib wraps connect-phase failures (including a connect timeout)
            # in URLError; this is the only phase where retrying against a
            # rediscovered target is safe.
            raise self._connection_error(
                url,
                getattr(exc, "reason", exc),
                timeout=timeout,
                phase="connect",
            ) from exc
        except TimeoutError as exc:
            # A raw TimeoutError comes from waiting for the response body, so the
            # server may already have executed the action: never auto-retry.
            raise self._timeout_error(url, timeout, exc, phase="response") from exc
        except OSError as exc:
            raise self._unavailable_error(url, exc) from exc

    def _connection_error(
        self,
        url: str,
        reason: Any,
        *,
        timeout: float | None = None,
        phase: str = "connect",
    ) -> BackendError:
        """Map an OS-level failure reason onto the protocol error codes.

        A closed loopback port surfaces as a rejected connection on most hosts,
        but virtualised/network-filtered hosts can report it as a connect
        timeout instead; both are structured and both are safe to retry after
        rediscovery.
        """

        if timeout is not None and _is_timeout_reason(reason):
            return self._timeout_error(url, timeout, reason, phase=phase)
        return self._unavailable_error(url, reason, phase=phase)

    def _should_retry_after_rediscovery(self, exc: BackendError) -> bool:
        """Only pre-response failures are safely retried against a new target."""

        if exc.code == BRIDGE_UNAVAILABLE:
            return True
        return (
            exc.code == BRIDGE_TIMEOUT
            and exc.details.get("phase") == "connect"
        )

    def _unavailable_error(
        self, url: str, reason: Any, *, phase: str = "connect"
    ) -> BackendError:
        host, port = self._host, self._port
        return BackendError(
            f"Cannot reach the QGIS Desktop bridge at {url}: {reason}",
            code=BRIDGE_UNAVAILABLE,
            details={
                "url": url,
                "host": host,
                "port": port,
                "phase": phase,
                "reason": str(reason),
            },
        )

    def _timeout_error(
        self, url: str, timeout: float, reason: Any, *, phase: str = "connect"
    ) -> BackendError:
        host, port = self._host, self._port
        return BackendError(
            f"QGIS Desktop bridge request timed out after {timeout:g}s ({url})",
            code=BRIDGE_TIMEOUT,
            details={
                "url": url,
                "host": host,
                "port": port,
                "phase": phase,
                "timeout_seconds": timeout,
                "reason": str(reason),
            },
        )

    @staticmethod
    def _decode_json(body: bytes) -> Any:
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            return None

    def _unauthorized_error(self, body: bytes, *, endpoint: str) -> BackendError:
        payload = self._decode_json(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            error = {}
        code = str(error.get("code") or BRIDGE_UNAUTHORIZED)
        if code == BRIDGE_UNAUTHORIZED:
            message = str(
                error.get("message")
                or "Bridge rejected the request: invalid or missing bearer token"
            )
        else:
            message = str(error.get("message") or "Bridge rejected the request")
        raw_details = error.get("details")
        details = dict(raw_details) if isinstance(raw_details, dict) else {}
        details.setdefault("endpoint", endpoint)
        details.setdefault("host", self._host)
        details.setdefault("port", self._port)
        return BackendError(message, code=BRIDGE_UNAUTHORIZED, details=details)

    # -- public API --------------------------------------------------------
    def health_check(self) -> dict[str, Any]:
        """Call ``GET /health`` and return the decoded payload.

        Raises a structured ``BackendError`` when the bridge is unreachable,
        rejects authentication, returns an invalid body, or reports
        ``ok: false``.
        """

        with self._lock:
            self._raise_if_closed()
            if (
                self.auto_discover
                and not self._host_locked
                and not self._port_locked
                and not self._token_locked
                and not self.state_file.exists()
            ):
                raise self._unavailable_error(
                    f"http://{_format_host_for_url(self._host)}:{self._port}/health",
                    f"Bridge discovery file not found: {self.state_file}",
                )
            self._refresh_from_discovery()
            try:
                status, body = self._http_request(
                    "GET", "/health", payload=None, timeout=self.health_timeout
                )
            except BackendError as exc:
                if (
                    self._should_retry_after_rediscovery(exc)
                    and self._refresh_from_discovery()
                ):
                    status, body = self._http_request(
                        "GET", "/health", payload=None, timeout=self.health_timeout
                    )
                else:
                    raise

            if status == 401:
                raise self._unauthorized_error(body, endpoint="/health")
            if status >= 400:
                raise BackendError(
                    f"Bridge health check failed with HTTP {status}",
                    code=BRIDGE_UNAVAILABLE,
                    details={
                        "endpoint": "/health",
                        "status": status,
                        "host": self._host,
                        "port": self._port,
                    },
                )
            payload = self._decode_json(body)
            if not isinstance(payload, dict):
                raise BackendError(
                    "Bridge health check returned a non-JSON object",
                    code=BRIDGE_PROTOCOL_ERROR,
                    details={
                        "endpoint": "/health",
                        "body": body[:500].decode("utf-8", "replace"),
                    },
                )
            if payload.get("ok") is not True:
                raise BackendError(
                    "Bridge reports that it is not healthy",
                    code=BRIDGE_UNAVAILABLE,
                    details={"endpoint": "/health", "response": payload},
                )
            return payload

    def is_available(self) -> bool:
        """Return ``True`` only when ``GET /health`` succeeds with ``ok: true``."""

        try:
            payload = self.health_check()
        except BackendError:
            return False
        except Exception:  # pragma: no cover - never let a probe raise
            LOGGER.debug("Unexpected bridge health probe failure", exc_info=True)
            return False
        return payload.get("ok") is True

    def execute(
        self, action: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send ``action`` over ``POST /rpc`` and return the ``result`` object."""

        if not action or not isinstance(action, str):
            raise BackendError(
                "action must be a non-empty string", code="INVALID_ACTION"
            )
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise BackendError("params must be a dict", code="INVALID_PARAMS")
        if action in ("create_map_layout", "run_qgis_algorithm"):
            from .publication import dispatch
            planned = dispatch(self, action, params)
            if planned is not None:
                return planned

        with self._lock:
            self._raise_if_closed()
            if (
                self.auto_discover
                and not self._host_locked
                and not self._port_locked
                and not self._token_locked
                and not self.state_file.exists()
            ):
                raise self._unavailable_error(
                    f"http://{_format_host_for_url(self._host)}:{self._port}/health",
                    f"Bridge discovery file not found: {self.state_file}",
                )
            self._refresh_from_discovery()
            request_id = uuid.uuid4().hex
            request = build_rpc_request(request_id, action, params)
            try:
                status, body = self._http_request(
                    "POST", "/rpc", payload=request, timeout=self.timeout
                )
            except BackendError as exc:
                if (
                    self._should_retry_after_rediscovery(exc)
                    and self._refresh_from_discovery()
                ):
                    LOGGER.info(
                        "Retrying %s after bridge rediscovery (target -> %s:%s)",
                        action,
                        self._host,
                        self._port,
                    )
                    status, body = self._http_request(
                        "POST", "/rpc", payload=request, timeout=self.timeout
                    )
                else:
                    raise
            return self._parse_rpc_http(
                status, body, request_id=request_id, action=action
            )

    def _parse_rpc_http(
        self,
        status: int,
        body: bytes,
        *,
        request_id: str,
        action: str,
    ) -> dict[str, Any]:
        if status == 401:
            raise self._unauthorized_error(body, endpoint="/rpc")

        payload = parse_rpc_response(body, expected_id=request_id)

        if status != 200 and payload.get("ok") is True:
            raise BackendError(
                f"Bridge returned HTTP {status} with a success envelope",
                code=BRIDGE_PROTOCOL_ERROR,
                details={"status": status, "action": action},
            )

        if payload.get("ok") is False:
            error = payload.get("error")
            if not isinstance(error, dict):
                raise BackendError(
                    "Bridge returned an error response without an error object",
                    code=BRIDGE_PROTOCOL_ERROR,
                    details={"status": status, "response": payload},
                )
            details = error.get("details")
            raise BackendError(
                str(error.get("message") or f"Bridge action {action!r} failed"),
                code=str(error.get("code") or "BRIDGE_ERROR"),
                details=dict(details) if isinstance(details, dict) else {},
            )

        result = payload.get("result")
        if not isinstance(result, dict):
            raise BackendError(
                "Bridge returned a non-object result",
                code=BRIDGE_PROTOCOL_ERROR,
                details={
                    "action": action,
                    "result_type": type(result).__name__,
                },
            )
        return result

    # -- live desktop convenience wrappers ---------------------------------
    def desktop_get_state(self) -> dict[str, Any]:
        return self.execute("desktop_get_state", {})

    def desktop_sync_layer(
        self, layer_path: str | None = None, **params: Any
    ) -> dict[str, Any]:
        payload = dict(params)
        if layer_path is not None:
            payload.setdefault("layer_path", str(layer_path))
        return self.execute("desktop_sync_layer", payload)

    def desktop_zoom_to(
        self, bbox: Sequence[float] | None = None, **params: Any
    ) -> dict[str, Any]:
        payload = dict(params)
        if bbox is not None:
            payload.setdefault("bbox", [float(value) for value in bbox])
        return self.execute("desktop_zoom_to", payload)

    def desktop_refresh_canvas(self, **params: Any) -> dict[str, Any]:
        return self.execute("desktop_refresh_canvas", dict(params))

    def desktop_load_project(
        self, project_path: str | None = None, **params: Any
    ) -> dict[str, Any]:
        payload = dict(params)
        if project_path is not None:
            payload.setdefault("project_path", str(project_path))
        return self.execute("desktop_load_project", payload)

    def close(self) -> None:
        """Mark the backend closed.  Idempotent; holds no persistent sockets."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._token = ""


class HybridQGISBackend(QGISBackend):
    """``GISMAP_BACKEND=auto``: prefer the desktop bridge, fall back to headless."""

    def __init__(
        self,
        *,
        desktop_factory: Callable[[], DesktopBridgeBackend] | None = None,
        headless_factory: Callable[[], QGISBackend] | None = None,
        **kwargs: Any,
    ) -> None:
        desktop_options = _filter_kwargs(DesktopBridgeBackend.__init__, kwargs)
        headless_options = _filter_kwargs(HeadlessWorkerBackend.__init__, kwargs)
        self.desktop_factory: Callable[[], DesktopBridgeBackend] = (
            desktop_factory or (lambda: DesktopBridgeBackend(**desktop_options))
        )
        self.headless_factory: Callable[[], QGISBackend] = (
            headless_factory or (lambda: HeadlessWorkerBackend(**headless_options))
        )

        self._desktop: DesktopBridgeBackend | None = None
        self._headless: QGISBackend | None = None
        self._lock = threading.RLock()
        self._closed = False

    @property
    def desktop_backend(self) -> DesktopBridgeBackend | None:
        return self._desktop

    @property
    def headless_backend(self) -> QGISBackend | None:
        return self._headless

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise BackendError("Backend is closed", code="BACKEND_CLOSED")

    def _ensure_desktop(self) -> DesktopBridgeBackend:
        if self._desktop is None:
            self._desktop = self.desktop_factory()
        return self._desktop

    def _ensure_headless(self) -> QGISBackend:
        if self._headless is None:
            self._headless = self.headless_factory()
        return self._headless

    def _desktop_healthy(self, desktop: DesktopBridgeBackend) -> bool:
        """Probe the bridge; only unavailability is routable to headless.

        Authentication and configuration failures are raised so auto mode never
        silently masks a token/host misconfiguration.
        """

        try:
            payload = desktop.health_check()
        except BackendError as exc:
            if exc.code in _FALLBACK_ERROR_CODES:
                LOGGER.debug(
                    "Desktop bridge unavailable (%s); falling back to headless",
                    exc.code,
                )
                return False
            raise
        except Exception:
            LOGGER.debug("Desktop bridge probe failed unexpectedly", exc_info=True)
            return False
        return payload.get("ok") is True

    def prewarm(self) -> None:
        """Warm the fallback headless worker when the desktop bridge is offline."""

        with self._lock:
            if self._closed:
                return
            desktop = self._ensure_desktop()
            try:
                if self._desktop_healthy(desktop):
                    return
            except Exception:
                return
            backend = self._ensure_headless()
        starter = getattr(backend, "start", None)
        if callable(starter):
            starter()

    def execute(
        self, action: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not action or not isinstance(action, str):
            raise BackendError(
                "action must be a non-empty string", code="INVALID_ACTION"
            )
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise BackendError("params must be a dict", code="INVALID_PARAMS")

        backend: QGISBackend | None = None
        with self._lock:
            self._raise_if_closed()
            desktop = self._ensure_desktop()
            if self._desktop_healthy(desktop):
                result: dict[str, Any] | None = None
                try:
                    result = desktop.execute(action, params)
                except BackendError as exc:
                    if exc.code != BRIDGE_UNAVAILABLE:
                        raise
                    LOGGER.info(
                        "Desktop bridge dropped during %r (%s); using headless backend",
                        action,
                        exc,
                    )
                if result is not None:
                    if action == "check_environment":
                        return {**result, "backend_mode": "desktop"}
                    return result

            backend = self._ensure_headless()

        # Execute headless outside the hybrid lock so concurrent callers use
        # HeadlessWorkerBackend's multi-worker pool without serializing.
        assert backend is not None
        result = backend.execute(action, params)
        if action == "check_environment":
            payload = dict(result)
            payload["backend_mode"] = "headless"
            payload.setdefault("desktop_bridge_available", False)
            return payload
        return result

    def close(self) -> None:
        """Close the desktop and headless backends if they were created."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            desktop, self._desktop = self._desktop, None
            headless, self._headless = self._headless, None
        for backend in (desktop, headless):
            if backend is None:
                continue
            try:
                backend.close()
            except Exception:  # pragma: no cover - close must never raise
                LOGGER.exception("Error while closing a hybrid sub-backend")


def create_backend(mode: str | None = None, **kwargs: Any) -> QGISBackend:
    """Build the configured backend.

    *mode* defaults to ``GISMAP_BACKEND`` and then to ``"headless"``.  Accepted
    values are ``headless``, ``desktop``/``desktop-live`` and ``auto``; anything
    else raises ``BackendError(code="INVALID_BACKEND_MODE")``.
    """

    raw = mode if mode is not None else os.environ.get(ENV_BACKEND_MODE)
    normalised = str(raw).strip().lower().replace("_", "-") if raw is not None else ""

    if normalised in ("", DEFAULT_BACKEND_MODE):
        options = _filter_kwargs(HeadlessWorkerBackend.__init__, kwargs)
        if "timeout" not in options:
            options["timeout"] = float(
                os.environ.get("GISMAP_WORKER_TIMEOUT", DEFAULT_TIMEOUT_SECONDS)
            )
        if "startup_timeout" not in options:
            options["startup_timeout"] = float(
                os.environ.get(
                    "GISMAP_WORKER_STARTUP_TIMEOUT", DEFAULT_STARTUP_TIMEOUT_SECONDS
                )
            )
        return HeadlessWorkerBackend(**options)

    if normalised in ("desktop", "desktop-live"):
        options = _filter_kwargs(DesktopBridgeBackend.__init__, kwargs)
        return DesktopBridgeBackend(**options)

    if normalised == "auto":
        return HybridQGISBackend(**kwargs)

    raise BackendError(
        f"Unsupported backend mode: {raw!r}",
        code="INVALID_BACKEND_MODE",
        details={
            "mode": None if raw is None else str(raw),
            "supported": list(SUPPORTED_BACKEND_MODES),
        },
    )


__all__ = [
    "DEFAULT_BACKEND_MODE",
    "DesktopBridgeBackend",
    "ENV_BACKEND_MODE",
    "HybridQGISBackend",
    "SUPPORTED_BACKEND_MODES",
    "create_backend",
]
