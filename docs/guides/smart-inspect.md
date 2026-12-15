# 智能图层探查与字段语义建议指南（`inspect_layer`）

本指南说明 GISMap `0.9.0` 在保留只读探查与 5 行抽样契约的基础上，为矢量图层新增的字段语义画像（`field_profile`）与制图样式建议（`style_suggestions`）能力。

---

## 1. 参数与模式说明

`inspect_layer` 在保持既有 17 个 MCP 工具总数不变的前提下，新增两个可选参数：

| 参数 | 默认值 | 可选值 / 类型 | 说明 |
| --- | --- | --- | --- |
| `field_profile` | `"auto"` | `"auto"` / `"none"` / `"sample"` / `"full"` | 控制矢量语义画像与样式建议模式；传入非法类型或未知枚举值返回 `INVALID_PARAMETER`。 |
| `request` | `None` | `str \| None` | 可选制图意图（如 `"按人口密度分级设色"`），透传至 `predict_styles` 以改善推荐排序。 |

### 模式行为矩阵

- **`field_profile="auto"`（默认）**：
  - 小表自动全量扫描、大表自动抽样扫描，避免默认触发额外全量开销；
  - 返回紧凑型 `field_profile`（含 `scan`、`precision`、`sampling`、`rows_scanned`、`feature_count`、`field_count`、`returned_field_count`、`truncated`、`omitted_field_count`、`summary`、`truncation_note`、全表抽样偏差 `warnings` 及最多 16 个字段概要 `fields`）；
  - 每个紧凑字段概要均保留 `distinct_capped`（避免把 `2048` 统计上限误读为精确基数），并在宽表截断时优先保留首选样式及高置信推荐涉及字段的紧凑统计；
  - 返回紧凑型 `style_suggestions`（`recommended_fields` 上限 5、`styles` 上限 5、`ignored_fields` 上限 8、`warnings` 上限 6 且优先保留关键风险提示，并附带 `counts`、`returned_counts`、`truncated`、`truncation_note`，始终保留首选样式）。
- **`field_profile="sample"`**：
  - 强制抽样扫描，返回与 `auto` 相同上限与结构的紧凑型 `field_profile`（`precision="sampled"`，保留抽样偏差 `warnings`）与紧凑型 `style_suggestions`。
- **`field_profile="full"`**：
  - 强制全量扫描并返回完整 `field_profile`（不截断字段列表、保留全部字段分布与语义原因）及完整未截断的 `style_suggestions`。
- **`field_profile="none"`**：
  - 跳过语义画像与样式预测，仅返回基础元数据（与历史只读元数据一致）。

---

## 2. 安全、性能与兼容性约束

1. **只读与非破坏性**：所有探查均以只读方式打开数据源，绝不修改原始数据集。
2. **`sample_limit=0` 原始行零泄露规则（统计极值保留）**：
   - `sample_limit` 仍限制在 `0..5`；
   - 当 `sample_limit=0` 时，`sample_rows` 恒为 `[]`，同时会剥离 `field_profile` 与 `style_suggestions` 中任何潜在原始样例值字段（如 `samples`、`examples`、`top_values` 等），不回传任何原始属性行；
   - `min`、`max`、`distinct`、`distinct_capped`、`null_count`、`precision` 属于聚合统计量而非原始样例行，仍正常返回以支持量级、发散/比值范围与中文图例判断。
3. **内部非制图调用零额外开销**：`inspect_dataset()` 默认 `field_profile="none"`，使 `gismap:analysis` 等内部空间分析前置探查保持零重复语义诊断；公开 `inspect_layer` 工具、`runner` 与 `gismap:workflow` / `gismap:batch` 统一通过 `inspect_from_params()` 默认使用 `"auto"`。
4. **栅格保持旧行为**：栅格图层仅验证 `field_profile` 参数合法性，返回结构与旧版完全一致，不附加 `field_profile` 或 `style_suggestions`。
5. **向后兼容请求形状**：未显式传入非默认参数时，`server.py` 转发给后端的请求字典保持原有 3 键结构（`path`、`sample_limit`、`include_invalid_geometry_count`）。

---

## 3. 工作流一致性与样式衔接

- 直接调用 `inspect_layer` 与通过 `run_qgis_algorithm` 调用 `gismap:workflow` / `gismap:batch` 执行 `action="inspect_layer"` 共享同一分发入口 `inspect_from_params`，返回契约完全一致。
- `style_suggestions.styles[i].style` 为可直接传入 `style_layer` 的合法样式字典（例如 `graduated`、`categorized`、`single`），调用方可按需直接应用或覆写色带与分级数。
