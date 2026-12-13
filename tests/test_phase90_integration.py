"""Phase 9.0 real headless QGIS integration tests with before/after quantitative
comparisons."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.qgis_worker.adaptive_layout import compute_map_occupancy


pytestmark = pytest.mark.integration


def _make_backend():
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")
    return HeadlessWorkerBackend(installation, timeout=300, startup_timeout=300)


@pytest.fixture(scope="module")
def qgis_backend():
    backend = _make_backend()
    try:
        yield backend
    finally:
        backend.close()


def _write_polygon_grid(
    path: Path,
    *,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    nx: int,
    ny: int,
    categories: list[str],
    crs: str = "EPSG:32649",
) -> Path:
    dx = (xmax - xmin) / nx
    dy = (ymax - ymin) / ny
    features = []
    idx = 0
    for iy in range(ny):
        for ix in range(nx):
            x0, x1 = xmin + ix * dx, xmin + (ix + 1) * dx
            y0, y1 = ymin + iy * dy, ymin + (iy + 1) * dy
            cat = categories[idx % len(categories)]
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "id": idx + 1,
                        "zone": cat,
                        "val": float((idx % 8) + 1) * 12.5,
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
                        ],
                    },
                }
            )
            idx += 1
    doc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _write_points(
    path: Path, coords: list[tuple[str, float, float]], *, crs: str = "EPSG:32649"
) -> Path:
    features = [
        {
            "type": "Feature",
            "properties": {"name": name, "score": float(i + 1) * 10.0},
            "geometry": {"type": "Point", "coordinates": [x, y]},
        }
        for i, (name, x, y) in enumerate(coords)
    ]
    doc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _export_occ(created: dict, aspect: float) -> dict[str, float]:
    lay = created["layout"]
    page = lay["page"]
    rects = [m["rect_mm"] for m in lay["maps"]]
    return compute_map_occupancy(rects, page["width_mm"], page["height_mm"], aspect)


@pytest.mark.parametrize("opening", [True, False])
def test_auto_side_legend_uses_only_clear_map_space(qgis_backend, tmp_path, opening):
    path = _write_polygon_grid(
        tmp_path / "zones.geojson",
        xmin=500000,
        ymin=3000000,
        xmax=580000,
        ymax=3100000,
        nx=8,
        ny=10,
        categories=[f"Zone {i}" for i in range(10)],
    )
    if opening:
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["features"] = [
            f for i, f in enumerate(doc["features"]) if i >= 48 or i % 8 >= 5
        ]
        path.write_text(json.dumps(doc), encoding="utf-8")
    result = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(path),
                    "name": "Classes",
                    "style": {
                        "renderer": "categorized",
                        "field": "zone",
                        "palette": "okabe_ito",
                    },
                }
            ],
            "project_path": str(tmp_path / "auto.qgz"),
            "preset": "auto",
            "title": "Classification",
            "quality_loop": {"mode": "fast", "print_width_mm": 190},
        },
    )
    layout = result["layout"]
    legend = layout["legend"]
    frame = layout["maps"][0]["rect_mm"]
    if opening:
        assert legend["anchor"] == "bottom-left"
        assert legend["placement"] == "inside"
        assert (
            legend["y_mm"] + legend["height_mm"]
            < layout["maps"][0]["scale_bar"]["y_mm"]
        )
        assert frame["width_mm"] > 0.9 * layout["page"]["width_mm"]
    else:
        assert legend["x_mm"] >= frame["x_mm"] + frame["width_mm"]


def test_real_qgis_portrait_geography_adaptive_vs_static_before_after(
    qgis_backend, tmp_path
):
    """Tall portrait geography (R=0.42): adaptive auto/side-legend beats static
    landscape."""
    cats = ["山地林区", "丘陵灌丛", "河谷农田", "城镇建设", "湿地水体", "裸地荒草"]
    poly = _write_polygon_grid(
        tmp_path / "portrait_basin.geojson",
        xmin=500000,
        ymin=3000000,
        xmax=542000,
        ymax=3100000,  # 42 km x 100 km -> R = 0.42
        nx=3,
        ny=6,
        categories=cats,
    )
    before_hash = _digest(poly)
    layer_spec = {
        "path": str(poly),
        "name": "流域土地覆被",
        "style": {"renderer": "categorized", "field": "zone", "palette": "okabe_ito"},
    }

    # BEFORE: static standard_a4_landscape (fixed landscape frame vs tall geography)
    before_proj = tmp_path / "portrait_before.qgz"
    before_created = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(before_proj),
        "preset": "standard_a4_landscape",
        "title": "南北向狭长流域土地覆被分布",
    })
    before_exp = qgis_backend.execute("export_map", {
        "project_path": before_created["project_path"],
        "formats": ["png"],
        "dpi": 120,
        "output_dir": str(tmp_path / "portrait_before_out"),
    })
    before_occ = _export_occ(before_created, 0.42)

    # AFTER: adaptive preset="auto" (chooses portrait orientation + right side legend)
    after_proj = tmp_path / "portrait_after.qgz"
    after_created = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(after_proj),
        "preset": "auto",
        "title": "南北向狭长流域土地覆被分布",
    })
    after_exp = qgis_backend.execute("export_map", {
        "project_path": after_created["project_path"],
        "formats": ["png"],
        "dpi": 120,
        "output_dir": str(tmp_path / "portrait_after_out"),
    })
    after_occ = _export_occ(after_created, 0.42)

    assert before_exp["ok"] is True and after_exp["ok"] is True
    assert after_exp["layout_ok"] is True
    assert after_created["layout"]["adaptive_layout"]["applied"] is True
    assert (
        after_created["layout"]["adaptive_layout"]["legend_plan"]["position"] == "right"
    )
    assert after_created["layout"]["page"]["orientation"] == "portrait"
    # Substantial quantitative improvement in effective data occupancy & aspect match.
    assert after_occ["effective_occupancy"] > before_occ["effective_occupancy"] * 1.4
    assert after_occ["aspect_match_ratio"] > before_occ["aspect_match_ratio"] * 1.4
    assert after_exp["layout_review"]["available"] is True
    assert after_exp["layout_review"]["collision_count"] == 0
    assert after_exp["layout_review"]["overflow"] == []
    assert after_exp["layout_review"]["score"] == 100.0
    assert _digest(poly) == before_hash
    assert qgis_backend.stray_stdout() == []


def test_real_qgis_wide_corridor_1panel_and_2panel_before_after(qgis_backend, tmp_path):
    """Wide corridor (R=2.8): fixed A4 landscape switches legend to bottom &
    2-panel stacks vertically."""
    cats = ["上游", "中游西段", "中游东段", "下游平原", "河口三角洲", "滩涂湿地"]
    poly = _write_polygon_grid(
        tmp_path / "wide_corridor.geojson",
        xmin=500000,
        ymin=3000000,
        xmax=780000,
        ymax=3100000,  # 280 km x 100 km -> R = 2.8
        nx=6,
        ny=2,
        categories=cats,
    )
    layer_spec = {
        "path": str(poly),
        "name": "廊道分区",
        "style": {"renderer": "categorized", "field": "zone", "palette": "okabe_ito"},
    }

    # --- 1-panel fixed A4 landscape: static vs adaptive quality_loop ---
    before_1p = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(tmp_path / "wide_1p_before.qgz"),
        "preset": "standard_a4_landscape",
        "title": "东西向廊道空间分区",
    })
    before_1p_occ = _export_occ(before_1p, 2.8)

    after_1p = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(tmp_path / "wide_1p_after.qgz"),
        "preset": "standard_a4_landscape",
        "title": "东西向廊道空间分区",
        "quality_loop": {"mode": "fast", "dpi": 120},
    })
    assert after_1p["ok"] is True
    assert after_1p["quality_loop"]["preview_count"] == 0  # fast budget preserved
    assert after_1p["layout"]["page"]["width_mm"] == 297.0
    assert after_1p["layout"]["page"]["height_mm"] == 210.0
    after_1p_occ = _export_occ(after_1p, 2.8)
    assert after_1p["layout"]["adaptive_layout"]["legend_plan"]["position"] == "bottom"
    assert (
        after_1p_occ["effective_occupancy"]
        > before_1p_occ["effective_occupancy"] * 1.25
    )
    assert after_1p_occ["aspect_match_ratio"] > before_1p_occ["aspect_match_ratio"]
    assert after_1p["export"]["layout_review"]["collision_count"] == 0
    assert after_1p["export"]["layout_review"]["overflow"] == []

    # --- 2-panel wide comparison: static side-by-side vs adaptive auto stacked 2x1 ---
    before_2p = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec, {**layer_spec, "name": "情景对比"}],
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a) 基准", "(b) 规划"],
        "project_path": str(tmp_path / "wide_2p_before.qgz"),
        "preset": "cn_journal_compare_2x1",
        "title": "东西廊道双情景对比",
    })
    before_2p_occ = _export_occ(before_2p, 2.8)

    after_2p = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec, {**layer_spec, "name": "情景对比"}],
        "panel_layers": [[0], [1]],
        "panel_labels": ["(a) 基准", "(b) 规划"],
        "project_path": str(tmp_path / "wide_2p_after.qgz"),
        "preset": "auto",
        "title": "东西廊道双情景对比",
    })
    after_2p_exp = qgis_backend.execute("export_map", {
        "project_path": after_2p["project_path"],
        "formats": ["png"],
        "dpi": 120,
        "output_dir": str(tmp_path / "wide_2p_after_out"),
    })
    after_2p_occ = _export_occ(after_2p, 2.8)
    assert after_2p_exp["ok"] is True
    assert after_2p["layout"]["adaptive_layout"]["stacked_vertical"] is True
    assert (
        after_2p_occ["effective_occupancy"] > before_2p_occ["effective_occupancy"] * 1.4
    )
    assert after_2p_occ["aspect_match_ratio"] > 0.85
    assert after_2p_exp["layout_review"]["collision_count"] == 0
    assert after_2p_exp["layout_review"]["overflow"] == []
    assert qgis_backend.stray_stdout() == []


def test_real_qgis_narrow_crowded_long_title_and_dense_legend(qgis_backend, tmp_path):
    """Narrow 89 mm column with long CJK title + 8-class legend + labeled points."""
    cats = [f"生态功能分区类别{i}" for i in range(1, 9)]
    poly = _write_polygon_grid(
        tmp_path / "crowded_zones.geojson",
        xmin=500000, ymin=3000000, xmax=620000, ymax=3100000,
        nx=4, ny=2, categories=cats,
    )
    pts = _write_points(
        tmp_path / "crowded_pts.geojson",
        [
            ("站点甲", 525000, 3075000),
            ("站点乙", 560000, 3055000),
            ("站点丙", 595000, 3035000),
            ("站点丁", 545000, 3025000),
        ],
    )
    long_title = "2020—2025年典型城市群多目标生态适宜性与重点监测站点空间分布图"
    layers = [
        {
            "path": str(pts),
            "name": "监测站点",
            "style": {
                "renderer": "single",
                "color": "#111111",
                "size": 2.4,
                "labels": {
                    "field": "name",
                    "font_size": 7.0,
                    "halo": True,
                    "placement": "around_point",
                },
            },
        },
        {
            "path": str(poly),
            "name": "生态分区",
            "style": {
                "renderer": "categorized",
                "field": "zone",
                "palette": "okabe_ito",
            },
        },
    ]

    # BEFORE: static nature_single (89 mm wide, 1-column legend, 8 mm title strip)
    before = qgis_backend.execute("create_map_layout", {
        "layers": layers,
        "project_path": str(tmp_path / "narrow_before.qgz"),
        "preset": "nature_single",
        "title": long_title,
    })
    before_exp = qgis_backend.execute("export_map", {
        "project_path": before["project_path"],
        "formats": ["png"],
        "dpi": 120,
        "output_dir": str(tmp_path / "narrow_before_out"),
    })

    # AFTER: adaptive single-column quality_loop (89 mm wide)
    after = qgis_backend.execute("create_map_layout", {
        "layers": layers,
        "project_path": str(tmp_path / "narrow_after.qgz"),
        "title": long_title,
        "quality_loop": {"mode": "standard", "column": "single", "dpi": 120},
    })
    assert after["ok"] is True
    assert after["export"]["layout_ok"] is True
    assert after["layout"]["all_items_within_page"] is True
    # Long title wrapped cleanly instead of being crushed to 6 pt.
    assert "\n" in after["layout"]["title"]["text"]
    after_title_pt = after["layout"]["typography"]["title_pt"]
    before_title_pt = before["layout"]["typography"]["title_pt"]
    assert after_title_pt is not None and after_title_pt >= 8.0
    assert before_title_pt is not None and after_title_pt > before_title_pt
    # Legend stayed inside page with zero overflow.
    assert after["export"]["layout_review"]["overflow"] == []
    assert (
        after["export"]["layout_review"]["score"]
        >= before_exp["layout_review"]["score"]
    )
    assert qgis_backend.stray_stdout() == []


def test_real_qgis_locator_inset_avoids_north_arrow_and_scale_bar(
    qgis_backend, tmp_path
):
    """Locator inset automatically picks a free corner avoiding north arrow and
    scale bar."""
    context_poly = _write_polygon_grid(
        tmp_path / "region_context.geojson",
        xmin=450000, ymin=2950000, xmax=700000, ymax=3180000,
        nx=2, ny=2, categories=["区域背景"],
    )
    # Realistic diagonal/diamond study region leaving corners open for furniture &
    # locator.
    study_poly = tmp_path / "study_core.geojson"
    study_poly.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32649"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"id": 1, "zone": "核心区"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [550000, 3035000],
                                [585000, 3035000],
                                [595000, 3070000],
                                [565000, 3085000],
                                [540000, 3060000],
                                [550000, 3035000],
                            ]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"id": 2, "zone": "西翼扩展"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [500000, 3045000],
                                [540000, 3045000],
                                [540000, 3075000],
                                [500000, 3075000],
                                [500000, 3045000],
                            ]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"id": 3, "zone": "南翼节点"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [555000, 3000000],
                                [580000, 3000000],
                                [580000, 3032000],
                                [555000, 3032000],
                                [555000, 3000000],
                            ]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"id": 4, "zone": "北翼节点"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [560000, 3086000],
                                [588000, 3086000],
                                [588000, 3110000],
                                [560000, 3110000],
                                [560000, 3086000],
                            ]],
                        },
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(study_poly),
                    "name": "研究区",
                    "style": {
                        "renderer": "categorized",
                        "field": "zone",
                        "palette": "okabe_ito",
                    },
                },
                {
                    "path": str(context_poly),
                    "name": "区位背景",
                    "visible": False,
                    "legend": False,
                    "style": {"renderer": "single", "color": "#d9e2e6"},
                },
            ],
            "project_path": str(tmp_path / "locator_avoid.qgz"),
            "preset": "auto",
            "title": "区位图自动避让测试",
            "locator": {"layers": [1], "auto": True},
            "quality_loop": {"mode": "fast", "dpi": 120},
        },
    )
    assert res["ok"] is True
    locator = res["layout"]["maps"][0]["locator"]
    assert locator["visible"] is True, locator
    # North arrow occupies top-right and scale bar occupies bottom-left; locator
    # must avoid
    # top-right!
    assert locator["corner"] != "top-right"
    assert res["layout"]["adaptive_layout"]["inset_avoidance"]["enabled"] is True
    assert (
        res["layout"]["adaptive_layout"]["inset_avoidance"]["locator_corner"]
        == locator["corner"]
    )
    lr = res["export"]["layout_review"]
    assert lr["available"] is True
    assert lr["collision_count"] == 0
    assert lr["overflow"] == []
    assert lr["score"] == 100.0
    assert qgis_backend.stray_stdout() == []


def test_real_qgis_preserves_locks_reference_layout_extent_and_qpt_template(
    qgis_backend, tmp_path
):
    """Explicit locks, reference_layout, panel_extents, fast budget and .qpt
    templates are preserved."""
    poly = _write_polygon_grid(
        tmp_path / "locks_basin.geojson",
        xmin=500000, ymin=3000000, xmax=760000, ymax=3100000,  # R = 2.6
        nx=4, ny=2, categories=["A区", "B区", "C区", "D区"],
    )
    layer_spec = {
        "path": str(poly),
        "name": "分区",
        "style": {"renderer": "categorized", "field": "zone", "palette": "okabe_ito"},
    }
    explicit_extent = [520000.0, 3010000.0, 740000.0, 3090000.0]

    # 1. Explicit design locks + explicit extent + fast compact mode
    locked_res = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(tmp_path / "locked_design.qgz"),
        "title": "锁定字体与位置测试",
        "panel_extents": [explicit_extent],
        "quality_loop": {
            "mode": "fast",
            "dpi": 120,
            "design": {"title_pt": 13, "north_arrow": "top-left", "legend_columns": 2},
        },
    })
    assert locked_res["ok"] is True
    assert locked_res["quality_loop"]["preview_count"] == 0
    assert locked_res["layout"]["typography"]["title_pt"] == 13.0
    assert locked_res["layout"]["legend"]["columns"] == 2
    # Extent contains explicit extent without shrinking or shifting center.
    actual_ext = locked_res["layout"]["maps"][0]["extent"]
    assert actual_ext[0] <= explicit_extent[0] + 1e-3
    assert actual_ext[1] <= explicit_extent[1] + 1e-3
    assert actual_ext[2] >= explicit_extent[2] - 1e-3
    assert actual_ext[3] >= explicit_extent[3] - 1e-3
    assert abs((actual_ext[0] + actual_ext[2]) / 2.0 - 630000.0) < 1.0
    assert abs((actual_ext[1] + actual_ext[3]) / 2.0 - 3050000.0) < 1.0

    # 2. reference_layout grid/gap_mm/legend_mm/frame_mm preserved on series
    ref_res = qgis_backend.execute(
        "create_map_layout",
        {
            "layers": [
                {**layer_spec, "name": "指标"},
                {**layer_spec, "name": "指标"},
            ],
            "panel_layers": [[0], [1]],
            "panel_labels": ["(a) S1", "(b) S2"],
            "project_path": str(tmp_path / "ref_series.qgz"),
            "title": "参考版式约束验证",
            "quality_loop": {
                "mode": "fast",
                "purpose": "series",
                "dpi": 120,
                "reference_layout": {
                    "grid": [1, 2],
                    "gap_mm": 2.5,
                    "legend_mm": 26,
                    "frame_mm": 0.22,
                },
            },
        },
    )
    assert ref_res["ok"] is True
    assert ref_res["layout"]["adaptive_layout"]["stacked_vertical"] is False
    assert set(ref_res["layout"]["adaptive_layout"]["locked_options"]) >= {
        "grid",
        "map_gap_mm",
        "legend_width_mm",
    }
    # Both panels stay side-by-side (same y_mm, different x_mm).
    m0, m1 = (
        ref_res["layout"]["maps"][0]["rect_mm"],
        ref_res["layout"]["maps"][1]["rect_mm"],
    )
    assert abs(m0["y_mm"] - m1["y_mm"]) < 0.2
    assert m1["x_mm"] > m0["x_mm"] + m0["width_mm"]

    # 3. .qpt template round-trip bypasses adaptive layout rewriting completely.
    qpt_res = qgis_backend.execute("create_map_layout", {
        "layers": [layer_spec],
        "project_path": str(tmp_path / "from_template.qgz"),
        "template_path": locked_res["qpt_path"],
        "title": "模板复现标题",
    })
    assert "adaptive_layout" not in qgis_backend.execute("export_map", {
        "project_path": qpt_res["project_path"],
        "formats": ["png"],
        "dpi": 100,
        "output_dir": str(tmp_path / "tpl_out"),
    })
    assert "adaptive_layout" not in qpt_res["layout"]
    assert qgis_backend.stray_stdout() == []
