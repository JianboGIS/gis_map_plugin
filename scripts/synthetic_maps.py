"""Build deterministic synthetic observations and inspect QGIS map exports."""

import argparse
import json
from pathlib import Path

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_env import find_qgis


def observations():
    features = []
    for y in range(6):
        for x in range(8):
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [116 + x / 8, 30 + y / 8],
                    },
                    "properties": {
                        "rain_mm": 10 + 2 * x + y,
                        "canopy_pct": 90 - 5 * x - 3 * y,
                        "trips_day": 20 + 10 * x * y,
                    },
                }
            )
    return {"type": "FeatureCollection", "features": features}


def publish(folder):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    source = folder / "observations.geojson"
    source.write_text(json.dumps(observations()), encoding="utf8")
    worker = HeadlessWorkerBackend(installation=find_qgis(), pool_size=1)
    reports = {}
    try:
        for field in ("rain_mm", "canopy_pct", "trips_day"):
            project = folder / f"{field}.qgz"
            worker.execute(
                "create_map_layout",
                {
                    "layers": [
                        {
                            "path": str(source),
                            "name": field,
                            "style": {
                                "renderer": "graduated",
                                "field": field,
                                "classes": 4,
                                "mode": "jenks",
                                "palette": "brewer_ylgnbu",
                            },
                        }
                    ],
                    "project_path": str(project),
                    "preset": "standard_a4_landscape",
                    "title": f"Synthetic observations - {field}",
                },
            )
            worker.execute(
                "export_map",
                {
                    "project_path": str(project),
                    "formats": ["pdf"],
                    "dpi": 300,
                    "output_dir": str(folder),
                    "filename": field,
                },
            )
            reports[field] = inspect_pdf(folder / f"{field}.pdf")
    finally:
        worker.close()
        (folder / "prepress.json").write_text(
            json.dumps(reports, indent=2), encoding="utf8"
        )
    return reports


def passed(report):
    return bool(
        report.get("fonts")
        and not report["missing_fonts"]
        and report["vector_paths"] > 0
        and report.get("zero_width_strokes") == 0
        and report.get("thin_strokes") == 0
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    reports = publish(parser.parse_args().destination)
    raise SystemExit(0 if all(map(passed, reports.values())) else 1)
