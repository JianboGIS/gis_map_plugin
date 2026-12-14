"""Persistent PyQGIS worker backend.

The backend owns a long-lived subprocess running in QGIS' Python runtime and
speaks newline-delimited JSON-RPC over stdin/stdout.  It is intentionally
transport-agnostic with respect to the MCP server: both sides only exchange
``execute(action, params)`` payloads.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Mapping

from gismap_mcp.backends.base import BackendError, QGISBackend
from gismap_mcp.paths import WORKER_RUNNER
from gismap_mcp.qgis_env import (
    QGISEnvironmentError,
    QGISInstallation,
    find_qgis,
    worker_failure_hints,
)
from gismap_mcp.qgis_worker.protocol import ProtocolError, decode_frame





LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_STARTUP_TIMEOUT_SECONDS = 180.0
STDERR_TAIL_LINES = 200


def _worker_failure_details(
    stderr: str, *, command: list[str] | None = None
) -> dict[str, Any]:
    """Diagnostics attached to worker crash/timeout errors.

    ``hints`` explains the most common startup failures (DLL path, PROJ data,
    wrong Python interpreter) so ``check_qgis_environment`` stays actionable.
    """

    details: dict[str, Any] = {
        "stderr": stderr,
        "hints": worker_failure_hints(stderr),
        "worker_isolated": True,
    }
    if command:
        details["command"] = list(command)
    return details


class WorkerTimeout(BackendError):
    def __init__(
        self, message: str, *, details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message, code="WORKER_TIMEOUT", details=details)


class WorkerCrashed(BackendError):
    def __init__(
        self, message: str, *, details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message, code="WORKER_CRASHED", details=details)


class _StderrCollector(threading.Thread):
    """Drain stderr continuously and keep a bounded tail for diagnostics."""

    def __init__(self, stream, *, tail_lines: int = STDERR_TAIL_LINES) -> None:
        super().__init__(name="gismap-worker-stderr", daemon=True)
        self.stream = stream
        self.lines: deque[str] = deque(maxlen=tail_lines)
        self._lock = threading.Lock()
        self._stopped = threading.Event()

    def run(self) -> None:
        try:
            assert self.stream is not None
            for raw in iter(self.stream.readline, b""):
                if not raw:
                    break
                if isinstance(raw, bytes):
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                else:
                    line = raw.rstrip("\r\n")
                with self._lock:
                    self.lines.append(line)
                if LOGGER.isEnabledFor(logging.DEBUG):
                    LOGGER.debug("worker stderr: %s", line)
        except (OSError, ValueError):
            pass
        finally:
            self._stopped.set()

    def stop(self, timeout: float = 2.0) -> None:
        self._stopped.wait(timeout)

    def tail(self, limit: int = 25) -> str:
        with self._lock:
            lines = list(self.lines)[-limit:]
        return "\n".join(lines)


class HeadlessWorkerBackend(QGISBackend):
    """Persistent, crash-recovering headless PyQGIS backend with lazy concurrency."""

    def __init__(
        self,
        installation: QGISInstallation | None = None,
        *,
        runner: str | Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
        env: Mapping[str, str] | None = None,
        popen_factory=None,
        autostart: bool = True,
        pool_size: int | None = None,
    ) -> None:
        self.installation = installation
        self.runner = Path(runner) if runner is not None else WORKER_RUNNER
        self.timeout = float(timeout)
        self.startup_timeout = float(startup_timeout)
        self.base_env = dict(os.environ if env is None else env)
        self._popen_factory = popen_factory or subprocess.Popen

        if pool_size is None:
            raw_pool = os.environ.get("GISMAP_WORKER_POOL", "").strip()
            if popen_factory is not None:
                resolved_pool = 1
            elif raw_pool.isdigit() and int(raw_pool) >= 1:
                resolved_pool = min(16, int(raw_pool))
            else:
                resolved_pool = min(4, max(2, (os.cpu_count() or 4) // 4))
        else:
            resolved_pool = max(1, int(pool_size))
        self.pool_size = resolved_pool

        self._process = None
        self._stderr: _StderrCollector | None = None
        self._responses: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._last_stderr = ""
        self._stray_stdout: deque[str] = deque(maxlen=50)
        self._started = False
        self._startup_event: dict[str, Any] | None = None
        self._last_exit_code: int | None = None
        self._primary_busy = False
        self._overflow_workers: list[HeadlessWorkerBackend] = []
        self._overflow_busy: list[bool] = []
        self._pool_cond = threading.Condition()
        self._inflight_outputs: set[str] = set()

        if autostart:
            self.start()

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise BackendError("Backend is closed", code="BACKEND_CLOSED")
            if self._process is not None and self._process.poll() is None:
                return
            self._spawn_locked()

    def _ensure_installation(self) -> QGISInstallation:
        if self.installation is None:
            try:
                self.installation = find_qgis()
            except QGISEnvironmentError as exc:
                # Surface the discovery diagnostics through the existing
                # check_qgis_environment error payload (same code the server
                # used for a bare message before) instead of losing them.
                raise BackendError(
                    str(exc),
                    code="QGIS_ENVIRONMENT_ERROR",
                    details=dict(getattr(exc, "details", None) or {}),
                ) from exc
        return self.installation

    def _spawn_locked(self) -> None:
        # A previous process may have died without going through terminate().
        if self._process is not None:
            self._terminate_locked()
        installation = self._ensure_installation()
        if not self.runner.exists():
            raise BackendError(
                f"Worker runner not found: {self.runner}",
                code="WORKER_RUNNER_MISSING",
            )

        env = installation.build_env(self.base_env)
        src_root = Path(__file__).resolve().parents[2]
        extra_paths = [str(src_root)]
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [p for p in [*extra_paths, existing_pythonpath] if p]
        )

        command = installation.build_python_command(self.runner)
        LOGGER.debug("Starting PyQGIS worker: %s", command)

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        # Minimal CI containers may not define HOME/USERPROFILE.  A missing
        # cwd makes Popen fail before the worker can even start, so fall back
        # to the platform temp directory.
        try:
            home = Path.home()
            cwd = str(home) if home.is_dir() else tempfile.gettempdir()
        except (OSError, RuntimeError):
            cwd = tempfile.gettempdir()

        try:
            process = self._popen_factory(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=cwd,
                bufsize=0,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise BackendError(
                f"Failed to start PyQGIS worker: {exc}",
                code="WORKER_SPAWN_ERROR",
                details=_worker_failure_details(
                    f"{exc.__class__.__name__}: {exc}", command=command
                ),
            ) from exc

        self._process = process
        self._responses = queue.Queue()
        self._stray_stdout.clear()
        self._stderr = _StderrCollector(process.stderr)
        self._stderr.start()
        self._reader = threading.Thread(
            target=self._read_stdout,
            args=(process, self._responses),
            name="gismap-worker-stdout",
            daemon=True,
        )
        self._reader.start()

        try:
            event = self._read_response(self.startup_timeout, during_startup=True)
        except WorkerCrashed:
            raise
        if not event or event.get("id") is not None or event.get("event") != "ready":
            # A fatal init response also arrives with id=None; surface it.
            message = (event or {}).get("error", {}).get("message") if event else None
            stderr = self.stderr_tail()
            self._terminate_locked()
            raise WorkerCrashed(
                f"PyQGIS worker did not become ready: {message or 'no ready event'}",
                details=_worker_failure_details(stderr, command=command),
            )
        self._startup_event = event
        self._started = True

    def _read_stdout(self, process, responses: queue.Queue) -> None:
        stream = process.stdout
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                if not raw:
                    break
                if isinstance(raw, str):
                    raw_bytes = raw.encode("utf-8", errors="replace")
                else:
                    raw_bytes = raw
                for line in raw_bytes.splitlines():
                    try:
                        payload = decode_frame(line)
                    except ProtocolError as exc:
                        LOGGER.warning("Discarding malformed worker frame: %s", exc)
                        continue
                    if payload is None:
                        text = line.decode("utf-8", errors="replace").strip()
                        if text:
                            self._stray_stdout.append(text)
                            LOGGER.debug("Ignoring stray worker stdout: %s", text[:300])
                        continue
                    responses.put(payload)
        except (OSError, ValueError):
            pass
        finally:
            responses.put(None)

    def _read_response(
        self,
        timeout: float,
        *,
        during_startup: bool = False,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._raise_timeout(timeout, during_startup=during_startup)
            try:
                payload = self._responses.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                process = self._process
                if process is not None and process.poll() is not None:
                    code = process.returncode
                    stderr = self.stderr_tail()
                    self._terminate_locked()
                    raise WorkerCrashed(
                        f"PyQGIS worker exited with code {code}",
                        details=_worker_failure_details(stderr),
                    ) from None
                continue
            if payload is None:
                process = self._process
                code = None
                if process is not None:
                    code = process.poll()
                    if code is None:
                        try:
                            code = process.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            code = process.poll()
                if self._stderr is not None:
                    self._stderr.stop(timeout=0.5)
                stderr = self.stderr_tail()
                self._terminate_locked()
                raise WorkerCrashed(
                    f"PyQGIS worker closed its stdout (exit code {code})",
                    details=_worker_failure_details(stderr),
                )
            return payload

    def _raise_timeout(self, timeout: float, *, during_startup: bool) -> None:
        process = self._process
        alive = process is not None and process.poll() is None
        phase = "startup" if during_startup else "request"
        hints = [
            (
                "Increase GISMAP_WORKER_STARTUP_TIMEOUT if QGIS is slow to start on "
                "this machine."
                if during_startup
                else "Increase GISMAP_WORKER_TIMEOUT for genuinely large datasets."
            ),
            (
                "Check the worker stderr tail in details.stderr; a cold QGIS + heavy "
                "plugin scan is the usual cause of startup timeouts."
            ),
        ]
        details = {
            "timeout_seconds": timeout,
            "process_alive": alive,
            "stderr": self.stderr_tail(),
            "hints": hints,
            "worker_isolated": True,
        }
        self._terminate_locked()
        raise WorkerTimeout(
            f"PyQGIS worker {phase} timed out after {timeout:g}s",
            details=details,
        )

    @staticmethod
    def _output_lock_key(params: Mapping[str, Any]) -> str | None:
        raw = params.get("output_path") or params.get("project_path")
        if isinstance(raw, str) and raw.strip() and not raw.startswith("mem://"):
            try:
                return os.path.normcase(os.path.realpath(os.path.expanduser(raw)))
            except OSError:
                return raw
        return None

    def _execute_primary_locked(
        self, action: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise BackendError("Backend is closed", code="BACKEND_CLOSED")
            if self._process is None or self._process.poll() is not None:
                self._spawn_locked()

            request_id = uuid.uuid4().hex
            request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "action": action,
                "params": params,
            }
            line = json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n"
            try:
                assert self._process.stdin is not None
                try:
                    self._process.stdin.write(line.encode("utf-8"))
                except TypeError:
                    # Popen(text=True) style test doubles accept str.
                    self._process.stdin.write(line)
                self._process.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                self._terminate_locked()
                raise WorkerCrashed(
                    f"Failed to write to PyQGIS worker: {exc}",
                    details={"stderr": self.stderr_tail()},
                ) from exc

            response = self._read_response(self.timeout)
            assert response is not None
            if response.get("id") != request_id:
                raise BackendError(
                    "PyQGIS worker returned a mismatched response id",
                    code="PROTOCOL_ERROR",
                    details={"expected": request_id, "received": response.get("id")},
                )
            if response.get("ok") is False:
                error = response.get("error") or {}
                raise BackendError(
                    str(error.get("message", "Worker request failed")),
                    code=str(error.get("code", "WORKER_ERROR")),
                    details=error.get("details") or {},
                )
            result = response.get("result")
            if not isinstance(result, dict):
                raise BackendError(
                    "PyQGIS worker returned a non-object result",
                    code="PROTOCOL_ERROR",
                    details={"result_type": type(result).__name__},
                )
            return result

    # -- public API --------------------------------------------------------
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
        if action in ("create_map_layout", "run_qgis_algorithm"):
            from .publication import dispatch
            planned = dispatch(self, action, params)
            if planned is not None:
                return planned

        if self.pool_size <= 1:
            return self._execute_primary_locked(action, params)

        if (
            action == "run_qgis_algorithm"
            and params.get("algorithm_id") == "gismap:batch"
            and isinstance(params.get("parameters"), Mapping)
        ):
            batch_params = params["parameters"]
            batch_action = str(batch_params.get("action") or "").strip()
            batch_items = batch_params.get("items")
            if (
                batch_action
                and isinstance(batch_items, list)
                and len(batch_items) > 1
                and not any(
                    isinstance(v, str) and v.startswith("mem://")
                    for item in batch_items
                    if isinstance(item, Mapping)
                    for v in item.values()
                )
            ):
                from concurrent.futures import ThreadPoolExecutor

                t0 = time.perf_counter()
                workers = min(
                    self.pool_size,
                    len(batch_items),
                    int(batch_params.get("max_workers") or self.pool_size),
                )
                with ThreadPoolExecutor(
                    max_workers=max(1, workers), thread_name_prefix="gismap-mp-batch"
                ) as pool:
                    results = list(
                        pool.map(
                            lambda it: self.execute(batch_action, dict(it)), batch_items
                        )
                    )
                elapsed = round(time.perf_counter() - t0, 4)
                return {
                    "algorithm_id": "gismap:batch",
                    "display_name": "GISMap Multi-Process Batch Executor",
                    "provider": "gismap",
                    "action": batch_action,
                    "count": len(results),
                    "results": results,
                    "output_paths": [
                        str(r["output_path"])
                        for r in results
                        if isinstance(r, Mapping)
                        and isinstance(r.get("output_path"), str)
                    ],
                    "algorithm": {
                        "id": "gismap:batch",
                        "elapsed_seconds": elapsed,
                        "messages": [],
                        "warnings": [],
                        "errors": [],
                    },
                }

        out_key = self._output_lock_key(params)
        slot_index: int | None = None
        selected_worker: HeadlessWorkerBackend | None = None

        with self._pool_cond:
            while True:
                if self._closed:
                    raise BackendError("Backend is closed", code="BACKEND_CLOSED")
                if out_key is not None and out_key in self._inflight_outputs:
                    self._pool_cond.wait(timeout=0.05)
                    continue
                if not self._primary_busy:
                    self._primary_busy = True
                    slot_index = -1
                    selected_worker = self
                    break
                # Look for an idle overflow worker, or allocate one up to pool_size
                for idx, busy in enumerate(self._overflow_busy):
                    if not busy:
                        self._overflow_busy[idx] = True
                        slot_index = idx
                        selected_worker = self._overflow_workers[idx]
                        break
                if selected_worker is not None:
                    break
                if 1 + len(self._overflow_workers) < self.pool_size:
                    new_worker = HeadlessWorkerBackend(
                        installation=self._ensure_installation(),
                        runner=self.runner,
                        timeout=self.timeout,
                        startup_timeout=self.startup_timeout,
                        env=self.base_env,
                        popen_factory=self._popen_factory,
                        autostart=False,
                        pool_size=1,
                    )
                    self._overflow_workers.append(new_worker)
                    self._overflow_busy.append(True)
                    slot_index = len(self._overflow_workers) - 1
                    selected_worker = new_worker
                    break
                self._pool_cond.wait(timeout=0.05)

            if out_key is not None:
                self._inflight_outputs.add(out_key)

        try:
            assert selected_worker is not None
            return selected_worker._execute_primary_locked(action, params)
        finally:
            with self._pool_cond:
                if out_key is not None:
                    self._inflight_outputs.discard(out_key)
                if slot_index == -1:
                    self._primary_busy = False
                elif slot_index is not None and slot_index < len(self._overflow_busy):
                    self._overflow_busy[slot_index] = False
                self._pool_cond.notify_all()

    def stderr_tail(self, limit: int = 25) -> str:
        if self._stderr is not None:
            return self._stderr.tail(limit)
        return self._last_stderr

    def stray_stdout(self) -> list[str]:
        return list(self._stray_stdout)

    def close(self) -> None:
        with self._pool_cond:
            overflow = list(self._overflow_workers)
            self._overflow_workers.clear()
            self._overflow_busy.clear()
            self._inflight_outputs.clear()
            self._pool_cond.notify_all()
        for worker in overflow:
            try:
                worker.close()
            except Exception:
                pass
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._shutdown_locked()

    def _shutdown_locked(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            try:
                request = {
                    "jsonrpc": "2.0",
                    "id": uuid.uuid4().hex,
                    "action": "shutdown",
                    "params": {},
                }
                if process.stdin is not None:
                    process.stdin.write(
                        (json.dumps(request, separators=(",", ":")) + "\n").encode(
                            "utf-8"
                        )
                    )
                    process.stdin.flush()
                process.wait(timeout=10)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        self._terminate_locked()

    def _terminate_locked(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self._last_exit_code = process.returncode
        finally:
            if self._stderr is not None:
                self._stderr.stop()
                self._last_stderr = self._stderr.tail(50)
                self._stderr = None
            for stream_name in ("stdin", "stdout", "stderr"):
                stream = getattr(process, stream_name, None)
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            self._process = None
            self._started = False

    def __del__(self) -> None:  # pragma: no cover - best-effort interpreter cleanup
        try:
            self.close()
        except Exception:
            pass
