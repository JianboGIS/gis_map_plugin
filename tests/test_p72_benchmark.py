from pathlib import Path

import numpy as np

from scripts import p72_benchmark as bench


def test_matrix():
    rows = list(bench.cases())
    assert len({row[-1] for row in rows}) == len(rows) == 30
    assert len(bench.SCENES) == 8
    for scene in bench.SCENES:
        assert {w for key, _, w, _ in rows if key == scene} == {89, 120, 180}


def test_shared_palette(tmp_path):
    specs = [bench.source(tmp_path, "ndvi", year) for year in bench.YEARS]
    grids = [np.loadtxt(s["path"], skiprows=6) for s in specs]
    assert all(s["style"] == specs[0]["style"] for s in specs)
    assert all(set(np.unique(grid)) == set(range(5)) for grid in grids)
    assert np.all(grids[0] <= grids[-1]) and np.any(grids[0] != grids[-1])


def test_repeatable_inputs(tmp_path):
    for key in bench.SCENES:
        spec = bench.source(tmp_path, key)
        path = Path(spec["path"])
        before = path.read_bytes()
        assert bench.source(tmp_path, key) == spec
        assert before == path.read_bytes()


def test_failed_case_stays_in_index(tmp_path, monkeypatch):
    bench.write_json(tmp_path / "version.json", {"commit": "test"})
    monkeypatch.setattr(bench, "cases", lambda: [("land", None, 89, "land_89")])
    assert not bench.report(tmp_path)
    row = bench.read_json(tmp_path / "report.json")["cases"][0]
    assert row["error"] and row["manual_overlap_review"]
    assert "land_89 ERROR" in (tmp_path / "index.html").read_text(encoding="utf8")
