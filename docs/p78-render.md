# Phase 7.8 渲染优化与模块解耦 (`p78-render`)

基线提交：`f982e0e`。本阶段聚焦渲染路径去重、`fast`/`curated` 候选精简与 `layout`/`styling` 职责拆解，在不降低 DPI、不改变科学数值、不破坏 17 个工具公开接口及可编辑 `.qgz`/`.qpt` 交付的前提下，减少无效候选构建、重复加载与重复导出。

## 1. 架构与职责拆解（保持导入兼容）

| 模块 | 职责 | 兼容性 |
| --- | --- | --- |
| `src/gismap_mcp/qgis_worker/render_plan.py`（新增） | 从 `layout.py` 提取纯 Python 版式与样式解析（`resolve_style`、`_auto_preset_name`、`_fit_auto_page`、`_auto_style`、`_resolve_preset`、`configure_preset`、`resolve_effective_layers`），并提供渲染前有效版式/样式签名 `candidate_signature` 与 `can_curated_have_alternative` | `layout.py` 原名重导出上述符号，`_render_layout` 复用同一份 `configure_preset` / `resolve_effective_layers` 单一事实来源 |
| `src/gismap_mcp/qgis_worker/styling_breaks.py`（新增） | 从 `styling.py` 提取无 PyQGIS 依赖的色彩空间插值（`hex_to_rgb`、`rgb_to_hex`、`interpolate_palette`、`categorical_colors`）、分级断点算法（`quantile_breaks`、`equal_interval_breaks`、`pretty_breaks`、`jenks_breaks`、`custom_breaks`、`compute_breaks`、`break_labels`）及 `normalize_paletted_classes`、`StylingError` | `styling.py` 原名重导出全部公共及内部辅助符号，不改写其余代码格式 |
| `src/gismap_mcp/qgis_worker/quality_loop.py` | 渲染前按有效版式与样式去重；`curated` 在无可变图饰时走单次正式构建+按需修复路径；`fast` + `visual_feedback` 跳过探索性 `alternative`；输出真实 `preview_count` 与 `skipped_candidates`（含跳过原因与 `equivalent_to`），并在对比 HTML 中展示 | 保持 `baseline`/`alternative`/`repair`/`visual` 不同候选、失败修复及显式配置 |
| `src/gismap_mcp/qgis_worker/render_budget.py` | 将 `.asc`（ASCII Grid，配套 `.prj` 等伴随文件）纳入内容校验的进程内复用范围；`compact` 摘要保留 `skipped_candidates` | 保持默认关闭、`reuse_status` 语义与 SHA-256 校验边界 |

## 2. 候选去重与跳过原因

- **渲染前有效签名去重（`candidate_signature`）**：对每个候选在调用 `create()` 之前计算有效 `LayoutPreset`（隐藏项归一化为 `{"visible": False}`，避免不可见图饰属性造成伪差异）、有效标题（含换行 `wrap`）、有效图层样式（经 `_auto_style` 与 `design.palette` 解析，排除仅用于导出 QML 的 `style_path`）及面板/定位图/统计板参数的 SHA-256 摘要。若与已渲染候选摘要一致，则跳过渲染并记录 `reason="equivalent_layout_and_style"` 与 `equivalent_to`。
- **`curated` 单路径优化**：当 `can_curated_have_alternative` 判定无法生成有效 `alternative`（多面板 `series`/`detail`/`comparison`、排名板 `ranked`、指北针隐藏或 `north_arrow` 与 `legend` 均被 `design`/`visual_feedback` 锁定）时，直接构建正式工程并回读导出 PNG/PDF；仅当审图结果触发 `_repair` 且修复方案有效签名不同时，才保存基础版快照并运行修复候选，从而将干净的多面板/锁定图饰 `curated` 任务从“2 次构建 + 3 次导出”降至“1 次构建 + 2 次导出”。
- **`fast` + `visual_feedback`**：保留 `baseline`、`repair`（按需）与 `visual`（满足显式位置反馈），跳过未请求的探索性 `alternative`（`reason="fast_mode_skips_alternative"`）。
- **诚实计数**：`preview_count` 始终等于实际执行的预览渲染次数，未做伪计数或降 DPI。

## 3. P7.2 / P7.5 实测对比（真实 QGIS LTR）

环境：Windows + QGIS 3.44 LTR（`D:/Program Files/QGIS`），输出隔离于 `output_demo/p78/baseline_profile`（优化前）与 `output_demo/p78/after_profile`（优化后）。所有 18 组配对样例均在相同输入、相同 DPI 下逐像素校验 RGBA SHA-256 哈希、文件体积及 PDF 字体/线宽质量。

| 样例 | 优化前耗时 | 优化后耗时 | 预览数（前→后） | RGBA 像素一致 | PNG 字节（前→后） | PDF 字节（前→后） | PDF 字体 / 缺失 |
| --- | ---: | ---: | :---: | :---: | ---: | ---: | :---: |
| `p72_land_89_fast` | 1.04s | 0.93s | 0 → 0 | 一致 | 29,886 → 29,886 | 51,469 → 51,469 | 2 / 0 |
| `p72_land_89_curated` | 1.67s | 1.71s | 2 → 2 | 一致 | 29,282 → 29,282 | 51,468 → 51,468 | 2 / 0 |
| `p72_dem_120_fast` | 0.64s | 0.80s | 0 → 0 | 一致 | 60,436 → 60,436 | 60,023 → 60,023 | 2 / 0 |
| `p72_dem_120_curated` | 1.58s | 1.92s | 2 → 2 | 一致 | 60,047 → 60,047 | 60,024 → 60,024 | 2 / 0 |
| `p72_cities_120_fast` | 0.79s | 0.72s | 0 → 0 | 一致 | 59,953 → 59,953 | 31,699 → 31,699 | 2 / 0 |
| `p72_cities_120_curated` | 1.48s | 1.89s | 2 → 2 | 一致 | 59,262 → 59,262 | 31,696 → 31,696 | 2 / 0 |
| `p72_ecology_180_fast` | 0.74s | 0.68s | 0 → 0 | 一致 | 73,927 → 73,927 | 37,992 → 37,992 | 2 / 0 |
| `p72_ecology_180_curated` | 1.56s | 2.55s | 2 → 2 | 一致 | 73,927 → 73,927 | 37,935 → 37,935 | 2 / 0 |
| `p75_distribution_fast` | 2.26s | 1.83s | 0 → 0 | 一致 | 29,582 → 29,582 | 33,962 → 33,962 | 2 / 0 |
| `p75_distribution_curated` | 6.34s | 4.29s | 3 → 3 | 一致 | 29,246 → 29,246 | 33,962 → 33,962 | 2 / 0 |
| `p75_new_fast` | 3.34s | 2.42s | 0 → 0 | 一致 | 43,786 → 43,786 | 45,764 → 45,764 | 2 / 0 |
| `p75_new_curated` | 7.35s | 5.90s | 3 → 3 | 一致 | 43,769 → 43,769 | 45,768 → 45,768 | 2 / 0 |
| `p75_series_fast` | 1.50s | 1.29s | 0 → 0 | 一致 | 28,846 → 28,846 | 41,375 → 41,375 | 2 / 0 |
| **`p75_series_curated`** | **2.22s** | **1.47s** | **1 → 0** | **一致** | 28,846 → 28,846 | 41,375 → 41,375 | 2 / 0 |
| `p75_auto_fast` | 0.83s | 0.80s | 0 → 0 | 一致 | 18,207 → 18,207 | 29,828 → 29,828 | 2 / 0 |
| `p75_auto_curated` | 1.84s | 1.75s | 2 → 2 | 一致 | 18,120 → 18,120 | 29,828 → 29,828 | 2 / 0 |
| `p75_detail2_fast` | 1.13s | 1.03s | 0 → 0 | 一致 | 29,669 → 29,669 | 38,933 → 38,933 | 2 / 0 |
| **`p75_detail2_curated`** | **2.06s** | **1.21s** | **1 → 0** | **一致** | 29,669 → 29,669 | 38,933 → 38,933 | 2 / 0 |
| **18 组总计** | **38.38s** | **33.19s** | — | **18/18 像素完全一致** | 字节完全一致 | 字节完全一致 | **全部 0 缺失、0 细线/零宽线** |

附加实测场景（`after_profile/summary.json`）：
- `p72_dem_curated_locked`（显式锁定 `north_arrow` 与 `legend`）：`0.765s`，`preview_count=0`，跳过 `alternative (furniture_locked_by_design)` 与 `repair (no_repair_triggers)`。
- `p72_dem_fast_vf`（`fast` + `visual_feedback`）：`1.939s`，`preview_count=2`（仅 `baseline` + `visual`），跳过 `alternative (fast_mode_skips_alternative)` 与 `repair (no_repair_triggers)`。
- `p72_dem_asc_reuse`（`.asc` 栅格启用 `reuse=True`）：首次 `miss` `0.791s`，二次 `hit` `0.018s`（~44× 加速）。
- 共享图例（`p75_series_*`：`legend.layers == ["T0"]`）、统计图模块（`p75_distribution_*`：`["histogram", "box"]`；`p75_new_*`：`["scatter", "violin", "histogram"]`）及不同候选胜出（`p72_cities_120_curated`、`p75_auto_curated` 仍选中 `alternative`，`p75_new_curated` 仍选中 `repair`）均保持不变。

## 4. 验证命令

```powershell
$env:PYTHONPATH="$PWD\src"
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe -m pytest tests/test_p78_render.py tests/test_quality_loop.py tests/test_render_budget.py tests/test_composition.py tests/test_cartography_helpers.py tests/test_p72_color.py tests/test_p72_layout.py tests/test_p72_benchmark.py tests/test_p75_benchmark.py tests/test_publication_styling.py tests/test_paper.py -q
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe -m pytest tests/test_cartography_integration.py -k "quality_loop or curated or fast_compact or choropleth_recipe or adaptive_legend or dynamic_detail or locator_and_scoped" tests/test_p72_color_render.py tests/test_p75_multiscale.py -q
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe -m pytest tests/test_p75_plots_render.py tests/test_server.py -q
F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe output_demo/p78/run_compare.py
```

## 5. 限制与未验证项

- 本次实测覆盖 P7.2 4 个代表场景（89/120/180 mm，栅格分类/连续色带/矢量分级注记/中英文）与 P7.5 5 个代表场景（统计板、OLS+Violin+直方图、3 面板共享图例、自动定位图、多细节联排），均含 `fast` 与 `curated`；未运行全量 30 例 P7.2 矩阵和全部 14 例 P7.5 矩阵（`detail3`–`detail6` 等长耗时组合仅通过单元测试与集成回归验证）。
- 单次单图 `curated` 存在可移动图饰时（如 `p72_land_89_curated`、`p75_new_curated`），仍需渲染不同候选及最终回读 `.qgz` 以确保可编辑工程持久化无损；进一步消除多候选间重复绘制统计板（`board_plots.py`）属于统计绘图模块范围，未在本次跨范围改动。
- 单次计时受 Windows 后台负载波动影响，绝对耗时以多例对比和候选渲染次数减少为准。
