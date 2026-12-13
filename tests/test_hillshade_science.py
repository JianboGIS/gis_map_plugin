import math

import pytest

from gismap_mcp.qgis_worker import processing, turbo


def _shade(grid, multi=True):
    np = pytest.importorskip("numpy")
    return turbo._hillshade_illumination(
        grid,
        np.isfinite(grid),
        azimuth=315,
        altitude=45,
        z_factor=1,
        scale=1,
        multidirectional=multi,
    )


@pytest.mark.parametrize("rise", [-4.0, 0.0, 1.0, 4.0])
def test_mark_illumination_on_east_rising_plane(rise):
    np = pytest.importorskip("numpy")
    dem = np.tile(np.arange(5) * rise, (5, 1))
    # On an east-west slope the west light has zero weight. The SW
    # and NW lights give identical shading and share half the blend.
    expected = (1 + max(0, 1 + rise / math.sqrt(2))) / (
        2 * math.sqrt(2 * (1 + rise**2))
    )
    assert _shade(dem)[2, 2] == pytest.approx(expected)


@pytest.mark.parametrize("multi", [False, True])
def test_distant_peak_does_not_change_flat_cutline(multi):
    np = pytest.importorskip("numpy")
    dem = np.full((9, 9), 100.0)
    dem[4, 4] = np.nan
    dem[0, 0] = 9000
    shade = _shade(dem, multi)
    np.testing.assert_allclose(
        shade[3:6, 3:6][np.isfinite(dem[3:6, 3:6])], math.sqrt(0.5), atol=1e-6
    )


@pytest.mark.parametrize("algorithm", ["gdal:hillshade", "native:hillshade"])
def test_geographic_dem_rejected_before_algorithm_dispatch(monkeypatch, algorithm):
    dem = turbo.MemRaster(None, (0, 1, 0, 0, 0, -1), "geographic", None)
    monkeypatch.setattr(turbo.STORE, "get_mem", lambda path: dem)
    monkeypatch.setattr(turbo, "_crs_meta_dict", lambda *args: {"is_geographic": True})
    with pytest.raises(processing.ProcessingError, match="Reproject"):
        processing._guard_generic_distance_algorithm(algorithm, {"INPUT": "mem://dem"})


@pytest.mark.integration
def test_geographic_dem_rejected_on_disk(tmp_path):
    from gismap_mcp.backends.base import BackendError
    from gismap_mcp.backends.headless import HeadlessWorkerBackend
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    dem = tmp_path / "terrain.asc"
    dem.write_text(
        "ncols 3\nnrows 3\nxllcorner 1\nyllcorner 1\ncellsize 0.1\n"
        "NODATA_value -9999\n1 2 3\n1 2 3\n1 2 3\n",
        encoding="ascii",
    )
    dem.with_suffix(".prj").write_text(
        'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",'
        '6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["Degree",'
        "0.0174532925199433]]",
        encoding="ascii",
    )
    output = tmp_path / "shade.tif"
    backend = HeadlessWorkerBackend(installation=installation, pool_size=1)
    try:
        with pytest.raises(BackendError) as caught:
            backend.execute(
                "run_qgis_algorithm",
                {
                    "algorithm_id": "native:hillshade",
                    "parameters": {"INPUT": str(dem), "OUTPUT": str(output)},
                },
            )
        assert caught.value.code == "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"
        assert not output.exists()
    finally:
        backend.close()
