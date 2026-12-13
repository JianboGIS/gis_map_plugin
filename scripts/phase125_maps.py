"""Local Windows cartography acceptance, using the public MCP tools."""

import argparse
import hashlib
import json
import shutil
import uuid
from pathlib import Path

SCENARIOS = ("ecological", "integrated", "urban")
FILES = [f"results/lsi_{s}_200m.tif" for s in SCENARIOS] + [
    f"processed/vectors/{s}_proj.gpkg"
    for s in ("czt_cities", "czt_districts", "osm_roads_major")
]


def hashes(source):
    return {f: hashlib.sha256((source / f).read_bytes()).hexdigest() for f in FILES}


def jobs(root):
    def layer(i, name, **style):
        return {"path": str(root / Path(FILES[i]).name), "name": name, "style": style}

    scores = [
        layer(
            i,
            "休闲适宜性",
            renderer="pseudocolor",
            palette="crameri_batlow",
            min_value=0,
            max_value=100,
        )
        for i in range(3)
    ]
    city = layer(
        3,
        "市界",
        renderer="single",
        color="#00000000",
        stroke_color="#283746",
        stroke_width=0.32,
    )
    district = layer(
        4,
        "区县界",
        renderer="single",
        color="#00000000",
        stroke_color="#506175",
        stroke_width=0.14,
        labels={"field": "name", "font_size": 6.5, "halo_size": 0.45},
    )
    roads = layer(5, "主要道路", renderer="single", color="#984730", width=0.06)
    for name, layers, panels, labels in [
        (
            "series",
            [*scores, city],
            [[3, 0], [3, 1], [3, 2]],
            ["(a) 生态保育", "(b) 综合", "(c) 都市导向"],
        ),
        ("dense", [scores[1], roads, district, city], [[3, 2, 1, 0]], ["综合情景"]),
    ]:
        yield (
            name,
            {
                "layers": layers,
                "panel_layers": panels,
                "panel_labels": labels,
                "lang": "zh",
                "title": "长株潭城市群休闲空间适宜性",
                "project_path": str(root / f"{name}.qgz"),
                "quality_loop": {"mode": "fast", "dpi": 300, "print_width_mm": 190},
            },
        )


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def run(source, out):
    from phase12_examples import call, create_source_server

    root = out.resolve() / uuid.uuid4().hex[:10]
    root.mkdir(parents=True)
    print(root, flush=True)
    before = hashes(source)
    save(root / "before.json", before)
    try:
        for f in FILES:
            shutil.copyfile(source / f, root / Path(f).name)
        server = create_source_server()
        for name, job in jobs(root):
            save(root / f"{name}.job.json", job)
            for tool, args in [
                ("create_map_layout", job),
                (
                    "export_map",
                    {
                        "project_path": job["project_path"],
                        "formats": ["png", "pdf"],
                        "dpi": 300,
                        "output_dir": str(root / "reopen"),
                        "filename": name,
                        "include_items": True,
                    },
                ),
            ]:
                result = call(server, tool, args)
                save(root / f"{name}.{tool}.json", result)
                if not result["ok"]:
                    raise RuntimeError(result["error"])
        audit(root)
    finally:
        after = hashes(source)
        save(root / "after.json", after)
        if after != before:
            raise RuntimeError("source changed")


def audit(root):
    import subprocess

    from PIL import Image
    from pypdf import PdfReader

    for name, job in jobs(root):

        def read(suffix, name=name):
            return json.loads(
                (root / f"{name}.{suffix}.json").read_text(encoding="utf8")
            )

        data = read("create_map_layout")
        maps = data["layout"]["maps"]
        if name == "dense":
            legend = data["layout"]["legend"]
            assert legend["placement"] == "inside" and legend["anchor"] == "bottom-left"
            assert legend["y_mm"] + legend["height_mm"] < maps[0]["scale_bar"]["y_mm"]
            assert (
                maps[0]["rect_mm"]["width_mm"]
                > 0.9 * data["layout"]["page"]["width_mm"]
            )
        scales = []
        for m in maps:
            x, y, X, Y = m["extent"]
            sx = (X - x) * 1000 / m["rect_mm"]["width_mm"]
            sy = (Y - y) * 1000 / m["rect_mm"]["height_mm"]
            assert abs(sx / sy - 1) < 0.0001 and m["extent"] == maps[0]["extent"]
            assert x < 38292554 and X > 38525101 and y < 2881630 and Y > 3172366
            scales.append(sx)
        assert len(scales) == len(job["panel_layers"]) and max(scales) - min(scales) < 1
        export = read("export_map")
        im = Image.open(root / f"{name}.png").convert("RGB")
        info = {
            "scales": scales,
            "extent": maps[0]["extent"],
            "pixels": im.size,
            "review": data["review_required"],
            "compliance": data["compliance_notice"],
            "reopen": export["exports"][0]["review"]["maps"],
        }
        assert export["dpi"] == 300 and export["ok"]
        assert all(
            abs(a - b) < 2
            for a, b in zip(
                im.size, [export["expected_pixels"][k] for k in ("width", "height")]
            )
        )
        im.thumbnail((1080, 850))
        im.save(root / f"{name}.jpg", quality=93)
        for folder in (root, root / "reopen"):
            pdf = folder / f"{name}.pdf"
            reader = PdfReader(pdf)
            content = reader.pages[0].extract_text()
            pdf.with_suffix(".txt").write_text(content, encoding="utf8")
            fonts = subprocess.check_output(["pdffonts", str(pdf)], text=True)
            pdf.with_suffix(".fonts.txt").write_text(fonts, encoding="utf8")
            assert (
                len(reader.pages) == 1
                and "YaHei" in fonts
                and "长株潭" in "".join(content.split())
            )
        save(root / f"{name}.audit.json", info)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    run(a.source, a.out)
