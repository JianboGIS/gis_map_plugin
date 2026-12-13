# Phase 7.5 多尺度布局

在 create_map_layout 中使用已有的 layers 和 locator 参数。以下索引从 0 开始，坐标使用主图 CRS。无需在线底图。

```python
layers = ["study.gpkg", {"path": "region.gpkg", "visible": False}]
locator = {"auto": True, "layers": [1]}
```

在 journal_compact 中可用隐藏图层提供区位背景，避免背景扩大主图。自动模式按各图层变换后的外包矩形检查相交，不能保证实际要素覆盖。区位图保留独立的样式覆盖，透明度按原不透明度的 55% 渲染，关闭矢量标注。主图通过 QGIS overview 关联。显式 extent 须包含主图，按正方形补齐短边。显式 size_mm 固定在 12–55 mm 范围内。未指定时逐级缩小至 12 mm。区位图占位检查包括主图渲染像素、标注、地图整饰与详图范围。

检查 layout.maps[0].locator。visible 为 false 时，no_clear_space 表示可用空白不足，occupancy_unavailable 表示无法获得占位数据。可扩大页面或指定较小尺寸。main_frame_too_small 表示范围框短边不足 1 mm，可缩小背景范围。context_outside_main、empty_context、invalid_context_crs 和 context_transform_failed 需要检查背景数据和坐标系。

## 放大图

journal_detail_pair 使用 panel_extents=[None, box1, box2]，可给 1–6 个 [xmin, ymin, xmax, ymax]。适配宽高比后仍须位于主图内。支持 180 mm 印刷宽度。各详图用不同颜色关联主图，先试直线，再试折线及面板间隙。按输入顺序避开其他详图、标注、整饰和先前引线。有限候选均受阻时保留色框，详图 leader.visible 为 false，reason 为 no_clear_path。可调整详图顺序。工程与 QPT 保留可编辑对象。

## 多期与情景

journal_series_2、journal_series_3、journal_series_4、journal_series_6 使用相同范围。例如四情景使用 panel_layers=[[0],[1],[2],[3]]，panel_labels 可写中英双语。为各情景设置一致的变量单位、分类断点、颜色和标签，图层名称建议使用共同变量名。相应位置的调色板、伪彩色、分级或分类渲染器经过核对后共享图例。冲突返回 INVALID_PARAMETER。不会自动重分类。复杂符号的形状、数据定义覆盖和单位仍需人工核对。

运行 python -m pytest -q tests/test_p75_multiscale.py 验证实际 QGIS 导出、混合坐标系、引线绕行和分类冲突。
