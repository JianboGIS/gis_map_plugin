"""Phase 12 large-raster benchmark: full-array vs bounded block streaming.

The benchmark measures the raster-calculator fast path inside the real QGIS
Python runtime.  Two *fresh* child processes are used so ``PeakWorkingSetSize``
is not polluted by dataset generation or by the other mode:

1. ``prepare`` writes two aligned Float32 GeoTIFFs with NoData, NaN, +Inf and
   valid-zero cells;
2. ``full`` runs the historical full-array implementation
   (``GISMAP_RASTER_STREAM=0``);
3. ``stream`` runs the bounded block-streaming implementation
   (``GISMAP_RASTER_STREAM=1``).

Both modes must produce the same SHA-256 over the Float32 output bytes and the
same NoData cell count, which is also compared with a NumPy reference computed
from the source bands.  The parent process only orchestrates and reports.

Usage (from the repository root, project virtualenv)::

    .venv/Scripts/python.exe scripts/phase12_benchmark.py
    .venv/Scripts/python.exe scripts/phase12_benchmark.py --size 10000 --keep

Exit code 0 means the outputs were byte-identical and streaming reduced peak
working set; 1 means a parity/benchmark check failed; 2 means QGIS was missing.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EXPRESSION = '"a@1" * 0.5 + "b@1" * 2'
NODATA = -9999.0
CHUNK_ROWS = 1024
RESULT_PREFIX = "PHASE12_RESULT "


# ---------------------------------------------------------------------------
# Peak working set (works on Windows, Linux and macOS)
# ---------------------------------------------------------------------------


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def peak_working_set_mb() -> float:
    """Return this process' peak resident memory in MiB."""

    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.K32GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_ProcessMemoryCounters),
                ctypes.c_ulong,
            ]
            kernel32.K32GetProcessMemoryInfo.restype = ctypes.c_ulong
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            ok = kernel32.K32GetProcessMemoryInfo(
                kernel32.GetCurrentProcess(),
                ctypes.byref(counters),
                counters.cb,
            )
            if ok:
                return round(counters.PeakWorkingSetSize / (1024 * 1024), 1)
        except (OSError, AttributeError, ctypes.ArgumentError):
            # A missing Win32 counter does not invalidate other memory sources.
            return 0.0
    status = Path("/proc/self/status")
    if status.exists():
        try:
            for line in status.read_text(
                encoding="ascii", errors="replace"
            ).splitlines():
                if line.startswith("VmHWM:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
        except (OSError, ValueError):
            pass
    try:
        import resource

        # ru_maxrss is KiB on Linux, bytes on macOS.
        value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return round(value / 1024.0, 1) if sys.platform.startswith("linux") else round(
            value / (1024.0 * 1024.0), 1
        )
    except (ImportError, OSError, ValueError):
        return 0.0


def current_working_set_mb() -> float:
    if os.name != "nt":
        return 0.0
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        kernel32.K32GetProcessMemoryInfo.restype = ctypes.c_ulong
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32.K32GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        return round(counters.WorkingSetSize / (1024 * 1024), 1)
    except (OSError, AttributeError, ctypes.ArgumentError):
        return 0.0


# ---------------------------------------------------------------------------
# Child phases
# ---------------------------------------------------------------------------


def _crs_wkt() -> str:
    from osgeo import osr

    crs = osr.SpatialReference()
    crs.ImportFromEPSG(32650)
    return crs.ExportToWkt()


def _write_rasters(directory: Path, size: int) -> tuple[Path, Path]:
    import numpy as np
    from osgeo import gdal

    gdal.UseExceptions()
    directory.mkdir(parents=True, exist_ok=True)
    wkt = _crs_wkt()
    geotransform = (500000.0, 1.0, 0.0, 2000000.0, 0.0, -1.0)
    paths = [directory / "a.tif", directory / "b.tif"]
    columns = np.arange(size, dtype=np.float32)
    for index, (path, offset) in enumerate(zip(paths, (0.0, 3.0))):
        dataset = gdal.GetDriverByName("GTiff").Create(
            str(path), size, size, 1, gdal.GDT_Float32
        )
        if dataset is None:
            raise RuntimeError(f"Could not create {path}")
        try:
            dataset.SetGeoTransform(geotransform)
            dataset.SetProjection(wkt)
            band = dataset.GetRasterBand(1)
            band.SetNoDataValue(NODATA)
            for y0 in range(0, size, CHUNK_ROWS):
                y1 = min(size, y0 + CHUNK_ROWS)
                rows = np.arange(y0, y1, dtype=np.float32)[:, None]
                block = (rows * np.float32(0.25) + columns * np.float32(0.5))
                block = (block + np.float32(offset)).astype(np.float32)
                if index == 0:
                    block[: min(y1, 200), : min(size, 200)] = np.float32(NODATA)
                    if y1 > 1000:
                        top = max(0, 1000 - y0)
                        bottom = min(y1, 1100 - y0)
                        left = min(size, 2000)
                        right = min(size, 2100)
                        if bottom > top and right > left:
                            block[top:bottom, left:right] = np.float32("nan")
                    if y0 <= size - 2 < y1:
                        block[size - 2 - y0, size - 2] = np.float32("inf")
                else:
                    top = max(0, 300 - y0)
                    bottom = min(y1, 400 - y0)
                    left = min(size, 400)
                    right = min(size, 500)
                    if bottom > top and right > left:
                        block[top:bottom, left:right] = np.float32(NODATA)
                band.WriteArray(block, 0, y0)
            band.FlushCache()
        finally:
            dataset = None
    return paths[0], paths[1]


def _hash_array(array) -> str:
    import numpy as np

    contiguous = np.ascontiguousarray(array, dtype="<f4")
    return hashlib.sha256(contiguous.tobytes()).hexdigest()


def _reference_array(a, b):
    import numpy as np

    first = np.asarray(a, dtype=np.float32)
    second = np.asarray(b, dtype=np.float32)
    result = first * np.float32(0.5) + second * np.float32(2.0)
    invalid = ~np.isfinite(first) | ~np.isfinite(second)
    invalid |= first == np.float32(NODATA)
    invalid |= second == np.float32(NODATA)
    result = result.astype(np.float32)
    invalid |= ~np.isfinite(result)
    result[invalid] = np.float32(NODATA)
    return result


def child_prepare(directory: Path, size: int) -> int:
    a, b = _write_rasters(directory, size)
    payload = {
        "phase": "prepare",
        "size": size,
        "inputs": [str(a), str(b)],
        "input_bytes": a.stat().st_size + b.stat().st_size,
        "peak_working_set_mb": peak_working_set_mb(),
    }
    print(RESULT_PREFIX + json.dumps(payload), flush=True)
    return 0


def child_measure(
    directory: Path, size: int, mode: str, keep: bool, block_pixels: int
) -> int:
    from osgeo import gdal

    from gismap_mcp.qgis_worker import turbo

    gdal.UseExceptions()
    stream = mode == "stream"
    os.environ["GISMAP_RASTER_STREAM"] = "1" if stream else "0"
    if block_pixels:
        os.environ["GISMAP_RASTER_BLOCK_PIXELS"] = str(block_pixels)
    os.environ.setdefault("GISMAP_TURBO", "1")

    a_path = directory / "a.tif"
    b_path = directory / "b.tif"
    output = directory / f"out_{mode}.tif"
    if output.exists():
        output.unlink()
    baseline = current_working_set_mb()
    started = time.perf_counter()
    result = turbo.fast_raster_calculator(
        [("a", str(a_path)), ("b", str(b_path))],
        EXPRESSION,
        str(output),
    )
    elapsed = time.perf_counter() - started
    peak = peak_working_set_mb()
    if not result:
        print(
            RESULT_PREFIX
            + json.dumps(
                {"phase": "measure", "mode": mode, "error": "fast path returned None"}
            ),
            flush=True,
        )
        return 1

    dataset = gdal.Open(str(output))
    if dataset is None:
        raise RuntimeError(f"output was not created: {output}")
    try:
        array = dataset.GetRasterBand(1).ReadAsArray()
        nodata_value = dataset.GetRasterBand(1).GetNoDataValue()
        width, height = dataset.RasterXSize, dataset.RasterYSize
    finally:
        dataset = None
    if array is None:
        raise RuntimeError("output band could not be read")
    output_sha = _hash_array(array)
    nodata_cells = int((array == NODATA).sum())

    source_datasets = [gdal.Open(str(a_path)), gdal.Open(str(b_path))]
    try:
        first = source_datasets[0].GetRasterBand(1).ReadAsArray()
        second = source_datasets[1].GetRasterBand(1).ReadAsArray()
    finally:
        source_datasets = None
    reference = _reference_array(first, second)
    reference_sha = _hash_array(reference)
    valid = array != NODATA
    payload = {
        "phase": "measure",
        "mode": mode,
        "size": size,
        "shape": [height, width],
        "expression": EXPRESSION,
        "io_mode": result.get("io_mode"),
        "algorithm_used": result.get("algorithm_used"),
        "block_pixels": int(os.environ.get("GISMAP_RASTER_BLOCK_PIXELS", "524288")),
        "elapsed_seconds": round(elapsed, 3),
        "mcells_per_second": round((height * width) / max(elapsed, 1e-9) / 1e6, 2),
        "baseline_working_set_mb": baseline,
        "peak_working_set_mb": peak,
        "output_sha256": output_sha,
        "reference_sha256": reference_sha,
        "nodata_cells": nodata_cells,
        "nodata_expected": int((reference == NODATA).sum()),
        "valid_cells": int(valid.sum()),
        "valid_min": float(array[valid].min()) if valid.any() else None,
        "valid_max": float(array[valid].max()) if valid.any() else None,
        "valid_sum": float(array[valid].sum(dtype="float64")) if valid.any() else None,
        "no_data_value": nodata_value,
        "dtype": str(array.dtype),
    }
    if not keep:
        try:
            output.unlink()
        except OSError:
            pass
    print(RESULT_PREFIX + json.dumps(payload), flush=True)
    return 0


# ---------------------------------------------------------------------------
# Parent orchestration
# ---------------------------------------------------------------------------


def _run_child(
    install,
    script: Path,
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float,
) -> dict:
    command = [*install.build_python_command(script), *args]
    completed = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    payload = None
    for line in (completed.stdout or "").splitlines():
        if line.startswith(RESULT_PREFIX):
            payload = json.loads(line[len(RESULT_PREFIX) :])
    if completed.returncode != 0 or payload is None:
        raise RuntimeError(
            f"child failed (exit {completed.returncode}): {' '.join(args)}\n"
            f"stdout tail:\n{_tail(completed.stdout)}\n"
            f"stderr tail:\n{_tail(completed.stderr)}"
        )
    if payload.get("error"):
        raise RuntimeError(f"child reported an error: {payload['error']}")
    return payload


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join((text or "").splitlines()[-lines:])


def _default_workdir(repo_root: Path) -> Path:
    """Create a benchmark directory the QGIS child can actually write into.

    ``tempfile.mkdtemp()`` under a restricted Windows token can create a mode
    0700 directory the QGIS subprocess cannot re-enter (documented harness
    artifact).  Prefer the ignored ``output_demo/`` tree, then system temp.
    """

    errors: list[str] = []
    for base in (repo_root / "output_demo", Path(tempfile.gettempdir())):
        try:
            base.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="phase12_benchmark_", dir=str(base)))
        except OSError as exc:
            errors.append(f"{base}: {exc}")
    raise RuntimeError("could not create a benchmark directory: " + "; ".join(errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--size", type=int, default=6000, help="Raster width/height in pixels"
    )
    parser.add_argument(
        "--block-pixels",
        type=int,
        default=0,
        help="Override GISMAP_RASTER_BLOCK_PIXELS",
    )
    parser.add_argument(
        "--workdir", type=Path, default=None, help="Reuse a benchmark directory"
    )
    parser.add_argument(
        "--keep", action="store_true", help="Keep generated rasters and outputs"
    )
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument(
        "--json", type=Path, default=None, help="Also write the report here"
    )
    # Internal child switches.
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--phase", choices=("prepare", "measure"), default="prepare")
    parser.add_argument("--mode", default="full")
    parser.add_argument("--dir", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.child:
        if args.dir is None:
            parser.error("--child requires --dir")
        if args.phase == "prepare":
            return child_prepare(args.dir, args.size)
        return child_measure(
            args.dir, args.size, args.mode, args.keep, args.block_pixels
        )

    if args.size < 256:
        parser.error("--size must be >= 256")
    repo_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo_root / "src"))
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    try:
        install = find_qgis()
    except QGISEnvironmentError as exc:
        print(f"QGIS was not found; cannot benchmark the worker fast path.\n{exc}")
        details = getattr(exc, "details", None)
        if details:
            print(json.dumps(details, ensure_ascii=False, indent=2))
        return 2

    workdir = (
        args.workdir.resolve()
        if args.workdir is not None
        else _default_workdir(repo_root)
    )
    workdir.mkdir(parents=True, exist_ok=True)
    inputs = workdir / "inputs"
    env = install.build_env(extra_pythonpath=[repo_root / "src"])
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["GISMAP_TURBO"] = "1"
    script = Path(__file__).resolve()

    try:
        print(
            f"QGIS {install.label}; size={args.size}x{args.size}; "
            f"workdir={workdir}",
            flush=True,
        )
        prepared = _run_child(
            install,
            script,
            [
                "--child",
                "--phase",
                "prepare",
                "--size",
                str(args.size),
                "--dir",
                str(inputs),
            ],
            env=env,
            timeout=args.timeout,
        )
        rows: dict[str, dict] = {}
        for mode in ("full", "stream"):
            row = _run_child(
                install,
                script,
                [
                    "--child",
                    "--phase",
                    "measure",
                    "--size",
                    str(args.size),
                    "--mode",
                    mode,
                    "--dir",
                    str(inputs),
                    *(["--keep"] if args.keep else []),
                ],
                env=env,
                timeout=args.timeout,
            )
            rows[mode] = row
            print(
                f"[{mode}] {row['elapsed_seconds']:.2f}s, "
                f"peak {row['peak_working_set_mb']:.0f} MiB, "
                f"io_mode={row['io_mode']}",
                flush=True,
            )

        full = rows["full"]
        stream = rows["stream"]
        checks = {
            "same_output_sha256": full["output_sha256"] == stream["output_sha256"],
            "matches_reference": (
                full["output_sha256"]
                == full["reference_sha256"]
                == stream["reference_sha256"]
            ),
            "same_nodata_cells": full["nodata_cells"] == stream["nodata_cells"],
            "nodata_matches_reference": (
                full["nodata_cells"]
                == full["nodata_expected"]
                == stream["nodata_expected"]
            ),
            "stream_io_mode": stream["io_mode"] == "block_stream",
            "full_io_mode": full["io_mode"] == "full_array",
            "peak_memory_reduced": stream["peak_working_set_mb"]
            < full["peak_working_set_mb"],
        }
        peak_saved = round(
            full["peak_working_set_mb"] - stream["peak_working_set_mb"], 1
        )
        report = {
            "phase": 12,
            "kind": "gismap_large_raster_benchmark",
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "qgis": install.label,
            "platform": sys.platform,
            "size": args.size,
            "cells": args.size * args.size,
            "inputs": prepared["inputs"],
            "expression": EXPRESSION,
            "no_data_value": NODATA,
            "block_pixels": stream.get("block_pixels") or args.block_pixels or 524288,
            "modes": rows,
            "peak_saved_mb": peak_saved,
            "checks": checks,
            "ok": all(checks.values()),
        }
        out_json = args.json or (workdir / "phase12_benchmark.json")
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        print()
        print(
            "mode      elapsed(s)  peak_mem(MiB)     valid_cells      NoData cells  "
            "SHA256"
        )
        for mode in ("full", "stream"):
            row = rows[mode]
            print(
                f"{mode:<8} {row['elapsed_seconds']:>10.2f} "
                f"{row['peak_working_set_mb']:>15.0f} "
                f"{row['valid_cells']:>16,} {row['nodata_cells']:>15,} "
                f"{row['output_sha256'][:16]}"
            )
        print()
        print(f"output identical to reference : {checks['matches_reference']}")
        print(f"NoData cells identical        : {checks['same_nodata_cells']}")
        print(f"block streaming active        : {checks['stream_io_mode']}")
        print(
            f"peak memory reduced           : {checks['peak_memory_reduced']} "
            f"({peak_saved:.0f} MiB)"
        )
        print(f"report: {out_json}")
        return 0 if report["ok"] else 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"benchmark failed: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if args.workdir is None and not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
