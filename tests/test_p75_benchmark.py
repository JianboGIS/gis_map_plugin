import runpy
from pathlib import Path

import numpy as np

bench = runpy.run_path(str(Path(__file__).parents[1] / "scripts/p75_benchmark.py"))


def test_matrix():
    old, full = [dict(bench["cases"](list("abcd"), flag)) for flag in (True, False)]
    assert full.keys() - old.keys() == {"auto", "override", "new"}
    assert all(full[k] == v for k, v in old.items())
    assert {
        len(v["panel_extents"]) - 1 for v in old.values() if "panel_extents" in v
    } == set(range(1, 7))
    assert (
        full["explicit"]["locator"]["extent"] == full["override"]["locator"]["extent"]
    )
    plots = full["new"]["map_statistics"]["board"]["plots"]
    fit = plots["scatter"]
    assert np.allclose(np.polyfit(fit["x"], fit["y"], 1), [2, 1])
    assert np.isclose(np.corrcoef(fit["x"], fit["y"])[0, 1] ** 2, 5 / 6)
    assert (
        plots["violin"]["groups"]
        == old["distribution"]["map_statistics"]["board"]["plots"]["box"]["groups"]
    )


def test_unrelated_error_does_not_pass_conflict():
    row = {
        "name": "conflict",
        "job": {},
        "result": {
            "ok": False,
            "error": {"code": "INVALID_PARAMETER", "message": "bad width"},
        },
        "errors": [],
    }
    bench["check"](row, None)
    assert row["errors"]
