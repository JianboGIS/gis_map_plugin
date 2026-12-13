"""Paired runs against QGIS processing algorithms on synthetic urban fixtures."""

import os
from pathlib import Path
import subprocess
import sys


def compare(root):
    import numpy as np
    from gismap_mcp.qgis_worker import processing, turbo
    from gismap_mcp.qgis_worker.runner import WorkerState

    state = WorkerState()
    state.initialize()
    crs = "EPSG:32650"
    wkt = turbo._wkt_from_crs(crs)[0]
    dem = root / "dem.tif"
    y, x = np.indices((9, 9))
    values = (x * 2 + y * 3).astype("uint8")
    values[4, 4] = 254
    values[6, 1] = 255
    turbo.write_raster_mem_or_disk(
        turbo.MemRaster(values, (500000, 1, 0, 1009, 0, -1), wkt, crs, 254, "Byte"), dem
    )

    def run(label, algorithm, fast_id, params):
        results = []
        for mode in ("1", "0"):
            os.environ["GISMAP_TURBO"] = mode
            target = str(root / f"{label}_{mode}.tif")
            if algorithm == "kde":
                response = processing.kernel_density(dict(params, output_path=target))
            else:
                response = processing.run_qgis_algorithm(
                    dict(algorithm_id=algorithm, parameters=dict(params, OUTPUT=target))
                )
            native_id = (
                "qgis:heatmapkerneldensityestimation"
                if algorithm == "kde"
                else algorithm
            )
            if algorithm == "kde" and "extent" in params:
                native_id = "gismap:window_kde"
            assert response["algorithm"]["id"] == (
                fast_id if mode == "1" else native_id
            ), response
            results.append(turbo.load_mem_raster(target))
        assert results[0].geotransform == results[1].geotransform
        assert results[0].nodata == results[1].nodata
        return results

    for multi, edges in [(False, False), (False, True), (True, True)]:
        fast, native = run(
            f"shade{multi}{edges}",
            "gdal:hillshade",
            "gismap:gdal_hillshade",
            dict(
                INPUT=str(dem),
                MULTIDIRECTIONAL=multi,
                COMPUTE_EDGES=edges,
                ALTITUDE=45,
                AZIMUTH=315,
            ),
        )
        assert fast.nodata == 0
        if edges:
            np.testing.assert_array_equal(fast.array == 0, values == 254)
        else:
            assert not fast.array[3:6, 3:6].any()
        np.testing.assert_array_equal(fast.array, native.array)
    if turbo.has_vector_turbo():
        import geopandas as gpd
        from shapely.geometry import box, Point

        mask = root / "mask.gpkg"
        gpd.GeoDataFrame(geometry=[box(500000, 1000, 500006, 1009)], crs=crs).to_file(
            mask, engine="pyogrio"
        )
        fast, native = run(
            "clip",
            "gdal:cliprasterbymasklayer",
            "gismap:fast_clipraster",
            dict(
                INPUT=str(dem),
                MASK=str(mask),
                CROP_TO_CUTLINE=False,
                KEEP_RESOLUTION=True,
                NODATA=-9999,
                DATA_TYPE=5,
            ),
        )
        assert fast.nodata == -9999
        assert fast.array.dtype == native.array.dtype == np.int32
        np.testing.assert_array_equal(fast.array, native.array)
        np.testing.assert_array_equal(
            fast.array,
            np.where((x < 6) & (values != 254), values.astype(np.int32), -9999),
        )
        if turbo.has_scipy():
            points = root / "points.gpkg"
            gpd.GeoDataFrame(
                geometry=[Point(500000, 1000), Point(500004, 1003)], crs=crs
            ).to_file(points, engine="pyogrio")
            # Radius 1.5 places points at cell centers, radius 2 at corners.
            for radius, engine in [(1.5, "gismap:fft_kde"), (2, "gismap:window_kde")]:
                fast, native = run(
                    f"kernel{radius}",
                    "kde",
                    engine,
                    dict(
                        input_path=str(points),
                        radius=radius,
                        pixel_size=1,
                        fill_nodata=False,
                    ),
                )
                np.testing.assert_array_equal(
                    fast.array == fast.nodata, native.array == native.nodata
                )
                np.testing.assert_allclose(fast.array, native.array, atol=1e-7)
            fast, native = run(
                "filled",
                "kde",
                "gismap:window_kde",
                dict(input_path=str(points), radius=2, pixel_size=1, fill_nodata=True),
            )
            assert not (fast.array == fast.nodata).any()
            np.testing.assert_allclose(fast.array, native.array, atol=1e-7)
            fast, replay = run(
                "aligned",
                "kde",
                "gismap:fft_kde",
                dict(
                    input_path=str(points),
                    radius=1.5,
                    pixel_size=1,
                    fill_nodata=False,
                    extent=[500000.5, 999.5, 500003.5, 1003.5],
                ),
            )
            assert fast.shape == (4, 3)
            assert fast.array[0, -1] > 0 and fast.array[-1, 0] > 0
            np.testing.assert_allclose(fast.array, replay.array, atol=1e-7)
    state.shutdown()


if __name__ == "__main__":
    compare(Path(sys.argv[1]))
else:
    import pytest
    from gismap_mcp.qgis_env import find_qgis, QGISEnvironmentError

    @pytest.mark.integration
    def test_turbo_surface_parity(tmp_path):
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
