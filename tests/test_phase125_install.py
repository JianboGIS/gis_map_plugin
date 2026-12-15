import sqlite3

import pytest

from scripts import phase125_install as install


def test_release_integrity(tmp_path):
    lines = []
    for name in ("wheel", "source", "client", "bridge"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        lines.append(f"{install.digest(path)}  {name}")
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text("\n".join(lines))
    assert len(install.checksums(tmp_path)) == 4
    (tmp_path / "wheel").write_bytes(b"changed")
    with pytest.raises(ValueError, match="wheel"):
        install.checksums(tmp_path)
    manifest.write_text("\n".join(lines[1:]))
    with pytest.raises(ValueError):
        install.checksums(tmp_path)


def test_reject_unexpected_crs(tmp_path):
    path = tmp_path / "分析 结果.gpkg"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE gpkg_geometry_columns(
                table_name,column_name,geometry_type_name,srs_id);
            INSERT INTO gpkg_geometry_columns VALUES ('cities','geom','POLYGON',4326);
            CREATE TABLE cities(geom);
            INSERT INTO cities VALUES (x'4750'),(x'4750'),(x'4750');
        """)
    with pytest.raises(ValueError, match="4326"):
        install.inspect(path)


def test_candidate_build_and_extras(tmp_path):
    import json
    import tarfile
    import zipfile
    from pathlib import Path

    from scripts import phase125_release as release

    root = Path(__file__).resolve().parents[1]
    project = release.base._parse_pyproject(root / "pyproject.toml")
    fallback = release.base._parse_pyproject_regex(
        (root / "pyproject.toml").read_text(encoding="utf8"), root / "pyproject.toml"
    )
    assert project["version"] == "0.9.0"
    assert (
        project["extras"]
        == fallback["extras"]
        == {
            "visual": ["opencv-python-headless>=4.8,<5"],
            "dev": ["pytest>=8.0", "pytest-cov>=5", "ruff>=0.6"],
        }
    )
    headers = release.base._render_metadata(project, "").splitlines()
    for extra, deps in project["extras"].items():
        assert f"Provides-Extra: {extra}" in headers
        for dep in deps:
            assert f'Requires-Dist: {dep}; extra == "{extra}"' in headers
    for dep in project["dependencies"]:
        assert f"Requires-Dist: {dep}" in headers
    output = tmp_path / "candidate"
    release.build(root, output)
    assert project["readme"] == "README.md"
    expected = (root / "README.md").read_text(encoding="utf8").strip()
    with zipfile.ZipFile(next(output.glob("*.whl"))) as wheel:
        name = next(n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
        assert wheel.read(name).decode().partition("\n\n")[2].strip() == expected
    with tarfile.open(next(output.glob("*.tar.gz"))) as source:
        prefix = f"gismap-mcp-{project['version']}/"
        assert (
            source.extractfile(prefix + "README.md").read().decode().strip() == expected
        )
        info = source.extractfile(prefix + "PKG-INFO").read().decode()
        assert info.partition("\n\n")[2].strip() == expected
    hashes = install.checksums(output, 3)
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert manifest["versions"] == {
        "gismap_mcp": project["version"],
        "client_plugin": project["version"],
    }
    assert set(manifest["artifacts"]) == {"wheel", "sdist", "client_plugin"}
    assert {a["file"]: a["sha256"] for a in manifest["artifacts"].values()} == hashes
    with pytest.raises(FileExistsError):
        release.build(root, output)


@pytest.mark.parametrize(
    "previous,artifacts,expected_count",
    [
        ("0.7.0", {"a": 1, "b": 2, "c": 3, "d": 4}, 4),
        ("0.8.0", {"a": 1, "b": 2, "c": 3}, 3),
        ("0.8.1", {"a": 1, "b": 2, "c": 3}, 3),
        ("0.8.2", {"a": 1, "b": 2, "c": 3}, 3),
    ],
)
def test_previous_checksum_count_handles_legacy_and_current_releases(
    previous, artifacts, expected_count
):
    manifest = {"versions": {"gismap_mcp": previous}, "artifacts": artifacts}
    assert install.previous_checksum_count(manifest) == expected_count


@pytest.mark.parametrize(
    "prev_ver,curr_ver",
    [
        ("0.7.0", "0.8.0"),
        ("0.8.0", "0.8.1"),
        ("0.8.1", "0.8.2"),
        ("0.8.2", "0.9.0"),
    ],
)
def test_transition_versions_support_legacy_and_future_upgrades(prev_ver, curr_ver):
    assert install.validate_transition_versions(
        {"versions": {"gismap_mcp": prev_ver}}, curr_ver
    ) == (prev_ver, curr_ver)


@pytest.mark.parametrize(
    "prev_ver,curr_ver",
    [
        ("0.8.1", "0.8.1"),
        ("0.8.2", "0.8.1"),
        ("0.9.0", "0.8.2"),
        ("0.8", "0.8.2"),
        ("0.8.1", "dev"),
    ],
)
def test_transition_versions_reject_invalid_or_non_upgrade(prev_ver, curr_ver):
    with pytest.raises(ValueError):
        install.validate_transition_versions(
            {"versions": {"gismap_mcp": prev_ver}}, curr_ver
        )
