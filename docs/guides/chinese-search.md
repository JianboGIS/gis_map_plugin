# 中文算法检索与离线同义词索引指南

`search_qgis_algorithms` 在保持 17 个 MCP 工具契约与纯离线运行的前提下，为中文及中英混合 GIS 业务查询提供离线同义词索引与可用性分级指引。

## 1. 核心模块与配置资源

| 文件 | 职责 |
| --- | --- |
| `src/gismap_mcp/templates/algorithm_synonyms.json` | 76 个高频中文 GIS 业务意图的外部配置索引（支持 `GISMAP_PRESETS_DIR` 或 `~/.gismap/presets/algorithm_synonyms.json` 同名覆盖；若覆盖文件损坏或格式非法将自动记入 `stderr` 告警并回退内置词表，不中断正常检索） |
| `src/gismap_mcp/qgis_worker/processing_synonyms.py` | 纯 Python 离线检索与评分器（零 PyQGIS 依赖、零网络请求），负责 CJK 探测、意图消歧与 `search_guidance` 构造 |
| `src/gismap_mcp/qgis_worker/processing_registry.py` | 在 `search_qgis_algorithms` 中调度直接匹配、混合精确 ID 优先与中文同义词扩展，并按实装 `QgsApplication.processingRegistry()` 及 `provider` 过滤结果实时判定可用性 |
| `src/gismap_mcp/analysis_tools.py` | 更新 `search_qgis_algorithms` 工具说明，提示中文意图检索与可用性分级语义 |

## 2. 基于实装与过滤的可用性分级及“无结果不捏造”原则

每次检索均对照本机真实的 `QgsApplication.processingRegistry()`、`gismap:*` 合成执行器以及当前 `provider` 过滤条件实时计算状态，绝不将未安装或已被过滤的算法伪装为可用：

1. **`direct`（本机直接可用）**：当前 `provider` 过滤后仍有实装精确算法可执行。例如：
   - 地形：`坡度`（`native:slope`、`gdal:slope`）、`坡向`（`native:aspect`、`gdal:aspect`）、`填洼`（`native:fillsinkswangliu`，与栅格空值填充 `native:fillnodata` 明确区分）。
   - 矢量与分析：`缓冲区`、`多环缓冲区`、`空间连接`、`核密度`、`空间插值`（IDW/TIN）、`最短路径`、`等时圈`、`泰森多边形` 等。
2. **`workflow`（组合工作流）**：本机无单步一键算法，但可通过实装组件多步组合实现，在 `algorithms` 返回真实可用组件算法并在 `search_guidance.workflows` 给出步骤指引。`workflow_steps` 中的每一步均按实装注册表与当前 `provider` 过滤条件实时校验：可用的同功能替代会自动替换（记录 `substituted_from`），仍缺失或被过滤的步骤则将 `algorithm_id` 置为 `null`（`available: false`）并标记 `workflow_complete: false` 与警告提示，绝不推荐不可执行的算法 ID 或暗示可完整运行：
   - `NDVI` / `归一化植被指数`：先核对近红外（NIR）与红光（Red）波段序号，再通过 `native:rastercalc` / `gdal:rastercalculator`（或 MCP 工具 `raster_calculator`）在浮点输出下处理分母为零与 `NoData` 后计算 `(NIR - Red) / (NIR + Red)`。
   - `土地利用转移矩阵` / `转移矩阵`：必须在**投影米制坐标系**下计算面积（禁止按度直接计面积），使用**最近邻（nearest）**重采样对齐两期分类图并排除 `NoData`；固定乘 `100`（`T1 * 100 + T2`）**仅适用于非负整数且后期编码 `< 100`** 的情形，一般情形应先将地类密集重编码为连续非负整数并选用足够大的基数 `B > max(t2)`，再经 `native:rasterlayeruniquevaluesreport`（或 `native:zonalhistogram` / `native:calculatevectoroverlaps`）统计面积。
   - `缓冲并裁剪`：通过 `gismap:analysis` 或 `gismap:workflow` 自动重投影、缓冲并裁剪。
3. **`filtered_out`（本机存在但被 `provider` 过滤）**：业务意图所需算法在本机确实存在，但被调用方传入的 `provider` 参数全部排除（例如检索 `坡度` 且指定 `provider="pdal"`）。此时 `algorithms` 返回空列表，并在 `search_guidance.matched_intents[*].available_in_other_providers` 标明本机实际可用的算法 ID，不会误报 `direct` 或提示“已排序”。
4. **`related_only`（仅名称相近的相关建议）**：本机未注册该意图的精确业务算法，仅通过英文兜底在名称/ID 中找到相近词条（禁止仅凭 `short_description` 出现相近词即当精确结果）。此时 `available_algorithms` 为空，相关算法仅列于 `related_algorithms` 供参考。
5. **`missing_provider`（本机缺失所需算法/Provider）**：核心算法未在本机注册表中出现（无论表项预设为缺失还是内置可选项在当前精简安装中缺席，如无 GRASS/SAGA 时的 `汇流累积`、`克里金`、`冷热点`、`主成分分析`，或无 PDAL 时的 `点云转DEM`）。此时 `algorithms` 严格返回空列表 `[]`（`count=0`），在 `search_guidance.missing_providers` 中说明 `required_providers` 与原因，相近本机替代仅列于 `local_alternatives`。若用户环境后续启用了 GRASS/SAGA 等 Provider，则动态升级为 `direct`。

## 3. 歧义词、混合冲突优先与本机基准分母

- **歧义识别**：当检索词对应多个相近强度的业务意图（如 `插值`、`填充`、`密度`、`裁剪`、`统计`、`热点`），`search_guidance.ambiguous` 为 `true`，并在 `matched_intents` 列出候选意图。
- **混合精确 ID 冲突优先**：当查询同时包含精确算法 ID 与中文（即使语义冲突，如 `gdal:slope 坡向` 或 `native:clip 多环缓冲区`），显式精确 ID（及强英文名称精确命中）永远优先排在第一位。
- **本机基准与分母说明**：在当前参考 Windows QGIS 3.44.15 LTR 环境（已安装 Provider：`['3d', 'gdal', 'native', 'pdal', 'qgis']` 及 3 个 `gismap:*` 合成执行器，共 443 个算法）中，[test_chinese_search_integration.py](../../tests/test_chinese_search_integration.py) 的 Top@3 基准分母为 **63** 条可执行中文/工作流查询（含 58 条 `direct` 与 5 条 `workflow`），另有 6 条 `missing_provider`、2 条 `no_match` 与 6 条 `ambiguous` 验收用例；在未安装 `pdal` 的环境上，`点云转DEM` 会自动由 Top@3 可执行分母切换为 `missing_provider` 断言（保持分母至少 62 条且不掩盖本机应有命中），在已安装 `grass`/`sagang` 的环境上则反向校验对应算法真实返回。
- **零回归兼容**：`algorithm_id` 精确查 schema、空 `keyword`、已有直接命中的纯英文查询（如 `buffer`、`native:buffer`、`slope`、`workflow`、`analysis`）、`provider` 过滤、`limit` 截断与 `include_parameters=True` 保持完全兼容。

## 4. 验证命令

```sh
python -m pytest -q tests/test_chinese_search.py
python -m pytest -q tests/test_chinese_search_integration.py
ruff check src/gismap_mcp/qgis_worker/processing_synonyms.py src/gismap_mcp/qgis_worker/processing_registry.py src/gismap_mcp/analysis_tools.py tests/test_chinese_search.py tests/test_chinese_search_integration.py
```
