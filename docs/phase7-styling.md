# Phase 7 科研制图样式

以下 JSON 可以作为 `style_layer` 的 `style`，也可以放入 `create_map_layout` 的 `layers[i].style`。样式由 QGIS 原生渲染器保存，能在项目和 QML 中继续编辑。

## 连续色带、离散分级与色标

```json
{
  "renderer": "pseudocolor",
  "palette": ["#153B65", "#78BFC0", "#F7E8A4"],
  "min_value": 0.01,
  "max_value": 100,
  "classes": 16,
  "color_space": "cielab",
  "stretch": "log",
  "colorbar": "horizontal",
  "unit_suffix": " mg/L",
  "extend": "both"
}
```

- 连续伪彩色和矢量分级填色默认在 D65 白点的 CIELAB 空间采样，超出 sRGB 色域的通道会截断。指定 `"color_space": "rgb"` 可沿用原来的 sRGB 插值。类别色板保持原有顺序。
- 连续色带的 N 个区间使用 N+1 个色标节点，包含两个端点。`"discrete": true` 使用 N 个上界和 N 种颜色，首尾色均取自完整色带。离散模式不支持连续色标、对数和 gamma。
- 设 `"stretch": "log"` 时须满足 `0 < min_value < max_value`，不可同时设置 `gamma`。节点按等比排列，QGIS 在相邻节点之间作线性插值。增大 `classes` 可改善近似，最多 32 个区间。输入数据含零或负值时，请先根据研究目的设为 NoData 或明确给出正的显示下限。下限以下的值会显示为首色。
- `colorbar` 支持 `horizontal` 和 `vertical`。连续色标显示两个端点，可用 `labels` 覆盖节点标签，例如 16 个区间可以用 `{"0":"低","16":"高"}`。对数色标的等长位置表示相等的比值，未绘制内部刻度和直方图。
- `extend` 可设为 `neither`、`min`、`max` 或 `both`。箭头标在对应的端点文字旁，表示该端还包含范围外的值。该选项不检测超界数据。对数模式或启用箭头时，未指定方向则默认竖向。

## 多波段影像

```json
{"renderer":"multiband_rgb","bands":[4,3,2],"stretch":"percentile"}
```

`bands` 按红、绿、蓝顺序指定当前栅格中从 1 开始的波段编号。请根据文件实际波段顺序填写。默认使用前三个波段。`minmax` 为各波段分别拉伸到自身极值，`percentile` 取 2% 和 98% 分位点，`none` 保留原值，适合已经拉伸的字节型影像。跨时相比较应使用统一辐射处理的影像并关闭逐景自动拉伸。

## 双变量面填色

```json
{
  "renderer":"bivariate",
  "fields":["income","risk"],
  "x_cuts":[3,5],
  "y_cuts":[0.1,0.4],
  "colors":[
    ["#E8E8E8","#ACD6CF","#5AC8B7"],
    ["#D4B3D4","#A0A4C1","#5698B9"],
    ["#BC80BD","#856DB0","#3B4994"]
  ]
}
```

两个字段均须为数值型。颜色矩阵的列按第一个字段由低到高排列，行按第二个字段由低到高排列。例如首行末列表示高收入、低风险。每个轴使用两个严格递增的切点，恰好等于切点的值归入较低的一组。空值不着色。省略切点时按字段独立计算三分位数，遇到重复边界时需手工指定切点。QGIS 图例列出九条独立规则。比较多幅地图时，建议显式复用同一组切点和颜色。

## 显著性叠加

```json
{"renderer":"significance","field":"p","threshold":0.05,"pattern":"hatch","color":"#333333"}
```

将含检验结果的面图层叠在主题层上方。只有 `0 ≤ p < threshold` 的多边形显示图案，阈值默认为 0.05。`pattern` 可选 `hatch`、`cross` 或 `dots`。该渲染器只读取已有数值字段，不执行统计检验或多重比较校正。

## 经纬网与比例尺

预设的经纬度标签带有东西南北半球后缀，精度随间距变化。自适应排版从 1、2、2.5、5 的十进制倍数中选择比例尺分段。输出的 `layout.maps[i].scale_bar.units_per_segment` 记录实际每段长度，其单位见同一对象的 `units`。
