"""Check actual GDAL arrays and native QGIS results in the worker interpreter."""

import os
from pathlib import Path
import subprocess
import sys


def exercise(root):
    import numpy as np
    from osgeo import osr
    from gismap_mcp.qgis_worker import processing, turbo
    from gismap_mcp.qgis_worker.runner import WorkerState

    state = WorkerState()
    state.initialize()
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(32650)
    wkt = crs.ExportToWkt()
    # Two local projections without an EPSG identifier must not align by ID.
    local = []
    for meridian in (113.125, 113.375):
        custom = osr.SpatialReference()
        assert custom.ImportFromProj4(
            f"+proj=tmerc +lon_0={meridian} +k=0.9997 +datum=WGS84 +units=m"
        ) == 0
        local.append(custom.ExportToWkt())
    assert all(not turbo._crs_authid_from_wkt(item) for item in local)
    assert not turbo._same_raster_crs(*local)
    assert turbo._same_raster_crs(local[1], custom.ExportToPrettyWkt())
    layers = {}
    for name, size in [("fine", 1), ("coarse", 2)]:
        n = 4 // size
        data = np.arange(n * n, dtype="uint8").reshape(n, n)
        raster = turbo.MemRaster(
            data, (0, size, 0, 4, 0, -size), wkt, "EPSG:32650", None, "Byte"
        )
        layers[name] = str(root / (name + ".tif"))
        turbo.write_raster_mem_or_disk(raster, layers[name])
    padded = turbo._warp_mem_raster_to_target(raster, 5, 4, (0, 1, 0, 4, 0, -1), wkt)
    assert padded.array[0, 0] == 0 and np.isnan(padded.array[:, -1]).all()
    # Equatorial cells straddling the central meridian of UTM zone 50N.
    geographic = turbo.MemRaster(
        data,
        (116.99, 0.01, 0, 0.02, 0, -0.01),
        turbo._wkt_from_crs("EPSG:4326")[0],
        "EPSG:4326",
        3,
        "Byte",
    )
    projected = turbo._warp_mem_raster_to_target(
        geographic, 2, 2, (498900, 1100, 0, 2200, 0, -1100), wkt
    )
    np.testing.assert_array_equal(projected.array, data)
    assert projected.authid == "EPSG:32650" and projected.nodata == 3
    os.environ["GISMAP_TURBO"] = "1"
    shifted = []
    for name, origin in [("a", 0), ("b", 5e-7)]:
        tiny = turbo.MemRaster(
            np.array([[1, 2, 3]], dtype="uint8"),
            (origin, 5e-7, 0, 5e-7, 0, -5e-7),
            geographic.wkt,
            "EPSG:4326",
            None,
            "Byte",
        )
        path = str(root / f"{name}.tif")
        turbo.write_raster_mem_or_disk(tiny, path)
        shifted.append((name, path))
    out_path = str(root / "shifted.tif")
    assert turbo.fast_raster_calculator(shifted, '"a@1" + "b@1"', out_path)
    output = turbo.load_mem_raster(out_path)
    np.testing.assert_array_equal(output.array, [[output.nodata, 3, 5]])
    results = []
    for mode in ("1", "0"):
        os.environ["GISMAP_TURBO"] = mode
        path = str(root / f"calc{mode}.tif")
        result = processing.raster_calculator(
            dict(
                layers=layers,
                expression='"fine@1" + "coarse@1"',
                output_path=path,
                extent=[0, 0, 4, 4],
                cell_size=1,
            )
        )
        assert (result["algorithm_used"] == "gismap:numpy_rastercalc") == (
            mode == "1"
        ), result
        results.append(turbo.load_mem_raster(path).array)
    np.testing.assert_array_equal(*results)
    np.testing.assert_array_equal(
        results[0], np.arange(16).reshape(4, 4) + data.repeat(2, 0).repeat(2, 1)
    )
    if turbo.has_vector_turbo():
        import geopandas as gpd
        from shapely.geometry import box
        from pyproj import CRS

        custom = CRS.from_proj4("+proj=tmerc +lon_0=117.123 +ellps=WGS84 +units=m")
        assert custom.to_authority() is None
        custom_zones = gpd.GeoDataFrame(geometry=[box(0, 0, 2, 4)], crs=custom)
        assert turbo._can_rasterize_zones(custom_zones, custom.to_wkt())
        assert not turbo._can_rasterize_zones(custom_zones, wkt)
        fine = np.arange(16).reshape(4, 4)
        for edge in (2, 3, 4):
            zones = gpd.GeoDataFrame(
                geometry=[box(0, 0, edge, 4), box(2, 0, 4, 4)], crs=32650
            )
            assert turbo._can_rasterize_zones(zones, wkt) == (edge == 2)
            assert not turbo._can_rasterize_zones(
                zones, gpd.GeoSeries(crs=32651).crs.to_wkt()
            )
            src = root / f"zones{edge}.gpkg"
            zones.to_file(src, engine="pyogrio")
            for mode in ("1", "0"):
                os.environ["GISMAP_TURBO"] = mode
                out = root / f"stats{edge}{mode}.gpkg"
                response = processing.zonal_statistics(
                    dict(
                        polygon_path=str(src),
                        raster_path=layers["fine"],
                        statistics=["sum"],
                        column_prefix="z_",
                        output_path=str(out),
                    )
                )
                assert (response["algorithm"]["id"] == "gismap:numpy_zonal") == (
                    edge == 2 and mode == "1"
                ), response
                assert sorted(gpd.read_file(out, engine="pyogrio").z_sum) == sorted(
                    [fine[:, :edge].sum(), fine[:, 2:].sum()]
                )
    state.shutdown()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
else:
    import pytest
    from gismap_mcp.qgis_env import find_qgis, QGISEnvironmentError

    @pytest.mark.integration
    def test_raster_and_zone_parity(tmp_path):
        try:
            install = find_qgis()
        except QGISEnvironmentError as exc:
            pytest.skip(str(exc))
        env = install.build_env(
            extra_pythonpath=[Path(__file__).resolve().parents[1] / "src"]
        )
        env["QT_QPA_PLATFORM"] = "offscreen"
        subprocess.run(
            install.build_python_command(__file__, [str(tmp_path)]),
            cwd=tmp_path,
            env=env,
            check=True,
            timeout=90,
        )

    def test_qt_steps_stay_on_dispatch_thread(monkeypatch):
        import threading
        from gismap_mcp.qgis_worker import workflow

        monkeypatch.setenv("GISMAP_TURBO", "1")
        threads = []

        def execute(action, params):
            threads.append(threading.get_ident())
            assert "_verify" not in params
            return {}

        steps = [
            {"id": name, "action": name, "params": {}}
            for name in ("fix_geometries", "inspect_layer", "style_layer")
        ]
        workflow.run_workflow(
            {"steps": steps, "verify_level": "light"}, executor=execute
        )
        assert threads == [threading.get_ident()] * len(steps)
