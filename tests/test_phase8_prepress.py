from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from gismap_mcp.prepress import inspect_pdf, proof_colors
from gismap_mcp.publication import preflight, target


def make_pdf(path):
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=100)
    page.rotate(90)
    page[NameObject("/UserUnit")] = NumberObject(2)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/ExtGState"): DictionaryObject(
                {
                    NameObject("/narrow"): DictionaryObject(
                        {
                            NameObject("/LW"): NumberObject(0),
                        }
                    ),
                    NameObject("/invisible"): DictionaryObject(
                        {
                            NameObject("/ca"): NumberObject(0),
                            NameObject("/CA"): NumberObject(0),
                        }
                    ),
                }
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"q /invisible gs 1 2 10 20 re B Q 1 1 m S "
        b"q /narrow gs 1 1 m 30 30 l S Q 2 w 10 12 m 50 52 l S"
    )
    page[NameObject("/Contents")] = stream
    writer.write(path)


def test_detect_actual_pdf_size_and_invisible_paths(tmp_path):
    make_pdf(tmp_path / "map.pdf")
    evidence = inspect_pdf(tmp_path / "map.pdf")
    assert evidence["pages"] == [{"width_mm": 70.556, "height_mm": 141.111}]
    assert evidence["vector_paths"] == 2
    assert evidence["invisible_strokes"] == 2
    assert evidence["zero_width_strokes"] == 1
    assert evidence["text_runs"] == 0
    entry = {
        "project": "map.qgz",
        "png": "map.png",
        "pdf": "map.pdf",
        "style": {},
        "page_mm": {"width_mm": 180, "height_mm": 120},
    }
    Image.new("RGB", (60, 60), "blue").save(tmp_path / "map.png")
    issues = preflight(tmp_path, entry, {"layout": {}}, target({}))["issues"]
    assert {"no_pdf_text", "pdf_page_size", "thin_stroke"} <= set(issues)


def test_palette_proofs_use_white_backing_and_measure_grayscale_risk(tmp_path):
    path = tmp_path / "transparent.png"
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(path)
    palettes = {
        "test": [
            [0, "red", "#ff0000"],
            [1, "green", "#009400"],
            [2, "black", "#000000"],
        ]
    }
    proofs = proof_colors(path, palettes)
    gray = proofs["grayscale"]
    assert gray["nearest_pairs"]["test"]["values"] == [0, 1]
    assert gray["nearest_pairs"]["test"]["delta_e76"] < 1
    assert gray["collision_count"] == 1
    for result in proofs.values():
        with Image.open(tmp_path / result["image"]) as proof:
            assert proof.getpixel((0, 0)) == (255, 255, 255)


def test_palette_collision_summary_does_not_truncate_count(tmp_path):
    path = tmp_path / "empty.png"
    Image.new("RGB", (10, 10)).save(path)
    proofs = proof_colors(
        path, {"classes": [[i, str(i), "#000000"] for i in range(10)]}
    )
    assert all(
        item["collision_count"] == 45 and len(item["collisions"]) == 20
        for item in proofs.values()
    )
    assert (
        proof_colors(path, {})["grayscale"]["palette_status"]
        == "no_comparable_swatches"
    )
