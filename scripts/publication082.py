"""Generate and check the two A06 print samples using the A01 fixture."""

import json
import os
from pathlib import Path
import sys
from collections import Counter
import xml.etree.ElementTree as ET
from PIL import Image
from pypdf import PdfReader
from gismap_mcp.server import create_server


def rgb_at(im, x, y):
    return bytes(im.getpixel((round(x * 600 / 25.4), round(y * 600 / 25.4)))[:3]).hex()


def map_color(im, panel, col, row):
    rect = panel["rect_mm"]
    x0, y0, x1, y1 = panel["extent"]
    x = rect["x_mm"] + (500500 + 1000 * col - x0) * rect["width_mm"] / (x1 - x0)
    y = rect["y_mm"] + (y1 - 3100500 - 1000 * row) * rect["height_mm"] / (y1 - y0)
    return rgb_at(im, x, y)


def check_exports(exp, layout, folder):
    legend = layout["legend"]
    matrix = legend["matrix"]
    width, height = [layout["page"][key + "_mm"] for key in ("width", "height")]
    assert exp["layout_ok"] and exp["raster_checks_ok"] and not exp["layout_problems"]
    assert not exp.get("warnings") and not exp["review_required"]
    review = exp["layout_review"]
    assert not any(review[k] for k in ("collisions", "overflow", "missing_labels"))
    assert {e["format"] for e in exp["exports"]} == {"png", "tiff", "pdf", "svg"}
    palette = {c[1:].lower() for row in matrix["colors"] for c in row}
    assert len(palette) == 9
    for item in exp["exports"]:
        path = Path(item["path"])
        if item["format"] in ("png", "tiff"):
            with Image.open(path) as im:
                assert abs(im.width - round(width * 600 / 25.4)) <= 1, im.size
                for row, colors in enumerate(matrix["colors"]):
                    step = legend["height_mm"] / 3
                    for col, color in enumerate(colors):
                        x = legend["x_mm"] + (col + 0.5) * step
                        y = legend["y_mm"] + (2.5 - row) * step
                        expected = color[1:].lower()
                        assert rgb_at(im, x, y) == expected, (col, row, color)
                        # The first two bins contain the exact break values 1 and 2.
                        assert map_color(im, layout["maps"][0], col, row) == expected
                if item["format"] == "png":
                    im.thumbnail((800, 900))
                    im.save(folder / f"preview{int(width)}.png")
        elif item["format"] == "pdf":
            page = PdfReader(path).pages[0]
            assert abs(float(page.mediabox.width) * 25.4 / 72 - width) <= 0.1
            assert abs(float(page.mediabox.height) * 25.4 / 72 - height) <= 0.1
            stream = page.get_contents()
            assert stream.get_data().count(b" m") >= 18
            fills = Counter(
                bytes(round(float(v) * 255) for v in args).hex()
                for args, op in stream.operations
                if op in (b"scn", b"rg") and len(args) == 3
            )
            assert all(fills[c] >= 2 for c in palette)
        elif item["format"] == "svg":
            svg = ET.parse(path).getroot()
            for key, mm in (("width", width), ("height", height)):
                dim = svg.attrib[key]
                assert dim.endswith("mm") and abs(float(dim[:-2]) - mm) <= 0.1
            _, _, w, h = map(float, svg.attrib["viewBox"].split())
            assert abs(w / h - width / height) < 0.001
            fills = Counter(
                g.get("fill", "").lower()
                for g in svg.iter()
                if g.find("{*}path") is not None
            )
            assert all(fills["#" + c] >= 2 for c in palette), fills


def check_missing(tools, folder, style, original):
    """Reapply the 89 mm QPT to a fresh layer with one NULL on each axis."""
    src = folder / "missing.geojson"
    features = []
    for row in range(3):
        for col in range(3):
            x, y = 500000 + col * 1000, 3100000 + row * 1000
            ring = [(x, y), (x + 1000, y), (x + 1000, y + 1000), (x, y + 1000), (x, y)]
            features.append(
                dict(
                    type="Feature",
                    geometry=dict(type="Polygon", coordinates=[ring]),
                    properties=dict(
                        income=None if (col, row) == (1, 1) else col + 1,
                        risk=None if (col, row) == (0, 1) else row + 1,
                    ),
                )
            )
    src.write_text(
        json.dumps(
            dict(
                type="FeatureCollection",
                features=features,
                crs=dict(type="name", properties=dict(name="EPSG:32650")),
            )
        ),
        encoding="utf8",
    )
    clone = tools["create_map_layout"](
        layers=[dict(path=str(src), style=style)],
        project_path=str(folder / "missing.qgz"),
        template_path=original["qpt_path"],
        layout_name="missing",
    )
    assert clone["ok"], clone.get("error")
    exp = tools["export_map"](
        project_path=clone["project_path"],
        formats=["png"],
        dpi=600,
        output_dir=str(folder / "missing"),
    )
    assert exp["ok"], exp.get("error")
    layout = original["layout"]
    with Image.open(exp["exports"][0]["path"]) as im:
        for row, colors in enumerate(layout["legend"]["matrix"]["colors"]):
            for col, color in enumerate(colors):
                rgb = map_color(im, layout["maps"][0], col, row)
                if (col, row) in {(1, 1), (0, 1)}:
                    assert rgb == "ffffff", (col, row, rgb)
                else:
                    assert rgb == color[1:].lower(), (col, row, rgb)


def main():
    data, folder = [Path(x).resolve() for x in sys.argv[1:]]
    folder.mkdir(parents=True)
    os.environ["GISMAP_PRESETS_DIR"] = str(folder)
    path = (
        Path(__file__).resolve().parents[1]
        / "src/gismap_mcp/templates/layout_presets.json"
    )
    custom = json.loads(path.read_bytes())["presets"]["nature_single"]
    custom["page"].update(width_mm=180, height_mm=188)
    (folder / "layout_presets.json").write_text(
        json.dumps(dict(presets=dict(wide=custom)))
    )
    tools = {t.name: t.fn for t in create_server()._tool_manager.list_tools()}
    for width, preset in [(89, "nature_single"), (180, "wide")]:
        style = dict(
            renderer="bivariate",
            fields=["income", "risk"],
            x_cuts=[1, 2],
            y_cuts=[1, 2],
            matrix_legend=dict(
                x_label="人均可支配收入", x_unit="万元", y_label="风险指数", y_unit="分"
            ),
        )
        target = folder / f"grid{width}.qgz"
        result = tools["create_map_layout"](
            layers=[dict(path=str(data / "grid.gpkg"), style=style)],
            project_path=str(target),
            preset=preset,
            title="收入与风险的空间分布",
            lang="zh",
        )
        assert result["ok"], result.get("error")
        legend = result["layout"]["legend"]
        assert legend["matrix"]["x_cuts"] == [1, 2], legend
        assert Path(result["qpt_path"]).is_file()
        print(width, legend, flush=True)
        exp = tools["export_map"](
            project_path=str(target),
            formats=["png", "tiff", "pdf", "svg"],
            dpi=600,
            output_dir=str(folder / f"out{width}"),
        )
        assert exp["ok"], exp.get("error")
        (folder / f"report{width}.json").write_text(
            json.dumps([result, exp], ensure_ascii=False, indent=2), encoding="utf8"
        )
        assert result["layout"]["all_items_within_page"] and target.is_file()
        assert legend["matrix"]["y_cuts"] == [1, 2]
        labels = "".join(legend["labels"])
        for label in [*style["matrix_legend"].values(), "→", "↑", "缺失值"]:
            assert label in labels
        check_exports(exp, result["layout"], folder)
        if width == 89:
            check_missing(tools, folder, style, result)


if __name__ == "__main__":
    main()
