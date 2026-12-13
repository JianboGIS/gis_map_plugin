"""Acceptance gate regressions without importing QGIS."""

import pytest

from scripts.phase125_stress import FILES, snapshot, validate


def test_snapshot_detects_sidecar_and_mutation(tmp_path):
    path = tmp_path / "data"
    path.write_bytes(b"abc")
    before = snapshot(tmp_path)
    path.write_bytes(b"abd")
    assert snapshot(tmp_path) != before
    path.write_bytes(b"abc")
    (tmp_path / "data.aux.xml").touch()
    assert snapshot(tmp_path) != before


@pytest.mark.parametrize("fault", ["pid", "hash", "geometry", "missing"])
def test_gate_rejects_drift(fault):
    rows = [
        {"pid": 1, "key": key, "hash": "same", "file": i}
        for i, key in enumerate([*FILES] * 3 + ["large"])
    ]
    checks = {r["file"]: r["key"] for r in rows}
    validate(rows, checks)
    if fault == "geometry":
        checks[2] = "changed"
    elif fault == "missing":
        rows.pop()
    else:
        rows[0][fault] = "changed"
    with pytest.raises(ValueError):
        validate(rows, checks)


def test_soak_trend_excludes_warmup_and_detects_drift():
    from scripts.phase125_stress import CYCLE, ROUNDS, summarize

    rows = [
        {
            "key": key,
            "pid": 42,
            "idle": 1000 if i < 2 else 100 + i,
            "peak_MiB": 1100,
            "seconds": 1,
            "content": key,
        }
        for i in range(ROUNDS)
        for key in CYCLE
    ]
    summary = summarize(rows)
    assert summary["post_slope_MiB_per_round"] == pytest.approx(1)
    assert summary["seconds"] == 110
    rows[-1]["content"] = "changed"
    with pytest.raises(ValueError, match="lsi"):
        summarize(rows)


def test_rounds_and_comparison_windows():
    from scripts.phase125_stress import ROUNDS, sampled, windows

    assert ROUNDS == 22
    assert sampled(ROUNDS) == {0, 10, 21}
    assert sampled(100) == {0, 49, 99}
    with pytest.raises(ValueError):
        sampled(3)
    result = windows(list(range(1, 101)))
    assert result["21-40"]["median"] == 30.5
    assert result["81-100"]["median"] == 90.5
    assert result["delta"] == 60
    assert result["81-100"]["slope"] == pytest.approx(1)


def test_large_summary_tracks_process_counters():
    from scripts.phase125_stress import CYCLE, summarize

    rows = [
        {
            "key": key,
            "pid": 123,
            "idle": i,
            "private": 500 + i,
            "handles": 80,
            "peak_MiB": 100 + i,
            "peak_private": 600 + i,
            "peak_handles": 90,
            "seconds": 1,
            "content": key,
        }
        for i in range(100)
        for key in CYCLE
    ]
    summary = summarize(rows, 100)
    assert summary["seconds"] == 500
    assert summary["metrics"]["private"]["peak"] == 699
    assert summary["metrics"]["handles"]["windows"]["delta"] == 0
    assert summary["metrics"]["idle"]["windows"]["delta"] == 60


def test_win64_counters():
    import subprocess
    import sys

    from scripts.phase125_stress import counters

    if sys.platform != "win32" or sys.maxsize <= 2**32:
        pytest.skip("Windows x64 only")
    with subprocess.Popen(
        [sys.executable, "-c", "input()"], stdin=subprocess.PIPE
    ) as proc:
        try:
            assert all(value > 0 for value in counters(proc))
        finally:
            proc.communicate(b"\n", timeout=10)
