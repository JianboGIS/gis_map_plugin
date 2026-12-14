# Phase 7.2 配色与符号

在图层 style 中使用以下配置可绘制连续栅格。

```json
{"renderer":"pseudocolor","palette":"viridis","classes":24,"color_space":"oklch"}
```

graduated 和 pseudocolor 沿用 cielab 默认值，heatmap 与 interpolate_palette 默认 rgb。oklch 使用 D65、色相短弧和无彩色邻点借色，超出 sRGB 时固定明度与色相、二分降低彩度。QGIS 在生成的连续采样点之间仍按 RGB 混合。直接指定色值时使用 #RGB、#RRGGBB 或 Qt #AARRGGBB，透明度单独线性插值。图层 opacity 接受 0 到 1 或大于 1 至 100 的百分数。

|数据|推荐设置|
|---|---|
|连续大小|顺序色带 cividis 或 viridis。离散栅格分级上界包含等号，首末级使用端点色。|
|正负异常|发散色带 brewer_rdbu，令 min_value 与 max_value 关于零对称。奇数级可保留中央色，色带本身不会改变断点。|
|方向或相位|phase_cycle，连续模式首尾同色，离散模式省略重复尾色。|
|名义类别|categorized 或 paletted 搭配 okabe_ito。按原顺序循环，类别过多时请补充形状、标签或纹理。categorical、qualitative 和 nominal 色带用于有序渲染会报错。|

色觉缺陷读者可优先选用 cividis 和 okabe_ito。相位图增加方向标记，双变量图补充行列数值与图例，显著性使用 hatch、cross 或 dots 叠加。双变量矩阵按行 y、列 x 排列，边界值归入较低级。显著性仅显示 0 ≤ p < threshold。RGB 和假彩均按 bands 的红绿蓝顺序指定从 1 起算的波段号，波段含义以数据说明为准。

运行 pytest tests/test_p72_color.py 时，集成测试调用本机 QGIS 生成合成数据的六幅 PNG 并校验像素。另见 tests/test_publication_styling.py 的 QML 断点与规则测试。
