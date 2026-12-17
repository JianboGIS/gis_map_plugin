"""Run all public examples twice, with distinct output directories and no downloads."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from PIL import Image

HERE = Path(__file__).resolve().parent
GROUPS = {"vector": {"R01", "R04"}, "terrain": {"R02", "R03", "R06"}, "ndvi": {"R05"}}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_isolation():
    interfaces = [name for _, name in socket.if_nameindex()]
    require(interfaces == ["lo"], f"Expected loopback only, got {interfaces}")
    for family, address in [
        (socket.AF_INET, "192.0.2.1"),
        (socket.AF_INET6, "2001:db8::1"),
    ]:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect((address, 80))
        except OSError as exc:
            import errno

            if exc.errno not in {
                errno.ENETUNREACH,
                errno.EHOSTUNREACH,
                errno.EAFNOSUPPORT,
            }:
                raise
        else:
            raise RuntimeError(f"External route found for {address}")
    return {"interfaces": interfaces, "external_routes": False}


def hashes(root):
    return {
        f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
        for group in GROUPS
        for f in sorted((root / group / "data").rglob("*"))
        if f.is_file()
    }


def group_rss(pid):
    """Sample the Linux process group, including its GISMap and PyQGIS children."""
    total = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pid:
                total += int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
        except (ProcessLookupError, FileNotFoundError, PermissionError):
            continue
    return total


def run_group(group, root, dest):
    start = time.monotonic()
    linux = sys.platform.startswith("linux")
    peak = 0
    with dest.with_suffix(".log").open("xb") as log:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(HERE / group / "run.py"),
                "run",
                "--data-dir",
                str(root / group / "data"),
                "--output-dir",
                str(dest),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=linux,
            env={**os.environ, "PYTHONUTF8": "1", "PROJ_NETWORK": "OFF"},
        )
        while proc.poll() is None:
            if linux:
                peak = max(peak, group_rss(proc.pid))
            time.sleep(0.1)
    meta = {
        "exit": proc.returncode,
        "elapsed_s": round(time.monotonic() - start, 3),
        "sampled_group_rss_bytes": peak or None,
    }
    path = dest / "report.json"
    data = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    cases = data.get("cases", [])
    meta["runtime"] = data.get("runtime", data.get("worker_environment"))
    if data.get("error"):
        print(group, data["error"], flush=True)
    require(proc.returncode == 0, f"{group} failed, see {dest.name}.log")
    require(
        len(cases) == len(GROUPS[group]) and {c["id"] for c in cases} == GROUPS[group],
        f"{group} returned an incomplete case list",
    )
    return meta, cases


def summarize(dest, case):
    require(case["ok"] is True and case["checks"], case["id"])
    previews = [case["preview"]]
    if case["id"] == "R03":
        previews.append("R03-elevation.png")
    pixels = {}
    for name in previews:
        with Image.open(dest / name) as im:
            rgba = im.convert("RGBA")
            require(
                min(im.size) >= 300
                and max(rgba.convert("L").getextrema())
                > min(rgba.convert("L").getextrema()),
                name,
            )
            pixels[name] = hashlib.sha256(rgba.tobytes()).hexdigest()
    calls = case["calls"]
    size = case.get("structured_bytes")
    if isinstance(calls, list):
        size = sum(op["response_bytes"] for op in calls)
        calls = len(calls)
    checks = case["checks"].get("analysis", case["checks"])
    check_bytes = json.dumps(checks, sort_keys=True, allow_nan=False).encode()
    return {
        "checks_sha256": hashlib.sha256(check_bytes).hexdigest(),
        "rgba_sha256": pixels,
        "calls": calls,
        "structured_bytes": size,
        "elapsed_s": case.get("elapsed_s", case.get("seconds")),
    }


def verify(root, out, isolated):
    require(
        root != out and root not in out.parents and out not in root.parents,
        "Inputs and outputs need separate directories",
    )
    network = check_isolation() if isolated else {"verified": False}
    before = hashes(root)
    require(before, "No prepared files")
    out.mkdir(parents=True, exist_ok=False)
    summary = {"network": network, "input_sha256": before, "rounds": [], "errors": []}
    for index in (1, 2):
        cases = {}
        groups = {}
        summary["rounds"].append({"groups": groups, "cases": cases})
        for group in GROUPS:
            dest = out / f"run-{index}" / group
            dest.parent.mkdir(exist_ok=True)
            try:
                groups[group], results = run_group(group, root, dest)
                for item in results:
                    cases[item["id"]] = summarize(dest, item)
            except (KeyError, ValueError, OSError) as exc:
                summary["errors"].append([index, group, str(exc)])
                print(index, group, exc, flush=True)
            require(hashes(root) == before, "Input file set or content changed")
        print("Round", index, sorted(cases), flush=True)
        if not cases:
            break
    summary["passed"] = sum(len(r["cases"]) for r in summary["rounds"])
    if summary["passed"] == 12:
        a, b = (r["cases"] for r in summary["rounds"])
        for key in ("checks_sha256", "rgba_sha256"):
            for name in a:
                if a[name][key] != b[name][key]:
                    summary["errors"].append([name, key, "rounds differ"])
    summary["ok"] = summary["passed"] == 12 and not summary["errors"]
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--require-isolation", action="store_true")
    args = parser.parse_args()
    sys.exit(verify(args.data.resolve(), args.output.resolve(), args.require_isolation))
