"""B05 R01/R04 source validation and opt-in real-data integration checks."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "090" / "vector"
SOURCE_SPEC = importlib.util.spec_from_file_location(
    "b05_vector_sources", EXAMPLE / "sources.py"
)
SOURCES = importlib.util.module_from_spec(SOURCE_SPEC)
SOURCE_SPEC.loader.exec_module(SOURCES)


def test_keys_preserve_leading_zero_and_reject_duplicates():
    assert SOURCES.keyed([("01001", 42)]) == {"01001": 42}
    with pytest.raises(ValueError, match="Duplicate"):
        SOURCES.keyed([("01001", 42), ("01001", 21)])
    for invalid in ("1001", "100001", " 1001", "01e03", "１０１０３"):
        with pytest.raises(ValueError, match="invalid"):
            SOURCES.keyed([(invalid, 42)])


def test_pin_rejects_substituted_download():
    with pytest.raises(ValueError, match="expected SHA256"):
        SOURCES.verified_bytes("schools.geojson", b'{"type":"FeatureCollection"}')


def test_join_table_preserves_nulls_and_keys(tmp_path):
    table = SOURCES.write_table(tmp_path / "join.csv", {"01001": 0}, {"01003": 10})
    assert table.read_text(encoding="utf-8").splitlines() == [
        "tab_geoid,population,aland_m2",
        "01001,0,",
        "01003,,10",
    ]
    assert (
        table.with_suffix(".csvt").read_text().strip()
        == '"String","Integer64","Integer64"'
    )


def test_run_failure_report_and_output_guard(tmp_path):
    data = tmp_path / "data"
    out = tmp_path / "out"
    data.mkdir()
    command = [
        sys.executable,
        str(EXAMPLE / "run.py"),
        "run",
        "--data-dir",
        str(data),
        "--output-dir",
    ]
    failed = subprocess.run([*command, str(out)], capture_output=True, timeout=30)
    assert failed.returncode != 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert [(case["id"], case["ok"], case["preview"]) for case in report["cases"]] == [
        ("R01", False, None),
        ("R04", False, None),
    ]
    assert "counties.zip" in report["error"]
    nested = data / "output"
    guarded = subprocess.run([*command, str(nested)], capture_output=True, timeout=30)
    assert guarded.returncode != 0 and not nested.exists()


@pytest.mark.integration
def test_real_vector_cases(tmp_path):
    prepared = os.environ.get("GISMAP_B05_VECTOR_DATA")
    if not prepared:
        pytest.skip(
            "Set GISMAP_B05_VECTOR_DATA to the prepared public vector data directory"
        )
    data = Path(prepared).resolve()
    SOURCES.verify(data)
    assert sum(SOURCES.population(data).values()) == 989948
    assert SOURCES.land_area(data)["10003"] == 1104206946
    out = tmp_path / "vector"
    completed = subprocess.run(
        [
            sys.executable,
            str(EXAMPLE / "run.py"),
            "run",
            "--data-dir",
            str(data),
            "--output-dir",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=240,
    )
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert completed.returncode == 0, (report, completed.stderr)
    assert report["source_hashes_preserved"]
    density, coverage = report["cases"]
    assert [density["id"], coverage["id"]] == ["R01", "R04"]
    assert density["checks"]["analysis"]["missing_probe"]["10005"] == [
        "population",
        "aland_m2",
    ]
    assert density["checks"]["analysis"]["rows"]["10003"]["density"] == pytest.approx(
        516.8587302
    )
    assert coverage["checks"]["analysis"]["covered_percent"] == pytest.approx(
        19.3407, abs=1e-3
    )
    assert coverage["checks"]["analysis"]["duplicate_area_avoided_m2"] > 6_000_000
    for case in report["cases"]:
        assert case["ok"]
        assert (out / case["preview"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert (out / case["project"]).is_file()
    SOURCES.verify(data)
