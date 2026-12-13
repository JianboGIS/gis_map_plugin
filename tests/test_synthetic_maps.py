import numpy as np
import pytest

from gismap_mcp.qgis_worker import turbo
from scripts.synthetic_maps import observations, passed, publish


def test_domain_oracles():
    data = observations()
    assert data == observations()
    sites = data["features"]
    assert len({tuple(s["geometry"]["coordinates"]) for s in sites}) == len(sites) == 48
    for field, total in [("rain_mm", 936), ("canopy_pct", 3120), ("trips_day", 5160)]:
        assert sum(s["properties"][field] for s in sites) == total


@pytest.mark.integration
def test_synthetic_publication(tmp_path):
    reports = publish(tmp_path / "maps")
    assert set(reports) == {"rain_mm", "canopy_pct", "trips_day"}
    for report in reports.values():
        assert passed(report), report


def test_rotated_grid_uses_four_outer_corners():
    # Pixel vectors (3,4) and (4,-3) are orthogonal and both five metres long.
    grid = turbo.MemRaster(np.zeros((2, 3)), (10, 3, 4, 20, 4, -3), "", None)
    assert grid.bbox == [10, 14, 27, 32]


@pytest.mark.parametrize("spacing", [1.0, 5e-7, 1e-13])
def test_physical_unit_slope_faces_west(spacing):
    dem = np.tile(np.arange(5) * spacing, (5, 1))
    light = turbo._hillshade_illumination(
        dem,
        np.isfinite(dem),
        azimuth=270,
        altitude=45,
        scale=1,
        z_factor=1,
        multidirectional=False,
        x_resolution=spacing,
        y_resolution=spacing,
    )
    np.testing.assert_allclose(light[1:-1, 1:-1], 1, atol=1e-6)
