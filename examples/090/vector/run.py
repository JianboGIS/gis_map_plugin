"""Prepare pinned public inputs and execute the two B05 vector cases offline."""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree

from cases import DENSITY_COLORS, coverage, density
from sources import SOURCES, metadata, prepare, verify

HERE = Path(__file__).resolve().parent
CASES = (("R01", density), ("R04", coverage))


def write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


class Calls:
    def __init__(self, backend):
        self.backend = backend
        self.trace = []

    def execute(self, action, params):
        label = params.get("algorithm_id", action)
        entry = {"action": action, "operation": label, "response_bytes": 0}
        self.trace.append(entry)
        start = time.perf_counter()
        try:
            result = self.backend.execute(action, params)
            entry["response_bytes"] = len(
                json.dumps(
                    result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
            )
            entry["ok"] = not bool(result.get("error"))
            if not entry["ok"]:
                raise RuntimeError(f"{label}: {result['error']}")
            return result
        except Exception as exc:
            entry.update(ok=False, error=str(exc))
            raise
        finally:
            entry["elapsed_s"] = time.perf_counter() - start

    def algorithm(self, identifier, output, **parameters):
        self.execute(
            "run_qgis_algorithm",
            {
                "algorithm_id": identifier,
                "parameters": {
                    key: str(value) if isinstance(value, Path) else value
                    for key, value in parameters.items()
                }
                | {"OUTPUT": str(output)},
            },
        )
        if not output.is_file():
            raise RuntimeError(f"Expected output from {identifier}: {output.name}")
        return output


def reference(qgis, case, data, work, *, timeout=90):
    child = subprocess.run(
        [
            str(qgis.python_executable),
            str(HERE / "reference.py"),
            case,
            str(data),
            str(work),
        ],
        env=qgis.build_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if child.stderr:
        (work / "reference-stderr.log").write_text(child.stderr, encoding="utf-8")
    if child.returncode:
        detail = child.stderr.strip().splitlines()
        raise RuntimeError(
            detail[-1] if detail else f"Reference exit {child.returncode}"
        )
    return json.loads(child.stdout)


def check_preview(case, project, preview, layout, exported, map_bounds):
    diagnostics = exported["diagnostics"][0]
    if not exported["ok"] or exported["review_required"] or not preview.is_file():
        raise ValueError("GISMap export did not pass the layout and PNG checks")
    elements = layout["layout"]
    legend_report = elements["legend"]
    if not legend_report["visible"]:
        raise ValueError("Map legend is hidden")
    if not elements["subtitle"]["visible"] or not elements["footer"]["visible"]:
        raise ValueError("Map units, scope and source text must be visible")
    extent = elements["maps"][0]["extent"]
    if not all(
        extent[i] < map_bounds[i] <= map_bounds[i + 2] < extent[i + 2] for i in (0, 1)
    ):
        raise ValueError(f"Map extent clips source data: {extent}, {map_bounds}")
    with ZipFile(project) as archive:
        filename = next(name for name in archive.namelist() if name.endswith(".qgs"))
        xml = ElementTree.fromstring(archive.read(filename))
    if case == "R01":
        renderer = xml.find(".//maplayer/renderer-v2[@attr='density_class']")
        categories = (
            []
            if renderer is None
            else [item.get("label") for item in renderer.findall("categories/category")]
        )
        if categories != list(DENSITY_COLORS):
            raise ValueError(
                f"Project legend classes do not match the frozen breaks: {categories}"
            )
        legend = categories
    else:
        legend = [
            node.text for node in xml.findall(".//projectlayers/maplayer/layername")
        ]
        if set(legend) != {"Public school", "Within 500 m", "Wilmington city limit"}:
            raise ValueError(f"Project missing coverage legend layers: {legend}")
    return {
        "legend": legend,
        "width": diagnostics["width_px"],
        "height": diagnostics["height_px"],
        "legend_title": legend_report["title"],
        "layout_review": exported["layout_review"],
        "extent": extent,
        "non_white_fraction": diagnostics.get("non_white_fraction"),
        "png_bytes": preview.stat().st_size,
    }


def make_map(call, case, work, out, layers, labels, map_bounds):
    project = work / f"{case}.qgz"
    layout = call.execute(
        "create_map_layout",
        {
            "layers": [{**layer, "path": str(layer["path"])} for layer in layers],
            "project_path": str(project),
            "preset": "b05_county_density" if case == "R01" else "b05_school_coverage",
            "lang": "en",
            **labels,
        },
    )
    write_json(work / "layout.json", layout)
    exported = call.execute(
        "export_map",
        {
            "project_path": str(project),
            "layout_name": layout["layout_name"],
            "formats": ["png"],
            "dpi": 150,
            "filename": case,
            "output_dir": str(out),
        },
    )
    write_json(work / "export.json", exported)
    preview = out / f"{case}.png"
    return preview, check_preview(case, project, preview, layout, exported, map_bounds)


def execute_case(backend, qgis, case, pipeline, data, out):
    start = time.perf_counter()
    work = out / case
    work.mkdir()
    calls = Calls(backend)
    result = {"id": case, "ok": False, "checks": {}, "preview": None}
    try:
        layers, labels = pipeline(calls, data, work)
        analysis = reference(qgis, case, data, work)
        result["checks"]["analysis"] = analysis
        preview, checks = make_map(
            calls, case, work, out, layers, labels, analysis["map_bounds"]
        )
        result["checks"]["map"] = checks
        result.update(preview=preview.name, project=f"{case}/{case}.qgz", ok=True)
    except Exception as exc:
        result["error"] = str(exc)
    result.update(
        calls=len(calls.trace),
        structured_bytes=sum(x["response_bytes"] for x in calls.trace),
        elapsed_s=time.perf_counter() - start,
        operations=calls.trace,
    )
    return result


def run(data, out):
    from gismap_mcp.backends.headless import HeadlessWorkerBackend
    from gismap_mcp.qgis_env import find_qgis

    data, out = data.resolve(), out.resolve()
    if out == data or data in out.parents or out in data.parents:
        raise ValueError("Use disjoint paths for prepared source data and run outputs")
    out.mkdir(parents=True, exist_ok=False)
    start = time.perf_counter()
    report = {
        "cases": [],
        "python_version": platform.python_version(),
        "network": {
            "source_reads": "local only",
            "os_isolation_enforced": False,
            "proj_network": "OFF",
        },
        "peak_memory_bytes": None,
        "peak_memory_note": "Cross-process peak memory unmeasured",
    }
    backend = None
    try:
        verify(data)
        report["sources"] = {name: metadata(name, data) for name in SOURCES}
        os.environ["PROJ_NETWORK"] = "OFF"
        os.environ["GISMAP_TURBO"] = "0"
        os.environ["GISMAP_PRESETS_DIR"] = str(HERE)
        qgis = find_qgis()
        backend = HeadlessWorkerBackend(installation=qgis, pool_size=1)
        environment = backend.execute("check_environment", {})
        report["worker_environment"] = {
            key: environment[key]
            for key in (
                "qgis_version",
                "python_version",
                "gdal_version",
                "proj_version",
            )
        }
        report["cases"] = [
            execute_case(backend, qgis, case, pipeline, data, out)
            for case, pipeline in CASES
        ]
        verify(data)
        report["source_hashes_preserved"] = True
    except Exception as exc:
        report["error"] = str(exc)
        completed = {entry["id"] for entry in report["cases"]}
        for case, _ in CASES:
            if case not in completed:
                report["cases"].append(
                    {
                        "id": case,
                        "ok": False,
                        "checks": {},
                        "preview": None,
                        "error": str(exc),
                    }
                )
    finally:
        if backend is not None:
            backend.close()
        passed = sum(entry["ok"] for entry in report["cases"])
        report["run_summary"] = {
            "passed": passed,
            "expected": len(CASES),
            "retries": 0,
            "elapsed_s": time.perf_counter() - start,
        }
        write_json(out / "report.json", report)
    return "error" not in report and passed == len(CASES)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    options = parser.parse_args()
    if options.action == "prepare":
        prepare(options.data_dir.resolve())
        return 0
    if options.output_dir is None:
        parser.error("run requires --output-dir")
    return 0 if run(options.data_dir, options.output_dir) else 1


if __name__ == "__main__":
    sys.exit(main())
