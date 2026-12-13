"""Regression cases for publication planning, memory, proofs and invalidation."""

import json
import sqlite3

import pytest
from PIL import Image, ImageDraw

from gismap_mcp import gallery, preferences, reference_style
from gismap_mcp.qgis_worker import workflow_cache, quality_loop
from gismap_mcp.prepress import proof_colors, inspect_pdf
from gismap_mcp.server import create_server


def test_vote_migration_and_preference_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path))
    legacy = tmp_path / "paper_cases.sqlite3"
    with sqlite3.connect(legacy) as connection:
        connection.execute(
            "CREATE TABLE cases(sample,topic,case_id,layout,vote,updated)"
        )
        connection.execute("INSERT INTO cases VALUES('abc','coast','m1','{}',1,'2026')")
    connection.close()
    assert gallery.recall("coast")[0]["reference_id"] == "m1"
    assert preferences.show() == {}
    run = create_server()._tool_manager.get_tool("run_qgis_algorithm").fn

    def action(**kwargs):
        return run("gismap:preferences", {"scope": "terrain", **kwargs})

    assert not action(action="set", values={"title_pt": 90})["ok"]
    assert (
        action(action="set", values={"title_pt": 12})["preferences"]["effective"][
            "title_pt"
        ]
        == 12
    )
    assert action(action="undo")["preferences"]["effective"] == {}
    assert len(gallery.recall("coast")) == 1


def test_structured_retrieval_over_subject_and_measured_ramp(tmp_path):
    image = Image.new("RGB", (200, 200), "white")
    draw = ImageDraw.Draw(image)
    for y in range(180):
        draw.line((182, y, 187, y), fill=(12, 220 - y, 120))
    image.save(tmp_path / "img.png")
    entries = [
        dict(category="gis", file="img.png", id="a", title="Rice"),
        dict(
            category="gis",
            file="img.png",
            id="b",
            title="Wetlands",
            structure=dict(charts=["bars"], panels=["series"], grid=[2, 2]),
        ),
    ]
    (tmp_path / "catalog.json").write_text(json.dumps(entries))
    design, _, _ = gallery.select(
        dict(request="Rice series bar chart", gallery=tmp_path, memory=False)
    )
    assert design["reference_id"] == "b" and design["structure"]["grid"] == [2, 2]
    assert design["ramp_source"] == "colorbar" and design["ramp"][-1] == "#0cdc78"


def test_scale_semantics_keep_explicit_colors():
    layer = dict(role="classes", style=dict(classes=[dict(value=i) for i in range(3)]))
    layer["style"]["classes"][0]["color"] = "#00756a"
    nominal = reference_style.transfer(layer, {"hue": 30})
    layer["style"]["measurement"] = "ordinal"
    ordinal = reference_style.transfer(layer, {"hue": 30})
    assert nominal["style"]["classes"] != ordinal["style"]["classes"]
    for changed in (nominal, ordinal):
        colors = [row["color"] for row in changed["style"]["classes"]]
        assert colors[0] == "#00756a" and len(set(colors)) == 3


def test_cache_sidecar_lru_and_metadata(tmp_path):
    raster = tmp_path / "test.tif"
    raster.write_bytes(b"test")
    def key():
        return workflow_cache.workflow_fingerprint(dict(path=str(raster)))
    before = key()
    (tmp_path / "test.tif.msk").write_bytes(b"mask")
    assert key() != before
    cached = tmp_path / "cache"
    workflow_cache.save_cached_workflow(before, {}, [raster], cache_dir=cached)
    meta = cached / (before + ".json")
    doc = json.loads(meta.read_text())
    doc["_cached_outputs"][0]["target_mtime_ns"] = -1
    meta.write_text(json.dumps(doc))
    assert workflow_cache.try_load_cached_workflow(before, cache_dir=cached)[
        "cache_hit"
    ]
    assert (
        json.loads(meta.read_text())["_cached_outputs"][0]["target_mtime_ns"]
        == raster.stat().st_mtime_ns
    )
    (cached / "other.json").write_text("{}")
    workflow_cache.prune(cached, 0)
    assert not meta.exists() and raster.exists() and (cached / "other.json").exists()


def test_color_proofs_and_pdf_evidence(tmp_path):
    img = tmp_path / "proof.png"
    Image.new("RGB", (50, 50), "red").save(img)
    report = proof_colors(
        img, {"land": [[1, "forest", "#265121"], [2, "grass", "#265122"]]}
    )
    assert set(report) == {"grayscale", "tritanopia", "protanopia", "deuteranopia"}
    assert all(
        x["collisions"] and (tmp_path / x["image"]).is_file() for x in report.values()
    )
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=120)
    stream = DecodedStreamObject()
    stream.set_data(b"q 0.5 0 0 0.5 0 0 cm 2 w 0 0 m 20 30 l S Q")
    page[NameObject("/Contents")] = stream
    writer.write(tmp_path / "proof.pdf")
    evidence = inspect_pdf(tmp_path / "proof.pdf")
    assert evidence["minimum_stroke_mm"] == pytest.approx(0.3528)
    assert evidence["vector_paths"] == 1


def test_review_palette_cannot_replace_classes():
    with pytest.raises(RuntimeError, match="pseudocolor"):
        quality_loop.plan(
            dict(
                layers=[dict(path="c", style=dict(renderer="paletted"))],
                quality_loop=dict(design=dict(palette="journal_relief")),
            )
        )
