# 智能样式校验、中文图例与极小面尺度描边指南

本指南说明 GISMap 0.8.2 第一阶段在 `style_layer` 与 `create_map_layout`（内嵌 `layers[i].style`）上提供的统一样式校验、发散/比值色带约束、中文图例数值格式与极小面尺度描边能力。

---

## 1. 统一参数校验与纠错

`style_layer` 与 `create_map_layout` 共享同一套纯 Python 校验模块 [`styling_validation.py`](../../src/gismap_mcp/qgis_worker/styling_validation.py)，在 MCP 入口与 PyQGIS Worker 两侧执行一致检查：

- **拼写与未知参数纠错**：识别顶层 `style`、矢量 `labels`、`tiny_polygon_stroke` 中的未知键名与常见别名误写（如 `pallete` -> `palette`、`outline_width` -> `stroke_width`、`color_space: "lab"` -> `"cielab"`），返回结构化 `UNKNOWN_PARAMETER` / `INVALID_PARAMETER` 与 `details.suggestions`。
- **非法数值拦截**：拒绝布尔值伪装数字、`NaN`/`Inf`、越界参数（如 `classes` 不在 `2..32`、`gamma` 不在 `0.1..10`、仅单边提供 `min_value` 或 `max_value`、对数拉伸 `min_value <= 0`、非严格递增 `breaks`、非 `custom` 模式混用 `breaks`）。
- **字段与图层/几何匹配**：
  - 缺失或不存在的字段返回 `UNKNOWN_FIELD`，并在 `details.suggestions` 中给出最接近的可用字段名；
  - 栅格/矢量渲染器与参数混用返回 `WRONG_LAYER_TYPE`；
  - 几何类型不匹配（如点/线层启用 `bivariate`、`significance` 或 `tiny_polygon_stroke`，面/线层启用 `heatmap` 或 `marker_shape`，面/点层启用 `casing_mm`）返回 `GEOMETRY_MISMATCH`。

---

## 2. 发散 / 比值语义校验与可覆盖风险警告

```json
{
  "renderer": "graduated",
  "field": "temp_anomaly",
  "semantics": "diverging",
  "center": 0,
  "palette": "crameri_vik",
  "classes": 6
}
```

- **语义字段**：`semantics` 支持 `"sequential"`、`"diverging"`、`"ratio"`、`"categorical"`（也可使用 `"diverging": true` 简写）。`"center"`（别名 `"midpoint"`）默认对 `"diverging"` 取 `0`、对 `"ratio"` 取 `1`，也支持任意有限自定义数值；`"ratio"` 要求 `center > 0`。
- **顺序色带冲突**：当显式声明 `semantics` 为 `"diverging"` 或 `"ratio"` 时，若指定已知顺序/分类/环形色带（如 `viridis`、`crameri_batlow`、`terrain_dem`、`okabe_ito`），立即抛出 `PALETTE_SEMANTIC_CONFLICT` 并推荐内置发散色带（`brewer_rdbu`、`brewer_spectral`、`crameri_roma`、`crameri_vik`）。未指定 `palette` 或设 `"auto"` 时自动回退到 `"crameri_vik"`。
- **中心锚定**：当 `center` 位于数据区间内时，连续栅格伪彩色会将色带中点颜色严格锚定在 `center`，矢量分级设色也会将类边界和冷暖色半区围绕 `center` 切分。
- **不确定风险警告与覆盖**：
  - 包括 `CENTER_OUTSIDE_RANGE`、`UNSPECIFIED_CENTER_ON_ONE_SIDED_DATA`、`ASYMMETRIC_DIVERGING_RANGE`、`RATIO_NON_POSITIVE_VALUES`、`IMPLICIT_DIVERGING_PALETTE_RISK`、`CUSTOM_PALETTE_SEMANTICS_UNVERIFIED`、`DIVERGING_CENTER_NOT_IN_BREAKS`。
  - 默认以结构化 `warnings` 返回（不阻断现有/多面板共享色阶渲染）；
  - 可传入 `"override_warnings": true` 或警告码列表（如 `["CENTER_OUTSIDE_RANGE"]`）显式确认并抑制；
  - 若传入 `"strict": true`，未覆盖的风险警告将升级为 `STYLING_WARNING_AS_ERROR`。

---

## 3. 中文图例数值格式（万 / 亿）

```json
{
  "renderer": "graduated",
  "field": "pop",
  "mode": "jenks",
  "classes": 5,
  "number_format": "zh"
}
```

- **默认兼容**：未设置 `number_format`（或设为 `"default"` / `"standard"`）时，保持原有逗号千分位与小数格式完全不变。
- **统一量级**：启用 `"number_format": "zh"`（兼容 `"cn"`、`"chinese"`、`"wan_yi"`）后，按整组断点/色标端点的最大绝对值统一选用量级（`>= 1e8` 统一用 `亿`，`>= 1e4` 统一用 `万`，`< 1e4` 保持原单位；`0` 显示为 `"0"`），避免同一图例中混用 bare 数值、`万` 和 `亿`。
- **精度防重复与原断点保留**：当相邻断点在默认小数位下会折叠为相同文本（如 `10000` 与 `10040`）时自动提升小数精度直至所有相邻区间标签互不重复；所有 QGIS `QgsRendererRange` 与 `ColorRampItem` 的原始数值断点保持精确不变。
- **布局与连续色标联动**：`style_layer` / `create_map_layout` 会在图层上记录 `gismap/number_format` 属性，[`layout_legend.py`](../../src/gismap_mcp/qgis_worker/layout_legend.py) 在渲染连续色标图例（`QgsColorRampLegendNode`）或带有 `legend.number_format: "zh"` 的图例时同步保持中文量级与防重复标签。

---

## 4. 可选极小面尺度描边

```json
{
  "renderer": "single",
  "color": "#5ab4ac",
  "stroke_color": "transparent",
  "tiny_polygon_stroke": {
    "min_size_mm": 0.8,
    "stroke_width_mm": 0.4,
    "stroke_color": "#01665e"
  }
}
```

- **默认关闭，仅作用于极小面**：`tiny_polygon_stroke` 默认不启用（传 `true` 使用默认参数 `min_size_mm=0.8`、`stroke_width_mm=max(0.35, base+0.15)`；非面图层启用返回 `GEOMETRY_MISMATCH`）。
- **物理单位与比例尺表达式**：描边宽度使用 `QgsUnitTypes.RenderMillimeters` 物理毫米，并通过 QGIS 原生符号数据定义属性 `PropertyStrokeWidth`（及按需 `PropertyStrokeColor`）绑定 `@map_scale` 与真实平方米面积表达式：
  - 普通/大型面严格保持原有 `stroke_width` 与 `stroke_color`；
  - 仅在图面等效尺寸小于 `min_size_mm`（或图面面积小于 `min_area_mm2`）时放大描边；
  - 不修改任何原始矢量几何，生成原生可编辑的 `.qml` 与 `.qgz`。
- **已知限制**：
  - 未启用 `tiny_polygon_stroke` 时默认不改变任何现有符号、布局或图框裁剪逻辑；启用且未自设 `stroke_color`/`stroke_width` 时，普通面保持图层原有默认线色与线宽，仅缩小到阈值的极小面应用增强描边。
  - 在未设置 `@map_scale` 的独立样式预览环境下回退使用 `reference_scale`（默认 `1,000,000`）；地理坐标系（如 `EPSG:4326`）面积通过中心纬度余弦近似换算为平方米，大跨度极高纬度面要素建议先重投影到等积/高斯投影后再制图。
  - 对 `extent_padding: 0` 的零留白期刊预设（如 `cn_journal_double`），若要素（含极小面）恰好位于图层外接矩形左/右/上/下边界上，地图框边缘仍可能裁切半边描边；此时应传入带四周留白的 `panel_extents`（或添加外围范围控制图层）以确保要素完整落入图幅内部且避开图例区。
