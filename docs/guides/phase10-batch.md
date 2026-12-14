# Phase 10.0 科研多图联合排版与批量制图

本阶段把既有的 `create_map_layout` + `quality_loop.paper` 出版流程扩展为**任意长度系列**的确定性分页批量制图：一次 `paper` 请求可以产出多张有序页面，每页仍是一份普通 `create_map_layout` 任务；跨页共享同一比较组的色带与数值区间，面板字母跨页连续，并输出可追溯的批量清单与整套一致性审计。

不新增 MCP 工具（工具面仍为 17 个），不联网、不上传图片、不调用外部视觉模型。所有新增逻辑只在上游（`paper.py` / 新增 `batch.py` / `vision.py` 的 paper 分发 / `server.py` 的描述）实现；QGIS 渲染、布局模板、`quality_loop`、`series_style` 仍由渲染侧负责。

## 1. 与 Phase 9.5 的差异

| 项目 | Phase 9.5 | Phase 10.0 |
| --- | --- | --- |
| 系列长度 | 仅 2/3/4/6 个情景，一图一页 | 任意 ≥2 个情景，按受支持面板数自动分页 |
| 分页 | 无 | 确定性贪心：最少页数 → 页长差最小 → 前页优先较长 |
| 面板字母 | 单页 `(a)…`，`chr(97+i)` | 跨页连续 `(a)…(z)(aa)(ab)…`，支持 >26 |
| 比较分组 | 所有情景必须同指标、同范围 | 按 `group`/`region`/指标名（含单位）分成可比组，逐组独立出图 |
| 色标 | 组内必须一致 | 组内逐页沿用同一显式范围；`paper.ranges` 可显式声明共享区间；不同指标/单位绝不静默合并 |
| 一致性审计 | 字体、图例、图框、调色板 | 增加可比组的范围/色带/渲染结果、页码与面板完整性、输出文件缺失与重名 |
| 清单 | `manifest.json` 的逐图条目 | 追加 `batch` 有序输出、逻辑图分组、页码与唯一性校验 |

## 2. 分页规则

渲染侧现支持的面板数只有 **2、3、4、6**（`journal_series_{n}`，且 `quality_loop.reference_layout.grid` 要求 `rows × columns == panel 数`，行列均 1–3）。分页只在 2/3/4/6 中组合：

1. 先取能够由 2/3/4/6 组成的最少页数；
2. 在最少页数下，选择“最长页 − 最短页”最小的组合；
3. 平票时前面的页更长（保证顺序稳定）；
4. 尾部永远落在受支持尺寸上，不会出现无法渲染的单面板尾页。

`batch.paginate(n)` 的结果（本机实测）：

```text
n=2→[2]  n=3→[3]  n=4→[4]  n=5→[3,2]  n=6→[6]  n=7→[4,3]  n=8→[4,4]
n=9→[6,3]  n=10→[6,4]  n=11→[4,4,3]  n=12→[6,6]  n=13→[6,4,3]
n=14→[6,4,4]  n=15→[6,6,3]  n=16→[6,6,4]  n=17→[6,4,4,3]
```

奇数尾部示例：7 个情景 → 4+3 页；9 个 → 6+3；11 个 → 4+4+3。第一页面板字母为 `(a)…`，第二页从 `(d)`/`(g)` 等位置继续，不重新从 `(a)` 开始，便于正文用“图 2（第 2/3 页）面板 (g)”指代。

## 3. 数据模型（全部为可选追加键）

`paper` 请求本身保持原字段。现有 `layers` 的角色约定不变（`base` / `context` / `dem` / `relief` / `scenario` / `classes` / `background`）；情景图层新增三个**可选**元数据键，仅在规划期使用，**不会进入渲染边界**：

| 键 | 类型 | 作用 |
| --- | --- | --- |
| `name` | 字符串（既有） | 指标名，必须含单位/量纲；同一可比组必须完全一致 |
| `caption` | 字符串（既有） | 面板标题；同一可比组内必须互不相同 |
| `group` | 字符串，可选 | 显式比较组名；同组成员仍须同指标、同区域，冲突直接报错 |
| `region` | 字符串，可选 | 区域名；不同区域自动分成不同作业，保证各自范围不被合并 |
| `time` | 字符串，可选 | 时间标签；若声明则同组必须全部声明且互不重复 |

`paper` 新增可选键：

| 键 | 类型 | 作用 |
| --- | --- | --- |
| `ranges` | `{指标名: [min, max] 或 {min, max}}` | 显式声明某个指标在所有可比页/组上共用的数值区间；与任何显式 `min_value`/`max_value` 冲突即报错 |

可比组的判定顺序：

1. 若给了 `group`，按 `group` 分桶；桶内混入不同 `name`、不同 `region`、重复 `time` 或重复 `caption` 一律 `ValueError`。
2. 否则按 `(name, region)` 自动分组；因此“同时段不同区域”“同区域不同指标（含不同单位）”都会自然拆成独立作业。
3. 每个可比组独立校验：`renderer` 必须是 `pseudocolor`/`singleband_pseudocolor`，`min_value`/`max_value` 必须显式且一致（或由 `paper.ranges` 声明），`classes`/`palette`/`gamma`/`discrete` 必须一致。

这条严格规则用于避免“把 °C 与 mm 静默套到同一色带”“把两个区域的地图范围合并”这类科学错误：不同指标/区域只分作业，不做无量纲化，也不共享范围。

## 4. 输出命名、顺序与清单

- 作业顺序 = `paper.figures` 顺序 → 可比组首次出现顺序 → 页序（1…N）。每个作业仍是一次普通 `create_map_layout` 调用，可并行（`GISMAP_WORKER_POOL`）。
- 文件名由逻辑图号决定，同一图的各页共用图号、只改页码后缀：
  - 单组单页：`fig02_series.qgz`（与旧行为完全一致）；
  - 单组多页：`fig02_series_p01.qgz`、`fig02_series_p02.qgz`；
  - 多组：`fig02_series_g1_ndvi.qgz`、`fig03_series_g2_npp.qgz`（`g{组序}` 保证中文/同音组名也不重名）。
- `plan.json` 追加顶层 `batch` 数组（逐页分组/页码/区间/期望文件名），`jobs` 与旧版同为可直接重放的 `create_map_layout` 入参，不含任何 `_batch` 私有键。
- `manifest.json` 追加 `batch`：
  - `outputs`：按作业顺序展开的 `qgz`/`png`/`pdf` 路径（有序、已去重校验）；
  - `unique`：全部输出路径是否唯一；
  - `figures`：逻辑图分组、页码、该组全部文件与情景序列。
- `consistency.json` 新增：
  - `thematic.groups`：每个可比组的指标、区域、范围、色带、渲染观测色带是否一致；
  - `completeness`：缺失页、重复页、重复输出名、缺失/空输出文件（`project`/`png`/`pdf`）、面板标签与情景完整性；
  - 任一问题都会把对应图标记 `review_required`，并进入 `manifest.json` 与 MCP 返回的 `review_required`。

## 5. 可运行示例（不依赖 QGIS）

在项目根目录执行（示例故意只用 ASCII 标签，避免 PowerShell here-string 破坏中文/度数符号，见 `agent.md` ISSUE-039）：

```powershell
@'
from gismap_mcp.batch import paginate
from gismap_mcp.paper import plan

print([(n, paginate(n)) for n in range(2, 11)])
layers = [dict(role="scenario", caption=f"2020-{i+1:02d}", name="NDVI (unitless)",
               path=f"ndvi_{i+1:02d}.tif",
               style=dict(renderer="pseudocolor", min_value=0, max_value=1)) for i in range(8)]
args = dict(project_path="demo.qgz", layers=layers,
            quality_loop=dict(paper=dict(request="monthly NDVI comparison", region="study area",
                                         metric="NDVI", figures=["series"], memory=False)))
for job in plan(args, None):
    print(job["project_path"], job["panel_labels"])
    print(sorted(job["quality_loop"]), sorted(job["layers"][0]))
'@ | .\.venv\Scripts\python.exe -
```

本机实测输出：

```text
[(2, [2]), (3, [3]), (4, [4]), (5, [3, 2]), (6, [6]), (7, [4, 3]), (8, [4, 4]), (9, [6, 3]), (10, [6, 4])]
fig01_series_p01.qgz ['(a) 2020-01', '(b) 2020-02', '(c) 2020-03', '(d) 2020-04']
['mode', 'paper_style', 'purpose'] ['name', 'path', 'style']
fig01_series_p02.qgz ['(e) 2020-05', '(f) 2020-06', '(g) 2020-07', '(h) 2020-08']
['mode', 'paper_style', 'purpose'] ['name', 'path', 'style']
```

注意 `quality_loop` 仍只有既有键（`purpose`/`mode`/`paper_style`），图层规格只剩既有键（`name`/`path`/`style`）——新增的 `group`/`time`/`region` 已被剥离，边界没有新必需键。

多区域 + 显式共享区间：

```powershell
@'
from gismap_mcp.paper import plan

regions = []
for region in ("Changsha", "Zhuzhou"):
    for stamp in ("2020", "2021"):
        regions.append(dict(role="scenario", caption=f"{region} {stamp}", name="NDVI (unitless)",
                            region=region, path=f"{region.lower()}_{stamp}.tif",
                            style=dict(renderer="pseudocolor", min_value=0, max_value=1)))
args = dict(project_path="demo2.qgz", layers=regions, lang="en",
            quality_loop=dict(paper=dict(request="regional NDVI comparison", region="study area",
                                         metric="NDVI", figures=["series"], memory=False,
                                         ranges={"NDVI (unitless)": [0, 1]})))
for job in plan(args, None):
    print(job["project_path"], "|", job["title"], "|", [spec["path"] for spec in job["layers"]])
'@ | .\.venv\Scripts\python.exe -
```

本机实测输出：

```text
fig01_series_g1_ndvi_unitless_changsha.qgz | Changsha · NDVI (unitless) · Scenario comparison | ['changsha_2020.tif', 'changsha_2021.tif']
fig02_series_g2_ndvi_unitless_zhuzhou.qgz | Zhuzhou · NDVI (unitless) · Scenario comparison | ['zhuzhou_2020.tif', 'zhuzhou_2021.tif']
```

可以看到：两个区域各自成图、各带自己的图层与范围；`ranges` 只声明 `NDVI (unitless)`，若换成 `NPP (gC/m2)` 会因没有匹配情景而报错，绝不会被静默套用。

## 6. 真实 QGIS 验收（联合验收请求）

一键本地验收（真实 PyQGIS worker，走公共 MCP `create_map_layout` 路径；无 QGIS 时自动 skip）：

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_phase10_batch_public.py::test_real_qgis_public_path_renders_multi_page_series -q
```

等价的联合验收请求如下（8 个同指标、同范围的情景；由渲染侧执行并核对 PNG/PDF 与 manifest）：

```json
{
  "layers": [
    {"path": "<abs>/series_0.tif", "role": "scenario", "caption": "S0",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_1.tif", "role": "scenario", "caption": "S1",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_2.tif", "role": "scenario", "caption": "S2",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_3.tif", "role": "scenario", "caption": "S3",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_4.tif", "role": "scenario", "caption": "S4",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_5.tif", "role": "scenario", "caption": "S5",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_6.tif", "role": "scenario", "caption": "S6",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}},
    {"path": "<abs>/series_7.tif", "role": "scenario", "caption": "S7",
     "name": "NDVI (unitless)",
     "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 1}}
  ],
  "project_path": "<abs>/paper.qgz",
  "quality_loop": {
    "mode": "fast",
    "dpi": 100,
    "paper": {"request": "compare scenarios", "figures": ["series"], "memory": false}
  }
}
```

预期：返回 2 页（`fig01_series_p01` / `fig01_series_p02`），面板 `(a)–(d)` 与 `(e)–(h)`；`manifest.batch.pages == 2`、`unique == true`、`figures[0].files` 两页齐全；`consistency.completeness.ok == true`、`thematic.groups[0].consistent == true`；每页 PNG/PDF 非空。

多区域联合验收把 `layers` 换成带 `region` 的 2×2 情景，并保留 `"ranges": {"NDVI (unitless)": [0, 1]}`：应得到两个逻辑图（`g1`/`g2`），各自只含本区域情景；版面范围不合并。

## 7. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_phase10_batch.py tests/test_phase10_batch_public.py -q
.\.venv\Scripts\python.exe -m pytest `
  tests/test_paper.py tests/test_paper_integration.py tests/test_composition.py `
  tests/test_phase95_reference.py tests/test_phase95_layout_integration.py `
  tests/test_phase90_adaptive_layout.py tests/test_phase90_integration.py `
  tests/test_review85.py tests/test_gallery_publication.py `
  tests/test_publication_regressions.py tests/test_preferences.py tests/test_recipes.py -q
```

`tests/test_phase10_batch.py` 覆盖：

- 2–120 个情景的分页：受支持尺寸、最少页数、和守恒、页长差 ≤3、确定性；
- 面板字母跨 26 连续（`z→aa`）；
- 自动/显式分组、区域/指标/时间/标题冲突的逐条严格报错；
- 显式 `ranges` 的填充与冲突、未知指标报错；
- 8 情景两页计划（命名、标签、`panel_layers`、边界键剥离、入参不变）；
- 5 情景 3+2 奇数尾页、多区域拆作业、多指标各自色标；
- `reference_layout.grid` 仅在页面板数匹配时下发；
- 缺失页/重复页/重复输出名/缺失 PNG/PDF、同组渲染色带漂移、同指标跨组范围漂移的审计与 `review_required`。

`tests/test_phase10_batch_public.py` 通过真实公共入口 `create_server().call_tool("create_map_layout", ...)` 覆盖：8 情景两页 + manifest/zip 内容、缺失 PDF 被标记、范围冲突在渲染前报错、同组混区域被拒、多区域命名分页；以及一条真实 PyQGIS 的 8 情景两页导出验收（`integration` 标记）。

## 8. 限制

- **受支持页尺寸来自渲染侧**：分页只在 2/3/4/6 中组合；若渲染侧未来新增 1 面板或 5 面板系列预设，需要同步扩展 `PAGE_SIZES` 并重跑分页测试。
- **不同指标/区域不做数值归一化**：同指标跨区域若范围不同且未显式 `ranges`，审计会标记 `thematic/range:<指标>` 并置 `review_required`，但不会自动改写用户明确给出的范围。
- **`time` 仅作元数据**：不参与排序，作业顺序始终按用户输入顺序；同组 `time` 重复会报错。
- **缺失输出不是阻断**：某页 PNG/PDF 缺失会进入 `consistency.completeness.missing_outputs` 并置 `review_required`，交付包仍会生成（缺失文件不写入 zip），便于先审阅再重出。
- **多页仍逐页独立渲染**：每页都是一次普通系列渲染，不共享 QGIS 布局状态；超大系列（如 >60 页）的耗时与磁盘占用随页数线性增长。
- **跨页字母连续是约定**：单页图仍从 `(a)` 开始；正文引用多页图请连页码使用。
