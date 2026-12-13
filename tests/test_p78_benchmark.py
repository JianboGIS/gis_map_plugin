import sys
from pathlib import Path

from PIL import Image


def benchmark():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        import p78_benchmark

        return p78_benchmark
    finally:
        sys.path.pop(0)


def test_contract():
    tools = benchmark().contract()
    assert len(tools) == 17
    assert tools["create_map_layout"]["chars"] > 0


def test_summary(tmp_path):
    b = benchmark()
    p = tmp_path / "image.png"
    Image.new("RGB", (2, 2)).save(p)
    row = {"png": str(p)}
    sample = {"seconds": 2, "pair": [row, row], **row}
    report = {
        "head": "a",
        "tools": {},
        "n": 1,
        "rows": {
            k: [{"seconds": 99}, sample]
            for k in ("fast", "hot", "invalidated", "curated", "pool1", "pool2")
        },
    }
    b.summarize(report)
    assert report["medians"]["fast"]["seconds"] == 2
    b.summarize(report, report.copy())
    assert report["seconds_ratio"]["fast"] == 1
    assert report["images"]["baseline_fast"][0]["changed"] == 0
    Image.new("RGB", (2, 2), "white").save(tmp_path / "white.png")
    assert b.diff(p, tmp_path / "white.png") == {"mae": 255, "changed": 4}
