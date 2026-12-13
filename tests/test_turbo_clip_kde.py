"""Run Turbo in QGIS Python so a native fallback cannot hide a regression."""

from pathlib import Path
import subprocess


def _exercise():
    from gismap_mcp.qgis_worker import turbo

    if not (turbo.has_vector_turbo() and turbo.has_scipy()):
        raise SystemExit(77)

    import geopandas as gpd
    import numpy as np
    from shapely.geometry import Point, box

    crs = "EPSG:32650"
    mask = gpd.GeoDataFrame(geometry=[box(0, 0, 2, 1)], crs=crs)
    turbo.STORE.put_mem("mem://mask", turbo.MemVector(mask, crs, "Polygon"))
    for dtype in (np.uint8, np.uint16):
        values = np.array([[np.iinfo(dtype).max, 1, 5]], dtype=dtype)
        ras = turbo.MemRaster(values, (0, 1, 0, 1, 0, -1), mask.crs.to_wkt(), crs, 1)
        turbo.STORE.put_mem("mem://classes", ras)
        assert turbo.fast_clip_raster("mem://classes", "mem://mask", "mem://clipped")
        clipped = turbo.load_mem_raster("mem://clipped")
        assert clipped.nodata == -9999
        assert clipped.dtype_name == "Int32"
        np.testing.assert_array_equal(
            clipped.array, [[np.iinfo(dtype).max, -9999, -9999]]
        )
        assert values[0, 2] == 5

    points = gpd.GeoDataFrame(
        {"weight": [1, 2, 0]},
        geometry=[Point(-0.5, 0.5), Point(8.5, 0.5), Point(3.5, 0.5)],
        crs=crs,
    )
    turbo.STORE.put_mem("mem://points", turbo.MemVector(points, crs, "Point"))
    for fill in (False, True):
        assert turbo.fast_kernel_density(
            "mem://points",
            "mem://kde",
            radius=1.5,
            pixel_size=1,
            weight_field="weight",
            extent=[0, 0, 8, 1],
            fill_nodata=fill,
        )
        result = turbo.load_mem_raster("mem://kde")
        empty = 0 if fill else result.nodata
        edge = (1 - (1 / 1.5) ** 2) ** 2
        np.testing.assert_allclose(
            result.array, [[edge, empty, 0, 0, 0, empty, empty, 2 * edge]], atol=1e-7
        )
        assert result.geotransform == (0, 1, 0, 1, 0, -1)


if __name__ == "__main__":
    _exercise()
else:
    import pytest

    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    @pytest.mark.integration
    def test_clip_and_kde_turbo():
        try:
            install = find_qgis()
        except QGISEnvironmentError as exc:
            pytest.skip(str(exc))
        env = install.build_env(
            extra_pythonpath=[Path(__file__).resolve().parents[1] / "src"]
        )
        env["GISMAP_TURBO"] = "1"
        run = subprocess.run(
            install.build_python_command(__file__),
            env=env,
            capture_output=True,
            timeout=90,
        )
        if run.returncode == 77:
            pytest.skip("QGIS Python lacks optional Turbo dependencies")
        assert run.returncode == 0, run.stderr.decode(errors="replace")
