# Phase 11.0 智能空间分析工作流（`gismap:analysis`）

> 状态：已实现并通过真实 QGIS 集成测试（本机 QGIS 3.44.15 LTR、440 个 Processing 算法）。
> 不新增 MCP 工具：现有工具总数仍为 **17**。`gismap:analysis` 通过
> `search_qgis_algorithms` 发现、经 `run_qgis_algorithm` 调用，与
> `gismap:workflow` / `gismap:batch` 并列。

---

## 1. 它解决什么问题

过去让 LLM 做一次“把点缓冲 1 公里再裁剪到研究区”的空间分析，需要十几轮
MCP 往返：`inspect_layer` → 判断几何类型 → 判断 CRS → 可能 `reproject_layer`
→ 可能 `fix_geometries` → `buffer_layer` → `clip_layer` → 再逐项检查结果。
任何一步漏了单位、CRS 或输出路径保护，都会得到错误但“成功”的结果。

`gismap:analysis` 把这条链路压缩为 **一次调用**：

1. 只读检查每个输入的实际类型、几何类别、CRS、字段、范围与无效几何数；
2. 把中文/英文意图或结构化目标转成一个**有界计划**（最多 10 步）；
3. 选择安全的**投影坐标系**并说明理由，必要时先在各输入的副本上重投影；
4. 对无效几何在副本上做有界修复，修复前后都有数量检查；
5. 顺序执行真实的 QGIS Processing 算法，每个输出必须是 `output_dir` 内
   唯一、非空、绝对路径的文件；
6. 校验所有输入文件在分析前后完全未变；
7. 调用交付层 `analysis_delivery.deliver_analysis(...)`，返回质量、摘要、
   中文报告、审计 JSON 与可选地图。

`gismap:analysis` 只负责“规划 + 执行 + 交付调用”。报告、审计、制图由
`analysis_delivery.py` 负责；本引擎不修改该模块。

---

## 2. 公共调用契约

工具：`run_qgis_algorithm`

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": [
      "D:/data/points.geojson",
      "D:/data/study_area.geojson"
    ],
    "output_dir": "D:/data/analysis_run_001",
    "execute": true,
    "make_map": false
  }
}
```

### 2.1 参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `request` | string | 二选一 | 中文或英文分析意图 |
| `goal` | object / string | 二选一 | 结构化目标，见 4.2 |
| `inputs` | list[string] | 是 | 1–8 个**绝对本地路径**；不接受 URI、`memory:`、相对路径 |
| `output_dir` | string | 是 | **已存在、为空、绝对**的目录；所有落盘产物只能写在这里 |
| `execute` | bool | 否 | 默认 `true`；`false` 为只规划，不写任何输出 |
| `plan_only` | bool | 否 | `execute=false` 的别名；二者同时给出且矛盾会拒绝 |
| `crs` | string | 否 | 显式目标 CRS，如 `"EPSG:4526"`；必须是投影、以米为单位 |
| `make_map` | bool | 否 | 仅执行模式有效；把主结果交给交付层制图 |
| `options` | object | 否 | 显式设置，见 4.3；与意图文本冲突时显式设置优先并记录 warning |
| `max_steps` | int | 否 | 1–10，默认 10；计划超出预算直接拒绝 |

顶层不允许 `output_path`：该动作唯一合法的落盘入口是 `output_dir`。
未知顶层参数、未知 `options` 键都会返回 `UNKNOWN_PARAMETER` / `UNKNOWN_OPTION`。

### 2.2 返回结构（执行模式）

```json
{
  "ok": true,
  "algorithm_id": "gismap:analysis",
  "mode": "execute",
  "goal": "对点做1000米缓冲区并裁剪到研究区多边形内",
  "goal_kind": "proximity_clip",
  "crs": "EPSG:4526",
  "step_count": 4,
  "plan": {
    "goal": "……",
    "goal_kind": "proximity_clip",
    "inputs": ["D:/data/points.geojson", "D:/data/study_area.geojson"],
    "crs": "EPSG:4526",
    "crs_reason": "Inputs use different or geographic CRS; EPSG:4526 …",
    "steps": [
      {"id": "reproject_features", "action": "reproject_layer", "params": {"...": "..."}},
      {"id": "reproject_mask", "action": "reproject_layer", "params": {"...": "..."}},
      {"id": "buffer", "action": "buffer_layer", "params": {"...": "..."}},
      {"id": "clip", "action": "clip_layer", "params": {"...": "..."}}
    ],
    "warnings": ["Input 'study' (EPSG:4326) will be reprojected to EPSG:4526 on a copy; ..."],
    "primary_output": "D:/data/analysis_run_001/04_clip.gpkg"
  },
  "results": [
    {"id": "reproject_features", "action": "reproject_layer", "path": "D:/.../01_features_reproject.gpkg", "metrics": {"source_crs": "EPSG:4326", "target_crs": "EPSG:4526"}},
    {"id": "reproject_mask", "action": "reproject_layer", "path": "D:/.../02_mask_reproject.gpkg", "metrics": {"source_crs": "EPSG:4326", "target_crs": "EPSG:4526"}},
    {"id": "buffer", "action": "buffer_layer", "path": "D:/.../03_buffer.gpkg", "metrics": {"distance_m": 1000.0, "distance_unit": "meters", "feature_count": 5}},
    {"id": "clip", "action": "clip_layer", "path": "D:/.../04_clip.gpkg", "metrics": {"feature_count": 5}}
  ],
  "primary_result": {"id": "clip", "action": "clip_layer", "path": "D:/.../04_clip.gpkg", "metrics": {"feature_count": 5}},
  "output_paths": ["D:/.../01_features_reproject.gpkg", "D:/.../02_mask_reproject.gpkg", "D:/.../03_buffer.gpkg", "D:/.../04_clip.gpkg"],
  "delivery": {
    "quality": {"verdict": "pass", "review_required": false, "checks": []},
    "summary": {"title": "……", "key_findings": []},
    "report_path": "D:/data/analysis_run_001/analysis_report.md",
    "map": null,
    "review_required": false
  },
  "quality": {"verdict": "pass", "review_required": false},
  "summary": {"title": "……"},
  "report_path": "D:/data/analysis_run_001/analysis_report.md",
  "map": null,
  "review_required": false
}
```

`results` 是有序列表，每项至少包含 `id`、`action`、`path`（绝对路径、无 URI）
和可选的 `metrics`；最后一项是主结果。`metrics` 只回填算法真实返回的字段
（要素数、修复数、统计列等），不会凭空补值。

`plan.input_summary` 记录每个输入的实际检查结果：图层类型、几何类别、CRS、
要素数、波段数、前 50 个字段名、范围与无效几何数；`plan.input_role_indexes`
记录角色推断结果，`plan.crs_reason` 记录投影选择理由。

### 2.3 只规划模式

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "buffer points by 1 km and clip to the study polygon",
    "inputs": ["D:/data/points.geojson", "D:/data/study_area.geojson"],
    "output_dir": "D:/data/plan_out",
    "execute": false
  }
}
```

返回 `mode="plan"`、完整的 `plan`，但 `results=[]`、`output_paths=[]`、
`delivery=null`，并且**不会在 `output_dir` 创建任何文件**。即使只规划，
`output_dir` 也必须已存在且为空，方便把计划直接交给执行阶段。

---

## 3. 可运行示例

以下示例在本机项目虚拟环境中运行。MCP 主进程不加载 PyQGIS，真实分析在
QGIS worker 内完成。

### 3.1 生成最小示例数据并规划

把下面内容保存为 `phase11_demo_plan.py` 后运行：

```python
import asyncio
import json
from pathlib import Path

from gismap_mcp.server import create_server

base = Path(r"D:/data/phase11_demo")
base.mkdir(parents=True, exist_ok=True)
out = base / "plan_out"
out.mkdir(exist_ok=True)

points = base / "points.geojson"
polygon = base / "study.geojson"
points.write_text(json.dumps({
    "type": "FeatureCollection",
    "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
    "features": [
        {"type": "Feature", "properties": {"name": f"p{i}"},
         "geometry": {"type": "Point", "coordinates": [112.95 + 0.02 * i, 28.10]}}
        for i in range(5)
    ],
}, ensure_ascii=False), encoding="utf8")
polygon.write_text(json.dumps({
    "type": "FeatureCollection",
    "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
    "features": [{
        "type": "Feature", "properties": {"name": "study"},
        "geometry": {"type": "Polygon", "coordinates": [[
            [112.85, 28.0], [113.15, 28.0], [113.15, 28.3], [112.85, 28.3], [112.85, 28.0]
        ]]},
    }],
}, ensure_ascii=False), encoding="utf8")

server = create_server()

async def main():
    _content, result = await server.call_tool("run_qgis_algorithm", {
        "algorithm_id": "gismap:analysis",
        "parameters": {
            "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
            "inputs": [str(points), str(polygon)],
            "output_dir": str(out),
            "execute": False,
        },
    })
    print(result["mode"], result["plan"]["goal_kind"], result["plan"]["crs"])
    print([step["action"] for step in result["plan"]["steps"]])
    print("files created:", list(out.iterdir()))

asyncio.run(main())
server._gismap_manager.close()
```

预期输出：

```text
plan proximity_clip EPSG:4526
['reproject_layer', 'reproject_layer', 'buffer_layer', 'clip_layer']
files created: []
```

### 3.2 真实执行 + 中文报告

```python
import asyncio
from pathlib import Path
from gismap_mcp.server import create_server

base = Path(r"D:/data/phase11_demo")   # 复用 3.1 生成的两个文件
out = base / "run_001"
out.mkdir(exist_ok=True)

server = create_server()

async def main():
    _content, result = await server.call_tool("run_qgis_algorithm", {
        "algorithm_id": "gismap:analysis",
        "parameters": {
            "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
            "inputs": [str(base / "points.geojson"), str(base / "study.geojson")],
            "output_dir": str(out),
            "make_map": True,
        },
    })
    assert result["ok"], result
    print(result["primary_result"]["path"])
    print(result["delivery"]["report_path"])
    print(result["delivery"]["quality"]["verdict"], result["review_required"])
    print(result["delivery"]["map"])

asyncio.run(main())
server._gismap_manager.close()
```

`output_dir` 中会得到分析结果、`analysis_report.md`、`analysis_audit.json`；
`make_map=true` 时还会有 `map/analysis_map.qgz/.qpt/.png/.pdf`。报告与地图
由交付层生成；若交付层失败，顶层 `ok=false` 且 `results` 仍保留已成功产出，
错误码为 `DELIVERY_UNAVAILABLE` / `DELIVERY_FAILED` / `DELIVERY_CONTRACT_INVALID`。

### 3.3 通过 MCP 客户端直接调用

任何 MCP 客户端把上面的 `parameters` 发给 `run_qgis_algorithm` 即可。先用
`search_qgis_algorithms` 确认能力：

```json
{"keyword": "analysis", "provider": "gismap", "include_parameters": true}
```

返回中会包含 `gismap:analysis` 的完整参数表；`provider="gismap"` 同时还能
看到 `gismap:workflow` 与 `gismap:batch`。

---

## 4. 规划规则

### 4.1 中文/英文意图

| 意图关键词（任选其一） | 识别的 `goal_kind` |
| --- | --- |
| 缓冲、缓冲区、buffer、proximity、邻近 + 裁剪、clip | `proximity_clip`：先缓冲再裁剪 |
| 缓冲 + 相交、叠加、intersection、union | `proximity_overlay`：先缓冲再叠加 |
| 裁剪、裁切、clip | `clip` |
| 叠加、相交、合并、union、差集、intersection、difference | `overlay` |
| 空间连接、属性连接、spatial join | `spatial_join` |
| 分区统计、区域统计、zonal、统计、均值、mean | `zonal_statistics` |
| 重投影、reproject | `reproject` |
| 仅“缓冲”、buffer | `buffer` |

距离必须带单位（`米`/`m`/`公里`/`千米`/`km`），例如
`1000米`、`1 km`、`1.5公里`。裸数字（如 `buffer 500`）会以
`AMBIGUOUS_UNIT` 拒绝，避免把米误当度；`500度` 会以 `UNSUPPORTED_UNIT`
拒绝。多个不同距离会以 `AMBIGUOUS_DISTANCE` 拒绝。

统计名称支持 `count/sum/mean/median/stdev/min/max/range/minority/majority`
及其中文别名（计数、总和、均值、平均值、中位数、标准差、最小、最大等）。
未显式给出时默认 `["mean"]`，并写入 `plan.assumptions`。

### 4.2 结构化目标

`goal` 可以是字符串，也可以是对象。对象中的 `kind`（或 `action`）是目标类型，
`params` 与对象顶层其余键都是显式设置：

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "goal": {
      "kind": "proximity_clip",
      "params": {
        "distance_km": 1.5,
        "segments": 8,
        "dissolve": true,
        "feature_index": 0,
        "mask_index": 1
      }
    },
    "inputs": ["D:/data/points.geojson", "D:/data/study_area.geojson"],
    "output_dir": "D:/data/run_structured"
  }
}
```

分区统计的结构化目标：

```json
{
  "goal": {
    "kind": "zonal_statistics",
    "params": {
      "statistics": ["mean", "max"],
      "band": 1,
      "column_prefix": "z_",
      "raster_index": 0,
      "polygon_index": 1
    }
  },
  "inputs": ["D:/data/dem.tif", "D:/data/zones.gpkg"],
  "output_dir": "D:/data/run_zonal"
}
```

`feature_index` / `mask_index` / `raster_index` / `polygon_index` /
`overlay_index` / `target_index` / `join_index` 都是 **0 起始**的输入下标。

### 4.3 显式设置（`options` 或结构化目标）

| 键 | 作用 | 适用目标 |
| --- | --- | --- |
| `distance_m` / `distance_km` | 缓冲距离，单位明确 | buffer / proximity_* |
| `segments` | 缓冲圆弧分段数，1–100，默认 5 | buffer / proximity_* |
| `dissolve` | 缓冲后是否融合，默认 false | buffer / proximity_* |
| `end_cap_style` / `join_style` | 端点/拐角样式 | buffer / proximity_* |
| `statistics` | 分区统计项 | zonal_statistics |
| `band` | 栅格波段，默认 1，超出波段数拒绝 | zonal_statistics |
| `column_prefix` | 统计列前缀，默认 `z_` | zonal_statistics |
| `operation` | `intersection` / `union` / `difference` / `dissolve` | overlay / proximity_overlay |
| `dissolve_fields` | dissolve 时的字段 | overlay |
| `predicate` / `join_type` / `prefix` / `fields_to_copy` / `discard_nonmatching` | 空间连接参数 | spatial_join |
| `fix_geometries` / `auto_fix_geometries` | 是否在副本上修复无效几何，默认 true | 所有矢量目标 |
| `zone_width` / `easting_convention` | 中国区域推荐 CGCS2000 时的分带参数 | 所有目标 |
| `resampling` | 栅格重投影采样方式 | reproject / zonal 的栅格对齐 |
| `crs` | 目标投影 CRS | 所有目标 |

显式设置与文本冲突时，显式设置优先，并在 `plan.warnings` 中记录；两个不同
来源给出互相矛盾的显式值会以 `CONFLICTING_SETTINGS` 拒绝。与目标无关的
选项（例如给分区统计传 `operation`）会以 `OPTION_NOT_APPLICABLE` 拒绝，
不会静默忽略。

### 4.4 输入角色推断

- **zonal_statistics**：必须恰好有一个栅格和一个多边形矢量；多个候选必须用
  `raster_index` / `polygon_index` 选择。
- **clip / proximity_clip**：要素层优先推断为点/线，掩膜推断为多边形；
  两个多边形、多个点线或多个多边形都会要求 `feature_index` / `mask_index`。
- **overlay**：`intersection` / `union` / `difference` 必须恰好两个矢量；
  `intersection` / `union` 可按输入顺序推断，`difference` 顺序敏感，必须显式
  给出 `feature_index` / `overlay_index`；`dissolve` 是单输入目标，只接受一个
  矢量。`proximity_overlay` 不支持 `dissolve`（缓冲结果应改用 overlay 融合）。
- **spatial_join**：默认“点/线连接多边形”；同类图层或顺序不明时要求
  `target_index` / `join_index`。
- **buffer / reproject**：只接受一个对应类型的输入。
- 任何未被角色使用的输入都会以 `UNUSED_INPUTS` 拒绝，避免“看起来用了但实际
  被忽略”的数据。

### 4.5 CRS 选择

按以下顺序决定，并写入 `plan.crs_source` / `plan.crs_reason`：

1. **显式 `crs`**：必须是投影坐标系；EPSG:4326/4490 等地理坐标系会以
   `GEOGRAPHIC_TARGET_CRS` 拒绝。执行前 QGIS 还会校验 `mapUnits` 必须是米，
   否则 `NON_METRIC_CRS`。
2. **所有输入共享同一投影 CRS**：直接沿用，不重投影。
3. **不同或地理 CRS**：把各输入范围变换到经纬度求并集，按中国范围优先
   CGCS2000 高斯-克吕格 3 度带，否则 UTM（`recommend_projected_crs`）。
   范围无法确定或落在无法推荐区域时以 `CRS_RECOMMENDATION_FAILED` 拒绝。

目标 CRS 与输入 CRS 不同时，先为相应角色插入 `reproject_layer` 步骤，把
**输入的副本**投影到目标 CRS；原始文件不修改。这样后续缓冲、面积和统计都在
同一米制坐标系中进行，并且最终结果 CRS 与 `plan.crs` 一致。

### 4.6 无效几何修复

规划阶段读取每个矢量输入的 `invalid_geometry_count`：

- 有无效几何且 `fix_geometries` 未关闭：在重投影之后插入
  `fix_geometries` 步骤，输出到 `output_dir` 内的独立文件；`plan.warnings`
  记录修复前数量；执行时检查 `invalid_geometries_after == 0`，否则以
  `GEOMETRY_REPAIR_INCOMPLETE` 停止。
- 显式 `fix_geometries=false`：只记录 warning，不插入修复步骤；后续
  overlay/clip 以严格模式运行，问题会显式暴露（`INVALID_GEOMETRY` 等），
  而不是被静默修复。

### 4.7 有界性

- 输入最多 8 个；计划最多 10 步（可用 `max_steps` 收紧）；
- 缓冲距离上限 1,000,000 米（1000 公里）；
- 支持目标只有 `buffer`、`clip`、`overlay`、`proximity_clip`、
  `proximity_overlay`、`spatial_join`、`zonal_statistics`、`reproject`；
  任意算法编排请使用 `gismap:workflow`。

---

## 5. 安全不变量

1. **路径**：`inputs` 必须全部是绝对本地路径；拒绝 URI、`memory:`、`|`、
   `\x00`、重复路径、不存在文件。`output_dir` 必须存在、是目录、绝对、
   **为空**，且不能包含输入。
2. **只写 `output_dir`**：每个步骤的输出路径在规划时确定，执行时再次校验
   绝对、存在、非空、位于 `output_dir` 内、与输入不重合、与其他输出不重复。
   任何 URI/相对路径/越界路径都会以 `UNSAFE_STEP_OUTPUT` 停止。
3. **输入只读**：执行前后记录所有输入文件（Shapefile 含同名 sidecar）的
   大小与 mtime；任变化返回 `INPUT_MODIFIED`，结果标记不可信但仍保留。
   Phase 11 集成测试用 SHA-256 断言输入字节未变。
4. **单位**：所有距离按米传入执行层；目标 CRS 必须是米制投影坐标系；统计值
   按栅格原始物理单位输出，不做未声明的换算。
5. **无编造值**：`results[*].metrics` 只复制算法真实返回字段；交付层缺数据时
   返回 `null` 并在质量检查中说明，而不是补 0。
6. **交付失败不丢结果**：`deliver_analysis` 失败时返回 `ok=false` 与明确
   错误码，但 `results` / `primary_result` / `output_paths` 保留，方便修复后
   重新交付。
7. **stdout 洁净**：引擎不向 stdout 打印任何内容；集成测试断言
   `stray_stdout() == []`。

> 说明：Processing 在 CRS 对齐/几何修复时会在操作系统临时目录创建短命的
> 中间副本并自行删除；这些不是交付物。本引擎承诺的唯一持久写入位置仍是
> 校验过的 `output_dir`。

---

## 6. 交付契约（`analysis_delivery.deliver_analysis`）

执行成功后，worker 以关键字参数调用：

```python
deliver_analysis(
    output_dir=...,   # 校验过的绝对空目录（此时已有分析结果）
    plan=...,         # goal/inputs/crs/steps/warnings
    results=...,      # 有序 id/action/path/metrics，最后一项为主结果
    make_map=False,   # 用户 make_map
)
```

返回必须包含：

| 键 | 说明 |
| --- | --- |
| `quality` | 质量检查对象（verdict、checks、review_required 等） |
| `summary` | 摘要对象 |
| `report_path` | 中文报告路径，位于 `output_dir` 内 |
| `map` | 制图报告对象或 `null` |
| `review_required` | bool |

引擎会校验这 5 个键、`review_required` 为 bool、`map` 为对象或 null、
整体 JSON-safe（拒绝 NaN/bytes 等），并且 `report_path` 与 `map` 中已知的
`*_path` 产物若存在必须位于 `output_dir` 内。任一不满足返回
`DELIVERY_CONTRACT_INVALID` 或 `DELIVERY_OUTSIDE_OUTPUT_DIR`，分析结果保留。

交付层实际写出的文件：

```text
<output_dir>/
  01_..._reproject.gpkg
  ...
  05_clip.gpkg
  analysis_report.md      # 中文质量报告
  analysis_audit.json     # 机器可读审计（plan/results/quality/provenance）
  map/                    # make_map=true 时
    analysis_map.qgz
    analysis_map.qpt
    analysis_map.png
    analysis_map.pdf
```

---

## 7. 错误码速查

| 错误码 | 触发条件 |
| --- | --- |
| `MISSING_PARAMETER` | 缺 inputs/output_dir/request/goal 或缓冲距离 |
| `INPUT_PATH_NOT_ABSOLUTE` / `INPUT_NOT_FOUND` / `INVALID_INPUT_PATH` | 输入路径不合法 |
| `DUPLICATE_INPUTS` | 同一输入重复出现 |
| `OUTPUT_DIR_NOT_ABSOLUTE` / `OUTPUT_DIR_NOT_FOUND` / `OUTPUT_DIR_NOT_DIRECTORY` / `OUTPUT_DIR_NOT_EMPTY` | 输出目录不合法或不新鲜 |
| `OUTPUT_DIR_OVERLAPS_INPUT` | 输出目录包含输入 |
| `UNKNOWN_PARAMETER` / `UNKNOWN_OPTION` | 未知顶层参数或选项 |
| `AMBIGUOUS_GOAL` | 无法识别目标，或混合了不支持的多种目标 |
| `UNSUPPORTED_GOAL` | 结构化目标 `kind` 不受支持 |
| `AMBIGUOUS_ROLES` / `UNUSED_INPUTS` / `ROLE_MISMATCH` / `REQUIRES_RASTER` / `REQUIRES_POLYGON` / `REQUIRES_TWO_VECTORS` | 输入角色无法安全推断 |
| `AMBIGUOUS_UNIT` / `UNSUPPORTED_UNIT` / `AMBIGUOUS_DISTANCE` | 缓冲距离单位问题 |
| `MISSING_INPUT_CRS` | 输入没有有效 CRS |
| `GEOGRAPHIC_TARGET_CRS` / `INVALID_TARGET_CRS` / `NON_METRIC_CRS` | 目标 CRS 不安全 |
| `CRS_RECOMMENDATION_FAILED` | 无法从范围推荐投影 |
| `INVALID_BAND` | 波段超出栅格波段数 |
| `OPTION_NOT_APPLICABLE` / `CONFLICTING_SETTINGS` | 选项不适用或互相矛盾 |
| `STEP_BUDGET_EXCEEDED` | 计划步骤超过 `max_steps` |
| `INPUT_INSPECTION_FAILED` / `UNSUPPORTED_INPUT_TYPE` | 输入无法检查或不是矢量/栅格 |
| `INPUT_MODIFIED` | 分析期间输入被改动 |
| `STEP_FAILED` / `GEOMETRY_REPAIR_INCOMPLETE` | Processing 步骤失败或修复后仍有无效几何 |
| `UNSAFE_STEP_OUTPUT` / `OUTPUT_OVERLAPS_INPUT` / `DUPLICATE_STEP_OUTPUT` | 步骤输出违反路径安全 |
| `DELIVERY_UNAVAILABLE` / `DELIVERY_FAILED` / `DELIVERY_CONTRACT_INVALID` / `DELIVERY_OUTSIDE_OUTPUT_DIR` | 交付层不可用/失败/违约 |

---

## 8. 测试与实测结果

项目虚拟环境即可运行纯规划测试（无需 PyQGIS）：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_phase11_engine.py -q -p no:cacheprovider
```

真实 QGIS 集成测试（本机 QGIS 3.44.15 LTR，Windows；使用合成 GeoJSON/GeoTIFF，
通过公开的 `run_qgis_algorithm` 工具调用）：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_phase11_engine_integration.py -q -p no:cacheprovider
```

实测（2026-12-13）：

- `tests/test_phase11_engine.py`：**23 passed**；覆盖路径保护、中英文意图、
  角色推断、CRS 决策、显式设置、步数预算、JSON-safe、交付契约与 17 工具回归。
- `tests/test_phase11_engine_integration.py`：**6 passed**；覆盖
  `search_qgis_algorithms` 发现、只规划零写入、真实缓冲+裁剪、真实分区统计
  （校验 `z_mean` / `z_max` 列与结果 CRS）、无效几何副本修复、输入 SHA-256
  不变、`make_map=True` 交付地图、歧义输入拒绝与 `stray_stdout()==[]`。

不重复运行全量套件；如果需要全量回归，可运行项目现有测试集。

---

## 9. 已知限制

1. 只支持 8 种有界目标；更自由的任意算法编排请用 `gismap:workflow` /
   `gismap:run_qgis_algorithm`。
2. 角色推断遵循几何类别与输入顺序；多边形之间的 clip/overlay 通常需要显式
   0 起始下标，避免猜错方向。
3. 目标 CRS 必须是米制投影坐标系；不做“度当米用”的兼容。
4. 分区统计使用栅格原始物理单位，不自动换算（例如 DEM 高程单位、NDVI 无量纲）。
5. `make_map` 的版式、视觉质量与报告由交付层负责；本引擎只负责传递
   `make_map` 并校验返回值。
6. 距离文本解析只接受米/公里（m/km/米/千米/公里）；英里、英尺、度会显式拒绝。
7. 交付层要求 `output_dir` 为空目录开始；若中途失败，已写出的部分产物仍会
   保留在 `output_dir` 中，重跑需换新的空目录（这是有意的失败可审计策略）。
