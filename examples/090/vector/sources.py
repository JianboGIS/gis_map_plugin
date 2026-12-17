"""Pin upstream data bytes and stage read-only inputs for the GISMap cases."""

import csv
import hashlib
import io
import json
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

CENSUS = "https://www2.census.gov/"
OPEN_CENSUS = "https://www.census.gov/about/policies/open-gov.html"
EDGE = "https://nces.ed.gov/opengis/rest/services/K12_School_Locations/"
EDGE_CATALOG = "https://catalog.data.gov/dataset/public-school-locations-2022-23"
SHAPEFILES = {"counties.zip": "cb_2020_us_county_20m", "places.zip": "tl_2020_10_place"}
SOURCES = {
    "counties.zip": (
        CENSUS + "geo/tiger/GENZ2020/shp/cb_2020_us_county_20m.zip",
        "9394913edbd6f72791b06b84509e59ea2d275d10b73ae27ef87df3bdb061890c",
        "2020 cartographic boundaries, 1:20,000,000",
        OPEN_CENSUS,
    ),
    "area.zip": (
        CENSUS + "geo/docs/maps-data/data/gazetteer/2020_Gazetteer/"
        "2020_Gaz_counties_national.zip",
        "02ef546e4c4f9c032c19616eabb9526caa016f778f41ede3b8c9755dacce20ef",
        "2020 Gazetteer county land area",
        OPEN_CENSUS,
    ),
    "population.zip": (
        CENSUS + "programs-surveys/decennial/2020/data/"
        "01-Redistricting_File--PL_94-171/Delaware/de2020.pl.zip",
        "2d7743cc442574dc785c728e9637c5d4648bef518beef41b5f03756eb56ea78a",
        "2020 Census P.L. 94-171 Delaware, August 2021",
        OPEN_CENSUS,
    ),
    "places.zip": (
        CENSUS + "geo/tiger/TIGER2020/PLACE/tl_2020_10_place.zip",
        "63c7ad0793a3e1f15322a78285c19b9a4bd4530c9759c0b868b67d0845379b30",
        "2020 TIGER/Line Delaware Places",
        OPEN_CENSUS,
    ),
    "schools.geojson": (
        EDGE + "EDGE_GEOCODE_PUBLICSCH_2223/MapServer/0/query?"
        "where=STFIP%3D%2710%27&outFields=NCESSCH%2CNAME%2CSTFIP%2CSCHOOLYEAR"
        "&returnGeometry=true&outSR=4326&orderByFields=NCESSCH&f=geojson",
        "a211bd91d70efc714d30fa7742c550c12d00bdac43133dd5950de274137cddba",
        "2022–23 NCES EDGE CCD, Delaware public schools",
        EDGE_CATALOG,
    ),
}
MAX_BYTES = 4_500_000


def verified_bytes(name, contents):
    actual = hashlib.sha256(contents).hexdigest()
    if actual != SOURCES[name][1]:
        raise ValueError(f"{name}: expected SHA256 {SOURCES[name][1]}, got {actual}")
    return contents


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    for name, (url, _, _, _) in SOURCES.items():
        request = Request(url, headers={"User-Agent": "GISMap-Open-Examples/0.9.0"})
        with urlopen(request, timeout=35) as response:
            contents = response.read(MAX_BYTES + 1)
        if len(contents) > MAX_BYTES:
            raise ValueError(f"Exceeded download limit for {name}")
        (root / name).write_bytes(verified_bytes(name, contents))
    manifest = {name: metadata(name, root) for name in SOURCES}
    (root / "sources.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def metadata(name, root):
    url, sha256, version, policy = SOURCES[name]
    return {
        "url": url,
        "sha256": sha256,
        "bytes": (root / name).stat().st_size,
        "version": version,
        "license": "Public domain, U.S. federal government data",
        "license_url": policy,
        "access": "HTTPS, no authentication or API key",
    }


def verify(root):
    for name in SOURCES:
        with (root / name).open("rb") as stream:
            contents = stream.read(MAX_BYTES + 1)
        verified_bytes(name, contents)


def population(root):
    """P.L. geographic header GEOID to segment 01 P0010001 via LOGRECNO."""
    with ZipFile(root / "population.zip") as archive:
        with archive.open("degeo2020.pl") as geo:
            keys = {
                row[7]: row[9]
                for row in csv.reader(
                    io.TextIOWrapper(geo, encoding="latin1"), delimiter="|"
                )
                if row[2] == "050"
            }
        with archive.open("de000012020.pl") as segment:
            rows = csv.reader(
                io.TextIOWrapper(segment, encoding="latin1"), delimiter="|"
            )
            return keyed((keys[row[4]], int(row[5])) for row in rows if row[4] in keys)


def land_area(root):
    with (
        ZipFile(root / "area.zip") as archive,
        archive.open("2020_Gaz_counties_national.txt") as source,
    ):
        rows = csv.DictReader(
            io.TextIOWrapper(source, encoding="utf-8-sig"), delimiter="\t"
        )
        return keyed(
            (row["GEOID"], int(row["ALAND"])) for row in rows if row["USPS"] == "DE"
        )


def keyed(rows):
    result = {}
    for key, value in rows:
        if key in result or len(key) != 5 or not key.isascii() or not key.isdecimal():
            raise ValueError(f"Duplicate or invalid county GEOID {key!r}")
        result[key] = value
    return result


def extract_shape(root, name, output):
    stem = SHAPEFILES[name]
    with ZipFile(root / name) as archive:
        for extension in ("shp", "shx", "dbf", "prj", "cpg"):
            member = f"{stem}.{extension}"
            (output / member).write_bytes(archive.read(member))
    return output / f"{stem}.shp"


def write_table(output: Path, pop, area):
    """Write a typed OGR table keyed by five-character county GEOID."""
    with output.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("tab_geoid", "population", "aland_m2"))
        for key in sorted(pop.keys() | area.keys()):
            writer.writerow((key, pop.get(key), area.get(key)))
    output.with_suffix(".csvt").write_text(
        '"String","Integer64","Integer64"\n', encoding="utf-8"
    )
    return output
