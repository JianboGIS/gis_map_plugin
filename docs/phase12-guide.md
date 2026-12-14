# GISMap Phase 12 操作手册（0.8.1）

> 适用对象：GISMap 使用方、实验室/团队管理员、发版验收人。
> 当前安装示例使用 0.8.1 本地候选包。验收范围仅限 Windows 和 QGIS 3.44.15，保留 17 个 MCP 工具和 stdio 协议。历史验收数据见 [历史记录](history/phase12-acceptance.md)。状态以 phase125-install.md 为准。

Phase 12 的目标是“产品化 + 质量优先”：把 Phase 8.5–11 已经实现的分析、审图、自适应
版式、参考图匹配、多图批量排版和交付层串成一条可安装、可诊断、可复现、可回滚的
操作链路。对外仍然是原来的 17 个工具；新增能力通过既有工具的既有字段返回。

## 1. 本指南的定位

- **版本**：0.8.1（`pyproject.toml`、`plugin/plugin.json`）。
- **工具面**：17 个 MCP 工具，长期预算 15–25 个；不新增 `layout_review` 之类的新工具。
- **执行方式**：默认 headless PyQGIS worker；可选 Desktop Bridge 驱动已打开的 QGIS。
- **数据原则**：不覆盖原始数据；分析只写 `output_dir`；地图工程使用相对数据源路径。
- **离线原则**：示例数据全部本地生成；不上传图片、不调用外部视觉服务。

新增能力对应关系：

| 阶段 | 能力 | 对外入口 |
| --- | --- | --- |
| 8.5 | 页面空间自动审图与最多 2 轮受限修复 | `create_map_layout` / `export_map` 的 `layout_review` |
| 9.0 | 自适应版面、图例密度、标题换行、区位图避让 | `preset="auto"` / `recipe="auto"` |
| 9.5 | 参考图测量、置信度、低置信回退 | `quality_loop.reference_layout` 等既有字段 |
| 10 | 2/3/4/6 面板单页与任意长度分页批量 | `quality_loop.paper`、`panel_layers`、`manifest.json` |
| 11 | 中文/英文意图 → 规划 → 执行 → QA → 报告/审计/地图 | `run_qgis_algorithm(algorithm_id="gismap:analysis")` |

## 2. 安装、升级与回滚

### 2.1 前置条件

- 本地已安装 QGIS 3.28 或更新版本；本机实测为 **QGIS 3.44.15 LTR**。
- 普通 Python 3.10+ 用于 MCP Server；**不要**把 GISMap 安装进 QGIS 自带 Python。
- 项目虚拟环境与 QGIS 的 Python 通过子进程隔离；不要 `pip install qgis`。

### 2.2 安装

```powershell
# Windows，在仓库根目录执行
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

```bash
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -c "import importlib.metadata as m; print(m.version('gismap-mcp'))"
```

发行版为 0.8.1。若在源码 checkout 中看到旧版本元数据（例如历史 editable 安装留下的
0.1.0），重新执行一次 `pip install -e ".[dev]"` 让元数据重建；这不影响磁盘上的实际代码。
正式 wheel 安装后应直接显示 0.8.1。

### 2.3 升级

在仓库根目录使用独立环境。先关闭客户端并保留 0.8.0 的 wheel、客户端 ZIP 和 SHA256SUMS。使用 Get-FileHash 核对各自清单。如使用客户端 ZIP，请同步切换至对应版本并重启，检查 17 个工具及环境诊断。

```powershell
.venv\Scripts\python.exe -m pip install --upgrade output_demo/phase125/release-0.8.1-verified/gismap_mcp-0.8.1-py3-none-any.whl
.venv\Scripts\python.exe -m pytest tests\test_plugin_bundle.py tests\test_phase12_examples.py -q
```

升级后必须重启客户端。MCP Server 会缓存后端，worker 在启动时快照环境变量，运行中的
旧进程不会自动切换。用户自有的 `~/.gismap/presets/`、recipes、preferences 和缓存
不随升级删除；缓存按版本化键前缀工作，旧行自然淘汰。

### 2.4 回滚

```powershell
# 保留上一版 wheel 或独立 checkout，然后显式安装
.venv\Scripts\python.exe -m pip install --upgrade output_demo/phase125/release/gismap_mcp-0.8.0-py3-none-any.whl
.venv\Scripts\python.exe -m pip show gismap-mcp
```

- 回滚只替换 Python 包，不删除用户预设、客户端配置或数据。
- 不要用回滚来修复数据问题；分析输入只读，输出目录按次新建。
- 回滚后重复第 3 节的诊断与验收，并保留升级前后两份 `phase12_report.json`。

## 3. 环境诊断与首次验收

### 3.1 先跑环境用例

```powershell
.venv\Scripts\python.exe scripts\phase12_examples.py --cases env --out-dir $env:USERPROFILE\gismap_work\phase12_env
```

它通过**公开 MCP 工具**调用 `check_qgis_environment`，并只读审计本机已知客户端配置；
输出在 `run_NNN/phase12_report.json`。重点字段：

| 字段 | 含义 / 处理 |
| --- | --- |
| `qgis_version`、`qgis_release_name` | 必须 ≥ 3.28；本机实测 3.44.15-Solothurn。 |
| `python_executable`、`prefix_path` | 必须指向 QGIS 安装，而不是项目 venv。 |
| `gdal_version`、`proj_version`、`epsg_registry_version` | 确认使用 QGIS 自带 GDAL/PROJ；本机为 GDAL 3.13.3、PROJ 9.8。 |
| `processing_algorithm_count`、`processing_providers` | 接近 0 表示 Processing 初始化失败；本机 440 个算法、含 native/gdal/qgis。 |
| `chinese_fonts_available`、`layout_font_family`、`font_source` | 为 false 或缺字体时安装微软雅黑/黑体/Noto Sans CJK。 |
| `QGIS_ENVIRONMENT_ERROR` | 设置 `GISMAP_QGIS_ROOT` 指向安装根、macOS app bundle 或 Conda 前缀。 |

### 3.2 手工定位 QGIS

```powershell
.venv\Scripts\python.exe -c "from gismap_mcp.qgis_env import find_qgis; print(find_qgis())"
```

`GISMAP_QGIS_ROOT` 可以指向安装根、`bin`、`apps\qgis-ltr`，程序会归一化。
macOS 指向完整 `.app`，Linux/Conda 指向 Conda 前缀。

### 3.3 首次调用超时

首次工具调用会启动并初始化真实 QGIS，可能超过 10 秒。Codex 至少设置
`startup_timeout_sec = 60`；其他客户端在 MCP 配置中放宽启动超时，并保持
`GISMAP_WORKER_STARTUP_TIMEOUT=180`（默认已足够）。

### 3.4 诊断时的两个真实坑

1. **受限 Windows 令牌下的临时目录**：pytest 的自建临时目录可能出现
   `PermissionError: [WinError 5]`。这是宿主/沙箱权限问题，不是 GISMap 缺陷；
   在普通开发者 shell 运行，或给 pytest 指定可写的预建基础目录。
2. **stdout 只能有协议帧**：worker 的调试输出必须走 stderr；如果自行扩展代码，
   不要 `print()` 到 stdout。Phase 12 集成测试会断言 `stray_stdout() == []`。

## 4. 客户端接入与配置审计

### 4.1 通用配置块

```json
{
  "mcpServers": {
    "gismap": {
      "command": "<repo>/.venv/Scripts/gismap-mcp.exe",
      "args": [],
      "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    }
  }
}
```

macOS/Linux 把命令换成 `<repo>/.venv/bin/gismap-mcp`。需要桌面联动时在 `env`
加入 `"GISMAP_BACKEND": "auto"`；强制要求已打开的 QGIS 时用 `desktop`。

### 4.2 各客户端位置

| 客户端 | 配置位置 | 备注 |
| --- | --- | --- |
| DSH | `~/.dsh/mcp.json` | 使用 `type: "stdio"`；命令必须是绝对 venv 路径或 PATH 上的 `gismap-mcp`。 |
| Codex CLI | `~/.codex/config.toml` | `[mcp_servers.gismap]` + `[mcp_servers.gismap.env]`；建议 `startup_timeout_sec = 60`。 |
| Cursor | 项目 `.cursor/mcp.json` 或用户设置 | 修改后重新加载窗口。 |
| Claude Desktop | `claude_desktop_config.json`（Settings → Developer → Edit Config） | 修改后重启应用。 |
| Claude Code | `claude mcp add gismap -- "<repo>/.venv/bin/gismap-mcp"` 或项目 `.mcp.json` | 共享 checkout 用项目级配置即可。 |
| Antigravity | `~/.antigravity/plugins/gismap/`（复制 `plugin/`） | `plugin.json` 声明 6 个 skills，`mcp_config.json` 启动 `gismap-mcp`。 |

### 4.3 本机配置审计结果

Phase 12 的 `env` 用例会输出 `clients`：只报告配置文件是否存在、是否配置了
`gismap`、启动命令、传输类型和环境变量**键名**，不打印任何变量值或令牌。

在一次 Windows 实测中：DSH（`~/.dsh/mcp.json`）与 Codex CLI（`~/.codex/config.toml`）
已配置 `gismap`，命令为绝对 venv 可执行文件，环境键为
`GISMAP_BACKEND`、`PYTHONUTF8`、`PYTHONIOENCODING`；Cursor、Claude Desktop 和
Antigravity 插件目录在该机器上不存在。请以自己机器上的审计结果为准，不要求复制该组合。

### 4.4 接入验收

1. 重启客户端，工具列表应出现 **17 个工具**，第一个是 `check_qgis_environment`。
2. 让客户端调用 `check_qgis_environment`，确认版本、算法数与中文字体。
3. 运行 `phase12_examples.py --cases plan`，确认只规划、零写盘。
4. 再运行 `phase12_examples.py --cases analysis`，确认 QA、报告和审计文件。

## 5. 案例库

`scripts/phase12_examples.py` 是 Phase 12 的可复现案例库，全部通过公开 MCP 调用执行，
不导入 worker 内部函数。默认在 `output_demo/phase12_examples/run_NNN` 下新建目录，
不会覆盖既有运行；可用 `--out-dir` 指定其他可写目录。

```powershell
cd <repo>
.venv\Scripts\python.exe scripts\phase12_examples.py --cases all --dpi 150 `
  --make-map --out-dir $env:USERPROFILE\gismap_work\phase12
```

可选参数：

| 参数 | 作用 |
| --- | --- |
| `--cases all` | 依次运行 env、plan、analysis、batch。 |
| `--cases env,plan` / `--cases batch` | 只跑指定用例。 |
| `--dpi 150` | 批量制图 DPI；交付可用 300，快速验证可用 100–150。 |
| `--make-map` | 让 analysis 的交付层额外生成出版级地图。 |
| `--fixtures-only` | 只生成合成数据，不启动 MCP/QGIS（栅格仍需 QGIS Python）。 |

运行后目录结构：

```text
run_001/
  fixtures/
    SYNTHETIC_DATA.md      # 明确标注：合成数据，不得作为实测引用
    points.geojson
    study_area.geojson
    values.tif             # 分析备用栅格
    ndvi/ndvi_2020.tif ... # 5 期合成 NDVI
  env/                     # 仅报告，无空间产物
  plan/output_dir/         # 必须保持为空
  analysis/output_dir/     # 01..04.gpkg + analysis_report.md + analysis_audit.json (+ map/)
  batch/...                # 2 页 fig01_series_p01/p02 + manifest + consistency + zip
  phase12_report.json      # 机器可读总报告
```

**合成数据声明**：所有示例数据由脚本本地生成，不含真实观测、个人信息或第三方数据，
可随仓库分发，但不得作为实测数据引用。若本地已有可公开再分发的真实样例数据，可替换
`fixtures/` 中的文件并保持相同的 CRS/字段/单位约定。

### 5.1 用例 A：中文意图只规划

请求核心：

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": ["<abs>/points.geojson", "<abs>/study_area.geojson"],
    "output_dir": "<abs>/empty_dir",
    "execute": false
  }
}
```

本机实测：`mode=plan`、`goal_kind=proximity_clip`、目标 CRS `EPSG:4526`
（CGCS2000 3 度带，自动推荐）、步骤为
`reproject_layer → reproject_layer → buffer_layer → clip_layer`、
`output_paths=[]`、`delivery=null`、输出目录文件数 **0**。

只规划用途：把计划交给评审或人类确认，再以同一 `output_dir` 执行；不要在规划阶段
创建任何文件。命令行/客户端里等价的开关是 `execute=false`（或 `plan_only=true`）。

### 5.2 用例 B：真实执行 + QA + 中文报告/审计

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内，并输出质量检查",
    "inputs": ["<abs>/points.geojson", "<abs>/study_area.geojson"],
    "output_dir": "<abs>/fresh_empty_dir",
    "make_map": true
  }
}
```

本机实测（2026-12-13，QGIS 3.44.15）：

- 4 个结果：`01_features_reproject.gpkg`、`02_mask_reproject.gpkg`、
  `03_buffer.gpkg`、`04_clip.gpkg`；主结果 `04_clip.gpkg`，5 个要素，CRS `EPSG:4526`。
- 不带地图时 `delivery.quality.counts`：31 项检查、29 pass、2 warning、0 error；
  `quality.verdict=pass_with_warnings`，`review_required=false`。
- `analysis_report.md` 约 10.5–11.5 KB；`analysis_audit.json` 含输入/输出 SHA-256、
  QGIS/GDAL/PROJ 版本和计划/结果指纹。分析报告是中文 Markdown，审计 JSON 是机器可读
  的完整证据，二者都在 `output_dir` 内。
- 输入文件 SHA-256 前后一致；输出全部唯一且位于 `output_dir` 内。
- 加 `--make-map` 后地图 `map.ok=true`，生成 `map/analysis_map.qgz/.qpt/.png/.pdf`；
  由于研究区在中国境内，`quality.verdict` 变为 `review_required`，原因是
  `CHINA_MAP_COMPLIANCE` 地图复核，而不是分析数值失败。

执行后仍应调用一次 `inspect_layer` 检查主结果，并对照 `results[*].metrics` 与
`plan.steps`；不要只看 `ok=true`。

### 5.3 用例 C：多面板批量制图（5 期 → 2 页）

输入为 5 个同变量、同单位、同范围、同 CRS 的合成 NDVI 栅格，`quality_loop.paper`
声明统一区间 `NDVI (unitless): [0,1]`。分页结果：

| 页 | 面板 | 文件 |
| --- | --- | --- |
| 第 1 页 | `(a) 2020`、`(b) 2021`、`(c) 2022` | `fig01_series_p01.qgz/.png/.pdf` |
| 第 2 页 | `(d) 2023`、`(e) 2024` | `fig01_series_p02.qgz/.png/.pdf` |

本机实测：`batch.pages=2`、`batch.unique=true`、6 个页面产物均非空；
`manifest.json` 的 `batch.figures[0].pages=2`，文件列表稳定为
`fig01_series_p01.qgz` / `fig01_series_p02.qgz`；
`consistency.json` 的 `completeness.ok=true`、`thematic.groups[0].consistent=true`；
PNG 尺寸随 DPI 变化；150 DPI 实测约 `1074×549`（3 面板）与 `1074×750`（2 面板），
面板字母跨页连续，没有回到 `(a)`。

不同指标或不同区域不会静默合并：它们会按 `metric`/`region` 拆成独立作业，并使用
`g1`/`g2` 文件名前缀；跨区域若范围不同又未显式 `ranges`，审计会标记
`review_required`，而不是偷偷改用户范围。

### 5.4 改成自己的数据

1. 只把 `fixtures/` 换成自己的绝对路径；输入必须是本地文件，不接受 URI/内存源。
2. `gismap:analysis` 的 `output_dir` 每次运行必须是**新空目录**。
3. 批量制图要求同组情景的指标名（含单位）、分类/色带、数值范围一致；不一致时先分组
   或显式声明 `paper.ranges`，不要强行合图。
4. 生产交付把 `--dpi` 提到 300；批量页数、耗时和磁盘占用随页数线性增长。

## 6. Phase 8.5–11 能力地图

| 能力 | 关键字段/参数 | 使用要点 |
| --- | --- | --- |
| 自动审图 8.5 | `layout_review.collision_count`、`overflow`、`missing_labels`、`score`、`coverage`、`flagged_items` | 每次布局/导出都返回；`review_required` 在仍有缺陷时为 true。最多 2 轮布局修复，保留 baseline 并做回归保护。 |
| 自适应版面 9.0 | `preset="auto"`、`quality_loop`、`design`、`reference_layout`、`visual_feedback`、`panel_extents` | 只改未锁定项；显式设计、模板、排名版式、面板范围永远优先。 |
| 参考图 9.5 | `quality_loop.reference_layout`、`design`、`visual_feedback`、`confidence`、`fallback` | 只迁移受支持键；`low_confidence`/`ambiguous` 时不写回；不联网、不上传图。 |
| 多面板/批量 10 | `panel_layers`、`panel_labels`、`panel_extents`、`map_statistics`、`quality_loop.paper`、`paper.ranges` | 单页 2/3/4/6 面板；任意长度按 2/3/4/6 组合分页；跨页字母连续；读 `manifest.json` 与 `consistency.json`。 |
| 分析交付 11 | `gismap:analysis` 的 `request`/`goal`、`inputs`、`output_dir`、`execute`、`make_map`、`options` | 有界目标 8 类；输入只读；目标 CRS 必须米制投影；输出只写 `output_dir`；返回 QA、中文报告、审计和可选地图。 |
| 长尾编排 | `gismap:workflow`、`gismap:batch` | 任意算法 DAG/批处理走既有 `run_qgis_algorithm`，不新增工具。 |

质量语义：

- `ok`：操作本身没有抛错；**不**代表视觉或统计质量合格。
- `layout_ok` / `raster_checks_ok`：页面与栅格基础检查。
- `review_required`：仍有人工复核项（版面缺陷、地图合规、交付提示）。
- `quality.verdict`：`pass` / `pass_with_warnings` / `review_required` / `fail`；
  有 error 才是 `fail`，仅为提示时是 `pass_with_warnings`。

## 7. 质量门槛与复核规则

1. **不允许静默成功**：任何分析都要有实测要素数/CRS/字段/栅格统计；不要用“应该没问题”
   代替 `inspect_layer` 或 QA 结果。
2. **不允许覆盖输入**：`OUTPUT_OVERLAPS_INPUT`、`OUTPUT_DIR_OVERLAPS_INPUT` 是硬错误；
   分析前后核对 SHA-256。
3. **版面缺陷先修机器项**：`collision_count>0`、`overflow` 非空、
   `missing_labels>0` 时先调整图例/标题/图饰/范围，再做视觉复核。
4. **`layout_review` 的覆盖边界**：经纬网刻度文字、装饰性图表图元、PAL 主动抽稀且未标记
   `isUnplaced` 的标注不在碰撞集合内；这些必须打开 PNG 人工看。
5. **中国地图合规**：范围涉及中国时保留标准底图、完整国界、南海诸岛与审图号；
   `CHINA_MAP_COMPLIANCE` 必须转达用户，不能因为 `quality.verdict=pass` 而忽略。
6. **stdout 洁净**：所有 MCP/worker 调试信息走 stderr；新增测试必须断言
   `stray_stdout() == []`。
7. **工具面稳定**：保持 17 个工具；长尾能力通过 `search_qgis_algorithms` +
   `run_qgis_algorithm` 扩展，不新增专用工具。
8. **不削弱既有测试/门槛**：修 bug 时补回归测试；不得删除断言、跳过门禁或改小阈值。

## 8. 常见故障排查

| 现象 | 处理 |
| --- | --- |
| `QGIS_ENVIRONMENT_ERROR` / 找不到 QGIS | 设置 `GISMAP_QGIS_ROOT` 指向安装根、macOS `.app` 或 Conda 前缀；再跑 `check_qgis_environment`。 |
| 中文显示方框 | 安装微软雅黑/黑体/Noto Sans CJK；确认 `chinese_fonts_available=true`；不要硬编码单一字体。 |
| 首次调用超时 | 提高客户端启动超时与 `GISMAP_WORKER_STARTUP_TIMEOUT`；首次启动要初始化 QGIS。 |
| `INPUT_PATH_NOT_ABSOLUTE` | `gismap:analysis` 只接受绝对本地路径；先 `Path.resolve()`。 |
| `OUTPUT_DIR_NOT_EMPTY` / `OUTPUT_DIR_NOT_FOUND` | 每次分析新建空目录；不要复用上次运行目录。 |
| `AMBIGUOUS_UNIT` / `UNSUPPORTED_UNIT` | 距离必须带单位（米/m/公里/km）；不要写“buffer 500”。 |
| `GEOGRAPHIC_TARGET_CRS` / `NON_METRIC_CRS` | 目标 CRS 必须是米制投影；中国优先 CGCS2000 3 度带。 |
| `INVALID_GEOMETRY` / `GEOMETRY_REPAIR_INCOMPLETE` | 保留 `auto_fix_geometries=True`；检查修复前后数量；不要覆盖原数据。 |
| `DELIVERY_UNAVAILABLE` / `DELIVERY_FAILED` | 分析结果仍在 `output_dir`；修复交付层后用新目录重跑，不要删证据。 |
| `layout_review` 有碰撞/越界 | 按 `flagged_items` 调图例/标题/图饰；不要只改 DPI 掩盖问题。 |
| `review_required=true` | 读 `delivery.quality.checks` 或 `layout_review`；地图合规/人工复核不是数值失败。 |
| `BRIDGE_UNAVAILABLE` / `BRIDGE_TIMEOUT` | QGIS 未开或插件未启用；改用 `GISMAP_BACKEND=headless` 或 `auto`。 |
| 升级后客户端仍是旧行为 | 重启客户端；后台旧进程不会自动更新。 |
| `pip show` 版本偏旧 | 重新 `pip install --upgrade output_demo/phase125/release-0.8.1-verified/gismap_mcp-0.8.1-py3-none-any.whl` 生成元数据；以 wheel 安装为准。 |
| pytest 临时目录 `WinError 5` | 普通开发者 shell 运行，或指定可写的基础临时目录；不是 GISMap 缺陷。 |

## 9. 已知限制与验证边界

1. **数据限制**：示例全部是合成数据；真实结论需用户数据与领域判断，不能把示例数值当实测。
   报告中的“局限”章节只描述实测统计与质量，不做因果推断。
2. **有界分析**：`gismap:analysis` 只覆盖 8 类有界目标；任意算法编排用
   `gismap:workflow`/`run_qgis_algorithm`。
3. **单位不猜**：分析目标 CRS 必须米制；字段单位只在有明确后缀/声明时标注，否则写
   “未标注单位”，不做换算。
4. **审图覆盖有限**：`layout_review` 不包含经纬网刻度文字和装饰图元；PAL 抽稀标注也
   可能不计入，必须做图像复核。
5. **地图合规是人工门**：中国范围的地图复核会触发 `review_required`，需要标准底图、
   完整国界与审图号；工具不会伪造合规结论。
6. **分页尺寸受渲染侧限制**：单页只支持 2/3/4/6 面板；更多面板按组合分页，不能出现
   1 面板或 5 面板尾页。
7. **性能与磁盘**：每页都是独立 QGIS 渲染，页数越多耗时/磁盘线性增长；高 DPI 更慢。
8. **平台验证**：本次真实 QGIS 验证在 Windows + QGIS 3.44.15；CI 另覆盖 macOS/Linux
   的单元/契约与 Ubuntu QGIS 集成，但本手册的数值证据以 Windows 为准。
9. **发版打包不在本手册范围**：wheel 与两个 zip 由 `scripts/phase12_release.py` 构建；
   本手册只保证源码、文档、技能与示例可复现。
10. **不联网、不上传**：示例、参考图匹配、视觉复核都在本地完成；不要把这些能力接到
    外部数据/图片服务上。

## 10. 复现命令与证据清单

```powershell
# 1) 环境 + 客户端只读审计
.venv\Scripts\python.exe scripts\phase12_examples.py --cases env --out-dir $env:USERPROFILE\gismap_work\phase12_env

# 2) 全量案例（真实 QGIS，含可选出图；生产验收把 --dpi 改为 300）
.venv\Scripts\python.exe scripts\phase12_examples.py --cases all --dpi 150 --make-map `
  --out-dir $env:USERPROFILE\gismap_work\phase12

# 3) 聚焦回归（不跑全量套件；全量由独立最终门禁执行）
.venv\Scripts\python.exe -m pytest tests\test_phase12_examples.py tests\test_plugin_bundle.py -q

# 4) 变更卫生
git diff --check
```

证据清单：

- `phase12_report.json`：每个用例的 `status`、耗时、详细指标；`synthetic=true`。
- `analysis/output_dir/analysis_report.md`：中文研究报告。
- `analysis/output_dir/analysis_audit.json`：输入/输出 SHA-256、版本、计划/结果指纹。
- `batch/.../manifest.json`、`consistency.json`、`plan.json`：分页、唯一性、主题一致性。
- 两页 PNG/PDF 与可编辑 `.qgz/.qpt`。
- 终端输出中每个用例 `passed`；`git diff --check` 退出码 0。

本机 Phase 12 实测（2026-12-13，Windows，项目 `.venv` + QGIS 3.44.15，`--dpi 150 --make-map`）：

| 用例 | 结果 | 关键证据 |
| --- | --- | --- |
| `env` | passed | QGIS 3.44.15、GDAL 3.13.3、PROJ 9.8、440 算法、中文字体可用；DSH/Codex 已配置。 |
| `plan` | passed | `goal_kind=proximity_clip`、`EPSG:4526`、4 步、零写盘。 |
| `analysis` | passed | 4 个结果、5 要素、31–32 项 QA（0 error）、报告/审计存在、地图 `ok=true`。 |
| `batch` | passed | 5 期 → 2 页 `(a)–(e)`、6 个页面产物、`manifest`/`consistency` 通过。 |

最终全量测试、wheel 与 zip 由独立发布门禁完成；本手册不代替该门禁，也不修改构建/CI 语义。
