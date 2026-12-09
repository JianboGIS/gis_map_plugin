from __future__ import annotations

import time

import pytest

from gismap_mcp.backends.base import BackendError
from gismap_mcp.backends.headless import (
    HeadlessWorkerBackend,
    WorkerCrashed,
    WorkerTimeout,
)
from gismap_mcp.qgis_worker.protocol import FRAME_PREFIX, decode_frame, encode_frame
from tests.fakes import make_fake_installation, write_fake_worker


@pytest.fixture()
def backend(tmp_path):
    installation = make_fake_installation(tmp_path)
    worker = write_fake_worker(tmp_path)
    b = HeadlessWorkerBackend(
        installation,
        runner=worker,
        timeout=10,
        startup_timeout=10,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "FAKE_GISMAP_SRC": str(
                __import__("pathlib").Path(__file__).resolve().parents[1] / "src"
            ),
        },
    )
    yield b
    b.close()


def test_protocol_roundtrip_and_prefix():
    payload = {"jsonrpc": "2.0", "id": "1", "ok": True, "result": {"名字": "北京"}}
    line = encode_frame(payload)
    assert line.startswith(FRAME_PREFIX.encode("utf-8"))
    assert line.endswith(b"\n")
    assert decode_frame(line) == payload


def test_protocol_ignores_noise_and_bad_frames():
    assert decode_frame("hello world") is None
    assert decode_frame(b"random bytes\n") is None
    with pytest.raises(Exception):
        decode_frame(FRAME_PREFIX + "not-json")


def test_ping_and_echo(backend):
    assert backend.execute("ping", {}) == {"pong": True}
    assert backend.execute("echo", {"a": 1, "中文": "值"}) == {
        "echo": {"a": 1, "中文": "值"}
    }


def test_stray_stdout_does_not_corrupt_frames(backend):
    assert backend.execute("stray_output", {}) == {"clean": True}
    stray = backend.stray_stdout()
    assert any("QGIS banner" in line for line in stray)


def test_worker_error_is_structured(backend):
    with pytest.raises(BackendError) as excinfo:
        backend.execute("error", {})
    assert excinfo.value.code == "FAKE_ERROR"
    assert excinfo.value.details == {"x": 1}


def test_timeout_kills_and_recovers(tmp_path):
    installation = make_fake_installation(tmp_path)
    worker = write_fake_worker(tmp_path)
    b = HeadlessWorkerBackend(
        installation,
        runner=worker,
        timeout=0.5,
        startup_timeout=10,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "FAKE_GISMAP_SRC": str(
                __import__("pathlib").Path(__file__).resolve().parents[1] / "src"
            ),
        },
    )
    try:
        with pytest.raises(WorkerTimeout):
            b.execute("sleep", {"seconds": 3})
        # A timed-out request must leave a usable, freshly spawned worker.
        assert b.execute("ping", {}) == {"pong": True}
    finally:
        b.close()


def test_crash_recovery(tmp_path):
    installation = make_fake_installation(tmp_path)
    worker = write_fake_worker(tmp_path)
    b = HeadlessWorkerBackend(
        installation,
        runner=worker,
        timeout=10,
        startup_timeout=10,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "FAKE_GISMAP_SRC": str(
                __import__("pathlib").Path(__file__).resolve().parents[1] / "src"
            ),
        },
    )
    try:
        with pytest.raises(WorkerCrashed):
            b.execute("crash", {})
        assert b.execute("ping", {}) == {"pong": True}
    finally:
        b.close()


def test_clean_shutdown(backend):
    process = backend._process
    backend.close()
    assert process.poll() is not None
    assert backend._process is None


def test_execute_after_close_raises(tmp_path):
    installation = make_fake_installation(tmp_path)
    worker = write_fake_worker(tmp_path)
    b = HeadlessWorkerBackend(
        installation,
        runner=worker,
        timeout=5,
        startup_timeout=10,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "FAKE_GISMAP_SRC": str(
                __import__("pathlib").Path(__file__).resolve().parents[1] / "src"
            ),
        },
    )
    b.close()
    with pytest.raises(BackendError):
        b.execute("ping", {})


def test_missing_installation_raises(monkeypatch):
    from gismap_mcp import backends

    def fail():
        raise RuntimeError("no qgis here")

    monkeypatch.setattr(backends.headless, "find_qgis", fail)
    with pytest.raises(RuntimeError):
        HeadlessWorkerBackend(installation=None, autostart=True, startup_timeout=1)
