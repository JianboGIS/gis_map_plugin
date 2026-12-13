"""Review feedback is limited to visual controls and a decodable selected preview."""

import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from gismap_mcp.vision import PublicationRouter, options, parse_reply, review
from gismap_mcp.qgis_worker.quality_loop import _revise_layers, plan


def test_ranked_review_respects_explicit_title_size():
    args = dict(map_statistics={"ranked": {}}, quality_loop={})
    result = dict(quality_loop=dict(plan=dict(purpose="statistics")))
    assert set(options(args, result)) == {"title_pt"}
    args["quality_loop"]["design"] = {"title_pt": 11}
    assert options(args, result) == {}


def test_context_and_thematic_layers_are_independent():
    layers = [
        dict(path="data.tif", style=dict(renderer="pseudocolor")),
        dict(
            path="base.tif",
            context_layer=True,
            style=dict(renderer="pseudocolor", palette="gray"),
        ),
        dict(path="other.tif", style=dict(renderer="paletted")),
    ]
    original = deepcopy(layers)
    args = dict(
        layers=layers,
        quality_loop=dict(design=dict(context_opacity=0.4, palette="crameri_batlow")),
    )
    plan(args)
    revised = _revise_layers(layers, args["quality_loop"]["design"])
    assert layers == original
    assert "opacity" not in revised[0]
    assert revised[0]["style"]["palette"] == "crameri_batlow"
    assert revised[1]["opacity"] == 0.4 and revised[1]["style"]["palette"] == "gray"
    assert revised[2] == layers[2]
    allowed = options(
        dict(args, quality_loop={}),
        dict(quality_loop=dict(plan=dict(purpose="regional"))),
    )
    assert allowed["context_opacity"] == [0.2, 0.4, 0.6, 0.8]
    with pytest.raises(RuntimeError, match="context_layer"):
        plan(dict(args, layers=layers[:1]))


@pytest.mark.parametrize(
    "patch",
    [
        {"title_pt": 1000},
        {"layers": []},
        {"legend_columns": True},
        {"context_opacity": 0.4},
        {"palette": "foo"},
        {},
    ],
)
def test_host_rejects_unlisted_edits_before_render(patch):
    router = PublicationRouter()
    args = dict(
        layers=["layer.tif"],
        quality_loop=dict(vision="host", patch=patch),
        project_path="a.qgz",
    )
    with pytest.raises(ValueError):
        asyncio.run(router.publish_map("create_map_layout", args))


def test_boolean_does_not_alias_integer():
    with pytest.raises(ValueError):
        parse_reply(
            json.dumps(
                dict(
                    decision="revise",
                    finding="legend",
                    changes={"legend_columns": True},
                )
            ),
            {"legend_columns": [1, 2]},
        )


@pytest.mark.parametrize("defect", ["same", "bad_png", "layout"])
def test_unusable_revision_never_committed(tmp_path, defect):
    calls = []

    async def render(args):
        calls.append(args)
        png = Path(args["project_path"]).with_suffix(".png")
        if len(calls) == 2 and defect == "bad_png":
            png.write_bytes(b"not a png")
        else:
            Image.new("RGB", (30, 30), "red").save(png)
        problems = ["overflow"] if len(calls) == 2 and defect == "layout" else []
        return dict(
            ok=True,
            project_path=args["project_path"],
            review_required=True,
            export={"exports": [dict(format="png", path=str(png))]},
            quality_loop=dict(
                plan=dict(purpose="regional"),
                final=dict(
                    labels=3,
                    layout_problems=problems,
                    print_quality=dict(flags=["small_text"]),
                ),
            ),
        )

    class Session:
        def check_client_capability(self, cap):
            return True

        async def create_message(self, **kwargs):
            data = dict(
                decision="revise", finding="Small text", changes={"title_pt": 12}
            )
            return SimpleNamespace(
                model="fixture", content=SimpleNamespace(text=json.dumps(data))
            )

    args = dict(project_path=str(tmp_path / "first.qgz"), quality_loop={})
    result, image = asyncio.run(review(args, render, Session(), "sampling"))
    audit = result["vision_review"]
    assert len(calls) == 2
    assert audit["selected"] == "first.qgz"
    assert audit["rounds"][0]["diagnostics"]["design_flags"] == ["small_text"]
    assert (
        hashlib.sha256(base64.b64decode(image.data)).hexdigest()
        == audit["rounds"][0]["sha256"]
    )
