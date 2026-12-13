import pytest

from gismap_mcp.qgis_worker.layout import LayoutError
from gismap_mcp.qgis_worker.quality_loop import plan
from gismap_mcp.qgis_worker.render_budget import execute


@pytest.mark.parametrize("option", [{"mode": "tiny"}, {"compact": 1}, {"reuse": "yes"}])
def test_invalid_budget(option):
    with pytest.raises(LayoutError):
        plan({"quality_loop": option})


def test_reuse_is_content_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("GISMAP_PRESETS_DIR", str(tmp_path / "presets"))
    source = tmp_path / "layer.shp"
    source.write_bytes(b"geo")
    params = dict(layers=[str(source)], quality_loop={"reuse": True})
    calls = []

    def render():
        calls.append(True)
        result = dict(ok=True, export={"exports": []}, quality_loop={"candidates": []})
        for name in ("project_path", "qpt_path", "quality_path", "comparison_path"):
            file = tmp_path / name
            file.write_bytes(b"ok")
            result[name] = str(file)
        return result

    def run():
        return execute(params, render)["reuse_status"]

    assert run() == "miss" and run() == "hit" and len(calls) == 1
    source.write_bytes(b"new")
    assert run() == "miss"
    source.with_suffix(".dbf").write_bytes(b"new")
    assert run() == "miss"
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets/palettes.json").write_text("{}")
    assert run() == "miss"
    (tmp_path / "qpt_path").write_bytes(b"xx")
    assert run() == "miss"
    (tmp_path / "quality_path").unlink()
    assert run() == "miss"
    params["title"] = "Updated"
    assert run() == "miss"
    params["layers"] = [{"path": str(source), "style": "custom.qml"}]
    assert run() == "bypass"


def test_failed_jobs_are_not_reused(tmp_path):
    path = tmp_path / "input.tif"
    path.write_bytes(b"image")
    params = dict(layers=[str(path)], quality_loop={"reuse": True, "compact": True})
    for _ in range(2):
        assert execute(params, lambda: {"ok": False}) == {
            "ok": False,
            "reuse_status": "miss",
        }
