"""Prepare once online, then run the three terrain cases from local files."""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import find_qgis

from model import BREAKS, CELL, CLASSES, CRS, LAND, WEIGHTS
from sources import HERE, digest, download, manifest, verify

CASE_IDS = ("R02", "R03", "R06")


def write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def worker_io(qgis, env, mode, root, out, *args):
    return subprocess.run(
        [
            str(qgis.python_executable),
            str(HERE / "geo.py"),
            mode,
            str(root),
            str(out),
            *args,
        ],
        env=qgis.build_env(env),
        timeout=180,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )


def local_io(qgis, env, mode, root, out, *args):
    result = worker_io(qgis, env, mode, root, out, *args)
    if result.returncode or result.stdout:
        (out / f"{'-'.join((mode, *args))}.log").write_text(
            result.stdout, encoding="utf-8"
        )
    if result.returncode:
        raise RuntimeError(
            f"QGIS Python {mode} failed with exit code {result.returncode}"
        )


class Case:
    def __init__(self, backend, root):
        self.backend = backend
        self.root = root
        self.calls = []

    def file(self, name):
        return str(self.root / name)

    def call(self, action, params):
        entry = {"action": action, "algorithm": params.get("algorithm_id"), "ok": False}
        self.calls.append(entry)
        start = time.perf_counter()
        try:
            result = self.backend.execute(action, params)
            entry["response_bytes"] = len(
                json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            entry["ok"] = True
            return result
        finally:
            entry["seconds"] = round(time.perf_counter() - start, 3)

    def algorithm(self, algorithm, output, **parameters):
        return self.call(
            "run_qgis_algorithm",
            {
                "algorithm_id": algorithm,
                "parameters": parameters,
                "output_path": self.file(output),
            },
        )

    def calc(self, output, expression, **layers):
        return self.call(
            "raster_calculator",
            {
                "layers": {alias: self.file(name) for alias, name in layers.items()},
                "expression": expression,
                "crs": f"EPSG:{CRS}",
                "cell_size": CELL,
                "output_path": self.file(output),
            },
        )

    def slope(self, input_file, output):
        self.algorithm(
            "gdal:slope",
            output,
            INPUT=self.file(input_file),
            BAND=1,
            SCALE=1.0,
            AS_PERCENT=False,
            COMPUTE_EDGES=False,
            ZEVENBERGEN=False,
        )

    def map(self, stem, title, subtitle, legend, layers):
        path = self.file(f"{stem}.qgz")
        self.call(
            "create_map_layout",
            {
                "project_path": path,
                "preset": "b05_wake_terrain",
                "project_crs": f"EPSG:{CRS}",
                "title": title,
                "subtitle": subtitle,
                "legend_title": legend,
                "footer": (
                    "Mitasova and Neteler | OSGeo North Carolina educational dataset "
                    "(adapted) | CC BY-SA 3.0 | creativecommons.org/licenses/by-sa/3.0/"
                ),
                "layers": [dict(spec, path=self.file(file)) for file, spec in layers],
            },
        )
        exported = self.call(
            "export_map",
            {
                "project_path": path,
                "output_dir": str(self.root),
                "filename": stem,
                "formats": ["png"],
                "dpi": 125,
            },
        )
        image = self.root / f"{stem}.png"
        assert image.is_file() and image.stat().st_size > 10_000
        assert exported["ok"], exported["layout_problems"]
        return {
            "path": image.name,
            "sha256": digest(image),
            "bytes": image.stat().st_size,
            "pixels": exported["expected_pixels"],
            "review_required": exported["review_required"],
        }


def palette(values):
    return {
        "renderer": "paletted",
        "classes": [
            {"value": k, "label": entry[0], "color": entry[1]}
            for k, entry in values.items()
        ],
    }


def analyze(case, engine, crop):
    if case == "R02":
        engine.algorithm(
            "native:zonalhistogram",
            "zonal_histogram.gpkg",
            INPUT_RASTER=engine.file("land.tif"),
            RASTER_BAND=1,
            INPUT_VECTOR=engine.file("zones.gpkg"),
            COLUMN_PREFIX="H_",
        )
    elif case == "R03":
        engine.slope("dem.tif", "slope.tif")
        engine.slope("plane.tif", "plane_slope.tif")
    else:
        engine.algorithm(
            "gdal:proximity",
            "roads_halo_distance.tif",
            INPUT=engine.file("roads.tif"),
            BAND=1,
            VALUES="1",
            UNITS=0,
            NODATA=-9999,
            DATA_TYPE=5,
        )
        crop()
        engine.calc(
            "slope_index.tif",
            '0.25*("s@1"<20)+0.35*("s@1"<12)+0.40*("s@1"<5)',
            s="slope.tif",
        )
        engine.calc(
            "road_index.tif",
            '0.25*("d@1"<=1200)+0.35*("d@1"<=600)+0.40*("d@1"<=300)',
            d="roads_distance.tif",
        )
        use = "+".join(
            f'{entry[2]}*("l@1"={code})'
            for code, entry in LAND.items()
            if entry[2] is not None
        )
        engine.calc("land_index.tif", f'({use})/("l@1"!=6)', l="land.tif")
        engine.calc(
            "score.tif",
            "+".join(f'{w}*"{name}@1"' for w, name in zip(WEIGHTS, "sdl")),
            s="slope_index.tif",
            d="road_index.tif",
            l="land_index.tif",
        )
        classes = "1+" + "+".join(f'("score@1">={cut})' for cut in BREAKS)
        engine.calc("classes.tif", classes, score="score.tif")


def render(case, engine):
    location = "Southwest Wake County, North Carolina"
    if case == "R02":
        return [
            engine.map(
                "R02",
                "Land cover by analysis zone",
                f"{location} | 1996",
                "Land cover",
                [
                    (
                        "zones.gpkg",
                        {
                            "name": "Analysis zones",
                            "style": {
                                "renderer": "single",
                                "color": "transparent",
                                "stroke_color": "#303c46",
                                "stroke_width": 0.35,
                                "labels": {"field": "zone"},
                            },
                        },
                    ),
                    ("land.tif", {"name": "Land cover", "style": palette(LAND)}),
                ],
            )
        ]
    if case == "R03":
        return [
            engine.map(
                "R03",
                "Terrain slope",
                f"{location} | Horn gradient",
                "Slope (degrees)",
                [
                    (
                        "slope.tif",
                        {
                            "name": "Slope (degrees)",
                            "style": {
                                "renderer": "pseudocolor",
                                "palette": "viridis",
                                "min_value": 0,
                                "max_value": 30,
                                "classes": 7,
                            },
                        },
                    )
                ],
            ),
            engine.map(
                "R03-elevation",
                "Terrain elevation",
                location,
                "Elevation (m)",
                [
                    (
                        "dem.tif",
                        {
                            "name": "Elevation (m)",
                            "style": {
                                "renderer": "pseudocolor",
                                "palette": "terrain_dem",
                                "min_value": 55,
                                "max_value": 160,
                                "classes": 7,
                            },
                        },
                    )
                ],
            ),
        ]
    return [
        engine.map(
            "R06",
            "Illustrative site suitability",
            f"{location} | slope 45%, major road proximity 35%, land cover 20%",
            "Suitability",
            [("classes.tif", {"name": "Suitability", "style": palette(CLASSES)})],
        )
    ]


def run_case(case, backend, qgis, env, root, out):
    begin = time.perf_counter()
    engine = Case(backend, out)
    record = {"id": case, "ok": False, "checks": {}, "preview": None}
    try:
        analyze(case, engine, lambda: local_io(qgis, env, "crop", root, out))
        local_io(qgis, env, "validate", root, out, case)
        record["checks"] = json.loads(
            (out / f"{case}-checks.json").read_text(encoding="utf-8")
        )
        images = render(case, engine)
        record["preview"] = images[0]["path"]
        record["previews"] = images
        record["ok"] = True
    except Exception as error:
        record["error"] = str(error)
    record["calls"] = engine.calls
    record["seconds"] = round(time.perf_counter() - begin, 3)
    return record


def run(root, out):
    if root == out or root in out.parents or out in root.parents:
        raise ValueError("Input and new output directories must be disjoint")
    out.mkdir(parents=True, exist_ok=False)
    start = time.perf_counter()
    records = []
    report = {"cases": records, "sources": manifest(), "os_network_isolation": False}
    try:
        before = verify(root)
        qgis = find_qgis()
        env = dict(
            os.environ,
            PROJ_NETWORK="OFF",
            GDAL_PAM_ENABLED="NO",
            GISMAP_PRESETS_DIR=str(HERE),
        )
        local_io(qgis, env, "build", root, out)
        report["runtime"] = json.loads(
            (out / "runtime.json").read_text(encoding="utf-8")
        )
        report["runtime"]["python"] = platform.python_version()
        frozen = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))
        reference = json.loads((out / "reference.json").read_text(encoding="utf-8"))
        if frozen != reference:
            raise ValueError("Independent source results differ from expected.json")
        backend = HeadlessWorkerBackend(installation=qgis, env=env, pool_size=1)
        try:
            for case in CASE_IDS:
                records.append(run_case(case, backend, qgis, env, root, out))
        finally:
            backend.close()
        report["inputs_unchanged"] = before == verify(root)
    except Exception as error:
        report["error"] = str(error)
    finally:
        for case in CASE_IDS[len(records) :]:
            records.append(
                {
                    "id": case,
                    "ok": False,
                    "checks": {},
                    "preview": None,
                    "error": report.get("error", "Case did not run"),
                }
            )
        report["seconds"] = round(time.perf_counter() - start, 3)
        report["tool_calls"] = sum(len(case.get("calls", [])) for case in records)
        report["structured_response_bytes"] = sum(
            call.get("response_bytes", 0)
            for case in records
            for call in case.get("calls", [])
        )
        report["ok"] = bool(report.get("inputs_unchanged")) and all(
            c["ok"] for c in records
        )
        write_json(out / "report.json", report)
    for case in records:
        print(case["id"], "PASS" if case["ok"] else case.get("error", "FAIL"))
    return 0 if report["ok"] else 1


def local_only(event, _):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("The run command uses local inputs only")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "run"):
        command = subparsers.add_parser(name)
        command.add_argument("--data-dir", type=Path, required=True)
        if name == "run":
            command.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    root = args.data_dir.resolve()
    if args.command == "prepare":
        print(
            f"Verified original GeoTIFF members. ZIP transfer: {download(root)} bytes."
        )
        return 0
    sys.addaudithook(local_only)
    return run(root, args.output_dir.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
