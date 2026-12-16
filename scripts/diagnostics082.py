"""Capture the Windows A02-A04 real-worker evidence in a new directory."""

import json
from pathlib import Path
import subprocess
import sys
import time

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import detect_qgis
from gismap_mcp.qgis_worker.field_semantics import Column

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures"


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8"
    )


def profiles(worker, data, folder):
    start = time.perf_counter()
    env = worker.execute("check_environment", {})
    pid = int(env["worker"]["pid"])
    measurements = [{"cold_environment_s": time.perf_counter() - start}]
    args = dict(
        path=str(data / "wide.gpkg"),
        sample_limit=0,
        include_invalid_geometry_count=False,
    )
    first = None
    for mode in ("sample", "sample", "sample", "full"):
        start = time.perf_counter()
        result = worker.execute("inspect_layer", dict(args, profile=mode))
        duration = time.perf_counter() - start
        peak = int(
            subprocess.check_output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    f"(Get-Process -Id {pid}).PeakWorkingSet64",
                ]
            )
        )
        measurements.append(dict(mode=mode, elapsed_s=duration, worker_peak_bytes=peak))
        profile = result["profile"]
        assert result["sample_rows"] == []
        sample = mode == "sample"
        assert profile["rows_read"] == (2048 if sample else 100000)
        last = next(f for f in profile["fields"] if f["name"] == "v99")
        assert last["distinct"] == (1 if sample else 2)
        if sample:
            first = first or profile
            assert profile == first
        save(folder / f"{mode}.json", profile)
    save(folder / "measurements.json", measurements)
    print(measurements, flush=True)


def rankings(worker, folder):
    rows = json.loads((FIXTURES / "082_intents.json").read_bytes())
    hits = dict(direct=0, recipe=0, unavailable=0)
    seen = set()
    for row in rows:

        def query(keyword=row["q"]):
            return worker.execute(
                "search_qgis_algorithms", dict(keyword=keyword, limit=3)
            )

        r = query()
        assert r == query()
        ids = [a["id"] for a in r["algorithms"]]
        seen.update(ids)
        row["actual_ids"] = ids
        row["actual_kind"] = r.get("kind")
        kind = row["kind"]
        row["hit"] = (
            bool(set(ids) & set(row["ids"]))
            if kind == "direct"
            else not ids and r.get("kind") == kind
        )
        hits[kind] += int(row["hit"])
    save(folder / "ranking.json", rows)
    print(hits, len(seen), flush=True)
    assert hits["direct"] >= 63 and hits["recipe"] >= 18 and hits["unavailable"] == 10
    for aid in sorted(seen):
        result = worker.execute("search_qgis_algorithms", dict(algorithm_id=aid))
        assert result["algorithms"][0]["id"] == aid


def main():
    data, folder = [Path(x).resolve() for x in sys.argv[1:]]
    folder.mkdir(parents=True)
    rows = json.loads((FIXTURES / "082_fields.json").read_bytes())
    for row in rows:
        col = Column(row["name"], not any(isinstance(v, str) for v in row["values"]))
        for v in row["values"]:
            col.add(v)
        row["diagnosis"] = col.finish(True)
    save(folder / "roles.json", rows)
    assert all(row["role"] == row["diagnosis"]["role"] for row in rows)
    worker = HeadlessWorkerBackend(detect_qgis(), timeout=180)
    try:
        profiles(worker, data, folder)
        rankings(worker, folder)
    finally:
        worker.close()


if __name__ == "__main__":
    main()
