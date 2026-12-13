import asyncio
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from gismap_mcp import gallery, publication, visual_index
from gismap_mcp.qgis_worker.board import reserve, validate


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path/"settings"))
    entries = []
    for name, title, color in [("a","水稻分布","green"), ("b","水稻分析","blue")]:
        Image.new("RGB",(100,140),color).save(tmp_path/(name+".png"))
        entries.append(dict(category="gis", id=name, title=title, file=name+".png"))
    entries.append(dict(category="data", id="c", title="水稻", file="a.png"))
    (tmp_path/"catalog.json").write_text(json.dumps(entries), encoding="utf8")
    return tmp_path


def test_approval_reorders_and_forgets(catalog):
    q = "水稻"
    board = dict(placement="bottom",modules=["bars","summary"])
    (catalog/"plan.json").write_text(json.dumps(dict(request=q,style=dict(reference_id="b"),
         jobs=[dict(map_statistics=dict(board=board))])), encoding="utf8")
    assert gallery.search(catalog,q)[0][0]["id"] == "a"
    for _ in range(2):
        gallery.feedback(catalog, "approve")
    brief = dict(gallery=str(catalog), request=q, board={})
    design, _, votes = gallery.select(brief)
    assert len(votes) == 1 and design["reference_id"] == "b"
    assert publication.compose(brief,design,votes,{}) == board
    assert (
        publication.compose(
            dict(brief, board={"placement": "right"}), design, votes, {}
        )["placement"]
        == "right"
    )
    assert gallery.select(dict(brief,memory=False))[0]["reference_id"] == "a"
    assert not gallery.recall("地形")
    gallery.feedback(catalog, "avoid")
    assert gallery.select(brief)[0]["reference_id"] == "a"
    gallery.feedback(catalog, "forget")
    assert not gallery.recall(q)


def test_visual_retrieval_and_missing_dependency(catalog,monkeypatch):
    brief = dict(gallery=str(catalog),request="水稻",example=str(catalog/"b.png"))
    def missing(*args):
        raise ImportError()
    monkeypatch.setattr(visual_index,"compare",missing)
    design,_,_=gallery.select(brief)
    assert design["visual_search"]["state"] == "text_only"
    monkeypatch.setattr(visual_index,"compare",lambda *a: ([.2,.93],dict(compared=2)))
    assert gallery.select(brief)[0]["matches"][0]["id"] == "b"
    assert "matches" not in gallery.select(dict(brief,references=[brief["example"]]))[0]


def test_real_index_if_configured(tmp_path,monkeypatch):
    model = visual_index.model_file()
    if not model.exists():
        pytest.skip("Optional local SqueezeNet weights")
    pytest.importorskip("cv2")
    monkeypatch.setenv("GISMAP_VISUAL_MODEL",str(model))
    monkeypatch.setenv("GISMAP_PRESETS_DIR",str(tmp_path))
    p = tmp_path/"example.png"
    Image.new("RGB",(160,150),"green").save(p)
    scores, report = visual_index.compare(p,[p])
    assert scores[0] == pytest.approx(1,abs=.0001)
    assert report["cache_hits"] == 1
    assert visual_index.compare(p,[p])[1]["cache_hits"] == 2
    Image.new("RGB",(160,150),"blue").save(p)
    assert visual_index.compare(p,[p])[1]["cache_hits"] == 1


def test_sample_advice_is_bounded(catalog):
    class Session:
        def check_client_capability(self, cap):
            return True
        async def create_message(self, **kw):
            assert (
                kw["include_context"] == "none"
                and kw["messages"][1].content.type == "image"
            )
            return SimpleNamespace(
                model="test", content=SimpleNamespace(text=json.dumps(self.result))
            )

    session=Session()
    session.result=dict(placement="right",order="workflow-first",evidence="side panel")
    def call():
        return asyncio.run(gallery.advise(session,catalog/"a.png","水稻"))
    choice=call()
    assert choice["state"]=="sampled"
    brief=dict(board={"steps":["a","b"]})
    assert publication.compose(brief,None,[],choice)["modules"][0]=="workflow"
    session.result["path"]="unexpected"
    assert call()["state"]=="fallback"
    assert asyncio.run(gallery.advise(None,"",""))["state"]=="unavailable"


@pytest.mark.parametrize(
    "spec", [{"width_mm": 10}, {"min_pt": True}, {"dpi": 300.5}, {"other": 1}]
)
def test_invalid_print_profiles(spec):
    with pytest.raises(ValueError):
        publication.target(spec)


def test_preflight_alerts(tmp_path):
    Image.new("RGB",(100,100),"blue").save(tmp_path/"a.png")
    (tmp_path/"a.pdf").write_bytes(b"missing header")
    entry = dict(project="a.qgz", png="a.png", pdf="a.pdf",style={},
                 page_mm=dict(width_mm=140,height_mm=400))
    issues = publication.preflight(
        tmp_path, entry, dict(layout={}), publication.target({})
    )["issues"]
    assert set(issues) == {
        "page_width",
        "page_height",
        "small_text",
        "resolution",
        "pdf_header",
        "project",
    }


def test_board_constraints():
    narrow = dict(board={},print={"width_mm":89})
    assert publication.compose(narrow,None,[],{})["placement"] == "bottom"
    with pytest.raises(ValueError):
        validate(dict(placement="right", modules=["workflow"], steps=["one"]))
    with pytest.raises(ValueError):
        validate(dict(placement="bottom", modules=["bars","bars"]))
    with pytest.raises(ValueError):
        reserve(SimpleNamespace(map_count=1),90,dict(board=dict(placement="right",modules=["bars"]),charts=["board"]))
