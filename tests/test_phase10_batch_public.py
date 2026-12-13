"""Phase 10.0 public-path tests: MCP create_map_layout -> paper batch export."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server


def scenario(
    path: Path,
    caption: str,
    *,
    name="NDVI (unitless)",
    renderer="pseudocolor",
    low=0,
    high=1,
    **extra,
):
    spec = dict(path=str(path), role="scenario", caption=caption, name=name,
                style=dict(renderer=renderer, min_value=low, max_value=high))
    spec.update(extra)
    return spec


def public_args(sources, tmp_path, *, figures=("series",), ranges=None):
    brief = dict(request="compare scenarios", figures=list(figures), memory=False)
    if ranges is not None:
        brief["ranges"] = ranges
    return dict(layers=sources, project_path=str(tmp_path / "paper.qgz"),
                quality_loop=dict(mode="fast", dpi=100, paper=brief))


def fake_layout(server, *, missing_pdf=None):
    calls = []

    def render(**params):
        calls.append(params)
        project = Path(params["project_path"])
        project.parent.mkdir(parents=True, exist_ok=True)
        png = project.with_suffix(".png")
        Image.new("RGB", (120, 90), "white").save(png)
        project.write_bytes(b"qgz")
        page = params.get("panel_labels") or []
        page_number = 2 if "_p02" in project.name else 1
        if missing_pdf is None or int(page_number) != int(missing_pdf):
            project.with_suffix(".pdf").write_bytes(b"%PDF-1.4")
        project.with_suffix(".quality.html").write_text(
            "<html></html>", encoding="utf8"
        )
        style = dict(family="Arial", title_pt=11, legend_pt=8, frame_mm=[0.22],
                     scale_styles=[["Single Box", 1.8, 6.5]],
                     panels=list(page),
                     palettes={"NDVI": [[0, "low", "#000000"], [1, "high", "#ffffff"]]},
                     ramps={"NDVI": [[0, "#000000"], [1, "#ffffff"]]})
        return dict(
            ok=True,
            review_required=False,
            project_path=str(project),
            preset="journal_series_4",
            quality_loop=dict(
                selected="baseline",
                plan=dict(purpose="series", dpi=100),
                final=dict(
                    page_mm={"width_mm": 180, "height_mm": 120}, labels=len(page)
                ),
            ),
            export=dict(exports=[dict(format="png", path=str(png))]),
            layout=dict(paper_style=style),
        )

    server.paper_workers = lambda: 1
    server.render_layout = render
    return calls


@pytest.fixture()
def sources(tmp_path):
    paths = []
    for index in range(8):
        path = tmp_path / f"scenario_{index}.tif"
        path.write_bytes(b"tif")
        paths.append(path)
    return paths


def test_public_path_paginates_eight_scenarios_and_writes_manifest(tmp_path, sources):
    server = create_server()
    fake_layout(server)
    args = public_args(
        [scenario(path, f"S{index}") for index, path in enumerate(sources)], tmp_path
    )
    try:
        _content, result = asyncio.run(server.call_tool("create_map_layout", args))
    finally:
        server._gismap_manager.close()
    assert result["ok"], result
    assert result["batch"]["pages"] == 2
    assert result["batch"]["unique"] is True
    assert [figure["pages"] for figure in result["figures"]] == [2, 2]
    folder = Path(result["folder"])
    manifest = json.loads((folder / "manifest.json").read_text("utf8"))
    assert manifest["batch"]["pages"] == 2
    assert manifest["review_required"] is False
    assert manifest["batch"]["unique"] is True
    pages = manifest["batch"]["figures"][0]
    assert pages["figure"] == 1 and pages["pages"] == 2
    assert pages["files"] == ["fig01_series_p01.qgz", "fig01_series_p02.qgz"]
    labels = [entry["batch"]["panels"] for entry in manifest["figures"]]
    assert labels == [
        [
            dict(index=0, label="(a) S0", scenario="S0"),
            dict(index=1, label="(b) S1", scenario="S1"),
            dict(index=2, label="(c) S2", scenario="S2"),
            dict(index=3, label="(d) S3", scenario="S3"),
        ],
        [
            dict(index=4, label="(e) S4", scenario="S4"),
            dict(index=5, label="(f) S5", scenario="S5"),
            dict(index=6, label="(g) S6", scenario="S6"),
            dict(index=7, label="(h) S7", scenario="S7"),
        ],
    ]
    consistency = json.loads((folder / "consistency.json").read_text("utf8"))
    assert consistency["completeness"]["ok"] is True
    assert consistency["thematic"]["groups"][0]["consistent"] is True
    with ZipFile(result["archive"]) as archive:
        names = set(archive.namelist())
        assert {
            "manifest.json",
            "consistency.json",
            "captions.txt",
            "index.html",
        } <= names
        assert {
            "fig01_series_p01.qgz",
            "fig01_series_p01.png",
            "fig01_series_p01.pdf",
            "fig01_series_p02.qgz",
            "fig01_series_p02.png",
            "fig01_series_p02.pdf",
        } <= names
        captions = archive.read("captions.txt").decode("utf8")
        assert "图 1" in captions and "图 2" in captions
        plan_json = json.loads(archive.read("plan.json"))
        assert len(plan_json["jobs"]) == 2
        assert len(plan_json["batch"]) == 2
        for job in plan_json["jobs"]:
            assert "_batch" not in job
            assert "paper" not in job["quality_loop"]


def test_public_path_flags_missing_page_pdf(tmp_path, sources):
    server = create_server()
    fake_layout(server, missing_pdf="02")
    args = public_args(
        [scenario(path, f"S{index}") for index, path in enumerate(sources)], tmp_path
    )
    try:
        _content, result = asyncio.run(server.call_tool("create_map_layout", args))
    finally:
        server._gismap_manager.close()
    assert result["ok"] is True
    assert result["review_required"] is True
    consistency = json.loads(
        (Path(result["folder"]) / "consistency.json").read_text("utf8")
    )
    missing = consistency["completeness"]["missing_outputs"]
    assert dict(figure=1, page=2, kind="pdf", path="fig01_series_p02.pdf") in missing
    assert consistency["completeness"]["ok"] is False


def test_public_path_rejects_incompatible_ranges_before_rendering(tmp_path, sources):
    server = create_server()
    calls = fake_layout(server)
    layers = [scenario(sources[0], "A"), scenario(sources[1], "B", high=100)]
    try:
        with pytest.raises(ValueError, match="max_value"):
            asyncio.run(
                server.call_tool("create_map_layout", public_args(layers, tmp_path))
            )
    finally:
        server._gismap_manager.close()
    assert calls == []


def test_public_path_rejects_mixed_region_inside_one_group(tmp_path, sources):
    server = create_server()
    calls = fake_layout(server)
    layers = [scenario(sources[0], "A", region="A区", group="same"),
              scenario(sources[1], "B", region="B区", group="same")]
    try:
        with pytest.raises(ValueError, match="region"):
            asyncio.run(
                server.call_tool("create_map_layout", public_args(layers, tmp_path))
            )
    finally:
        server._gismap_manager.close()
    assert calls == []


def test_public_path_separates_regions_into_named_pages(tmp_path, sources):
    server = create_server()
    calls = fake_layout(server)
    layers = [
        scenario(sources[0], "A-2020", region="A区"),
        scenario(sources[1], "A-2021", region="A区"),
        scenario(sources[2], "B-2020", region="B区"),
        scenario(sources[3], "B-2021", region="B区"),
    ]
    try:
        _content, result = asyncio.run(
            server.call_tool("create_map_layout", public_args(layers, tmp_path))
        )
    finally:
        server._gismap_manager.close()
    assert result["ok"] and len(result["figures"]) == 2
    assert [figure["group"] for figure in result["figures"]] == [
        "NDVI (unitless) · A区",
        "NDVI (unitless) · B区",
    ]
    rendered = [call["layers"] for call in calls]
    assert [Path(spec["path"]).name for spec in rendered[0]] == [
        "01_scenario_0.tif",
        "02_scenario_1.tif",
    ]
    assert [Path(spec["path"]).name for spec in rendered[1]] == [
        "03_scenario_2.tif",
        "04_scenario_3.tif",
    ]


# ---------------------------------------------------------------------------
# Real QGIS acceptance (skips when the local QGIS runtime is unavailable)
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_real_qgis_public_path_renders_multi_page_series(tmp_path, monkeypatch):
    try:
        install = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    monkeypatch.setenv("GISMAP_BACKEND", "headless")
    monkeypatch.setenv("GISMAP_WORKER_POOL", "1")
    seed = tmp_path / "seed.tif"
    subprocess.run([str(install.python_executable), "-c", """
import sys
import numpy as np
from osgeo import gdal, osr
ds = gdal.GetDriverByName("GTiff").Create(sys.argv[1], 48, 36, 1, gdal.GDT_Byte)
crs = osr.SpatialReference()
crs.ImportFromEPSG(4326)
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform((100.0, 0.05, 0, 30.0, 0, -0.05))
y, x = np.indices((36, 48))
ds.GetRasterBand(1).WriteArray(((x // 6 + y // 6) % 2).astype(np.uint8))
ds = None
""", str(seed)], env=install.build_env(), check=True, timeout=120)
    layers = []
    for index in range(8):
        path = tmp_path / f"series_{index}.tif"
        shutil.copyfile(seed, path)
        layers.append(scenario(path, f"S{index}"))
    server = create_server()
    try:
        _content, result = asyncio.run(
            server.call_tool("create_map_layout", public_args(layers, tmp_path))
        )
    finally:
        server._gismap_manager.close()
    assert result["ok"], result
    assert result["batch"]["pages"] == 2 and result["batch"]["unique"] is True
    assert len(result["batch"]["outputs"]) == 6
    folder = Path(result["folder"])
    manifest = json.loads((folder / "manifest.json").read_text("utf8"))
    assert manifest["batch"]["figures"][0]["pages"] == 2
    assert manifest["batch"]["figures"][0]["files"] == [
        "fig01_series_p01.qgz",
        "fig01_series_p02.qgz",
    ]
    assert manifest["consistency"]["completeness"]["ok"] is True, manifest[
        "consistency"
    ]["completeness"]
    assert manifest["consistency"]["thematic"]["groups"][0]["consistent"] is True
    for page in (1, 2):
        for suffix in (".qgz", ".png", ".pdf"):
            artifact = folder / f"fig01_series_p0{page}{suffix}"
            assert artifact.is_file() and artifact.stat().st_size > 0, artifact
        with Image.open(folder / f"fig01_series_p0{page}.png") as image:
            assert image.size[0] > 200 and image.size[1] > 200
    with ZipFile(result["archive"]) as archive:
        assert "fig01_series_p01.png" in archive.namelist()
        assert "fig01_series_p02.pdf" in archive.namelist()
