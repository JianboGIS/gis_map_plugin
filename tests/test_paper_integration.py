"""Exercise publication, portable extraction and standalone rebuild via MCP."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest
from PIL import Image

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server


@pytest.mark.integration
def test_publish_and_reproduce_after_relocation(tmp_path, monkeypatch):
    try:
        install = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    monkeypatch.setenv("GISMAP_BACKEND", "headless")
    monkeypatch.setenv("GISMAP_WORKER_POOL", "2")
    source = tmp_path / "urban.tif"
    subprocess.run([str(install.python_executable), "-c", """
import sys
import numpy as np
from osgeo import gdal, osr
ds = gdal.GetDriverByName("GTiff").Create(sys.argv[1], 160, 120, 1, gdal.GDT_Byte)
crs = osr.SpatialReference()
crs.ImportFromEPSG(32650)
ds.SetProjection(crs.ExportToWkt())
ds.SetGeoTransform((430000, 50, 0, 3450000, 0, -50))
y, x = np.indices((120, 160))
ds.GetRasterBand(1).WriteArray(((x + y // 2) // 30 % 2).astype(np.uint8))
ds = None
""", str(source)], env=install.build_env(), check=True, timeout=60)
    args = dict(
        layers=[
            dict(
                path=str(source),
                role="dem",
                name="Height",
                style=dict(
                    renderer="pseudocolor",
                    min_value=0,
                    max_value=1,
                    palette="journal_relief",
                ),
            ),
            dict(
                path=str(source),
                role="classes",
                name="Land use",
                style=dict(
                    renderer="paletted",
                    classes=[
                        dict(value=0, color="#dfc27d", label="Built"),
                        dict(value=1, color="#35978f", label="Green"),
                    ],
                ),
            ),
        ],
        project_path=str(tmp_path / "city.qgz"),
        lang="en",
        quality_loop=dict(
            mode="fast",
            dpi=100,
            paper=dict(
                request="Urban zoning and terrain",
                figures=["zoning", "terrain"],
                memory=False,
            ),
        ),
    )
    server = create_server()
    try:
        _, result = asyncio.run(server.call_tool("create_map_layout", args))
    finally:
        server._gismap_manager.close()
    assert result["ok"], result
    bundle = tmp_path / "relocated"
    with ZipFile(result["archive"]) as archive:
        archive.extractall(bundle)
    assert 'lang="en"' in (bundle / "index.html").read_text("utf8")
    jobs = json.loads((bundle / "plan.json").read_text("utf8"))["jobs"]
    assert [job["quality_loop"]["purpose"] for job in jobs] == ["regional", "terrain"]
    assert all(not Path(job["layers"][0]["path"]).is_absolute() for job in jobs)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    subprocess.run([sys.executable, str(bundle / "reproduce.py")], cwd=bundle, env=env,
                   check=True, timeout=240)
    rebuilt, = bundle.glob("rebuild_*")
    for job in jobs:
        for ext in (".qgz", ".png", ".pdf"):
            artifact = Path(job["project_path"]).with_suffix(ext)
            assert (bundle / artifact).stat().st_size > 0
            assert (rebuilt / artifact).stat().st_size > 0
        # PNG metadata contains export timestamps. Compare the rendered pixels.
        png = artifact.with_suffix(".png")
        with Image.open(bundle / png) as original, Image.open(rebuilt / png) as replay:
            assert original.size == replay.size
            assert (
                original.convert("RGBA").tobytes() == replay.convert("RGBA").tobytes()
            )
