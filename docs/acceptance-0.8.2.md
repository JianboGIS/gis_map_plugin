# GISMap 0.8.2 Windows 正式验收记录

版本 `0.8.2` 在当前工作区完成静态检查、全量测试、三件套发布构建与完全离线五阶段安装/升级/回退验收（未提交、未打标签、未对外发布）。

## 1. 验收环境与范围

- **操作系统与 Python**：Windows 11 x64，CPython `3.12.14`（`.venv/Scripts/python.exe`）
- **QGIS 运行时**：QGIS `3.44.15-Solothurn`（`GISMAP_QGIS_ROOT=D:/Program Files/QGIS`，`GISMAP_BACKEND=headless`，`PYTHONUTF8=1`）
- **0.8.2 覆盖四项能力**：
  1. 中文与中英混合算法检索（76 条离线同义词索引与可用性分级，见 [中文检索指南](guides/chinese-search.md)）
  2. 统一样式校验、发散/比值语义约束与可覆盖警告（见 [智能样式指南](guides/smart-styling.md)）
  3. 中文图例数值格式（万/亿）与可选 `@map_scale` 极小面物理毫米描边（见 [智能样式指南](guides/smart-styling.md)）
  4. Skill 三层按需分层与上下文预算检查（见 [Skill 预算指南](guides/skill-budget.md)）

## 2. 静态检查与全量测试结果

- **代码风格**：`.venv/Scripts/python.exe -m ruff check src scripts tests qgis_desktop_plugin` -> 通过（0 errors，日志见 `output_demo/0.8.2/final/ruff.log`）
- **源码预算与编码检查**：`.venv/Scripts/python.exe scripts/check_hygiene.py` -> 通过（`Source budgets, UTF-8/LF and release references passed.`，日志见 `output_demo/0.8.2/final/hygiene.log`）
- **空白/冲突标记检查**：`git diff --check` -> 通过（无输出，日志见 `output_demo/0.8.2/final/git_diff_check.log`）
- **全量回归测试**：`.venv/Scripts/python.exe -m pytest -q --junitxml=output_demo/0.8.2/final/regression.xml` -> 耗时 `215.361 s`（JUnit XML 见 `output_demo/0.8.2/final/regression.xml`，完整输出见 `output_demo/0.8.2/final/pytest.log`）
  - **收集总数**：`1219`
  - **通过**：`1216`
  - **失败 / 错误**：`0` / `0`
  - **跳过（`3` 项，均为 Windows 文件系统/权限预期跳过）**：
    1. `tests/test_qgis_desktop_plugin.py::test_discovery_mode_is_owner_only_even_with_restrictive_umask`（`POSIX file modes required`）
    2. `tests/test_qgis_desktop_plugin.py::test_sync_layer_replaces_symlinked_source_and_preserves_provider_uris`（`Creating symlinks requires Developer Mode or elevated privileges`）
    3. `tests/test_qgis_env.py::test_python_paths_keep_case_distinct_entries_on_case_sensitive_fs`（`case-insensitive filesystem`）

## 3. 0.8.2 发布包与校验和

构建命令：`.venv/Scripts/python.exe scripts/phase125_release.py --out output_demo/0.8.2/release`

| 产物 | 文件名 | 大小 (B) | 条目数 | SHA-256 |
| --- | --- | ---: | ---: | --- |
| Wheel | `gismap_mcp-0.8.2-py3-none-any.whl` | 543160 | 116 | `05e04d8a1f0f546344164bcb0793f3f8e8b5b7d9347bda0ae6adfd29ac5f760d` |
| Source Dist | `gismap-mcp-0.8.2.tar.gz` | 477271 | 114 | `1066a83221d96379376caaaceb807bbb4e2419eb459844dd24c386a3d414fbfb` |
| Client Plugin | `gismap-client-plugin-0.8.2.zip` | 40609 | 20 | `0f08fa3dbf6583a8d494628d7daf484d4466191f2aca12a5cb7ccbfb062b9ac5` |

对比基线 `0.8.1`（只读位于 `../output_demo/phase125/release-0.8.1-verified/`）：
- `gismap_mcp-0.8.1-py3-none-any.whl`：`d588177c4273c71336b59ba5f081b79378b851d58f56f9640436e764cd1ca8bb`
- `gismap-mcp-0.8.1.tar.gz`：`2d293f68780e8473126a6ed57bfed3423c05b60ef9fcd4fead643143a9ecbd87`
- `gismap-client-plugin-0.8.1.zip`：`320baad413fc94d4a41e5c65a80fa55d4769c6e401722d062d53406bf7737d82`

## 4. 完全离线五阶段安装、升级与回退结果（`0.8.1 <-> 0.8.2`）

验收目录：`output_demo/0.8.2/install/20261215-015739-i70f5gco/`（`report.json` 与 `install.log`）。所有步骤均设置 `PIP_NO_INDEX=1`、仓库外临时中文路径独立 venv，并执行 `pip check`、包内 `site-packages` 路径隔离校验与真实 `gismap-mcp.exe` stdio MCP 探针。

- **输入样本**：`../output_demo/czt_leisure_suitability/processed/vectors/czt_cities_proj.gpkg`
  - **测试前 SHA-256**：`029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd`
  - **测试后 SHA-256**：`029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd`（原始数据字节级未改变）

| 阶段 | 版本 | 耗时 (s) | MCP 工具数 | QGIS 版本 | 500 m 缓冲结果 | 几何 SHA-256 |
| --- | --- | ---: | ---: | --- | --- | --- |
| `wheel` | `0.8.2` | 6.42 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `sdist` | `0.8.2` | 5.69 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `baseline` | `0.8.1` | 6.12 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `upgrade` | `0.8.2` | 3.55 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |
| `rollback` | `0.8.1` | 3.55 | 17 | `3.44.15-Solothurn` | 3 POLYGON, `EPSG:4526` | `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389` |

## 5. 已知限制与边界说明

- **零留白期刊预设裁剪限制**：对 `extent_padding: 0` 的零留白期刊预设（例如 `cn_journal_double`），若要素（含开启 `tiny_polygon_stroke` 增强描边的极小面）恰好位于图层外接矩形左/右/上/下边缘上，地图框边缘会裁切半边描边；生产制图需配合带四周留白的 `panel_extents` 或外围范围控制图层（见 [智能样式指南](guides/smart-styling.md)）。
- **未重跑长时压力测试**：本轮未在 `0.8.2` 上重跑 500 次长时程压力测试；[稳定性压测报告](phase125-stress.md) 中的压力与内存数据均属 `0.8.0` 历史基线，不能当作 `0.8.2` 压测实测。
- **平台与组件范围**：本轮仅验证 Windows x64 + CPython 3.12.14 + QGIS 3.44.15-Solothurn 无头模式与 `gismap-client-plugin-0.8.2.zip` 归档清单；未在 macOS/Linux、其他 QGIS 版本或实机客户端上安装，未执行 QGIS Desktop Bridge 实时 GUI 联动或可选 `[visual]` 依赖组安装。
- **离线依赖缓存依赖**：本次五阶段安装验收使用的 37 个离线 `.whl` 依赖来自 `../output_demo/phase12/acceptance-20261214001146/isolated-path.txt` 记录的本机临时目录；若该临时目录被系统清理，复现时需指向等价离线 wheelhouse。

## 6. 离线复现命令

```powershell
# 1. 静态检查与全量测试
.venv\Scripts\python.exe -m ruff check src scripts tests qgis_desktop_plugin
.venv\Scripts\python.exe scripts/check_hygiene.py
$env:GISMAP_QGIS_ROOT="D:/Program Files/QGIS"; $env:PYTHONUTF8="1"; $env:GISMAP_BACKEND="headless"
.venv\Scripts\python.exe -m pytest -q --junitxml=output_demo/0.8.2/final/regression.xml

# 2. 构建 0.8.2 三件套与五阶段离线安装验收（需指定新的 --out 目录）
$wheels = Join-Path (Get-Content ..\output_demo\phase12\acceptance-20261214001146\isolated-path.txt) "wheels"
.venv\Scripts\python.exe scripts/phase125_release.py --out output_demo/0.8.2/release-recheck
.venv\Scripts\python.exe scripts/phase125_install.py `
  --wheels $wheels `
  --release output_demo/0.8.2/release-recheck `
  --previous ..\output_demo\phase125\release-0.8.1-verified `
  --source ..\output_demo\czt_leisure_suitability `
  --out output_demo/0.8.2/install-recheck `
  --qgis "D:/Program Files/QGIS"
```
