# Phase 11.0 联合验收记录（`gismap:analysis`）

- 验收时间：2026-12-13
- 环境：Windows，项目 `.venv`（Python 3.12），真实 QGIS 3.44.15-Solothurn（440 个 Processing 算法）
- 验收方式：通过公开 MCP 工具 `run_qgis_algorithm` 调用 `gismap:analysis`，
  使用合成 GeoJSON（点、研究区多边形）与 GeoTIFF（40×30，EPSG:4326，
  像元值 `10 + col + row`），不修改交付层代码
- 结论：**通过**。plan-only、真实缓冲+裁剪+交付制图、真实分区统计、
  输入保持、stdout 洁净与 `git diff --check` 全部通过

---

## 1. 精确的公开请求

工具：`run_qgis_algorithm`

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做1000米缓冲区并裁剪到研究区多边形内",
    "inputs": [
      "D:/data/phase11_accept/points.geojson",
      "D:/data/phase11_accept/study.geojson"
    ],
    "output_dir": "D:/data/phase11_accept/clip_out",
    "make_map": true
  }
}
```

`output_dir` 必须是已存在、绝对、空的目录。一次真实的本地运行使用
临时目录 `phase11_accept_*/clip_out`，请求参数与上例一致。

只规划请求只需把 `make_map` 去掉并加 `"execute": false`；此时返回完整
`plan`，`results=[]`、`output_paths=[]`、`delivery=null`，输出目录保持为空。

---

## 2. 只规划（plan-only）

| 项目 | 实测值 |
| --- | --- |
| `mode` | `plan` |
| `goal_kind` | `proximity_clip` |
| `crs` / `crs_source` | `EPSG:4526` / `recommended`（CGCS2000 3 度带） |
| 步骤 | `reproject_features` → `reproject_mask` → `buffer` → `clip` |
| `results` / `output_paths` | `[]` / `[]` |
| `delivery` | `null` |
| 输出目录文件 | `[]`（零写入） |
| plan warnings | 2 条，均为“输入将在副本上重投影，原文件不修改” |

---

## 3. 真实执行：缓冲 + 裁剪 + `make_map=true`

### 3.1 结果与数值

| 步骤 | 输出（均在 output_dir 内） | 字节 | 实测 metrics |
| --- | --- | --- | --- |
| reproject_features | `01_features_reproject.gpkg` | 98304 | `EPSG:4326 → EPSG:4526` |
| reproject_mask | `02_mask_reproject.gpkg` | 98304 | `EPSG:4326 → EPSG:4526` |
| buffer | `03_buffer.gpkg` | 98304 | `distance_m=1000.0`、`distance_unit=meters`、`total_area=15450849.71875011 m²`、`feature_count=5` |
| clip（主结果） | `04_clip.gpkg` | 98304 | `feature_count=5`、`input_type=vector`、`geometries_repaired=false`、`mask_crs_aligned=false` |

4 个输出路径全部唯一、位于 `output_dir` 内、非空；`primary_result.path`
与 `plan.primary_output` 均指向 `04_clip.gpkg`。

### 3.2 交付质量检查与 review 标志

| 项目 | 实测值 |
| --- | --- |
| `delivery.quality.verdict` | `review_required` |
| 顶层 `review_required` | `true` |
| 质量检查计数 | 32 项：29 `pass`、3 `warning`、0 `error` |
| 数据集检查 | 4 个结果的 `dataset_readable`、`vector_crs`、`vector_feature_count`、`vector_geometry`、`vector_relevant_nulls`、`metrics_consistency` 全部 `pass` |
| 跨结果检查 | `plan_step_coverage`、`output_paths_unique`、`crs_target_consistency`、`input_output_overlap`、`primary_result_readable` 全部 `pass` |
| 触发 review 的检查 | 仅 `map_review`（`status=warning`、`requires_review=true`） |
| 两条 `plan_warning_*` | `warning`、`requires_review=false` |
| `delivery.report_path` | `<output_dir>/analysis_report.md`（11093 字节，UTF-8 中文报告） |
| 审计文件 | `<output_dir>/analysis_audit.json` 存在 |

说明：`map_review` 是交付层要求人工查看成图的提示，不是分析失败；
触发它的直接原因是该范围位于中国境内，审计中记录了
`compliance_notice.code=CHINA_MAP_COMPLIANCE`、`map_review_required=true`
（正式发表需使用标准底图并记录审图号）。数据集本身的所有质量检查均通过。

### 3.3 地图产物与交付链接

| 项目 | 实测值 |
| --- | --- |
| `delivery.map.requested` | `true` |
| `delivery.map.ok` | `true` |
| `layout_ok` / `raster_checks_ok` | `true` / `true` |
| `map.review_required` | `true`（人工视觉复核 + 中国地图合规提示） |
| `map.problems` | `[]` |
| PNG 诊断 | 2480×3507 px（期望 2480×3508）、`blank=false`、非白像素 8.879%、深色像素 4.126% |
| 工程 | `map/analysis_map.qgz` |
| 模板 | `map/analysis_map.qpt` |
| PNG | `map/analysis_map.png`，256355 字节 |
| PDF | `map/analysis_map.pdf`，25387 字节 |
| `map_deliverables` | 1 条，`layout_name=standard_a4_portrait`，`export_paths` 含 PNG + PDF |

`output_dir` 内文件清单：

```text
01_features_reproject.gpkg
02_mask_reproject.gpkg
03_buffer.gpkg
04_clip.gpkg
analysis_report.md
analysis_audit.json
map/analysis_map.qgz
map/analysis_map.qpt
map/analysis_map.png
map/analysis_map.pdf
```

---

## 4. 真实分区统计

请求：`"统计每个多边形内的栅格均值和最大值"`，输入为 GeoTIFF + 研究区多边形。

| 项目 | 实测值 |
| --- | --- |
| `goal_kind` | `zonal_statistics` |
| `crs` | `EPSG:4526`（两个输入均先在副本上重投影） |
| 步骤 | `reproject_layer` → `reproject_layer` → `zonal_statistics` |
| `metrics.statistics` | `["mean", "max"]` |
| `metrics.statistics_columns` | `["z_mean", "z_max"]` |
| `metrics.band` / `feature_count` | `1` / `1` |
| 输出字段 | `fid`, `name`, `z_mean`, `z_max` |
| 实测 `z_mean` | `43.95479009687836` |
| 实测 `z_max` | `73.0` |
| 质量结论 | `pass_with_warnings` |
| `review_required` | `false` |
| 报告 | `analysis_report.md`，8382 字节 |

数值与合成栅格理论值一致：像元值为 `10 + col + row`，研究区覆盖
30×30 个像元，理论均值 44（投影重采样边界像元造成 43.95479 的微小偏差），
理论最大值 73，实测均为真实计算值，没有补值。

---

## 5. 原始输入保持

三个输入在整轮验收前后 SHA-256 完全一致：

```text
points.geojson  d270de3909dcf86f64386ed39236ac519f3813bc9e47210af7e84b31b39b9eec
study.geojson   8cc97ecf3fba2dec19de8fa6212cf5a630a935aecd02c4ae06f618196350ffb9
values.tif      8539bb86838fd2b5f773713c114ed42e2e1b9524686046a0a2ad8454af9bc403
```

worker 的 `stray_stdout()` 为 `[]`，未污染 stdio JSON-RPC 通道。

---

## 6. 测试与 diff 检查

复用的 Phase 11 目标测试（未跑全量套件）：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_phase11_engine.py tests/test_phase11_engine_integration.py tests/test_phase11_delivery.py tests/test_phase11_delivery_qgis.py tests/test_phase11_delivery_integration.py -q -p no:cacheprovider
```

实测：**70 passed in 14.01s**，其中：

- `tests/test_phase11_engine.py`：24 passed（纯规划器）
- `tests/test_phase11_engine_integration.py`：6 passed（真实 QGIS 公共路径）
- 其余交付层 Phase 11 测试：40 passed

`git diff --check`：**退出码 0**（仅 Git 提示部分既有文件下次触碰会做 CRLF
换行归一化，不是空白错误）。

---

## 7. 限制与说明

1. `map_review` 会让人工复核标志为 `true`；本次原因是研究区位于中国境内，
   合规提示要求正式发表使用标准底图并记录审图号（`CHINA_MAP_COMPLIANCE`）。
   成图数据集与版式检查均已通过，PNG 非空白。
2. 分区统计使用栅格原始物理单位，不做未声明的换算。
3. 目标 CRS 必须为米制投影坐标系；地理坐标系会显式拒绝。
4. 有界目标集、歧义输入需显式 0 起始角色下标、交付报告/地图质量归
   `analysis_delivery` 负责。
