import asyncio
from copy import deepcopy
import json
from pathlib import Path
from zipfile import ZipFile

from PIL import Image, ImageDraw
import pytest

from gismap_mcp.paper import plan, publish
from gismap_mcp.reference_style import learn, transfer


def reference(tmp_path):
    path = tmp_path/"ref.png"
    image = Image.new("RGB",(400,200),"white")
    draw = ImageDraw.Draw(image)
    for x in (20,150,280):
        draw.line((x,0,x,199),fill="black",width=2)
    for y in (10,190):
        draw.line((0,y,399,y),fill="black",width=2)
    for x in (82,213):
        draw.ellipse((x-24,72,x+24,120),fill="#009944")
        draw.ellipse((x-12,84,x+12,108),fill="white")
    image.save(path)
    return learn([str(path)])


def spec(tmp_path):
    return dict(
        project_path=str(tmp_path / "paper.qgz"),
        quality_loop=dict(
            paper=dict(
                request="研究区地形、情景比较、分区、分析与剖面",
                region="测试",
                metric="适宜性",
                values=[1],
                line=[[0, 1], [2, 3]],
            )
        ),
        layers=[
            dict(role="base", path="a.gpkg"),
            dict(role="dem", path="dem.tif"),
            dict(
                role="classes",
                path="class.tif",
                style=dict(
                    renderer="paletted",
                    classes=[
                        dict(value=0, color="#2564ab"),
                        dict(value=1),
                        dict(value=2),
                    ],
                ),
            ),
            *[
                dict(
                    role="scenario",
                    caption=c,
                    name="index",
                    path=c + ".tif",
                    style=dict(renderer="pseudocolor", min_value=0, max_value=1),
                )
                for c in "AB"
            ],
        ],
    )


def test_reference_and_paper(tmp_path):
    design = reference(tmp_path)
    assert design["composition"] and design["gap_mm"] == 2
    assert len(set(design["ramp"])) == 7
    args = spec(tmp_path)
    original = deepcopy(args)
    terrain,series,zones,stats = plan(args,design)
    assert args == original
    assert series["panel_layers"] == [[0,1],[0,2]]
    assert series["layers"][-1]["style"]["palette"] == design["ramp"]
    assert zones["map_statistics"]["charts"] == ["donut"]
    assert stats["map_statistics"]["profile"]["layer"] == 2
    assert not stats["layers"][2]["visible"]
    classes = zones["layers"][1]["style"]["classes"]
    assert classes[0]["color"]=="#2564ab" and classes[1]["color"]!=classes[2]["color"]
    assert stats["layers"][1]["style"]["classes"] == classes
    assert terrain["quality_loop"]["purpose"] == "terrain"
    explicit = dict(role="scenario",style=dict(palette="viridis"))
    assert transfer(explicit,design) == explicit


def test_rejects_inconsistent_data(tmp_path):
    args = spec(tmp_path)
    args["layers"][-1]["style"]["max_value"] = 100
    with pytest.raises(ValueError,match="max_value"):
        plan(args,None)
    args = spec(tmp_path)
    del args["quality_loop"]["paper"]["line"]
    with pytest.raises(ValueError,match="endpoints"):
        plan(args,None)
    path = tmp_path/"blank.png"
    Image.new("RGB",(200,100),"white").save(path)
    with pytest.raises(ValueError,match="Blank"):
        learn([str(path)])


def test_paper_portable_bundle(tmp_path):
    args = spec(tmp_path)
    args["quality_loop"]["paper"]["figures"] = ["terrain"]
    for layer in args["layers"][:2]:
        p = tmp_path/layer["path"]
        p.write_text("source")
        layer["path"]=str(p)

    async def call(name,item):
        assert name=="create_map_layout"
        assert "paper" not in item["quality_loop"]
        q = Path(item["project_path"])
        png = q.with_suffix(".png")
        Image.new("RGB",(70,70),"green").save(png)
        for suffix in (".pdf",".qgz",".quality.html"):
            q.with_suffix(suffix).write_bytes(b"example")
        return [], dict(
            ok=True,
            review_required=False,
            project_path=str(q),
            preset="journal_study_area",
            quality_loop=dict(
                selected="baseline",
                plan=dict(purpose="terrain", dpi=600),
                final=dict(page_mm={}, labels=1),
            ),
            export=dict(exports=[dict(format="png", path=str(png))]),
            layout={},
        )

    report,images = asyncio.run(publish(args,call))
    assert report["ok"] and not images
    with ZipFile(report["archive"]) as z:
        assert "index.html" in z.namelist() and "reproduce.py" in z.namelist()
        job = json.loads(z.read("plan.json"))["jobs"][0]
        for layer in job["layers"]:
            assert z.read(layer["path"]) == b"source"


def test_curated_series_normalizes_captions_and_orders_background(tmp_path):
    args = spec(tmp_path)
    args["layers"][-2]["caption"] = "(c) First"
    args["layers"][-1]["caption"] = "（B） Second"
    args["layers"].append(dict(role="background", path="back.tif"))
    terrain, series, zones, stats = plan(args, None)
    assert series["panel_labels"] == ["(a) First", "(b) Second"]
    assert series["panel_layers"] == [[0, 1, 3], [0, 2, 3]]
    assert all(
        j["quality_loop"]["mode"] == "curated" and j["quality_loop"]["paper_style"]
        for j in (terrain, series, zones, stats)
    )
    assert zones["layers"][-1]["legend"] is False
    assert stats["map_statistics"]["layer"] == 1


def test_scoped_paper_preferences_and_opt_out(tmp_path, monkeypatch):
    from gismap_mcp import preferences

    settings = {
        "zoning": {"north_arrow": "top-left", "title_pt": 12},
        "terrain": {"north_arrow": "top-right", "palette": "journal_relief"},
        "statistics": {"legend": "bottom-right", "scale_fraction": .2},
        "series": {"panel_pt": 8, "palette": "viridis"},
    }
    monkeypatch.setattr(
        preferences, "show", lambda scope: {scope: {"effective": settings[scope]}}
    )
    args = spec(tmp_path)
    args["lang"] = "en"
    terrain, series, zoning, analysis = plan(args, reference(tmp_path))
    assert all(j["lang"] == "en" for j in (terrain, series, zoning, analysis))
    assert terrain["quality_loop"]["visual_feedback"] == {"north_arrow": "top-right"}
    assert terrain["layers"][-1]["style"]["palette"] == "journal_relief"
    assert zoning["quality_loop"]["design"] == {"title_pt": 12}
    assert series["quality_loop"]["design"] == {"panel_pt": 8}
    assert series["layers"][-1]["style"]["palette"] == "viridis"
    assert analysis["quality_loop"]["design"] == {"scale_fraction": .2}
    assert analysis["quality_loop"]["visual_feedback"] == {"legend": "bottom-right"}
    args["quality_loop"]["paper"]["memory"] = False
    assert all("design" not in j["quality_loop"] for j in plan(args, None))


def test_replay_stops_at_selected_project():
    from gismap_mcp.paper import _record_selected_changes

    job = {"quality_loop": {}, "map_statistics": {}}
    audit = {
        "selected": "b",
        "rounds": [
            {
                "project": "a",
                "review": {"changes": {"chart_size": "normal", "title_pt": 11}},
            },
            {"project": "b", "review": {"changes": {"legend": "bottom-left"}}},
            {"project": "c", "review": {"changes": {"north_arrow": "top-right"}}},
        ],
    }
    _record_selected_changes(job, audit)
    assert job == {
        "quality_loop": {"design": {"title_pt": 11}},
        "map_statistics": {"chart_size": "normal"},
    }


def test_parallel_publish_preserves_order_and_trims_rejected_projects(tmp_path):
    from threading import Barrier

    args = spec(tmp_path)
    args["quality_loop"]["paper"]["figures"] = ["terrain", "zoning"]
    for layer in args["layers"][:3]:
        p = tmp_path / layer["path"]
        p.write_text("source")
        layer["path"] = str(p)
    barrier = Barrier(2, timeout=10)

    async def call(name, item):
        barrier.wait()
        q = Path(item["project_path"])
        png = q.with_suffix(".png")
        Image.new("RGB", (70, 70), "green").save(png)
        q.write_bytes(b"winner")
        rejected = q.parent / (q.stem + "_candidates") / "alternative.qgz"
        rejected.parent.mkdir()
        rejected.write_bytes(b"not needed")
        candidates = [
            dict(variant=dict(name="baseline"), project_path=str(q)),
            dict(variant=dict(name="alternative"), project_path=str(rejected)),
        ]
        q.with_suffix(".quality.json").write_text(
            json.dumps(dict(selected="baseline", candidates=candidates))
        )
        q.with_suffix(".quality.html").write_text(
            f'<a href="{rejected.relative_to(q.parent).as_posix()}">候选工程</a>',
            encoding="utf8",
        )
        return [], dict(
            ok=True,
            review_required=False,
            project_path=str(q),
            preset="auto",
            quality_loop=dict(
                selected="baseline",
                plan=dict(purpose="regional", dpi=600),
                final=dict(page_mm={}, labels=1),
            ),
            export=dict(exports=[dict(format="png", path=str(png))]),
            layout={},
        )

    report, _ = asyncio.run(publish(args, call, workers=2))
    assert [e["project"] for e in report["figures"]] == [
        "fig01_terrain.qgz",
        "fig02_zoning.qgz",
    ]
    with ZipFile(report["archive"]) as z:
        assert not any("alternative.qgz" in p for p in z.namelist())
        assert b"alternative.qgz" not in z.read("fig01_terrain.quality.html")
        assert b"alternative.qgz" not in z.read("fig02_zoning.quality.json")
        assert z.read("fig01_terrain.qgz") == b"winner"
