# Phase 10.0 科研多图联合排版（Single-Page Multi-Panel Maps + Statistical Graphics）

Phase 10.0 在**不新增任何 MCP 工具（保持 17 个对外工具）**、**不破坏既有共享契约与默认行为**的前提下，扩展了 PyQGIS Worker 侧的真实无头单页渲染管线，使科研多子图地图（2 / 3 / 4 / 6 联排）与原生 QGIS 统计图（`board` 分析面板与 `bars` / `profile` 分析行）能够在同一幅出版级图版中精确对齐、共享兼容图例、自动防遮挡并满足单栏（89 mm）与双栏（180–190 mm）期刊幅面规范。

---

## 1. 模块改动与职责

| 模块 | 职责 |
| --- | --- |
| `src/gismap_mcp/qgis_worker/series_style.py` | 新增纯 Python 与 PyQGIS 兼容的跨面板语义/单位/色阶一致性检查：`extract_layer_unit()`、`normalize_variable_stem()`、`shared_legend_label()`、`check_slot_compatibility()`、`analyze_panel_compatibility()`。严格拒绝不同单位、不确定单位、无关变量、不同矢量分类字段及不同分级/色带/颜色/标签的误合并，绝不静默统一无关变量。 |
| `src/gismap_mcp/qgis_worker/layout_geometry.py` | 新增 `panel_letter_for_index()`、`short_panel_token()`（保持地图面板与统计图面板字母编号连续一致）与 `multi_panel_grid_for_width()`（单栏窄幅自动竖排堆叠，严格尊重已锁定的 `reference_layout.grid`）。 |
| `src/gismap_mcp/qgis_worker/board.py` | `reserve()` 支持多面板地图与 `board`（`bottom` / `right`）联合幅面预留并在窄幅右侧栏宽度不足时严格报错；`draw()` 支持从 `len(map_rects)` 延续面板字母（如 `(a)(b)` → `(c)(d)`）、按真实地图+图例底边 `anchor_y_mm` 定位防重叠、在单面板归属统计标题中显式标注来源面板（如 `· (a)`），并预留页脚空间。 |
| `src/gismap_mcp/qgis_worker/map_charts.py` | 新增纯 Python 归属判定 `resolve_statistics_attribution()`：校验 `map_statistics.layer` 所属面板，输出明确归属元数据（`scope`、`attributed_panel`、`attributed_layer`、`attributed_extent`、`attributed_crs`），拒绝跨不同范围或不同 CRS 面板的歧义统计；更新 `analysis_row()` 支持多面板连续字母编号与来源面板标注。 |
| `src/gismap_mcp/qgis_worker/layout_furniture.py` | `_add_grid()` 在窄缝多栏地图网格（`columns > 1` 且 `map_gap_mm < 8 mm`）下自动抑制左侧相邻图框右角与右侧图框左角碰撞的重复经度标注（保留刻度线），避免 `111.04°E111.00°E` 类拼接冲突。 |
| `src/gismap_mcp/qgis_worker/render_plan.py` & `adaptive_layout.py` | 在 `configure_preset()` 中为窄幅单栏多图自动堆叠并切换底部共享图例，为多图 + 右侧 `board` 自动将共享图例移至地图下方避免与右侧统计栏争抢水平空间；在 `reference_layout.grid` 已锁定时严格保持网格、间距、边框线宽与字号；在窄子图下保持指北针与比例尺比例协调。 |
| `src/gismap_mcp/qgis_worker/quality_loop.py` | 扩展 `plan()` 支持多图 + `map_statistics` 联合任务自动路由至 `journal_series_{2,3,4,6}`、支持 `column="single"`（默认 89 mm）与 `column="double"`（180–190 mm），支持 1–6 行/列 `reference_layout.grid` 校验，保留全部严格白名单、Phase 8.5 回归保护与 Phase 9.x 锁定优先级。 |
| `src/gismap_mcp/qgis_worker/layout.py` | 接入 `analyze_panel_compatibility()` 严格冲突校验与共享图例清洁标题；在 `build_layout()` 中支持多面板 `board` / `bars` / `bars+profile`（拒绝单图专用的 `donut` / `marginals`），输出 `panel_consistency`、`legend.shared` 与准确归属的 `map_statistics`（含兼容全分类系列的只读 `panel_summaries`）。 |

---

## 2. 共享边界与冲突校验原则

1. **零新增必需键**：完全复用既有 `create_map_layout` 契约——`panel_layers`、`panel_labels`、`panel_extents`、`quality_loop.reference_layout.grid`、`quality_loop.print_width_mm`、`quality_loop.column`、`quality_loop.design`、`quality_loop.paper_style`、图层 `style` 字段及 `map_statistics`（含 `board` / `bars` / `profile`）。
2. **严禁静默统一无关变量**：
   - `series` / `shared_extent` 模式下，只要同槽位存在以下任一冲突即严格拒绝并抛出 `LayoutError(code="INVALID_PARAMETER")`：
     - 渲染器类型不同（如 `pseudocolor` vs `paletted`）；
     - 栅格上下限、断点、色带、颜色或标签不一致；
     - 矢量分级区间、分类值、颜色、标签或无关分类字段（如 `temp_c` vs `pop_cnt`）不一致；
     - 显式物理单位冲突（如 `Temperature (°C)` vs `Precipitation (mm)`）或部分面板缺省单位（如 `Temperature 2020 (°C)` vs `Temperature 2025`）；
     - 去除年份/情景标记后变量主干明显不同（如 `Elevation` vs `Population`）。
   - 非 `series` 对比模式（如主动对比两种色带的 `elsevier_compare_2x1`）保留各图层独立图例并在 `layout.panel_consistency.conflicts` 中如实记录冲突而不静默合并。
3. **统计归属与防误导对比**：
   - `map_statistics.layer` 仅出现在单一面板时，按该面板真实范围与投影 CRS 计算，并在报告及渲染图标题中显式标注来源面板（如 `(c) 分类面积与占比 · (a)`）。
   - 若 `map_statistics.layer` 同时出现在多个具有**不同范围**或**不同 CRS** 的面板中，直接拒绝（防止把局部或单一窗口统计误读为多面板汇总）。
   - 多面板下拒绝单图专用叠加图（`donut`、`marginals`），窄幅单栏（89 mm）下拒绝空间不足的右侧栏 `board.placement="right"`。

---

## 3. 可运行示例（联合验收标准 Job）

以下脚本仅使用本地 `.venv` 与离线无头 QGIS，不联网、不修改原始数据，可直接运行并产出可编辑 `.qgz`、`.qpt`、高分辨率 PNG 与矢量 PDF：

```python
from pathlib import Path
from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import find_qgis

# 1. 准备两期同投影（UTM 49N / 米制）分类栅格样例
out = Path("output_demo/phase10_joint_example")
out.mkdir(parents=True, exist_ok=True)
prj = (
    'PROJCS["WGS_1984_UTM_Zone_49N",GEOGCS["GCS_WGS_1984",'
    'DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
    'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000],'
    'PARAMETER["False_Northing",0],PARAMETER["Central_Meridian",111],'
    'PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0],UNIT["Meter",1]]'
)
for name, rows in [
    ("lc_2020", ["0 0 1 1 1 1 1 1", "0 1 1 1 1 1 2 1", "1 1 1 2 2 1 1 1", "1 1 2 2 1 1 1 0", "1 1 1 1 1 0 0 255"]),
    ("lc_2025", ["0 0 1 1 1 2 2 1", "0 1 1 2 2 2 2 1", "1 1 2 2 2 2 1 1", "1 2 2 2 2 1 1 0", "1 1 1 2 1 0 0 255"]),
]:
    asc = out / f"{name}.asc"
    asc.write_text(
        "ncols 8\nnrows 5\nxllcorner 500000\nyllcorner 3000000\n"
        "cellsize 500\nNODATA_value 255\n" + "\n".join(rows) + "\n",
        encoding="ascii",
    )
    asc.with_suffix(".prj").write_text(prj, encoding="ascii")

land_style = {
    "renderer": "paletted",
    "classes": [
        {"value": 0, "label": "Water", "color": "#2b7bba"},
        {"value": 1, "label": "Forest", "color": "#3d9970"},
        {"value": 2, "label": "Urban", "color": "#d95f02"},
    ],
}

# 2. 双栏（180 mm）多图联合排版 + 共享图例 + 底部统计图版（完全复用既有 Job 契约）
job = {
    "layers": [
        {"path": str(out / "lc_2020.asc"), "name": "Land Cover 2020", "style": land_style},
        {"path": str(out / "lc_2025.asc"), "name": "Land Cover 2025", "style": land_style},
    ],
    "panel_layers": [[0], [1]],
    "panel_labels": ["(a) 2020", "(b) 2025"],
    "title": "Land Cover Change and Urban Expansion (2020–2025)",
    "project_path": str(out / "fig_double_board.qgz"),
    "lang": "en",
    "map_statistics": {
        "layer": 0,
        "values": [2],
        "label": "Urban",
        "charts": ["board"],
        "board": {
            "placement": "bottom",
            "modules": ["bars", "histogram"],
            "lang": "en",
            "plots": {
                "histogram": {
                    "title": "Urban Patch Size Distribution",
                    "xlabel": "Patch area (ha)",
                    "ylabel": "Count",
                    "edges": [0, 25, 50, 75, 100],
                    "counts": [4, 7, 5, 2],
                    "colors": ["#fee8c8", "#fdbb84", "#e34a33", "#b30000"],
                }
            },
        },
    },
    "quality_loop": {
        "mode": "fast",
        "dpi": 300,
        "print_width_mm": 180,
        "paper_style": True,
    },
}

backend = HeadlessWorkerBackend(find_qgis(), timeout=300, startup_timeout=300)
try:
    res = backend.execute("create_map_layout", job)
    print("OK:", res["ok"], "Page(mm):", res["layout"]["page"])
    print("Shared legend:", res["layout"]["legend"]["shared"], res["layout"]["legend"]["layers"])
    print("Panels:", [p["text"] for p in res["layout"]["panel_labels"]],
          "+", [s["panel"] for s in res["layout"]["map_statistics"]["sections"]])
    print("Attribution:", res["layout"]["map_statistics"]["attributed_panel"])
    print("Review85:", res["export"]["layout_review"]["score"],
          "collisions:", res["export"]["layout_review"]["collision_count"],
          "overflow:", res["export"]["layout_review"]["overflow"])
finally:
    backend.close()
```

### 单栏（89 mm）多图 + 底部统计图版调用差异

只需将 `quality_loop` 改为 `{"mode": "fast", "column": "single", "dpi": 300, "paper_style": True}`（保持 `board.placement = "bottom"`），管线将自动：
1. 将双面板由 `1×2` 竖排堆叠为 `2×1`（单面板宽 `~75 mm`，避免被压缩成过窄小方框）；
2. 将共享图例移至地图下方并自动水平分列为紧凑单行（隐藏冗余重复子标题，使用清洁变量名作为图例标题）；
3. 将统计模块延续编号为 `(c)`、`(d)` 置于共享图例之下，整幅宽度严格保持 `89 mm`。

---

## 4. 实测验证结果（真实无头 QGIS 3.44）

### 4.1 典型版面实测与视觉检查

| 场景 | 版面尺寸 (mm) | 面板布局与编号 | 共享图例 | Phase 8.5 评分 / 碰撞 / 越界 | 视觉复核要点 |
| --- | --- | --- | --- | --- | --- |
| 双栏双图 + 底部统计图版（`double_bottom`） | `180.0 × 123.3` | `1×2` 地图 `(a)(b)` + 底部 2 列图版 `(c)(d)` | 右侧共享 `Land Cover`（1 层） | `100.0 / 0 / 0` | 缝隙无经度标注碰撞；`(c)` 显式标注 `· (a)` |
| 双栏双图 + 右侧统计栏（`double_right`） | `182.0 × 90.9` | `1×2` 地图 `(a)(b)` + 右侧栏 `(c)(d)` | 底部单行共享 `Land Cover`（1 层） | `100.0 / 0 / 0` | 共享图例自动下置，与右侧栏零冲突；`(c)(d)` 归属 `· (b)` |
| 单栏双图 + 底部统计图版（`single_89mm`） | `89.0 × 232.6` | 自动竖排 `2×1` 地图 `(a)(b)` + 底部 `(c)(d)` | 底部单行共享 `土地覆被`（1 层） | `100.0 / 0 / 0` | 中文字体清晰；散点回归方程与 `R²=0.99` 可读；无溢页 |
| 双栏四图锁定网格 + 底部条形图行（`quad_bars`） | `182.0 × 170.8` | 锁定 `2×2` 地图 `(a)–(d)` + 底部 `(e)` | 右侧共享 `Land Cover`（1 层） | `100.0 / 0 / 0` | `reference_layout.grid=[2,2]` 与 `title_pt/panel_pt` 锁完整保留 |
| 8 情景分页批处理联调（`test_phase10_batch_public.py`） | 2 页 `182 mm` | `p01: (a)–(d)`、`p02: (e)–(h)` | 跨页一致共享色阶与范围 | 完整通过 | 6 个导出产物（`.qgz`/`.png`/`.pdf` × 2 页）与 `manifest`/`consistency` 齐全 |

### 4.2 测试命令

```powershell
# Phase 10 渲染单测 + 真实无头 QGIS 集成测试 + 上游公开路径联合验收
.\.venv\Scripts\python.exe -m pytest `
  tests/test_phase10_layout.py `
  tests/test_phase10_layout_integration.py `
  tests/test_phase10_batch_public.py -v
```

---

## 5. 已知限制

1. **多面板面积统计依赖米制投影分类栅格**：沿用 `map_charts.raster_summary` 既有约束，地理坐标系（EPSG:4326/4490）或墨卡托投影（EPSG:3857/3395）仍会被严格拒绝；非等积投影（如 UTM / 高斯-克吕格）继续返回 `area_warning` 提示近似像元面积。
2. **多面板统计图类型边界**：单图内嵌型统计图（`donut`、`marginals`）在多面板布局下显式拒绝；多面板支持 `board`（含 `bars` / `summary` / `workflow` / 6 类原生科研统计图）、`bars` 与 `bars+profile`。
3. **窄幅单栏右侧统计栏**：89 mm 单栏宽度下 `board.placement="right"`（需扣除 59 mm 侧栏）无法容纳可读地图，仍按设计拒绝，应使用 `board.placement="bottom"`。
4. **单位冲突依赖显式标注**：跨面板单位冲突检查基于图层名/字段名中显式声明的物理单位与变量主干；若调用方刻意隐藏物理单位并给不同物理量赋予相同数值断点与纯时间名称（如仅命名为 `Date 0` / `Date 1`），系统无法从像元数值本身推断物理量纲。
