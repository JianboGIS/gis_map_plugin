import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from gismap_mcp.vision import parse_reply, review
from gismap_mcp.qgis_worker.map_charts import transect


def test_transect_includes_endpoints_and_validates_crs_coordinates():
    extent = [0, 0, 100, 200]
    cfg = {"line": [[0, 0], [100, 200]], "samples": 11}
    points = transect(cfg, extent)
    assert [points[0], points[5], points[-1]] == [[0, 0], [50, 100], [100, 200]]
    for bad in ({"samples": True}, {"samples": 2001}, {"line": [[0, 0], [0, 0]]},
                {"line": [[0, 0], [101, 200]]}, {"line": [[0, 0], [float("nan"), 1]]}):
        with pytest.raises(ValueError):
            transect(dict(cfg, **bad), extent)


@pytest.mark.parametrize(
    "changes", [{"layers": []}, {"chart_size": "giant"}, {}, {"project_path": "x"}]
)
def test_reviewer_cannot_change_data(changes):
    with pytest.raises(ValueError):
        parse_reply(json.dumps(dict(decision="revise", finding="x", changes=changes)),
                    {"chart_size": ["large"]})


@pytest.mark.parametrize(
    "case", ["accept", "unavailable", "regression", "same", "bad", "limit"]
)
def test_sampled_rerender(tmp_path, case):
    calls = []

    async def render(args):
        calls.append(args)
        path = Path(args["project_path"])
        png = path.with_suffix(".png")
        Image.new("RGB", (30, 20), 10 if case == "same" else len(calls)).save(png)
        return dict(
            ok=True,
            project_path=str(path),
            export={"exports": [dict(format="png", path=str(png))]},
            review_required=False,
            quality_loop=dict(
                plan=dict(purpose="statistics"),
                final=dict(labels=1 if case == "regression" and len(calls) > 1 else 3),
            ),
        )

    class Session:
        def check_client_capability(self, cap):
            return case != "unavailable"

        async def create_message(self, messages, **kwargs):
            assert messages[-1].content.mimeType == "image/png"
            assert kwargs["include_context"] == "none"
            edit = len(calls) == 1 or case == "limit"
            reply = dict(
                decision="revise" if edit else "accept",
                finding="small text",
                changes={"chart_size": "large" if len(calls) % 2 else "normal"}
                if edit
                else {},
            )
            return SimpleNamespace(
                content=SimpleNamespace(
                    text="?" if case == "bad" else json.dumps(reply)
                ),
                model="fixture",
            )

    args = dict(project_path=str(tmp_path/"map.qgz"), quality_loop={},
                map_statistics={"charts": ["bars"], "values": [4, 5]})
    data, image = asyncio.run(review(args, render, Session(), "sampling"))
    assert image and Path(data["vision_path"]).is_file()
    assert len(calls) == (
        3 if case == "limit" else 1 if case in ("bad", "unavailable") else 2
    )
    assert data["review_required"] == (case != "accept")
    assert all(a["map_statistics"]["values"] == [4, 5] for a in calls)
    if case == "regression":
        assert data["project_path"] == args["project_path"]
    if case == "accept":
        assert calls[-1]["map_statistics"]["chart_size"] == "large"
        assert data["project_path"] != args["project_path"]
