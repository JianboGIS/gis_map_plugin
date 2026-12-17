# R05　意大利韦尔切利附近的植被指数变化

用相同的 10 米网格对照两期地表反射率。左、中两图使用同一 NDVI 色标，右图是 9 月减 6 月。颜色仅用于预览，超出色标端点的像元保留原值。季相、地表水和云影都会影响差值，单次差异无法说明土地利用变化的原因。

## 来源与许可

Contains modified Copernicus Sentinel data 2024. 原始数据来自 Sentinel-2B L2A Collection 1。按 [Copernicus Sentinel 数据许可](https://ewds.climate.copernicus.eu/licences/ec-sentinel) 标注来源及修改。通过 Element 84 Earth Search 的 [2024-06-27](https://earth-search.aws.element84.com/v1/collections/sentinel-2-c1-l2a/items/S2B_T32TMR_20240627T103449_L2A) 和 [2024-09-15](https://earth-search.aws.element84.com/v1/collections/sentinel-2-c1-l2a/items/S2B_T32TMR_20240915T102803_L2A) 两条 STAC 记录读取 B04、B08 和 SCL。无需账户。仅获取窗口，六份数组的 SHA-256 见 [hashes.json](hashes.json)，实际资产 URL 保存在数据目录的 `sources.json`。

## 运行

在仓库根目录使用已安装 GISMap、NumPy、Pillow 的 Python 和独立 QGIS。各目标目录均使用新路径。首次准备需要网络，后续 `run` 使用本地文件。

```powershell
python examples/090/ndvi/run.py prepare --data-dir output_demo/ndvi_data
python examples/090/ndvi/run.py run --data-dir output_demo/ndvi_data --output-dir output_demo/ndvi_result
```

## 核算口径

取 EPSG:32632 网格，左上角为 (456280, 5012960)，宽高各 512 像元。按资产元数据将 B04、B08 的 DN 乘以 0.0001 再减 0.1。20 米 [SCL 分类](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html) 最近邻扩展到对齐的 10 米网格，仅保留 4、5、6。排除任一波段 DN 为零和分母为零的像元。两期独立计算 NDVI，差值只取共同有效区。

GISMap 栅格计算器对反射率计算 (近红外 − 红光) / (近红外 + 红光)。另以原始整数 DN 生成双精度参照，分子为 B08 − B04，分母为 B08 + B04 − 2000。逐像元要求掩膜相同，误差不超过 `1e-5 + 1e-5 × |参照|`。输出包括 GeoTIFF、`R05.png` 和 `report.json`。
