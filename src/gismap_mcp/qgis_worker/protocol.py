"""Newline-delimited JSON-RPC framing shared by the backend and worker.

A visible prefix is intentional.  QGIS, GDAL, Qt and third-party plugins can
write banners/warnings directly to the process stdout file descriptor, and a
``.bat`` launcher adds another layer where ``cmd.exe`` may echo commands.  The
reader ignores every line that does not start with :data:`FRAME_PREFIX`, so
protocol frames stay parseable even if stray stdout text appears.

The worker additionally redirects ``sys.stdout`` to ``sys.stderr`` while PyQGIS
is running and writes frames to a duplicated original stdout descriptor.
"""

from __future__ import annotations

import json
from typing import Any

FRAME_PREFIX = "@@GISMAP-RPC@@"
ENCODING = "utf-8"
MAX_FRAME_BYTES = 64 * 1024 * 1024


class ProtocolError(ValueError):
    """Malformed protocol frame."""


def encode_frame(payload: dict[str, Any]) -> bytes:
    """Serialize a response object as one UTF-8 framed line."""

    try:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Response is not JSON serialisable: {exc}") from exc
    return (FRAME_PREFIX + body + "\n").encode(ENCODING)


def decode_frame(line: str | bytes) -> dict[str, Any] | None:
    """Return the JSON object in *line*, or ``None`` for non-protocol output."""

    if isinstance(line, bytes):
        try:
            line = line.decode(ENCODING)
        except UnicodeDecodeError:
            return None
    line = line.rstrip("\r\n")
    if not line.startswith(FRAME_PREFIX):
        return None
    body = line[len(FRAME_PREFIX) :]
    if not body:
        raise ProtocolError("Empty protocol frame")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"Invalid JSON in protocol frame: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("Protocol frame must contain a JSON object")
    return payload
