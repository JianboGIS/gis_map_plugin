"""Synthetic publication benchmark for the installed QGIS worker."""

import argparse
import json
import math
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image
from pypdf import PdfReader

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_env import find_qgis

WIDTHS = (89, 120, 180)
SCENES = {
    "admin": "全国尺度分区",
    "cities": "城市群",
    "basin": "狭长流域",
    "dem": "山地高程 (m)",
    "land": "土地利用",
    "poi": "POI 密度",
    "ndvi": "NDVI",
    "ecology": "Habitat richness",
}
YEARS = (2010, 2020, 2030)
ROOT = Path(__file__).resolve().parents[1] / "output_demo" / "p72"


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def source(folder, key, year=None):
    name = key + str(year or "")
    style = {
        "renderer": "graduated",
        "field": "score",
        "classes": 4,
        "mode": "equal_interval",
        "palette": "brewer_ylgnbu",
    }
    if key in ("admin", "cities", "basin", "ecology"):
        path = folder / (name + ".geojson")
        features = []
        for i in range(24):
            x, y = i % 6, i // 6
            if key == "admin":
                ring = [
                    [80 + 7 * a, 18 + 6 * b]
                    for a, b in [(x, y), (x + 1, y), (x + 1, y + 1), (x, y + 1), (x, y)]
                ]
                geom = {"type": "Polygon", "coordinates": [ring]}
            elif key == "basin":

                def edge(t, side):
                    return [
                        100 + t * 0.2,
                        30
                        + 0.6 * math.sin(t / 5)
                        + side * (0.08 + 0.07 * math.sin(t / 4) ** 2),
                    ]

                geom = {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            edge(i, -1),
                            edge(i + 1, -1),
                            edge(i + 1, 1),
                            edge(i, 1),
                            edge(i, -1),
                        ]
                    ],
                }
            else:
                scale = 0.25 if key == "cities" else 0.04
                geom = {
                    "type": "Point",
                    "coordinates": [
                        110 + scale * (x + 0.33 * math.sin(i)),
                        30 + scale * (y + 0.38 * math.cos(i)),
                    ],
                }
                style["labels"] = {
                    "field": "site",
                    "font_size": 7,
                    "halo": True,
                    "placement": "around_point",
                }
            features.append(
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": {"score": i * 7 % 24, "site": f"S{i + 1:02}"},
                }
            )
        write_json(path, {"type": "FeatureCollection", "features": features})
    else:
        path = folder / (name + ".asc")
        y, x = np.mgrid[-1:1:120j, -1:1:160j]
        z = np.sin(4 * x + 2 * y) + np.cos(6 * y - x) + 0.35 * np.sin(15 * x + 10 * y)
        if key == "poi":
            points = (
                np.random.default_rng(72)
                .normal([[-0.4, 0.3], [0.35, -0.2]], 0.19, (120, 2, 2))
                .reshape(-1, 2)
            )
            write_json(folder / "points.json", points.tolist())
            values = sum(
                np.exp(-((x - a) ** 2 + (y - b) ** 2) / 0.02) for a, b in points
            )
        elif key == "dem":
            values = 2500 * np.exp(-2 * (x * x + y * y)) * (1 + 0.25 * z)
        else:
            values = np.clip(np.floor(2.5 + z + ((year or 2020) - 2020) / 25), 0, 4)
        style = {
            "renderer": "singleband_pseudocolor",
            "palette": "crameri_batlow",
            "stretch": "minmax",
            "classes": 10,
        }
        if key in ("land", "ndvi"):
            labels = (
                ["水域", "林地", "耕地", "城镇", "草地"]
                if key == "land"
                else ["−1 – 0", "0 – 0.2", "0.2 – 0.4", "0.4 – 0.6", "0.6 – 1"]
            )
            colors = (
                ["#548bcc", "#348565", "#e9ca71", "#b36d59", "#a1c984"]
                if key == "land"
                else ["#995431", "#dfad65", "#f4edb9", "#88bd80", "#145f47"]
            )
            style = {
                "renderer": "paletted",
                "classes": [
                    {"value": i, "label": label, "color": c}
                    for i, (label, c) in enumerate(zip(labels, colors))
                ],
            }
        np.savetxt(
            path,
            values,
            fmt="%.5f" if key in ("dem", "poi") else "%d",
            header=(
                "ncols 160\nnrows 120\nxllcorner 110\nyllcorner 30\ncellsize "
                "0.001\nNODATA_value -9999"
            ),
            comments="",
        )
        path.with_suffix(".prj").write_text(
            'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]]'
        )
    return {"path": str(path), "name": name, "style": style}


def render(worker, folder, key, year, width, layer):
    folder.mkdir()
    project = folder / "map.qgz"
    en = key == "ecology"
    job = {
        "project_path": str(project),
        "preset": "auto",
        "layers": [layer],
        "title": ("Synthetic " if en else "合成示意 · ")
        + SCENES[key]
        + str(year or ""),
        "lang": "en" if en else "zh",
        "quality_loop": {
            "mode": "fast",
            "print_width_mm": width,
            "dpi": 150,
            "paper_style": True,
        },
    }
    result = worker.execute("create_map_layout", job)
    if not result.get("ok"):
        raise RuntimeError(str(result)[:800])
    export = worker.execute(
        "export_map",
        {
            "project_path": str(project),
            "formats": ["png", "pdf"],
            "dpi": 300,
            "output_dir": str(folder),
            "filename": "print",
        },
    )
    if not export.get("ok"):
        raise RuntimeError(str(export)[:800])
    write_json(folder / "request.json", job)
    return result["layout"].get("paper_style", {})


def cases():
    for key in SCENES:
        for year in YEARS if key == "ndvi" else (None,):
            for width in WIDTHS:
                yield key, year, width, f"{key}{year or ''}_{width}"


def build(root):
    root.mkdir(parents=True)
    write_json(
        root / "version.json",
        {
            "commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip()
        },
    )
    worker = HeadlessWorkerBackend(find_qgis(), timeout=300)
    try:
        layers = {}
        for key, year, width, stem in cases():
            if (key, year) not in layers:
                layers[key, year] = source(root, key, year)
            folder = root / stem
            try:
                evidence = render(worker, folder, key, year, width, layers[key, year])
                write_json(folder / "style.json", evidence)
                print(stem, flush=True)
            except Exception as exc:  # noqa: BLE001 - preserve per-case failures
                write_json(folder / "error.json", str(exc))
                print(stem, str(exc)[:200], flush=True)
    finally:
        worker.close()


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def inspect_case(folder, width):
    job = read_json(folder / "request.json")
    spec = job["layers"][0]
    with ZipFile(folder / "map.qgz") as archive:
        xml = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    layers = xml.findall("./projectlayers/maplayer")
    names = [layer.findtext("layername") for layer in layers]
    visible = [
        layer.get("name")
        for layer in xml.findall("./layer-tree-group//layer-tree-layer")
        if layer.get("checked") == "Qt::Checked"
    ]
    style = spec["style"]
    target = style["classes"]
    layer = layers[0]
    if isinstance(target, list):
        actual = [
            {
                "value": float(e.get("value")),
                "label": e.get("label"),
                "color": e.get("color"),
            }
            for e in layer.findall(".//paletteEntry")
        ]
        match = actual == target
    elif style["renderer"] == "graduated":
        actual = [e.attrib for e in layer.findall(".//ranges/range")]
        match = len(actual) == target
    else:
        actual = [e.attrib for e in layer.findall(".//colorrampshader/item")]
        match = len(actual) == target + 1
    pdf = folder / "print.pdf"
    proof = inspect_pdf(pdf)
    pages = PdfReader(pdf).pages
    box = pages[0].mediabox
    mm = [round(float(v) * 25.4 / 72, 3) for v in (box.width, box.height)]
    with Image.open(folder / "print.png") as im:
        pixels = im.size
        im.thumbnail((360, 360), Image.Resampling.LANCZOS)
        im.save(folder / "thumb.png")
    paper = read_json(folder / "style.json")
    checks = {
        "size": len(pages) == 1
        and abs(mm[0] - width) < 0.25
        and abs(pixels[0] - width * 300 / 25.4) < 2
        and abs(pixels[1] * 25.4 / 300 - mm[1]) < 0.3,
        "fonts": bool(proof.get("fonts")) and not proof["missing_fonts"],
        "strokes": bool(proof.get("visible_strokes"))
        and proof["zero_width_strokes"] == proof["thin_strokes"] == 0,
        "layers": names == visible == [spec["name"]],
        "classes": match,
    }
    missing_sites = []
    if style.get("labels", {}).get("field") == "site":
        text = pages[0].extract_text()
        expected_sites = {f"S{i:02}" for i in range(1, 25)}
        missing_sites = sorted(expected_sites - set(re.findall(r"S[0-9]{2}", text)))
        checks["site_labels"] = not missing_sites
        if job["lang"] == "en":
            checks["english_legend"] = "Legend" in text
    return {
        "missing_sites": missing_sites,
        "checks": checks,
        "pdf_mm": mm,
        "pixels": pixels,
        "layers": names,
        "visible": visible,
        "classes": actual,
        "expected": spec,
        "prepress": proof,
        "paper": paper,
    }


def report(root):
    rows = []
    html = [
        '<!doctype html><meta charset="utf-8"><title>P7.2 synthetic</title><style>'
        'body{font:16px sans-serif;background:#eef2f4}main{display:grid;'
        'grid-template-columns:repeat(3,1fr);gap:12px}article{background:white;'
        'padding:12px}img{max-width:100%;display:block;margin:auto}b{color:#a34821}</'
        'style><h1>合成示意 · P7.2</h1>全部需人工核对标注、图例和比例尺重叠。点击缩略'
        '图查看原图。<main>'
    ]
    for key, year, width, stem in cases():
        folder = root / stem
        row = {
            "scene": key,
            "year": year,
            "width_mm": width,
            "id": stem,
            "manual_overlap_review": True,
        }
        try:
            if (folder / "error.json").exists():
                raise RuntimeError(read_json(folder / "error.json"))
            row.update(inspect_case(folder, width))
            issues = [k for k, v in row["checks"].items() if not v]
            html.append(
                f'<article>{SCENES[key]} {year or ""} · {width} mm <a href="{stem}/'
                f'print.pdf">PDF</a> <b>{" ".join(issues)}</b><a href="{stem}/'
                f'print.png"><img src="{stem}/thumb.png" alt="{stem}"></a></article>'
            )
        except Exception as exc:  # noqa: BLE001 - preserve per-case failures
            row["error"] = str(exc)
            issues = ["error"]
            html.append(f"<article>{stem} ERROR</article>")
        rows.append(row)
        if issues:
            print(stem, issues, row.get("error", "")[:120])
    write_json(
        root / "report.json", dict(**read_json(root / "version.json"), cases=rows)
    )
    (root / "index.html").write_text("\n".join(html) + "</main>", encoding="utf8")
    return all("checks" in row and all(row["checks"].values()) for row in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    root = (ROOT / args.name).resolve()
    if root.parent != ROOT.resolve():
        parser.error("Use a single run directory name")
    if not args.report_only:
        build(root)
    raise SystemExit(0 if report(root) else 1)
