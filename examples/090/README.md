# GISMap 公开案例集

六个案例共用一套命令。联网准备一次数据，之后从本地输入运行。项目 Python 负责调用 GISMap，空间计算、读写及独立复核使用 QGIS 自带环境。机器上需要 Python 3.12、已安装的 GISMap 和可用的 QGIS。容器复验另需 Docker 和本地 wheel。

| 案例 | 输入和任务 | 来源、授权、哈希与参照 |
|---|---|---|
| R01 | 特拉华州三县的 2020 人口密度和关联缺失处理 | [Census 县界、人口和土地面积](vector/README.md) |
| R02 | Wake County 两个演示分区的土地覆盖面积 | [OSGeo 北卡罗来纳教学数据](terrain/README.md) |
| R03 | 30 米 DEM 高程图、Horn 坡度和已知梯度核对 | [高程及坡度参照](terrain/README.md) |
| R04 | 威尔明顿市公立学校 500 米直线距离覆盖 | [NCES 学校和 Census 市界](vector/README.md) |
| R05 | 意大利韦尔切利附近两期植被指数及差值 | [Sentinel-2B Collection 1](ndvi/README.md) |
| R06 | 坡度、道路距离和土地覆盖的加权适宜性图 | [权重与分级规则](terrain/model.py) · [来源和用途限制](terrain/README.md) |

## 准备与执行

在仓库根目录运行。使用本地案例包时，其中的 `data` 已按组准备好，直接将 `$data` 设为该目录，跳过下载循环。首次从仓库准备时使用全新的目录。

```powershell
$python = ".venv/Scripts/python.exe"
$data = "output_demo/090/public-inputs"
foreach ($group in "vector","terrain","ndvi") {
    & $python "examples/090/$group/run.py" prepare --data-dir "$data/$group/data"
    if ($LASTEXITCODE) { throw "Preparation failed for $group" }
}
& $python examples/090/verify.py $data output_demo/090/local-replay
```

每轮使用新输出目录，数据和输出目录要互相独立。目标目录已存在时换一个新名称。查看 `summary.json` 了解两轮总结果和差异，打开 `run-1/<组名>/report.json` 查看逐项数值及对应的 PNG。第二轮目录为 `run-2`。单组执行见各组说明。可编辑工程与相邻的结果文件应一起复制。

## 在独立容器中断网复验

在联网准备阶段构建镜像并准备 wheel。容器仅挂载只读的案例目录、三个输入目录、指定的本地 wheel 和一个可写的新结果目录。启动后离线安装 wheel，检查网络接口和外部路由，再执行两轮。提交复验记录时保留具体 wheel 及其 SHA-256。镜像从软件源构建，后续依赖版本可能变化。

```powershell
docker build -t gismap-b05:local examples/090/isolated
uv build --wheel --out-dir output_demo/090/public-wheel
$wheel = (Get-ChildItem output_demo/090/public-wheel/*.whl).FullName
& $python examples/090/isolated/run.py $data output_demo/090/container-replay $wheel
```

本地案例包内可把 `$wheel` 改成 `dist` 下随附的开发 wheel 路径。镜像构建成功后无需再联网。容器输出在 `container-replay/b05`。若某轮报错，先看组名对应的日志，再看逐例检查结果。修复后用新目录重新验证两轮。

## 来源与再利用

美国县界、人口、土地面积、市界来自 U.S. Census Bureau，学校点来自 NCES EDGE 2022–23。R04 的历史市界与学校数据年份不同，直线距离覆盖不能用于推断出行时间或入学资格。

R02、R03、R06 使用 Helena Mitasova 和 Markus Neteler 编制的 [OSGeo North Carolina educational dataset](https://grass.osgeo.org/sampledata/north_carolina/)，原始教学栅格及裁切、投影、计算和制图衍生成果采用 [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/)。适宜性权重仅用于示范。

R05 使用两期 Copernicus Sentinel-2B 数据，已截取窗口、校正反射率并计算指数。Contains modified Copernicus Sentinel data 2024. [许可条款](https://ewds.climate.copernicus.eu/licences/ec-sentinel)

详见[本次验收记录](../../docs/acceptance/0.9.0-b05.md)。
