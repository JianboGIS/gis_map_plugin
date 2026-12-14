# GISMap 插件产品需求文档（PRD）

> **版本**：v0.1（初稿）  
> **状态**：需求确认完成，待进入架构设计与原型阶段  
> **目标形态**：AI 插件（内置 MCP Server + 领域 Skills + 可选预览 UI），二期扩展 QGIS 桌面实时桥接插件

---

## 1. 项目背景与定位

### 1.1 背景痛点
GIS 从业者、科研人员与规划分析师在 QGIS / ArcGIS Pro 中存在大量高频但繁琐的重复工作：
- **空间分析链路长**：裁剪、投影统一、缓冲区、叠加相交、空间连接、核密度、栅格分区统计等操作需要反复点选工具箱参数、处理中间临时文件与坐标系不一致报错。
- **专题制图与排版耗时**：分级设色、色盲友好配色、中文标注避让、图例/指北针/比例尺/经纬网布局、学术期刊栏宽与高 DPI 导出每次都要手动微调。
- **跨平台/环境配置门槛高**：开源社区工具往往需要手工配置 GDAL/PyQGIS 环境变量，普通 GIS 用户难以开箱即用。

### 1.2 产品定位
打造一款面向 GIS 从业者与开源社区的 **GISMap AI 插件**，让用户在 Antigravity / Claude / Cursor 等 AI 客户端中，通过自然语言直接驱动本地 **QGIS 引擎（PyQGIS / `qgis_process`）** 完成**空间分析**与**出版级专题制图**，并输出**可继续在 QGIS 中打开编辑的 `.qgz` 工程与高清成图（PNG / PDF / SVG）**。

---

## 2. 架构选型结论：MCP 还是插件？

**结论：不要二选一，采用「插件打包分发 + MCP 协议提供工具能力 + Skills 注入 GIS 领域知识」的分层架构。**

| 层次 | 载体 | 职责 | 解决什么问题 |
| :--- | :--- | :--- | :--- |
| **能力层（Core）** | **Python MCP Server** | 暴露标准化的原子工具（环境检测、图层探查、空间分析、符号化、布局出图、工程读写），底层调用本地 QGIS（PyQGIS / `qgis_process`） | 跨 AI 客户端复用（Antigravity、Claude Desktop、Cursor 等），把不确定的代码生成收敛为确定的工具调用 |
| **知识与分发层（Plugin）** | **AI 插件包**（封装 MCP + Skills + Rules） | 提供一键安装体验；内置 GIS 领域 Skills（空间分析 SOP、专题制图美学与排版规范、CGCS2000/高斯分带规则、期刊出图参数、常见报错自愈） | 仅靠裸 MCP，AI 不懂制图规范、容易选错坐标系或配色翻车；插件把工具和专业工作流打包成开箱即用的整体 |
| **预览与交互层（可选）** | **MCP App / 预览面板** | 在对话或侧边栏内展示导出成图预览、图层元数据摘要与属性表抽样 | 让用户不离开对话即可检查出图效果并迭代微调 |
| **桌面联动层（Phase 2）** | **轻量 QGIS 桌面插件**（本地 RPC Bridge） | 在用户打开的 QGIS 桌面端监听本地端口，接收同一个 MCP Server 的指令，实时刷新画布与布局 | 满足「边对话边在 QGIS 里交互操作」的高级场景 |

### 为什么不是纯 QGIS 插件？
- 纯 QGIS 桌面插件需要自建 AI 对话框、LLM 鉴权、上下文管理、文件读写与多步 Agent 编排，开发和维护成本极高，且无法复用用户在 Antigravity / Cursor / Claude 中已有的模型与工作流。
- 采用 **AI 插件 + MCP（Headless 优先，二期加 QGIS 桥接）**，首期安装门槛最低、跨客户端通用性最强，且产出的 `.qgz` 与 `.qpt` 仍可随时在 QGIS 桌面端无缝接管。

---

## 3. 目标用户与使用场景

### 3.1 目标用户
1. **GIS 工程师 / 规划与自然资源从业者**：高频处理 SHP/GPKG/GeoJSON/GeoTIFF，熟悉 CGCS2000 与出图规范，需要批量空间分析与标准化出图。
2. **高校科研人员 / 研究生**：需要为论文、报告快速制作高 DPI、期刊栏宽适配、色盲友好配色的专题地图，并保留可复现脚本与工程文件。
3. **开源社区用户**：希望低门槛安装，在本地 Windows（后续兼容 macOS/Linux）环境下开箱即用。

### 3.2 典型端到端场景
1. **空间分析 + 自动出图**：用户提供区县边界 `.gpkg` 与 POI `.csv`/`.shp`，说“统一转到 CGCS2000 3度带，做 1km 缓冲区并与人口栅格做分区统计，出一张适合双栏论文的 300 DPI 分级设色图”。AI 自动完成投影统一、分析、配色排版，输出 `analysis.qgz`、`map.png`、`map.pdf` 及统计表。
2. **学术论文配图美化**：用户已有分析结果图层，要求“按 Nature 单栏（89mm）尺寸排版，使用 Viridis 色盲友好色带，加比例尺、指北针、经纬网和清晰中文标注，导出矢量 PDF 和 600 DPI PNG”。
3. **既有工程二次微调**：AI 输出的 `.qgz` 和 `.qpt` 布局模板可直接在本地 QGIS 中打开，用户手动微调局部标注或图例后再次导出。

---

## 4. 功能需求（Functional Requirements）

### 4.1 Phase 1（MVP：无头模式 Headless）

#### 模块 A：QGIS 环境自动发现与健康检查
- **自动探测本地 QGIS**：Windows 下按固定优先级发现安装：
  1. 环境变量 `GISMAP_QGIS_ROOT`（可直接指向 QGIS 安装根目录，亦可指向 `bin` / `apps` / `apps\qgis-ltr`，程序会自动归一化）；
  2. Windows Registry（`HKLM/HKCU\SOFTWARE\QGIS`、OSGeo4W 安装项、Uninstall 的 `InstallLocation` / `DisplayIcon`、App Paths 等）；
  3. 固定盘符扫描 `C:`-`Z:`：搜索各盘根目录及 `Program Files` / `Program Files (x86)` 下的 `*QGIS*`、`OSGeo4W64`、`OSGeo4W`。
  发现后解析 LTR 优先的 `python-qgis-ltr.bat` / `python-qgis.bat`、`qgis_process-qgis-ltr.bat` / `qgis_process-qgis.bat`、`apps\qgis-ltr` / `apps\qgis`，并构建无头子进程环境（`QT_QPA_PLATFORM=offscreen`、`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8` 及 GDAL/PROJ/Qt 路径）。同时支持用户手动指定路径配置；架构上抽象 OS 适配层，便于后续兼容 macOS（`/Applications/QGIS.app`）与 Linux（`/usr`）。
- **标准独立 MCP Python 包**：`gismap-mcp` 是可独立安装的 Python 包（`pip install` / 控制台脚本 `gismap-mcp`，stdio MCP 传输），不依赖任何特定 AI 客户端。它可被 Antigravity、Codex、DSH、Claude（Claude Desktop / Claude Code）、Cursor 等标准 MCP 客户端直接配置使用。
- **无头子进程隔离运行**：MCP Server 主进程使用标准 Python 环境运行（保证 `mcp` SDK 依赖干净、不污染 QGIS 自带 Python），通过**独立 PyQGIS Worker 子进程**（加载 QGIS `python-qgis-ltr.bat` / `python-qgis.bat` 环境）或 `qgis_process` 执行地理计算与出图，彻底规避 Windows DLL 冲突与 Qt 事件循环崩溃。
- **环境诊断工具**：提供 `check_qgis_environment` 工具，返回 QGIS 版本、GDAL/PROJ 版本、可用 Processing 算法数、中文字体可用性及缺失修复建议。

#### 模块 B：数据探查与坐标系治理
- **图层元数据检查（`inspect_layer`）**：支持 `.shp`、`.gpkg`、`.geojson`、`.kml`、`.gdb`（只读优先）、`.tif`/`.tiff`、`.csv`；返回几何类型、要素数、字段名与类型、属性前 N 行抽样、边界范围（BBox）、CRS（EPSG/WKT）、是否存在无效几何或编码问题（如 SHP 的 GBK/UTF-8 乱码）。
- **坐标系识别与转换（`reproject_layer`）**：
  - 支持常见 EPSG 互转（WGS84 `EPSG:4326`、Web Mercator `EPSG:3857`、CGCS2000 地理坐标 `EPSG:4490`）。
  - **中国区域智能分带推荐**：根据数据中心经度自动推荐 CGCS2000 高斯-克吕格 3 度带（`EPSG:4513–4554`）或 6 度带（`EPSG:4491–4512`），并在距离/面积/缓冲区计算前强制提示或自动转为投影坐标系，避免在经纬度下误算米级缓冲。

#### 模块 C：空间分析与地理处理
封装高频且参数清晰的专用工具，同时提供通用 Processing 兜底工具：
1. **矢量预处理与几何操作**：
   - 修复无效几何（`fix_geometries`）
   - 裁剪（`clip`）、按范围裁剪
   - 缓冲区（`buffer`，自动检查投影单位）
   - 叠加分析：相交（`intersection`）、合并（`union`）、擦除（`difference`）、融合（`dissolve`）
   - 属性连接与空间连接（`spatial_join`）
2. **空间统计与栅格分析**：
   - 核密度估计（`heatmap_kde`）
   - 栅格按掩膜裁剪（`clip_raster_by_mask`）
   - 栅格计算器（`raster_calculator`）
   - 分区统计（`zonal_statistics`：均值、总和、最大、最小、标准差等）
3. **通用 QGIS Processing 扩展（`run_qgis_algorithm` + `search_qgis_algorithms`）**：
   - 允许 AI 搜索本地 QGIS Processing 工具箱中的任意算法（含 GDAL/GRASS/SAGA/Native），查看参数 Schema 后调用执行，覆盖长尾空间分析需求。

#### 模块 D：专题制图、样式与排版出图
1. **符号化与配色（`style_layer`）**：
   - 单一符号（Single Symbol）、分类渲染（Categorized）、分级设色（Graduated：自然断点 Jenks、等间隔、分位数、自定义断点）、热力图渲染（Heatmap）。
   - 内置**出版级/色盲友好色带**（ColorBrewer、Viridis、Cividis、Plasma、科学配色方案）与通用专题色板。
   - **中文标注配置**：自动检测系统已安装中文字体（微软雅黑、思源黑体、宋体等），支持标注字段、字号、白色光晕（Buffer）、防重叠避让配置。
2. **制图模板与打印布局（`create_map_layout` / `export_map`）**：
   - **通用专题模板**：单图幅标准布局、多图幅对比布局（2x1 / 2x2）；自动配置图名、图例（仅显示当前可见图层并清理冗余字段名）、指北针、比例尺（自动匹配合理刻度）、经纬网/公里网边框与注记。
   - **学术论文/报告出版预设**：
     - 预设栏宽尺寸（如 Nature/Science 单栏 89mm、1.5 栏 120–140mm、双栏 183mm，A4 竖版/横版等）。
     - 支持高 DPI 光栅导出（300 / 600 DPI PNG/TIFF）与可编辑矢量导出（PDF / SVG）。
   - **中国区域制图合规提示**：
     - 当制图范围涉及中国国家级/省级行政边界或底图时，通过 Skill 与工具元数据提示用户使用自然资源部标准地图底图、注意审图号与完整疆域（如南海诸岛附图、台湾岛、藏南、阿克赛钦等）合规核查，不自行捏造不合规国界线。
3. **可编辑工程交付**：
   - 每次分析与制图流程均生成结构化的工作目录，保存可直接在 QGIS 中打开的 **`.qgz` 工程文件**（采用相对路径引用数据）与 **`.qpt` 打印布局模板**，同时输出导出图片预览路径，供 AI 视觉自检（检查标注重叠、图例裁切、配色对比度）。

#### 模块 E：领域 Skills（随插件一起交付）
- `gis-spatial-analysis`：空间分析前置检查（CRS 校验、几何有效性修复、中间产物管理、结果核验）。
- `gis-cartography-layout`：专题制图视觉规范、配色选择指南、论文栏宽与 DPI 规范、出图后自动视觉审查与迭代修复流程。
- `gis-china-standards`：CGCS2000 投影分带速查、SHP 中文编码处理、中国标准地图合规底图提醒。

---

### 4.2 Phase 2（演进规划：桌面实时联动与增强）
1. **QGIS Desktop Bridge 插件**：轻量 QGIS 插件（PyQGIS），在桌面端启动本地 `127.0.0.1` RPC 服务，支持实时同步图层、缩放至要素、刷新画布、交互式调整布局。
2. **双模式无缝切换**：MCP Server 通过配置或工具参数在 `headless` 与 `desktop-live` 模式之间切换，对外工具契约保持一致。
3. **跨平台完整适配**：完善 macOS 与 Linux 下的 QGIS 探测、字体回退与 CI 自动化测试。
4. **交互式地图预览 UI（MCP App）**：在 AI 客户端内嵌轻量地图预览与属性表查看器。
5. **批量工作流导出**：将一次成功的对话分析链路一键导出为独立可复现的 Python（PyQGIS）脚本或 QGIS Model（`.model3`）。

---

## 5. 非功能需求（Non-Functional Requirements）

1. **安装与上手门槛低**：
   - 用户只需本地已安装标准版 QGIS（建议 3.28+ LTR 或 3.34+ LTR）与插件本身；通过 `uv` / 标准 Python 包管理自动拉起 MCP Server，零手工配置环境变量。
2. **安全性与数据隐私**：
   - 所有地理数据均在用户本地处理，不上传外部服务器；
   - 文件读写限定在工作区目录或用户明确授权的路径，禁止覆盖原始输入数据（默认输出到独立输出目录，采用非破坏性流水线）。
3. **稳定性与可观测性**：
   - 长耗时地理处理任务具备超时控制与结构化错误返回（明确区分“环境缺失”、“输入数据/CRS 错误”、“算法参数错误”、“Qt/渲染异常”）。
   - 每次执行记录可追溯的日志与命令参数，便于排障和复现。
4. **性能**：
   - 无头 Worker 支持常驻或池化复用（避免每次工具调用都冷启动一次 `QgsApplication.initQgis()` 导致 3–5 秒延迟）。

---

## 6. 建议的技术架构与目录规划

### 6.1 可扩展性核心约束（M1 必须守住的设计边界）
1. **统一 `QGISBackend` 抽象层**：`server.py` 只依赖统一的 `QGISBackend.execute(action, params)` 接口，不直接耦合子进程或 PyQGIS 细节。M1 实现 `HeadlessWorkerBackend`，Phase 2 新增 `DesktopBridgeBackend` 时对外工具契约与 Skills 零破坏。
2. **数据与配置驱动**：期刊栏宽预设、色盲友好色带、CGCS2000 分带映射、`.qpt` 打印布局模板全部抽离为外部配置/模板文件，新增制图样式与行业规范无需修改核心代码。
3. **控制 MCP 工具粒度（防工具爆炸）**：对外暴露的 MCP 工具数量控制在 **15–25 个高频核心工具 + 1 个通用 `run_qgis_algorithm` 兜底**，长尾能力通过通用算法接口与领域 Skills 编排实现，保证 LLM 上下文轻量与调用准确率。

### 6.2 目录规划
```text
gis_map_plugin/
├── docs/
│   └── PRD.md                  # 本需求文档
├── agent.md                    # 开发踩坑与经验防复发手册
├── pyproject.toml              # Python 项目与依赖配置（MCP Server 端）
├── src/
│   └── gismap_mcp/
│       ├── server.py           # MCP Server 入口与工具注册（仅调用 QGISBackend）
│       ├── backends/           # 执行后端抽象（HeadlessWorkerBackend / 未来 DesktopBridgeBackend）
│       ├── qgis_env.py         # 跨平台 QGIS 路径探测与环境构建（优先 Windows）
│       ├── qgis_worker/        # 运行在 QGIS Python 环境中的无头执行器
│       │   ├── runner.py       # QgsApplication 生命周期与 JSON-RPC 指令分发
│       │   ├── loader.py       # 统一图层加载器（格式/编码/URI 适配）
│       │   ├── inspect.py      # 图层探查与 CRS 分析
│       │   ├── processing.py   # 空间分析与 Processing 算法封装
│       │   ├── styling.py      # 符号化、色带与中文标注
│       │   └── layout.py       # 布局模板、论文尺寸预设与高 DPI/矢量导出
│       ├── templates/          # 外部化配置：.qpt 打印模板、期刊尺寸、色带与分带配置
│       └── utils/              # CGCS2000 分带计算、路径安全、日志
├── plugin/                     # AI 插件打包清单（MCP 配置 + Skills）
│   └── skills/
│       ├── gis-spatial-analysis/SKILL.md
│       ├── gis-cartography-layout/SKILL.md
│       └── gis-china-standards/SKILL.md
└── tests/                      # 单元测试 + 基于真实样例数据的端到端 QGIS 集成测试
```

---

## 7. 里程碑与验收标准（Milestones）

- **M1：基础骨架与环境打通（Week 1）**
  - 完成 Windows 本地 QGIS 自动探测、无头 PyQGIS Worker 进程通信与 `check_qgis_environment`、`inspect_layer` 工具。
  - **验收**：在未手动配置任何系统环境变量的 Windows 机器上，AI 可成功识别本地 QGIS 并输出样例 SHP/GPKG/GeoTIFF 的完整元数据。
- **M2：核心空间分析闭环（Week 2）**
  - 完成投影转换（含 CGCS2000 自动分带）、几何修复、裁剪、缓冲、叠加、空间连接、核密度、栅格分区统计与通用 Processing 检索调用。
  - **验收**：通过自然语言完成一条“数据检查 -> 投影统一 -> 缓冲/叠加 -> 分区统计”的多步链路，结果无几何/单位错误。
- **M3：出版级专题制图与工程交付（Week 3）**
  - 完成分层设色/分类/热力图样式、中文字体标注、通用与学术论文布局模板、`.qgz` + `.qpt` + 高清 PNG/PDF/SVG 导出。
  - **验收**：输出符合期刊单/双栏规范的 300 DPI PNG 与矢量 PDF，中文标注无乱码，图例/比例尺/指北针布局整洁，且 `.qgz` 可在桌面 QGIS 中无报错打开并继续编辑。
- **M4：插件打包、Skills 完善与社区发布准备（Week 4）**
  - 编写领域 Skills、完善 README 与一键安装指南、补充端到端自动化测试集，发布 v0.1 开源版本。
