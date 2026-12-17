# B05 矢量案例

R01 绘制特拉华州三个县的 2020 年人口密度。R04 计算特拉华州公立学校在威尔明顿市内的 500 m 直线距离覆盖。GISMap 无头工作进程执行空间处理、制图和 PNG 导出。独立参照使用 QGIS 随附 Python 的 GDAL/OGR，项目 Python 无需安装 PyQGIS 或额外空间包。

## 运行

在仓库根目录使用已装 GISMap 的 `.venv`，让 GISMap 自动发现本机 QGIS，或将 `GISMAP_QGIS_ROOT` 指向其安装目录。Windows 本机使用 QGIS 3.44 系列及其 `osgeo` 绑定。容器环境需提供 QGIS Python 与同一解释器中的 GDAL 绑定。`prepare` 使用标准库下载数据，合计约 5.24 MB。每次运行使用与数据缓存分离的新输出目录。

```powershell
$python = '.venv/Scripts/python.exe'
$base = 'output_demo/090/b05/vector'
& $python examples/090/vector/run.py prepare --data-dir "$base/data"
& $python examples/090/vector/run.py run --data-dir "$base/data" --output-dir "$base/replay-a"
& $python examples/090/vector/run.py run --data-dir "$base/data" --output-dir "$base/replay-b"
$env:GISMAP_B05_VECTOR_DATA = (Resolve-Path "$base/data").Path
& $python -m pytest -q tests/test_b05_vector.py
& $python -m ruff check examples/090/vector tests/test_b05_vector.py
```

`run` 仅访问本地准备数据，使用 `PROJ_NETWORK=OFF`，执行前后校验所有源文件。从同一缓存重复运行时可更换输出目录名。每轮提供 `report.json`、`R01.png`、`R04.png` 以及两个案例各自的可编辑 QGZ、QPT、GeoPackage 和布局、导出诊断。若某例失败，检查 `cases[].error`、操作记录及相应案例下的 `reference-stderr.log`。哈希不同的下载会被拒绝，源站变更需重新核对并更新固定版本。

## 来源与获取条件

五份源文件均通过下列官方 HTTPS 地址下载，无账户、密钥或费用。Census 的公开联邦数据可自由使用与再利用。地理基础数据由美国人口普查局提供，本文分析与解读由案例作者负责。NCES 数据目录明确标为公有领域。下载字节的大小、版本、许可地址和 SHA256 同时记录于 `sources.py`、准备目录的 `sources.json` 和每轮报告。原始数据存放于忽略的输出目录。

| 缓存文件 | 官方来源及固定版本 | SHA256 |
| --- | --- | --- |
| `counties.zip` | [Census 2020 全国县域简化边界 1:20,000,000](https://www2.census.gov/geo/tiger/GENZ2020/shp/cb_2020_us_county_20m.zip) | `9394913edbd6f72791b06b84509e59ea2d275d10b73ae27ef87df3bdb061890c` |
| `population.zip` | [2020 Census P.L. 94-171 特拉华州原始表，2021-08-12](https://www2.census.gov/programs-surveys/decennial/2020/data/01-Redistricting_File--PL_94-171/Delaware/de2020.pl.zip) | `2d7743cc442574dc785c728e9637c5d4648bef518beef41b5f03756eb56ea78a` |
| `area.zip` | [2020 Census 全国县域 Gazetteer 土地面积表](https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2020_Gazetteer/2020_Gaz_counties_national.zip) | `02ef546e4c4f9c032c19616eabb9526caa016f778f41ede3b8c9755dacce20ef` |
| `places.zip` | [2020 TIGER/Line 特拉华州 Places，2021-02-01](https://www2.census.gov/geo/tiger/TIGER2020/PLACE/tl_2020_10_place.zip) | `63c7ad0793a3e1f15322a78285c19b9a4bd4530c9759c0b868b67d0845379b30` |
| `schools.geojson` | [NCES EDGE 公立学校 2022–23，特拉华州筛选查询](https://nces.ed.gov/opengis/rest/services/K12_School_Locations/EDGE_GEOCODE_PUBLICSCH_2223/MapServer/0/query?where=STFIP%3D%2710%27&outFields=NCESSCH%2CNAME%2CSTFIP%2CSCHOOLYEAR&returnGeometry=true&outSR=4326&orderByFields=NCESSCH&f=geojson) | `a211bd91d70efc714d30fa7742c550c12d00bdac43133dd5950de274137cddba` |

[Census 公开数据政策](https://www.census.gov/about/policies/open-gov.html) · [Census 来源署名政策](https://www.census.gov/about/policies/citation.html) · [NCES 官方目录及公有领域声明](https://catalog.data.gov/dataset/public-school-locations-2022-23)

## R01 县域人口密度

使用州 FIPS `10` 筛出县界，P.L. 地理索引筛选县级记录 `SUMLEV=050`，通过 `LOGRECNO` 读取段 01 的总人口 `P0010001`。将人口表和 Gazetteer 的 `ALAND` 字段按五位文本 `GEOID` 关联，保留全部 3 个县。`ALAND` 采用官方陆地面积，平方米除以 1,000,000 转为平方千米。人口除以陆地面积后采用 `<100`、`100 至 <250`、`≥250` 和 `No data` 四种图例状态。县界经过制图概化，面积来自独立的官方表。[Census P.L. 文件结构](https://www2.census.gov/programs-surveys/decennial/2020/technical-documentation/complete-tech-docs/summary-file/2020Census_PL94_171Redistricting_StatesTechDoc_English.pdf) · [制图边界用途和局限](https://www.census.gov/programs-surveys/geography/technical-documentation/naming-convention/cartographic-boundary-file.html)

独立参照从原始 P.L. 地理头的 `POP100` 和 `AREALAND` 核实，固定三个 GEOID、数值及类别。参照在 `reference.py` 中逐县复算，数值容差为 `1e-8 + 1e-6 × |参照|`，县界 CRS、几何部件和内环须相同，投影后几何对称差 ≤0.01 m²，分类须精确一致。真实数据三县均有配对。另对同一公开资料分别移除 Kent 人口、New Castle 面积和 Sussex 整条表记录，验证保留县界，以及缺失值、密度空值和 `No data` 渲染分类。

| GEOID | 人口 | 陆地 km² | 人/km²，四舍五入 |
| --- | ---: | ---: | ---: |
| `10001` | 181,851 | 1,517.891095 | 119.81 |
| `10003` | 570,719 | 1,104.206946 | 516.86 |
| `10005` | 237,378 | 2,424.633517 | 97.90 |

## R04 公立学校 500 m 融合覆盖

研究区为 2020 Census TIGER/Line 市界 `GEOID=1077580`。将 235 个公立学校点与研究区重投影到 WGS 84 / UTM 18N（EPSG:32618，米）。筛选距市界以内或 500 m 可达的点，保留 22 个产生覆盖的学校，其中 1 个点在市界外。沿学校点生成每四分之一圆 64 段的 500 m 缓冲区，融合后与市界裁剪。保留逐校裁剪的结果供重叠量核对。

参照在处理候选成果前用 OGR 从原始源文件独立计算，以正弦、余弦生成 256 顶点的圆近似，逐个与市界求交，再对裁剪碎片求并。固定值见 `coverage_reference.json`。核对源点及贡献点的稳定 ID、米制 CRS、单个融合要素及逐学校多边形、有效几何、点偏移 ≤0.02 m、对称差 ≤25 m² 和市界外溢出 ≤0.01 m²。相同四分圆分段数下，覆盖面积还须满足上述默认数值容差。500 m 圆弧与弦的最大偏差约 0.038 m。参考覆盖面积为 8.60439 km²，占市界面积约 19.34%。逐校裁剪面积合计为 14.75534 km²，融合避免约 6.15095 km² 的重复累计。

地图仅表示平面直线距离。市界分母包含市域内水域。结果没有使用道路、桥梁、学区、招生条件或出行时间资料。点位限于该年度 NCES 的特拉华州公立学校，历史市界与学校数据年份相差两个学年，重合坐标或地址改动会影响点层解释。

## 证据范围

本机在 QGIS 3.44.15 和 Python 3.12.14 上用同一缓存执行两轮，均为 2/2 通过。两轮报告及地图在 `output_demo/090/b05/vector/replay-a/` 和 `replay-b/`，对比结果在同级 `replay-comparison.json`。独立分析数值、地图结构和解码后的预览像素一致。报告记录原始输入、耗时、工具调用次数和结构化响应字节。两轮在进程内禁用 PROJ 联网并使用 127.0.0.1:1 代理，独立容器断网复验与进程组内存采样见[整组记录](../../../docs/acceptance/0.9.0-b05.md)。

在本机 QGIS 3.44.15 上，处理包含未匹配记录的 `native:joinattributestable` 时工作进程退出，退出码 `3221226505`。`probe-01/report.json` 和 `probe-02/report.json` 保留了失败。正式案例使用 `qgis:executesql` 的 `LEFT JOIN` 进行关联，独立核对连接键和空值。
