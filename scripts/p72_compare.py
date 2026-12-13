"""Build a portable side-by-side review from two P7.2 benchmark folders."""

import argparse
import base64
import json
from pathlib import Path

from p72_benchmark import SCENES, cases


def compare(baseline, current):
    runs = []
    for folder in (baseline, current):
        data = json.loads((folder / "report.json").read_text(encoding="utf8"))
        runs.append({row["id"]: row for row in data["cases"]})
    parts = [
        """<!doctype html><html lang="zh"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>GISMap · Phase 7.2 版式对照</title>
    <style>body{font:16px/1.6 system-ui;background:#edf2f3;color:#153541;
    margin:24px auto;padding:0 14px;max-width:940px}h1{font-size:26px}
    section{break-inside:avoid;margin:24px 0}h2{font-size:18px}
    figure{background:white;margin:0;padding:14px;text-align:center}
    div{display:grid;grid-template-columns:1fr 1fr;gap:10px}
    img{max-width:100%;display:block;margin:12px auto}small{color:#456371}
    nav{position:sticky;top:0;padding:10px;background:#153541}
    button{font:inherit;margin:3px;border:0;padding:4px 14px;cursor:pointer}
    button[aria-pressed=true]{background:#f8d58d}</style>
    <h1>GISMap · Phase 7.2 版式对照</h1>
    <p>八类合成场景，三种印刷宽度。左侧为 7.1 基线，右侧为 7.2 集成版。
    图下数据来自 PDF 描边检查。缩略图用于比较布局，数据均为模拟值。</p>
    <nav>图幅 """
    ]
    for width in ("", "89", "120", "180"):
        label = width + " mm" if width else "全部"
        parts.append(f'<button data-size="{width}">{label}</button>')
    parts.append("</nav>")
    for scene, year, width, stem in cases():
        parts.append(
            f'<section data-width="{width}"><h2>{SCENES[scene]} {year or ""} · {width} '
            'mm</h2><div>'
        )
        for title, folder, rows in zip(("7.1", "7.2"), (baseline, current), runs):
            proof = rows[stem]["prepress"]
            image = base64.b64encode(
                (folder / stem / "thumb.png").read_bytes()
            ).decode()
            parts.append(
                f'<figure>{title}<img alt="{stem}" src="data:image/png;base64,{image}">'
                f"<small>零宽 {proof['zero_width_strokes']} 条 · "
                f"最小描边 {proof['minimum_stroke_mm']} mm</small></figure>"
            )
        parts.append("</div></section>")
    parts.append("""<script>
    const buttons = document.querySelectorAll('button');
    for (const button of buttons) button.onclick = () => {
      for (const b of buttons) b.setAttribute('aria-pressed', b === button);
      const width = button.dataset.size;
      for (const s of document.querySelectorAll('section'))
        s.hidden = !!width && s.dataset.width !== width;
    };
    buttons[0].click();
    </script></html>""")
    (current / "compare.html").write_text("".join(parts), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("current", type=Path)
    args = parser.parse_args()
    compare(args.baseline, args.current)
