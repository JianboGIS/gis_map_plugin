# 矢量字段统计与语义画像指南 (`field_semantics`)

本指南说明 GISMap `0.9.0` 新增的纯统计字段语义画像模块 [`field_semantics.py`](../../src/gismap_mcp/qgis_worker/field_semantics.py) 与规则引擎 [`field_semantics_rules.py`](../../src/gismap_mcp/qgis_worker/field_semantics_rules.py) 的输出契约、判定规则与安全降权机制。

---

## 1. 公共接口与设计边界

```python
from gismap_mcp.qgis_worker.field_semantics import profile_layer

profile = profile_layer(layer, mode="auto")  # mode: "auto" | "full" | "sample"
```

- **纯统计、不含推荐**：只输出字段统计摘要与语义角色，不生成样式参数或制图推荐。
- **不输出属性值样例**：仅聚合数值极值（`min`/`max`）、去重计数（`distinct`）与空值/异常计数，使用 `blake2b` 摘要追踪唯一值，不在返回结构或警告文本中泄漏原始行属性值。
- **零几何扫描与内存上限**：PyQGIS 环境下使用 `QgsFeatureRequest.NoGeometry` 跳过几何反序列化；单字段 `distinct` 集合上限为 `2048`（超出后置 `distinct_capped=True` 且 `distinct_precision="lower_bound"`）。
- **严格 JSON 安全与原生整数精度**：`NaN`、`Inf`/`-Inf` 仅计入 `nan_count`/`inf_count` 并从 `min`/`max` 中排除；`QVariant NULL` 与纯空白字符串统一计入 `null_count`；原生 `int` 保持完整 64 位精度（不经 `float`/`round` 中转，`2**53` 与 `2**53+1` 严格区分）。

### 返回结构

- 顶层字段：`scan`（`"full"` 或 `"sample"`）、`rows_scanned`、`feature_count`（未知行数且触发截断抽样时为 `None`）、`mode`、`sampling`（含 `rows_iterated`、`rows_sampled`、`max_scan_budget`、`truncated_by_budget`、`precision`）、`crs`、`unit_groups`、`domains`、`warnings`、`fields`。
- `fields` 每项包含：`name`、`alias`、`type_name`、`role`、`numeric`（原生数值列布尔）、`eligible`（可自动数值分级布尔）、`min`、`max`、`distinct`、`distinct_capped`、`distinct_precision`、`null_count`、`nan_count`、`inf_count`、`negative_count`、`zero_count`、`finite_count`、`numeric_text_rate`、`leading_zero_count`、`leading_zero_risk`、`unit`、`unit_group`、`domain`、`reasons`、`warnings`。

---

## 2. 扫描与代表性抽样策略

| 条件 | `scan` | 说明 |
| --- | --- | --- |
| `mode="full"` 或已知 `feature_count <= 5000` | `"full"` | 全表流式扫描，`distinct_precision` 在未超上限时为 `"exact"` |
| `mode="auto"` 且 `feature_count > 5000` | `"sample"` | 在最多 `100,000` 行窗口内生成含首尾行的有界确定性等距抽样索引（目标 `2000` 行，已知 `>= 2` 行时至少采 `2` 行），减轻顺序偏差 |
| `mode="auto"` 且 `feature_count` 未知（`< 0`） | `"full"` / `"sample"` | 先流式扫描，若 `<= 5000` 行自然结束则转为 `"full"`；否则在 `5000` 行截断为 `"sample"`，置 `feature_count=None` 并发出顺序偏差警告 |
| `mode="sample"` | `"sample"` | 强制抽样（`<= 2` 行全量保留首尾）；抽样模式下**禁止断言全表为 `constant`**，对从 `0`/`1` 起与行位置一致且无业务语义的整数字段保守降权 |

---

## 3. 15 类语义角色 (`role`) 与安全降权规则

| `role` | `eligible` | 识别与降权规则 |
| --- | --- | --- |
| `identifier` | `False` | `ORIG_FID`、`TARGET_FID`、`JOIN_FID`、`OBJECTID`、`FNODE_`、`LPOLY_`、`ID`、`唯一标识` 等（词边界分词，避免误杀 `grid`/`valid`） |
| `code` | `False` | `adcode`、`code`、`dlbm`、`行政区划代码`、`编码`、`邮编` 等；即使原生为整数也禁止自动数值分级 |
| `constant` | `False` | 仅在 `scan="full"` 且 `rows_scanned >= 2`、非空唯一值数为 `1` 时判定 |
| `empty` | `False` | 无有效记录、全空值或非空值全为 `NaN`/`Inf` |
| `sequence` | `False` | 结合字段名（`seq`/`row_no`/`序号`）与连续等步长整数特征；存在 `pop`/`gdp`/`year` 等真实业务词时不误杀 |
| `numeric_text` | `False` | 原生文本列中可解析数字占比 `>= 80%`；保留 `numeric=False` **不强转**，输出 `numeric_text_rate` 与前导零风险 `leading_zero_risk` |
| `error` | `False` | 词边界匹配 `gap`/`rms`/`rmse`/`residual`/`error`/`误差`/`残差`/`均方根` 等（不误伤 `terrain`），安全降权 |
| `geographic_measure` | `False` | 经纬度或未知坐标系下未标明物理单位的 `AREA`/`LENGTH`/`Shape_Area`/`Shape_Length`；已显式标明 `m`/`m²`/`ha`/`km²`/`亩` 等单位的字段（如 `AREA_M2`/`LENGTH_M`/`面积_平方米`）归为 `total`/`continuous` |
| `total` | `True`* | 总量/合计/人口/GDP/耕地面积等绝对量及对应单位组（`area`/`population`/`currency` 等） |
| `density` | `True`* | `人口密度`、`人均GDP`、`pop_density`、`gdp_per_capita` 及 `人/km²`、`元/人` 等复合强度指标 |
| `ratio` | `True`* | `占比`、`覆盖率`、`relative_ratio`、围绕基准 `1.0` 的相对比值与百分比（`change_rate` 归入 `change`） |
| `change` | `True`* | `变化率`、`增长率`、`距平`、`temp_anomaly`、`delta`/`yoy` 等（跨 `0` 正负分布会提示零中心发散特征） |
| `continuous` | `True`* | 一般定量数值列，以及存在多重业务语义冲突（如 `total` 与 `density` 冲突）时的安全降权目标 |
| `category` | `False` | 布尔列、土地利用/地类（`land_use`/`土地类别`）、低基数文本及离散整数等级 |
| `text` | `False` | 高基数文本或备注/说明字段 |

> \* 注：`total`/`density`/`ratio`/`change`/`continuous` 仅在原生 `numeric=True` 且有效有限唯一值 `>= 2`（且非抽样单值）时置 `eligible=True`。

---

## 4. 单位分组 (`unit_groups`) 与字段别名 (`alias`)

- 同时解析 `field.name()` 与 `field.alias()`，兼容 Shapefile DBF 10 字符截断字段名配合中文别名（如 `rkmd` + `人口密度(人/km²)`、`zjz_pct` + `增长率(%)`）。
- 自动归纳单位分组（`area`、`length`、`population`、`density`、`currency`、`ratio`、`mass`、`volume`、`energy`、`temperature`、`time`），并在顶层 `unit_groups` 中汇总同单位组字段，便于后续对比、堆叠或构成图使用。
