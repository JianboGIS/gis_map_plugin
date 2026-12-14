# Phase 9.5 高精度参考图匹配

本阶段在 Phase 8 的离线参考图检索基础上，增加**页面结构测量、归一化匹配、置信度与来源标记、低置信回退**，并只通过既有字段把测量结果接入 `create_map_layout` 的 `quality_loop.reference_layout`、`quality_loop.design` 与 `quality_loop.visual_feedback`。不新增 MCP 工具（工具面仍为 17 个），不联网、不上传图片。

## 1. 与 Phase 8 的差异

| 项目 | Phase 8 | Phase 9.5 |
| --- | --- | --- |
| 描述子 | 5×5 覆盖率 + 宽高比 + 图框行列 | 保留上述字段，并增加面板框、页边距、面板间距、图例位置/样式、色相分布、字号层级 |
| 匹配 | 覆盖率/宽高比/行列加权 | 同一几何基分 + 结构惩罚（面板 IoU、边距、间距、图例），调色板与字号只在结构证据存在时作为小权重区分项 |
| 置信度 | 无 | 每个测量项记录 `source`、`confidence`、`samples`；候选对返回 `match.confidence` 与逐项 `provenance` |
| 低置信回退 | 无 | 检索时标记 `fallback = low_confidence / ambiguous`，不把测得的行列写回结构；规划时低于阈值不迁移该测量项 |
| 物理单位 | 仅启发式毫米 | 图像自带可信 DPI 时用像素换算毫米/磅；缩放后的图像会按缩放比修正 DPI |
| 缓存 | `SCHEMA = 1` | `SCHEMA = 2`，键前缀不同；旧行不会被误读，按 1024 条 LRU 自然淘汰，无需迁移 |

## 2. 数据流与接口

```text
参考图路径
  └─ gismap_mcp/reference_measure.py   低层测量（面板/边距/间距/图例/调色板/字号）
       ├─ reference_index.describe()   归一化描述子（缓存）
       │    ├─ descriptors()           批量读取/写入 SQLite 缓存
       │    ├─ similarity()            Phase 8 兼容的几何相似度（外加结构惩罚）
       │    └─ match()                 归一化得分 + confidence + provenance
       └─ reference_style.measure()    单图测量 + evidence
            └─ learn()                 1–8 张图聚合，逐项置信度/来源
                 ├─ reference_layout() 只输出已支持且达置信阈值的布局键
                 ├─ typography_design()只输出已支持且 DPI 可证的标题/图例字号
                 └─ placement_design() 只输出 bottom-left/bottom-right 图例位置
  └─ gallery.search()/select()         检索排序、回退、reference_match 溯源
  └─ paper.plan()                      迁移到 quality_loop 既有字段
```

公开接口保持兼容：`reference_index.describe(image, dpi=None)`、`descriptors(paths, *, cache=True)`、`similarity(query, candidate)`、`reference_style.measure(path)`、`learn(paths)`、`transfer(layer, profile)` 的参数与主要返回键不变；新增字段均为追加，旧代码可用 `.get()` 读取而不受影响。

## 3. 测量项与归一化

所有页面几何量都以 0–1 归一化（原点左上，`+x` 向右，`+y` 向下），因此同一版面在不同分辨率下得到近似相同的描述子。

| 测量项 | 输出（描述子） | 说明 |
| --- | --- | --- |
| 面板框 | `panels`、`rows`、`columns` | 由细长中性色框线投影得到；连续边框按“共享边”解释，带空隙的独立边框按“成对边”解释 |
| 页边距 | `margins = {top,right,bottom,left}` | 首/末框线到页面边缘的归一化距离 |
| 面板间距 | `gap = {x,y}` | 独立边框之间的中位空隙；共享边框为 0 |
| 图例 | `legend = {side,style,width,height}` | `side` 为 `right/bottom-left/bottom-right`，`style` 为 `colorbar/box`；盒式图例要求内部为浅色底 |
| 调色板 | `palette = {hue,histogram,coverage}` | 彩色墨迹的 24 档色相直方图与覆盖率；不保存像素 |
| 字号层级 | `typography = {title_px,legend_px,hierarchy,pt}` | 标题区与图例区文字行高；`hierarchy = title_px / legend_px`；仅当图像带 DPI 时给出 `pt` |
| 内容量 | `content` | 墨迹覆盖率，用于识别空白参考图 |
| 证据 | `evidence`、`confidence`、`provenance` | 逐项置信度、来源与样本数 |

## 4. 置信度、来源与低置信回退

- 每个测量项的 `source` 取值：`dpi`（有物理单位）、`measured`/`panels`/`colorbar`（结构可证）、`pen_heuristic`/`density_heuristic`（沿用 Phase 8 的启发式）、`unknown`/`unmeasured`。
- 候选对：`match()` 返回 `confidence`，只统计**双方都实测到**的测量项；空白或不可测时置信度为 0。
- 检索（`gallery.search`）：
  - `fallback = "low_confidence"`：查询图置信度低于 `0.35`，或最佳结构置信度不足；
  - `fallback = "ambiguous"`：前两名候选的归一化得分差小于 `0.03`；
  - 发生回退时不把测得的行列写回候选结构，排序退回文字/显式声明，`design["reference_match"].fallback` 会记录原因。
- 规划（`paper.plan`）：
  - `reference_layout()` 只保留 `frame_mm`、`gap_mm`、`legend_mm` 中置信度 ≥ `0.5` 的值，并夹到既有允许区间；
  - `typography_design()` 仅在 `typography` 置信度 ≥ `0.6` 且存在 DPI 换算的 `pt` 时输出；
  - `placement_design()` 仅在位置置信度 ≥ `0.6` 时输出；
  - 所有建议都以 `setdefault`/合并顺序应用，**显式 preference、已 pin 的偏好、`visual_feedback`、声明的 `structure.grid` 始终优先**，因此不会覆盖用户颜色、锁定项或手工声明。

## 5. 迁移映射（只使用已支持字段）

严格 schema 为 `quality_loop.reference_layout` 的 `grid`、`gap_mm`（2–4）、`frame_mm`（0.14–0.26）、`legend_mm`（24–30），`quality_loop.design` 的 `title_pt`（9–15）、`legend_pt`（6–10），以及 `quality_loop.visual_feedback` 的 `legend`（`bottom-left`/`bottom-right`）。本阶段**不发明新键**，不把内部测量字段转发给 `quality_loop`：

| 测量 | 下游字段 | 条件 |
| --- | --- | --- |
| `grid` | `quality_loop.reference_layout.grid` | 面板数匹配系列面板数，且来源为 `declared` 或置信度 ≥ 0.5 |
| `gap_mm` | `quality_loop.reference_layout.gap_mm` | 证据置信度 ≥ 0.5，夹到 2–4 |
| `frame_mm` | `quality_loop.reference_layout.frame_mm` | 证据置信度 ≥ 0.5，夹到 0.14–0.26 |
| 右侧/底部色条 | `quality_loop.reference_layout.legend_mm` | 置信度 ≥ 0.5，夹到 24–30 |
| 标题/图例字号 | `quality_loop.design.title_pt`、`legend_pt` | DPI 可证且置信度 ≥ 0.6，夹到允许区间 |
| 图例位置 | `quality_loop.visual_feedback.legend` | 仅底部位置、置信度 ≥ 0.6、非 series 且为 curated |
| 色带/色相 | 既有 `reference_style.transfer()` 的 `palette` | 语义与 Phase 8 完全一致：显式 palette、名义/循环/发散语义不覆盖 |

`plan.json`、`manifest.json`、`reference_style` 中保留完整 `evidence`/`provenance`/`reference_match`，便于追溯；这些字段不进入 `quality_loop`。

## 6. 本机复现

在项目根目录用本地虚拟环境运行（脚本只写临时目录，不修改数据与用户文件）：

```powershell
@'
import colorsys, tempfile
from pathlib import Path
from PIL import Image, ImageDraw
from gismap_mcp.reference_style import measure, learn, reference_layout, typography_design, placement_design
from gismap_mcp.reference_index import descriptors, match
from gismap_mcp.paper import plan

out = Path(tempfile.mkdtemp())
width, height, dpi = 1200, 1600, 300
image = Image.new("RGB", (width, height), "white")
pen = ImageDraw.Draw(image)
pen.rectangle((120, 40, 600, 100), fill="black")  # title text block
left, right, top, bottom, gap = 80, 80, 160, 230, 40
pane_w = (width - left - right - gap) // 2
pane_h = (height - top - bottom - gap) // 2
for row in range(2):
    for column in range(2):
        x0 = left + column * (pane_w + gap)
        y0 = top + row * (pane_h + gap)
        pen.rectangle((x0, y0, x0 + pane_w, y0 + pane_h), outline="black", width=5)
        pen.rectangle((x0 + 8, y0 + 8, x0 + pane_w - 8, y0 + pane_h - 8), fill="#eef5f8")
        pen.ellipse((x0 + 60, y0 + 60, x0 + pane_w - 60, y0 + pane_h - 60), fill="#2c7fb8")
pen.rectangle((90, height - bottom + 10, 470, height - 30), outline="black", width=3)
for index in range(3):
    gy = height - bottom + 25 + index * 30
    pen.rectangle((110, gy, 300, gy + 20), fill="black")
path = out / "plate.png"
image.save(path, dpi=(dpi, dpi))

measured = measure(str(path))
profile = learn([str(path)])
layouts, _ = descriptors([path], cache=False)
print("grid:", measured["grid"], "margins:", measured["margins"])
print("gap_mm:", measured["gap_mm"], "legend:", measured["legend"])
print("typography:", measured["typography"]["pt"], measured["typography"]["hierarchy"])
print("reference_layout:", reference_layout(profile))
print("design:", typography_design(profile), placement_design(profile))
print("self-match:", match(layouts[0], layouts[0]))

# 端到端规划：4 个情景图层 + 同一参考图，检查只迁移受支持字段
layers = [
    {"role": "base", "path": "base.gpkg"},
    {"role": "classes", "path": "class.tif",
     "style": {"renderer": "paletted",
               "classes": [{"value": 0, "color": "#2564ab"}, {"value": 1}]}},
    *[{"role": "scenario", "caption": name, "name": "index", "path": name + ".tif",
       "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}} for name in "ABCD"],
]
args = {"project_path": str(out / "paper.qgz"), "layers": layers,
        "quality_loop": {"paper": {"request": "compare scenarios",
                                   "figures": ["series"], "memory": False}}}
job = plan(args, profile)[0]
print("plan reference_layout:", job["quality_loop"]["reference_layout"])
print("plan design:", job["quality_loop"].get("design"))
print("plan loop keys:", sorted(job["quality_loop"]))
'@ | .\.venv\Scripts\python.exe -
```

预期输出（本机实测）：

```text
grid: [2, 2] margins: {'left': 0.0681, 'right': 0.0681, 'top': 0.1011, 'bottom': 0.1456}
gap_mm: 3.763 legend: {'side': 'bottom-left', 'style': 'box', 'width': 0.317, 'height': 0.1178}
typography: {'title': 14.93, 'legend': 5.12} 2.917
reference_layout: {'gap_mm': 3.76, 'frame_mm': 0.26}
design: {'title_pt': 14.93, 'legend_pt': 6.0} {'legend': 'bottom-left'}
self-match: {'score': 1.0, ..., 'confidence': 0.7974, ...}
plan reference_layout: {'gap_mm': 3.76, 'frame_mm': 0.26, 'grid': [2, 2]}
plan design: {'title_pt': 14.93, 'legend_pt': 6.0}
plan loop keys: ['design', 'mode', 'paper_style', 'purpose', 'reference_layout']
```

## 7. 前后对比证据（确定性合成图）

同一组合成图，Phase 8 公式（`coverage/aspect/grid`）与 Phase 9.5 `match()` 的对比。为保证只比较新增能力，结构对比列把 `coverage/aspect/grid` 固定为查询图的值，仅让面板/间距/调色板不同。

| 候选 | Phase 8 得分 | Phase 9.5 几何 | Phase 9.5 归一化得分 | 说明 |
| --- | --- | --- | --- | --- |
| 完全相同 | 1.0000 | 1.0000 | 1.0000 | 基准 |
| 面板间距 40→110 px | 1.0000 | 0.9731 | 0.9758 | Phase 8 无法区分；9.5 由面板 IoU + 间距惩罚区分 |
| 仅改专题色相 | 1.0000 | 1.0000 | 0.9400 | Phase 8 相同；9.5 调色板项为 0.0 并降低得分 |
| 空白参考图 | 结构与调色板均无 | 无法测量 | confidence = 0.0000 | 检索标记 `low_confidence`，不写回测得行列 |

缩放不变性（同一版面 1200×1600@300 dpi 与 1800×2400@450 dpi）实测：`grid` 均为 `[2, 2]`，`similarity = 0.9973`，`match.score = 0.9929`，`confidence = 0.7962`。

## 8. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_phase95_reference.py tests/test_reference_index.py tests/test_paper.py `
  tests/test_paper_integration.py tests/test_gallery_publication.py `
  tests/test_publication_regressions.py tests/test_preferences.py tests/test_recipes.py `
  tests/test_phase8_review.py tests/test_review85.py -q
```

本机结果：相关回归 `139 passed`；整套 `876 passed, 3 skipped`（3 个 skip 为 POSIX 权限/符号链接/大小写文件系统用例）。`tests/test_phase95_reference.py` 覆盖：

- 缩放不变性（描述子、面板框、间距毫米）；
- 面板/边距/间距/图例/字号层级的确定性测量；
- 只输出允许的 `reference_layout` 键与区间；
- 字号/位置迁移的区间夹取与显式声明优先；
- 端到端 `paper.plan` 字段白名单与网格迁移；
- 检索的 `low_confidence`/`ambiguous` 回退、`provenance`、`reference_match`；
- 与 Phase 8 公式的排序对比；
- 缓存版本与旧描述子兼容；
- 空白参考图的拒绝与零置信度。

## 9. 限制与后续

- **物理单位依赖图像 DPI**：PNG/JPEG 未写 DPI 时只做归一化比较，不迁移毫米/磅；缩放图像会按缩放比修正 DPI。
- **图例位置只有底部可迁移**：`visual_feedback.legend` 仅接受 `bottom-left`/`bottom-right`，右侧色条位置不迁移；`legend_mm` 在无颜色条证据时沿用 25/28 mm 启发式（置信度 0.45，会被回退丢弃）。
- **线宽被夹取**：实测 0.42 mm 的框线会夹到既有允许上限 0.26 mm，这是最接近的受支持值，不代表真实线宽。
- **盒式图例检测保守**：要求浅色内部与成对边框，贴图内且背景复杂的图例可能漏检；漏检时仅标记低置信，不影响既有默认值。
- **字号迁移是建议值**：图例外文字 5.12 pt 会被夹到允许下限 6 pt；`panel_pt` 未被测量，不迁移。
- **缓存**：`SCHEMA = 2` 使用新键前缀，Phase 8 的 `layout-1:` 行不会被读取，按 LRU 淘汰；旧描述子仍可被 `similarity()` 读取。
- **下游边界**：`qgis_worker` 侧（渲染/导出）由其他工作流负责，本阶段只保证传出的字段合法；不新增 MCP 工具，不做外部上传与跨进程委派。
