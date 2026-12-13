"""Fake PyQGIS installation helpers for tests.

The fake worker is a tiny standalone Python script, not a copy of the real
``runner.py``; this keeps backend framing/recovery tests fast and independent of
a QGIS installation while still using a real subprocess and real pipes.
"""

from __future__ import annotations

import sys
from pathlib import Path

FAKE_WORKER_SOURCE = r"""
import json
import os
import sys
import time

sys.path.insert(0, os.environ["FAKE_GISMAP_SRC"])
from gismap_mcp.qgis_worker.protocol import encode_frame

out_fd = os.dup(sys.stdout.fileno())
sys.stdout = sys.stderr

def send(payload):
    os.write(out_fd, encode_frame(payload))

send({"jsonrpc": "2.0", "id": None, "ok": True, "event": "ready"})

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    request = json.loads(line)
    action = request.get("action")
    request_id = request.get("id")
    params = request.get("params") or {}

    if action == "ping":
        result = {"pong": True}
    elif action == "echo":
        result = {"echo": params}
    elif action == "stray_output":
        # Simulate a QGIS/GDAL banner leaking to stdout without corrupting frames.
        os.write(1, b"QGIS banner: not a protocol frame\n")
        print("another stdout line")
        result = {"clean": True}
    elif action == "error":
        send({"jsonrpc": "2.0", "id": request_id, "ok": False,
              "error": {"code": "FAKE_ERROR", "message": "boom", "details": {"x": 1}}})
        continue
    elif action == "sleep":
        time.sleep(float(params.get("seconds", 5)))
        result = {"slept": True}
    elif action == "crash":
        os._exit(23)
    elif action == "shutdown":
        send({"jsonrpc": "2.0", "id": request_id,
              "ok": True, "result": {"shutdown": True}})
        break
    else:
        send({"jsonrpc": "2.0", "id": request_id, "ok": False,
              "error": {"code": "UNKNOWN", "message": "unknown action", "details": {}}})
        continue

    send({"jsonrpc": "2.0", "id": request_id, "ok": True, "result": result})
"""


def write_fake_worker(tmp_path: Path) -> Path:
    worker = tmp_path / "fake_worker.py"
    worker.write_text(FAKE_WORKER_SOURCE, encoding="utf-8")
    return worker


def make_fake_installation(tmp_path: Path):
    """Create a minimal QGISInstallation pointing at a spawnable python."""

    from gismap_mcp.qgis_env import QGISInstallation

    root = tmp_path / "qgis"
    prefix = root / "apps" / "qgis-ltr"
    (prefix / "python").mkdir(parents=True)
    (root / "bin").mkdir(parents=True)
    return QGISInstallation(
        root=root,
        prefix=prefix,
        python_executable=Path(sys.executable),
        python_home=None,
        source="test",
        is_ltr=True,
    )
