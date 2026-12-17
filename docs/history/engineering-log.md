# 工程问题与历史验收记录

历史版本的路径和测试结果仅用于追溯。当前操作见[发布说明](../phase12-release.md)。

### [ISSUE-001] 直接运行 qgis_worker/runner.py 时 `inspect.py` 遮蔽标准库（2026-12-06）
- **发生阶段**：环境搭建 / MCP 通信
- **问题现象**：Worker 启动后立刻返回 `partially initialized module 'inspect' has no attribute 'get_annotations'`，无法完成 `QgsApplication.initQgis()`。
- **根因分析**：以脚本方式启动 `runner.py` 时，Python 会把脚本所在目录 `qgis_worker/` 放在 `sys.path[0]`。该目录内业务模块名 `inspect.py` 与标准库 `inspect` 同名，导致 `dataclasses` / `typing` 等标准库导入时加载了错误的模块。
- **解决方案**：在 `src/gismap_mcp/qgis_worker/runner.py` 的**最顶部、任何第三方/标准库导入之前**移除脚本目录并插入包父目录；业务模块改用 `inspect_dataset` 导出，不再依赖同名模块解析。
- **防复发规则**：Worker 入口脚本必须先修正 `sys.path` 再导入其他模块；禁止在包内新增与标准库同名的模块（如 `inspect.py` 只能存在于明确包路径并始终以 `gismap_mcp.qgis_worker.inspect` 导入）。

### [ISSUE-002] Windows `.bat` 启动器与 stdout 协议帧污染（2026-12-06）
- **发生阶段**：环境搭建 / MCP 通信
- **问题现象**：通过 `python-qgis-ltr.bat` 启动 Worker 时，`cmd.exe` / `o4w_env.bat` 可能输出 banner、环境提示，Qt/GDAL 也可能直接写 stdout；纯 JSON 行协议会被破坏。
- **根因分析**：`.bat` 只是 shell 包装器，无法保证 stdout 只有子进程数据；QGIS 初始化过程本身也会向文件描述符 1 写警告。
- **解决方案**：采用双保险：
  1. 不直接依赖 `.bat` 转发参数，而是解析安装目录并**直接启动 QGIS 自带 Python 可执行文件**（`bin/python3.exe`），由 `qgis_env.py` 自行构造完整环境（`OSGEO4W_ROOT`、`QGIS_PREFIX_PATH`、`PYTHONHOME`、`PYTHONPATH`、`GDAL_DATA`、`PROJ_DATA`、`QT_PLUGIN_PATH`、`PATH`），规避 `cmd.exe` 引号/转义问题；
  2. Worker 在初始化前 `os.dup(stdout.fileno())` 保存原始 fd，随后把 `sys.stdout` 指向 `sys.stderr`，所有 JSON-RPC 帧仅写入保存的 fd；帧带 `@@GISMAP-RPC@@` 前缀，主进程忽略任何非前缀行并记录为 `stray_stdout()` 诊断。
- **防复发规则**：禁止把 Worker 的 `stdout` 直接当纯 JSON 解析；新增 Worker 输出必须走 `encode_frame`，禁止 `print()` 到 stdout；集成测试必须断言 `backend.stray_stdout() == []` 且所有工具调用不污染 MCP stdout。

### [ISSUE-003] PyQGIS 3.44 绑定差异导致 raster 元数据失败（2026-12-06）
- **发生阶段**：空间分析 / 打包测试
- **问题现象**：`inspect_layer` 读取 GeoTIFF 抛 `inputBand(self): too many arguments`；修正后又因 `QgsRasterBandStats` 无 `count()`、`QgsRaster.DataTypeString` 不存在而拿不到统计/类型。
- **根因分析**：QGIS 3.44 的 PyQGIS 绑定与旧示例不一致：`QgsRasterRenderer.inputBand()` 无参；`QgsRasterBandStats` 使用 `elementCount`；`QgsRaster.DataTypeString` 未暴露给 Python。
- **解决方案**：`inspect.py` 移除 `inputBand(index)` 调用；统计可用性改判 `elementCount`（兼容 `count`）；raster 数据类型通过 QGIS 自带 `osgeo.gdal.GetDataTypeName()` 获取并映射为字符串。
- **防复发规则**：新增 PyQGIS API 调用必须先在本地 QGIS 3.44 实测签名；不要照抄旧版 PyQGIS 示例；raster 元数据读取失败应降级返回 `None` 而不是中断整次检查。

### [ISSUE-004] Windows 子进程退出/崩溃后 backend 仍持有失效句柄（2026-12-06）
- **发生阶段**：MCP 通信 / 打包测试
- **问题现象**：模拟 Worker 崩溃后再次调用 `ping`，`stdin.write()` 抛 `OSError: [Errno 22] Invalid argument`，无法自动恢复；同时 stderr 收集线程在 bytes 流上调用 `rstrip("\r\n")` 抛 `TypeError`。
- **根因分析**：崩溃路径只清空了部分状态，未关闭旧管道、未重置 `_process`；Mock/真实 Popen 返回 bytes 而非 str。
- **解决方案**：`HeadlessWorkerBackend._read_response` 在检测到 EOF / 非零退出码时先记录退出码与 stderr，再调用 `_terminate_locked()` 清理全部管道；`_spawn_locked()` 发现残留进程先清理再启动；stderr 收集线程显式兼容 bytes/str。
- **防复发规则**：任何 Worker 异常路径都必须走统一的 `_terminate_locked()`；重启前必须确认旧 `_process` 已关闭；单元测试覆盖 timeout、crash、execute-after-close 三条恢复路径。

### [ISSUE-005] MCP Python SDK 2.x 移除了 `FastMCP` 导入路径（2026-12-06）
- **发生阶段**：环境搭建 / MCP 通信
- **问题现象**：`pip install -e ".[dev]"` 默认解析到 `mcp 2.3.0` 后，`from mcp.server.fastmcp import FastMCP` 直接抛出 `ModuleNotFoundError`。
- **根因分析**：mcp 2.x 将 `FastMCP` 重命名为 `MCPServer` 并调整了 API；项目按 PRD 以 FastMCP 实现。
- **解决方案**：`pyproject.toml` 将依赖固定为 `mcp>=1.0,<2`，并在 `.venv` 中重新安装为 `mcp 1.30.0`。
- **防复发规则**：升级 MCP 主版本前先跑 `tests/test_server.py` 与 stdio 握手探测；锁文件/依赖范围必须禁止自动跨大版本。

### [ISSUE-006] 无头 QgsApplication 下 `QFontDatabase.families()` 为空（2026-12-06）
- **发生阶段**：环境搭建 / 制图排版前置检查
- **问题现象**：`check_qgis_environment` 返回 `font_count=0`、`chinese_fonts=[]`，但系统实际已安装微软雅黑/黑体/宋体，导致诊断误报。
- **根因分析**：`QT_QPA_PLATFORM=offscreen` 且 `QgsApplication([], False)` 时字体数据库可能未加载 Windows 字体目录。
- **解决方案**：`runner.check_environment` 在字体数据库为空或不足时回退检查系统字体目录（Windows `%WINDIR%\\Fonts`，Linux/macOS 常见目录）中的已知 CJK 字体文件，并返回 `font_source` 说明来源。
- **防复发规则**：字体可用性检查不得只依赖 Qt 字体数据库；后续 `.qpt` 出图仍需在真实导出后用图像/PDF 字体验证兜底。

### [ISSUE-007] `GISMAP_QGIS_ROOT` 指向 bin/apps 子目录时的归一化（2026-12-06）
- **发生阶段**：环境搭建
- **问题现象**：用户按文档把变量指向 `...\\apps\\qgis-ltr` 或 `...\\bin` 时，早期实现会找不到安装根目录。
- **根因分析**：不同来源（环境变量、Registry `DisplayIcon`、App Paths）返回的粒度不同：安装根、`bin`、`apps\\qgis-ltr` 甚至可执行文件。
- **解决方案**：`installation_from_root()` 统一归一化 `bin` / `apps` / `apps\\qgis-ltr` / `apps\\qgis-ltr\\bin`，并解析 LTR 优先的 wrapper、Python 可执行文件与 prefix。
- **防复发规则**：新增发现来源时必须先归一化为 `QGISInstallation.root + prefix`，不得把原始注册表字符串直接传给 subprocess。

### [ISSUE-008] QGIS 3.44 下 `<shp>|encoding=GB18030` URI 无效（2026-12-06）
- **发生阶段**：空间分析 / 数据探查
- **问题现象**：对无 `.cpg` 的 GB18030 Shapefile，使用 `QgsVectorLayer("<path>|encoding=GB18030")` 返回无效图层；不传 encoding 虽可打开，但属性按 UTF-8 读出 `\ufffd\ufffd\ufffd\ufffd` 乱码。
- **根因分析**：QGIS 3.44 的 OGR provider 对 shapefile 的 `|encoding=` 打开参数处理与 GDAL 不一致（`|layername=` 可用，`|encoding=` 会导致 invalid），必须通过 provider API 设置。
- **解决方案**：`loader._load_vector()` 先用纯路径打开图层，再调用 `QgsVectorLayer.setProviderEncoding(encoding)` 触发重新解码；无 `.cpg` 时先用 DBF 记录区字节探测 GB18030/UTF-8（只解码记录区，不碰二进制头）。
- **防复发规则**：禁止在 SHP 数据源 URI 中拼接 `|encoding=`；Shapefile 编码必须通过 `setProviderEncoding()` 应用，并用真实 GBK/UTF-8 样例做集成测试。

### [ISSUE-009] QGIS 3.44 removed QgsProcessingRegistry.addAlgorithm() (2026-12-07)
- **发生阶段**: 空间分析 / M2 Processing 初始化
- **问题现象**: 按旧版示例在 worker 初始化时调用 `QgsApplication.processingRegistry().addAlgorithm(QgsNativeAlgorithms())`，QGIS 3.44.15 抛 `AttributeError: 'QgsProcessingRegistry' object has no attribute 'addAlgorithm'`；若未包住异常会导致 worker 初始化失败。
- **根因分析**: QGIS 3.44 的 PyQGIS 绑定已移除该写接口，Python 侧只保留 `algorithms()` / `algorithmById()` / `providerById()` 等读取接口；native/GDAL provider 由 `processing.core.Processing.initialize()` 统一注册。
- **解决方案**: `qgis_worker/runner.py` 的 `_initialize_processing()` 改为先 `Processing.initialize()`，再用 `registry.providerById("native")` 检测；仅当 provider 缺失且 `addAlgorithm` 仍存在时才走旧兼容分支。实测算法数 440，provider 含 native/gdal/qgis/grass/saga。
- **防复发规则**: 升级 QGIS 前先跑 `check_qgis_environment`；禁止无保护地调用可能被移除的 registry 写接口；所有 PyQGIS API 必须在本机 LTR 实测后再落代码（与 ISSUE-003 同类）。

### [ISSUE-010] native:rastercalc / qgis:rastercalculator parameter semantics diverge (2026-12-07)
- **发生阶段**: 空间分析 / 栅格计算器
- **问题现象**: 1) `native:rastercalc` 的 `LAYERS` 传路径字符串列表报 `Incorrect parameter value for LAYERS`，必须传 `QgsRasterLayer` 对象；2) 表达式 `dem@1 * 2` 在 native 报 `Error parsing formula.`，必须写 `"dem@1" * 2`；3) `EXTENT` 传 `[xmin,ymin,xmax,ymax]` 或逗号字符串会得到转置网格（80x60 变 20380x20421）或 `Error creating output file`，必须传 `QgsRectangle`；4) `qgis:rastercalculator` 在图层名不是文件 stem 时静默失败，它按 `layer.source()` 的 basename 解析 `名称@band`。
- **根因分析**: native:rastercalc 是 C++ 算法，`LAYERS` 为 multilayer 参数按 `QgsMapLayer` 对象解析，`EXTENT` 按 `QgsProcessingParameterExtent` 解析；列表/字符串会被当成 CRS 或坐标序列误读。Python 版 rastercalculator 用 `layersDict = {lyr.source(): lyr}` 建映射，别名不参与引用解析。
- **解决方案**: `processing.raster_calculator` 以 `QgsRasterLayer(path, alias, "gdal")` 建对象并 `QgsProject.addMapLayer()`，结束后 `removeMapLayer()`；`quote_expression_for_native()` 自动把裸 `alias@N` 补成 `"alias@N"`；`EXTENT` 统一转 `QgsRectangle`；失败回退 `qgis:rastercalculator` 并把别名重写为文件 stem、自动补 `CELLSIZE`。
- **防复发规则**: 新增栅格 Processing 调用前必须实测 `LAYERS`/`EXTENT`/表达式三种写法；禁止把 `[xmin,ymin,xmax,ymax]` 直接交给 extent 参数；栅格计算器测试必须校验输出行列数与非空统计值，不能只看 `OUTPUT` 路径存在。

### [ISSUE-011] native:joinattributesbylocation PREDICATE only accepts enum indexes (2026-12-07)
- **发生阶段**: 空间分析 / 空间连接
- **问题现象**: `PREDICATE: ["intersect"]`、`PREDICATE: "intersect"` 均报 `Incorrect parameter value for PREDICATE`；只有 `PREDICATE: [0]` 成功，且 `JOINED_COUNT` 是字符串。
- **根因分析**: QGIS 3.44 的 `QgsProcessingParameterEnum` 在 Python 侧按 int 索引解析，不接受 `options()` 中的显示文本（`intersect`/`are within`）。
- **解决方案**: `processing.PREDICATES` 维护 `intersects→0, contains→1, equals→2, touches→3, overlaps→4, within→5, crosses→6`；`predicate_indices()` 统一转换；`JOINED_COUNT` 显式 `int(str(...))`。
- **防复发规则**: 所有枚举型 Processing 参数（predicate/statistics/join_type/kernel/end cap…）必须走集中映射表，禁止把用户文本直接透传；新增枚举值必须同步单元测试。

### [ISSUE-012] native:buffer silently computes in degrees on geographic CRS (2026-12-07)
- **发生阶段**: 空间分析 / PIT-004 复验
- **问题现象**: 对 EPSG:4326 图层直接 `native:buffer DISTANCE=1000`，QGIS 不报错，返回面积约 3.1e6（平方度）、范围扩大到 `-884..1117` 度的多边形。
- **根因分析**: `native:buffer` 只按 CRS 地图单位计算，没有内部单位检查；QGIS Processing 默认不会阻止。
- **解决方案**: `processing._guard_projected()` 在执行前读取 `layer.crs().isGeographic()`；`auto_reproject=False` 时返回结构化错误 `GEOGRAPHIC_CRS_REQUIRES_PROJECTION`（含 recommended authid/EPSG 与建议）；`auto_reproject=True` 时先用 `native:reprojectlayer` 投到 CGCS2000 3 度带（中国）或 UTM，再执行 buffer，返回 `crs_guard.auto_reprojected=true` 与 `distance_unit="meters"`。KDE 走同一守卫。
- **防复发规则**: 任何距离/面积/密度类工具必须调用 `geographic_guard_plan()` 并断言 `crs.isGeographic() is False` 后才进入算法；集成测试必须验证“拒绝 + 自动重投影”两条路径，并断言返回单位是 meters。

### [ISSUE-013] Overlay/clip abort on invalid geometry; native:fixgeometries is never implicit (2026-12-07)
- **发生阶段**: 空间分析 / PIT-006 复验
- **问题现象**: 对自相交（bowtie）多边形执行 `native:intersection` / `native:union` / `native:difference` / `native:clip` 均报 `Feature (0) ... has invalid geometry. Please fix the geometry ...`；即使输入图层能打开也不会自动修复。
- **根因分析**: QGIS 3.44 的 overlay 算法默认 `Invalid features filtering = Stop`；`native:fixgeometries` 是独立算法，不会被隐式调用。
- **解决方案**: `processing._fix_if_needed()` 在 overlay/clip 前用 `QgsGeometry.isGeosValid()` 统计无效要素；`auto_fix_geometries=True`（默认）时先 `native:fixgeometries` 修复到临时 GeoPackage 再执行主算法，返回 `geometry_reports` 记录 `invalid_before/invalid_after/repaired`；`auto_fix_geometries=False` 时返回结构化 `INVALID_GEOMETRY` 错误。另加“仍报 invalid/GEOS”时的一次重试修复。
- **防复发规则**: overlay/clip 必须先做几何有效性预检；结果必须回报是否修复及修复前后数量；集成测试必须同时覆盖“自动修复成功”和“严格模式拒绝”。

### [ISSUE-014] gdal:cliprasterbymasklayer / native:zonalstatisticsfb do not align CRS (2026-12-07)
- **发生阶段**: 空间分析 / 栅格裁剪与分区统计
- **问题现象**: 用 EPSG:4326 掩膜裁剪 EPSG:4527 栅格、或用 EPSG:4326 栅格做 EPSG:4527 多边形的分区统计时，算法返回成功但结果全 0 或范围错误（zonal 的 count 为 0），不会报 CRS 不一致。
- **根因分析**: GDAL warp 与 zonal statistics 按各自图层坐标直接叠加，不检查 CRS 是否一致，属于静默错误。
- **解决方案**: `clip_layer()` 先把掩膜 `native:reprojectlayer` 对齐到输入 CRS（返回 `mask_alignment.changed`）；`zonal_statistics()` 先把栅格 `gdal:warpreproject` 对齐到多边形 CRS（返回 `raster_alignment.changed`）。所有对齐在临时目录完成，不覆盖用户数据。
- **防复发规则**: 任何双输入（栅格×矢量、矢量×矢量）工具必须先比较 `crs ==`，不一致就显式重投影；集成测试必须包含“故意 CRS 不一致”用例并断言对齐标志与统计列存在。

### [ISSUE-015] run_qgis_algorithm output binding and source/destination ambiguity (2026-12-07)
- **发生阶段**: 空间分析 / run_qgis_algorithm 兜底
- **问题现象**: `native:clip` 同时有 `OUTPUT` 与可选 `NON_MATCHING`；若简单把 `output_path` 绑到第一个空输出，可能绑到可选输出导致主结果写进 `TEMPORARY_OUTPUT`。另外把已存在的输出文件当作输入扫描，会误判“输出覆盖输入”。
- **根因分析**: `QgsProcessingParameterDefinition.isDestination()` 会包含可选输出；输入/输出参数都可能是文件路径字符串，必须按参数声明区分。
- **解决方案**: `run_qgis_algorithm()` 只在“空的且非 optional 的输出恰有一个”时自动绑定 `output_path`，否则显式报 `OUTPUT_PATH_AMBIGUOUS`；输入覆盖扫描排除全部 destination 参数；输出路径统一走 `prepare_output_path()`（默认 .gpkg/.tif、自动建父目录、拒绝覆盖输入）。
- **防复发规则**: 新增通用兜底逻辑必须区分 source/destination 参数；多输出算法必须要求调用方在 `parameters` 中显式给出各输出；集成测试覆盖 `native:clip`（双输出）与重复写入同一输出文件。

### [ISSUE-016] QgsRectangle.isEmpty() returns true for point/line layers (2026-12-07)
- **发生阶段**: 空间分析 / auto_cgcs2000 与 CRS 推荐
- **问题现象**: 单点 GeoJSON 图层调用 `reproject_layer(target_crs="auto_cgcs2000")` 返回 `AUTOMATIC_CRS_UNAVAILABLE`，但 `inspect_layer` 明明能读出坐标 `[116.4, 39.9]`。
- **根因分析**: `QgsRectangle.isEmpty()` 在宽或高为 0 时即为 True，因此点图层（以及东西/南北走向的线图层）的合法范围被判为 empty；早期 `_bbox_list()` / `_extent_in_lonlat()` 用 `isEmpty()` 过滤，直接丢掉 bbox。
- **解决方案**: Processing 侧改用 `extent.isNull()` 判断真正的空范围，保留 `isEmpty()` 仅作展示；`utils/crs.is_inside_china()` 显式接受 `min == max` 的退化范围（只用中心点）。
- **防复发规则**: 任何依赖 bbox 的 CRS/范围逻辑禁止用 `isEmpty()` 做有效性判断；必须用“有限数值 + min<=max”校验；集成测试必须包含单点/单线数据。


### [ISSUE-017] QgsLayoutExporter needs a GUI-enabled QgsApplication under offscreen (2026-12-07)
- **Stage**: Cartography / PIT-001 verification on QGIS 3.44.15 LTR (Windows)
- **Symptom**: With `QgsApplication([], False)` + `QT_QPA_PLATFORM=offscreen`, layout export "succeeded" but legend titles, scale-bar text and grid annotations silently vanished; `QFontDatabase` was empty and labels had no resolvable family.
- **Root cause**: `QgsLayoutExporter` builds text/label items through the Qt GUI paint pipeline. With `GUIenabled=False` there is no usable font database or style hints, so text-bearing layout items render blank while map symbols still draw.
- **Resolution**: `qgis_worker/runner.py` now runs `QgsApplication([], True)`; the backend already forces `QT_QPA_PLATFORM=offscreen`, so no window ever appears. Verified: 300 DPI `nature_single` PNG (1051x1417) contains CJK labels, legend, north arrow, scale bar and zebra/line graticule.
- **Prevention**: Keep `QgsApplication([], True)` + offscreen; `tests/test_worker_dispatch.py::test_worker_initializes_gui_enabled_application_for_layouts` and the real export assertions in `tests/test_cartography_integration.py` guard this.

### [ISSUE-018] QFontDatabase is empty in offscreen mode until fonts are registered explicitly (2026-12-07)
- **Stage**: Cartography / PIT-007 verification
- **Symptom**: `QFontDatabase().families()` returned `[]` even though `C:\Windows\Fonts\msyh.ttc` exists; `QFont("Microsoft YaHei")` reported an invalid `QRawFont`, and layout/label text rendered as tofu boxes.
- **Root cause**: The offscreen Qt platform plugin does not scan the Windows font directory on this build. (Note: `families()` is an *instance* method here - calling it on the class raises `TypeError: first argument of unbound method must have type 'QFontDatabase'`.)
- **Resolution**: `qgis_worker/styling.ensure_cjk_fonts()` registers known CJK files (`msyh.ttc`, `msyhbd.ttc`, `simhei.ttf`, `simsun.ttc`, Noto/Source Han on other platforms) via `QFontDatabase.addApplicationFont()` and resolves a runtime fallback family (`Microsoft YaHei` -> `SimHei` -> `SimSun` -> `Noto Sans CJK SC`). `runner` calls it during init and `check_environment` reports `layout_font_family`.
- **Prevention**: Never hard-code a single font family; always resolve through `ensure_cjk_fonts()`; real integration tests assert `font["available"] is True` and that PNGs contain dark text pixels.

### [ISSUE-019] QgsLayoutExporter.exportToLayout() no longer exists; use QgsPrintLayout.saveAsTemplate() (2026-12-07)
- **Stage**: Cartography / `.qpt` generation
- **Symptom**: `AttributeError: 'QgsLayoutExporter' object has no attribute 'exportToLayout'` when saving `.qpt` templates.
- **Root cause**: QGIS 3.44 moved template serialisation onto `QgsLayout`. `saveAsTemplate(path, context)` requires a `QgsReadWriteContext` (passing a `QgsLayoutPageCollection` raises `TypeError`), and `loadFromTemplate()` takes a `QDomDocument`, not a file path.
- **Resolution**: `layout.save_qpt()` calls `layout.saveAsTemplate(path, QgsReadWriteContext())`; `load_qpt_layout()` parses the `.qpt` into `QDomDocument` and calls `loadFromTemplate(document, QgsReadWriteContext(), True)`, falling back to the 2-argument overload.
- **Prevention**: `.qpt` output is asserted in integration tests by QGIS 3.44 numeric item codes (`type="65639"` map, `65641` label, `65642` legend, `65646` scale bar, `65640` picture).

### [ISSUE-020] QgsLayoutItemPage has no setPageMargins(); item alignment enums must be ints (2026-12-07)
- **Stage**: Cartography / layout construction
- **Symptom**: `AttributeError: 'QgsLayoutItemPage' object has no attribute 'setPageMargins'`; later `QgsLayoutItemLabel.setHAlign(): argument 1 has unexpected type 'Alignment'`.
- **Root cause**: QGIS 3.44 pages expose only `setPageSize`; margins are per-item. PyQt5 also wraps `Qt.AlignLeft | Qt.AlignVCenter` as a *composite* `Qt.Alignment` object, which the SI binding rejects (a bare `Qt.AlignmentFlag` such as `Qt.AlignHCenter` is accepted).
- **Resolution**: Preset geometry computes all item rects from `margins_mm`; `_alignment()` returns `int(flag_a) | int(flag_b)` and `setVAlign(int(Qt.AlignTop))`.
- **Prevention**: Do not assume page-level margins; compose layout geometry from the config and pass integer alignment flags.

### [ISSUE-021] QgsLayoutItemLegend.style(component) returns a copy; mutations are lost (2026-12-07)
- **Stage**: Cartography / legend styling
- **Symptom**: Legend title and item labels rendered at ~18 pt instead of the preset's 6-9 pt, overflowing the legend box. (Also: `setStyleFont(font)` raises `TypeError`, and `setFontColor()` is deprecated.)
- **Root cause**: `legend.style(component)` returns a `QgsLegendStyle` value copy. `setTextFormat()` on that copy is discarded. `QgsLayoutItemLegend.setStyle(component, style)` is the supported write-back (deprecated `setStyleFont` takes `(component, QFont)`).
- **Resolution**: `_style_legend_text()` reads the style, sets a CJK `QgsTextFormat`, then calls `legend.setStyle(component, style)` for Title/Group/Subgroup/SymbolLabel.
- **Prevention**: Always write legend styles back through `setStyle()`; integration tests assert rendered item boxes stay within the page.

### [ISSUE-022] Outside-frame graticule annotations get clipped at the page edge (2026-12-07)
- **Stage**: Cartography / coordinate grid
- **Symptom**: Top/left graticule labels were cut in half or missing when the map frame touched the preset margin.
- **Root cause**: `QgsLayoutItemMapGrid.OutsideMapFrame` draws annotations outside the item rect; with only the nominal margin there is no room between frame and page edge.
- **Resolution**: `map_cell_rects()` insets the usable content area by `grid.annotation_margin_mm` (4.5 mm by default) on all four sides when annotations are enabled; the preset is config-driven.
- **Prevention**: Any preset that enables outside annotations must keep >= 4 mm of gutter (asserted by geometry unit tests).

### [ISSUE-023] QgsLayoutItemPicture/ScaleBar default opaque backgrounds and black bar fills (2026-12-07)
- **Stage**: Cartography / north arrow + scale bar
- **Symptom**: A large dark rectangle covered the map where the north arrow was placed; the `Single Box` scale bar painted solid black segments.
- **Root cause**: `QgsLayoutItemPicture` has `background=true` by default and renders an opaque background; `QgsLayoutItemScaleBar` defaults to black `fillColor`/`lineColor`.
- **Resolution**: Set `setBackgroundEnabled(False)` on picture and scale bar, and explicitly set `setFillColor/setFillColor2/setLineColor/setLineWidth` to white/dark-grey publication colours.
- **Prevention**: Always disable item backgrounds for map decorations and set explicit scale-bar colours.

### [ISSUE-024] QgsRectangle.combinedExtent() was renamed to combineExtentWith() (2026-12-07)
- **Stage**: Cartography / layer extent union
- **Symptom**: `AttributeError: 'QgsRectangle' object has no attribute 'combinedExtent'` while building comparison layouts.
- **Root cause**: QGIS 3.44 exposes `combineExtentWith(rect)` (in-place) instead of `combinedExtent()`.
- **Resolution**: `_combined_extent()` starts from a copy of the first extent and calls `combineExtentWith()` for the rest (the first combination also must not alias the layer extent object).
- **Prevention**: Probe rectangle API signatures on the local LTR before use (same class of issue as ISSUE-003/009).

### [ISSUE-025] QgsLayoutItemLegend overflows the page when its preset box is too tall (2026-12-07)
- **Stage**: Cartography / legend layout
- **Symptom**: `layout_items` diagnostics reported `QgsLayoutItemLegend extends outside the page` for `compare_2x1`; the legend was cut off at the bottom of the A4 page.
- **Root cause**: The legend keeps the preset's full-height box, and on export it grows to fit its content; a 2-column comparison preset reserved too little room.
- **Resolution**: Bottom legends are clamped to the space above the page/footer (`legend_rect()`), reserved height is capped at 50% of the remaining content area, presets use 2 columns for wide pages, and `_fit_legend_height()` shrinks the item to `QgsLayoutExporter.legendSize()` content height after `updateLegend()`.
- **Prevention**: `export_map` always re-measures all items and returns `layout_problems`; integration tests assert `layout_ok` and `all_items_within_page`.

### [ISSUE-026] Comparison layouts printed duplicate longitude labels in the gutter (2026-12-07)
- **Stage**: Cartography / multi-map grid
- **Symptom**: `compare_2x1` rendered `50°60` / `30°90` where the right edge of map 1 and the left edge of map 2 met in a 4 mm gutter.
- **Root cause**: Every map item enabled annotations on all four sides by default.
- **Resolution**: `_grid_annotation_sides()` returns `["top", "bottom"]` for multi-map presets (configurable with `grid.annotation_sides`) and disables the other sides with `HideAll`.
- **Prevention**: For multi-map layouts keep left/right annotations only on the outer edges of the composition.

### [ISSUE-027] QgsLayoutItemScaleBar ignores attemptResize(); sizing is derived from segment size (2026-12-07)
- **Stage**: Cartography / scale bar
- **Symptom**: 300 DPI `nature_single` labels overlapped as `0 100200 km`; the bar did not match the assigned box width.
- **Root cause**: `QgsLayoutItemScaleBar` computes its width from `numberOfSegments x unitsPerSegment` and the map scale. `attemptResize()` is ignored, and `applyDefaultSize()` resets both `unitsPerSegment` and the segment count.
- **Resolution**: Call `applyDefaultSize(units)` **first**, then compute a nice round `unitsPerSegment` from `map.scale()` and the target width (`nice_interval()`), then set `numberOfSegments`, finally drop to one segment if a segment gets < 11 mm. Read back `sizeWithUnits()` for placement.
- **Prevention**: Never size a scale bar by attemptResize; treat its size as computed output and place it using `sizeWithUnits()`.

### [ISSUE-028] Grid annotations disappear unless setAnnotationTextFormat() is called (2026-12-07)
- **Stage**: Cartography / graticule
- **Symptom**: Grid frame and cross ticks rendered, but every coordinate label was missing.
- **Root cause**: `QgsLayoutItemMapGrid` needs an annotation text format; `setAnnotationFont(QFont)` is deprecated and insufficient in 3.44.
- **Resolution**: Set `grid.setAnnotationTextFormat(QgsTextFormat.fromQFont(cjk_font(grid_pt)))` (with a deprecated-font fallback) and format the buns via a custom expression.
- **Prevention**: Assert annotation text presence in layout integration tests (e.g. dark pixel fraction + rendered `°` labels in the sample PNG).

### [ISSUE-029] Grid DisplayMode must be ShowAll; AllProperties silently hides longitude labels (2026-12-07)
- **Stage**: Cartography / graticule
- **Symptom**: Only latitude labels appeared on the top/bottom frame edges; longitude labels were missing everywhere.
- **Root cause**: `QgsLayoutItemMapGrid.AllProperties` is a *data-defined property* flag, not a `DisplayMode`. Passing it to `setAnnotationDisplay()` silently maps to `LatitudeOnly`.
- **Resolution**: Use `QgsLayoutItemMapGrid.ShowAll` (or `LongitudeOnly`/`LatitudeOnly` intentionally), and set `annotationDirection` per side (Horizontal for top/bottom, Vertical for left/right).
- **Prevention**: Enum-typed PyQGIS calls must use the exact enum class; add a rendered-output regression check, not just `setX()` return codes.

### [ISSUE-030] Scale-bar label collapse after applyDefaultSize() ordering bug (2026-12-07)
- **Stage**: Cartography / scale bar
- **Symptom**: `0 100200 km` with two overlapping label positions.
- **Root cause**: `applyDefaultSize()` was called *after* `setUnitsPerSegment()`/`setNumberOfSegments()`, resetting both and forcing a near-zero segment width.
- **Resolution**: Reordered: `applyDefaultSize(units)` -> `setUnitsPerSegment(nice value)` -> `setNumberOfSegments(...)` -> `sizeWithUnits()`.
- **Prevention**: Document the ordering in code; assert scale-bar width/segment ratio (`>= 11 mm`) before accepting the layout.

### [ISSUE-031] DegreeMinuteNoSuffix prints "115°0.000’" noise (2026-12-07)
- **Stage**: Cartography / graticule formatting
- **Symptom**: Whole-degree graticules rendered as `115°0.000’`, cluttering small journal-format maps.
- **Root cause**: Built-in degree format tokens always emit minutes; precision cannot suppress the suffix.
- **Resolution**: Presets use `annotation_format: "custom"` with `annotation_expression: "concat(format_number(@grid_number, 0), '°')"`, giving clean `115°` labels. `setAnnotationPrecision(0)` still applies to non-custom formats.
- **Prevention**: Keep the format expression in `layout_presets.json` (config-driven), not in Python.

### [ISSUE-032] Zero-size extent for single-point layers collapses the map and graticule (2026-12-07)
- **Stage**: Cartography / map extent
- **Symptom**: A one-point layer produced `extent=[116.4,39.9,116.4,39.9]`, a `2.5e-10` degree grid interval, and an apparently blank map.
- **Root cause**: `fit_extent_to_aspect()` multiplies width/height by the target aspect ratio; `0 x ratio == 0`, so a zero-size bbox never grows (same family as ISSUE-016's `isEmpty()` trap).
- **Resolution**: When both spans are < 1e-8, substitute a ~0.4° box centred on the point before applying aspect/padding. Covered by `test_fit_extent_handles_degenerate_point_extent` and the `extent` report.
- **Prevention**: Validate extents with explicit finite/min<max checks; never rely on `isEmpty()` or multiplication to expand degenerate boxes.

### [ISSUE-033] QGIS 3.44 PDF export flattens all text to outlines by default (2026-12-07)
- **Stage**: Cartography / PDF export
- **Symptom**: A 300 DPI PDF had no `/Font`, no `/FontFile`, zero `BT` operators, and 4 image XObjects - Chinese labels were unselectable/unsearchable vector paths. Earlier `content_stream` inspection found no glyphs because all text had been converted to path fills.
- **Root cause**: `QgsLayoutExporter.PdfExportSettings.textRenderFormat` defaults to `QgsRenderContext.TextFormatAlwaysOutlines` (0). `rasterizeWholeImage=False` is not enough.
- **Resolution**: `_export_one()` sets `textRenderFormat = QgsRenderContext.TextFormatAlwaysText` and `forceVectorOutput = True` (configurable via `export_map(pdf_vector_text=False)`). Verified: `/BaseFont /MicrosoftYaHei` + `/MicrosoftYaHei-Bold` with `/FontFile2`, 26 `BT` text objects, zero image XObjects.
- **Prevention**: Inspect exported PDFs for `BaseFont` + `FontFile` and `BT`; the integration test now fails if text is flattened. Note: SVG text uses the same render format and stays as `<text>` when fonts are registered (ISSUE-018).

### [ISSUE-034] Worker environment variables are captured at subprocess spawn time (2026-12-07)
- **Stage**: Cartography / user preset override testing
- **Symptom**: `monkeypatch.setenv("GISMAP_PRESETS_DIR", ...)` on the MCP side did not make a user preset visible to a module-scoped worker.
- **Root cause**: `HeadlessWorkerBackend` snapshots `os.environ` into `base_env` at construction and passes it to `Popen` when spawning the worker. Changing the parent env later has no effect on the running worker.
- **Resolution**: Tests that need env-driven presets construct a fresh backend with `env={**os.environ, ENV: path}` and close it afterwards. Production reads `GISMAP_PRESETS_DIR` from the worker env at request time, which is the intended behaviour.
- **Prevention**: For env-dependent worker tests, always spawn a dedicated backend; document env capture semantics next to `HeadlessWorkerBackend.__init__`.

### [ISSUE-035] QDomDocument.setContent() returns a 3-tuple; loadFromTemplate returns (list, bool) (2026-12-07)
- **Stage**: Cartography / user `.qpt` templates
- **Symptom**: `ValueError: too many values to unpack (expected 2)` when loading a generated `.qpt` via `template_path`.
- **Root cause**: In PyQt5, `QDomDocument.setContent()` returns `(ok, line, column)` - three values - while `QgsPrintLayout.loadFromTemplate()` returns `(list[QgsLayoutItem], bool)`. Both were written as two-value unpackings.
- **Resolution**: `load_qpt_layout()` unpacks defensively: `setContent()` accepts tuple lengths 2/3, and `loadFromTemplate()` falls back to `(result, True)` for bindings that return only the item list. Verified round-trip: a generated `science_double.qpt` re-opens with 7 items and exports at 944x1181 px (120 mm @200 DPI).
- **Prevention**: Never assume PyQt return arity; check `isinstance(result, tuple)` and length before unpacking. Integration test `test_custom_qpt_template_layout_round_trip` covers this path.

### [ISSUE-036] Loaded .qpt labels keep the template's own text (2026-12-07)
- **Stage**: Cartography / custom templates
- **Symptom**: Passing `title="Custom .qpt title"` with `template_path=...` produced a map whose title still read "SEED" (the text saved inside the template), even though the report listed the new layout name.
- **Root cause**: A template is a full layout snapshot; `loadFromTemplate()` restores label items verbatim and has no concept of "title slot". Nothing rewrites `QgsLayoutItemLabel` text afterwards.
- **Resolution**: `_bind_layout_layers()` now collects `QgsLayoutItemLabel` items, sorts them by descending item height, and rewrites the first (title, bold, `title_pt`) and second (subtitle, 65% size, grey) with the CJK fallback font. Map items are still rebound to the caller's layers and re-zoomed to the requested bbox.
- **Prevention**: Any templating feature must explicitly map caller data onto template placeholders; add a rendered-text assertion when extending `.qpt` support.

### [ISSUE-037] removeChildNode() deletes the C++ layer node; later attribute access raises RuntimeError (2026-12-07)
- **Stage**: Cartography / legend filtering of hidden layers
- **Symptom**: Building a layout with `{"visible": false}` raised `RuntimeError: wrapped C/C++ object of type QgsLayerTreeLayer has been deleted`, aborting the whole request.
- **Root cause**: For hidden layers the map renderer drops the layer from its visible set, so `QgsLegendModel` can delete the corresponding `QgsLayerTreeLayer`. `group.removeChildNode(node)` then also deletes the C++ node, while the Python wrapper still holds a reference. Any later `node.name()` / `node.layer()` access on that wrapper raises.
- **Resolution**: `filter_legend_nodes.prune()` reads `name`, visibility and layer name into plain Python strings **before** calling `removeChildNode()`, then only uses the copies. RuntimeError during inspection is caught, the node is removed, and the name is still reported in `removed_hidden`.
- **Prevention**: Treat QGIS tree nodes as C++-owned while removing them; copy every value you need first, never call `removeChildNode()` and then touch the node. Integration test `test_hidden_layer_is_excluded_from_legend` asserts the legend lists only visible layers.

### [ISSUE-038] Scale bar overlapped the graticule cross ticks (2026-12-07)
- **Stage**: Cartography / scale bar placement
- **Symptom**: In `compare_2x1` at 200 DPI the scale bar sat directly on a graticule "cross" tick, and the "0 / 500 / 1,000 km" labels collided with a cross row.
- **Root cause**: `QgsLayoutItemScaleBar` is positioned from its top-left only; the placement formula used a 2 mm margin and ignored the map grid's bottom annotations/ticks. Its default `background=false` also made it read against whatever was beneath it.
- **Resolution**: Bottom clearance is now config-driven (`scale_bar.bottom_clearance_mm`, default 3 mm) and the bar gets a translucent white backing (`setBackgroundEnabled(True)`, `#FFFFFF` @ alpha 235, configurable via `background_color`/`background_alpha`).
- **Prevention**: Treat decorative items as needing their own background when they can overlap map content; keep placement insets in the preset, not in ad-hoc constants.


### [ISSUE-039] Encoding a degree sign through shell heredocs turned graticule labels into "80?" (2026-12-07)
- **Stage**: Cartography / M4 preset authoring
- **Symptom**: Exported maps showed `80?`, `100?`, `120?` instead of `80°`, `100°`, `120°` on the graticule after the new Elsevier/AGU/CN presets were generated.
- **Root cause**: The preset JSON was generated by a PowerShell heredoc piped into Python. The pipe re-encoded the non-ASCII degree character as `?`, so `annotation_expression` contained `concat(format_number(@grid_number, 0), '?')`. JSON itself remained valid, so schema tests passed.
- **Resolution**: Replaced every `'?'` suffix on `annotation_expression` with the real `'°'` using a Python read/text-replace/write pass (JSON `ensure_ascii=False`), then re-rendered the comparison demo and confirmed `80°` labels.
- **Prevention**: Never pass non-ASCII literals through a PowerShell here-string into Python. Write JSON with Python and `ensure_ascii=False`, and add a visual/manual check for graticule text alongside the blank-image diagnostics.

### [ISSUE-040] QgsLayoutItemLegend collapses to one column and overflows the reserved strip (2026-12-07)
- **Stage**: Cartography / M4 legend layout
- **Symptom**: With a multi-class raster + point layer, a legend configured as `columns: 3` or `4` rendered as a single tall column. The item grew past the page bottom, so `export_map` returned `layout_ok=False` ("QgsLayoutItemLegend extends outside the page"), and the later classes were clipped.
- **Root cause**: QGIS fills legend columns by content width and keeps one layer's classes together unless `splitLayer` is enabled. A frame wider than the content therefore stayed in one column, and `QgsLayoutExporter.legendSize()` reported a height larger than the preset strip. Calling `setResizeToContents(True)` made it worse: the item shrank to its own content and then grew past 120 mm on export.
- **Resolution**: `_add_legend` now enables `setSplitLayer(True)` (configurable via `legend.split_layer`), re-applies the requested `columnCount` after `updateLegend()`, and clamps the final width/height to the preset rect using `QgsLayoutExporter.legendSize()` (ISSUE-040 guard). New journal presets reserve 34-40 mm legend strips and 2-4 columns.
- **Prevention**: Treat a legend as content-sized output, not a fixed box: enable layer splitting for multi-class legends, re-measure after column changes, clamp to the page, and assert `layout_ok` in integration tests.

### [ISSUE-041] `legend_title` parameter was ignored because `_add_legend` read only the preset (2026-12-07)
- **Stage**: Cartography / create_map_layout
- **Symptom**: `create_map_layout(legend_title="Legend")` returned the requested title in the report but the exported map still printed the preset default ("图例"), so the report and the artifact disagreed.
- **Root cause**: `_add_legend` set the title from `preset.legend["title"]` and never received the caller's `legend_title`; `build_layout` only patched `legend_report["title"]` after the item was created.
- **Resolution**: `_add_legend(..., title=legend_title)` now uses the caller override first, then the preset, then the default; the report uses the same resolved string.
- **Prevention**: Whenever a report field is derived from a caller parameter, pass that parameter into the builder rather than patching the report afterwards; add a rendered-output assertion for overrides.


### [ISSUE-042] Enabling a preset footer raised UnboundLocalError in footer_rect() (2026-12-07)
- **Stage**: Cartography / M4 Chinese journal footer
- **Symptom**: After enabling `footer.visible=true` on `cn_journal_double`, every `create_map_layout` call failed with `cannot access local variable 'footer' where it is not associated with a value`.
- **Root cause**: `footer_rect()` wrote `footer = preset.footer if isinstance(footer, Mapping) else {}` - it read the not-yet-assigned function-local `footer` instead of `preset.footer`. Unit tests only measured footer height through `map_cell_rects()` (which reads `preset.footer` correctly), so the bug only appeared when the footer was actually rendered.
- **Resolution**: `footer_rect()` now checks `isinstance(preset.footer, Mapping)`; added `test_visible_footer_rect_is_inside_the_page` and a zero-height test for presets without a footer. Re-rendered the CN gallery map and confirmed the `审图号` footer renders bottom-right.
- **Prevention**: Every layout-rect helper must be exercised on a preset with that element visible; keep a test per element (map, title, legend, footer, panel badge).


### [ISSUE-043] Demo gallery saved exports under the *layout* name, not the requested demo name (2026-12-07)
- **Stage**: Packaging / demo gallery
- **Symptom**: `render_journal_gallery.py` produced `elsevier_double.png` and `cn_journal_double.png` instead of the documented `elsevier_double_dem_cities.png` / `elsevier_compare_2x1.png` / `cn_journal_double.png` names (only the compare map matched by accident).
- **Root cause**: `export_map` defaults `stem = layout_name`; the gallery script never passed `filename`, so the first demo (whose layout name is `elsevier_double`) wrote a different filename than its spec.
- **Resolution**: The gallery now passes `filename=spec["name"]` to `export_map`, keeping file names stable even though the layout preset name differs from the demo slug.
- **Prevention**: Any script that promises exact output filenames must pass `filename` explicitly; do not assume the layout name equals the deliverable name.


### [ISSUE-044] Both comparison panels rendered the same top layer (2026-12-07)
- **Stage**: Cartography / M4 multi-panel layouts
- **Symptom**: In `elsevier_compare_2x1.png` panels `a` and `b` were pixel-identical (both Batlow), even though the report listed `Batlow` and `Vik` as separate layers. The caption promised a palette comparison but the figure showed one palette twice.
- **Root cause**: `build_layout()` assigned `map_item.setLayers(visible_layers)` to every map cell, i.e. the same full layer list. There was no per-panel layer concept at all, so every panel drew the top-most layer (Vik was under Batlow and the raster was opaque).
- **Resolution**: Added `resolve_panel_layer_indices()` (pure helper) plus `build_layout(..., panel_layer_indices=...)`. Each layer spec may carry `panel` / `panel_index` / `map_index` (int, label such as `"a"`, or a list for several panels); an explicit `panel_layers=[[0],[1]]` list is also accepted and is exact. Layers without an assignment stay shared across panels (basemaps). Every map item now calls `setKeepLayerSet(True)` **and** `setLayers(panel_layers)`, so each panel renders only its own layers. `create_map_layout` resolves the assignment and reports `maps[i].layer_names`. `scripts/render_journal_gallery.py` marks Batlow `panel: 0`, Vik `panel: 1` and passes `panel_layers=[[0],[1]]`.
- **Prevention**: `test_elsevier_compare_panels_render_different_layers` exports the real PNG, asserts `maps[0].layer_names == ["Batlow"]` / `maps[1] == ["Vik"]`, then compares panel pixel samples (mean colour, dominant colour, >25% differing pixels). Any future change that drops `setKeepLayerSet(True)` or the per-panel `setLayers()` fails immediately.

### [ISSUE-045] Bottom legends clipped the last classes and split a layer across columns (2026-12-07)
- **Stage**: Cartography / M4 legend strip
- **Symptom**: `elsevier_compare_2x1` showed only 4 of 6 Batlow classes and 4 of 6 Vik classes (the last two of each were cut off below the legend frame). `elsevier_double_dem_cities` and `cn_journal_double` split a single layer as 1 entry in column 1 and 4 in column 2.
- **Root cause**: two separate bugs. (a) `_fit_legend_height()` called `QgsLayoutExporter.legendSize()`, which does **not** exist on QGIS 3.44; the exception was swallowed and the legend kept the preset's 40 mm box while its true content needed ~59 mm, so the overflow was clipped at export. (b) `legend.split_layer: true` let QGIS break a layer's classes at a column boundary.
- **Resolution**: `_fit_legend_height()` now measures with `QgsLegendRenderer(model, legendSettings()).minimumSize()` (true mm), then iteratively compacts symbol height/width, box/column spacing and finally the font (floor 5.5 pt) until the content fits; the frame is always >= content + 0.8 mm, so nothing is clipped. `split_layer` is `false` for all three dense journal legends (one clean column per layer) and the presets set `columns: 2`, `symbol_height_mm: 2.8-3.0`, `box_space_mm: 0.6-0.9`. The compare legend strip is 46 mm and the report exposes `content_height_mm`, `content_width_mm`, `split_layer` and `legend_pt`.
- **Prevention**: `test_m4_bottom_legends_are_not_clipped` asserts `split_layer is False`, `height_mm >= content_height_mm - 0.5`, `all_items_within_page` and `layout_ok` for all three presets; unit tests pin `split_layer == False` and the compact legend geometry.

### [ISSUE-046] Panel badge was shifted right of its box and the scalebar backing covered ~25% of a panel (2026-12-07)
- **Stage**: Cartography / map furniture
- **Symptom**: the translucent white badge behind `a`/`b` sat to the right of and below the glyph; in `elsevier_compare_2x1` the scalebar's white rectangle covered roughly a quarter of each panel.
- **Root cause**: (a) the badge label used `setHAlign(AlignLeft)` inside a fixed 5.6 x 6.1 mm box (with `setFixedSize(True)`, a no-op because the setter takes a `QgsLayoutSize`), so the glyph hugged the left edge of an oversized box that QGIS grew downwards. (b) `QgsLayoutItemScaleBar` keeps a default ~35 x 13.8 mm box and paints its translucent background over that whole box regardless of the `setHeight()`/`setLabelBarSpace()` values.
- **Resolution**: The badge is now a tight box (3.8-4.6 mm) with `AlignHCenter|AlignVCenter`, zero-free symmetric margins, `setFixedSize(QgsLayoutSize(...))`, a subtle 0.12 mm outline and an explicit `optical_offset_mm` nudge; the visible box and the glyph box are the same rect. The scale bar sets `setHeight(1.8-2.0)`, `setLabelBarSpace(0.9-1.0)`, `setBoxContentSpace(0.35-0.4)`, `background_alpha 210`, and is then shrunk to `minimumSize()` so the backing hugs the bar (35 x 13.8 -> ~40 x 6 mm; ~25% -> ~4% of the panel).
- **Prevention**: `test_panel_badge_is_compact_and_centred_in_the_frame_corner` and `test_scale_bar_presets_are_compact` pin the geometry; always call `setFixedSize()` with a `QgsLayoutSize`, and shrink `QgsLayoutItemScaleBar` to `minimumSize()` after styling it.

### [ISSUE-047] 190/165 mm maps were a wide strip with large white bars around China (2026-12-07)
- **Stage**: Cartography / M4 page proportions
- **Symptom**: `elsevier_double` (190 x 150 mm) and `cn_journal_double` (165 x 150 mm) rendered a ~50 mm tall map strip with big empty white bands left and right of the data; the figures did not read like Elsevier / Acta Geographica Sinica plates.
- **Root cause**: page heights and title/subtitle heights were chosen independently of the data aspect. `fit_extent_to_aspect()` faithfully matched the frame, so a 1.8:1 frame inside a 1.27:1 page left wide margins, and the 3% extent halo added an extra white band inside the frame.
- **Resolution**: `elsevier_double` is now 190 x 168 mm, `elsevier_compare_2x1` 190 x 126.7 mm and `cn_journal_double` 165 x 161.7 mm, with title/subtitle strips tightened to 7.5-8.5 / 5 mm and compact legend strips (38-46 mm). Map frames now come out at ~1.81:1, matching the 60 x 33 deg data extent to within 0.06. A new `map.extent_padding` preset key (set to `0.0` for these three) removes the interior white halo; the gallery rasterisation now uses the grid bounds 75/20/135/53 instead of 73/18/135/54 so there are no nodata strips.
- **Prevention**: `test_m4_geographic_extent_fills_the_map_frame` compares each frame aspect with the data aspect and pins `extent_padding == 0`; keep page height, title/subtitle and legend strips derived from the frame aspect whenever the data extent changes.

### [ISSUE-048] Desktop Bridge 客户端被系统 HTTP 代理劫持（2026-12-09）
- **发生阶段**：Phase 2 / Desktop Bridge 传输层
- **问题现象**：在设置了 `HTTP_PROXY` / `HTTPS_PROXY` 的机器（公司网络、抓包工具）上，`gismap-mcp` 明明能发现 `127.0.0.1:18765` 的 QGIS 插件，却报 `BRIDGE_UNAVAILABLE` 或长时间挂起；`NO_PROXY` 未生效时更隐蔽。
- **根因分析**：`urllib.request.urlopen()/build_opener()` 默认读取环境代理，环回地址也会被塞进代理，请求根本没到 QGIS 插件。
- **解决方案**：`DesktopBridgeBackend._http_request()` 用 `build_opener(ProxyHandler({}))` 构造显式无代理 opener；`tests/test_desktop_bridge.py::test_proxy_environment_is_bypassed_for_loopback` 在设置死代理的情况下断言仍然直连成功。
- **防复发规则**：任何访问 `127.0.0.1` / `::1` 的 HTTP 客户端必须显式禁用环境代理，禁止依赖 `no_proxy`；新增环回传输必须带“死代理仍可连通”的测试。

### [ISSUE-049] Windows 上被拒绝的环回连接可能表现为超时而非 ECONNREFUSED（2026-12-09）
- **发生阶段**：Phase 2 / Bridge 错误映射与测试
- **问题现象**：连接一个刚关闭的环回端口时，测试期望 `BRIDGE_UNAVAILABLE`，实际得到 `BRIDGE_TIMEOUT`（`reason: 'timed out'`），且连接阶段耗尽了整个超时时间。
- **根因分析**：Windows 防火墙 / 受限沙箱令牌对刚释放的环回端口不一定回 RST，`connect()` 会一直等到超时；Python 只能看到 `TimeoutError`，无法区分“没进程监听”和“对端阻塞”。
- **解决方案**：`_http_request()` 把 `TimeoutError` 与 `reason` 含 `timed out` 的 `URLError` 映射为 `BRIDGE_TIMEOUT`；失败测试改为接受 `BRIDGE_UNAVAILABLE` 或 `BRIDGE_TIMEOUT`，并使用较短的 test timeout；协议文档说明两者的区分是 best-effort。
- **防复发规则**：在 Windows 上不要断言“关闭端口 == BRIDGE_UNAVAILABLE”；客户端/技能应把 `BRIDGE_TIMEOUT` 与 `BRIDGE_UNAVAILABLE` 都视为“桌面桥当前不可用”，同时保留后端重连/回退逻辑。

### [ISSUE-050] Desktop Bridge 不能复用 worker 的 `_release_project()`（2026-12-09）
- **发生阶段**：Phase 2 / QGIS 插件动作分发
- **问题现象**：若插件为了省事直接照搬 `qgis_worker.runner` 的请求循环，每个动作结束都会执行 `QgsProject.instance().clear()`，用户打开的工程、图层、画布与布局会在第一次工具调用后被清空。
- **根因分析**：headless worker 是私有的一次性工程（PIT-002 要求每步清理以释放图层引用）；desktop-live 的工程是**用户资产**，清理语义完全相反。
- **解决方案**：桌面插件在 Qt GUI 线程执行动作，只移除本次动作创建的临时图层，绝不调用 `_release_project()` / `exitQgis()`；`shutdown` 动作在桌面模式返回 no-op；`docs/desktop-bridge.md` 的实现清单第 5 条固化该约束。
- **防复发规则**：共享 dispatch 时把“产物清理”做成后端策略而不是全局收尾；桌面动作测试必须断言调用前后用户工程图层数不被清空，且卸载插件不会退出 QGIS。

## 4. M4 verification snapshot (2026-12-07)

- Full suite: 309 tests pass via `.venv/Scripts/pytest.exe -v` (14 new ISSUE-044..047 tests).
- MCP tool count: 17 (no new tools added).
- Real QGIS gallery: `output_demo/gallery/` contains `elsevier_double_dem_cities`, `elsevier_compare_2x1` and `cn_journal_double` as PNG + PDF + `.qgz` + `.qpt`; all exports report `ok=True`, `layout_ok=True`, `stray_stdout=[]`.
- Visual QA (ISSUE-044..047): comparison panels render Batlow vs Vik independently, all 6 + 6 legend classes are visible, badges are centred, scalebar backings are compact, and the three frames fill ~1.81:1 geography without interior white bands.

## 5. Phase 2.1 Desktop Bridge verification snapshot (2026-12-09)

- MCP-server side implemented: `backends/bridge_protocol.py` (wire helpers,
  discovery, loopback guard), `backends/desktop.py` (`DesktopBridgeBackend`,
  `HybridQGISBackend`, `create_backend`) and `server._default_backend()`.
- Full suite: **376 passed** (309 pre-existing + 67 new Desktop Bridge tests),
  including real QGIS integration (processing, cartography, worker stdout).
- MCP tool count: **17** (unchanged; the bridge adds no new tools).
- Modes: `headless` (default), `desktop`/`desktop-live`, `auto` (bridge first,
  headless fallback only on unavailability). `GISMAP_BRIDGE_*` env vars and the
  `~/.gismap/bridge.json` discovery file are documented in
  `docs/desktop-bridge.md`.
- Companion QGIS plugin is a separate worktree; it must implement the v1.0
  loopback HTTP contract and the GUI-thread action queue described in that doc.
- Test-environment note: under a restricted Windows token, Python 3.12 creates
  `tempfile.mkdtemp()` directories with mode 0700 that the worker/GDAL cannot
  re-enter. Normal developer shells are unaffected; if integration tests fail
  with `unable to open database file` in a fresh `gismap_m2_*` temp directory,
  make the pytest base temp directory accessible (or run outside the restricted
  sandbox). This is a harness/sandbox artifact, not a GISMap bug.

---

### [ISSUE-051] POSIX font scanning missed `.otf` fonts and `fc-list` property prefixes (2026-12-10)
- **发生阶段**：Phase 2.2 / 跨平台字体回退
- **问题现象**：`styling.font_file_candidates()` 使用 `rglob("*.tt[cf]")`，跳过了 `.otf`（如 `NotoSansCJKsc-Regular.otf`、`SourceHanSansSC-Regular.otf`）及大写后缀文件；同时 `runner.check_environment()` 另有一份仅覆盖 Windows/Linux 顶层目录的重复字体表（漏掉 macOS `/System/Library/Fonts/Supplemental` 及 Linux 子目录）。
- **根因分析**：`tt[cf]` 仅匹配 `.ttf`/`.ttc`，且 Linux/macOS 字体均按子目录存放；`fc-list :lang=zh family file` 无 `-f` 格式化时输出会附带 `file=` 前缀。
- **解决方案**：统一由 `styling.py` 维护 `CJK_FONT_CANDIDATES` / `CJK_FONT_FILES` / `font_directories()` / `font_file_candidates()`（大小写无关匹配 `.ttf`/`.ttc`/`.otf`）与 `fc_list_cjk_fonts()`（`fc-list -f "%{family}|%{file}\n" :lang=zh` 并兼容 `file=`），`runner.py` 直接复用。
- **防复发规则**：禁止在 `runner.py` 复制字体表；`tests/test_cartography_helpers.py` 必须用 `tmp_path` 造假字体目录并覆盖 `.otf`/大写后缀/macOS/Linux（禁止直接读宿主 `C:\Windows\Fonts`）。

### [ISSUE-052] 跨平台路径去重与 macOS `/var` -> `/private/var` 符号链接偏差 (2026-12-10)
- **发生阶段**：Phase 2.2 / 跨平台探测与桥接图层去重
- **问题现象**：`qgis_env.py` 原先用 `.lower()` 去重 `python_paths`，在区分大小写的 Linux 文件系统上可能误折叠不同路径；macOS 测试用 `tmp_path`（`/var/folders/...`）与 `installation_from_root()` 内部 `.resolve()` 后的 `/private/var/folders/...` 不一致；`actions.py::_sync_layer` 未先 `realpath` 导致符号链接图层 `replace_existing` 失效。
- **根因分析**：POSIX 上 `os.path.normcase` 保持大小写而 `.lower()` 强行小写；macOS `/var`、`/tmp` 为指向 `/private/...` 的符号链接。
- **解决方案**：`qgis_env.py` 使用 `os.path.normcase(os.path.normpath(...))` 去重，并按平台隔离 `OSGEO4W_ROOT` / `DYLD_*` / `LD_LIBRARY_PATH`；`actions.py::_layer_source_key()` 先 `os.path.realpath` 再 `normcase`；`tests/test_qgis_env.py` 与 `tests/test_qgis_desktop_plugin.py` 补充对应回归断言。
- **防复发规则**：跨平台路径比较必须使用 `os.path.normcase(os.path.realpath(...))` 或双方 `.resolve()`，禁止直接 `.lower()` 或硬编码反斜杠 `\\` 断言 `PYTHONPATH`。

### [ISSUE-053] POSIX 下 `ThreadingHTTPServer` 端口重启未显式开启 `allow_reuse_address` 与 GDAL `.exe` 硬编码 (2026-12-10)
- **发生阶段**：Phase 2.2 / CI 与桌面插件跨平台加固
- **问题现象**：Linux/macOS 上 `BridgeHTTPServer` 停机后立即在同端口重启可能遇到 `TIME_WAIT` (`EADDRINUSE`)；集成测试 `test_qgis_integration.py` / `test_cartography_integration.py` 硬编码 `ogr2ogr.exe` / `gdal_rasterize.exe`，导致 Linux CI 跳过栅格与 GeoPackage 用例。
- **根因分析**：服务端未显式锁定 `allow_reuse_address = True`；Windows 初期测试直接拼 `.exe` 后缀。
- **解决方案**：`bridge_server.py` 为 IPv4/IPv6 HTTPServer 子类显式设置 `allow_reuse_address = True` 并在 POSIX 写入 `bridge.json` 时强制 `0o600`；集成测试改为跨平台探测 `ogr2ogr` / `gdal_rasterize`（兼容 `.exe` 与无后缀及 `PATH`）。
- **防复发规则**：集成测试禁止硬编码 `.exe` 路径；涉及监听端口重启的测试需覆盖同端口立即重绑。

### [ISSUE-054] Windows Python 3.10 子进程缺少 `SYSTEMROOT` 触发 `_Py_HashRandomization_Init` 崩溃 (2026-12-10)
- **发生阶段**：Phase 2.2 / GitHub Actions `windows-latest` Python 3.10 CI
- **问题现象**：`tests/test_backend.py` 在 Python 3.12 全绿，但在 `windows-latest` Python 3.10 全部报 `WorkerCrashed`，`stderr` 为 `Fatal Python error: _Py_HashRandomization_Init: failed to get random numbers to initialize Python`。
- **根因分析**：`test_backend.py` 传入仅含 `PATH` 与 `FAKE_GISMAP_SRC` 的极简 `env`，`build_env()` 未保留 Windows 系统变量 `SYSTEMROOT`；Python 3.10 在 Windows 初始化随机种子时依赖 `SYSTEMROOT` 加载系统加密 DLL。此外 `headless.py` 读取 `returncode` 前未 `poll()`/`wait()` 且未先停 stderr 收集线程，导致错误展示为 `exit code None`。
- **解决方案**：`qgis_env.build_env()` 在 Windows 保留缺失的 `SYSTEMROOT` / `WINDIR` / `COMSPEC` / `PATHEXT` / `SYSTEMDRIVE`；`headless.py` 在 stdout EOF 时先 `poll()`/`wait(0.5)` 并等待 stderr collector 刷新后再抛出 `WorkerCrashed`；`tests/test_qgis_env.py` 补充回归断言。
- **防复发规则**：构造 Windows 子进程隔离环境时不得剥离 `SYSTEMROOT`；CI 矩阵需持续覆盖 Python 3.10 与 3.12。

### [ISSUE-055] QGIS 3.34 LTR 无 `Qgis.LegendComponent`（需兼容 `QgsLegendStyle`） (2026-12-10)
- **发生阶段**：Phase 2.2 / GitHub Actions `linux-qgis-integration`（Ubuntu 24.04 QGIS 3.34 LTR）
- **问题现象**：M1/M2 与 `style_layer` 在 Ubuntu QGIS 3.34 全通过，但 17 项 `create_map_layout` 集成用例报 `AttributeError: type object 'Qgis' has no attribute 'LegendComponent'`。
- **根因分析**：`Qgis.LegendComponent` 在 QGIS 3.36+ 引入；QGIS 3.28–3.34 LTR 仅暴露 `QgsLegendStyle.Title / Group / Subgroup / SymbolLabel`。
- **解决方案**：`layout._legend_components()` 优先取 `getattr(Qgis, "LegendComponent", None)`，缺失时回退 `QgsLegendStyle`；`tests/test_cartography_helpers.py` 新增双版本回退单元测试。
- **防复发规则**：`layout.py` 新增 `Qgis.<Enum>` 引用时需确认兼容 `qgisMinimumVersion=3.28` 或加 `getattr` 回退，并由 `linux-qgis-integration` CI 持续守护。

### [ISSUE-056] `dev` 依赖缺失 `pillow` 导致 `linux-qgis-integration` 失败 (2026-12-10)
- **发生阶段**：Phase 2.2 / GitHub Actions `linux-qgis-integration`
- **问题现象**：`tests/test_cartography_integration.py::test_elsevier_compare_panels_render_different_layers` 报 `ModuleNotFoundError: No module named 'PIL'`（该任务其余 66 项均已通过）。
- **根因分析**：`_sample_panel_colors()` 使用 `from PIL import Image` 校验双栏出图差异，而 `pyproject.toml` `[project.optional-dependencies] dev` 仅声明了 `pytest>=8.0`。
- **解决方案**：在 `pyproject.toml` `[project.optional-dependencies] dev` 中补充 `"pillow>=10.0"`，保持运行时核心 `dependencies`（`mcp>=1.0,<2`）极简不变。
- **防复发规则**：集成测试引入的第三方辅助库必须同步声明在 `dev` 可选依赖中，确保 `pip install -e ".[dev]"` 洁净环境可直接跑通。

### [ISSUE-057] 投影坐标系（如 CGCS2000 `EPSG:4526`）出图时地图框错用 WGS84 经纬度 `bbox` 导致画框留白与 `0–2 m` 比例尺 (2026-12-10)
- **发生阶段**：实际长株潭 CGCS2000（`EPSG:4526`）专题制图多模态视觉检查
- **问题现象**：`create_map_layout` 传入 `EPSG:4526` 图层后，`export_map` 自动化诊断返回 `ok=True`，但打开导出的 PNG 发现地图框完全空白，比例尺显示 `0 — 1 — 2 m`。
- **根因分析**：
  1. `create_map_layout` 把用于中国合规判定的 `bbox_wgs84`（经纬度 `111.89..114.26`）误传给 `build_layout(..., bbox=...)` 及 `_bind_layout_layers`；
  2. `build_layout` 先按经纬度设置 `map_item.setExtent`，随后才 `map_item.setCrs(EPSG:4526)`，导致地图缩放至赤道附近 `111 m × 26 m` 极小窗口；且 `build_project` 未设定 `project.setCrs`，`_combined_extent` 未统一跨 CRS 图层范围，`_add_grid` 用米制跨度计算经纬度格网间距。
- **解决方案**：在 [layout.py](../../src/gismap_mcp/qgis_worker/layout.py) 分离 `bbox_project`（地图布局）与 `bbox_wgs84`（合规判定与 `EPSG:4326` 格网间距换算）；`build_project` 与 `build_layout` / `_bind_layout_layers` 先设 CRS 再设 Extent，并在 `_combined_extent` 中统一投影变换；在 `tests/test_cartography_helpers.py` 与 `tests/test_cartography_integration.py` 补充投影出图回归测试。
- **防复发规则**：所有涉及中国 CGCS2000 投影图层的 `create_map_layout` 测试均需验证地图框中心区像素非空白且比例尺单位为 `km`。

### [ISSUE-058] QGIS `native:rastercalc` 拒认 `exp(...)` 表达式及 `style_layer` 缺乏离散栅格分类标签能力 (2026-12-10)
- **发生阶段**：MCP 桥梁能力补强与端到端 MCDA 适宜性分析实战
- **问题现象**：通过 MCP `raster_calculator` 执行 `100 * exp(-dist@1 / 2200)` 触发 `Error parsing formula`；`style_layer` 仅支持 `singleband_pseudocolor` 数值刻度，无法给离散分级栅格（`0..5`）配置中文类别名称；竖向（南北跨度大）区域使用 `cn_journal_double` 会出现大面积左右白边。
- **根因分析**：QGIS `native:rastercalc` 与 `qgis:rastercalculator` 支持 `ln()` 与 `^` 而不内置 `exp()`；`styling.apply_raster_style()` 未接入 `QgsPalettedRasterRenderer`。
- **解决方案**：
  1. 在 [processing.py](../../src/gismap_mcp/qgis_worker/processing.py) 新增 `normalize_raster_expression()`，安全改写 `exp(x)` 为 `(2.718281828459045 ^ (x))`；
  2. 在 [styling.py](../../src/gismap_mcp/qgis_worker/styling.py) 新增 `renderer="paletted"`（基于 `QgsPalettedRasterRenderer`），并支持矢量透明填充 `transparent` 与线宽 `stroke_width`；
  3. 在 [layout_presets.json](../../src/gismap_mcp/templates/layout_presets.json) 新增 `cn_journal_double_portrait`、`cn_journal_compare_2x1_portrait`、`elsevier_compare_2x1_portrait` 三个内置竖版/高面板模板。
- **防复发规则**：适宜性建模中的离散分区与指数衰减标准化必须优先通过上述原生 MCP 工具接口直接完成并经 `pytest` 回归覆盖。

## 6. Phase 2.2 Cross-Platform & CI verification snapshot (2026-12-10)

- Cross-platform runtime (`src/gismap_mcp/qgis_env.py`, `styling.py`, `runner.py`, `backends/headless.py`):
  - Full macOS `QGIS[-LTR].app` bundle support (`Contents/MacOS`, `Contents/Resources`, Framework Python, `DYLD_*`), Linux/Conda (`CONDA_PREFIX`, `qgis_process` `PATH` lookup, `LD_LIBRARY_PATH`, Qt5/Qt6 plugin dirs), and Windows-only `OSGEO4W_*` isolation.
  - Unified CJK font discovery & fallback across Windows/macOS/Linux (`.ttf`/`.ttc`/`.otf` + bounded `fc-list`) and resilient headless `cwd` fallback.
- GitHub Actions CI & desktop bridge hardening (`.github/workflows/ci.yml`, `qgis_desktop_plugin/`, `pyproject.toml`):
  - Matrix `unit-and-contract` on `ubuntu-latest`, `macos-latest`, `windows-latest` (Python `3.10`, `3.12`), isolated `packaging` wheel/sdist build & install probe, and `linux-qgis-integration` (`qgis` + `python3-qgis` + `fonts-noto-cjk` under `QT_QPA_PLATFORM=offscreen`, using `[project.optional-dependencies] dev` with `pytest>=8.0` and `pillow>=10.0` while keeping runtime `dependencies` at `mcp>=1.0,<2`).
  - `BridgeHTTPServer` `allow_reuse_address = True`, POSIX `0o600` discovery state permissions, symlink-safe `_layer_source_key()`, and portable cross-platform docs (`README.md`, `docs/client-setup.md`, `qgis_desktop_plugin/README.md`).
- Full suite (Windows): **445 passed, 3 skipped** (the 3 skips are POSIX `0o600` mode, Windows symlink privilege, and case-insensitive FS dedupe — all targeted for Linux/macOS CI).
- MCP tool count: **17** (unchanged; `compileall` and clean `stdout` import probe verified).

### [ISSUE-059] Turbo 静默回退与空间统计偏差（2026-12-13）

- **发生阶段**：P6.3 审查后的科学计算回归。
- **问题现象**：异网格计算悄悄回退，重叠面漏计，裁切后分类值溢出，KDE 边界漏点，DEM 空洞旁出现伪影，墨卡托面积失真。
- **根因分析**：重投影引用未初始化变量，单层分区编号无法表达重叠关系，缺失 CRS 编号被视作匹配。计算未区分空值与有效零值，面积和坡度也依赖坐标单位及投影方法。
- **解决方案**：GDAL MEM 对齐并保留空值，完整 CRS 比较与 STRtree 面内部相交检测，重叠或小分区交给原生算法。裁切按需升型，KDE 扩边后裁回并独立计算覆盖范围。山体阴影使用局部中心值补邻域和正弦平方权重，在算法分流前检查地理 CRS。面积统计拒绝墨卡托并为未确认等积的投影返回警告。
- **防复发规则**：同时验证实际算法 ID 和数值。用 `tests/test_turbo_parity.py` 对照 Turbo 与原生 QGIS，用 `tests/test_turbo_clip_kde.py`、`tests/test_hillshade_science.py`、`tests/test_map_chart_area.py` 验证边界条件。

### [ISSUE-060] 同一轮多个 Qt 步骤被提交到线程池（2026-12-13）

- **发生阶段**：并行 DAG 与批处理。
- **问题现象**：多个独立的检查、几何修复或制图步骤可能在子线程创建 Qt 对象。
- **根因分析**：检查与修复被列为免锁任务，调度器每轮只挑出首个主线程步骤，其余全部提交线程池。
- **解决方案**：移除两项免锁声明，延后执行其他需要主线程的步骤，保留可并发任务的并行度。
- **防复发规则**：用多个同时就绪的步骤断言线程身份，单独检查锁标志无法覆盖调度错误。

### [ISSUE-061] 高分辨率栅格整列错位（2026-12-13）

- **发生阶段**：Turbo 栅格计算差分复核。
- **问题现象**：两行相同的 [1, 2, 3]，第二幅东移一个 5e-7° 像元后相加仍得 [2, 4, 6]。
- **根因分析**：固定 1e-6 地图单位的绝对容差大于像元宽度。
- **解决方案**：严格比较六个仿射变换系数，不一致时重新对齐，删除无调用的旧比较函数。
- **防复发规则**：tests/test_turbo_parity.py 断言结果为 [NoData, 3, 5]，同时确认使用了快路径。

### [ISSUE-062] Windows 无头导出替换英文字体（2026-12-13）

- **发生阶段**：长株潭双语布局 PDF 验收。
- **问题现象**：QPT 声明 Arial，英文 PDF 实际只嵌入微软雅黑。
- **根因分析**：offscreen Qt 字体库缺少 Arial，原注册逻辑只补充了中文字体。
- **解决方案**：在 Windows 字体库缺少 Arial 时注册常规和粗体文件。
- **防复发规则**：scripts/phase7_boards.py 检查实际 PDF 字体流，保留 prepress.json。两张样图的最小描边为 0 mm，属于设备相关细线，印刷前仍需打样。EPSG:4526 的像元面积为投影近似值。

### [ISSUE-063] 图例零宽描边与指北针细线（2026-12-13）

- **发生阶段**：P7.1 三分支集成验收。
- **问题现象**：两张长株潭样图各有 6 条零宽描边，修复图例后仍有 33 条低于 0.08 mm 的描边。
- **根因分析**：图例色块使用设备线宽，默认指北针含缩小后过细的排线。
- **解决方案**：设置图例边线宽度，默认指北针改用内嵌填充路径，保留用户指定 SVG。PDF 诊断区分透明描边、空路径和实际细线。
- **防复发规则**：两套示例脚本检查导出 PDF 的零宽与细线计数。人工核对箭头显示，避免要素缺失造成虚假通过。

### [ISSUE-064] 极小像元坡度失真（2026-12-13）

- **发生阶段**：P7.1 跨分支数值回归。
- **问题现象**：像元间距为 1e-13 时，朝西单位坡面在正面照明下返回 0.707107。
- **根因分析**：固定阈值将微小的有效间距替换为 1。
- **解决方案**：保留有效间距，拒绝非有限或零间距。
- **防复发规则**：tests/test_synthetic_maps.py 用三个数量级验证相同物理坡度及光照。

### [ISSUE-065] 普通图例零宽与窄版站号缺失（2026-12-13）

- **发生阶段**：Phase 7.2 跨领域成图验收。
- **问题现象**：普通栅格图例仍有零宽色块边框。首次集成的 89 mm 城市群图和生态图均通过线宽检查，但只显示 22 和 21 个站号。
- **根因分析**：边框修复只在统计面板中生效。点位靠近图框时缺少标注与图饰的共同空间，原有预检没有验证文字内容。
- **解决方案**：统一在图例创建时设置栅格边框。窄版自动点位布局预留外围空间，保留用户指定范围。未指定图幅的系列图沿用原面板字号。
- **防复发规则**：scripts/p72_benchmark.py 校验六幅点位图的 24 个站号和英文图例。保留 test_curated_series_labels_and_scale 的 8.5 pt 断言。

### [ISSUE-066] 多尺度引线与统计面板边界（2026-12-13）

- **发生阶段**：Phase 7.5 工作树集成。
- **问题现象**：六框引线穿过其他详图。小提琴图把极小量值误判为常数，大样本窄带宽下两个峰均消失。旧版标签列宽侵入新版数值列。
- **根因分析**：引线未将其他图框视为障碍。密度估计采用固定绝对阈值和分箱中心近似。面积列起点调整后，旧版 22 mm 标签框超出了可用宽度。
- **解决方案**：逐段避障，无路时保留色框并报告原因。按块累计原始观测值的高斯核贡献，移除固定单位阈值。52 mm 面板采用 19.5 mm 标签列，留出 1 mm 间距。
- **防复发规则**：用 scripts/p75_benchmark.py 检查详图交叉，tests/test_p75_plots.py 检查尺度不变性和大样本窄峰，tests/test_p71_visual.py 核对图文边界。

### [ISSUE-067] 栅格表达式参数与参考图迁移（2026-12-13）

- **发生阶段**：计算模块拆分与 Phase 8 集成。
- **问题现象**：表达式中的额外位置参数可能写入输入数组。跨主题参考图的配色可能覆盖用户指定色带。
- **根因分析**：部分 NumPy 函数接受位置参数 out。图框结构和专题颜色需要分别判断。
- **解决方案**：限制函数元数，独立记录网格来源并保留显式专题样式。
- **防复发规则**：执行栅格表达式回归、tests/test_reference_index.py 和 scripts/p8_reference_check.py，复核三联图的网格与色带。

### [ISSUE-068] 中文意图里的缓冲距离被正则边界吞掉（2026-12-13）

- **发生阶段**：Phase 11.0 智能空间分析工作流 / 意图解析。
- **问题现象**：`"对点做1000米缓冲区并裁剪到研究区"` 能识别为缓冲目标，却报缺少缓冲距离；英文 `"buffer points by 1 km"` 正常。
- **根因分析**：距离正则以 `(?<![\w.])` 作为数字前的边界，而 Python 正则默认 Unicode 模式下汉字属于 `\w`，`做` 紧贴 `1000` 导致匹配失败；同理 `km\b` 在 `"1km范围"` 中因 `m` 与汉字都是 word 字符而失败。
- **解决方案**：`analysis_planner._DISTANCE_RE` / `_BARE_NUMBER_RE` / `_UNSUPPORTED_DISTANCE_RE` 改用只针对 ASCII 的 `(?<![0-9A-Za-z_.])` 与 `(?![0-9A-Za-z_.])` 边界，并对单位尾部使用 `(?![A-Za-z])`；中文单位按子串直接匹配。
- **防复发规则**：涉及中英文混合文本的词边界不得使用 `\b` 或 `[\w]`；新增意图解析测试必须同时包含紧贴汉字的数字（如 `做1000米`、`1km范围`）与英文空格写法。

### [ISSUE-069] 分块计算仍可能累积 GDAL 缓存（2026-12-14）

- **发生阶段**：Phase 12.0 大栅格计算。
- **问题现象**：逐块释放数组后，进程仍可能保留大量已读取的栅格块。
- **根因分析**：GDAL 块缓存属于进程，生命周期与单个数组不同。
- **解决方案**：按窗口读取对齐栅格，临时限制缓存，在 `finally` 中恢复原值并清理写入失败的产物。
- **防复发规则**：同时测试成功和中途写入失败后的缓存值，核对 NoData 数量、像元结果和进程峰值内存。

### [ISSUE-070] 旧版 MCP 缺少 FastMCP（2026-12-14）

- **发生阶段**：Phase 12.0 独立安装验收。
- **问题现象**：安装成功后导入服务时报 `ModuleNotFoundError: mcp.server.fastmcp`。
- **根因分析**：原依赖下限允许解析到 1.1.3，开发环境中的 1.30.0 掩盖了此问题。
- **解决方案**：将下限调整到经过验证的 1.30.0，保留 2.0 上限。
- **防复发规则**：检查 wheel 依赖元数据，并分别启动 wheel 和源码包安装的服务，验证 17 个工具和环境诊断。

### [ISSUE-071] 图内有净空却始终保留右侧图例栏（2026-12-14）

- **发生阶段**：长株潭多图层综合图复核。
- **问题现象**：左下方留白足够，图例仍独占右栏，自动碰撞检查未报错。
- **根因分析**：规划阶段按 14 项估计图例高度并设置 external_only，渲染阶段跳过了实际图例和占用掩膜的比较。
- **解决方案**：自动单图以全宽图框试放实际图例，避开数据、标注和图饰。无足够空间则回退原布局。
- **防复发规则**：运行 test_auto_side_legend_uses_only_clear_map_space 和 scripts/phase125_maps.py，核查图例实际位置、图框宽度与比例尺间距。

### [ISSUE-072] 发行包包含旧版需求文档（2026-12-14）

- **发生阶段**：0.8.1 本地候选包审查。
- **问题现象**：wheel 的 METADATA 与源码包的 PKG-INFO 均展示了早期需求文档。
- **根因分析**：项目 readme 指向旧 PRD，构建器和校验器共同使用该路径，二者一致仍可能选错说明文件。
- **解决方案**：改用根目录 README.md。测试独立打开两类归档，直接与仓库 README 正文比较。
- **防复发规则**：执行 scripts/check_hygiene.py 和 tests/test_phase125_install.py。新增模块须同步登记 scripts/release_inputs.py，构建器会拒绝遗漏项。

### [ISSUE-073] 干净检出缺少发布文档（2026-12-14）

- **发生阶段**：0.8.1 发布前检查。
- **问题现象**：本地工作区可通过检查，但提交 0351b9c 缺少检查脚本、示例测试和 README 引用的指南。
- **根因分析**：文档迁移仍留在暂存区，部分补充记录尚未暂存。工程日志中的绝对链接也依赖本机目录。
- **解决方案**：一并提交迁移和补充记录，将源码链接改为相对路径。
- **防复发规则**：发布前核对 git status 和提交中的文档清单，提交后再运行卫生检查与示例测试。

### [ISSUE-074] 只读栅格调用新增统计旁文件（2026-12-16）
- **发生阶段**：0.8.2 A01 输入目录前后核对。
- **问题现象**：在 Windows QGIS 3.44.15 上，17 项调用都成功，但 values.tif 旁新增 .aux.xml。独立副本分别复现 inspect_layer、zonal_statistics，raster_calculator 对照未新增。
- **根因分析**：读取统计信息时 GDAL PAM 在关闭数据集时持久化波段统计，单独校验 TIFF 哈希无法发现。
- **解决方案**：无头 Worker 对直接传入、无 PAM 旁文件的独立 TIFF 请求临时关闭 PAM，结束后恢复配置。保留已有旁文件的读取语义。使用全新输入目录复跑 17 项，目录和内容不变。
- **防复发规则**：scripts/benchmark082.py 核验整个输入目录，包含新建文件。涉及已有 PAM、混合数据集或项目内间接引用时须单独验证。

### [ISSUE-075] 语义过滤影响同单位分项核对（2026-12-16）
- **发生阶段**：0.8.2 A03 制图回归。
- **问题现象**：含常量分项的合法面积构成无法自动识别为 ranked。
- **根因分析**：把分级设色候选过滤应用到了加法分项。
- **解决方案**：保留原来的同单位和逐行合计核对，单字段自动分级单独过滤。
- **防复发规则**：保留 test_ranked_recipe_links_real_print_labels 的合计正反例。

### [ISSUE-076] PDF 整点页框误差（2026-12-16）
- **发生阶段**：0.8.2 A06 出版检查。
- **问题现象**：89 mm PDF 页宽读回为 252 pt，浮点换算后未通过 0.1 mm 门限。
- **根因分析**：Qt 将 PDF 页框量化到整数点。
- **解决方案**：有 pypdf 的 QGIS 环境对单页半点内的误差恢复精确页框，保留内容坐标，返回 page_box 状态。
- **防复发规则**：scripts/publication082.py 读回 89 与 180 mm 页框，核对矢量内容和图例。

### [ISSUE-077] 错误 Token 偶发被报告为服务不可用（2026-12-16）
- **发生阶段**：0.8.2 G05 Windows Bridge 契约回归。
- **问题现象**：本机 80 次错误凭据请求中 2 次为 WinError 10053。
- **根因分析**：拒绝 POST 时正文尚未读完，WinSock 可能在客户端收到 401 前中止连接。
- **解决方案**：凭据校验失败后仅限时丢弃小型定长正文，不解析、不执行，仍返回 401。修改后同组 80/80 正确拒绝。
- **防复发规则**：test_bridge_e2e.py 连续 20 次错误凭据并断言主线程零调用。该测试使用模拟界面，不代表真实桌面验收。

### [ISSUE-078] 制图性能对照样本未固定填色（2026-12-16）
- **发生阶段**：0.8.2 A07 跨进程 PNG 比对。
- **问题现象**：相同范围与几何的两次导出在地图区域像素不同。
- **根因分析**：未提供符号时 QGIS 会选择随机默认颜色，两个样本的主色分别为 RGB(190,207,80) 与 RGB(141,90,153)。
- **解决方案**：在 benchmark082.py 对照样本中显式指定同一填色。
- **防复发规则**：跨进程制图比较固定颜色、输入、字体及输出尺寸，逐像素核对。

### [ISSUE-079] 连续栅格缺少有效波段统计（2026-12-16）
- **发生阶段** 0.8.2 A02 真实栅格检查。
- **问题现象** 有效数据的波段统计返回空值。
- **根因分析** QGIS 绑定中统计量可能是属性。直接按方法调用会触发异常，进入空统计分支。
- **解决方案** 统一读取属性和可调用对象，随后进行有限值检查。
- **防复发规则** 用带 NoData 的连续栅格核对最大值，同时验证源目录未新增旁文件。

### [ISSUE-080] Python 3.14 下 `runner.py` 提前导入 `traceback` 导致 `inspect.py` 遮蔽标准库（2026-12-16）
- **发生阶段**：0.8.2 跨平台 CI（Ubuntu 26.04 `linux-qgis-integration`，Run `49787849306`）
- **问题现象**：`ubuntu-latest`（Ubuntu 26.04）系统 `/usr/bin/python3` 为 Python 3.14，QGIS 3.40.15 Worker 启动即以退出码 `1` 崩溃（`WorkerCrashed`），集成测试 20 failed、126 error、12 passed（975 deselected），并导致后续 G02 断网步跳过。报错链为 `runner.py -> import traceback -> _colorize -> dataclasses -> import inspect -> qgis_worker/inspect.py -> turbo -> raster_ops -> turbo_runtime -> from dataclasses import dataclass`，抛出 `ImportError: cannot import name 'dataclass' from partially initialized module 'dataclasses'`。
- **根因分析**：ISSUE-001 虽已在 `runner.py` 顶部清理 `sys.path` 中的 `_SCRIPT_DIR`（`qgis_worker/`），但 `import json`、`import traceback`、`from pathlib import Path`、`from typing import Any` 仍位于清理之前。Python 3.12 下 `traceback` 未触发 `inspect` 导入；Python 3.14 的 `traceback` 依赖 `_colorize -> dataclasses -> inspect`，在清理 `sys.path[0]` 前即命中同名业务模块 `qgis_worker/inspect.py`（注：在环境变量层面强制 `PYTHONSAFEPATH=1` 的参考补丁未合入本次冻结提交）。
- **解决方案**：冻结提交 `303f05d` 仅修改 [runner.py](../../src/gismap_mcp/qgis_worker/runner.py)，将 `import json`、`import traceback`、`from pathlib import Path`、`from typing import Any` 与 `encode_frame` 一并移至移除 `_SCRIPT_DIR` 并插入 `_PACKAGE_PARENT` 之后。经本机 Python `3.14.10` 引导探针（`returncode=0`，解析标准库 `inspect.py`）、`ruff`、`check_hygiene.py` 及 GitHub Actions `49789615062`（`linux-qgis-integration` 158/158 + G02 10/10）验证通过。
- **防复发规则**：Worker 入口在完成 `sys.path` 清理与包父路径注入前，仅允许导入 `os`、`sys`（及 `__future__`），严禁提前导入任何其他标准库或第三方模块；跨版本发布前需在目标运行时的最新 Python 次版本（含 3.14）执行实际引导冒烟检查。

### [ISSUE-081] 复算时决策记录接口参数不匹配（2026-12-16）
- **发生阶段** B03 迁移输入后的真实 QGIS 复算。
- **问题现象** 缓冲裁剪和栅格分区均通过预检，执行时 `build_planned_decisions` 拒绝 `goal_kind` 关键字。
- **根因分析** 复算入口将各字段分别传入，B01 接口接收完整计划和参数来源。
- **解决方案** [复算入口](../../src/gismap_mcp/qgis_worker/analysis_reproducibility.py) 先组装冻结计划，再按 B01 签名构建决策记录。复用原配方复测，两例共 7 个输出比对无差异。
- **防复发规则** [B03 集成测试](../../tests/test_b03_integration.py) 同时覆盖计划预检和真实执行，逐项核对输出与审计记录。

### [ISSUE-082] MCP 拒绝分析配方目录参数（2026-12-16）
- **发生阶段** B03 的 `run_qgis_algorithm` 接入。
- **问题现象** 直接调用 Worker 可以生成配方，MCP 入口却对 `recipe_dir` 和 `recipe_input_root` 返回 `UNKNOWN_PARAMETER`。
- **根因分析** Worker 在校验前移除了两个参数。MCP 入口先校验原请求，公共参数表和算法检索均缺少这两个字段。
- **解决方案** 在公共参数表和检索结果登记两个可选字段。MCP 与 Worker 共用 [validate_public_paths](../../src/gismap_mcp/qgis_worker/analysis_parameters.py)，解析真实路径后检查目录独立性、空目录和输入归属。
- **防复发规则** 在 [派发前测试](../../tests/test_phase11_engine.py) 断言无效请求不调用 Worker。在 [stdio 集成测试](../../tests/test_b03_integration.py) 先确认预检零写入，再生成配方、迁移输入并在干净虚拟环境复算。

### [ISSUE-083] 公开案例关联缺失记录时 Worker 退出（2026-12-17）
- **发生阶段** B05 R01 县域人口与面积表的缺失值测试。
- **问题现象** Windows QGIS 3.44.15 使用 `native:joinattributestable` 处理未匹配项时，Worker 退出码为 3221226505。
- **根因分析** 故障可定位到此输入的原生关联路径，底层崩溃原因仍未确认。
- **解决方案** [矢量案例](../../examples/090/vector/cases.py) 使用 `qgis:executesql` 左连接。该调整只覆盖样例，未修改底层原生算法。
- **防复发规则** 保留三种缺失反例，核对所有 GEOID 和空值，禁止将缺失人口、面积解释为零。

### [ISSUE-084] 地形案例的版式与数值校验（2026-12-17）
- **发生阶段** B05 R02、R03、R06 本机开发。
- **问题现象** OGR 字段枚举不兼容、坡度误差超出通用容差，另一次运行提示版式缺少 page。
- **根因分析** 绑定版本的字段读取方式、Float32 加权求差的舍入和版式结构均需单独检查。
- **解决方案** [参照脚本](../../examples/090/terrain/reference.py) 按当前绑定读取字段，以已知梯度平面及真实坡度验证角度容差。[版式](../../examples/090/terrain/layout_presets.json) 定义明确的页面尺寸。
- **防复发规则** 保留 40 个有效平面像元、缺测区域、每种分类、图面尺寸和布局复核断言。

### [ISSUE-085] 两版 GDAL 的 DEM 重采样结果不同（2026-12-17）
- **发生阶段** B05 Linux 容器断网双轮复验。
- **问题现象** 两轮均为 3/6。西区、东区的分类计数一致，但 R06 最低等级从预期 6,406 个像元变为 6,144 个。地形组在正式制图前停止。
- **根因分析** 相同源文件、投影、网格和双线性方法下，GDAL 3.10.3 与 3.13.3 自动选择的采样尺度出现差异。固定尺度后两端预检值均恢复。
- **解决方案** 在 [geo.py](../../examples/090/terrain/geo.py) 对标称 30 m 到 30 m 的高程变换显式指定 `XSCALE=1`、`YSCALE=1`，保留原冻结值、分级和容差。
- **防复发规则** 两端均须逐项比对 `expected.json`，先过独立参照检查再执行并核验全部类别。此设置仅适用于本例，其他分辨率需另行确定。

### [ISSUE-086] 安装版的 MCP 依赖覆盖 QGIS 自带的 NumPy（2026-12-17）
- **发生阶段** B06 Linux 断网容器从全新 uvx 缓存运行本地 wheel。
- **问题现象** 工具可列出，首次环境检查返回 `WORKER_CRASHED`。Python 3.13 尝试加载为 3.12 编译的 NumPy 扩展。旧探针异常退出时 uvx 子进程仍持有标准流，已停止该测试容器。
- **根因分析** 后端把服务器包的上级目录插到 Worker 的 PYTHONPATH 最前。安装后该目录包含整个服务器环境的第三方依赖。
- **解决方案** [后端](../../src/gismap_mcp/backends/headless.py) 保留 QGIS 构造的搜索路径。[入口](../../src/gismap_mcp/qgis_worker/runner.py) 仅在导入 GISMap 顶层包时短暂加入父目录。探针出错时先关闭输入，给子进程退出时间。
- **防复发规则** 保留[独立解释器测试](../../tests/test_b06_offline.py)和跨 Python 小版本的断网安装实测。重建后五阶段重跑，跨平台单面缓冲须同时核对外包框、半径、去除单部件封装后的 WKB 摘要，并保留原始几何摘要。

### [ISSUE-087] QGIS 3.40 缺失填洼时 B04 水文建议被 `native:slope` 抢占首位（2026-12-17）
- **发生阶段** 0.9.0 提交 `9f2a93c` 跨平台 CI（Run `49982071838` `linux-qgis-integration`）及本机 `gismap-b05:local`（QGIS `3.40.6-Bratislava`）B04 15 场景回归。
- **问题现象** `test_real_registry_evaluates_15_frozen_contexts` 在 `th_02_dem_projected_hydro_prep` 失败：`native:slope`（165 分）以 1 分之差排在 `gdal:contour`（164 分）之前；进一步核验后续用例发现，`th_05_watershed_missing_provider_neg` 在 QGIS 3.40.6 虽已将 `gdal:contour` 排在首位（154 分），但因 QGIS 3.40 无 `native:fillsinkswangliu`（379 个算法中仅 `gdal:fillnodata` / `native:fillnodata` 为缺测插值，无水文填洼），冻结语料 `th_05.expected_rank1_any` 仅列 `native:fillsinkswangliu` 导致硬断言受阻。
- **根因分析** 一是[规则目录](../../src/gismap_mcp/templates/next_steps_rules.json)中 `terrain_slope_native` 误含 `"水文"`/`"hydrology"` 关键词且 `base_score=88` 高于 `terrain_contour_gdal`（77），同时[排序引擎](../../src/gismap_mcp/qgis_worker/analysis_next_steps.py) `_score_rule` 对 `terrain` 与 `hydrology`/`hydrology_prep` 给出相同域加分（+15），使坡度在水文目标下以 165 > 164 压过等高线；二是 `native:fillsinkswangliu` 在 QGIS 3.40 中尚未内置（`ALGORITHM_NOT_INSTALLED`），而 `th_05` 集成断言未区分精确查验缺失后的 Top-3 备选。
- **解决方案** 从 `terrain_slope_native` 移除 `"水文"`/`"hydrology"` 关键词，明确 `terrain_contour_gdal` 仅用于地形等高线检查（不替代填洼或流域分析），并在 `_score_rule` 中对 `hydrology`/`hydrology_prep` 目标仅向水文能力组给全额 +15 加分（非水文地形规则 +5）。保留冻结语料与原阈值不变，在[B04 集成测试](../../tests/test_b04_integration.py)先经精确 `algorithm_id` 查询确认 `native:fillsinkswangliu` 返回 `ALGORITHM_NOT_FOUND`（非查询异常）且 `gdal:contour` 真实可用、缺失 GRASS/SAGA 与填洼未直接推荐后，单列原始 Rank-1 与 `th_05` 能力回退命中，并在[B04 单元测试](../../tests/test_b04_next_steps.py)补充有无填洼两条回归。
- **防复发规则** 禁止在地形通用规则中混入不匹配的领域关键词或绕过精确注册表核验；集成回归须同时在无填洼（QGIS 3.40 `gismap-b05:local`）与有填洼（Windows QGIS 3.44.15）实测通过，并分别核对 `raw_rank1_hits` 与能力回退边界。
