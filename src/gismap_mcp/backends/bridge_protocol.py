"""Shared constants and helpers for the GISMap Desktop Bridge protocol v1.0.

The desktop bridge is a loopback-only HTTP/1.1 JSON-RPC endpoint served by the
QGIS Desktop Plugin (``qgis_desktop_plugin``).  This module is deliberately
transport-agnostic and import-light so both the client backend and the test
suite can use it without pulling in PyQGIS.

Wire contract (v1.0)
--------------------
``GET /health`` returns::

    {"ok": true, "protocol_version": "1.0", "mode": "desktop",
     "auth_required": true, ...}

``POST /rpc`` accepts::

    {"jsonrpc": "2.0", "id": "<request-id>", "action": "<action>", "params": {}}

and answers::

    {"jsonrpc": "2.0", "id": "<request-id>", "ok": true, "result": {}}
    {"jsonrpc": "2.0", "id": "<request-id-or-null>", "ok": false,
     "error": {"code": "<CODE>", "message": "<msg>", "details": {}}}

Only Python's standard library is used (``urllib``/``http.client``) so no extra
runtime dependency is added to ``pyproject.toml``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from gismap_mcp.backends.base import BackendError

LOGGER = logging.getLogger(__name__)

#: Version of the Desktop Bridge wire protocol implemented by this client.
BRIDGE_PROTOCOL_VERSION = "1.0"

#: Loopback host used unless overridden by ``GISMAP_BRIDGE_HOST``.
DEFAULT_BRIDGE_HOST = "127.0.0.1"

#: Loopback port used unless overridden by ``GISMAP_BRIDGE_PORT``.
DEFAULT_BRIDGE_PORT = 18765

#: Socket timeout (seconds) for a full ``POST /rpc`` round-trip.
DEFAULT_BRIDGE_TIMEOUT_SECONDS = 120.0

#: Socket timeout (seconds) for the lightweight ``GET /health`` probe.
DEFAULT_HEALTH_TIMEOUT_SECONDS = 2.0

ENV_BRIDGE_HOST = "GISMAP_BRIDGE_HOST"
ENV_BRIDGE_PORT = "GISMAP_BRIDGE_PORT"
ENV_BRIDGE_TOKEN = "GISMAP_BRIDGE_TOKEN"
ENV_BRIDGE_STATE_FILE = "GISMAP_BRIDGE_STATE_FILE"
ENV_BRIDGE_ALLOW_REMOTE = "GISMAP_BRIDGE_ALLOW_REMOTE"

#: Standard bridge error codes from the frozen protocol contract.
BRIDGE_UNAUTHORIZED = "BRIDGE_UNAUTHORIZED"
BRIDGE_UNAVAILABLE = "BRIDGE_UNAVAILABLE"
BRIDGE_TIMEOUT = "BRIDGE_TIMEOUT"
BRIDGE_PROTOCOL_ERROR = "BRIDGE_PROTOCOL_ERROR"
BRIDGE_UNSAFE_HOST = "BRIDGE_UNSAFE_HOST"
BACKEND_CLOSED = "BACKEND_CLOSED"

BRIDGE_ERROR_CODES = (
    BRIDGE_UNAUTHORIZED,
    BRIDGE_UNAVAILABLE,
    BRIDGE_TIMEOUT,
    BRIDGE_PROTOCOL_ERROR,
    BRIDGE_UNSAFE_HOST,
    BACKEND_CLOSED,
)

#: Hosts that are always safe to talk to.  Anything else is rejected unless the
#: caller explicitly opts in (``allow_remote=True`` / ``GISMAP_BRIDGE_ALLOW_REMOTE=1``).
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def default_bridge_state_path() -> Path:
    """Return the discovery-state file path written by the QGIS plugin.

    ``GISMAP_BRIDGE_STATE_FILE`` overrides the default ``~/.gismap/bridge.json``.
    """

    override = os.environ.get(ENV_BRIDGE_STATE_FILE, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".gismap" / "bridge.json"


def is_loopback_host(host: str) -> bool:
    """Return ``True`` for loopback literals accepted by the bridge."""

    if not isinstance(host, str):
        return False
    candidate = host.strip().lower()
    if candidate.startswith("[") and candidate.endswith("]"):
        # IPv6 URL form, e.g. "[::1]".
        candidate = candidate[1:-1]
    return candidate in LOOPBACK_HOSTS


def _remote_explicitly_allowed() -> bool:
    return os.environ.get(ENV_BRIDGE_ALLOW_REMOTE, "").strip() == "1"


def validate_bridge_host(host: str, *, allow_remote: bool = False) -> str:
    """Validate *host* and return it unchanged.

    Raises ``BackendError(code="BRIDGE_UNSAFE_HOST")`` for non-loopback hosts
    unless *allow_remote* is true or ``GISMAP_BRIDGE_ALLOW_REMOTE=1`` is set.
    An empty value falls back to :data:`DEFAULT_BRIDGE_HOST`.
    """

    candidate = (host or "").strip() or DEFAULT_BRIDGE_HOST
    if allow_remote or _remote_explicitly_allowed():
        return candidate
    if is_loopback_host(candidate):
        return candidate
    raise BackendError(
        f"Refusing to connect to non-loopback bridge host: {candidate!r}",
        code=BRIDGE_UNSAFE_HOST,
        details={
            "host": candidate,
            "allowed_hosts": sorted(LOOPBACK_HOSTS),
            "hint": (
                f"Set {ENV_BRIDGE_ALLOW_REMOTE}=1 or pass allow_remote=True to "
                "opt in to remote bridge hosts."
            ),
        },
    )


def read_bridge_state(path: Path | None = None) -> dict[str, Any] | None:
    """Read the plugin discovery file.

    Returns ``None`` when the file is missing, unreadable or does not contain a
    JSON object.  Discovery must never raise: a stale/corrupt file simply means
    "no bridge advertised".
    """

    state_path = (
        Path(path).expanduser() if path is not None else default_bridge_state_path()
    )
    try:
        raw = state_path.read_text(encoding="utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def build_rpc_request(
    request_id: str, action: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Build the ``POST /rpc`` request envelope."""

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "action": action,
        "params": dict(params or {}),
    }


def _protocol_error(message: str, **details: Any) -> BackendError:
    return BackendError(message, code=BRIDGE_PROTOCOL_ERROR, details=details)


def parse_rpc_response(
    raw_bytes: bytes, *, expected_id: str | None = None
) -> dict[str, Any]:
    """Parse and validate a ``POST /rpc`` response body.

    Raises ``BackendError(code="BRIDGE_PROTOCOL_ERROR")`` for a non-JSON body,
    an invalid envelope, or (for successful replies) a mismatched request id.
    Error replies are allowed to echo ``id: null`` -- the server cannot always
    correlate a failure -- so the structured error is passed through instead.
    """

    if isinstance(raw_bytes, (bytes, bytearray)):
        try:
            text = bytes(raw_bytes).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _protocol_error("Bridge response is not valid UTF-8") from exc
    elif isinstance(raw_bytes, str):
        text = raw_bytes
    else:
        raise _protocol_error(
            "Bridge response is not bytes or text",
            response_type=type(raw_bytes).__name__,
        )

    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise _protocol_error(
            "Bridge response is not valid JSON",
            body=text[:500],
        ) from exc

    if not isinstance(payload, dict):
        raise _protocol_error(
            "Bridge response envelope is not a JSON object",
            response_type=type(payload).__name__,
        )

    ok = payload.get("ok")
    if not isinstance(ok, bool):
        raise _protocol_error(
            "Bridge response is missing a boolean 'ok' field",
            response=payload,
        )

    # A success reply must carry the protocol version; error replies may be
    # emitted before the envelope is fully understood, so only require it when
    # present for those.
    version = payload.get("jsonrpc")
    if version is None and ok:
        raise _protocol_error("Bridge response is missing 'jsonrpc'", response=payload)
    if version is not None and version != "2.0":
        raise _protocol_error(
            f"Unsupported bridge JSON-RPC version: {version!r}", response=payload
        )

    if expected_id is not None and payload.get("id") != expected_id:
        if ok:
            raise _protocol_error(
                "Bridge response id does not match the request id",
                expected=expected_id,
                received=payload.get("id"),
            )
        LOGGER.debug(
            "Bridge error response id mismatch (expected %r, received %r); "
            "passing the structured error through",
            expected_id,
            payload.get("id"),
        )

    return payload


__all__ = [
    "BACKEND_CLOSED",
    "BRIDGE_ERROR_CODES",
    "BRIDGE_PROTOCOL_ERROR",
    "BRIDGE_PROTOCOL_VERSION",
    "BRIDGE_TIMEOUT",
    "BRIDGE_UNAUTHORIZED",
    "BRIDGE_UNAVAILABLE",
    "BRIDGE_UNSAFE_HOST",
    "DEFAULT_BRIDGE_HOST",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_BRIDGE_TIMEOUT_SECONDS",
    "DEFAULT_HEALTH_TIMEOUT_SECONDS",
    "ENV_BRIDGE_ALLOW_REMOTE",
    "ENV_BRIDGE_HOST",
    "ENV_BRIDGE_PORT",
    "ENV_BRIDGE_STATE_FILE",
    "ENV_BRIDGE_TOKEN",
    "LOOPBACK_HOSTS",
    "build_rpc_request",
    "default_bridge_state_path",
    "is_loopback_host",
    "parse_rpc_response",
    "read_bridge_state",
    "validate_bridge_host",
]
