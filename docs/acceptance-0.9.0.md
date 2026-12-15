# GISMap 0.9.0 Windows 正式验收记录

版本 `0.9.0` 在当前工作区完成静态检查、全量测试、三件套发布构建、完全离线五阶段安装/升级/回退验收以及仓库外临时 venv 安装后实测（未提交、未打标签、未对外发布，且完整保留 `0.8.2` 验收产物与 [0.8.2 验收文档](acceptance-0.8.2.md)）。

## 1. 验收环境与新增能力范围

- **操作系统与 Python**：Windows 11 x64，CPython `3.12.14`（`.venv/Scripts/python.exe`）
- **QGIS 运行时**：QGIS `3.44.15-Solothurn`（`GISMAP_QGIS_ROOT=D:/Program Files/QGIS`，`GISMAP_BACKEND=headless`，`PYTHONUTF8=1`）
- **0.9.0 核心变更**：
  1. **矢量字段纯统计语义画像**：`field_semantics.py` 与 `field_semantics_rules.py`（15 类语义角色、单位分组、零几何扫描，见 [字段语义画像指南](guides/field-semantics.md)）。
  2. **智能图层探查 `inspect_layer`**：新增 `field_profile`（`"auto"` / `"none"` / `"sample"` / `"full"`）、`request` 与 `style_suggestions`（见 [智能图层探查指南](guides/smart-inspect.md)）。
  3. **`recipe="auto"` 语义选型与风险提示**：`style_prediction.py` 与 `auto_map.py` 接入置信度门控与安全降权（`warnings`、`ignored_fields`、`MAP_INPUT_REQUIRED`，见 [智能样式预测指南](guides/style-prediction.md)）。
  4. **双变量 3×3 原生矢量图例**：`bivariate_spec.py` 与 `bivariate_legend.py` 将 9 规则双变量专题自动渲染为原生矢量 3×3 矩阵图例，修复旧版右侧 9 行文本图例被页边裁切的问题。

## 2. 静态检查、清单核对与全量测试结果

- **包清单核对**：`bivariate_spec.py`、`bivariate_legend.py`、`field_semantics.py`、`field_semantics_rules.py`、`style_prediction.py` 等所有 `src/` 与 `plugin/` 文件均已显式列入 `scripts/release_inputs.py`。
- **代码风格**：`.venv/Scripts/python.exe -m ruff check src scripts tests qgis_desktop_plugin` -> 通过（0 errors，日志见 `output_demo/0.9.0/final/ruff.log`）。
- **源码预算与编码检查**：`.venv/Scripts/python.exe scripts/check_hygiene.py` -> 通过（`Source budgets, UTF-8/LF and release references passed.`，日志见 `output_demo/0.9.0/final/hygiene.log`）。
- **空白/冲突标记检查**：`git diff --check` -> 通过（无输出，日志见 `output_demo/0.9.0/final/git_diff_check.log`）。
- **全量回归测试**：`.venv/Scripts/python.exe -m pytest -q --junitxml=output_demo/0.9.0/final/regression.xml` -> 耗时 `249.973 s`（JUnit XML 见 `output_demo/0.9.0/final/regression.xml`，完整输出见 `output_demo/0.9.0/final/pytest.log`）
  - **收集总数**：`1284`
  - **通过**：`1281`
  - **失败 / 错误**：`0` / `0`
  - **跳过（`3` 项，均为 Windows 平台权限/文件系统预期跳过）**：
    1. `tests/test_qgis_desktop_plugin.py::test_discovery_mode_is_owner_only_even_with_restrictive_umask`（`POSIX file modes required`）
    2. `tests/test_qgis_desktop_plugin.py::test_sync_layer_replaces_symlinked_source_and_preserves_provider_uris`（`Creating symlinks requires Developer Mode or elevated privileges`）
    3. `tests/test_qgis_env.py::test_python_paths_keep_case_distinct_entries_on_case_sensitive_fs`（`case-insensitive filesystem`）

## 3. 0.9.0 发布包与校验和

构建命令：`.venv/Scripts/python.exe scripts/phase125_release.py --out output_demo/0.9.0/release`

| 产物 | 文件名 | 大小 (B) | 条目数 | SHA-256 |
| --- | --- | ---: | ---: | --- |
| Wheel | `gismap_mcp-0.9.0-py3-none-any.whl` | 589953 | 121 | `2266ae67863f92020431b1544321a1f9339d7d32ea7eb44228c3539904fce0ef` |
| Source Dist | `gismap-mcp-0.9.0.tar.gz` | 522309 | 119 | `b310b640c6078bbdd43137b6bd5266d6f41e4217bec4a1c8913b7f5a47791767` |
| Client Plugin | `gismap-client-plugin-0.9.0.zip` | 40828 | 20 | `1a82755d87e61f8a554f9166d49c7a1b0623e23ce18fc655f52c1e5eecf81084` |

上一版 `0.8.2` 基线（`output_demo/0.8.2/release/`）：
- `gismap_mcp-0.8.2-py3-none-any.whl`：`05e04d8a1f0f546344164bcb0793f3f8e8b5b7d9347bda0ae6adfd29ac5f760d`
- `gismap-mcp-0.8.2.tar.gz`：`1066a83221d96379376caaaceb807bbb4e2419eb459844dd24c386a3d414fbfb`
- `gismap-client-plugin-0.8.2.zip`：`0f08fa3dbf6583a8d494628d7daf484d4466191f2aca12a5cb7ccbfb062b9ac5`

## 4. 完全离线五阶段安装、升级与回退结果（`0.8.2 <-> 0.9.0`）

验收目录：`output_demo/0.9.0/install/20261215-115711-5qbna2sd/`（`report.json` 与 `install.log`）。全部阶段使用 `0.8.2` 报告记录的离线 wheelhouse（`../output_demo/phase12/acceptance-20261214001146/isolated-path.txt` 所指 37 个依赖 `.whl`）、`PIP_NO_INDEX=1`、仓库外临时中文路径独立 venv，并完成 `pip check`、`site-packages` 路径隔离检查与真实 `gismap-mcp.exe` stdio MCP 探针。

- **输入样本**：`../output_demo/czt_leisure_suitability/processed/vectors/czt_cities_proj.gpkg`
  - **测试前 SHA-256**：`029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd`
  - **测试后 SHA-256**：`029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd`（原始输入未改动）

| 阶段 | 版本 | 耗时 (s) | MCP 工具数 | QGIS 版本 | 500 m 缓冲结果 | 几何 SHA-256 |
| --- | --- | ---: | ---: | --- | --- | --- |
| `wheel` | `0.9.0` | 6.70 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `sdist` | `0.9.0` | 5.76 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `baseline` | `0.8.2` | 6.33 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `upgrade` | `0.9.0` | 3.55 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `rollback` | `0.8.2` | 3.61 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |

## 5. 安装后新功能端到端验证与双变量样例核验

### 5.1 仓库外临时 venv 离线安装与 `smart_mapping_smoke.py`

在仓库外临时 venv 仅离线从上述 wheelhouse 安装 `output_demo/0.9.0/release/gismap_mcp-0.9.0-py3-none-any.whl` 后执行核验（证据位于 `output_demo/0.9.0/installed-smoke/`）：
- **元数据与路径隔离（`install_check.json`）**：`pip check` 通过（`No broken requirements found.`），`importlib.metadata.version('gismap-mcp') == gismap_mcp.__version__ == '0.9.0'`，实际加载模块路径位于临时 venv 的 `Lib\site-packages\gismap_mcp\__init__.py`，不指向源码仓库。
- **`smart_mapping_smoke.py` 实测（`smart_mapping_smoke_report.json`，耗时 `13.3 s`，`ok: true`）**：
  - `tools/list` 返回 `17` 个工具；`check_qgis_environment` 返回 `QGIS 3.44.15-Solothurn`、`440` 个 Processing 算法。
  - `search_qgis_algorithms(keyword="坡度")` 返回 `mode="direct"`（`native:slope`、`gdal:slope`、`native:dtmslopebasedfilter`）。
  - `inspect_layer(..., sample_limit=0)` 对 12 个合成多边形返回 `scan="full"`、`rows_scanned=12`，准确识别 `OBJECTID` (`identifier`)、`adcode` (`code`)、`const_val` (`constant`)、`num_txt` (`numeric_text`) 与 `pop_density` (`density`)，推荐 `pop_density` 为 5 级 `jenks` + `crameri_batlow` 顺序分级。
  - `style_layer` 生成 `.qml`（`23,235 B`）；`create_map_layout(recipe="auto")` 命中 `choropleth`（`confidence=0.98`，排除 5 个非专题字段并发出 1 条 `num_txt` 风险警告）；`export_map` 导出 `.qgz`（`14,701 B`）、`.png`（`119,956 B`）与 `.pdf`（`19,904 B`）。
  - 输入 GeoJSON SHA-256 测试前后均为 `33ef708de2e1a53d4490215b70dd9295a9c19c22a3115d282719153a3ee77394`（不可变）。
  - 视觉核验 `output_demo/0.9.0/installed-smoke/exports/cn_journal_double_portrait.png`：标题、12 格专题面、指北针、比例尺、2 列图例及四边经纬网标注清晰无裁切/重叠。

### 5.2 双变量图例修复与样例范围说明

- **正式核验的双变量样例**：`output_demo/0.9.0/legend-check/verified/polygon_bivariate.png`（同目录保存 `.qgz`、`.qpt`、`.pdf`、`.quality.json` 与 `.quality.html`）。
- **修复效果与实测核对**：`layout_review.score == 100.0`、`collision_count == 0`、`overflow == []`；目视检查确认左侧常规 `图例 (Boundary)` 与右侧原生矢量 3×3 矩阵图例（`gdp_growth ↑` × `pop_density →`）完整清晰、无右边界裁切与文字重叠。
- **不做交付的旧样例**：`output_demo/0.9.0/demo/polygon_bivariate.png` 为双变量图例修复前生成的旧演示图（右侧 9 行文本图例存在右边界裁切），**不作为 `0.9.0` 交付样例**。

## 6. 剩余限制

- **`sample_limit=0` 与聚合统计**：`sample_limit=0` 仅省略原始属性样例行（`sample_rows=[]`），`field_profile` 仍返回字段级聚合汇总（极值、去重与异常计数等）；若需完全跳过统计画像，需显式传入 `field_profile="none"`。
- **大图层默认抽样**：`field_profile="auto"` 在要素数超过 `5000` 时采用等距代表性抽样（`scan="sample"`），需要精确全表计数/极值时应显式传入 `field_profile="full"`。
- **手工改符号后重建双变量图例**：原生 3×3 双变量矩阵图例由静态布局图元与文本构成；在 QGIS Desktop 中手工修改双变量渲染器颜色、规则或分级断点后，必须通过 `create_map_layout` 重建布局，图例不会随图层符号编辑器自动同步。
- **启发性净空告警**：`output_demo/0.9.0/legend-check/verified/polygon_bivariate.quality.json` 中 `review_required` 为 `true`，原因仅为启发式净空检查输出 `north_arrow_clearance_unverified` / `scale_bar_clearance_unverified`（`layout_review` 碰撞与溢出均为 `0`，已通过 PNG 目视复核确认无遮挡）。
- **零留白边界裁切与测试边界**：`extent_padding: 0` 的零留白期刊预设在要素紧贴外接矩形边缘时仍可能裁切半边描边（见 [智能样式指南](guides/smart-styling.md)）；本轮未重跑长时压测（旧 `0.8.0` 压测不代表 `0.9.0`），未测试 macOS/Linux、其他 QGIS 版本、Desktop Bridge 实时联动、`[visual]` 可选依赖或客户端实机插件安装。

## 7. 离线复现命令

```powershell
# 1. 静态检查与全量回归
.venv\Scripts\python.exe -m ruff check src scripts tests qgis_desktop_plugin
.venv\Scripts\python.exe scripts/check_hygiene.py
git diff --check
$env:GISMAP_QGIS_ROOT="D:/Program Files/QGIS"; $env:PYTHONUTF8="1"; $env:GISMAP_BACKEND="headless"
.venv\Scripts\python.exe -m pytest -q --junitxml=output_demo/0.9.0/final/regression.xml

# 2. 构建 0.9.0 三件套与五阶段离线安装验收（需使用新 --out 目录）
$wheels = Join-Path (Get-Content ..\output_demo\phase12\acceptance-20261214001146\isolated-path.txt) "wheels"
.venv\Scripts\python.exe scripts/phase125_release.py --out output_demo/0.9.0/release-recheck
.venv\Scripts\python.exe scripts/phase125_install.py `
  --wheels $wheels `
  --release output_demo/0.9.0/release-recheck `
  --previous output_demo/0.8.2/release `
  --source ..\output_demo\czt_leisure_suitability `
  --out output_demo/0.9.0/install-recheck `
  --qgis "D:/Program Files/QGIS"

# 3. 仓库外独立 venv 离线安装并运行 smart_mapping_smoke.py（--out 须为新空目录）
.venv\Scripts\python.exe scripts/smart_mapping_smoke.py `
  --exe <isolated-venv>\Scripts\gismap-mcp.exe `
  --out output_demo/0.9.0/installed-smoke-recheck `
  --qgis "D:/Program Files/QGIS"
```
