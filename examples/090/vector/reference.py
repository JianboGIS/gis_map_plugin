"""Independent OGR/GEOS geometry checks, run with the QGIS Python interpreter."""

import json
import math
import sys
from pathlib import Path

from osgeo import gdal, ogr, osr

from sources import SHAPEFILES

METRIC_CRS = 32618
WILMINGTON = "1077580"
RADIUS = 500
QUADRANT_SEGMENTS = 64
XY_TOLERANCE_M = 0.02
TOPOLOGY_TOLERANCE_M2 = 25
COUNTIES = {
    "10001": (181851, 1517891095, "100 to <250"),
    "10003": (570719, 1104206946, "250 or more"),
    "10005": (237378, 2424633517, "<100"),
}
MISSING = {
    "10001": ["population"],
    "10003": ["aland_m2"],
    "10005": ["population", "aland_m2"],
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(actual, expected, label, *, absolute=1e-8, relative=1e-6):
    require(
        abs(actual - expected) <= absolute + relative * abs(expected),
        f"{label}: {actual!r} differs from reference {expected!r}",
    )


def read(path, *, key=None, select=None, target_crs=None):
    """Return stable keys, attributes and detached geometries without editing input."""
    dataset = ogr.Open(str(path), 0)
    require(dataset is not None, f"OGR cannot open {path}")
    layer = dataset.GetLayer()
    if select is not None:
        layer.SetAttributeFilter(select)
    crs = layer.GetSpatialRef().Clone()
    crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = None
    if target_crs is not None:
        transform = osr.CoordinateTransformation(crs, epsg(target_crs))
    records = {}
    for feature in layer:
        fields = feature.items()
        stable_key = fields[key] if key else feature.GetFID()
        require(stable_key not in records, f"Duplicate {stable_key} in {path}")
        geometry = feature.GetGeometryRef().Clone()
        if transform is not None:
            require(
                geometry.Transform(transform) == 0, f"Could not transform {stable_key}"
            )
        records[stable_key] = (fields, geometry)
    return records, crs


def epsg(code):
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(code)
    crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return crs


def raw_shape(root, name):
    return f"/vsizip/{(root / name).as_posix()}/{SHAPEFILES[name]}.shp"


def polygon_check(geometry, label):
    require(
        geometry.GetGeometryName() in {"POLYGON", "MULTIPOLYGON"}
        and not geometry.IsEmpty()
        and geometry.IsValid(),
        f"Invalid polygon for {label}",
    )


def topology(actual, expected, label, tolerance=TOPOLOGY_TOLERANCE_M2):
    polygon_check(actual, label)
    delta = actual.SymDifference(expected).GetArea()
    near(delta, 0, label, absolute=tolerance)
    return delta


def polygon_parts(geometry):
    if geometry.GetGeometryName() == "POLYGON":
        return (geometry.GetGeometryCount() - 1,)
    return tuple(sorted(part.GetGeometryCount() - 1 for part in geometry))


def bounds(geometries):
    envelopes = [geometry.GetEnvelope() for geometry in geometries]
    return [
        min(e[0] for e in envelopes),
        min(e[2] for e in envelopes),
        max(e[1] for e in envelopes),
        max(e[3] for e in envelopes),
    ]


def verify_counties(root, out):
    source, raw_crs = read(
        raw_shape(root, "counties.zip"), key="GEOID", select="STATEFP = '10'"
    )
    result, result_crs = read(out / "density.gpkg", key="GEOID")
    missing, missing_crs = read(out / "density_missing.gpkg", key="GEOID")
    require(
        raw_crs.IsSame(result_crs) and raw_crs.IsSame(missing_crs), "County CRS changed"
    )
    require(
        source.keys() == result.keys() == missing.keys() == COUNTIES.keys(),
        "County keys changed",
    )
    transform = osr.CoordinateTransformation(raw_crs, epsg(METRIC_CRS))
    map_bounds = bounds(geometry for _, geometry in source.values())
    rows = {}
    for key, (population, land, band) in COUNTIES.items():
        actual, geometry = result[key]
        probe, probe_geom = missing[key]
        require(actual["joined_geoid"] == key, f"{key}: wrong joined GEOID")
        expected_key = None if len(MISSING[key]) == 2 else key
        require(
            probe["joined_geoid"] == expected_key, f"{key}: wrong probe join status"
        )
        km2 = land / 1_000_000
        density = population / km2
        source_geom = source[key][1]
        for shape in (source_geom, geometry, probe_geom):
            require(shape.Transform(transform) == 0, f"Could not transform {key}")
            polygon_check(shape, key)
        geometry_delta = topology(geometry, source_geom, key, tolerance=0.01)
        probe_delta = topology(probe_geom, source_geom, key, tolerance=0.01)
        require(
            polygon_parts(geometry)
            == polygon_parts(probe_geom)
            == polygon_parts(source_geom),
            f"{key}: changed polygon components or holes",
        )
        require(
            actual["population"] == population and actual["aland_m2"] == land,
            f"{key}: wrong join",
        )
        require(actual["density_class"] == band, f"{key}: wrong density class")
        near(actual["area_km2"], km2, key)
        near(actual["persons_km2"], density, key)
        for field in ("population", "aland_m2"):
            expected_field = None if field in MISSING[key] else actual[field]
            require(
                probe[field] == expected_field,
                f"{key}: missing-input probe changed {field}",
            )
        expected_area = None if "aland_m2" in MISSING[key] else km2
        require(probe["area_km2"] == expected_area, f"{key}: wrong missing area")
        require(probe["persons_km2"] is None, f"{key}: coerced NULL")
        require(probe["density_class"] == "No data", f"{key}: wrong missing class")
        rows[key] = {
            "population": population,
            "land_m2": land,
            "land_km2": km2,
            "density": actual["persons_km2"],
            "reference_density": density,
            "class": band,
            "geometry_symdiff_m2": geometry_delta,
            "probe_geometry_symdiff_m2": probe_delta,
        }
    return {
        "rows": rows,
        "missing_in_real_input": [],
        "missing_probe": MISSING,
        "source_geometry_unchanged": True,
        "crs": "EPSG:4269",
        "map_bounds": map_bounds,
    }


def disc(center, segments):
    """Construct the independent polygon from analytic circle vertices."""
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for i in range(segments * 4):
        angle = math.tau * i / (segments * 4)
        ring.AddPoint_2D(
            center.GetX() + RADIUS * math.cos(angle),
            center.GetY() + RADIUS * math.sin(angle),
        )
    ring.CloseRings()
    polygon = ogr.Geometry(ogr.wkbPolygon)
    polygon.AddGeometry(ring)
    return polygon


def reference_coverage(root):
    cities, _ = read(
        raw_shape(root, "places.zip"),
        key="GEOID",
        select=f"GEOID = '{WILMINGTON}'",
        target_crs=METRIC_CRS,
    )
    points, _ = read(root / "schools.geojson", key="NCESSCH", target_crs=METRIC_CRS)
    city = cities[WILMINGTON][1]
    polygon_check(city, "Wilmington source")
    require(
        all(
            fields["STFIP"] == "10"
            and fields["SCHOOLYEAR"] == "2022-2023"
            and geom.GetGeometryName() == "POINT"
            for fields, geom in points.values()
        ),
        "Invalid school source fields",
    )
    centers = {
        key: geom for key, (_, geom) in points.items() if city.Distance(geom) <= RADIUS
    }
    pieces = {
        key: disc(geom, QUADRANT_SEGMENTS).Intersection(city)
        for key, geom in centers.items()
    }
    polygons = ogr.Geometry(ogr.wkbMultiPolygon)
    for geom in pieces.values():
        polygon_check(geom, "independent clip")
        if geom.GetGeometryName() == "POLYGON":
            polygons.AddGeometry(geom)
        else:
            for polygon in geom:
                polygons.AddGeometry(polygon)
    fused = polygons.UnionCascaded()
    polygon_check(fused, "independent union")
    aggregate = {
        "source_school_count": len(points),
        "contributing_ids": sorted(centers),
        "outside_city_contributors": sorted(
            key for key, geom in centers.items() if not city.Intersects(geom)
        ),
        "study_m2": city.GetArea(),
        "coverage_m2": fused.GetArea(),
        "unfused_coverage_m2": sum(geom.GetArea() for geom in pieces.values()),
    }
    return city, centers, pieces, fused, aggregate


def verify_coverage(root, out):
    city, centers, pieces, fused, expected = reference_coverage(root)
    frozen = json.loads(
        Path(__file__).with_name("coverage_reference.json").read_text(encoding="utf-8")
    )
    for name, value in frozen.items():
        if name.endswith("_m2"):
            near(expected[name], value, f"Frozen {name}")
        else:
            require(expected[name] == value, f"Frozen {name} differs")
    city_records, city_crs = read(out / "city_metric.gpkg", key="GEOID")
    points, points_crs = read(out / "schools_nearby.gpkg", key="NCESSCH")
    parts, parts_crs = read(out / "clipped_individual.gpkg", key="NCESSCH")
    coverage, coverage_crs = read(out / "coverage.gpkg")
    require(
        all(
            crs.IsSame(epsg(METRIC_CRS)) and crs.GetLinearUnits() == 1
            for crs in (city_crs, points_crs, parts_crs, coverage_crs)
        ),
        "Expected metre UTM CRS",
    )
    require(
        set(city_records) == {WILMINGTON} and len(coverage) == 1,
        "Expected one city and one dissolved feature",
    )
    require(
        points.keys() == centers.keys() == parts.keys(),
        "School selection or clipping changed stable IDs",
    )
    actual_city = city_records[WILMINGTON][1]
    actual = next(iter(coverage.values()))[1]
    topology(actual_city, city, "Study boundary")
    near(
        actual.Difference(actual_city).GetArea(), 0, "Outside study area", absolute=0.01
    )
    max_offset = max(points[key][1].Distance(center) for key, center in centers.items())
    near(max_offset, 0, "Projection position", absolute=XY_TOLERANCE_M)
    max_part_delta = max(
        topology(parts[key][1], piece, key) for key, piece in pieces.items()
    )
    symmetric_difference = topology(actual, fused, "Fused polygon")
    require(polygon_parts(actual) == polygon_parts(fused), "Fused topology changed")
    unfused = sum(geometry.GetArea() for _, geometry in parts.values())
    covered = actual.GetArea()
    require(
        0 < covered < unfused and covered < actual_city.GetArea(),
        "No demonstrated partly overlapping coverage",
    )
    near(covered, expected["coverage_m2"], "Fused area")
    near(unfused, expected["unfused_coverage_m2"], "Unfused area")
    return {
        "reference": expected,
        "study_m2": actual_city.GetArea(),
        "covered_m2": covered,
        "covered_percent": 100 * covered / actual_city.GetArea(),
        "unfused_sum_m2": unfused,
        "duplicate_area_avoided_m2": unfused - covered,
        "fused_features": len(coverage),
        "crs": f"EPSG:{METRIC_CRS}",
        "distance_m": RADIUS,
        "segments_per_quadrant": QUADRANT_SEGMENTS,
        "point_offset_max_m": max_offset,
        "max_per_school_symdiff_m2": max_part_delta,
        "fused_symdiff_m2": symmetric_difference,
        "map_bounds": bounds([city, *centers.values()]),
        "scope": "Straight-line distance only. No travel network or eligibility model.",
    }


if __name__ == "__main__":
    gdal.UseExceptions()
    case, root, *args = sys.argv[1:]
    root = Path(root)
    if case == "freeze":
        result = reference_coverage(root)[-1]
    elif case == "R01":
        result = verify_counties(root, Path(args[0]))
    else:
        result = verify_coverage(root, Path(args[0]))
    print(json.dumps(result, allow_nan=False))
