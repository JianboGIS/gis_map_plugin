from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from scripts import phase12_release as release

ROOT = Path(__file__).resolve().parents[1]


def test_version_sources_and_allowlists_cover_workspace_runtime_files() -> None:
    versions = release.load_versions(ROOT)
    expected_version = versions["project"]["version"]

    assert expected_version == "0.9.0"
    assert versions["gismap_mcp"] == expected_version
    assert versions["client_plugin"] == expected_version
    assert versions["desktop_bridge"] == "0.1.0"
    assert release.check_allowlist(
        ROOT / "src", release.PACKAGE_MODULES + release.PACKAGE_DATA, "package"
    )
    assert "gismap_mcp/batch.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/analysis_planner.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/field_semantics.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/field_semantics_rules.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/processing_synonyms.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/style_prediction.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/qgis_worker/styling_validation.py" in release.PACKAGE_MODULES
    assert "gismap_mcp/templates/algorithm_synonyms.json" in release.PACKAGE_DATA
    assert "gismap_mcp/templates/palettes.json" in release.PACKAGE_DATA


def test_allowlist_rejects_missing_and_unlisted_files(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("ok", encoding="utf-8")

    with pytest.raises(release.ReleaseError, match="missing allowlisted"):
        release.check_allowlist(tmp_path, ["missing.txt"], "fixture")
    with pytest.raises(release.ReleaseError, match="not on the allowlist"):
        release.check_allowlist(tmp_path, [], "fixture")


def test_metadata_content_type_is_a_header() -> None:
    project = release.load_versions(ROOT)["project"]
    metadata = release._render_metadata(project, "# Readme\n")

    header, body = metadata.split("\n\n", maxsplit=1)
    assert "Description-Content-Type: text/markdown" in header.splitlines()
    assert body.startswith("# Readme")


def test_build_validates_four_deterministic_archives(tmp_path: Path) -> None:
    output = tmp_path / "phase12"
    manifest = release.build_release(ROOT, output)
    first_sums = (output / "SHA256SUMS").read_bytes()
    with zipfile.ZipFile(next(output.glob("*.whl"))) as wheel:
        metadata = wheel.read(
            next(n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
        )
        assert b"Requires-Dist: mcp>=1.30.0,<2" in metadata

    assert set(manifest["artifacts"]) == {
        "wheel", "sdist", "client_plugin", "desktop_bridge"
    }
    report = release.validate_archives(ROOT, output)
    assert all(item["ok"] for item in report.values())

    rebuilt = release.build_release(ROOT, output)
    assert rebuilt == manifest
    assert (output / "SHA256SUMS").read_bytes() == first_sums


def test_build_refuses_to_overwrite_unrelated_output(tmp_path: Path) -> None:
    output = tmp_path / "phase12"
    output.mkdir()
    marker = output / "keep.txt"
    marker.write_text("user data", encoding="utf-8")

    with pytest.raises(release.ReleaseError, match="Refusing to overwrite"):
        release.build_release(ROOT, output)
    assert marker.read_text(encoding="utf-8") == "user data"
