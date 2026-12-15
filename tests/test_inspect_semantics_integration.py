"""Real MCP-to-QGIS integration tests for smart inspect_layer & Top-3 benchmark."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis
from gismap_mcp.server import create_server

_FORBIDDEN_ROLES = frozenset(
    {"identifier", "code", "sequence", "constant", "empty", "numeric_text"}
)


@pytest.fixture(scope="module")
def qgis_installation():
    try:
        return find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def mcp_env(qgis_installation):
    backend = HeadlessWorkerBackend(
        installation=qgis_installation, timeout=300, startup_timeout=300, pool_size=1
    )
    server = create_server(backend_factory=lambda: backend)
    tools = {t.name: t for t in server._tool_manager.list_tools()}
    try:
        yield qgis_installation, backend, server, tools
    finally:
        backend.close()


def _create_gpkg(
    qgis_installation,
    path: Path,
    *,
    geom_type: str,
    fields: list[tuple[str, str]],
    rows: list[tuple[str, list[Any]]],
    epsg: int = 4526,
) -> Path:
    """Create a real GeoPackage read-only fixture via QGIS' bundled OGR."""

    spec = {
        "path": str(path),
        "geom_type": geom_type,
        "fields": fields,
        "rows": rows,
        "epsg": epsg,
    }
    spec_path = path.with_suffix(".spec.json")
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    code = (
        "import json, sys\n"
        "from osgeo import ogr, osr\n"
        f"spec = json.load(open({str(spec_path)!r}, encoding='utf-8'))\n"
        "type_map = {\n"
        "    'int': ogr.OFTInteger,\n"
        "    'int64': ogr.OFTInteger64,\n"
        "    'real': ogr.OFTReal,\n"
        "    'str': ogr.OFTString,\n"
        "}\n"
        "geom_map = {\n"
        "    'polygon': ogr.wkbPolygon,\n"
        "    'point': ogr.wkbPoint,\n"
        "    'line': ogr.wkbLineString,\n"
        "}\n"
        "drv = ogr.GetDriverByName('GPKG')\n"
        "ds = drv.CreateDataSource(spec['path'])\n"
        "srs = osr.SpatialReference()\n"
        "srs.ImportFromEPSG(int(spec['epsg']))\n"
        "lyr = ds.CreateLayer('layer', srs, geom_map[spec['geom_type']])\n"
        "for name, kind in spec['fields']:\n"
        "    lyr.CreateField(ogr.FieldDefn(name, type_map[kind]))\n"
        "defn = lyr.GetLayerDefn()\n"
        "for wkt, vals in spec['rows']:\n"
        "    feat = ogr.Feature(defn)\n"
        "    feat.SetGeometry(ogr.CreateGeometryFromWkt(wkt))\n"
        "    for idx, val in enumerate(vals):\n"
        "        if val is not None:\n"
        "            feat.SetField(idx, val)\n"
        "    lyr.CreateFeature(feat)\n"
        "ds = None\n"
    )
    proc = subprocess.run(
        [str(qgis_installation.python_executable), "-c", code],
        env=qgis_installation.build_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return path


def _create_raster(qgis_installation, path: Path) -> Path:
    code = (
        "import struct\n"
        "from osgeo import gdal, osr\n"
        f"ds = gdal.GetDriverByName('GTiff').Create(\n"
        f"    {str(path)!r}, 16, 16, 1, gdal.GDT_Float32\n"
        ")\n"
        "ds.SetGeoTransform((500000.0, 100.0, 0.0, 3400000.0, 0.0, -100.0))\n"
        "srs = osr.SpatialReference()\n"
        "srs.ImportFromEPSG(4526)\n"
        "ds.SetProjection(srs.ExportToWkt())\n"
        "vals = [float(i) for i in range(256)]\n"
        "ds.GetRasterBand(1).WriteRaster(0, 0, 16, 16, struct.pack('f' * 256, *vals))\n"
        "ds = None\n"
    )
    proc = subprocess.run(
        [str(qgis_installation.python_executable), "-c", code],
        env=qgis_installation.build_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return path


def _poly_wkt(idx: int) -> str:
    x = 500000.0 + idx * 100.0
    return (
        f"POLYGON(({x} 3400000, {x + 80} 3400000, "
        f"{x + 80} 3400080, {x} 3400080, {x} 3400000))"
    )


def _point_wkt(idx: int) -> str:
    return f"POINT({500000.0 + idx * 50.0} {3400000.0 + idx * 30.0})"


def _line_wkt(idx: int) -> str:
    y = 3400000.0 + idx * 50.0
    return f"LINESTRING(500000 {y}, 500100 {y + 20})"


@pytest.mark.integration
def test_real_mcp_inspect_modes_workflow_and_style_layer(mcp_env, tmp_path):
    qgis_inst, backend, _server, tools = mcp_env
    assert len(tools) == 17

    gpkg = _create_gpkg(
        qgis_inst,
        tmp_path / "districts.gpkg",
        geom_type="polygon",
        fields=[
            ("id", "int"),
            ("adcode", "str"),
            ("pop_density", "real"),
            ("land_type", "str"),
        ],
        rows=[
            (
                _poly_wkt(i),
                [
                    i + 1,
                    f"010{i + 1}",
                    120.5 + i * 85.0,
                    ["林地", "耕地", "建设"][i % 3],
                ],
            )
            for i in range(12)
        ],
    )
    gpkg_sha_before = hashlib.sha256(gpkg.read_bytes()).hexdigest()

    # 1. Default auto mode + request via MCP inspect_layer
    auto_res = tools["inspect_layer"].fn(
        path=str(gpkg), request="按人口密度分级设色"
    )
    assert auto_res["ok"] is True, auto_res
    assert auto_res["field_profile"]["mode"] == "auto"
    assert auto_res["field_profile"]["scan"] == "full"
    assert auto_res["field_profile"]["feature_count"] == 12
    assert len(auto_res["sample_rows"]) == 5

    suggestions = auto_res["style_suggestions"]
    assert suggestions["recommended_fields"][0]["field"] == "pop_density"
    ignored_names = {item["field"] for item in suggestions["ignored_fields"]}
    assert {"id", "adcode"} <= ignored_names
    assert suggestions["styles"], suggestions

    # 2. Candidate style dict is executable in real MCP style_layer
    top_style = suggestions["styles"][0]["style"]
    qml_out = tmp_path / "out_styles" / "top_candidate.qml"
    styled = tools["style_layer"].fn(
        input_path=str(gpkg), style=top_style, style_path=str(qml_out)
    )
    assert styled["ok"] is True, styled
    assert qml_out.is_file() and qml_out.stat().st_size > 100

    # 3. Direct inspect_layer matches gismap:workflow and gismap:batch
    wf_res = tools["run_qgis_algorithm"].fn(
        algorithm_id="gismap:workflow",
        parameters={
            "steps": [
                {
                    "id": "ins",
                    "action": "inspect_layer",
                    "params": {"path": str(gpkg), "request": "按人口密度分级设色"},
                }
            ]
        },
    )
    assert wf_res["ok"] is True, wf_res
    wf_step = wf_res["steps"]["ins"]["result"]
    assert wf_step["field_profile"] == auto_res["field_profile"]
    assert wf_step["style_suggestions"] == auto_res["style_suggestions"]

    batch_res = tools["run_qgis_algorithm"].fn(
        algorithm_id="gismap:batch",
        parameters={
            "action": "inspect_layer",
            "items": [{"path": str(gpkg), "field_profile": "full"}],
        },
    )
    assert batch_res["ok"] is True, batch_res
    assert batch_res["results"][0]["field_profile"]["mode"] == "full"

    # 4. Leading-zero protection + sample_limit=0 leaks zero raw attribute values
    zero_res = tools["inspect_layer"].fn(
        path=str(gpkg), sample_limit=0, field_profile="full"
    )
    assert zero_res["ok"] is True, zero_res
    assert zero_res["sample_rows"] == []
    serialized = json.dumps(zero_res, ensure_ascii=False)
    for secret in ("0101", "0102", "林地", "耕地"):
        assert secret not in serialized

    # 5. field_profile="none" skips semantic profiling
    none_res = tools["inspect_layer"].fn(path=str(gpkg), field_profile="none")
    assert none_res["ok"] is True, none_res
    assert "field_profile" not in none_res
    assert "style_suggestions" not in none_res

    # 6. Raster keeps legacy behavior
    tif = _create_raster(qgis_inst, tmp_path / "dem.tif")
    raster_res = tools["inspect_layer"].fn(path=str(tif), field_profile="auto")
    assert raster_res["ok"] is True, raster_res
    assert raster_res["layer_type"] == "raster"
    assert "field_profile" not in raster_res
    assert "style_suggestions" not in raster_res

    # 7. Invalid field_profile rejected cleanly & original input unchanged
    bad_res = tools["inspect_layer"].fn(path=str(gpkg), field_profile="bogus")
    assert bad_res["ok"] is False
    assert bad_res["error"]["code"] == "INVALID_PARAMETER"
    assert hashlib.sha256(gpkg.read_bytes()).hexdigest() == gpkg_sha_before
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_real_mcp_empty_and_large_tables(mcp_env, tmp_path):
    qgis_inst, backend, _server, tools = mcp_env

    # Empty table (0 features)
    empty_gpkg = _create_gpkg(
        qgis_inst,
        tmp_path / "empty.gpkg",
        geom_type="polygon",
        fields=[("id", "int"), ("pop", "real"), ("name", "str")],
        rows=[],
    )
    empty_res = tools["inspect_layer"].fn(path=str(empty_gpkg))
    assert empty_res["ok"] is True, empty_res
    assert empty_res["feature_count"] == 0
    assert empty_res["sample_rows"] == []
    assert empty_res["field_profile"]["rows_scanned"] == 0
    assert empty_res["style_suggestions"]["recommended_fields"] == []

    # Large table (5500 rows > FULL_SCAN_ROW_LIMIT=5000): auto samples, full scans all
    large_gpkg = _create_gpkg(
        qgis_inst,
        tmp_path / "large.gpkg",
        geom_type="point",
        fields=[("id", "int"), ("code", "str"), ("pm25", "real")],
        rows=[
            (_point_wkt(i), [i + 1, f"00{i % 100:02d}", 10.0 + (i % 75) * 1.5])
            for i in range(5500)
        ],
    )
    auto_large = tools["inspect_layer"].fn(path=str(large_gpkg), field_profile="auto")
    assert auto_large["ok"] is True, auto_large
    assert auto_large["feature_count"] == 5500
    assert auto_large["field_profile"]["scan"] == "sample"
    assert auto_large["field_profile"]["precision"] == "sampled"
    assert auto_large["field_profile"]["sampling"]["distinct_cap"] == 2048
    assert 0 < auto_large["field_profile"]["rows_scanned"] < 5500
    assert any(
        "抽样" in w for w in auto_large["field_profile"].get("warnings", [])
    )

    # 2200 rows (<= 5000 full scan limit, > 2048 distinct cap): distinct_capped=True
    capped_gpkg = _create_gpkg(
        qgis_inst,
        tmp_path / "capped_distinct.gpkg",
        geom_type="point",
        fields=[("id", "int"), ("pm25", "real")],
        rows=[(_point_wkt(i), [i + 1, 10.0 + i * 0.1]) for i in range(2200)],
    )
    capped_res = tools["inspect_layer"].fn(path=str(capped_gpkg), field_profile="auto")
    assert capped_res["ok"] is True, capped_res
    assert capped_res["field_profile"]["precision"] == "exact"
    pm25_fp = next(
        f for f in capped_res["field_profile"]["fields"] if f["name"] == "pm25"
    )
    assert pm25_fp["distinct"] == 2048
    assert pm25_fp["distinct_capped"] is True

    full_large = tools["inspect_layer"].fn(path=str(large_gpkg), field_profile="full")
    assert full_large["ok"] is True, full_large
    assert full_large["field_profile"]["scan"] == "full"
    assert full_large["field_profile"]["rows_scanned"] == 5500
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_real_mcp_wide_table_100_columns_caps_output(mcp_env, tmp_path):
    """Real QGIS entrypoint regression for 100+ column wide-table output caps."""

    qgis_inst, backend, _server, tools = mcp_env
    fields: list[tuple[str, str]] = [("id", "int")]
    fields.extend((f"code_{i:02d}", "str") for i in range(30))
    fields.extend((f"numtxt_{i:02d}", "str") for i in range(30))
    fields.extend((f"metric_{i:02d}", "real") for i in range(38))
    fields.extend(
        [
            ("const_flag", "int"),
            ("empty_col", "str"),
            ("pop_density", "real"),
            ("gdp_wan", "real"),
            ("note_text", "str"),
        ]
    )

    rows = []
    for r in range(20):
        vals: list[Any] = [r + 1]
        vals.extend(f"0{i:02d}{r:02d}" for i in range(30))
        vals.extend(str(1000 + i * 10 + r) for i in range(30))
        vals.extend(float(10 + i + r * 2.5) for i in range(38))
        vals.extend([1, None, 120.0 + r * 50.0, 500.0 + r * 120.0, f"说明{r}"])
        rows.append((_poly_wkt(r), vals))

    wide_gpkg = _create_gpkg(
        qgis_inst,
        tmp_path / "wide_105cols.gpkg",
        geom_type="polygon",
        fields=fields,
        rows=rows,
    )

    auto_res = tools["inspect_layer"].fn(
        path=str(wide_gpkg),
        sample_limit=0,
        field_profile="auto",
        request="按人口密度分级设色",
    )
    assert auto_res["ok"] is True, auto_res
    assert auto_res["sample_rows"] == []
    fp = auto_res["field_profile"]
    assert fp["field_count"] >= 100
    assert fp["truncated"] is True
    assert fp["returned_field_count"] <= 16
    assert len(fp["fields"]) <= 16
    assert fp["precision"] == "exact"
    assert fp["sampling"]["distinct_cap"] == 2048
    fp_names = [f["name"] for f in fp["fields"]]
    assert "pop_density" in fp_names

    sug = auto_res["style_suggestions"]
    assert sug["truncated"] is True
    assert len(sug["recommended_fields"]) <= 5
    assert len(sug["styles"]) <= 5
    assert len(sug["ignored_fields"]) <= 8
    assert len(sug["warnings"]) <= 6
    assert sug["counts"]["recommended_fields"] > len(sug["recommended_fields"])
    assert sug["counts"]["ignored_fields"] > len(sug["ignored_fields"])
    assert sug["counts"]["styles"] > len(sug["styles"])
    assert sug["styles"][0]["style"]["field"] == "pop_density"
    assert "field_profile='full'" in sug["truncation_note"]

    # Preferred style from compact wide-table output runs in real style_layer
    qml_out = tmp_path / "wide_top.qml"
    styled = tools["style_layer"].fn(
        input_path=str(wide_gpkg),
        style=sug["styles"][0]["style"],
        style_path=str(qml_out),
    )
    assert styled["ok"] is True, styled
    assert qml_out.is_file() and qml_out.stat().st_size > 100

    # full mode preserves complete lists
    full_res = tools["inspect_layer"].fn(
        path=str(wide_gpkg),
        sample_limit=0,
        field_profile="full",
        request="按人口密度分级设色",
    )
    assert full_res["ok"] is True, full_res
    assert full_res["field_profile"]["truncated"] is False
    assert len(full_res["field_profile"]["fields"]) == fp["field_count"]
    assert full_res["style_suggestions"]["truncated"] is False
    assert (
        len(full_res["style_suggestions"]["recommended_fields"])
        == sug["counts"]["recommended_fields"]
    )
    assert (
        len(full_res["style_suggestions"]["ignored_fields"])
        == sug["counts"]["ignored_fields"]
    )
    assert len(full_res["style_suggestions"]["styles"]) == sug["counts"]["styles"]
    assert backend.stray_stdout() == []


@pytest.mark.integration
def test_real_mcp_top3_misrecommendation_benchmark(mcp_env, tmp_path):
    """Independent 6-scenario Top-3 misrecommendation benchmark via real MCP -> QGIS."""

    qgis_inst, backend, _server, tools = mcp_env

    scenarios = [
        {
            "name": "s1_polygon_density",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s1_poly_density.gpkg",
                geom_type="polygon",
                fields=[
                    ("id", "int"),
                    ("adcode", "str"),
                    ("seq_no", "int"),
                    ("area_m2", "real"),
                    ("pop_total", "real"),
                    ("pop_density", "real"),
                    ("gdp_wan", "real"),
                    ("const_flag", "int"),
                    ("name", "str"),
                ],
                rows=[
                    (
                        _poly_wkt(i),
                        [
                            100 + i,
                            f"010{i + 1}",
                            i + 1,
                            6400.0 + i * 50.0,
                            50000.0 + i * 9000.0,
                            80.0 + i * 45.0,
                            1200.0 + i * 310.0,
                            1,
                            f"区县{i + 1}",
                        ],
                    )
                    for i in range(12)
                ],
            ),
            "request": "按人口密度分级设色",
            "expected_top1": "pop_density",
            "ground_truth_forbidden": {"fid", "id", "adcode", "seq_no", "const_flag"},
        },
        {
            "name": "s2_point_temp_anomaly",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s2_point_anomaly.gpkg",
                geom_type="point",
                fields=[
                    ("station_id", "int"),
                    ("site_code", "str"),
                    ("zip_code", "str"),
                    ("rmse_err", "real"),
                    ("temp_anomaly", "real"),
                    ("pm25", "real"),
                    ("station_name", "str"),
                ],
                rows=[
                    (
                        _point_wkt(i),
                        [
                            500 + i,
                            f"00{i + 1}",
                            f"1000{i:02d}",
                            0.12 + i * 0.02,
                            -2.4 + i * 0.55,
                            22.0 + i * 6.5,
                            f"站点{i + 1}",
                        ],
                    )
                    for i in range(12)
                ],
            ),
            "request": "温度异常变化空间分布",
            "expected_top1": "temp_anomaly",
            "ground_truth_forbidden": {"fid", "station_id", "site_code", "zip_code"},
        },
        {
            "name": "s3_line_road_class",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s3_line_road.gpkg",
                geom_type="line",
                fields=[
                    ("road_id", "int"),
                    ("route_code", "str"),
                    ("seq_order", "int"),
                    ("length_m", "real"),
                    ("road_class", "str"),
                    ("traffic_vol", "real"),
                    ("empty_note", "str"),
                ],
                rows=[
                    (
                        _line_wkt(i),
                        [
                            10 + i,
                            f"G0{i + 1}",
                            i + 1,
                            120.0 + i * 30.0,
                            ["高速", "国道", "省道"][i % 3],
                            1500.0 + i * 420.0,
                            None,
                        ],
                    )
                    for i in range(12)
                ],
            ),
            "request": "按道路等级分类渲染",
            "expected_top1": "road_class",
            "ground_truth_forbidden": {
                "fid",
                "road_id",
                "route_code",
                "seq_order",
                "empty_note",
            },
        },
        {
            "name": "s4_polygon_share_numeric_text_trap",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s4_share_trap.gpkg",
                geom_type="polygon",
                fields=[
                    ("gid", "int"),
                    ("gb_code", "str"),
                    ("income_str", "str"),
                    ("forest_share", "real"),
                    ("gdp_ratio", "real"),
                    ("county", "str"),
                ],
                rows=[
                    (
                        _poly_wkt(i),
                        [
                            i + 1,
                            f"43010{i % 9}",
                            str(1200 + i * 250),
                            0.15 + i * 0.06,
                            0.72 + i * 0.08,
                            f"县{i + 1}",
                        ],
                    )
                    for i in range(10)
                ],
            ),
            "request": "林地占比空间分布",
            "expected_top1": "forest_share",
            "ground_truth_forbidden": {"fid", "gid", "gb_code", "income_str"},
        },
        {
            "name": "s5_point_neutral_intent",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s5_neutral.gpkg",
                geom_type="point",
                fields=[
                    ("oid", "int"),
                    ("bh_code", "str"),
                    ("batch_no", "int"),
                    ("const_year", "int"),
                    ("empty_col", "str"),
                    ("soil_ph", "real"),
                    ("moisture_pct", "real"),
                    ("remarks", "str"),
                ],
                rows=[
                    (
                        _point_wkt(i),
                        [
                            2000 + i,
                            f"00{i + 1}",
                            i + 1,
                            2025,
                            None,
                            5.1 + i * 0.25,
                            18.0 + i * 4.2,
                            f"采样点描述{i + 1}",
                        ],
                    )
                    for i in range(10)
                ],
            ),
            "request": "",
            "expected_top1": None,  # any legitimate thematic field, never forbidden
            "ground_truth_forbidden": {
                "fid",
                "oid",
                "bh_code",
                "batch_no",
                "const_year",
                "empty_col",
            },
        },
        {
            "name": "s6_polygon_pure_noise",
            "path": _create_gpkg(
                qgis_inst,
                tmp_path / "s6_pure_noise.gpkg",
                geom_type="polygon",
                fields=[
                    ("fid_num", "int"),
                    ("admin_code", "str"),
                    ("row_seq", "int"),
                    ("status_const", "str"),
                    ("null_col", "str"),
                    ("zip_str", "str"),
                    ("memo", "str"),
                ],
                rows=[
                    (
                        _poly_wkt(i),
                        [
                            1000 + i,
                            f"010{i + 1}",
                            i + 1,
                            "active",
                            None,
                            f"0210{i}",
                            f"备注说明记录{i + 1}",
                        ],
                    )
                    for i in range(10)
                ],
            ),
            "request": "专题分级设色",
            "expected_top1": None,
            "ground_truth_forbidden": {
                "fid",
                "fid_num",
                "admin_code",
                "row_seq",
                "status_const",
                "null_col",
                "zip_str",
            },
        },
    ]

    total_fields = 0
    ground_truth_forbidden_total = 0
    profile_forbidden_total = 0
    top3_gt_forbidden_picks = 0
    top3_role_forbidden_picks = 0
    style_gt_forbidden_hits = 0
    top3_total_slots = 0
    style_candidates_total = 0
    top1_intent_hits = 0
    explicit_intent_scenarios = 0
    report_rows: list[dict[str, Any]] = []

    def _style_referenced_fields(style_obj: dict[str, Any]) -> set[str]:
        refs: set[str] = set()
        for key in ("field", "weight_field"):
            val = style_obj.get(key)
            if isinstance(val, str) and val:
                refs.add(val)
        for val in style_obj.get("fields") or []:
            if isinstance(val, str) and val:
                refs.add(val)
        return refs

    for sc in scenarios:
        res = tools["inspect_layer"].fn(
            path=str(sc["path"]), field_profile="full", request=sc["request"]
        )
        assert res["ok"] is True, res
        fp_fields = {f["name"]: f for f in res["field_profile"]["fields"]}
        total_fields += len(fp_fields)

        gt_forbidden: set[str] = set(sc["ground_truth_forbidden"])
        assert gt_forbidden <= set(fp_fields), (
            f"{sc['name']} missing ground-truth forbidden fields: "
            f"{gt_forbidden - set(fp_fields)}"
        )
        ground_truth_forbidden_total += len(gt_forbidden)

        profile_forbidden = {
            name for name, meta in fp_fields.items() if meta["role"] in _FORBIDDEN_ROLES
        }
        profile_forbidden_total += len(profile_forbidden)

        all_recs = res["style_suggestions"]["recommended_fields"]
        top3 = all_recs[:3]
        top3_total_slots += len(top3)
        gt_bad_top3 = [item["field"] for item in top3 if item["field"] in gt_forbidden]
        role_bad_top3 = [
            item["field"]
            for item in top3
            if item["field"] in profile_forbidden
            or item.get("role") in _FORBIDDEN_ROLES
        ]
        top3_gt_forbidden_picks += len(gt_bad_top3)
        top3_role_forbidden_picks += len(role_bad_top3)
        assert not [
            item["field"] for item in all_recs if item["field"] in gt_forbidden
        ], f"{sc['name']} recommended ground-truth forbidden field: {all_recs}"

        styles = res["style_suggestions"]["styles"]
        assert styles, f"Expected fallback or thematic style for {sc['name']}"
        style_candidates_total += len(styles)
        style_bad_hits = [
            ref
            for entry in styles
            for ref in sorted(_style_referenced_fields(entry.get("style") or {}))
            if ref in gt_forbidden or ref in profile_forbidden
        ]
        style_gt_forbidden_hits += len(style_bad_hits)

        if sc["expected_top1"] is not None:
            explicit_intent_scenarios += 1
            if top3 and top3[0]["field"] == sc["expected_top1"]:
                top1_intent_hits += 1

        if sc["name"] == "s6_polygon_pure_noise":
            assert top3 == [], f"Pure noise scenario mis-recommended: {top3}"
        else:
            assert top3, f"Expected recommendations for {sc['name']}"

        # Also confirm top recommended style executes cleanly in style_layer
        qml_path = tmp_path / f"{sc['name']}.qml"
        styled = tools["style_layer"].fn(
            input_path=str(sc["path"]),
            style=styles[0]["style"],
            style_path=str(qml_path),
        )
        assert styled["ok"] is True, f"{sc['name']} style_layer failed: {styled}"

        report_rows.append(
            {
                "scenario": sc["name"],
                "fields": len(fp_fields),
                "gt_forbidden": len(gt_forbidden),
                "profile_forbidden": len(profile_forbidden),
                "top3": [r["field"] for r in top3],
                "top3_bad_picks": gt_bad_top3,
                "style_bad_hits": style_bad_hits,
            }
        )

    assert len(scenarios) == 6
    assert top3_gt_forbidden_picks == 0, f"GT forbidden Top-3 picks: {report_rows}"
    assert top3_role_forbidden_picks == 0, f"Role forbidden Top-3 picks: {report_rows}"
    assert style_gt_forbidden_hits == 0, f"Style forbidden hits: {report_rows}"
    assert top1_intent_hits == explicit_intent_scenarios, report_rows
    assert backend.stray_stdout() == []
    print(
        json.dumps(
            {
                "scenarios": len(scenarios),
                "total_fields": total_fields,
                "ground_truth_forbidden_total": ground_truth_forbidden_total,
                "profile_forbidden_total": profile_forbidden_total,
                "top3_slots_evaluated": top3_total_slots,
                "style_candidates_evaluated": style_candidates_total,
                "top3_gt_misrecommendations": top3_gt_forbidden_picks,
                "top3_role_misrecommendations": top3_role_forbidden_picks,
                "style_forbidden_hits": style_gt_forbidden_hits,
                "top1_intent_hits": f"{top1_intent_hits}/{explicit_intent_scenarios}",
                "details": report_rows,
            },
            ensure_ascii=False,
        )
    )
