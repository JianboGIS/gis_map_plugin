"""Independent expected results from the published inputs and stated formulas."""

import csv
import json
import math
import platform
from collections import Counter

import numpy as np

from geo import FILES, create_zones, dimensions, gdal, ogr, osr, read, srs, transform
from geo import warp, write_grid, write_json
from model import (
    ATOL,
    BOUNDS,
    BREAKS,
    CELL,
    HALO,
    HEIGHT,
    LAND,
    RTOL,
    SLOPE_ATOL_DEGREES,
    WEIGHTS,
    WIDTH,
)


def nearest_source(root, key, halo):
    """Apply the inverse source affine to each transformed target cell centre."""
    ds = gdal.Open(str(root / FILES[key]))
    src = ds.GetSpatialRef()
    src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    assert src.IsProjected() and src.GetLinearUnits() == 1
    to_source = osr.CoordinateTransformation(srs(), src)
    affine = gdal.InvGeoTransform(ds.GetGeoTransform())
    y, x = np.indices(dimensions(halo))
    west, _, _, north, _, _ = transform(halo)
    centres = np.column_stack(
        (west + (x.ravel() + 0.5) * CELL, north - (y.ravel() + 0.5) * CELL)
    )
    coords = np.asarray(to_source.TransformPoints(centres))
    col = np.floor(
        affine[0] + affine[1] * coords[:, 0] + affine[2] * coords[:, 1]
    ).astype(int)
    row = np.floor(
        affine[3] + affine[4] * coords[:, 0] + affine[5] * coords[:, 1]
    ).astype(int)
    band = ds.GetRasterBand(1)
    source = band.ReadAsArray()
    assert band.GetNoDataValue() == -9999
    good = (row >= 0) & (col >= 0) & (row < source.shape[0]) & (col < source.shape[1])
    result = np.full(len(good), np.nan)
    result[good] = source[row[good], col[good]]
    result[result == band.GetNoDataValue()] = np.nan
    return result.reshape(dimensions(halo))


def horn(z, cell):
    """Calculate degrees from weighted east-west and north-south rise/run."""
    a, b, c, d, e, f, g, h, i = (
        z[row : row + z.shape[0] - 2, col : col + z.shape[1] - 2]
        for row, col in np.ndindex((3, 3))
    )
    east = ((c - a) + 2 * (f - d) + (i - g)) / (8 * cell)
    south = ((g - a) + 2 * (h - b) + (i - c)) / (8 * cell)
    degrees = np.degrees(np.arctan(np.hypot(east, south)))
    degrees[~np.isfinite(e)] = np.nan
    return np.pad(degrees, 1, constant_values=np.nan)


def plane_fixture():
    row, col = np.indices((9, 9))
    z = (100 + 9 * col + 12 * row).astype(float)
    z[4, 4] = np.nan
    expected = np.full(z.shape, np.nan)
    expected[1:-1, 1:-1] = math.degrees(math.atan(0.5))
    expected[3:6, 3:6] = np.nan
    return z, expected


def distances(roads):
    """Brute-force Euclidean distance between projected raster cell centres."""
    targets = np.argwhere(roads == 1)
    assert len(targets) > 0
    query = np.indices((HEIGHT, WIDTH)).reshape(2, -1).T + HALO
    result = np.empty(len(query))
    for start in range(0, len(query), 384):
        end = min(start + 384, len(query))
        dy = query[start:end, 0, None] - targets[:, 0]
        dx = query[start:end, 1, None] - targets[:, 1]
        result[start:end] = np.sqrt(np.min(dx**2 + dy**2, axis=1)) * CELL
    return result.reshape(HEIGHT, WIDTH)


def suitability(slope, distance, land):
    gradients = np.select([slope < 5, slope < 12, slope < 20], [1.0, 0.6, 0.25])
    access = np.select(
        [distance <= 300, distance <= 600, distance <= 1200], [1.0, 0.6, 0.25]
    )
    use = np.full(land.shape, np.nan)
    for key, (_, _, value) in LAND.items():
        if value is not None:
            use[land == key] = value
    score = WEIGHTS[0] * gradients + WEIGHTS[1] * access + WEIGHTS[2] * use
    score[~np.isfinite(slope) | ~np.isfinite(distance)] = np.nan
    classes = (1 + np.searchsorted(BREAKS, score, side="right")).astype(float)
    classes[~np.isfinite(score)] = np.nan
    return {
        "slope_index": gradients,
        "road_index": access,
        "land_index": use,
        "score": score,
        "classes": classes,
    }


def area_reference(land):
    result = {}
    split = WIDTH // 2
    for name, cells in (("West", land[:, :split]), ("East", land[:, split:])):
        valid = cells[np.isfinite(cells)]
        counts = Counter(valid.astype(int).tolist())
        assert counts.keys() <= LAND.keys()
        result[name] = {
            "valid_pixels": int(valid.size),
            "nodata_pixels": int(cells.size - valid.size),
            "counts": {str(k): counts[k] for k in LAND},
            "area_m2": {str(k): counts[k] * CELL**2 for k in LAND},
        }
    return result


def summary(land, dem, slope, plane, road, model):
    samples = {}
    valid = np.isfinite(model["score"])
    # Choose the westernmost eligible pixel in each road-distance band.
    for label, low, high in (
        ("near", 0, 300),
        ("middle", 300, 600),
        ("far", 600, 1200),
        ("beyond", 1200, np.inf),
    ):
        positions = np.argwhere(valid & (road >= low) & (road < high))
        y, x = min(positions.tolist(), key=lambda cell: (cell[1], cell[0]))
        values = {k: round(float(v[y, x]), 6) for k, v in model.items()}
        samples[label] = {
            "row": y,
            "col": x,
            "land_code": int(land[y, x]),
            "slope_degrees": round(float(slope[y, x]), 6),
            "road_distance_m": round(float(road[y, x]), 6),
            **values,
        }
    return {
        "R02": area_reference(land),
        "R03": {
            "dem_valid": int(np.isfinite(dem).sum()),
            "slope_valid": int(np.isfinite(slope).sum()),
            "plane_valid": int(np.isfinite(plane).sum()),
            "plane_degrees": float(plane[1, 1]),
        },
        "R06": {
            "valid_pixels": int(valid.sum()),
            "water_pixels": int((land == 6).sum()),
            "class_counts": {
                str(k): int((model["classes"] == k).sum()) for k in range(1, 5)
            },
            "samples": samples,
        },
    }


def build(data, out):
    from qgis.core import Qgis

    write_json(
        out / "runtime.json",
        {
            "qgis": Qgis.QGIS_VERSION,
            "qgis_python": platform.python_version(),
            "gdal": gdal.VersionInfo("RELEASE_NAME"),
            "proj": osr.GetPROJVersionMajor(),
            "numpy": np.__version__,
        },
    )
    for name in FILES:
        warp(data, out, name)
    create_zones(out)
    land = nearest_source(data, "land", 0)
    road = nearest_source(data, "roads", HALO)
    np.testing.assert_array_equal(read(out / "land.tif"), land)
    np.testing.assert_array_equal(read(out / "roads.tif", grid=False), road)
    dem = read(out / "dem.tif")
    slope = horn(dem, CELL)
    fixture, plane = plane_fixture()
    write_grid(out / "plane.tif", fixture, unit="m")
    distance = distances(road)
    model = suitability(slope, distance, land)
    write_json(
        out / "reference.json", summary(land, dem, slope, plane, distance, model)
    )
    np.savez_compressed(
        out / "reference.npz",
        land=land,
        slope=slope,
        plane=plane,
        distance=distance,
        **model,
    )


def validate_area(out, expected):
    ds = ogr.Open(str(out / "zonal_histogram.gpkg"))
    layer = ds.GetLayer(0)
    assert layer.GetSpatialRef().IsSame(srs())
    assert layer.GetSpatialRef().GetAttrValue("PROJECTION") == "Albers_Conic_Equal_Area"
    assert layer.GetSpatialRef().GetLinearUnits() == 1
    observed = {}
    definition = layer.GetLayerDefn()
    fields = {
        definition.GetFieldDefn(i).GetName() for i in range(definition.GetFieldCount())
    }
    assert not {name for name in fields if name.startswith("H_")} - {
        *(f"H_{k}" for k in LAND),
        "H_NODATA",
    }
    x0, y0, x1, y1 = BOUNDS
    split = x0 + WIDTH // 2 * CELL
    envelopes = {"West": (x0, split, y0, y1), "East": (split, x1, y0, y1)}
    for feature in layer:
        name = feature["zone"]
        geometry = feature.GetGeometryRef()
        full_area = (
            expected[name]["valid_pixels"] + expected[name]["nodata_pixels"]
        ) * CELL**2
        assert geometry.IsValid() and geometry.GetArea() == full_area
        assert geometry.GetGeometryName() == "POLYGON"
        assert geometry.GetEnvelope() == envelopes[name]
        assert name not in observed
        counts = {
            str(k): int(feature[f"H_{k}"]) if f"H_{k}" in fields else 0 for k in LAND
        }
        observed[name] = {
            "counts": counts,
            "area_m2": {k: v * CELL**2 for k, v in counts.items()},
            "valid_pixels": sum(counts.values()),
            "nodata_pixels": full_area // CELL**2 - sum(counts.values()),
        }
        if "H_NODATA" in fields:
            assert feature["H_NODATA"] == observed[name]["nodata_pixels"]
    assert observed == expected, observed
    assert sum(zone["nodata_pixels"] for zone in observed.values()) > 0
    with (out / "R02-zone-area.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["zone", "land_code", "land_cover", "valid_pixels", "area_m2"])
        for zone, result in observed.items():
            for code, count in result["counts"].items():
                writer.writerow(
                    [zone, code, LAND[int(code)][0], count, result["area_m2"][code]]
                )
    return {
        "crs": f"EPSG:{layer.GetSpatialRef().GetAuthorityCode(None)}",
        "cell_area_m2": CELL**2,
        "nearest_source_category_match": True,
        "zones": observed,
    }


def compare(actual, expected, *, exact=False, atol=ATOL):
    valid = np.isfinite(expected)
    np.testing.assert_array_equal(np.isfinite(actual), valid)
    assert valid.any()
    if exact:
        np.testing.assert_array_equal(actual[valid], expected[valid])
    else:
        np.testing.assert_allclose(actual[valid], expected[valid], atol=atol, rtol=RTOL)
    return {
        "valid_pixels": int(valid.sum()),
        "max_absolute_error": float(np.abs(actual[valid] - expected[valid]).max()),
    }


def validate_suitability(out, ref, expected):
    actual_distance = read(out / "roads_distance.tif")
    assert np.isfinite(actual_distance).all()
    # Distances beyond 1,200 m have no influence. The 40-cell halo retains all
    # potential roads at 1,200 m or less, including across the study boundary.
    cap = 1200 + CELL
    distance = compare(
        np.minimum(actual_distance, cap), np.minimum(ref["distance"], cap)
    )
    layers = {
        key: read(out / f"{key}.tif")
        for key in ("slope_index", "road_index", "land_index", "score", "classes")
    }
    checks = {
        "distance_m_capped": distance,
        "weight_sum": sum(WEIGHTS),
        "class_breaks": BREAKS,
    }
    assert math.isclose(sum(WEIGHTS), 1)
    assert not np.isfinite(layers["score"][ref["land"] == 6]).any()
    for key, values in layers.items():
        ref_values = ref[key]
        if key == "slope_index":
            ref_values = np.where(np.isfinite(ref["slope"]), ref_values, np.nan)
        checks[key] = compare(values, ref_values, exact=key == "classes")
    checks["reference"] = expected
    physical_layers = {
        "land_code": read(out / "land.tif"),
        "slope_degrees": read(out / "slope.tif"),
        "road_distance_m": actual_distance,
    }
    checks["measured_samples"] = {
        label: {
            key: float(values[sample["row"], sample["col"]])
            for key, values in (physical_layers | layers).items()
        }
        for label, sample in expected["samples"].items()
    }
    return checks


def validate(out, case):
    expected = json.loads((out / "reference.json").read_text(encoding="utf-8"))[case]
    with np.load(out / "reference.npz", allow_pickle=False) as ref:
        if case == "R02":
            checks = validate_area(out, expected)
        elif case == "R03":
            dem = gdal.Open(str(out / "dem.tif"))
            assert dem.GetRasterBand(1).GetUnitType() == "m"
            checks = {
                "dem_unit": "m",
                "horizontal_unit": "m",
                "slope_unit": "degrees",
                "slope_atol_degrees": SLOPE_ATOL_DEGREES,
                "slope": compare(
                    read(out / "slope.tif"), ref["slope"], atol=SLOPE_ATOL_DEGREES
                ),
                "known_plane": compare(
                    read(out / "plane_slope.tif", grid=False), ref["plane"]
                ),
                "reference": expected,
            }
        elif case == "R06":
            checks = validate_suitability(out, ref, expected)
        else:
            raise ValueError(case)
    write_json(out / f"{case}-checks.json", checks)
