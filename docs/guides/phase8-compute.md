# Phase 8 计算模块

原有调用仍可使用 `gismap_mcp.qgis_worker.turbo`。新代码可按职责直接导入下表中的模块。各模块在函数内部加载科学计算和 GIS 依赖，导入时无需初始化 QGIS 或连接数据源。

| 模块 | 职责 |
| --- | --- |
| `turbo_runtime` | 探测可用引擎，维护进程内数据集、文件签名、工程状态和锁，读写 GDAL 与 OGR 数据 |
| `raster_expression` | 将栅格表达式转换为受限语法树，并以 NumPy 逐像元求值 |
| `raster_ops` | 栅格计算、对齐、掩膜裁切、距离栅格、空值填充和矢量栅格化 |
| `surface_ops` | 基于点的核密度估算与分区统计 |
| `terrain_ops` | 坡度、GDAL 山体阴影和 Horn 梯度计算 |
| `vector_ops` | 检查几何、重投影、裁切、缓冲、面内点计数 |

所有路径共享同一份 `STORE` 和 `GDAL_IO_LOCK`。数据集仍在单一 Worker 内传递，跨进程请使用持久化结果。关闭 `GISMAP_TURBO` 或缺少可选依赖时，处理器仍可采用原生算法。

## 表达式与验证

数组表达式的参数只能用作输入。多出的参数可能被 NumPy 解释为目标数组，因此求值器会在函数调用前拒绝参数数量不匹配的表达式。条件表达式可写为 `where("dem@1" > 0, "dem@1", 0)`。不支持的 QGIS 语法仍交由原生算法处理。

在项目虚拟环境中运行以下命令。第一组检查不依赖 PyQGIS。第二组在本机 QGIS 中检查实际输出，详见[栅格差分验证](../raster-parity.md)。

```sh
python -m pytest -q tests/test_compute_modules.py
python -m pytest -q tests/test_turbo_parity.py tests/test_turbo_surface_parity.py tests/test_processing_integration.py
```
