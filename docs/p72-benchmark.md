# Phase 7.2 跨领域制图基准

在仓库根目录运行，要求本机 QGIS 和项目开发环境（含 numpy、Pillow、pypdf）。每次完整渲染用新目录名，防止覆盖基线。

```powershell
$env:PYTHONPATH="$PWD\src"
$py="F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe"
New-Item -ItemType Directory -Force output_demo/p72 | Out-Null
$env:TMP=$env:TEMP="$PWD\output_demo\p72"
& $py -m pytest -q tests/test_p72_benchmark.py
& $py scripts/p72_benchmark.py integrated
# 仅从已有文件重建报告及缩略图
& $py scripts/p72_benchmark.py integrated --report-only
```

打开 `output_demo/p72/integrated/index.html`，按列查看 89、120、180 mm 原图和 PDF。每个样例目录保留 QGZ、请求、样式及 300 dpi 导出。用 `report.json` 中的 cases[].id 对齐 baseline 和 integrated，比较 checks、paper、prepress、classes。报告记录渲染时的 Git HEAD，字体和 QGIS 版本变化可能影响结果。任一检查失败或样例出错返回 1。

## 数据定义

全部为合成示意，地理坐标仅供测试。所有数值和年份均不代表观测或预测。

|场景|输入|
|---|---|
|admin 全国尺度行政区示意|6 × 4 规则格代替行政单元，不表达真实国界或区划|
|cities 城市群|24 个扰动网格点及站号|
|basin 狭长流域|变宽曲带的 24 个相接分区|
|dem 山地|高斯山体叠加周期起伏|
|land 土地利用|五类整数栅格|
|poi 城市 POI 密度|固定种子 72，两个点簇共 240 点，在归一化坐标上累加高斯权重，表示相对密度|
|ndvi 多年对照|2010、2020、2030 各一幅，直接模拟五个等级，固定区间标签和颜色，分图共享色带|
|ecology 英文生态研究|24 个样点的模拟丰富度分级，英文版式|

## 994443a 实跑记录

30 幅全部导出。PDF 单页宽度误差小于 0.25 mm，PNG 宽度误差小于 2 px，折算高度与 PDF 相差小于 0.3 mm。全部检出 PDF 字体且预检未报缺失。工程图层名称及勾选状态、四级矢量分级数量、连续色带的 11 个节点数量、离散值与标签及颜色均符合请求。18 幅通过所有自动检查。土地利用和三个年份的 NDVI 共 12 幅各有 5 条零宽描边，故基线检查退出码为 1。预检另以 0.08 mm 为细线阈值。

全部标记 manual_overlap_review。请按印刷尺寸查看站号相互遮挡、图例裁切、指北针和比例尺压盖专题内容，以及刻度与边框的间距。字体嵌入和图层树检查无法保证每个字形或地图要素可见。
