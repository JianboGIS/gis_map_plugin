# 参考图检索与版式迁移

给 `create_map_layout` 的 `quality_loop.paper.references` 传入本地图像路径列表。指定 `memory: false` 可关闭本次参考图索引写入。检查导出目录中的 `plan.json`，核对每个任务的 `quality_loop.reference_layout.grid`、图层配色和统计模块顺序。

图库的 `catalog.json` 可为 GIS 条目增加 `"structure":{"grid":[1,3],"placement":"bottom"}`。行列数各为 1 至 3，总面板数支持 1、2、3、4、6。显式声明优先，来源为 `declared`。通过图框间距推断的结果标为 `measured`。图框证据不足时保留空值。检索结合文字、结构标签、空间占用与颜色分布，有本地视觉模型时加入图像相似度。版式建议保留用户指定的专题色带、模块顺序与位置。

## 本机复现

```powershell
python scripts/p8_reference_check.py <图库目录> <三联参考图.png> <长株潭数据目录>
```

使用安装了本项目及依赖的 Python 和本地 QGIS。数据目录应包含 lsi_ecological_200m.tif、lsi_integrated_200m.tif 和 lsi_urban_200m.tif。输出位于 output_demo/p8 下的新目录。

本机用 Phase 7.5 土地覆盖三联图做无文字查询，24 张样图中首位为 gis-16，自动识别出 6 张图的网格。此例只验证检索流程，无法据此估计图库准确率。单独用同一张三联图指导长株潭情景制图，三个面板共享 0–100 的 Batlow 色带。180 mm、300 dpi 样张实测为 179.917 × 92.075 mm，最细描边 0.2199 mm，灰度模拟明度跨度 75.09。印前检查见 [检查说明](phase8-prepress.md)。

在集成树 a63d674 中将交付 ZIP 解压到新目录，运行包内的 `python reproduce.py`。重建的 2125 × 1086 PNG 与包内原图逐像素比较，RGB 差异为零。PDF 和 QGZ 均可重新生成，未比较其二进制内容。
