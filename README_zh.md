# GISMap

**版本 0.9.0** | [English](README.md) | 17 个 MCP 工具 | Windows x64 · QGIS 3.44.15 | MIT 协议

**面向 QGIS 的出版级空间分析与期刊专题制图工具，通过 Model Context Protocol（MCP）向 AI 客户端开放。**

GISMap 让主流 AI 编程与对话客户端（Codex CLI、Claude Code/Desktop、Cursor、Antigravity、DSH）通过标准 stdio MCP 协议直接驱动本地真实的 **QGIS / PyQGIS 引擎**：执行空间分析、生成可继续在 QGIS 中打开编辑的 `.qgz` 工程与 `.qpt` 排版模板，并导出符合学术期刊栏宽和 DPI 要求的 PNG、TIFF、PDF 与 SVG 成图。

> **v0.9.0 范围与已验收历史基线（`0.8.2` / `0.8.1`）**
> **0.9.0** 版本面向 **Windows 11 x64**（`CPython 3.12.14`）与本机 **QGIS 3.44.15-Solothurn**（`GDAL 3.13.3`、`PROJ 9.8`）**无头工作模式**，验收记录见 [0.9.0 验收文档](docs/acceptance-0.9.0.md)。此前 **0.8.2**（见 [0.8.2 验收文档](docs/acceptance-0.8.2.md)）与 **0.8.1** 的实测基线保留在下述历史文档中。macOS、Linux、其他 QGIS 版本以及 QGIS Desktop Bridge 桌面实时联动 GUI 将在后续版本逐步适配。
>
> 验收与构建文档：[0.9.0 验收文档](docs/acceptance-0.9.0.md) · [0.8.2 验收文档](docs/acceptance-0.8.2.md) · [0.8.1/0.8.0 历史验收基线](docs/phase125-acceptance.md) · [安装与回退记录](docs/phase125-install.md) · [发布构建说明](docs/phase12-release.md) · [Phase 12 操作手册](docs/phase12-guide.md)

---

## 成果图展示

以下成果图均由 GISMap 无头 QGIS 3.44.15 引擎（`create_map_layout` + `export_map`）自动生成，同步输出可直接在 QGIS 中打开微调的 `.qgz` 工程与 `.qpt` 模板。

**`v0.8.1` 复杂中文专题图（图内空域自动避让图例 + 23 个区县中文避让标注）**

| 复杂中文专题制图（`v0.8.1` 图内图例） | 期刊级分类面积排行表与分布直方图（180 mm） |
| :---: | :---: |
| ![长株潭城市群休闲空间适宜性综合图](docs/assets/showcase_thematic_zh.png) | ![期刊级分类适宜性与统计图表](docs/assets/showcase_journal_stats_en.png) |
| *Crameri Batlow 连续色带 + 道路网 + 23 个带白边中文区县标注，图例自动放置于左下空白且底边高于比例尺。* | *自动联动计算各分类面积（`km²`）与占比（`%`）横向条形图，并附指数分布直方图。* |

**`v0.8.1` 多情景三联对比图（共用 Crameri Batlow `0–100` 统一色阶）**

![多情景三联对比图](docs/assets/showcase_scenario_series.png)

| 多尺度总览与局部放大详图（引线框选） | 专题地图 + 原生统计图表看板（散点回归 / 小提琴图 / 直方图） |
| :---: | :---: |
| ![多尺度总览与详图](docs/assets/showcase_multiscale_detail.png) | ![专题地图与统计图表看板](docs/assets/showcase_stats_board.png) |
| *主图范围框 + 避障引线自动连接 `(b)` / `(c)` 局部放大面板，各面板自带独立比例尺（合成数据）。* | *同一排版内集成专题地图、线性回归散点图（`y=2x+1, R²=0.83`）、KDE 小提琴图与直方图（合成数据）。* |

> *合规与演示说明：以上图像仅作制图管线技术展示；局部区域专题示范图未含完整国家底图，公开出版中国范围地图须严格使用标准底图并完成审图（`CHINA_MAP_COMPLIANCE`）；多尺度详图与统计看板示例基于合成数据生成。*

---

## 核心特性

- **17 个高内聚 MCP 工具，拒绝工具爆炸**：对外严格保持 17 个标准工具，同时提供 `search_qgis_algorithms` 与 `run_qgis_algorithm`（含 `gismap:analysis`、`gismap:workflow`、`gismap:batch`）承接全部长尾算法与多步流水线。
- **双进程隔离与洁净协议通道**：MCP Server 运行在独立 Python `.venv` 中，PyQGIS Worker 运行在 QGIS 自带 Python 环境中（`QT_QPA_PLATFORM=offscreen`）；通过复制 stdout 文件描述符传输 JSON-RPC 帧，防止 Qt/GDAL 输出污染 MCP 通信。
- **默认防呆与数据安全护栏**：严禁覆盖输入源数据（`OUTPUT_OVERLAPS_INPUT`）；距离/缓冲区/核密度分析默认拒绝经纬度地理坐标系（除非显式 `auto_reproject=True`，中国区域自动推荐 CGCS2000 3°/6° 高斯-克吕格分带）；自动修复无效几何；`.qgz` 工程保持相对路径。
- **出版级制图与自动审图闭环**：内置 23 套色带（含 6 套 Crameri 色盲友好科学配色）、34 套期刊与对比模板、支持文字可检索与嵌入字体的中文矢量 PDF，以及基于页面空间的 `layout_review` 碰撞/越界检查与受限自动修复。
- **6 个领域 Skills + 规则包**：随 `plugin/` 一同分发空间分析 SOP、期刊规范、中国制图标准与视觉审图指令，让 AI 客户端开箱即懂 GIS 规范。

---

## 产品化能力演进（Phase 8.5 – Phase 11）

自 `0.7.x` 以来的全部新能力均收敛在原有 **17 个 MCP 工具**背后，不改变工具清单与协议契约：

| 阶段 | 核心能力 | 公开入口与关键输出 |
| :--- | :--- | :--- |
| **Phase 8.5** | 页面空间 `layout_review`（碰撞、越界、丢标检测）及最多 2 轮带回归保护的版面微调 | `create_map_layout`、`export_map`（`layout_review`、`review_required`） |
| **Phase 9.0** | 根据数据长宽比与图例密度自动规划 `preset="auto"`；0.8.1 修复单图图例优先内置空域避让 | `create_map_layout(..., preset="auto")` |
| **Phase 9.5** | 离线参考图版式测量与置信度门控（低置信/歧义时安全回退） | `quality_loop.reference_layout`、`design`、`visual_feedback` |
| **Phase 10** | 2/3/4/6 面板学术拼图与确定性多页论文批量出图（跨页连续编号、同组共色阶） | `quality_loop.paper`、`panel_layers`、`manifest.json`、`consistency.json` |
| **Phase 11** | 中英文意图驱动的有界空间分析流水线（规划 → 执行 → 量化 QA → 中文报告/审计 → 可选出图） | `run_qgis_algorithm(algorithm_id="gismap:analysis")` |

### 示例：意图驱动空间分析（`gismap:analysis`）

传入 `"execute": false` 可进行零写盘的只规划预检；实际执行时必须提供已存在且为空的绝对路径 `output_dir`：

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": ["D:/data/points.geojson", "D:/data/study.geojson"],
    "output_dir": "D:/work/analysis_run_001",
    "make_map": true
  }
}
```

`gismap:analysis` 会校验输入不可变性、强制米制投影，并在 `output_dir` 内输出量化质检结论 `quality.verdict`、中文报告 `analysis_report.md`、完整指纹审计 `analysis_audit.json` 与可选 `.qgz` 成图。涉及中国范围时自动保留 `CHINA_MAP_COMPLIANCE` 提示并置 `review_required=true` 提醒人工审图。

### 0.9.0 新增能力

- **纯统计矢量字段语义画像（`field_semantics` / `field_semantics_rules`）**：支持 15 类语义角色（`identifier`、`code`、`constant`、`empty`、`sequence`、`numeric_text`、`error`、`geographic_measure`、`total`、`density`、`ratio`、`change`、`continuous`、`category`、`text`）及单位分组，零几何扫描。默认 `field_profile="auto"` 对大图层（`feature_count > 5000`）自动采用代表性抽样，需精确全量统计时可显式传入 `field_profile="full"`（见 [字段语义画像指南](docs/guides/field-semantics.md)）。
- **智能图层探查 `inspect_layer`（`field_profile`、`request`、`style_suggestions`）**：新增可选 `field_profile`（`"auto"` / `"none"` / `"sample"` / `"full"`）与制图意图 `request`，输出结构化 `field_profile` 与可直接传入 `style_layer` 的 `style_suggestions`（含 `recommended_fields`、`ignored_fields`、`warnings`、`styles`）。当传入 `sample_limit=0` 时，不回传任何原始样例行（`sample_rows=[]`），但 `field_profile` 仍保留聚合汇总值（如极值与计数），若需跳过统计画像可设 `field_profile="none"`（见 [智能图层探查指南](docs/guides/smart-inspect.md)）。
- **`recipe="auto"` 语义选型、风险提示与原生 3×3 双变量图例（`style_prediction`、`bivariate_legend`）**：自动制图按置信度门控与安全降权规则筛选字段，拒绝强转编码、标识、数字文本或未投影地理面积，低置信/歧义时返回 `warnings`、`ignored_fields` 与 `MAP_INPUT_REQUIRED`；9 规则双变量专题自动渲染为原生矢量 3×3 矩阵图例（`bivariate_spec.py` / `bivariate_legend.py`）。由于矩阵图例为静态布局图元，在 QGIS 中手工更改双变量符号颜色或分级断点后须通过 `create_map_layout` 重建布局（见 [智能样式预测指南](docs/guides/style-prediction.md)）。

### 0.8.2 已上线能力

- **中文与中英混合算法检索（`search_qgis_algorithms`）**：提供 76 条中文 GIS 意图的离线同义词索引与按实装实时判定的可用性分级（`direct` / `workflow` / `filtered_out` / `related_only` / `missing_provider`），缺失能力不捏造推荐（见 [中文检索指南](docs/guides/chinese-search.md)）。
- **统一样式校验与发散/比值色带约束**：`style_layer` 与 `create_map_layout` 内嵌 `style` 共用参数校验（`UNKNOWN_PARAMETER`、`UNKNOWN_FIELD`、`GEOMETRY_MISMATCH`），支持 `semantics`/`center` 语义锚定、`PALETTE_SEMANTIC_CONFLICT` 拦截与 `override_warnings`/`strict` 控制（见 [智能样式指南](docs/guides/smart-styling.md)）。
- **中文图例数值格式（万/亿）与极小面尺度描边**：`"number_format": "zh"` 在分级与连续色标图例中统一量级并防止相邻断点文本重复；可选 `tiny_polygon_stroke` 基于 `@map_scale` 与物理毫米表达式增强极小面边界而不改动源几何（见 [智能样式指南](docs/guides/smart-styling.md)）。
- **Skill 三层按需加载与上下文预算管理**：精简 `plugin/rules/AGENTS.md` 与六个 `SKILL.md` 入口，将长参数与案例下沉至 `references/*.md` 并补充链接可达性与预算回归测试（见 [Skill 预算指南](docs/guides/skill-budget.md)）。

---

## 快速开始（Windows x64）

**前置要求**：
- Windows 11 / 10 x64，已安装 **Python 3.10+**（已验证 **CPython 3.12.14**）
- 本地已安装 **QGIS 3.28+**（已验证 **QGIS 3.44.15-Solothurn**）。**严禁**在项目 `.venv` 中 `pip install qgis`，也**不要**把 GISMap 安装到 QGIS 自带 Python 中。

### 1. 安装 MCP Server

**方式 A — 从 0.9.0 发布包安装（推荐最终用户）：**

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install gismap_mcp-0.9.0-py3-none-any.whl
.venv\Scripts\python.exe -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

**方式 B — 从本地源码仓库可编辑安装（适合开发者）：**

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

GISMap 会自动探测标准 Windows QGIS 与 OSGeo4W 安装目录；如安装在自定义路径，可将 `GISMAP_QGIS_ROOT` 指向安装根目录（或 `bin` / `apps\qgis-ltr`）。

> **macOS / Linux 说明**：代码与 CI 中已包含跨平台探测逻辑（`python3 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]"`），但 **0.8.1** 版本仅在 Windows x64 + QGIS 3.44.15 下完成完整实机验收，其他平台与版本将在后续更新跟进。

### 2. 验证本地 QGIS 环境

确认环境探测能够找到本地 QGIS：

```powershell
.venv\Scripts\python.exe -c "from gismap_mcp.qgis_env import find_qgis; print(find_qgis())"
```

接入 AI 客户端后，请先调用一次 `check_qgis_environment`。在正常的 Windows + QGIS 3.44.15 环境下会返回 `qgis_version`、`gdal_version`、`proj_version`、`440` 个 Processing 算法、`chinese_fonts_available=true`（`Microsoft YaHei`、`SimHei`、`SimSun`）以及 `health.status="ok"`（`16/16` 项检查全部通过）。

### 3. 接入 AI 客户端

将客户端配置指向虚拟环境中的 `gismap-mcp.exe`（保留 `PYTHONUTF8=1` 以保护中文路径与标注）：

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/Scripts/gismap-mcp.exe",
      "args": [],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

首次启动 Worker 会初始化 PyQGIS 与 Qt offscreen 渲染管线，建议将超时限制严格的客户端（例如 Codex CLI）启动超时设置为 `startup_timeout_sec = 60` 以上。**Codex CLI、Claude Code、Claude Desktop、Cursor、Antigravity、DSH** 的完整配置模板及升级/回退步骤请见 [docs/client-setup.md](docs/client-setup.md)。

### 4. 运行可复现案例库与出图画廊

使用内置合成数据通过公开 17 个 MCP 工具完整跑通端到端流程（无需外部数据）：

```powershell
.venv\Scripts\python.exe scripts/phase12_examples.py --cases all --dpi 150
```

命令会在 `output_demo/phase12_examples/run_NNN/` 下依次运行 `env`（环境与客户端只读审计）、`plan`（`execute=false` 只规划）、`analysis`（真实执行 + QA + 中文报告/审计，可加 `--make-map` 出图）以及 `batch`（5 期合成 NDVI 自动分页出 2 页、连续编号 `(a)`–`(e)`）。详见 [Phase 12 操作手册案例库章节](docs/phase12-guide.md#5-案例库)。

也可一键生成三组学术期刊示范图（`elsevier_double_dem_cities`、`elsevier_compare_2x1`、`cn_journal_double`）：

```powershell
.venv\Scripts\python.exe scripts/render_journal_gallery.py --out-dir output_demo/gallery
```

### 5. 可选：桌面实时联动模式（预览 / 后续适配）

| `GISMAP_BACKEND` | 执行后端 | 行为说明 |
| :--- | :--- | :--- |
| `headless` *（默认）* | 独立 PyQGIS Worker | 无需打开 QGIS 桌面窗口；`0.8.1` 已完整验收。 |
| `auto` | 优先桌面桥接，不可用回退无头 | QGIS 已开且启用插件时直接同步画布，否则自动回退 headless。 |
| `desktop` / `desktop-live` | 已打开的 QGIS + 桥接插件 | 强制要求桌面桥接，QGIS 未开时返回 `BRIDGE_*` 结构化错误。 |

> 说明：QGIS 桌面桥接实时 GUI 联动未列入 `0.8.1` Windows 无头发布范围（兼容性构建器仍保留 `gismap-desktop-bridge-0.1.0.zip`），协议与插件安装说明见 [docs/desktop-bridge.md](docs/desktop-bridge.md) 与 [qgis_desktop_plugin/README.md](qgis_desktop_plugin/README.md)。

---

## 17 个 MCP 工具速查

| # | 工具名 | 功能说明 |
| ---: | :--- | :--- |
| 1 | `check_qgis_environment` | 返回 QGIS/GDAL/PROJ 版本、Processing 算法数、中文字体及 16 项运行时诊断。 |
| 2 | `inspect_layer` | 只读探查矢量/栅格元数据：几何/波段、字段、前 5 行抽样、范围、CRS、无效几何数、编码及 CGCS2000 建议，并支持矢量 `field_profile`（`auto`/`none`/`sample`/`full`）、`request` 与 `style_suggestions`。 |
| 3 | `reproject_layer` | 矢量/栅格重投影；`auto_cgcs2000` 自动计算 3°/6° 高斯-克吕格分带。 |
| 4 | `fix_geometries` | 调用 `native:fixgeometries` 修复无效几何并报告修复前后数量。 |
| 5 | `buffer_layer` | 米级缓冲区（内置地理坐标系拦截与 `auto_reproject` 保护，支持融合）。 |
| 6 | `clip_layer` | 矢量或栅格裁剪，自动对齐掩膜 CRS 并修复无效几何。 |
| 7 | `overlay_layers` | 矢量叠加：`intersection`、`union`、`difference`、`dissolve`。 |
| 8 | `spatial_join` | 按空间位置连接属性，支持多种几何谓词。 |
| 9 | `kernel_density` | 米制核密度估计（KDE），内置地理坐标系拦截。 |
| 10 | `zonal_statistics` | 面域栅格分区统计（`count`、`sum`、`mean`、`median`、`std`、`min`、`max` 等）。 |
| 11 | `raster_calculator` | 向量化 / QGIS 栅格代数计算。 |
| 12 | `search_qgis_algorithms` | 检索本地 Processing 算法库（含 `gismap:analysis`、`gismap:workflow`、`gismap:batch`）及参数 Schema。 |
| 13 | `run_qgis_algorithm` | 通用算法兜底入口；同时支持 `gismap:analysis`、`gismap:workflow`（零落盘内存 DAG）、`gismap:batch`、`gismap:preferences`。 |
| 14 | `list_cartography_presets` | 查询内置及用户自定义的色带、版面预设、`.qpt` 模板、配方与偏好设置。 |
| 15 | `style_layer` | 单一/分类/分级/热力/伪彩色/调色板/RGB 符号化，支持中文标注避让与 `.qml` 导出。 |
| 16 | `create_map_layout` | 生成可编辑 `.qgz` + `.qpt`（图例、指北针、比例尺、经纬网、`auto` 自适应、多面板/分页及 `layout_review`）。 |
| 17 | `export_map` | 按指定 DPI 导出 PNG/TIFF/PDF/SVG（默认保留 PDF 可选文字与字体嵌入），附带空白/溢出检测与 `layout_review`。 |

---

## 6 个领域 Skills

客户端插件包位于 `plugin/`（清单见 [plugin/plugin.json](plugin/plugin.json)，常驻全局规则见 [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md)）：

| Skill | 适用场景 |
| :--- | :--- |
| `gis-spatial-analysis` | `Inspect -> CRS guard -> auto-fix -> process -> verify` 标准分析 SOP 与 `gismap:analysis` 规范。 |
| `gis-cartography-layout` | 通用专题制图、用户自定义预设（`~/.gismap/presets/`、`GISMAP_PRESETS_DIR`）、`.qpt` 复用与 `layout_review`。 |
| `gis-journal-nature-science` | Nature（`89 / 120 / 183 mm`）与 Science 栏宽、`5–7 pt` 无衬线字体、面板大小写规范与矢量 PDF。 |
| `gis-journal-elsevier-agu` | Elsevier（`90 / 140 / 190 mm`）、AGU（`95 / 190 mm`）、Crameri 科学配色与时空多图对比。 |
| `gis-china-standards` | 中文核心期刊（`80 / 165 mm`）、CGCS2000 3°/6° 分带、中文字体、GB18030 Shapefile 与 `CHINA_MAP_COMPLIANCE` 合规提示。 |
| `gis-multimodal-critique` | 导出 PNG → 视觉审图 → 7 项制图准则检查 → 受控迭代重出。 |

---

## 专题制图：色带、期刊预设与自定义扩展

### 内置色带（共 23 套）

包含 `viridis`、`cividis`、`plasma`、`magma`、`inferno`、`okabe_ito`、ColorBrewer 系列、地形色带、`lulc_standard` 以及 6 套 17 阶感知均匀、色盲友好的 **Fabio Crameri Scientific Colour Maps**：

| 色带名 | 类型 | 典型用途 |
| :--- | :--- | :--- |
| `crameri_batlow` | 顺序 | 通用彩虹替代色带、DEM 高程/地形 |
| `crameri_roma` | 发散 | 距平场、海陆地形 |
| `crameri_vik` | 发散 | 蓝–白–红变化检测图 |
| `crameri_lajolla` | 顺序 | 暖色调密度/热度 |
| `crameri_oslo` | 顺序 | 海洋/水文蓝色系 |
| `crameri_bamako` | 顺序 | 植被/地表覆盖 |
| `lulc_standard` | 定性 | 土地利用/覆被分类 |

### 内置期刊版面预设（共 34 套）

| 系列 | 常用预设 | 宽度 (mm) | DPI |
| :--- | :--- | :--- | :--- |
| **通用 A4** | `standard_a4_landscape`、`standard_a4_portrait`、`compare_2x1`、`compare_2x2` | `297` / `210` | `300` |
| **Nature** | `nature_single`、`nature_1_5col`、`nature_double` | `89` / `120` / `183` | `300`, `600` |
| **Science** | `science_single`、`science_double` | `55` / `120` | `300`, `600` |
| **IEEE** | `ieee_single`、`ieee_double` | `88.9` / `181.9` | `300` |
| **Elsevier** | `elsevier_single`、`elsevier_1_5col`、`elsevier_double`、`elsevier_compare_2x1`、`elsevier_compare_2x1_portrait` | `90` / `140` / `190` | `300`, `500` |
| **AGU** | `agu_single`、`agu_double`、`agu_compare_2x2` | `95` / `190` | `300`, `600` |
| **中文核心** | `cn_journal_single`、`cn_journal_double`、`cn_journal_double_portrait`、`cn_journal_compare_2x1`、`cn_journal_compare_2x1_portrait` | `80` / `165` | `300`, `600` |
| **自动 / 图集** | `journal_compact`、`journal_study_area`、`journal_series_2/3/4/6`、`journal_statistics`、`atlas_detail_2`、`atlas_compare_2x2` | `89`–`182` | `600` / 自动 |

多面板布局支持按面板独立绑定图层（通过图层上的 `panel=0` / `panel="a"` 或参数 `panel_layers=[[0], [1]]`），底层调用 `setKeepLayerSet(True)` 确保各子图严格隔离：

```python
create_map_layout(
    layers=[
        {"path": "a.geojson", "name": "Batlow", "panel": 0, "style": {...}},
        {"path": "b.geojson", "name": "Vik", "panel": 1, "style": {...}},
    ],
    preset="elsevier_compare_2x1",
    project_path="compare.qgz",
)
```

### 自定义预设

可在 `GISMAP_PRESETS_DIR`（优先）或 `~/.gismap/presets/` 下放置个人或课题组预设（同名自动覆盖内置预设）：

```text
~/.gismap/presets/
  palettes.json          # {"palettes": {"my_ramp": {...}}}
  layout_presets.json    # {"presets": {"lab_a3": {...}}}
  my_lab.qpt             # 可复用 QGIS 打印布局模板
```

修改 `GISMAP_PRESETS_DIR` 后请重启 MCP 客户端（Worker 在启动时快照环境变量）。

---

## 架构约定与开发验证

- **双进程隔离**：MCP Server 运行在标准 `.venv`，PyQGIS Worker 运行在 QGIS 自带 Python。
- **统一后端抽象**：`HeadlessWorkerBackend`、`DesktopBridgeBackend` 与 `auto` 均实现 `QGISBackend.execute()`。
- **踩坑记录与扩展规范**：修改 Worker 或 PyQGIS 代码前，请先阅读 [agent.md](agent.md) 与 [工程问题记录](docs/history/engineering-log.md)。

```powershell
# 代码风格与源码预算检查（UTF-8 无 BOM、LF、单文件 <= 1000 行、函数长度预算）
.venv\Scripts\python.exe -m ruff check src tests qgis_desktop_plugin scripts
.venv\Scripts\python.exe scripts/check_hygiene.py

# 非集成单测与契约测试（951 通过，3 项 Windows 平台跳过）
.venv\Scripts\python.exe -m pytest -m "not integration" -q

# 本地 Windows PyQGIS 集成测试（153 通过，基于 QGIS 3.44.15）
.venv\Scripts\python.exe -m pytest -m integration -q
```

可复现发布包构建与核验：

```powershell
# Windows 0.9.0 三件套发布构建（wheel、sdist、客户端插件 ZIP）
.venv\Scripts\python.exe scripts/phase125_release.py --out output_demo/0.9.0/release

# 四件套兼容构建 + 归档校验 + 仓库外干净虚拟环境 MCP stdio 实测
.venv\Scripts\python.exe scripts/phase12_release.py build --out-dir output_demo/phase12/release
.venv\Scripts\python.exe scripts/phase12_release.py validate --out-dir output_demo/phase12/release
.venv\Scripts\python.exe scripts/phase12_release.py verify --out-dir output_demo/phase12/release
```

所有进入 wheel/sdist 的运行模块与资源均在 [scripts/release_inputs.py](scripts/release_inputs.py) 中通过白名单严格管理。

---

## 文档导航

- **入门与运维**：[Phase 12 中文操作手册](docs/phase12-guide.md) · [客户端配置与升级回退](docs/client-setup.md) · [运行时诊断说明](docs/phase12-runtime.md) · [合成图示例清单](docs/synthetic-maps.md)
- **0.9.0 与 Windows 历史验收证据**：[0.9.0 验收文档](docs/acceptance-0.9.0.md) · [0.8.2 验收文档](docs/acceptance-0.8.2.md) · [本地构建与验收说明](docs/phase12-release.md) · [0.8.1/0.8.0 历史基线](docs/phase125-acceptance.md) · [五阶段安装与回退记录](docs/phase125-install.md) · [长株潭复杂成图验收](docs/phase125-maps.md) · [长株潭稳定性压测](docs/phase125-stress.md)
- **0.9.0 与 0.8.2 特性指南**：[字段语义画像](docs/guides/field-semantics.md) · [智能图层探查](docs/guides/smart-inspect.md) · [智能样式预测](docs/guides/style-prediction.md) · [中文算法检索](docs/guides/chinese-search.md) · [智能样式、中文图例与极小面描边](docs/guides/smart-styling.md) · [Skill 分层与上下文预算](docs/guides/skill-budget.md)
- **Phase 7–11 能力指南**：[空间分析（`gismap:analysis`）](docs/guides/phase11-analysis.md) · [分析交付与 QA](docs/guides/phase11-delivery.md) · [多页批量成图](docs/guides/phase10-batch.md) · [多面板排版](docs/guides/phase10-layout.md) · [自适应布局（`auto`）](docs/guides/phase90-layout.md) · [参考图测量](docs/guides/phase95-reference.md) · [自动审图（`8.5`）](docs/guides/phase85-review.md)
- **制图与计算专题**：[符号化](docs/guides/phase7-styling.md) · [计算引擎](docs/guides/phase8-compute.md) · [印前检查](docs/guides/phase8-prepress.md) · [参考索引](docs/guides/phase8-reference.md) · [视觉复核](docs/guides/phase8-review.md) · [地图统计](docs/map-statistics.md) · [栅格一致性](docs/raster-parity.md) · [性能基准](docs/cartography-performance.md)
- **桌面桥接与历史归档**：[Desktop Bridge 协议](docs/desktop-bridge.md) · [QGIS 桌面插件说明](qgis_desktop_plugin/README.md) · [工程踩坑记录（`ISSUE-001`–`072`）](docs/history/engineering-log.md) · [早期 PRD（归档）](docs/history/PRD.md)

---

## 开源协议

MIT.
