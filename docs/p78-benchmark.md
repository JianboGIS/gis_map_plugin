# Phase 7.8 离线基准

在工作树根目录使用 Windows x64、已安装的 QGIS LTR 和项目虚拟环境。脚本打印本轮独立目录，保留 report.json、PNG 快照和中间文件。只读引用旧报告及其快照，不共享缓存。

```powershell
git merge-base --is-ancestor f982e0e HEAD
$env:PYTHONPATH="$PWD\src"
$py="F:/AI/Projects/gis_map_plugin/.venv/Scripts/python.exe"
& $py -m pytest -q tests/test_p78_benchmark.py
& $py scripts/p78_benchmark.py
$base="F:/AI/Projects/gis_map_plugin/p78-astraB/output_demo/p78/tmplqkm072x/report.json"
& $py scripts/p78_benchmark.py --baseline $base
```

每组 rows 首项为预热，默认另测三轮，按字段取中位数。快速检查可用 `--repeat 1 --n 1024`，对照要求同一边长。seconds_ratio 为本轮除以旧值。缺旧快照时图像对照为 null。CI 不设速度门槛。

- p72 admin 固定 24 个面，120 mm、150 dpi、英文、启用 reuse。计时覆盖后端请求，双图组为两个并发独立工程的总墙钟时间，含快照复制。fast 原请求重放后将首面 score 从 0 改为 22，再请求同一工程。只测试布局复用。
- 仅基准子进程包装 layout_export._export_one，逐次记录成功文件及字节，包含预览，不统计 QGIS 内部绘制遍数。若集成改用其他导出入口需同步调整探针。RGB 对比统计变化像素和通道平均绝对差，不检查 PDF 视觉效果。
- 每轮栅格独立启动进程。构造 3072² Float32，值为行优先索引模 997，计算两倍加一，分块逐像元对照整数公式。计时排除启动、造数和校验。峰值是计算返回时 Windows 进程生命周期 PeakWorkingSetSize，含 QGIS 和造数。未覆盖 NoData 和其他表达式。
- tools 保存 FastMCP list_tools 完整非空定义及紧凑 UTF-8 字节。reply_bytes 为去除探针的后端结果同口径大小，受路径长度影响，未计 MCP 封装。建议把重复示例移至文档，描述保留显式参数优先级、交付物与复核要求。可按需启用已有 compact，保留完整审计文件和默认返回字段。

## f982e0e 实测

Windows 11、Python 3.12.14、QGIS 3.44.15-Solothurn。17 个工具，create_map_layout 描述 432 字符，工具定义 2552 B。原始数据采集后用同一版本 contract 和 summarize 补入完整定义与汇总。集成树对照见下表。试跑和其他负载可能影响时延。

|场景|中位秒|导出次数|导出 B|返回 B|
|---|---:|---:|---:|---:|
|fast 冷|1.463|2|55456|9397|
|热|0.036|0|0|9396|
|输入变更|1.939|2|54907|9389|
|curated|4.968|4|115461|11377|

三轮均 miss → hit → miss。热图相同，变更后 28331 像素不同，curated 与 fast 相差 4120 像素。双图池 1 和 2 分别为 3.227 和 2.856 秒，六对图无差异。gismap:numpy_rastercalc 中位 0.301 秒，峰值中位 313778176 B，三轮错误像元均为零。

## 集成树 a63d674 对照 f982e0e

QGIS 3.44.15，三轮中位数。用上文的 `--baseline` 命令复测，原始报告保存在本机 `output_demo/p78/tmpe3imo56y/report.json`。两轮基准运行时的系统负载可能不同，耗时变化不能全部归因于代码。

| 场景 | 基线秒 | 集成秒 | 集成版导出次数 |
|---|---:|---:|---:|
| fast 冷启动 | 1.463 | 1.103 | 2 |
| 热命中 | 0.036 | 0.021 | 0 |
| 输入变更 | 1.939 | 1.095 | 2 |
| curated | 4.968 | 3.152 | 4 |
| 双图单进程 | 3.227 | 2.577 | 每张 2 |
| 双图双进程 | 2.856 | 1.570 | 每张 2 |
| 栅格计算 | 0.301 | 0.227 | 无 |

fast 和 curated 对基线共六对 PNG 的 RGB 差异均为零。此处 curated 有不同的候选，导出次数与基线相同。等价候选跳过情形见 [渲染对照](p78-render.md)。双图并发与串行的六对 PNG 均一致。工具定义未变化。3072² 栅格各轮错误像元为零，进程峰值工作集的中位数从 313778176 B 降至 260300800 B，下降 17.0%。另一个更复杂的 4096² 算式减少了临时内存但耗时增加，见 [计算记录](p78-engine.md)。

集成后执行 `python scripts/p72_benchmark.py integration-a63d674`，30 个样例通过自动检查，文字重叠仍需人工复核。执行 `python scripts/p75_benchmark.py`，13 个样例导出成功，1 个不兼容系列图例按预期被拒绝，包括一至六幅详图在内的 14 项均无检查错误。全量 `python -m pytest -q` 通过 781 项，3 项因平台文件权限、符号链接或大小写条件跳过。
