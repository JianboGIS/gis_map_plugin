# Phase 12 运行时诊断与大栅格有界内存优化

> 状态：已实现并通过本机真实 QGIS 3.44.15 LTR 验证。
> **对外契约不变**：MCP 工具总数仍为 **17**，`server.py` 未改动，`stdout` 协议帧
> （`@@GISMAP-RPC@@`）与 `0.7.0` 版本号保持不变；PyQGIS 仍只运行在独立 Worker
> 子进程中。本文档与该阶段新增的 `tests/test_phase12_runtime*.py`、
> `scripts/phase12_benchmark.py` 一起构成可复现的质量证据。

---

## 1. 本阶段解决的三个真实问题

| 问题 | 现象 | 本阶段处理 |
| --- | --- | --- |
| 环境自检只有版本号，没有“下一步做什么” | `check_qgis_environment` 在缺 PROJ、缺字体、Processing 为 0 时仍只返回一长串字段；QGIS 找不到时只报一句 `QGIS was not found` | 成功/失败两条路径都输出结构化 `diagnostics` + `hints` + `next_steps`，且沿用既有 17 工具 API |
| 大栅格栅格计算峰值内存随输入线性增长 | 两个 10000×10000 Float32 输入的栅格计算峰值 RSS 达 **1212 MiB**，其中完整输入×2 + 完整输出 | 对齐网格走**分块流式**读写，峰值降至 **142 MiB（−88%）**，输出与全数组路径逐字节一致 |
| 分块后仍被 GDAL 自身缓存拖高内存 | 仅分块、不限 GDAL 缓存时，6000×6000 峰值仍约 392 MiB（GDAL 默认缓存按物理内存百分比增长） | 流式期间临时把 GDAL cache 上限压到 ≤64 MiB，结束后恢复原值 |

---

## 2. `check_qgis_environment` 的可操作诊断

### 2.1 成功路径（新增字段均为附加，不删改既有字段）

```json
{
  "ok": true,
  "qgis_version": "3.44.15",
  "processing_algorithm_count": 440,
  "worker": {
    "pid": 41752,
    "isolated_process": true,
    "qt_platform": "offscreen"
  },
  "environment_variables": {
    "QGIS_PREFIX_PATH": "D:/Program Files/QGIS/apps/qgis-ltr",
    "GDAL_DATA": "D:\\Program Files\\QGIS\\apps\\gdal\\share\\gdal",
    "PROJ_DATA": "D:\\Program Files\\QGIS\\share\\proj",
    "PROJ_LIB": "D:\\Program Files\\QGIS\\share\\proj",
    "QT_QPA_PLATFORM": "offscreen",
    "PYTHONPATH": "...",
    "GISMAP_QGIS_ROOT": null,
    "OSGEO4W_ROOT": "D:\\Program Files\\QGIS",
    "GDAL_DRIVER_PATH": "...",
    "QT_PLUGIN_PATH": "..."
  },
  "accelerators": {"numpy_gdal": true, "scipy": true, "vector_turbo": true},
  "health": {"status": "ok", "ready": true, "counts": {"checks": 16, "passed": 16, "warnings": 0, "errors": 0, "info": 0}},
  "diagnostics": [
    {"id": "qgis.version", "status": "pass", "message": "QGIS 3.44.15 is new enough (minimum 3.28)."},
    {"id": "proj.data", "status": "pass", "message": "PROJ database found: ...\\proj.db."},
    {"id": "worker.isolation", "status": "pass", "message": "PyQGIS runs only in the isolated worker process ..."}
  ],
  "hints": [],
  "next_steps": [
    "Call inspect_layer on a representative dataset before running analysis.",
    "Set GISMAP_TURBO=0 to force native QGIS algorithms when validating fast-path parity on large data.",
    "Use scripts/phase12_benchmark.py to re-measure raster memory/time on this machine."
  ]
}
```

稳定检查 id（客户端可按 id 反应，不必解析自然语言）：

| id | 含义 | 失败时典型处理 |
| --- | --- | --- |
| `qgis.version` | QGIS ≥ 3.28 | 安装 QGIS LTR 3.28+，把 `GISMAP_QGIS_ROOT` 指到安装根 |
| `gdal.bindings` | Worker 内可导入 GDAL | 绝不在项目 venv 里 `pip install gdal`，用 `python-qgis-ltr.bat` 启动 Worker |
| `proj.data` | `PROJ_DATA`/`PROJ_LIB` 指向的真实目录存在 `proj.db` | 指向 `<QGIS 根>/share/proj`；`qgis_env.build_env()` 通常已自动设置 |
| `gdal.data` | `GDAL_DATA` 目录存在 | 指向 `<QGIS 根>/apps/gdal/share/gdal`（Windows）或 `<prefix>/share/gdal` |
| `processing.algorithms` | Processing 算法数 > 0 | 确认 Worker 使用 QGIS 自带 Python，且 QGIS Processing 插件完整 |
| `processing.native_provider` | `native` provider 可用 | 重装/修复 QGIS；native 承担重投影、缓冲、裁剪、叠加 |
| `processing.gdal_provider` | `gdal` provider 可用 | 缺失时 GDAL 类算法会退化或失败 |
| `qt.offscreen` | `QT_QPA_PLATFORM=offscreen` | 通过 GISMap 启动器启动；保持 `QgsApplication([], True)` |
| `fonts.cjk` / `fonts.layout` | 中文字体与布局字体可解析 | 安装微软雅黑/黑体或 Noto Sans CJK SC |
| `python.executable` | Worker Python 路径存在 | 重启 MCP Server 并检查 `GISMAP_QGIS_ROOT` 是否被移动 |
| `qgis.prefix` | `QgsApplication.prefixPath()` 存在 | 便携版/迁移安装需重设 `QGIS_PREFIX_PATH` |
| `accelerators.numpy_gdal` | NumPy+GDAL 快路径可用 | 缺失只影响性能，结果仍走 native 算法 |
| `accelerators.scipy` / `accelerators.vector_turbo` | 可选加速器 | `info` 级提示；不安装也不影响正确性 |
| `worker.isolation` | 确认 PyQGIS 只在 Worker 进程 | 架构保证：`server.py` 不导入 qgis/subprocess |

失败与警告检查一定带 `hint`；`health.ready` 仅在存在 `error` 时为 `false`，
`info`（可选加速器缺失）不会把环境判为有问题。

### 2.2 失败路径：QGIS 找不到时也有可执行信息

`find_qgis()` 抛出的 `QGISEnvironmentError` 现在携带 JSON 安全的 `details`，
`HeadlessWorkerBackend` 将其包装为既有错误码 `QGIS_ENVIRONMENT_ERROR`（错误码
不变），因此 MCP 工具错误响应直接包含：

```json
{
  "ok": false,
  "error": {
    "code": "QGIS_ENVIRONMENT_ERROR",
    "message": "QGIS was not found. Install QGIS Desktop/OSGeo4W (3.28+), or set GISMAP_QGIS_ROOT ...",
    "details": {
      "environment_variable": {"name": "GISMAP_QGIS_ROOT", "present": false, "value": null, "path_exists": false},
      "conda_prefix": null,
      "path_lookup": {"enabled": true, "found": []},
      "search": {"explicit_bases": false, "base_count": 12},
      "expected_layouts": ["Windows OSGeo4W/MSI: <root>\\apps\\qgis-ltr ...", "..."],
      "worker_isolation": "PyQGIS runs only in the worker subprocess ...",
      "diagnostics": [
        {"id": "qgis_env.root", "status": "warning", "message": "...", "hint": "..."},
        {"id": "qgis_env.search", "status": "warning", "message": "...", "hint": "..."}
      ],
      "hints": [
        "Set GISMAP_QGIS_ROOT to the folder that contains apps\\qgis-ltr ...",
        "Install QGIS Desktop LTR 3.28+ from https://qgis.org/download/ ...",
        "The worker must run under QGIS' own Python ..."
      ]
    }
  }
}
```

Worker 启动崩溃/超时也同样附带证据型提示：

- `details.stderr`：Worker stderr 尾部（原有）；
- `details.command`：启动命令（Popen/初始化失败时）；
- `details.hints`：按 stderr 特征映射出的排障动作（DLL、`proj.db`、错误解释器、
  `SYSTEMROOT`、权限、初始化异常）；
- `details.worker_isolated: true`：再次声明进程隔离。

---

## 3. 大栅格分析的真实瓶颈与有界内存优化

### 3.1 定位过程（不是猜测）

对 `gismap:numpy_rastercalc` 快路径做真实 QGIS 进程级测量后发现：

1. `fast_raster_calculator()` 通过 `load_mem_raster()` 把**每个输入整幅读入内存**，
   再分配**整幅输出**；两个 10000×10000 Float32 输入 + 输出约 `3 × 400 MiB`，
   实测峰值 RSS **1212 MiB**。
2. `analysis_qa` 的矢量统计本身是逐要素流式的；栅格 QA 使用
   `QgsRasterBandStats`，由 GDAL 分块统计。真正的峰值问题集中在“整幅数组”快路径。
3. 仅把计算循环分块还不够：GDAL 默认 block cache 按物理内存百分比增长，
   6000×6000 时峰值仍有约 392 MiB。必须在流式期间显式下压缓存上限。

### 3.2 实现要点

- `raster_blocks.py`
  - 新增 `iter_block_windows()` 与 `stream_raster_blocks()`；
  - `calculate_blocks()`（历史全数组入口）改为复用同一套分块算术，
    保证“流式 / 全数组”两条路径的表达式、NoData、`-9999` 语义完全一致；
  - 每个窗口默认 524288 像元（Float32 约 2 MiB）。
- `raster_ops.py`
  - `fast_raster_calculator()` 先尝试 `_try_block_stream()`：
    - 仅当所有输入 `shape`、仿射六参数、CRS（`_same_raster_crs`）完全一致，
      且未显式指定 `extent`/`cell_size`/`crs`、输出不是 `mem://` 时启用；
    - 用 GDAL 逐窗口 `ReadAsArray` + `WriteArray`，不构造完整输入/输出数组；
    - 流式期间把 GDAL cache 上限临时压到 `max(64 MiB, 2×block_bytes)`，
      结束后恢复原值；
  - 任何不满足条件或流式异常：删除半成品输出，回退原有全数组 + GDAL warp 路径，
    行为与旧版本一致；
  - 结果新增 `io_mode: "block_stream" | "full_array"`（纯附加字段）。
- 新增开关（只影响性能/内存，不影响结果）：
  - `GISMAP_RASTER_STREAM=0`：强制旧全数组路径；
  - `GISMAP_RASTER_BLOCK_PIXELS=<int>`：调整窗口像元数（默认 524288）。

### 3.3 真实 QGIS 基准（本机实测）

命令（项目 venv，真实 QGIS 3.44.15 LTR，Windows）：

```powershell
.venv\Scripts\python.exe scripts\phase12_benchmark.py --size 6000
.venv\Scripts\python.exe scripts\phase12_benchmark.py --size 10000
```

每个模式都在**全新子进程**中运行，因此峰值工作集不会被数据生成污染；
输出以 Float32 字节 SHA-256 与独立 NumPy 参考结果比对。

| 数据规模 | 模式 | 耗时 | 峰值工作集 | 有效像元 | NoData 像元 | 输出 SHA-256（前 16 位） |
| --- | --- | --- | --- | --- | --- | --- |
| 6000×6000（3600 万像元） | 全数组 | 0.818 s | 495.9 MiB | 35,739,999 | 260,001 | `b10cbb5aaffaaafd` |
| 6000×6000 | 分块流式 | 0.713 s | **149.8 MiB** | 35,739,999 | 260,001 | `b10cbb5aaffaaafd` |
| 10000×10000（1 亿像元） | 全数组 | 2.49 s | 1212 MiB | 99,579,999 | 420,001 | `21c6dbbdb75d7663` |
| 10000×10000 | 分块流式 | 2.43 s | **142 MiB** | 99,579,999 | 420,001 | `21c6dbbdb75d7663` |

结论：

- 10000×10000 峰值内存 **1212 → 142 MiB（−88%，节省 1070 MiB）**；
- 6000×6000 峰值内存 **495.9 → 149.8 MiB（−70%，节省 346 MiB）**；
- 两种规模下输出 SHA-256 与独立 NumPy 参考**完全一致**，NoData 像元数一致；
- 本机测试中流式耗时与全数组持平（0.713 vs 0.818 s；2.43 vs 2.49 s）；
  大 I/O 场景不保证一定更快，但内存上界不再随整幅数据线性增长；
- 峰值工作集含 QGIS/GDAL/NumPy 基线约 53 MiB；测点用
  Windows `K32GetProcessMemoryInfo`（`PeakWorkingSetSize`），Linux 用
  `/proc/self/status VmHWM`，macOS 回退 `resource.ru_maxrss`。

---

## 4. 复现与回归命令

项目虚拟环境（本机 `.venv`）执行：

```powershell
# 纯逻辑 + 失败诊断（不需要 QGIS）
.venv\Scripts\python.exe -m pytest -q tests\test_phase12_runtime_stream.py tests\test_phase12_runtime_diagnostics.py -k "not integration" -p no:cacheprovider

# 环境检测/后端/块算术回归
.venv\Scripts\python.exe -m pytest -q tests\test_qgis_env.py tests\test_backend.py tests\test_server.py tests\test_worker_dispatch.py tests\test_p78_engine.py -p no:cacheprovider

# 真实 QGIS 回归（NoData/NaN/Inf、对齐/非对齐、显式网格、环境诊断）
.venv\Scripts\python.exe -m pytest -q tests\test_phase12_runtime_stream.py tests\test_phase12_runtime_diagnostics.py tests\test_turbo_parity.py -p no:cacheprovider
```

本机执行结果（2026-12-13）：

- `test_phase12_runtime_stream.py` + `test_phase12_runtime_diagnostics.py`
  非 integration：**48 passed**；
- 环境/后端/服务/调度/分块回归：**120 passed, 1 skipped**（跳过项为
  “大小写不敏感文件系统去重”，与本次改动无关）；
- 真实 QGIS 集成：
  - Phase 12 流式一致性 + 环境诊断：**2 passed**；
  - `test_turbo_parity.py` 及 `check_qgis_environment`/Processing 真实回归：
    **6 passed**。

**没有运行完整测试套件**：按任务要求由独立最终门禁统一执行；本阶段只跑
受影响的聚焦用例。

---

## 5. 已知限制与后续建议

1. **流式只覆盖“同网格对齐”的栅格计算**。显式 `extent`/`cell_size`/`crs`
   或输入网格不一致时，仍走全数组 + GDAL warp 路径（保证逐像元语义完全不变）；
   这类场景的大数据内存仍需后续按窗口做 GDAL warp 才能继续下降。
2. **分区统计（zonal statistics）仍是整幅读取**。`fast_zonal_statistics()`
   在栅格化分区后需要 `zones`/`vals` 全量数组；这是下一阶段最值得做的
   分块目标（需同时保持与 native 算法在小分区/重叠分区上的一致性）。
3. **`analysis_qa` 的精确中位数仍是 O(n) 内存**（两个堆保存全部数值）。
   本次未改，因为改成近似会破坏“描述性统计精确值”的既有契约；若未来允许
   `median_mode`，可提供有界近似模式并标注。
4. **GDAL cache 调整是进程级全局量**：仅在流式计算期间下压并在 `finally`
   恢复；同一 Worker 进程内并发 GDAL I/O 会短暂看到更低缓存（只影响速度）。
5. **Windows 控制台编码**：基准脚本控制台输出使用 ASCII 英文，避免
   PowerShell/终端把中文写成 mojibake（ISSUE-039 同类问题）；中文说明保留在
   本文档与 JSON 报告字段中。

---

## 6. 踩坑记录（建议由协调者合并进 `agent.md`，本 Worker 未改动共享文件）

### [P12-01] DSH 沙箱下 mode 0700 目录连创建进程自己都无法枚举
- **现象**：`os.makedirs(path, mode=0o700)` / pytest `tmp_path` 创建目录后，
  同进程 `os.listdir()` 报 `WinError 5`；`tmp_path` 用例全部 error，
  pytest 结束时也无法清理。
- **根因**：当前 Windows 沙箱按 POSIX 权限位强化隔离，0700 目录对受限
  token 不可枚举/删除；pytest 的 `tmp_path` 固定用 `mode=0o700`。
- **处理**：本阶段聚焦测试使用一次性提权（`danger-full-access`）运行；
  正常开发/CI 不受影响。**不要把 0700 目录创建到共享工作区**，
  否则会留下无法删除的顶目录。若要在沙箱内跑 pytest，需提权或改用
  非 0700 的自定义临时目录（本阶段未改共享 `conftest.py`）。

### [P12-02] 只分块不限 GDAL 缓存，内存仍然不降
- **现象**：流式实现完成后 6000×6000 峰值仍约 392 MiB，远高于分块预期。
- **根因**：GDAL block cache 默认按物理内存百分比增长，逐窗口读取会把整幅
  数据逐步塞进缓存。
- **处理**：流式期间 `gdal.GetCacheMax()`→`SetCacheMax(≤64 MiB)`，`finally`
  恢复；6000² 峰值 392→150 MiB。**任何“分块流式”实现都必须同时约束
  底层 I/O 库自己的缓存，否则分块只是形式。**

### [P12-03] 进程峰值内存读取必须显式声明 ctypes 签名
- **现象**：Windows 上 `ctypes.windll.psapi.GetProcessMemoryInfo(...)` 返回 0、
  `PeakWorkingSetSize` 恒为 0，导致基准内存数据不可信。
- **处理**：用 `K32GetProcessMemoryInfo`，为 `argtypes` 声明
  `c_void_p, POINTER(PMC), DWORD`，`GetCurrentProcess.restype = c_void_p`；
  在全新子进程中测量，避免数据生成阶段的峰值掩盖计算峰值。

### [P12-04] 受限临时目录导致 QGIS 子进程无法创建 benchmark 输出
- **现象**：`tempfile.mkdtemp()` 目录中，QGIS 子进程 `mkdir(inputs)` 报
  `PermissionError [WinError 5]`。
- **处理**：`scripts/phase12_benchmark.py` 默认把工作目录放在被忽略的
  `output_demo/` 下；系统临时目录仅作回退。**Windows 基准/集成脚本不要把
  工作目录默认指向系统 TEMP。**

---

## 7. 变更文件

| 文件 | 内容 |
| --- | --- |
| `src/gismap_mcp/qgis_worker/env_checks.py` | 新增：纯 Python 可操作诊断构建器（无 QGIS/GDAL 依赖） |
| `src/gismap_mcp/qgis_worker/runner.py` | `check_environment` 增加 `worker`/`environment_variables`/`accelerators`/`health`/`diagnostics`/`hints`/`next_steps` |
| `src/gismap_mcp/qgis_env.py` | `QGISEnvironmentError.details/code`、找不到 QGIS 的诊断报表、`worker_failure_hints()` |
| `src/gismap_mcp/backends/headless.py` | 将 QGIS 未找到包装为带 details 的 `QGIS_ENVIRONMENT_ERROR`；崩溃/超时附加 hints 与启动命令 |
| `src/gismap_mcp/qgis_worker/raster_blocks.py` | 窗口迭代 + 流式块计算；`calculate_blocks` 复用同一算术 |
| `src/gismap_mcp/qgis_worker/raster_ops.py` | 对齐网格的 `_try_block_stream`、GDAL 缓存约束、结果 `io_mode` |
| `tests/test_phase12_runtime_diagnostics.py` | 新增：成功/失败诊断、worker 隔离、真实 QGIS 成功载荷 |
| `tests/test_phase12_runtime_stream.py` | 新增：分块算术/NoData 奇偶性、窗口上界、真实 QGIS 字节一致 |
| `scripts/phase12_benchmark.py` | 新增：真实 QGIS before/after 时间、峰值内存、SHA-256、NoData 校验 |
| `docs/phase12-runtime.md` | 本文档 |

## 8. Worker 复核补充（2026-12-14）

本机使用项目虚拟环境执行了下面的聚焦回归和真实 QGIS 基准；真实 QGIS 子进程为 Windows QGIS LTR。诊断失败载荷现在只报告本地路径是否存在、环境变量是否设置及 PATH 上找到的启动器名称，不返回 `GISMAP_QGIS_ROOT`、`CONDA_PREFIX`、Python 可执行文件或 PATH 命中项的完整本机路径。

```powershell
.venv\Scripts\python.exe -m pytest tests\test_phase12_runtime_diagnostics.py tests\test_phase12_runtime_stream.py -q
.venv\Scripts\python.exe scripts\phase12_benchmark.py --size 6000
```

聚焦回归 **51 passed**，包括真实 QGIS NoData/NaN/Inf 奇偶校验、GDAL cache 成功与异常后的恢复，以及在首个输出窗口写入后注入读取失败并确认半成品已清理。36,000,000 像元基准中，全数组为 **0.840 秒 / 495.0 MiB**，分块为 **0.649 秒 / 149.9 MiB**，峰值工作集减少 **345.1 MiB（69.7%）**；两者 Float32 输出 SHA-256 完全相同，NoData 均为 **260,001** 像元。实测仅覆盖输入网格严格对齐的逐像元表达式，耗时和内存数值依赖硬件及 GDAL/QGIS 版本；显式目标网格或错位输入仍回退到原有全数组/warp 路径。
