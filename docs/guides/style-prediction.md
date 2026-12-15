# 智能样式预测与自动制图路由指南（0.9.0）

本指南说明 GISMap `0.9.0` 在矢量图层语义探查基础上提供的规则驱动样式推荐（`style_prediction.py`）与 `recipe="auto"` 自动制图决策（`auto_map.py`），以及面向 `style_layer` 与 `create_map_layout` 的可执行契约。

---

## 1. 模块边界与共享接口

自动矢量制图分为统计探查、样式预测、决策装配三层，严格保持纯离线、原始输入不可变与 PyQGIS 双进程隔离：

1. **语义统计层**（`src/gismap_mcp/qgis_worker/field_semantics.py`）
   - `profile_layer(layer, *, mode="auto")` 输出纯统计摘要字典（不含样式推荐）：
     `scan`（`"full"` / `"sample"`）、`rows_scanned`、`feature_count`、`fields`（含 `name`、`role`、`numeric`、`eligible`、`min`、`max`、`distinct`、`null_count`、`unit`、`reasons`、`warnings`）。
   - 对标记 `role="boundary"` 或 `role="background"` 的上下文边界层，以及要素数 `<= 1` 的外框图层，`auto_map` 不触发多余全表扫描。

2. **样式预测层**（`src/gismap_mcp/qgis_worker/style_prediction.py`）
   - `predict_styles(profile, geometry, request="")`（纯 Python，不依赖 PyQGIS）接收 `profile`、小写几何类型（`"polygon"` / `"point"` / `"line"`）和可选中文/英文意图文本 `request`，返回 JSON 兼容字典：
     - `recommended_fields`: `[{"field", "role", "confidence", "why"}]`
     - `ignored_fields`: `[{"field", "reason"}]`
     - `warnings`: 中文提示/风险说明列表
     - `styles`: `[{"style", "why", "confidence", ...}]`，其中每个 `style` 均为可直接传入 `style_layer` 与 `create_map_layout` 的真实样式字典（严禁生成不存在的渲染器或色带）。
     - 若存在同量纲三项非负可加分项，附加 `ranked_group` 供 `ranked` 联动排序图核对。

3. **自动制图决策层**（`src/gismap_mcp/qgis_worker/auto_map.py`）
   - 将 `profile_layer` + `predict_styles` 接入 `recipe="auto"`（含 `plan_only=True`）。
   - 在 `match` 与 `MAP_INPUT_REQUIRED` 详情中提供候选理由、有界诊断列表（`candidates`、`ignored_fields`、`warnings`）及对应总数（`candidate_count`、`ignored_field_count`、`warning_count`）。

---

## 2. 语义制图规则与误选保护

| 字段角色 / 场景 | 处理策略 | 样式 / 警告行为 |
| --- | --- | --- |
| `identifier` / `code` / `constant` / `empty` / `sequence` | **硬排除**写入 `ignored_fields` | 永不自动选作专题分级字段 |
| `numeric_text` | **只解释不静默强转** | 写入 `ignored_fields` 并在 `warnings` 提示先显式转为数值列 |
| `error` | 默认排除并给出**误差警告** | 仅显式点名时以低置信度生成并持续警告 |
| `geographic_measure` | 默认排除 | 仅请求显式提及面积/长度时按顺序分级 |
| `total` | **避免面域默认分级，提示归一化** | 面图层默认不直接分级；提示转为密度/占比或用于 `ranked` 分项校验 |
| `density` | 顺序分级首选 | `graduated` + `semantics="sequential"` + `crameri_batlow` |
| `change` | 零中心发散 | `graduated` + `semantics="diverging"` + `center=0` + `crameri_vik` |
| `ratio`（比值 vs 占比） | 区分中性基准 `1` 与 `0–100%` 占比 | 相对比值/倍数/区位熵使用 `semantics="ratio", center=1`；`占比/share/pct/%` 或 `[0,1]` 比例使用顺序色带，**不默认为 1** |
| `category` | 离散分类 | `categorized` + 色盲友好 `okabe_ito`（`<=8` 类）或 `brewer_paired`（`9–12` 类）；`>20` 类排除 |
| 双变量（`polygon`） | 两个有效互补数值字段 | `{"renderer": "bivariate", "fields": [f1, f2]}` |
| 同量纲三项构成（`polygon`） | 三项同单位分项 + 可选合计列 | 路由 `ranked` 并逐行核对分项之和与合计字段 |
| `point` / `line` 推荐 | 依几何输出可执行样式 | 点支持 `graduated`、`categorized`、`heatmap`、`single`（`marker_shape`）；线支持 `graduated`、`categorized`、`single`（`casing_mm`） |

> [!IMPORTANT]
> **热点统计与热力图边界**：`热点统计 / hotspot` 不等同于无权重 `heatmap`；点图层缺少可用正值权重字段时，无权重热力图会下调置信度并输出警告，不会被自动当作加权密度或空间热点统计选用。

---

## 3. `recipe="auto"` 自动选优、显式覆盖与兼容性

1. **高置信且唯一才自动选**：仅当最高分候选置信度 `>= 0.76` 且领先次优竞争字段 `>= 0.08` 时自动选择；存在多候选接近或仅有低置信/常量/未归一化总量字段时，抛出 `MAP_INPUT_REQUIRED` 并附候选列表与中文原因。
2. **明确双变量 / 热力请求禁止降级**：用户请求明确要求双变量（`bivariate`）或热力图（`heatmap`）时，若当前图层几何类型或可用字段不满足条件，直接抛出 `MAP_INPUT_REQUIRED`，绝不回退为普通单变量分级。
3. **占比向量请求与栅格统计分离**：对矢量图层传入 `"森林占比设色"`、`"share"` 等请求时，识别为矢量占比分级而非误路由到栅格 `statistics`（保留栅格 `statistics` 与剖面图契约不变）。
4. **显式配置优先与偏好兼容**：
   - `auto_recipe` 中显式传入的 `field`、`palette`、`count`、`classes`、`mode`、`semantics`、`center`、`number_format`、`label_field` 等参数优先于预测默认值，并与 `preferences`（`memory` / `design`）协同；
   - 拼写错误或与语义冲突的配置（如对发散字段指定顺序色带触发 `PALETTE_SEMANTIC_CONFLICT`）在 `plan_only=True` 与实际渲染阶段均立即报错；
   - `match["style"]` 始终与实际写入 `layers[*].style` 的最终生效样式保持完全一致。
5. **既有能力全保留**：完全保留已审核模板精确匹配（`approved_maps.lookup`）、历史源样式复用（`source_style`）、跨图/系列/详图/地形/栅格统计、同单位分项和校验以及旧版 mock profile 单元测试契约。

6. **双变量 3×3 原生矢量图例**：
   - 当专题图层采用 9 条规则的 `bivariate` 渲染器时，[`bivariate_legend.py`](../../src/gismap_mcp/qgis_worker/bivariate_legend.py) 自动将 9 条平行文字图例替换为紧凑的原生矢量 3×3 矩阵图例（使用真实 `QgsLayoutItemShape` 色块、`QgsLayoutItemPolyline` 轴刻度线与 `QgsLayoutItemLabel` 轴标题/区间标签，可保留于 `.qgz` 并在 PNG/PDF 中以矢量文本清晰渲染）。
   - 横纵轴字段名与断点优先读取渲染时写入并经规则表达式核验的 `gismap/bivariate_spec` 原生结构元数据及 `filterExpression()` 原始表达式（[`bivariate_spec.py`](../../src/gismap_mcp/qgis_worker/bivariate_spec.py)），兼容含逗号字段名与近邻大数断点（如 `1000000` 与 `1000001`），仅在无元数据/无表达式的旧规则场景回退标签解析；断点展示按区分所需的最小有效位数格式化，不添加无意义尾零。
   - 若地图中同时包含边界或普通专题图层，组合图例将常规图层从 `QgsLayoutItemLegend` 左侧分离展示并隐藏双变量原始 9 条文字节点；若在桌面 QGIS 中**手工更改双变量渲染器的符号颜色、规则过滤器或分级断点**，须重新运行布局生成或通过 `create_map_layout` 重建该静态矢量九宫格图例（已有静态图元与标注不会随图层符号编辑器自动联动更新）。

---

## 4. 验证与样例产物

- 纯 Python 单元测试：[`tests/test_style_prediction.py`](../../tests/test_style_prediction.py)、[`tests/test_bivariate_legend.py`](../../tests/test_bivariate_legend.py)
- 真实 PyQGIS 集成测试：[`tests/test_style_prediction_integration.py`](../../tests/test_style_prediction_integration.py)、[`tests/test_bivariate_legend_integration.py`](../../tests/test_bivariate_legend_integration.py)
- 真实端到端样例（保留不可变输入与 `.qgz` / `.qpt` / `.png` / `.pdf` / `.qml` 交付物）：`output_demo/0.9.0/demo`、`output_demo/0.9.0/legend-check`
