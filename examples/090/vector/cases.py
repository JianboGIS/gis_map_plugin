"""Candidate analysis and cartography using the GISMap headless worker."""

from sources import extract_shape, land_area, population, write_table

DENSITY_COLORS = {
    "<100": "#c8e1dc",
    "100 to <250": "#6aafa8",
    "250 or more": "#145d69",
    "No data": "#b7bdc1",
}
WILMINGTON_GEOID = "1077580"
UTM = "EPSG:32618"
BUFFER_M = 500


def calculate(call, source, destination, field, formula, *, text=False):
    return call.algorithm(
        "native:fieldcalculator",
        destination,
        INPUT=source,
        FIELD_NAME=field,
        FIELD_TYPE=2 if text else 0,
        FIELD_LENGTH=30,
        FIELD_PRECISION=10,
        FORMULA=formula,
    )


def density_fields(call, out, county, table, stem):
    joined = call.algorithm(
        "qgis:executesql",
        out / f"{stem}_joined.gpkg",
        INPUT_DATASOURCES=[str(county), str(table)],
        INPUT_QUERY="SELECT c.*, t.tab_geoid AS joined_geoid, "
        "CAST(t.population AS INTEGER) AS population, "
        "CAST(t.aland_m2 AS INTEGER) AS aland_m2 "
        "FROM input1 c LEFT JOIN input2 t ON c.GEOID = t.tab_geoid",
        INPUT_GEOMETRY_FIELD="geometry",
        INPUT_GEOMETRY_CRS="EPSG:4269",
    )
    area = calculate(
        call,
        joined,
        out / f"{stem}_area.gpkg",
        "area_km2",
        'CASE WHEN "aland_m2" > 0 THEN "aland_m2" / 1000000.0 END',
    )
    value = calculate(
        call,
        area,
        out / f"{stem}_value.gpkg",
        "persons_km2",
        'CASE WHEN "population" >= 0 AND "area_km2" > 0 '
        'THEN "population" / "area_km2" END',
    )
    return calculate(
        call,
        value,
        out / f"{stem}.gpkg",
        "density_class",
        "CASE WHEN \"persons_km2\" IS NULL THEN 'No data' "
        "WHEN \"persons_km2\" < 100 THEN '<100' "
        "WHEN \"persons_km2\" < 250 THEN '100 to <250' ELSE '250 or more' END",
        text=True,
    )


def density(call, data, out):
    source = extract_shape(data, "counties.zip", out)
    counties = call.algorithm(
        "native:extractbyexpression",
        out / "delaware.gpkg",
        INPUT=source,
        EXPRESSION="\"STATEFP\" = '10'",
    )
    pop, area = population(data), land_area(data)
    complete = write_table(out / "census_tables.csv", pop, area)
    result = density_fields(call, out, counties, complete, "density")
    # Separate verification run with omissions using original public rows.
    probe_pop = {
        key: value for key, value in pop.items() if key not in {"10001", "10005"}
    }
    probe_area = {
        key: value for key, value in area.items() if key not in {"10003", "10005"}
    }
    probe = write_table(out / "census_missing_probe.csv", probe_pop, probe_area)
    density_fields(call, out, counties, probe, "density_missing")
    layers = [
        {
            "path": result,
            "name": "Delaware counties",
            "style": {
                "renderer": "categorized",
                "field": "density_class",
                "categories": DENSITY_COLORS,
                "stroke_color": "#37555d",
                "stroke_width": 0.22,
            },
            "labels": {"field": "NAME", "size_pt": 11, "color": "#142e36"},
        }
    ]
    return layers, {
        "title": "Delaware county population density",
        "subtitle": "2020 Census counts per square kilometre of land",
        "legend_title": "People per km²",
        "footer": "Data from the U.S. Census Bureau 2020 Census and Gazetteer.",
    }


def coverage(call, data, out):
    places = extract_shape(data, "places.zip", out)
    city = call.algorithm(
        "native:extractbyexpression",
        out / "city.gpkg",
        INPUT=places,
        EXPRESSION=f"\"GEOID\" = '{WILMINGTON_GEOID}'",
    )
    metric_city = call.algorithm(
        "native:reprojectlayer", out / "city_metric.gpkg", INPUT=city, TARGET_CRS=UTM
    )
    metric_schools = call.algorithm(
        "native:reprojectlayer",
        out / "schools_metric.gpkg",
        INPUT=data / "schools.geojson",
        TARGET_CRS=UTM,
    )
    schools = call.algorithm(
        "native:extractwithindistance",
        out / "schools_nearby.gpkg",
        INPUT=metric_schools,
        REFERENCE=metric_city,
        DISTANCE=BUFFER_M,
    )
    for mode in ("individual", "fused"):
        buffered = call.algorithm(
            "native:buffer",
            out / f"buffer_{mode}.gpkg",
            INPUT=schools,
            DISTANCE=BUFFER_M,
            SEGMENTS=64,
            DISSOLVE=mode == "fused",
        )
        name = "coverage.gpkg" if mode == "fused" else "clipped_individual.gpkg"
        call.algorithm("native:clip", out / name, INPUT=buffered, OVERLAY=metric_city)
    layers = [
        {
            "path": schools,
            "name": "Public school",
            "style": {
                "renderer": "single",
                "color": "#303754",
                "size": 1.9,
                "stroke_color": "#ffffff",
                "stroke_width": 0.25,
            },
        },
        {
            "path": out / "coverage.gpkg",
            "name": "Within 500 m",
            "style": {
                "renderer": "single",
                "color": "#66b7ad",
                "stroke_color": "#217774",
                "stroke_width": 0.18,
            },
        },
        {
            "path": metric_city,
            "name": "Wilmington city limit",
            "style": {
                "renderer": "single",
                "color": "#e5e8ed",
                "stroke_color": "#405d72",
                "stroke_width": 0.24,
            },
        },
    ]
    return layers, {
        "title": "Public school proximity in Wilmington",
        "subtitle": "500 m straight-line distance to Delaware public schools",
        "legend_title": "Study area and coverage",
        "footer": "Data from NCES EDGE 2022–23 and Census TIGER/Line 2020.",
    }
