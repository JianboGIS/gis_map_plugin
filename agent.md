# Agent 开发指南与踩坑记录（`agent.md`）

> 本文件用于指导 AI Agent 与开发者在 `gis_map_plugin` 项目中的协作规范，并**持续记录开发、测试、打包与跨环境运行中遇到的真实问题及防复发规则**。  
> **核心原则**：任何踩过的坑（环境、PyQGIS、Qt 无头渲染、编码、CRS、MCP 通信等）一旦定位并解决，必须按下方模板在工程问题记录中补充记录，后续开发与代码审查必须先核对[历史记录](docs/history/engineering-log.md)，避免重复犯错。

---

## 1. 项目核心架构约定（不可随意违背）

1. **双进程隔离原则（强制）**
   - **MCP Server 主进程**运行在标准项目虚拟环境（如 `uv` / `.venv`）中，负责 MCP 协议通信、参数校验、路径安全与任务调度。
   - **PyQGIS Worker 子进程**必须运行在本地 QGIS 自带的 Python 环境中（Windows 下经由 `OSGeo4W` / `QGIS` 的 `python-qgis*.bat` 或完整注入 `PATH` / `PYTHONPATH` / `GDAL_DATA` / `PROJ_LIB` / `QT_PLUGIN_PATH` 后启动）。
   - **严禁**在标准 Python 环境中直接 `pip install qgis` 或混用不同版本的 GDAL/PROJ DLL。
2. **非破坏性数据处理原则（强制）**
   - 严禁原地修改或覆盖用户的原始 GIS 数据文件（`.shp`、`.gpkg`、`.tif` 等）。所有中间产物与最终成果必须写入独立的输出目录，并在 `.qgz` 工程中优先使用相对路径保存。
3. **stdout 通道洁净原则（强制）**
   - MCP（stdio 模式）及主进程与 PyQGIS Worker 之间的 stdio JSON-RPC 通信依赖 `stdout` 传输协议帧。
   - **严禁**在 MCP Server 或 Worker 中向 `stdout` 打印调试日志、`print()`、Qt 警告或 GDAL 提示；所有日志必须重定向至 `stderr` 或日志文件。
4. **Backend 抽象与统一命令协议原则（强制）**
   - `server.py` 只能通过 `QGISBackend.execute(action, params)` 调用底层能力，**严禁**在 MCP 工具定义中直接操作子进程或 PyQGIS API，确保二期接入 `DesktopBridgeBackend` 时对外契约零破坏。
5. **配置驱动与防工具爆炸原则（强制）**
   - 期刊尺寸预设、色带、打印模板（`.qpt`）与投影分带表必须放在外部配置/模板文件中，禁止在业务代码里堆砌硬编码 `if/else`。
   - 对外 MCP 工具总数严格控制在 **15–25 个高频核心工具 + 1 个通用 `run_qgis_algorithm` 兜底**，不要为每个 QGIS Processing 算法单独暴露一个工具。

---

## 2. 预置高风险避坑清单（PyQGIS + Windows + Headless + MCP）

> 以下为同类 GIS/QGIS 自动化项目的已知高频雷区，开发期须提前规避。

### 2.1 Windows PyQGIS 无头模式与 Qt 渲染
- **[PIT-001] 无头环境未设置 `QT_QPA_PLATFORM=offscreen` 导致渲染崩溃或弹窗阻塞**
  - **现象**：在无 GUI 会话或后台子进程中调用 `QgsApplication([], False)` 或 `QgsLayoutExporter` 时崩溃、挂起，或导出图片空白。
  - **规则**：启动 Worker 前设置环境变量 `QT_QPA_PLATFORM=offscreen`；导出打印布局（`QgsLayoutExporter`）需要 GUI 渲染管线时，注意 `QgsApplication([], True)` 与 `offscreen` 平台的配合，并通过集成测试实测 PNG/PDF 输出非空白。
  - **3.44.15 verification (2026-12-07)**: confirmed on Windows with `QgsApplication([], True)` + `QT_QPA_PLATFORM=offscreen`; PNG/PDF/SVG exports render CJK labels, legends, scale bars and graticule annotations. See ISSUE-017/018/033. `QgsApplication([], False)` produced an empty `QFontDatabase` and blank text items, so it must not be used.
- **[PIT-002] `QgsApplication.exitQgis()` 在图层/工程引用未释放时触发 Windows 退出段错误（Access Violation）**
  - **现象**：Worker 脚本逻辑已执行完毕、文件已导出，但进程退出时返回非零退出码（如 `0xC0000005`），导致主进程误判任务失败。
  - **规则**：调用 `exitQgis()` 前必须显式清空 `QgsProject.instance().clear()` 并删除局部变量对图层/渲染器的引用；Worker 尽量以常驻服务模式运行，仅在优雅关闭时清理。
- **[PIT-003] Windows DLL 加载顺序冲突（GDAL / PROJ / Qt）**
  - **现象**：`ImportError: DLL load failed` 或 `PROJ: proj_create_from_database: Cannot find proj.db`。
  - **规则**：启动 PyQGIS Worker 时，必须完整继承或显式构造 QGIS 官方启动脚本的环境变量（`OSGEO4W_ROOT`、`QGIS_PREFIX_PATH`、`GDAL_DATA`、`PROJ_DATA` / `PROJ_LIB`、`QT_PLUGIN_PATH`、`PATH` 置顶 QGIS `bin` 目录），并使用 Python 3.8+ 的 `os.add_dll_directory()`（必要时）。

### 2.2 坐标系、几何与中文编码
- **[PIT-004] 在地理坐标系（度，如 EPSG:4326 / EPSG:4490）下直接执行米级缓冲区或面积计算**
  - **现象**：用户输入 `buffer=500`（本意 500 米），结果算出 500 度缓冲区覆盖全球。
  - **规则**：所有涉及距离/面积/核密度的工具在执行前必须检查图层 CRS 是否为地理坐标系（`crs.isGeographic()`）；若是，必须先自动投影到合适的投影坐标系（中国区域优先推荐 CGCS2000 高斯-克吕格 3 度带）或明确报错提示，严禁静默按度计算。
- **[PIT-005] Shapefile（`.shp`）中文属性乱码与字段名截断**
  - **现象**：缺少 `.cpg` 文件的旧版 SHP 默认按 UTF-8 读取出现乱码（实际为 GBK/GB18030）；导出为 SHP 时字段名超过 10 字符被截断导致后续符号化引用字段失败。
  - **规则**：读取 SHP 时若无 `.cpg` 需探测 GBK/UTF-8 编码；内部中间产物统一优先使用 **GeoPackage（`.gpkg`）** 格式，仅在用户显式要求导出 SHP 时再转换。
- **[PIT-006] 无效几何（自相交、未闭合环）导致叠加/裁剪报错中断**
  - **现象**：`native:clip`、`native:intersection` 报 `Feature could not be written` 或 `GEOS exception`。
  - **规则**：在叠加分析失败或检测到无效几何时，提供自动/可选 `native:fixgeometries` 预处理步骤，并在返回结果中向用户透明说明已修复的要素数量。

### 2.3 制图排版与视觉验收
- **[PIT-007] 中文字体缺失导致出图中文变成方框（□□□）**
  - **现象**：布局标题、图例或地图标注中的中文在导出的 PNG/PDF 中渲染为方框。
  - **规则**：严禁硬编码单一字体名；通过字体回退链（Windows：`Microsoft YaHei` -> `SimHei` -> `SimSun` -> `Noto Sans CJK SC`；macOS/Linux 对应中文字体）在运行时检测可用字体。
- **[PIT-008] 图例、标注或比例尺视觉裁切与重叠**
  - **现象**：仅看“导出 API 返回成功”就交付，但实际图片中图例溢出画布、文字重叠或地图范围偏离。
  - **规则**：制图工具必须同时返回导出图片路径与布局边界元数据；交付前必须检查导出图片（确保非空白、无明显裁切/乱码），必要时自动调整范围留白或图例字号后重出。

---

## 3. 开发过程中新增的问题记录（按时间倒序）

> 每次开发、调试、测试中遇到新问题并解决后，请在 [工程问题记录](docs/history/engineering-log.md) 按下方模板追加记录，编号递增（`ISSUE-001`, `ISSUE-002`, ...）。

### 记录模板

```markdown
### [ISSUE-XXX] 简短问题标题（YYYY-MM-DD）
- **发生阶段**：环境搭建 / MCP 通信 / 空间分析 / 制图排版 / 打包测试
- **问题现象**：具体的报错信息、异常行为或截图表现
- **根因分析**：真正导致问题的底层原因
- **解决方案**：最终采用的修复方式（附关键文件链接或命令）
- **防复发规则**：写给未来 Agent/开发者的硬性检查项（例如加到单测、参数校验或编码规范中）
```

---


## 4. 变更前后检查

- 按涉及的模块检索[历史记录](docs/history/engineering-log.md)，按上面的模板追加真实问题。
- 执行 `ruff check src scripts tests qgis_desktop_plugin` 和 `python scripts/check_hygiene.py`。
- `src/` 和 `scripts/` 下 Python 文件最多 1,000 行，新函数最多 100 行。少量存量长函数按 `scripts/function_limits.json` 逐项限制，拆分后删除对应项。
- 新增 Python 模块和资源要同步更新 `scripts/release_inputs.py`，并核对[发布说明](docs/phase12-release.md)。
