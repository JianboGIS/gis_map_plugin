"""Terrain CLI guardrails and optional public-data QGIS integration."""

import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "090" / "terrain"
CASE_IDS = ["R02", "R03", "R06"]


def run_cli(data, out):
    return subprocess.run(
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
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )


def test_changed_input_reports_all_cases_without_running_qgis(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    tampered = data / "elev_ned_30m.tif"
    tampered.write_bytes(b"changed")
    out = tmp_path / "out"
    result = run_cli(data, out)
    assert result.returncode == 1
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in report["cases"]] == CASE_IDS
    assert not any(row["ok"] for row in report["cases"])
    assert report["tool_calls"] == 0
    assert "Input manifest mismatch" in report["error"]
    assert list(out.iterdir()) == [out / "report.json"]
    assert tampered.read_bytes() == b"changed"


def test_run_refuses_nested_and_existing_outputs(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    nested = data / "nested"
    result = run_cli(data, nested)
    assert result.returncode and "must be disjoint" in result.stderr
    assert not nested.exists()
    out = tmp_path / "out"
    out.mkdir()
    sentinel = out / "sentinel"
    sentinel.write_text("preserved", encoding="utf-8")
    assert run_cli(data, out).returncode
    assert list(out.iterdir()) == [sentinel]
    assert sentinel.read_text(encoding="utf-8") == "preserved"


@pytest.mark.integration
def test_real_terrain_cells_and_map_previews(tmp_path):
    configured = os.getenv("GISMAP_B05_TERRAIN_DATA")
    if not configured:
        pytest.skip("Set GISMAP_B05_TERRAIN_DATA to the verified prepared directory")
    data = Path(configured)
    out = tmp_path / "terrain-results"
    result = run_cli(data, out)
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert result.returncode == 0, (result.stdout, result.stderr, report)
    assert report["inputs_unchanged"]
    assert [row["id"] for row in report["cases"]] == CASE_IDS
    for case in report["cases"]:
        assert case["ok"]
        assert case["preview"] == case["previews"][0]["path"]
        for artifact in case["previews"]:
            png = (out / artifact["path"]).read_bytes()
            assert png[:8] == b"\x89PNG\r\n\x1a\n"
            assert hashlib.sha256(png).hexdigest() == artifact["sha256"]
            width, height = struct.unpack(">II", png[16:24])
            assert abs(width - artifact["pixels"]["width"]) <= 2
            assert abs(height - artifact["pixels"]["height"]) <= 2
    land, slope, suitability = [row["checks"] for row in report["cases"]]
    assert (
        land["cell_area_m2"] == 900 and land["zones"]["West"]["nodata_pixels"] == 14756
    )
    assert slope["known_plane"]["valid_pixels"] == 40
    assert slope["reference"]["plane_degrees"] == pytest.approx(26.56505117707799)
    assert suitability["weight_sum"] == 1
    assert suitability["classes"]["valid_pixels"] == 66165
    assert suitability["classes"]["max_absolute_error"] == 0
