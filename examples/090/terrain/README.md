# B05 · 北卡罗来纳地形与土地覆盖

本组使用北卡罗来纳州 Wake County 西南部的开放教学数据复现 R02、R03、R06。分析和制图通过 GISMap `HeadlessWorkerBackend` 运行。输入准备和独立比对在 QGIS 自带的 Python 中完成。标准 Python 环境只需要已安装的 GISMap 项目和测试用的 pytest、Ruff。QGIS 需自带 GDAL、NumPy 及 native、GDAL Processing provider。案例运行无需另装可选依赖。

## 复现

从仓库根目录在 PowerShell 中执行。准备和运行的目标均使用新目录，输入与输出目录须分开。

```powershell
$python = ".venv/Scripts/python.exe"
$base = "output_demo/090/b05/terrain/replay-$([guid]::NewGuid())"
& $python examples/090/terrain/run.py prepare --data-dir "$base/data"
& $python examples/090/terrain/run.py run --data-dir "$base/data" --output-dir "$base/run-1"
& $python examples/090/terrain/run.py run --data-dir "$base/data" --output-dir "$base/run-2"
$env:GISMAP_B05_TERRAIN_DATA = (Resolve-Path "$base/data").Path
& $python -m pytest -q tests/test_b05_terrain.py
& $python -m ruff check examples/090/terrain tests/test_b05_terrain.py
```

`prepare` 通过匿名 HTTPS Range 下载三个原始 ZIP 成员，检查固定归档版本及每个文件的字节数和 SHA-256。实测传输 810,332 字节，解压后共 2,801,997 字节。缓存可复制到离线机器。每轮运行前后核对输入目录全部文件及摘要。标准 Python 的 `run` 拒绝常规 Python socket 联网操作，子进程禁用 PROJ 网络。独立容器断网结果见[整组复验](../../../docs/acceptance/0.9.0-b05.md)。

每轮输出 `report.json`、独立参照、数值结果、可编辑 QGIS 工程和 PNG。R02 同时输出 `R02-zone-area.csv`。在各自输出目录中打开工程即可加载相对路径引用的成果。

## 来源和授权

Helena Mitasova、Markus Neteler 编制的 OSGeo North Carolina educational dataset 0.8（2008-05-18），GeoTIFF 归档发布于 2015-06-09。数据和其适配成果采用 CC BY-SA 3.0 Unported。地图页脚标明署名、改编和许可。原始数据包括 USGS National Elevation Dataset 30 m 高程、北卡罗来纳州 1996 年简化土地覆盖及 Wake County 主要道路栅格。文件级大小、摘要、归档 ETag 与来源链接见 [sources.json](sources.json)。[OSGeo 下载索引](https://grass.osgeo.org/sampledata/north_carolina/) · [版本与图层目录](https://www.grassbook.org/wp-content/uploads/grasslocations/nc_spm_08_contents.html) · [原始来源目录](https://www.grassbook.org/wp-content/uploads/ncexternal/nc_datalist.html) · [署名与致谢](https://www.grassbook.org/wp-content/uploads/grasslocations/CREDITS.txt) · [许可](https://creativecommons.org/licenses/by-sa/3.0/)

## 核对

固定研究窗口为 EPSG:5070 NAD83 / Conus Albers，边界 `1533900, 1546200, 1543200, 1554300`，30 m × 30 m，310 列 × 270 行。分类和道路采用最近邻，高程源与目标的标称像元均为 30 m，按 2×2 双线性邻域插值，显式设置 `XSCALE=1` 和 `YSCALE=1`，使 GDAL 3.10 与 3.13 使用相同的采样范围。参照在执行 GISMap 工具之前从源文件和算法定义计算，[expected.json](expected.json) 固定像元数、面积、样本值和分级数量。普通 Float32 容差为 `1e-5 + 1e-5 × |参照|`。掩膜、类别、像元数、网格和 CRS 做精确核对。

- **R02 分区面积。** 在网格中线划分 West 和 East 演示分区。独立把目标像元中心逆投影到原始土地覆盖栅格，读取最近邻分类并对照 GISMap `native:zonalhistogram`。面积等于类别有效像元数乘 900 m²。核对分区键、边界、面积、Albers 等积方法、米制单位、分类和 NoData。西区有效 27,094 个、NoData 14,756 个，东区有效 41,850 个。[分类定义](https://grass.osgeo.org/grass-stable/manuals/r.category.html)
- **R03 DEM、坡度和高程图。** `gdal:slope` 采用 Horn 算法。水平与高程均以米计，比例 1，输出角度，关闭边缘插值。用独立的加权差分逐像元比对，保留实际缺测掩膜。真实坡度绝对容差为 `5e-5°` 加相对项，以覆盖 Float32 方向和式相减的舍入。附加的 9×9 平面在 30 m 网格下每列升高 9 m、每行升高 12 m。40 个有效像元均应为 `atan(0.5) = 26.565051177°`，外围与中心缺测邻域应为空。归档高程波段单位标签为空，米制依据 USGS NED 规格。[USGS NED](https://pubs.usgs.gov/publication/fs20093053)
- **R06 适宜性。** `gdal:proximity` 计算至主要道路目标像元中心的米制直线距离。1,200 m 的外围缓冲保留阈值内可能在窗口外的道路。用原始道路栅格反采样结果逐像元核算最近距离，核对截于 1,230 m，1,200 m 以上路项为零。坡度按 `<5°`、`<12°`、`<20°`、其余赋值 `1, 0.6, 0.25, 0`。路距按 `≤300 m`、`≤600 m`、`≤1,200 m`、其余赋相同分数。土地覆盖按代码 1–7 赋 `1, 0.7, 0.8, 0.5, 0.3, 掩膜, 0.2`。GISMap 栅格计算器以 0.45、0.35、0.20 加权，应用水体和输入缺测掩膜，以 0.403、0.657、0.801 为含下限的分级断点。独立复算四个道路距离带的样本和全部有效像元。最终四级分别有 6,406、41,771、8,618、9,370 个像元。道路为主要道路的栅格近似，历史数据和权重适用于教学演示。

## 执行证据

Windows QGIS 3.44.15、Python 3.12.14、GDAL 3.13.3 上，最终两轮各通过 3/3，输入摘要一致。两轮数值检查和四张 PNG 的解码像素完全一致。PNG 容器 SHA-256 各轮单独记录。真实数据集成测试与 CLI 保护测试共 3 项通过，Ruff 和源码卫生检查通过。首轮试跑通过 1/3，暴露了 OGR 字段枚举兼容性和默认 Float32 角度容差不足。后续试跑定位了版式校验错误，失败记录保存在证据目录。

两套环境的最终结果见[整组验收记录](../../../docs/acceptance/0.9.0-b05.md)。原始开发记录保存在本机 `output_demo/090/b05/terrain/`。

本地案例包的 `previews/terrain/` 目录包含分区土地覆盖图 `R02.png`、坡度图 `R03.png`、高程图 `R03-elevation.png` 和适宜性图 `R06.png`。
