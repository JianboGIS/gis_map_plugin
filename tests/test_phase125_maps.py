from scripts.phase125_maps import FILES, hashes, jobs


def test_common_scale(tmp_path):
    series = dict(jobs(tmp_path))["series"]
    assert "panel_extents" not in series
    assert series["panel_layers"] == [[3, 0], [3, 1], [3, 2]]
    styles = [layer["style"] for layer in series["layers"][:3]]
    assert styles[0] == styles[1] == styles[2]
    assert (styles[0]["min_value"], styles[0]["max_value"]) == (0, 100)


def test_dense_order(tmp_path):
    dense = dict(jobs(tmp_path))["dense"]
    assert dense["panel_layers"] == [[3, 2, 1, 0]]
    assert dense["layers"][2]["style"]["labels"]["field"] == "name"
    assert dense["quality_loop"]["dpi"] == 300


def test_change_detection(tmp_path):
    for f in FILES:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_bytes(b"a")
    before = hashes(tmp_path)
    (tmp_path / FILES[-1]).write_bytes(b"b")
    assert before != hashes(tmp_path)
