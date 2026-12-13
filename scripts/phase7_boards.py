"""Reproduce editable area and histogram panels using local CZT suitability data.

Run from the repository with PYTHONPATH=src. Pass a data folder as argv[1]
if the source TIFFs are outside the default sibling demo directory.
"""

import json
import shutil
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_env import find_qgis
from gismap_mcp.server import create_server


def main():
    root = Path.cwd()
    folder = "output_demo/czt_leisure_suitability/mcp_polished/results"
    source = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else (root / folder if (root / folder).exists() else root.parent / folder)
    )
    dest = (
        Path(sys.argv[2]).resolve()
        if len(sys.argv) > 2
        else root / "output_demo/phase7"
    )
    dest.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve().parent != dest:
        shutil.copyfile(__file__, dest / Path(__file__).name)
    raster = source / "lsi_classes_200m.tif"
    with Image.open(source / "lsi_integrated_200m.tif") as image:
        values = np.asarray(image)
        valid = np.isfinite(values) & (values != float(image.tag_v2[42113]))
    counts, edges = np.histogram(values[valid], bins=np.arange(0, 101, 5))
    assert counts.sum() == valid.sum()
    worker = HeadlessWorkerBackend(find_qgis(), timeout=300)
    try:
        server = create_server(backend_factory=lambda: worker)
        tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
        for lang, width in [("zh", 89), ("en", 180)]:
            en = lang == "en"
            labels = (
                ["Water", "Restricted", "Low", "Moderate", "High", "Very high"]
                if en
                else [
                    "永久水域",
                    "保育限建",
                    "较低适宜",
                    "中度适宜",
                    "高度适宜",
                    "极高适宜",
                ]
            )
            colors = ["#4077af", "#d4d1ca", "#f3dea8", "#9ecdb3", "#3c9e92", "#075a60"]
            classes = [
                {"value": i, "label": label, "color": colors[i]}
                for i, label in enumerate(labels)
            ]
            board = {
                "placement": "right" if en else "bottom",
                "modules": ["bars", "histogram"] if en else ["bars"],
            }
            if en:
                board.update(
                    plots={
                        "histogram": {
                            "title": "Index distribution",
                            "xlabel": "Suitability index",
                            "ylabel": "Cells",
                            "counts": counts.tolist(),
                            "edges": edges.tolist(),
                        }
                    }
                )
            stem = f"czt_{lang}_{width}"
            project = dest / (stem + ".qgz")
            result = tools["create_map_layout"](
                project_path=str(project),
                preset="auto",
                title="Leisure suitability in Changsha, Zhuzhou and Xiangtan"
                if en
                else "长株潭地区休闲适宜性",
                layers=[
                    {
                        "path": str(raster.resolve()),
                        "name": "Suitability" if en else "适宜性",
                        "style": {"renderer": "paletted", "classes": classes},
                    }
                ],
                lang=lang,
                legend_title="Class" if en else "类别",
                quality_loop={
                    "mode": "fast",
                    "print_width_mm": width,
                    "dpi": 150,
                    "paper_style": True,
                },
                map_statistics={
                    "layer": 0,
                    "values": [5],
                    "label": labels[-1],
                    "charts": ["board"],
                    "board": board,
                    "lang": lang,
                },
            )
            if not result["ok"]:
                raise RuntimeError(result)
            print(stem, result["layout"]["page"], result["layout"]["panel_labels"])
            stats = result["layout"]["map_statistics"]
            print(
                stats["area_crs"], stats["area_method"], stats.get("area_warning", "")
            )
            export = tools["export_map"](
                project_path=result["project_path"],
                formats=["png", "pdf"],
                dpi=600,
                output_dir=str(dest),
                filename=stem,
            )
            if not export["ok"]:
                raise RuntimeError(export)
            for item in export["exports"]:
                print(item.get("path"))
            evidence = inspect_pdf(dest / f"{stem}.pdf")
            (dest / f"{stem}.prepress.json").write_text(
                json.dumps(evidence, indent=2), encoding="utf-8"
            )
            if not evidence.get("fonts") or evidence["missing_fonts"]:
                raise RuntimeError(f"Check PDF font embedding: {evidence}")
            if evidence["zero_width_strokes"] or evidence["thin_strokes"]:
                raise RuntimeError(f"Check PDF strokes below 0.08 mm: {evidence}")
            if (
                en
                and sys.platform == "win32"
                and not any("Arial" in name for name in evidence["fonts"])
            ):
                raise RuntimeError(f"English PDF font substitution: {evidence}")
    finally:
        worker.close()


if __name__ == "__main__":
    main()
