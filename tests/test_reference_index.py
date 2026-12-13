"""Offline structure retrieval without subject labels or network weights."""

import json

from PIL import Image, ImageDraw
import pytest

from gismap_mcp import gallery, publication, visual_index
from gismap_mcp.reference_index import descriptors
from gismap_mcp.reference_style import learn, transfer


def draw(path, rows, cols, color, offset=0):
    image = Image.new("RGB", (360, 240), "white")
    pen = ImageDraw.Draw(image)
    for y in range(rows):
        for x in range(cols):
            left, top = 12 + 336 * x // cols, 12 + 216 * y // rows
            right, bottom = 12 + 336 * (x + 1) // cols, 12 + 216 * (y + 1) // rows
            pen.rectangle((left, top, right, bottom), outline="black", width=2)
            pen.ellipse(
                (left + 11 + offset, top + 12, right - 20, bottom - 12), fill=color
            )
    image.save(path)


def test_held_out_example_finds_geometry_without_embedding(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise ImportError()

    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "prefs"))
    monkeypatch.setattr(visual_index, "compare", unavailable)
    draw(tmp_path / "example.png", 2, 3, "green", 5)
    draw(tmp_path / "a.png", 1, 2, "green")
    draw(tmp_path / "b.png", 2, 3, "blue")
    catalog = [
        dict(category="gis", file=k + ".png", id=k, title="untitled") for k in "ab"
    ]
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    brief = dict(
        gallery=tmp_path,
        request="Compare scenarios",
        example=tmp_path / "example.png",
        memory=False,
    )
    design, _, _ = gallery.select(brief)
    assert design["reference_id"] == "b"
    assert design["structure"]["grid"] == [2, 3]
    assert design["visual_search"]["state"] == "structure"
    assert not (tmp_path / "prefs").exists()
    assert learn([str(tmp_path / "example.png")])["structure"]["grid"] == [2, 3]
    catalog[1]["structure"] = dict(grid=[3, 2], placement="bottom")
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    design, _, _ = gallery.select(brief)
    assert design["structure"]["grid_source"] == "declared"
    assert design["structure"]["grid"] == [3, 2]


def test_invalidate_on_layout_change(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    p = tmp_path / "a.png"
    draw(p, 1, 2, "orange")
    assert descriptors([p, p])[1] == 1
    draw(p, 2, 1, "orange")
    layouts, hits = descriptors([p])
    assert hits == 0 and layouts[0]["grid"] == [2, 1]


def test_semantic_transfer_is_limited_to_supported_data():
    design = dict(
        structure=dict(
            charts=["bars", "scatter"], placement="bottom", palette=["nominal"]
        ),
        ramp=["#030303", "#fefefe"],
    )
    original = {"role": "scenario", "style": {"renderer": "pseudocolor"}}
    assert transfer(original, design) == original
    cfg = publication.compose({"board": {}}, design, [], {})
    assert cfg["modules"] == ["bars", "summary"] and cfg["placement"] == "bottom"
    explicit = {"board": dict(modules=["summary", "bars"], placement="right")}
    assert publication.compose(explicit, design, [], {}) == explicit["board"]


def test_invalid_metadata_is_reported(tmp_path):
    draw(tmp_path / "x.png", 1, 1, "blue")
    row = dict(
        category="gis",
        id="x",
        file="x.png",
        title="Series",
        structure=dict(grid=[1, False]),
    )
    (tmp_path / "catalog.json").write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="grid"):
        gallery.search(tmp_path, "series")


def test_continuous_ramp_proof_is_separate_from_class_collisions(tmp_path):
    from gismap_mcp.prepress import proof_colors

    path = tmp_path / "proof.png"
    draw(path, 1, 1, "blue")
    ramp = [[0, "#000000"], [1, "#ffffff"]]
    proof = proof_colors(path, {}, {"index": ramp})["grayscale"]
    assert proof["gradients"]["index"]["lightness_range"] == pytest.approx(100)
    assert proof["gradients"]["index"]["values"] == [0, 1]
    assert proof["collision_count"] == 0
