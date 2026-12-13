"""Offline Phase 7.5 QGIS acceptance run."""

import argparse
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import ImageFileDirectory_v2
from pypdf import PdfReader

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_env import find_qgis
from gismap_mcp.server import create_server

COLORS = ["#326397", "#efca78", "#27846b"]
EXT = [470000, 2970000, 542000, 3042000]
GROUPS = {"A": [1, 2, 3, 4, 5], "B": [2, 4, 6, 8, 10]}


def fixtures(root):
    y, x = np.indices((120, 120))
    paths = []
    for i in range(4):
        bg = i == 3
        step = 300.0 if bg else 100.0
        tags = ImageFileDirectory_v2()
        tags[277] = 1
        tags[33550] = (step, step, 0.0)
        tags[33922] = (0.0, 0.0, 0.0, 506000.0 - 60 * step, 3006000.0 + 60 * step, 0.0)
        tags[34735] = (1, 1, 0, 3, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, 32632)
        data = ((x + np.rint(12 * np.sin(y / 13)).astype(int) + 12 * i) % 120) // 40
        path = root / f"t{i}.tif"
        Image.fromarray(data.astype("uint8")).save(path, tiffinfo=tags)
        paths.append(str(path))
    return paths


def cases(paths, baseline):
    def base(width, lang="en", preset="auto", ids=(0,)):
        labels = (
            ["Lake", "Field", "Forest"] if lang == "en" else ["湖泊", "农田", "林地"]
        )
        layers = []
        for i in ids:
            colors = COLORS if i != 3 else ["#eceff2", "#dce2e5", "#cfd8de"]
            classes = [
                {"value": j, "color": c, "label": labels[j]}
                for j, c in enumerate(colors)
            ]
            layers.append(
                {
                    "path": paths[i],
                    "name": f"T{i}",
                    "legend": i != 3,
                    "style": {"renderer": "paletted", "classes": classes},
                }
            )
        return {
            "layers": layers,
            "lang": lang,
            "preset": preset,
            "title": "Land cover" if lang == "en" else "土地覆盖",
            "quality_loop": {
                "mode": "fast",
                "print_width_mm": width,
                "dpi": 100,
                "paper_style": True,
            },
        }

    plots = {
        "histogram": {"edges": [0, 1, 2, 3], "counts": [4800] * 3},
        "box": {"groups": GROUPS},
        "scatter": {"x": [1, 2, 3, 4], "y": [4, 4, 6, 10]},
        "time": {
            "x": [2000, 2010, 2020],
            "y": [2, 4, 3],
            "low": [1, 3, 2],
            "high": [3, 5, 4],
            "interval": "SD",
        },
        "error": {
            "x": [1, 2, 3],
            "y": [2, 4, 3],
            "low": [1, 3, 2],
            "high": [3, 5, 4],
            "interval": "95% CI",
        },
    }
    for name, width, keys in [
        ("distribution", 89, ["histogram", "box"]),
        ("trend", 180, ["scatter", "time", "error"]),
    ] + ([] if baseline else [("new", 180, ["scatter", "violin", "histogram"])]):
        zh = width == 89
        job = base(width, "zh" if zh else "en")
        specs = {
            k: dict(
                plots.get(k, plots["box"]),
                title=("频数" if k == "histogram" else "分组") if zh else k.title(),
                xlabel="类别" if zh else "Sample",
                ylabel="数值" if zh else "Value",
            )
            for k in keys
        }
        if name == "new":
            specs["scatter"]["regression"] = "linear"
            specs["histogram"]["colors"] = COLORS
        job["map_statistics"] = {
            "layer": 0,
            "values": [2],
            "label": "林地" if zh else "Forest",
            "charts": ["board"],
            "board": {
                "placement": "bottom" if zh else "right",
                "modules": keys,
                "plots": specs,
            },
        }
        yield name, job
    for mode in ["explicit"] + ([] if baseline else ["auto", "override"]):
        job = base(120, ids=(3, 0))
        job.update(panel_layers=[[1]], locator={"layers": [0], "size_mm": 22})
        if mode != "explicit":
            job["locator"]["auto"] = True
        if mode != "auto":
            job["locator"]["extent"] = EXT
        yield mode, job
    for name in ["series", "conflict"]:
        job = base(180, "en", "journal_series_3", (0, 1, 2))
        job["panel_layers"] = [[0], [1], [2]]
        if name == "conflict":
            job["layers"][2]["style"]["classes"][1]["color"] = "#ff0000"
        yield name, job
    boxes = [
        [x, y, x + 2000, y + 2000]
        for y in (3002000, 3008000)
        for x in (501000, 505000, 509000)
    ]
    for n in range(1, 7):
        yield (
            f"detail{n}",
            dict(
                base(200 if baseline and n > 3 else 180, "zh", "journal_detail_pair"),
                panel_extents=[None, *boxes[:n]],
            ),
        )


def crosses_frame(start, end, rect):
    """Clip a segment to the open frame interior, ignoring tangencies."""
    lo, hi = 0.0, 1.0
    for a, b, axis, size in zip(
        start, end, ("x_mm", "y_mm"), ("width_mm", "height_mm")
    ):
        low, high = rect[axis], rect[axis] + rect[size]
        if a == b:
            if not low < a < high:
                return False
            continue
        t0, t1 = sorted(((low - a) / (b - a), (high - a) / (b - a)))
        lo, hi = max(lo, t0), min(hi, t1)
    return lo < hi


def check(row, root, *, baseline=False):
    import xml.etree.ElementTree as ET
    from zipfile import ZipFile

    name, job, res = row["name"], row["job"], row["result"]

    def require(ok, message):
        if not ok:
            row["errors"].append(message)

    if name == "conflict":
        error = res.get("error", {})
        require(
            not res["ok"]
            and error.get("code") == "INVALID_PARAMETER"
            and any(
                k in str(error).lower() for k in ("color", "legend", "class", "break")
            ),
            "expected classification conflict",
        )
        return
    if not res["ok"]:
        raise ValueError(res["error"])
    layout = res["layout"]
    maps = layout["maps"]
    with ZipFile(res["project_path"]) as archive:
        xml = ET.fromstring(
            archive.read(next(p for p in archive.namelist() if p.endswith(".qgs")))
        )
        require(
            len(xml.findall(".//projectlayers/maplayer")) == len(job["layers"]),
            "project layers",
        )
    template = ET.parse(root / f"{name}.qpt")
    require(
        len(template.findall(".//LayoutItem[@type='65639']")) >= len(maps),
        "editable maps",
    )
    pdf = row["pdf"]
    require(
        abs(row["width"] - job["quality_loop"]["print_width_mm"]) < 0.2, "page width"
    )
    require(pdf["fonts"] and not pdf["missing_fonts"], "embedding")
    require(not pdf["thin_strokes"] and not pdf["zero_width_strokes"], "strokes")
    require(layout["all_items_within_page"], "overflow")
    boxes = job.get("panel_extents", [None])
    ids = job.get("panel_layers", [[0]] * len(boxes))
    require(len(maps) == len(ids), "panel count")
    if len(ids) > 1:
        require(len(layout["panel_labels"]) == len(ids), "labels")
    for m, indices in zip(maps, ids):
        require(
            m["layer_names"] == [job["layers"][i]["name"] for i in indices],
            "panel layers",
        )
    if name == "series":
        require(all(m["extent"] == maps[0]["extent"] for m in maps), "shared extent")
        require(
            layout["legend"]["visible"] and layout["legend"]["layers"] == ["T0"],
            "shared legend",
        )
    if name.startswith("detail"):
        require(
            len({m["grid"]["overview_color"] for m in maps[1:]}) == len(boxes) - 1,
            "links",
        )
        for m, b in zip(maps[1:], boxes[1:]):
            if not baseline:
                leader = m.get("leader", {})
                if leader.get("visible"):
                    points = leader["points_mm"]
                    require(len(points) >= 2, "empty leader")
                    for other in maps[1:]:
                        if other is not m:
                            require(not any(
                                crosses_frame(a, z, other["rect_mm"])
                                for a, z in zip(points, points[1:])
                            ), f'{m["name"]} crosses {other["name"]}')
                else:
                    require(
                        leader.get("reason") == "no_clear_path", "unexplained omission"
                    )
            a = np.array(m["extent"])
            require(
                np.allclose(a[:2] + a[2:], np.add(b[:2], b[2:]), rtol=0, atol=0.01)
                and abs(min(a[2:] - a[:2]) - 2000) < 0.01,
                "detail extent",
            )
    if "locator" in job:
        loc = maps[0]["locator"]
        require(
            loc["visible"] and loc["layers"] == [0] and loc["size_mm"] == 22, "locator"
        )
        a = loc["extent"]
        require(
            a[0] < 500000 and a[1] < 3000000 and a[2] > 512000 and a[3] > 3012000,
            "context",
        )
        if name != "auto":
            require(a[0] <= EXT[0] and a[2] >= EXT[2], "explicit extent")
        for key in ("north_arrow", "scale_bar"):
            item = maps[0][key]
            if item["visible"]:
                require(
                    any(
                        loc[k] + 22 <= item[k]
                        or item[k] + item.get(dim, item.get("size_mm")) <= loc[k]
                        for k, dim in [("x_mm", "width_mm"), ("y_mm", "height_mm")]
                    ),
                    "locator overlaps " + key,
                )
    if "map_statistics" in job:
        stats = layout["map_statistics"]
        require(
            stats["area_crs"] == "EPSG:32632"
            and stats["valid_cells"] == 14400
            and np.allclose(
                [stats["area_km2"], stats["selected_km2"], stats["selected_percent"]],
                [144, 48, 100 / 3],
            ),
            "area",
        )
        board = job["map_statistics"]["board"]
        require([s["module"] for s in stats["sections"]] == board["modules"], "modules")
        for section in stats["sections"]:
            key = section["module"]
            p = section["plot"]
            spec = board["plots"][key]
            for k, v in spec.items():
                if k not in ("groups", "regression"):
                    require(p.get(k) == v, key + " " + k)
            if name == "new":
                with Image.open(root / "new.png") as image:
                    scale = image.width / row["width"]
                    x, y, w, h = [
                        section[k] * scale
                        for k in ("x_mm", "y_mm", "width_mm", "height_mm")
                    ]
                    crop = np.asarray(image.crop((x, y, x + w, y + h)).convert("RGB"))
                if key == "histogram":
                    centers = []
                    for color in COLORS:
                        mask = np.all(crop == list(bytes.fromhex(color[1:])), axis=2)
                        require(mask.sum() > 100, "missing bar " + color)
                        centers.append(np.nonzero(mask)[1].mean())
                    require(centers[0] < centers[1] < centers[2], "bin order")
                if key == "violin":
                    require(
                        np.count_nonzero(np.ptp(crop, axis=2) > 20) > 500,
                        "empty violin",
                    )
                if key == "scatter":
                    # A fitted line crosses many columns of the plot interior.
                    interior = crop[
                        int(h * 0.3) : int(h * 0.72), int(w * 0.4) : int(w * 0.83)
                    ]
                    ink = interior.min(axis=2) < 170
                    require(ink.any(axis=0).mean() > 0.45, "missing regression line")
            if key == "box":
                require(p["boxes"] == GROUPS, "quartiles")
            if "regression" in spec:
                fit = p.get("regression")
                if not isinstance(fit, dict):
                    fit = p
                require(
                    np.allclose(
                        [fit[k] for k in ("slope", "intercept", "r_squared")],
                        [2, 1, 5 / 6],
                    ),
                    "linear fit",
                )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true")
    baseline = parser.parse_args().baseline
    root = (
        Path.cwd()
        / "output_demo"
        / "p75"
        / (
            ("baseline" if baseline else "full")
            + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        )
    )
    root.mkdir(parents=True)
    print(root, flush=True)
    tempfile.tempdir = os.environ["TMP"] = os.environ["TEMP"] = str(root)
    worker = HeadlessWorkerBackend(find_qgis(), timeout=300)
    rows = []
    try:
        server = create_server(backend_factory=lambda: worker)
        tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
        for name, job in cases(fixtures(root), baseline):
            row = {"name": name, "job": job, "errors": []}
            rows.append(row)
            try:
                result = tools["create_map_layout"](
                    project_path=str(root / f"{name}.qgz"), **job
                )
                row["result"] = result
                if result["ok"]:
                    export = tools["export_map"](
                        project_path=result["project_path"],
                        formats=["pdf", "png"],
                        dpi=300,
                        output_dir=str(root),
                        filename=name,
                    )
                    if not export["ok"]:
                        raise ValueError(export)
                    pdf = root / f"{name}.pdf"
                    row["pdf"] = inspect_pdf(pdf)
                    row["width"] = (
                        float(PdfReader(pdf).pages[0].mediabox.width) * 25.4 / 72
                    )
                check(row, root, baseline=baseline)
            except Exception as exc:  # noqa: BLE001 - record each independent case
                row["errors"].append(repr(exc))
            print(name, row["errors"], flush=True)
            (root / "report.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf8"
            )
    finally:
        worker.close()
    index = Image.new("RGB", (1200, 340 * ((len(rows) + 2) // 3)), "white")
    for i, row in enumerate(rows):
        x, y = i % 3 * 400, i // 3 * 340
        ImageDraw.Draw(index).text((x, y), row["name"], fill="black")
        path = root / (row["name"] + ".png")
        if path.exists():
            with Image.open(path) as im:
                im.thumbnail((398, 315))
                index.paste(im, (x, y + 20))
    index.save(root / "index.png")
    return int(any(r["errors"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
