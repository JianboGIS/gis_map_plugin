# Phase 7.5 离线验收

在仓库根目录运行，使用已配置 QGIS 的项目环境。

```powershell
$env:PYTHONPATH="$PWD\src"
$py="F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe"
& $py scripts/p75_benchmark.py --baseline
& $py scripts/p75_benchmark.py
& $py -m pytest tests/test_p75_benchmark.py -q
```

每次写入 output_demo/p75 下独立时间戳目录。report.json 中按 name 对照两次运行的 job、result.layout、pdf、width 和 errors。任一 errors 非空即返回 1。index.png 按报告顺序排列，conflict 应拒绝颜色冲突，故留空。保留同目录 TIFF、QGZ、QPT、300 dpi PNG 和 PDF，移动时整目录复制。

- EPSG:32632 的三期栅格各 120 × 120，100 m 像元。每行循环平移三条等宽色带，各类 4800 格、48 km²。T3 是低对比度的 300 m 背景，仅供定位图使用。
- 中文 89 mm 直方图与箱线图、英文 180 mm 散点与时间和误差图检查数据与标题。完整运行另测同组小提琴、三色分箱及线性回归，预期斜率 2、截距 1、R² 为 5/6。PNG 的颜色与墨迹覆盖检查只能筛查明显漏绘，仍需放大检查拟合线端点、分布形状和文字。
- 120 mm 显式定位范围在完整运行中另与自动范围和自动加显式范围对照。三期 180 mm 检查各期图层、共同范围及单一图例。
- 检查可编辑地图项、面板位置范围、PDF 嵌字、零宽和低于 0.08 mm 的描边以及页宽（容差 0.2 mm）。人工复核 index.png 和原图中的遮挡、图例与连接线。

## 集成结果

完整模式使用 180 mm 验证全部 1–6 框。仅旧版基线保留 4–6 框的 200 mm 设置。
验收脚本逐段检查可见引线是否穿过其他详图内部。省略的引线必须返回
`no_clear_path`。本机六框图中 b 绕行，c、d 直连，e、f、g 使用对应色框。
请根据色框和位置复核归属，必要时调整详图顺序。

Windows 全量基准共 14 项，通过 13 份导出及一次预期拒绝。PDF 最小描边
实测 0.1399 mm。区位图的覆盖检查只使用外包矩形，仍需核对实际要素。
