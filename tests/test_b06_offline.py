"""Regression gates for local 0.9.0 packaging and interpreter isolation."""

from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from scripts import b06_offline as offline


def test_runner_only_imports_the_package_from_server_site(tmp_path):
    site = tmp_path / "server site-packages"
    worker = site / "gismap_mcp" / "qgis_worker"
    worker.mkdir(parents=True)
    (worker.parent / "__init__.py").touch()
    (worker / "__init__.py").touch()
    runner = worker / "runner.py"
    shutil.copyfile(Path("src/gismap_mcp/qgis_worker/runner.py"), runner)
    (worker / "protocol.py").write_text(
        "import sys, pathlib, inspect\n"
        "site = pathlib.Path(__file__).resolve().parents[2]\n"
        "assert site not in [pathlib.Path(p).resolve() for p in sys.path]\n"
        "assert inspect.isfunction(lambda: True)\n"
        "raise SystemExit(0)\n",
        encoding="utf8",
    )
    (worker / "inspect.py").write_text("raise ImportError('shadowed')\n")
    subprocess.run([sys.executable, "-I", "-S", runner], check=True, timeout=10)


def test_offline_lock_rejects_replacement_and_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(
        offline.install, "release_pair", lambda *_: ({}, offline.PREVIOUS, {})
    )
    for name in ["wheels", "linux-wheels"]:
        folder = tmp_path / name
        folder.mkdir()
        for dep in ("mcp", "numpy", "pillow", "pypdf", "uv"):
            (folder / f"{dep}-{offline.UV}-py3-none-any.whl").write_bytes(b"original")
    digest = offline.verify(tmp_path, seal=True)
    assert offline.verify(tmp_path) == digest
    with pytest.raises(FileExistsError):
        offline.verify(tmp_path, seal=True)
    next(folder.glob("numpy-*.whl")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA mismatch"):
        offline.verify(tmp_path)
    (folder / "numpy-1-py3-none-any.whl").touch()
    with pytest.raises(ValueError, match="numpy"):
        offline.inventory(folder)


def test_requires_actionable_missing_qgis_response():
    details = {"code": "QGIS_NOT_FOUND", "hints": ["Set GISMAP_QGIS_ROOT"]}
    error = {"code": "QGIS_ENVIRONMENT_ERROR", "details": details}
    info = {"ok": False, "error": error}
    assert offline.install.missing_qgis(info)["code"] == "QGIS_NOT_FOUND"
    details["hints"] = ["Try again"]
    with pytest.raises(ValueError):
        offline.install.missing_qgis(info)


def test_wrong_distance_fails_even_with_correct_count_and_crs(tmp_path):
    path = tmp_path / "uvx.gpkg"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE rtree_uvx_geom(minx,maxx,miny,maxy)")
        db.executemany(
            "INSERT INTO rtree_uvx_geom VALUES (?,?,3099500,3100500)",
            [(x - 500, x + 500) for x in (38500000, 38502000, 38504000)],
        )
        db.commit()
        assert len(offline.check_extents(path)) == 3
        db.execute("UPDATE rtree_uvx_geom SET maxx=maxx+100")
        db.commit()
        with pytest.raises(ValueError):
            offline.check_extents(path)
