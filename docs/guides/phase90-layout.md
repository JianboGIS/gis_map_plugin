# Phase 9.0 自适应布局与制图美学（Adaptive Layout & Cartographic Aesthetics）

Phase 9.0 在不新增 MCP 工具（保持 17 个对外工具）且不改动既有公开 Schema（`quality_loop`、`reference_layout`、`visual_feedback`、`design`、`locator`）的前提下，将纯 Python 自适应版面规划器接入 GISMap 生产级 PyQGIS 渲染管线与 Phase 8.5 自动审图/受限回退闭环。

## 1. 核心目标与模块分工

| 模块 | 职责 |
| --- | --- |
| `src/gismap_mcp/qgis_worker/adaptive_layout.py` | 纯 Python（零顶层 QGIS 导入、零 `stdout` 输出）自适应布局与制图美学规划器：配置参数（`AdaptiveAestheticConfig`）、地理纵横比与有效图幅占比模型、图例密度与位置选择、标题排版与视觉层级换行、图饰比例与角点/区位图避让。 |
| `src/gismap_mcp/qgis_worker/render_plan.py` | `locked_options_from_params()` 统一锁集合与 `plan_adaptive_for_render()` 调度入口；`_fit_auto_page()` 委托至自适应规划器，确保候选签名与锁定约束一致。 |
| `src/gismap_mcp/qgis_worker/layout_geometry.py` | 兼容扩展 `choose_auto_layout_shape(..., legend_entries=...)`，保留全部已有纯几何助手签名。 |
| `src/gismap_mcp/qgis_worker/layout.py` | 基于真实加载后的图层样式构建 `LegendProfile`，应用自适应版面规划、长标题智能换行、图饰碰撞消解与区位图角点排序，并在 `layout.adaptive_layout` 中输出结构化诊断指标。 |
| `src/gismap_mcp/qgis_worker/layout_furniture.py` | 比例尺支持四角锚点（含避让重排）并在报告中返回 `anchor`。 |
| `src/gismap_mcp/qgis_worker/multiscale.py` | `add_locator()` 升级为多角点净空排序（避开指北针、比例尺、分图标签、图内图例与高密度要素，并给已有图饰增加 ~2 mm 缓冲），输出实际落位 `corner`。 |
| `src/gismap_mcp/qgis_worker/quality_loop.py` & `render_budget.py` | 在 `quality_loop` 渲染中启用自适应布局（保留 `mode="fast"` 单趟零预览预算）；在 Phase 8.5 第 2 轮图例越界修复中支持未锁定图例切换侧栏；在 `assessment`、`quality.html` 与 `compact` 摘要中透出 `adaptive_layout` 指标。 |

## 2. 自适应规划模型

### 2.1 地理纵横比与有效图幅占比（Effective Map Occupancy）

地图框面积占比（`frame_occupancy`）往往会掩盖图框与研究区形状不匹配造成的内部白边（左右竖条或上下横条）。Phase 9.0 引入**有效数据占比**指标：

- 设地理范围纵横比 $R = \Delta x / \Delta y$，图框纵横比 $F = w / h$；
- 纵横比贴合度 $\text{aspect\_match\_ratio} = \min(F/R, R/F) \in (0, 1]$；
- 有效图幅占比 $\text{effective\_occupancy} = \frac{\sum w_i h_i \cdot \text{aspect\_match\_ratio}_i}{W_{\text{page}} H_{\text{page}}}$。

据此进行确定性决策：

1. **双图自动堆叠**：在 `preset="auto"` 且 `reference_layout.grid` 未锁定时，当双幅对比图地理纵横比 $R \ge 1.50$，自动由 `1×2` 并排切换为 `2×1` 上下堆叠，避免两个宽幅走廊被挤压成窄方框。
2. **固定幅面图例侧置/底置优化**：在 `quality_loop` 中对固定幅面单图（如 `standard_a4_landscape` 297×210 mm）严格保持纸张尺寸不变，但当切换图例位置（`right ↔ bottom`）可使有效图幅占比提升 $\ge 8\%$ 且图例无溢出时自动切换（如宽幅东西走廊由 72 mm 宽右侧栏切换为底部 3 列紧凑图例）。
3. **自动幅面高宽贴合**：在 `preset="auto"` 模式下，根据实际标题高度（含两行换行）、图例预测高度、标注留白与地理纵横比紧致拟合页面高度，消除大面积无效留白。

### 2.2 图例密度与排布策略

渲染前从真实加载的 QGIS 图层样式统计 `LegendProfile`（总条目数、图层数、最长标签打印宽度 mm、是否含连续色带）：

- **稀疏图例（$\le 5$ 条且非极端竖幅 $R > 0.58$）**：保留 `smart_layout` 的图内净空角点嵌入机会，最大化地图面积；
- **竖幅区域（$R \le 0.58$，或 $R \le 0.82$ 且图例条目 $\ge 6$）** 在 $\ge 115\text{ mm}$ 页面上自动切换为右侧竖排图例；
- **高密度图例（$\ge 9$ 条）**：在未锁定图例位置时避免强塞图内造成注记遮挡，转为图外多列（2–4 列）并按预测高度动态分配条带空间。

### 2.3 标题排版与视觉层级

`plan_title_typography()` 结合可用页宽、正文/图例字号（`body_pt`）与估算打印宽度：

- 在 `title_pt` 未锁定时维护视觉层级（`title_pt / body_pt >= 1.25`），防止长标题在 89 mm 窄栏被 `fit_text` 压缩至 6–7 pt；
- 超出可用宽度 94% 的单行中英文长标题，优先在语义边界（空格、标点、汉字/连词如“与/及/和”）拆分为长度均衡的 2 行，并自动扩展 `title.height_mm`；
- 若调用方通过 `design.title_pt` 锁定字号或标题已包含手动 `\n`，则**绝不修改锁定字号或手动换行**。

### 2.4 图饰比例与区位图（Inset）避让

- 在未锁定 `arrow_fraction` / `scale_fraction` 时，指北针尺寸按图框短边 $\sim 8.8\%$ 缩放并限制在 `[5.5, 11.5] mm`（落入 `print_quality.composition` 的最佳区间 `7%–12%`），比例尺宽度受限于窄栏 `38%` / 宽栏 `28%`。
- 当指北针与比例尺在窄图框发生重叠或间距 $< 1.4\text{ mm}$ 时，优先将未锁定图饰移至净空角点。
- 区位图（`locator`）通过 `rank_locator_corners()` 自动跳过已被指北针、比例尺、分图角标、图内图例占用的角点，并在占用掩膜中为已有图饰保留 ~2 mm 安全净空，避免与图饰及注记碰撞。

## 3. 锁定优先级与向后兼容性

Phase 9.0 严格遵守如下优先级（高优先级不可被低优先级覆盖）：

1. **显式人工锁定与模板**：`.qpt` 自定义模板（完全跳过自适应重写）、`map_statistics.ranked`（固定版式）、`panel_extents`（严格保持用户范围不裁切）、`quality_loop.design`（`title_pt`、`legend_pt`、`panel_pt`、`north_arrow`、`legend`、`legend_columns`、`scale_fraction`、`arrow_fraction` 等）、`quality_loop.visual_feedback`。
2. **参考版式约束（`quality_loop.reference_layout`）**：严格保留既有键 `frame_mm`、`gap_mm`、`legend_mm`、`grid`，不向任何严格 Schema 注入新键。
3. **Phase 9.0 自适应规划**：仅在 `preset="auto"` 或 `quality_loop`（或含 `smart_layout` / `locator` 的安全局部优化）下调整未锁定项；直接调用静态自定义预设（如 `standard_a4_landscape`、`lab_poster`）保持原有行为不变。
4. **Phase 8.5 自动审图与受限回退**：在真实导出后执行 `review85.assess_layout` 检查；若自适应规划已无碰撞与越界，Phase 8.5 触发 0 轮额外修复（保留 `standard` 早退与 `fast` 单趟预算 `preview_count == 0`）；若仍有极端拥挤残留缺陷，最多执行 2 轮受回归保护守卫（`check_regression_guard`）约束的版面微调，退化时自动回退至保留的 `baseline`。

## 4. 可运行示例

以下示例仅使用现有公开参数（无新增工具、无新增 Schema 键），可在项目本地虚拟环境（`.venv`）中直接运行真实无头 QGIS 渲染：

```python
from pathlib import Path
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import find_qgis

backend = HeadlessWorkerBackend(find_qgis(), timeout=300, startup_timeout=300)
try:
    out_dir = Path("output_demo/phase90_example")
    out_dir.mkdir(parents=True, exist_ok=True)

    # 示例 1：自动幅面（preset="auto"），根据研究区纵横比与图例密度自动规划页面与图例位置
    auto_res = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": "path/to/basin_zones.geojson",
                    "name": "流域土地覆被",
                    "style": {
                        "renderer": "categorized",
                        "field": "zone",
                        "palette": "okabe_ito",
                    },
                }
            ],
            "project_path": str(out_dir / "adaptive_auto.qgz"),
            "preset": "auto",
            "title": "2020—2025年典型流域多目标生态适宜性与重点分区空间分布图",
            "quality_loop": {"mode": "standard", "dpi": 300},
        },
    )
    print("有效图幅占比:", auto_res["layout"]["adaptive_layout"]["map_occupancy"])
    print("Phase 8.5 评分:", auto_res["export"]["layout_review"]["score"])

    # 示例 2：固定 A4 横版 + 单趟快速模式（fast）+ 人工锁定字号与指北针位置
    locked_res = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": "path/to/corridor.geojson",
                    "name": "廊道分区",
                    "style": {"renderer": "categorized", "field": "zone", "palette": "okabe_ito"},
                }
            ],
            "project_path": str(out_dir / "adaptive_locked.qgz"),
            "preset": "standard_a4_landscape",
            "title": "东西向廊道空间分区",
            "quality_loop": {
                "mode": "fast",
                "dpi": 300,
                "compact": True,
                "design": {"title_pt": 13, "north_arrow": "top-left"},
            },
        },
    )
    print("快速预览次数:", locked_res["quality_loop"]["preview_count"])  # 始终为 0
    print("最终自适应摘要:", locked_res["quality_loop"]["final"]["adaptive_layout"])
finally:
    backend.close()
```

## 5. 真实无头 QGIS 前后定量对比实测（Before / After）

以下数据均通过本地 `.venv` + 无头 QGIS 3.44 实测导出并由 `adaptive_layout.compute_map_occupancy` 与 Phase 8.5 `review85` 自动测得（对应 `tests/test_phase90_integration.py`）：

| 测试场景 | 对比方案 | 有效图幅占比 (`effective_occupancy`) | 图框占比 (`frame_occupancy`) | 纵横比贴合 (`aspect_match`) | 空白比例 (`whitespace`) | 版面策略变化 | Phase 8.5 评分 / 碰撞 / 越界 |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| **竖幅研究区** (`R = 0.42`, 6 类) | 优化前（静态 `standard_a4_landscape`） | 16.18% | 46.72% | 34.63% | 83.82% | 横版 297×210 + 右图例 | 100.0 / 0 / 0 |
| **竖幅研究区** (`R = 0.42`, 6 类) | **优化后（`preset="auto"`）** | **43.86% (+171%)** | **64.27%** | **68.25%** | **56.14% (-27.7 pp)** | **竖版 165×218.4 + 右侧紧凑图例** | **100.0 / 0 / 0** |
| **宽幅单图** (`R = 2.80`, 固定 A4 横版) | 优化前（静态 `standard_a4_landscape`） | 20.24% | 46.72% | 43.32% | 79.76% | 72 mm 宽右侧栏图例 | 100.0 / 0 / 0 |
| **宽幅单图** (`R = 2.80`, 固定 A4 横版) | **优化后（`quality_loop fast` 保持 297×210）** | **39.91% (+97%)** | **53.55%** | **74.53%** | **60.09% (-19.7 pp)** | **底部 3 列紧凑图例（0 次预览）** | **100.0 / 0 / 0** |
| **宽幅双图对比** (`R = 2.80`, 2 情景) | 优化前（静态 `cn_journal_compare_2x1`） | 17.99% | 34.21% | 52.59% | 82.01% | `1×2` 左右并排 | 100.0 / 0 / 0 |
| **宽幅双图对比** (`R = 2.80`, 2 情景) | **优化后（`preset="auto"`）** | **53.98% (+200%)** | **53.99%** | **99.99%** | **46.02% (-36.0 pp)** | **`2×1` 上下堆叠** | **100.0 / 0 / 0** |
| **89 mm 窄栏拥挤图**（长中文标题 + 8 类图例 + 点注记） | 优化前（静态 `nature_single`） | — | — | — | — | 标题被压至 **7.1 pt**（单行）；1 列图例**越界** (`within_page=False`) | **88.0 / 0 / 1 越界** |
| **89 mm 窄栏拥挤图**（长中文标题 + 8 类图例 + 点注记） | **优化后（`column="single"` 自适应）** | — | — | — | — | 标题智能 2 行 **9.0 pt**；2 列图例完全在页内 (`within_page=True`) | **100.0 / 0 / 0** |
| **区位图避让**（`locator.auto=True` + 指北针 + 比例尺） | 自适应角点避让 | — | — | — | — | 自动跳过 `top-right`（指北针）与 `bottom-left`（比例尺），落位净空角点并留 ~2 mm 净空 | **100.0 / 0 / 0** |

## 6. 已知限制与后续建议

1. **经纬网外部标注边界**：与 Phase 8.5 文档一致，QGIS `QgsLayoutItemMapGrid` 不向 PyQGIS 暴露逐条经纬网刻度文字的精确外包框，自适应规划通过预留 `annotation_margin_mm`（窄栏 3.6 mm / 常规 4.0–4.5 mm）来防裁切。
2. **极端高密度全满底图下的区位图**：若研究区不透明面要素铺满图框四角且无任何留白，`locator.auto=True` 会如实返回 `visible=False, reason="no_clear_space"` 而不会强行压盖主体数据；此类场景建议使用外置详图模板（如 `journal_detail_pair`）。
3. **跨图集/上游参考风格协同**：本阶段严格通过既有 `quality_loop.reference_layout` 与 `design` 键承接上游参考图提取及论文规划参数，后续上游若需传递更多版式偏好，仍应通过既有锁定接口映射而无需破坏底层渲染 Schema。
