# Phase 7.2 出版版式优化说明 (`p72-layout`)

## 概述

Phase 7.2 针对 `89 mm`（单栏）、`120 mm`（1.5 栏）和 `180 mm`（双栏）三种典型期刊图幅，以及狭长研究区、多面板对比和普通/统计板混合出图场景，完成了以下出版级版式升级，并在所有路径中严格尊重用户显式参数、保持 PDF 矢量字体嵌入与 `>= 0.15 mm` 安全线宽。

## 核心改动

1. **按研究区长宽比与图幅智能选版与减留白** (`layout_geometry.py`, `layout.py`, `multiscale.py`)
   - 新增纯几何决策函数 `choose_auto_layout_shape` 与 `fit_auto_cell_height`：
     - 东西向狭长研究区（`aspect_ratio >= 1.55`）：解除原先 `70 mm` 固定最小图框高度下限，按图框宽度自适应高度（最低 `34 mm`），大幅削减上下留白；双图自动对比（`preset="auto"`, `map_count == 2`）自动由左右并排切换为上下堆叠（`2x1`），避免每幅面板过窄。
     - 南北向狭长研究区（`aspect_ratio <= 0.55`）在 `>= 115 mm` 图幅且无右侧统计板时，自动将图例置于右侧留白区（`position="right"`），避免左右大面积空白。
     - `detail_grid` 针对 `<= 130 mm` 图幅同步收紧页高。
   - 当用户显式传入网格布局、图例位置或统计板配置时，自动规则完全让位。

2. **通用栅格图例 0.15 mm 描边、英文默认标题、自动分列与防遮挡** (`layout.py`, `layout_geometry.py`, `board.py`)
   - 将原先仅在 `board._polish_layout_legends` 中执行的 `0.15 mm` 栅格图例色块描边（`setDrawRasterStroke(True)`, `setRasterStrokeWidth(0.15)`）移入通用图例创建函数 `_add_legend`，同时移除 `board.py` 中的重复逻辑，并保留 `draw_raster_stroke` / `raster_stroke_width_mm` / `raster_stroke_color` 显式配置。所有普通布局与统计板 PDF 均消除 0 宽 `B*` 描边。
   - 当 `lang="en"` 且未提供显式 `legend_title` 时，默认图例标题自动为 `Legend`（不再残留中文“图例”）；显式 `legend_title` 原样保留。
   - 新增 `auto_legend_columns`：底部图例根据条目数、标签宽度与可用宽度自动选择 2–4 列居中排布，并在单图层多分类自动分列时启用 `splitLayer=True`；尊重用户显式 `legend_columns`。
   - 强化防遮挡：`_map_occupancy` 默认开启 `protect_labels=True` 并将点/线注记保护缓冲扩大至 `2.0 mm`；图内面板编号（如 `(a)`）自动写入占用掩膜；`_legend_opening` 在中宽图幅保持 `>= 2.67 mm` 净空（避免逼近如 `S01` 的点注记），下半部无空位且未锁定角落时可自动回退搜索上半部空位。

3. **经纬网精度密度、比例尺、共享图例与中英字号** (`layout_furniture.py`, `layout_geometry.py`, `layout.py`, `board.py`, `board_plots.py`, `templates/layout_presets.json`)
   - 新增 `choose_grid_intervals`：结合图框物理尺寸（mm）与 X/Y 跨度独立计算经纬网间隔；近方形区域自动统一 X/Y 步长，狭长区域保持独立步长以确保短轴亦有 2–6 个清晰刻度；标注精度取两轴最大所需小数位；严格尊重用户显式 `interval_deg` / `interval_x_deg` / `interval_y_deg`。
   - 上下堆叠的双图对比自动仅标注外缘刻度（上图中仅上/左/右，下图中仅下/左/右），消除中间缝隙标注碰撞。
   - 优化比例尺目标宽度（按图框宽度比例计算，避免窄栏过宽）、小范围自动切换 `m` 单位以及矮图框自适应底部净空。
   - `auto` 多面板对比在各面板专题栅格分级完全一致时通过 `_dedupe_shared_legend` 自动合并为单一居中共享图例，避免重复色块。
   - 新增 `responsive_typography` 并在 `layout.py` 与 `board.py` 中统一应用：针对 `89 / 120 / 180 mm` 与中/英文（`Microsoft YaHei` / `Arial`）分层设定标题、面板号、图例、经纬网与比例尺字号，全部保持 `>= 6.0 pt` 且严格保留显式字号覆盖。
   - 将 `templates/layout_presets.json` 中 10 处 `frame_pen_mm: 0.12` 统一提升至 `0.15`。

## 实测对照证据（Before vs After）

- 基准验证命令：`scripts/phase7_boards.py`（`czt_zh_89`、`czt_en_180`）均通过 600 DPI PNG/PDF 导出及 `inspect_pdf` 字体与线宽校验（`zero_width_strokes=0`, `thin_strokes=0`, `min_stroke=0.15 mm`）。
- 120 mm 与狭长区对照（`output_demo/p72/before_scenarios` vs `output_demo/p72/after_scenarios`）：
  - `corridor_wide_zh_89`：页高 `129.4 -> 83.98 mm`（横版），空白瓦片率 `0.4948 -> 0.4219`，0 宽描边 `6 -> 0`。
  - `corridor_wide_en_120`：页高 `129.4 -> 84.83 mm`（横版），空白瓦片率 `0.4479 -> 0.3542`，0 宽描边 `6 -> 0`。
  - `corridor_wide_en_180_compare`：自动改为上下堆叠 + 共享 3 列图例，空白瓦片率 `0.4740 -> 0.2240`（降幅 53%），0 宽描边 `12 -> 0`。
  - `czt_en_120`、`land_89`、`ecology_89`、`cities_180`：普通布局 0 宽描边全部清零，英文默认图例标题为 `Legend`，`cities_180` 图例与 `S01` 保持清晰净空。
