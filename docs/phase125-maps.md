# Phase 12.5 长株潭制图验收

## 0.8.1 图例复核

0.8.0 综合图的右侧图例占用了可用于放大主图的空间。修订后的自动单图会优先在图内试放，保持页宽和图框比例。无足够空间时保留外置图例。显式锁定图例位置或栏宽时保留原约束。

用下文相同输入重跑，成果位于 `output_demo/phase125/legend-fix/7e7dfe4eb3/`。综合图宽 190 mm，高约 247.73 mm，图框宽 173.6 mm。实际图例位于左下方，字号 8 pt，掩膜净空 14 mm。PNG 为 2244 × 2925，工程重开导出的 RGB 与初次导出相同。三联图像元与原版一致。原有地图合规复核提示仍适用。

## 历史验收

2026-12-14，Windows 本机 QGIS 3.44.15-Solothurn 无头模式，候选版 0.7.0。此项通过。仅限内部验收，未测桌面插件、其他版本或平台。未改产品或发布包。

## 复现

项目根目录运行，使用现有 Pillow、pypdf 和 PATH 中的 pdffonts。每次新建随机目录。

```powershell
.venv/Scripts/python scripts/phase125_maps.py output_demo/czt_leisure_suitability output_demo/phase125/maps
.venv/Scripts/python -m pytest tests/test_phase125_maps.py -q
```

三个测试通过，覆盖配色与图层顺序、标注设置、源文件变化检测。按本地《长株潭城市群休闲空间适宜性空间分析报告》，raw 含原始资料，processed/vectors 为纠偏投影后的 DataV 市县界和 OSM 主要道路（含区外 10 km 缓冲），results 中生态、综合、都市 LSI 栅格为 200 m、EPSG:4526。仅复制后两处共六个输入。before.json 和 after.json 的 SHA-256 一致，未重算指标或核验原始采购。未对整个源目录做哈希。

## 实测与证据

最终目录为 output_demo/phase125/maps/92c3b3a14e，env.json 为独立环境检查。series 和 dense 各有原图 PNG、缩略 JPG、PDF、QGZ、QPT、job.json、create_map_layout.json、quality.json、export_map.json 和 audit.json。通过公开 create_map_layout 建图，export_map 重开工程输出到 reopen。保留同目录数据副本。未在桌面手工编辑。初次与重开 PDF 均单页，标题可提取，字体清单见 *.fonts.txt，正文见 *.txt。微软雅黑和粗体均嵌入并有 Unicode 映射。

|图|300 dpi 像素|按图框宽度和投影米数计算的比例尺|范围 xmin, ymin, xmax, ymax（米）|
|---|---|---|---|
|series|2244 × 1052|三幅均约 1∶5,281,190|38283284.60, 2870756, 38534315.40, 3183244|
|dense|2244 × 2498|约 1∶1,783,552|38277773.13, 2866271.16, 38535674.74, 3188398.48|

横纵比例尺相对差小于 0.01%，均包住 processed/step1_summary.json 市界范围。三联图共用 0–100 色带，50 km 比例尺在左下空白。预览检查四边刻度、指北针、图例及标题无明显遮挡或裁切，相邻框省略部分经度文字。单图重开后 23 个区县标注，石峰区与荷塘区分行可辨，区外道路来自缓冲范围。缩略图细路较淡，建议看原尺寸。两图 review_required=false，仍保留 CHINA_MAP_COMPLIANCE 的 map_review_required=true，公开使用前需另行审图。

## 调整记录

同级 8480ef5af5 显式指定三个相同 panel_extents 触发总览与细节模式，返回 INVALID_PARAMETER。去掉该参数后共享自动范围。787b768058 将栅格置顶遮住内部线条，223b557062 改为市界、区县界、道路、栅格自上而下，默认标注仍过近。最终 labels.font_size=6.5、halo_size=0.45。自动检查无法替代目视判读。未确认阻断性产品缺陷。
