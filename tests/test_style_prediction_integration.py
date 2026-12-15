"""Real PyQGIS integration tests for 0.9.0 smart style prediction."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server


def _resolve_out_dir(tmp_path: Path) -> Path:
    custom = os.environ.get("GISMAP_STYLE_DEMO_DIR", "").strip()
    return Path(custom).expanduser().resolve() if custom else tmp_path


@pytest.fixture(scope="module")
def qgis_installation():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def tools(qgis_installation):
    backend = HeadlessWorkerBackend(installation=qgis_installation, pool_size=1)
    server = create_server(backend_factory=lambda: backend)
    tool_map = {t.name: t.fn for t in server._tool_manager.list_tools()}
    try:
        yield tool_map
    finally:
        backend.close()


def _sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _write_geojson(path: Path, features: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "type": "FeatureCollection",
        "crs": {
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:EPSG::32649"},
        },
        "features": features,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _build_demo_sources(source_dir: Path) -> dict[str, Path]:
    poly_pref, poly_multi, poly_bad = [], [], []
    land_types = ["耕地", "林地", "建设", "水域"]
    for idx in range(12):
        row, col = divmod(idx, 4)
        x0, y0 = 600000.0 + col * 3000.0, 3100000.0 + row * 3000.0
        ring = [
            [x0, y0],
            [x0 + 2850.0, y0],
            [x0 + 2850.0, y0 + 2850.0],
            [x0, y0 + 2850.0],
            [x0, y0],
        ]
        geom = {"type": "Polygon", "coordinates": [ring]}
        common = {
            "fid": idx + 1,
            "adcode": f"4301{idx + 1:02d}",
            "const_flag": 1,
            "empty_col": None,
            "seq_no": idx + 1,
            "pop_str": str(12000 + idx * 5100),
            "rmse_err": round(0.02 + idx * 0.011, 3),
            "pop_total": 14000 + idx * 7200,
            "name": f"片区{idx + 1:02d}",
        }
        density = round(180.0 + idx * 215.0, 1)
        poly_bad.append(
            {"type": "Feature", "properties": dict(common), "geometry": geom}
        )
        poly_pref.append(
            {
                "type": "Feature",
                "properties": {**common, "pop_density": density},
                "geometry": geom,
            }
        )
        poly_multi.append(
            {
                "type": "Feature",
                "properties": {
                    **common,
                    "pop_density": density,
                    "gdp_growth": round(-5.2 + col * 3.8 + (2 - row) * 1.1, 2),
                    "lq_ratio": round(0.55 + idx * 0.13, 2),
                    "forest_share": round(0.14 + idx * 0.055, 3),
                    "land_type": land_types[idx % len(land_types)],
                },
                "geometry": geom,
            }
        )

    boundary_feat = [
        {
            "type": "Feature",
            "properties": {"region": "研究区边界"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [599600.0, 3099600.0],
                        [612250.0, 3099600.0],
                        [612250.0, 3109250.0],
                        [599600.0, 3109250.0],
                        [599600.0, 3099600.0],
                    ]
                ],
            },
        }
    ]

    station_feats = []
    st_types = ["城区", "郊区", "背景"]
    for idx in range(18):
        row, col = divmod(idx, 6)
        x = 600800.0 + col * 2000.0
        y = 3100800.0 + row * 2800.0
        station_feats.append(
            {
                "type": "Feature",
                "properties": {
                    "station_id": f"ST{idx + 1:02d}",
                    "const_tag": 1,
                    "pm25_density": round(18.0 + idx * 5.2, 1),
                    "temp_change": round(-2.4 + idx * 0.35, 2),
                    "station_type": st_types[idx % len(st_types)],
                },
                "geometry": {"type": "Point", "coordinates": [x, y]},
            }
        )

    road_feats = []
    rd_classes = ["主干道", "次干道", "支路"]
    for idx in range(10):
        y = 3100400.0 + idx * 900.0
        road_feats.append(
            {
                "type": "Feature",
                "properties": {
                    "road_id": f"RD{idx + 1:02d}",
                    "const_grp": 1,
                    "traffic_density": round(320.0 + idx * 410.0, 1),
                    "road_class": rd_classes[idx % len(rd_classes)],
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [600200.0, y],
                        [606000.0, y + 350.0],
                        [611600.0, y],
                    ],
                },
            }
        )

    return {
        "districts_preferred": _write_geojson(
            source_dir / "districts_preferred.geojson", poly_pref
        ),
        "districts_multi": _write_geojson(
            source_dir / "districts_multi.geojson", poly_multi
        ),
        "districts_bad_only": _write_geojson(
            source_dir / "districts_bad_only.geojson", poly_bad
        ),
        "boundary": _write_geojson(source_dir / "boundary.geojson", boundary_feat),
        "stations": _write_geojson(source_dir / "stations.geojson", station_feats),
        "roads": _write_geojson(source_dir / "roads.geojson", road_feats),
    }


def _assert_exported(result: dict, qgz_path: Path) -> None:
    assert result["ok"], result
    assert qgz_path.is_file() and qgz_path.stat().st_size > 0
    assert Path(result["qpt_path"]).is_file()
    exports = result["export"]["exports"]
    formats = {e["format"]: Path(e["path"]) for e in exports}
    assert {"png", "pdf"} <= formats.keys()
    for path in formats.values():
        assert path.is_file() and path.stat().st_size > 0


@pytest.mark.integration
def test_real_qgis_prediction_protection_and_point_line_demos(tools, tmp_path):
    out_dir = _resolve_out_dir(tmp_path)
    sources = _build_demo_sources(out_dir / "sources")
    before_hashes = {k: _sha256(p) for k, p in sources.items()}
    out_dir.mkdir(parents=True, exist_ok=True)
    ql = {"mode": "standard", "dpi": 150, "compact": False, "reuse": False}

    # 1. Misselection protection: bad-only layer -> MAP_INPUT_REQUIRED
    bad_res = tools["create_map_layout"](
        layers=[str(sources["districts_bad_only"])],
        project_path=str(tmp_path / "bad_only.qgz"),
        recipe="auto",
    )
    assert not bad_res["ok"]
    assert bad_res["error"]["code"] == "MAP_INPUT_REQUIRED"
    assert not (tmp_path / "bad_only.qgz").exists()

    # 2. Ambiguous multi-field polygon without request -> MAP_INPUT_REQUIRED
    ambig_res = tools["create_map_layout"](
        layers=[str(sources["districts_multi"])],
        project_path=str(tmp_path / "ambig.qgz"),
        recipe={"name": "auto", "plan_only": True},
    )
    assert not ambig_res["ok"]
    assert ambig_res["error"]["code"] == "MAP_INPUT_REQUIRED"
    assert len(ambig_res["error"]["details"]["candidates"]) >= 2

    # 3. Multi-field polygon preferred field (pop_density) with boundary overlay
    pref_qgz = out_dir / "polygon_preferred.qgz"
    pref_plan = tools["create_map_layout"](
        layers=[
            str(sources["districts_preferred"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(pref_qgz),
        recipe={"name": "auto", "plan_only": True},
    )
    assert pref_plan["ok"] and pref_plan["plan_only"], pref_plan
    assert pref_plan["match"]["style"]["field"] == "pop_density"
    assert pref_plan["match"]["ignored_field_count"] >= 7

    pref_res = tools["create_map_layout"](
        layers=[
            str(sources["districts_preferred"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(pref_qgz),
        title="合成多字段面首选：人口密度（自动分级）",
        recipe="auto",
        lang="zh",
        quality_loop=ql,
    )
    _assert_exported(pref_res, pref_qgz)
    assert pref_res["match"]["style"]["field"] == "pop_density"
    assert pref_res["match"]["style"]["renderer"] == "graduated"

    # 4. Auto diverging center=0 on GDP growth rate
    div_qgz = out_dir / "polygon_diverging.qgz"
    div_res = tools["create_map_layout"](
        layers=[
            str(sources["districts_multi"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(div_qgz),
        title="合成多字段面发散：GDP增长率（0中心）",
        recipe={"name": "auto", "request": "GDP增长率发散"},
        lang="zh",
        quality_loop=ql,
    )
    _assert_exported(div_res, div_qgz)
    assert div_res["match"]["style"]["semantics"] == "diverging"
    assert div_res["match"]["style"]["center"] == 0
    assert div_res["match"]["style"]["palette"] == "crameri_vik"

    # 5. Ratio center=1 vs Share sequential (NOT centered at 1)
    ratio_plan = tools["create_map_layout"](
        layers=[str(sources["districts_multi"])],
        project_path=str(tmp_path / "ratio.qgz"),
        recipe={"name": "auto", "plan_only": True, "request": "lq_ratio 比值"},
    )
    assert ratio_plan["ok"], ratio_plan
    assert ratio_plan["match"]["style"]["semantics"] == "ratio"
    assert ratio_plan["match"]["style"]["center"] == 1

    share_plan = tools["create_map_layout"](
        layers=[str(sources["districts_multi"])],
        project_path=str(tmp_path / "share.qgz"),
        recipe={"name": "auto", "plan_only": True, "request": "forest_share 占比"},
    )
    assert share_plan["ok"], share_plan
    assert share_plan["match"]["style"]["semantics"] == "sequential"
    assert "center" not in share_plan["match"]["style"]

    # 6. Real bivariate on polygon
    biv_qgz = out_dir / "polygon_bivariate.qgz"
    biv_res = tools["create_map_layout"](
        layers=[
            str(sources["districts_multi"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(biv_qgz),
        title="合成多字段面双变量：人口密度 × GDP增长率",
        recipe={"name": "auto", "request": "双变量协同"},
        lang="zh",
        quality_loop=ql,
    )
    _assert_exported(biv_res, biv_qgz)
    assert biv_res["match"]["workflow"] == "bivariate"
    assert biv_res["match"]["style"]["renderer"] == "bivariate"

    # 7. Point recommendation executability (layout + style_layer heatmap/categorized)
    pt_qgz = out_dir / "point_pm25.qgz"
    pt_res = tools["create_map_layout"](
        layers=[
            str(sources["stations"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(pt_qgz),
        title="点图层推荐可执行：监测站 PM2.5 密度",
        recipe={"name": "auto", "request": "pm25_density 密度"},
        lang="zh",
        quality_loop=ql,
    )
    _assert_exported(pt_res, pt_qgz)
    assert pt_res["match"]["style"]["field"] == "pm25_density"

    pt_hm_plan = tools["create_map_layout"](
        layers=[str(sources["stations"])],
        project_path=str(tmp_path / "pt_hm.qgz"),
        recipe={"name": "auto", "plan_only": True, "request": "热力图"},
    )
    assert pt_hm_plan["ok"] and pt_hm_plan["match"]["style"]["renderer"] == "heatmap"
    hm_qml = out_dir / "point_heatmap.qml"
    hm_styled = tools["style_layer"](
        input_path=str(sources["stations"]),
        style=pt_hm_plan["match"]["style"],
        style_path=str(hm_qml),
    )
    assert hm_styled["ok"] and hm_qml.is_file(), hm_styled

    # 8. Line recommendation executability (layout + style_layer categorized/single)
    ln_qgz = out_dir / "line_traffic.qgz"
    ln_res = tools["create_map_layout"](
        layers=[
            str(sources["roads"]),
            {"path": str(sources["boundary"]), "role": "boundary"},
        ],
        project_path=str(ln_qgz),
        title="线图层推荐可执行：道路交通密度",
        recipe={"name": "auto", "request": "traffic_density 密度"},
        lang="zh",
        quality_loop=ql,
    )
    _assert_exported(ln_res, ln_qgz)
    assert ln_res["match"]["style"]["field"] == "traffic_density"

    ln_cat_plan = tools["create_map_layout"](
        layers=[str(sources["roads"])],
        project_path=str(tmp_path / "ln_cat.qgz"),
        recipe={"name": "auto", "plan_only": True, "request": "road_class 分类"},
    )
    assert ln_cat_plan["ok"]
    assert ln_cat_plan["match"]["style"]["renderer"] == "categorized"
    ln_qml = out_dir / "line_categorized.qml"
    ln_styled = tools["style_layer"](
        input_path=str(sources["roads"]),
        style=ln_cat_plan["match"]["style"],
        style_path=str(ln_qml),
    )
    assert ln_styled["ok"] and ln_qml.is_file(), ln_styled

    # 9. Verify original input datasets are byte-identical
    for key, path in sources.items():
        assert _sha256(path) == before_hashes[key]


@pytest.mark.integration
def test_boundary_layer_not_full_scanned_in_worker(qgis_installation, tmp_path):
    import subprocess

    sources = _build_demo_sources(tmp_path / "sources")
    src_dir = str(Path("src").resolve())
    code = (
        "import sys\n"
        f"sys.path.insert(0, {src_dir!r})\n"
        "from qgis.core import QgsApplication\n"
        "from gismap_mcp.qgis_worker import auto_map\n"
        "app = QgsApplication([], False)\n"
        "app.initQgis()\n"
        "calls = []\n"
        "orig = auto_map._profile_vector\n"
        "def spy(layer):\n"
        "    calls.append(layer.name())\n"
        "    return orig(layer)\n"
        "auto_map._profile_vector = spy\n"
        "info_b = auto_map.inspect({'path': "
        + repr(str(sources["boundary"]))
        + ", 'role': 'boundary'})\n"
        "info_d = auto_map.inspect({'path': "
        + repr(str(sources["districts_preferred"]))
        + "})\n"
        "assert 'profile' not in info_b\n"
        "assert 'profile' in info_d\n"
        "assert len(calls) == 1, calls\n"
        "app.exitQgis()\n"
        "print('BOUNDARY_SKIP_OK')\n"
    )
    env = qgis_installation.build_env()
    proc = subprocess.run(
        [str(qgis_installation.python_executable), "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "BOUNDARY_SKIP_OK" in proc.stdout
