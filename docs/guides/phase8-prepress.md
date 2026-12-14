# Phase 8 印前检查

设置 `quality_loop.paper.print` 后，论文包会在 `preflight.json` 中保存各图的 PDF 检测记录和校样路径。建议同时核对最终印刷尺寸下的字形、细线和图例。

## PDF

- `pdf_evidence.pages` 是从每页 CropBox、旋转角和 UserUnit 得到的实际宽高（mm）。每图应只有一页，与布局宽高偏差超过 0.2 mm 时标记 `pdf_page_size`。
- `text_runs` 统计非空文字绘制指令，`image_draws` 统计图像绘制次数，`vector_paths` 统计含绘制段且描边或填充不完全透明的路径。无文字指令会标记 `no_pdf_text`，包括全部转曲的图。文字存在仍需检查字符是否可复制、字形是否完整。
- `missing_fonts` 标出缺少嵌入字库数据的资源。Type 3 字体检查字形程序。字体资源可能包含未用字体，透明、裁切与遮挡也会影响最终可见效果。
- `stroke_diagnostics` 定位零宽和低于 0.08 mm 的描边，考虑图形状态中的线宽、描边透明度及嵌套表单矩阵。非等比变换使用两轴长度的较小值估计，不能替代逐像素复查。

## 色觉与灰度校样

校样按白纸背景合成透明 PNG。红色、绿色和蓝黄色觉缺失模拟在 sRGB 线性空间应用 Machado 等人的 1.0 严重度矩阵，灰度校样使用相对亮度。校样最长边 1050 px。

每个提供了类别色板的图层分别计算模拟后的 D65 CIELAB 欧氏距离。ΔE76 小于 8 的色对列入 `collisions`，最多列 20 对，`collision_count` 提供实际总数，`nearest_pairs` 标注每层最接近的两个类别及距离。阈值是筛查经验值。没有至少两个类别色块时返回 `no_comparable_swatches`，仍可查看四张校样。连续色带、纹理、底图叠加和邻接关系需另行判断。

## 离线复核

`python -m pytest -q tests/test_phase8_prepress.py tests/test_p71_visual.py tests/test_publication_regressions.py tests/test_gallery_publication.py`

在 Phase 7.5 的 13 份 QGIS 样本中，全部检测到文字、矢量路径和嵌入字体，最细描边 0.1399 mm。用 Poppler 复查 89 mm 土地覆盖图，湖泊与林地的灰度距离为 8.536，接近筛查阈值。黑白印刷时宜提高两类明度差或添加区别纹理。

连续色带在每种模拟的 `gradients` 中单列。按顺序采样至多九个色标，报告明度跨度、最小相邻 ΔE76 和对应数值区间。色带渐变本身允许相近颜色，因此这项结果不计入分类碰撞数。采样无法排除两个色标之间的局部反转。
