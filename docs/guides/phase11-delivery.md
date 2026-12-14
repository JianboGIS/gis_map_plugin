# Phase 11.0 智能空间分析交付层（Quality/Report/Audit/Map）

Phase 11.0 在**不新增任何 MCP 工具（保持 17 个对外工具）**、**不修改任何输入数据**、**不覆盖既有文件**的前提下，为“计划 → 真实执行 → 交付”工作流补齐最后一环：对实际生成的分析结果做**实测质量检查**，输出**中文 Markdown 研究报告**与**JSON 审计**，并可选择性调用既有排版引擎生成**可编辑出版级地图**（`.qgz` + `.qpt` + PNG + PDF）。

本层只负责“交付”，不负责规划与执行；规划/执行/对外请求由 Phase 11.0 引擎 worker 负责。

---

## 1. 模块与职责

| 文件 | 职责 |
| --- | --- |
| `src/gismap_mcp/qgis_worker/analysis_delivery.py` | 共享入口 `deliver_analysis(...)`：严格校验契约、组装质量结论/摘要、生成中文报告与审计 JSON、调用既有 `create_map_layout`/`export_map` 生成并检查出版级地图。纯标准库导入，QGIS 全部延迟导入。 |
| `src/gismap_mcp/qgis_worker/analysis_qa.py` | 实测 QA：矢量要素数/字段统计/几何有效性/CRS/相关空值；栅格尺寸/波段/有效像元/统计/抽样解码；跨结果 CRS、路径唯一性、输入覆盖与指标一致性检查。 |
| `tests/test_phase11_delivery.py` | 不依赖 QGIS 的契约、单位、统计与风格推断单元测试。 |
| `tests/test_phase11_delivery_integration.py` | 真实无头 QGIS + 合成矢量/栅格数据的端到端交付测试（含空结果、无效几何、全 NoData、缺失结果、CRS/指标不一致与真实 PNG/PDF 导出）。 |
| `tests/test_phase11_delivery_qgis.py` | 集成测试使用的 QGIS 运行时 runner（仅作为脚本执行，不被 pytest 直接导入）。 |

模块不向 `stdout` 写任何内容；所有失败通过返回值或 `DeliveryError` 显式表达，绝不使用 `print()`。

---

## 2. 共享契约

```python
def deliver_analysis(
    *,
    output_dir: str,
    plan: dict,
    results: list[dict],
    make_map: bool = False,
) -> dict
```

### 2.1 输入

`output_dir`
- 必须是**已存在的绝对本地目录**（引擎在调用前创建的新目录）。
- 不允许 URI／`memory:`／带 `|` 的数据源串。
- 只允许写入该目录内部；目标文件已存在时立即抛 `OUTPUT_EXISTS`，绝不覆盖。

`plan`
```json
{
  "goal": "研究目标（非空字符串）",
  "inputs": ["F:/data/input.gpkg"],
  "crs": "EPSG:4526",
  "steps": [
    {"id": "buffer", "action": "buffer_layer", "params": {"distance_m": 500}}
  ],
  "warnings": ["执行阶段的非致命提示"]
}
```
- `inputs` 必须是绝对本地路径；只读，不修改。
- `steps[*].id` 唯一；`action` 非空；`params` 为对象。
- `warnings` 为字符串列表，会作为“提示”写入质量结论与报告。
- 允许携带引擎额外字段（原样进入审计 JSON），报告只使用上述契约字段。

`results`（有序；最后一项是主结果）
```json
[
  {
    "id": "buffer",
    "action": "buffer_layer",
    "path": "F:/out/buffer.gpkg",
    "metrics": {"feature_count": 128, "total_area": 512000.0}
  }
]
```
- `path` 必须是绝对本地路径，不允许 URI；文件缺失不会中断交付，而会记为显式 `dataset_exists` 错误，其他结果继续检查。
- `metrics` 可选；其中 `feature_count`、`valid_cells`、`band_count`、`width`、`height` 会与实测值核对，不一致记 `metrics_consistency` 警告。

### 2.2 返回

固定五个顶层键：

```json
{
  "quality": {
    "schema_version": "11.0",
    "verdict": "pass | pass_with_warnings | review_required | fail",
    "verdict_label": "通过 / 通过（含提示） / 需人工复核 / 未通过",
    "ok": true,
    "review_required": false,
    "counts": {"checks": 12, "passed": 11, "warnings": 1, "errors": 0},
    "checks": [{"id": "vector_geometry", "status": "pass", "message": "…", "requires_review": false, "result_id": "buffer"}],
    "results": [{"id": "buffer", "readable": true, "layer_type": "vector", "fields": [], "geometry": {}}],
    "audit_path": "F:/out/analysis_audit.json",
    "report_path": "F:/out/analysis_report.md"
  },
  "summary": {
    "headline": "共执行 1 个分析步骤…",
    "goal": "研究目标",
    "step_count": 1,
    "result_count": 1,
    "primary_result": {"id": "buffer", "action": "buffer_layer", "path": "F:/out/buffer.gpkg", "layer_type": "vector"},
    "key_findings": ["…实测描述…"],
    "limitations": ["…"],
    "review_items": ["…"],
    "quality_verdict": "pass_with_warnings",
    "report_path": "F:/out/analysis_report.md",
    "audit_path": "F:/out/analysis_audit.json"
  },
  "report_path": "F:/out/analysis_report.md",
  "map": null,
  "review_required": false
}
```

- `quality.verdict`：有任何 `error` → `fail`；有 `requires_review` → `review_required`；仅有提示 → `pass_with_warnings`；全部通过 → `pass`。
- `quality.ok` 仅表示“无错误”，需要复核的问题请看 `review_required`。
- 契约本身不合法（非绝对路径、缺字段、重复 id、输出已存在）抛 `DeliveryError`（含 `code`/`details`）；**数据层面的 QA 失败不抛异常**，以保证其他成功结果仍被报告。

---

## 3. QA 规则（全部为实测）

| 对象 | 检查 | 结果 |
| --- | --- | --- |
| 文件 | 存在、可被 QGIS 打开、非空 | 缺失/无法打开 → `dataset_exists` / `dataset_readable` 错误 |
| 矢量 | 实际要素数 | 0 要素 → `vector_feature_count` 错误 |
| 矢量 | 空值几何、空几何、`isGeosValid()` 无效几何 | 任一 > 0 → `vector_geometry` 错误并需复核 |
| 矢量 | CRS 是否有效 | 缺失/无效 → `vector_crs` 错误 |
| 矢量 | 字段空值 | 相关字段（步骤参数中出现）或空值比例 ≥ 50% → `vector_relevant_nulls` 警告并需复核；全空字段 → `vector_all_null_fields` 提示 |
| 矢量 | 数值字段 | 非空数、空值数、最小、最大、均值、中位数（双堆流式精确中位数）、总体标准差、求和；非数值/非有限值计数 |
| 矢量 | 分类/文本字段 | 非空数、空值数、不同取值数（上限 500，超出标记 `distinct_truncated`）、前 5 个取值与计数 |
| 矢量 | 面积/长度 | 面图层累计 `geometry.area()`、线图层累计 `geometry.length()`；单位来自 CRS 地图单位，地理坐标系明确标注为“平方度/度”，不换算为米 |
| 栅格 | 尺寸/波段/CRS/像元大小 | 无效 → 对应错误 |
| 栅格 | 第 1 波段有效像元数（`QgsRasterBandStats.elementCount`） | 0 → `raster_valid_cells` 错误；无法读取 → 警告需复核 |
| 栅格 | 每波段最小/最大/均值/标准差/NoData | 无统计时保留 `null` 并给出提示，绝不编造 |
| 栅格 | GDAL 抽样解码 4×4 像元 | 失败 → `raster_read_probe` 错误 |
| 跨结果 | 计划步骤 ↔ 结果 id/action | 缺失/多余/动作不一致 → 警告并需复核 |
| 跨结果 | 输出路径唯一、结果未写回输入 | 违反 → `output_paths_unique` / `input_output_overlap` 错误 |
| 跨结果 | 所有结果 CRS 与 `plan.crs` 一致 | 不一致或无法核对 → `crs_target_consistency` 错误/警告 |
| 指标 | `metrics.feature_count` 等与实测值 | 不一致 → `metrics_consistency` 警告并需复核 |
| 主结果 | 最后一项结果可读取 | 不可读 → `primary_result_readable` 错误 |

单位政策：字段单位只来自（1）调用方 `metrics.units`/`metrics.unit` 声明，或（2）字段名中无歧义的后缀（`_ha`/`_km2`/`_m2`/`_m`/`_km`/`_mm`/`_degc` 等）与精确名称（`pop`/`population`/`count`）。其他情况统一写“未标注单位/未声明”，不做推定。

---

## 4. 报告、审计与地图

每次交付在 `output_dir` 内固定写入：

```
analysis_report.md      # 中文研究报告（UTF-8）
analysis_audit.json     # 完整 JSON 审计（UTF-8，含 plan/results/quality/provenance/map）
map/                    # 仅 make_map=True
  analysis_map.qgz      # 可编辑 QGIS 工程（相对数据源路径）
  analysis_map.qpt      # 布局模板
  analysis_map.png      # 300 DPI
  analysis_map.pdf      # 矢量文字 PDF（沿用既有导出配置）
```

中文报告章节：研究目标、输入数据（大小/哈希）、方法与执行步骤、逐结果实测质量与字段统计、质量结论与复核事项、解释与局限、制图输出、可复现性（计划/结果指纹与完整审计路径）。

审计 JSON 的 `provenance` 记录：输入/输出文件的绝对路径、大小、完整 SHA-256、mtime，QGIS/GDAL/PROJ/Python 版本，计划与结果指纹。Shapefile 会一并记录 `.shx/.dbf/.prj/.cpg`。所有统计值均来自当次读取。

可选地图：
- 仅支持主结果（`results[-1]`）；使用既有 `create_map_layout`/`export_map` 管线，固定 `standard_a4_portrait`（A4 纵向、300 DPI、矢量文字 PDF）。
- 依据实测字段选择保守风格：有可用数值字段 → Jenks 5 级 `crameri_batlow`；否则 ≤24 个分类 → `okabe_ito` 分类；栅格 → 第 1 波段 `crameri_batlow` 伪彩色。
- 导出后检查 `.qgz`（含 `<Layout>`）、`.qpt`、PNG（文件头 + 像素尺寸 ±3 px）与 PDF（`%PDF` 文件头），并把 `layout_ok` / `raster_checks_ok` / 诊断问题写入 `map` 字典。制图失败不会丢弃报告与 QA，而是以 `map.ok=false` + 错误/问题列表显式返回，并触发 `review_required`。
- 若地图范围与中国区域相交，`map.compliance_notice` 原样保留既有排版引擎的 `CHINA_MAP_COMPLIANCE` 提示（审图号、标准底图、南海诸岛等），并在报告“制图输出”章节列出，供发布前复核。

`map` 字典（`make_map=false` 时为 `null`）包含：
`requested`、`ok`、`project_path`、`qpt_path`、`png_path`、`pdf_path`、`layout_name`、`preset`、`page_mm`、`exports`、`diagnostics`、`layout_ok`、`raster_checks_ok`、`project_metadata`、`review_required`、`problems`、`error`、`checks`。

---

## 5. 可运行示例

### 5.1 MCP 对外请求（Phase 11.0 引擎提供，不新增工具）

保持 17 个工具不变，通过既有 `run_qgis_algorithm` 调起内置算法 `gismap:analysis`；该请求由引擎完成规划/执行，成功后调用本文件的 `deliver_analysis`：

```json
{
  "algorithm_id": "gismap:analysis",
  "parameters": {
    "request": "对点做 1000 米缓冲区并裁剪到研究区多边形内，输出中文研究报告和出版级地图",
    "inputs": ["F:/data/points.gpkg", "F:/data/study_area.gpkg"],
    "output_dir": "F:/work/phase11_run_001",
    "execute": true,
    "make_map": true,
    "max_steps": 12,
    "options": {"crs": "EPSG:4526"}
  }
}
```

`output_dir` 必须是已存在的绝对目录且为空目录（引擎创建）；`execute=false` 仅规划、不写文件；`make_map=true` 仅在执行成功时有效。返回的 `delivery` 字段即本文件的 `quality/summary/report_path/map/review_required` 契约。

### 5.2 在 QGIS worker 内直接调用（引擎集成方式）

```python
from gismap_mcp.qgis_worker.analysis_delivery import deliver_analysis

delivery = deliver_analysis(
    output_dir=r"F:\work\phase11_run_001",
    plan={
        "goal": "长株潭建成区缓冲区与地形约束分析",
        "inputs": [r"F:\data\changsha_builtup.gpkg", r"F:\data\dem_utm.tif"],
        "crs": "EPSG:4526",
        "steps": [
            {"id": "buffer", "action": "buffer_layer",
             "params": {"distance_m": 1500, "dissolve": True}},
            {"id": "zonal", "action": "zonal_statistics",
             "params": {"stats": ["mean", "max"]}},
        ],
        "warnings": ["地理坐标系输入已自动重投影到 CGCS2000 3 度带"],
    },
    results=[
        {"id": "buffer", "action": "buffer_layer",
         "path": r"F:\work\phase11_run_001\buffer.gpkg",
         "metrics": {"feature_count": 1}},
        {"id": "zonal", "action": "zonal_statistics",
         "path": r"F:\work\phase11_run_001\zonal.gpkg",
         "metrics": {"feature_count": 24}},
    ],
    make_map=True,
)
if delivery["review_required"]:
    for item in delivery["summary"]["review_items"]:
        print("[复核]", item)
```

`output_dir` 由引擎预先创建；`results` 只包含真实执行成功、磁盘上存在的输出文件。

### 5.3 从项目虚拟环境复现（真实 QGIS + 合成数据）

```powershell
# 目标测试：真实矢量/栅格、空结果、无效几何、全 NoData、缺失结果与真实地图导出
.\.venv\Scripts\python.exe -m pytest tests/test_phase11_delivery_integration.py -q

# 纯契约/单位/统计单测（不需要 QGIS）
.\.venv\Scripts\python.exe -m pytest tests/test_phase11_delivery.py -q
```

集成测试内部通过 `gismap_mcp.qgis_env.find_qgis()` 定位本机 QGIS，注入 `PYTHONPATH=<repo>/src` 后运行 `tests/test_phase11_delivery_qgis.py`；所有数据均写入 pytest 临时目录，不联网、不修改仓库数据。

### 5.4 单独验证一次交付（QGIS Python）

```python
# 在 QGIS 自带的 Python 中执行（QgsApplication 已由 worker 初始化时可省略前两行）
from qgis.core import QgsApplication
app = QgsApplication([], True); app.initQgis()

from gismap_mcp.qgis_worker.analysis_delivery import deliver_analysis
result = deliver_analysis(
    output_dir=r"F:\work\out_001",
    plan={"goal": "示例分析", "inputs": [r"F:\data\in.geojson"],
          "crs": "EPSG:32649",
          "steps": [{"id": "buffer", "action": "buffer_layer", "params": {"distance_m": 500}}],
          "warnings": []},
    results=[{"id": "buffer", "action": "buffer_layer", "path": r"F:\work\out_001\buffer.geojson"}],
    make_map=False,
)
print(result["quality"]["verdict"], result["report_path"])
```

---

## 6. 边界与已知限制

1. **不新增 MCP 工具**：对外请求由 Phase 11.0 引擎通过既有 17 个工具触发；本层只提供 worker 内部可调用接口。
2. **不做因果推断**：报告只描述实测统计与质量，不使用“导致/引起”等因果措辞；解释与局限章节显式声明。
3. **单位不猜**：字段无后缀、指标无声明时写“未标注单位/未声明”。CRS 为地理坐标系时面积/长度为度或平方度，不做米制换算。
4. **审计哈希为完整 SHA-256**：超大栅格会完整读取一次计算哈希，属于可复现性成本；不截断、不伪造。
5. **地图排版依赖既有引擎**：若既有 `create_map_layout` 判定布局越界，`map.ok` 会如实为 `false` 并列出诊断，不会把失败包装成成功。
6. **主结果约定**：`results` 最后一项为主结果；若引擎需要多个候选图，应多次独立调用（每次使用新的 `output_dir`）。
7. **写入策略**：只写 `output_dir` 内的固定文件名；已存在则报 `OUTPUT_EXISTS`，绝不覆盖输入或既有产物。
