"""Phase 11.0 delivery integration tests on real synthetic QGIS datasets.

Each test writes a synthetic local dataset with the plain project virtualenv,
then runs ``deliver_analysis`` in a real offscreen QGIS Python subprocess and
asserts on the returned QA, the Chinese Markdown report, the JSON audit and the
real PNG/PDF/QGZ map artifacts.

No input is modified and no path outside the fresh delivery directory is
written by the delivery layer.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNNER = Path(__file__).with_name("test_phase11_delivery_qgis.py")

CRS = "EPSG:32649"
PRJ_WKT = (
    'PROJCS["WGS_1984_UTM_Zone_49N",GEOGCS["GCS_WGS_1984",'
    'DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
    'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000],'
    'PARAMETER["False_Northing",0],PARAMETER["Central_Meridian",111],'
    'PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0],UNIT["Meter",1]]'
)


# ---------------------------------------------------------------------------
# Synthetic data helpers
# ---------------------------------------------------------------------------


def _box(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]],
    }


def _feature(properties: dict, geometry: dict | None, crs: str = CRS) -> dict:
    return {"type": "Feature", "properties": properties, "geometry": geometry}


def _write_geojson(path: Path, features: list[dict], crs: str = CRS) -> Path:
    document = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": features,
    }
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def _polygon_features() -> list[dict]:
    return [
        _feature(
            {"name": "甲区", "area_ha": 12.5, "pop": 1200, "note": "a"},
            _box(500000, 3000000, 501000, 3001000),
        ),
        _feature(
            {"name": "乙区", "area_ha": 20.0, "pop": 800, "note": None},
            _box(501000, 3000000, 502500, 3001500),
        ),
        _feature(
            {"name": "丙区", "area_ha": None, "pop": 300, "note": "c"},
            _box(502500, 3000000, 503500, 3002000),
        ),
    ]


def _write_asc(path: Path, rows: list[list[str]], *, nodata: int = -9999) -> Path:
    width = len(rows[0])
    height = len(rows)
    lines = [
        f"ncols {width}",
        f"nrows {height}",
        "xllcorner 500000",
        "yllcorner 3000000",
        "cellsize 500",
        f"NODATA_value {nodata}",
    ]
    lines.extend(" ".join(row) for row in rows)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    path.with_suffix(".prj").write_text(PRJ_WKT, encoding="ascii")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _snapshot(root: Path) -> set[Path]:
    return {path for path in root.rglob("*")}


# ---------------------------------------------------------------------------
# QGIS subprocess harness
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qgis_installation():
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")
    return installation


def _deliver(installation, base: Path, request: dict) -> dict:
    harness = base / "harness"
    harness.mkdir(exist_ok=True)
    request_path = harness / "request.json"
    result_path = harness / "result.json"
    request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    if result_path.exists():
        result_path.unlink()
    env = installation.build_env(extra_pythonpath=[PROJECT_ROOT / "src"])
    completed = subprocess.run(
        [
            str(installation.python_executable),
            str(RUNNER),
            str(request_path),
            str(result_path),
        ],
        env=env,
        cwd=str(base),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    assert completed.returncode == 0, (
        "QGIS delivery subprocess failed\n"
        f"stdout tail:\n{completed.stdout[-4000:]}\n"
        f"stderr tail:\n{completed.stderr[-4000:]}"
    )
    assert result_path.is_file(), (
        f"delivery did not write a result file\n{completed.stderr[-2000:]}"
    )
    return json.loads(result_path.read_text(encoding="utf-8"))


def _checks_by_id(qa: dict) -> dict[str, dict]:
    return {check["id"]: check for check in qa["checks"]}


def _result_by_id(payload: dict, result_id: str) -> dict:
    for info in payload["quality"]["results"]:
        if info["id"] == result_id:
            return info
    raise AssertionError(f"result {result_id!r} missing from QA payload")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_real_vector_delivery_writes_report_audit_and_publication_map(
    qgis_installation, tmp_path
):
    out_dir = tmp_path / "fresh_output"
    out_dir.mkdir()
    source = _write_geojson(tmp_path / "source_polygons.geojson", _polygon_features())
    result_dataset = shutil.copyfile(source, out_dir / "buffer_result.geojson")
    source_hash = _sha256(source)
    result_hash = _sha256(result_dataset)

    plan = {
        "goal": "缓冲区分析交付验收",
        "inputs": [str(source)],
        "crs": CRS,
        "steps": [
            {"id": "buffer", "action": "buffer_layer", "params": {"distance_m": 500}}
        ],
        "warnings": ["缓冲区距离单位按调用方声明为米"],
    }
    results = [
        {
            "id": "buffer",
            "action": "buffer_layer",
            "path": str(result_dataset),
            "metrics": {"feature_count": 3, "distance_m": 500},
        }
    ]
    harness = tmp_path / "harness"
    harness.mkdir(exist_ok=True)
    before = _snapshot(tmp_path)

    payload = _deliver(
        qgis_installation,
        tmp_path,
        {
            "output_dir": str(out_dir),
            "plan": plan,
            "results": results,
            "make_map": True,
        },
    )

    assert set(payload) == {
        "quality",
        "summary",
        "report_path",
        "map",
        "review_required",
    }
    assert payload["review_required"] is False
    assert payload["quality"]["ok"] is True
    assert payload["quality"]["verdict"] == "pass_with_warnings"
    assert payload["quality"]["counts"]["errors"] == 0

    info = _result_by_id(payload, "buffer")
    assert info["readable"] is True
    assert info["layer_type"] == "vector"
    assert info["feature_count"] == 3
    assert info["crs"]["authid"] == CRS
    assert info["geometry"]["invalid"] == 0
    assert info["geometry"]["total_area"] == pytest.approx(5_250_000.0)
    fields = {field["name"]: field for field in info["fields"]}
    assert fields["area_ha"]["unit"] == "公顷"
    assert fields["area_ha"]["null_count"] == 1
    assert fields["area_ha"]["statistics"]["mean"] == pytest.approx(16.25)
    assert fields["area_ha"]["statistics"]["median"] == pytest.approx(16.25)
    assert fields["pop"]["unit"] == "人"
    assert fields["name"]["distinct"] == 3
    assert fields["name"]["top_values"][0]["value"] in {"甲区", "乙区", "丙区"}

    checks = _checks_by_id(payload["quality"])
    assert checks["vector_geometry"]["status"] == "pass"
    assert checks["crs_target_consistency"]["status"] == "pass"
    assert checks["metrics_consistency"]["status"] == "pass"
    assert checks["input_output_overlap"]["status"] == "pass"

    report_path = Path(payload["report_path"])
    assert report_path == out_dir / "analysis_report.md"
    report = report_path.read_text(encoding="utf-8")
    assert "## 1. 研究目标" in report
    assert "缓冲区分析交付验收" in report
    assert "公顷" in report and "平方米" in report
    assert "总体标准差" in report
    assert "## 8. 可复现性" in report
    assert "SHA-256" in report
    assert "None" not in report

    audit_path = out_dir / "analysis_audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["schema_version"] == "11.0"
    assert audit["quality"]["verdict"] == payload["quality"]["verdict"]
    provenance = audit["provenance"]
    assert len(provenance["plan_fingerprint_sha256"]) == 64
    assert len(provenance["results_fingerprint_sha256"]) == 64
    input_entries = {Path(entry["path"]): entry for entry in provenance["inputs"]}
    output_entries = {Path(entry["path"]): entry for entry in provenance["outputs"]}
    assert input_entries[source.resolve()]["sha256"] == source_hash
    assert output_entries[result_dataset.resolve()]["sha256"] == result_hash

    map_report = payload["map"]
    assert map_report is not None
    assert map_report["ok"] is True
    assert map_report["layout_ok"] is True
    assert map_report["review_required"] is False
    for key in ("project_path", "qpt_path", "png_path", "pdf_path"):
        artifact = Path(map_report[key])
        assert artifact.is_file() and artifact.stat().st_size > 0
    assert map_report["project_metadata"]["has_layout"] is True
    png_path = Path(map_report["png_path"])
    pdf_path = Path(map_report["pdf_path"])
    width, height = _png_size(png_path)
    assert abs(width - 2480) <= 3 and abs(height - 3507) <= 3
    assert pdf_path.read_bytes()[:4] == b"%PDF"
    with zipfile.ZipFile(map_report["project_path"]) as archive:
        qgs_names = [
            name for name in archive.namelist() if name.lower().endswith(".qgs")
        ]
        assert qgs_names, "editable .qgz has no project XML"
        project_xml = archive.read(qgs_names[0]).decode("utf-8", errors="replace")
    assert "<Layout" in project_xml
    assert str(source) not in project_xml  # saved with relative datasource paths

    # Non-destructive guarantees: input untouched; no writes outside out_dir.
    assert _sha256(source) == source_hash
    after = _snapshot(tmp_path)
    new_paths = {path for path in after - before if harness not in path.parents}
    assert new_paths, "delivery wrote nothing?"
    for path in new_paths:
        assert out_dir in path.parents or path == out_dir


def test_real_vector_empty_and_invalid_results_are_flagged_but_good_result_survives(
    qgis_installation, tmp_path
):
    out_dir = tmp_path / "fresh_output"
    out_dir.mkdir()
    good_source = _write_geojson(tmp_path / "good.geojson", _polygon_features())
    good = shutil.copyfile(good_source, out_dir / "good_result.geojson")
    empty = _write_geojson(tmp_path / "empty.geojson", [])
    bowtie = _write_geojson(
        tmp_path / "bowtie.geojson",
        [
            _feature(
                {"name": "自相交"},
                {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [500000, 3000000],
                            [501000, 3001000],
                            [501000, 3000000],
                            [500000, 3001000],
                            [500000, 3000000],
                        ]
                    ],
                },
            )
        ],
    )
    plan = {
        "goal": "空结果与无效几何质量检查",
        "inputs": [str(good_source), str(empty), str(bowtie)],
        "crs": CRS,
        "steps": [
            {"id": "good", "action": "buffer_layer", "params": {}},
            {"id": "empty", "action": "clip_layer", "params": {}},
            {"id": "bowtie", "action": "overlay_layers", "params": {}},
        ],
        "warnings": [],
    }
    results = [
        {"id": "good", "action": "buffer_layer", "path": str(good)},
        {"id": "empty", "action": "clip_layer", "path": str(empty)},
        {"id": "bowtie", "action": "overlay_layers", "path": str(bowtie)},
    ]

    payload = _deliver(
        qgis_installation,
        tmp_path,
        {
            "output_dir": str(out_dir),
            "plan": plan,
            "results": results,
            "make_map": False,
        },
    )

    assert payload["map"] is None
    assert payload["quality"]["verdict"] == "fail"
    assert payload["review_required"] is True
    good_qa = _result_by_id(payload, "good")
    empty_qa = _result_by_id(payload, "empty")
    bowtie_qa = _result_by_id(payload, "bowtie")
    assert good_qa["feature_count"] == 3
    assert good_qa["geometry"]["invalid"] == 0
    assert empty_qa["readable"] is True
    assert empty_qa["feature_count"] == 0
    assert empty_qa["geometry"]["invalid"] == 0
    assert any(
        check["id"] == "vector_feature_count" and check["status"] == "error"
        for check in empty_qa["checks"]
    )
    assert bowtie_qa["readable"] is True
    assert bowtie_qa["geometry"]["invalid"] == 1
    assert any(
        check["id"] == "vector_geometry" and check["status"] == "error"
        for check in bowtie_qa["checks"]
    )

    report = Path(payload["report_path"]).read_text(encoding="utf-8")
    assert "0 个要素" in report
    assert "无效几何 1 个" in report
    assert "未通过" in report
    assert "good" in report and "empty" in report and "bowtie" in report


def test_real_raster_delivery_measures_cells_and_exports_publication_map(
    qgis_installation, tmp_path
):
    out_dir = tmp_path / "fresh_output"
    out_dir.mkdir()
    rows = [[str(1 + column + row) for column in range(10)] for row in range(10)]
    source = _write_asc(tmp_path / "surface.asc", rows)
    result_dataset = out_dir / "surface_result.asc"
    shutil.copyfile(source, result_dataset)
    shutil.copyfile(source.with_suffix(".prj"), result_dataset.with_suffix(".prj"))

    plan = {
        "goal": "栅格表面统计交付验收",
        "inputs": [str(source)],
        "crs": CRS,
        "steps": [
            {"id": "surface", "action": "run_qgis_algorithm", "params": {}}
        ],
        "warnings": [],
    }
    results = [
        {
            "id": "surface",
            "action": "run_qgis_algorithm",
            "path": str(result_dataset),
            "metrics": {"valid_cells": 100, "band_count": 1},
        }
    ]
    payload = _deliver(
        qgis_installation,
        tmp_path,
        {
            "output_dir": str(out_dir),
            "plan": plan,
            "results": results,
            "make_map": True,
        },
    )

    assert payload["review_required"] is False
    assert payload["quality"]["verdict"] == "pass"
    info = _result_by_id(payload, "surface")
    assert info["layer_type"] == "raster"
    assert info["width"] == 10 and info["height"] == 10
    assert info["band_count"] == 1
    assert info["valid_cells"] == 100
    assert info["valid_fraction"] == pytest.approx(1.0)
    assert info["read_probe"]["ok"] is True
    band = info["bands"][0]
    assert band["statistics"]["min"] == pytest.approx(1.0)
    assert band["statistics"]["max"] == pytest.approx(19.0)
    assert band["statistics"]["mean"] == pytest.approx(10.0)
    assert _checks_by_id(payload["quality"])["metrics_consistency"]["status"] == "pass"

    report = Path(payload["report_path"]).read_text(encoding="utf-8")
    assert "波段统计" in report
    assert "有效像元" in report
    assert "Float64" in report

    map_report = payload["map"]
    assert map_report is not None and map_report["ok"] is True
    assert map_report["layout_ok"] is True
    for key in ("project_path", "qpt_path", "png_path", "pdf_path"):
        artifact = Path(map_report[key])
        assert artifact.is_file() and artifact.stat().st_size > 0
    width, height = _png_size(Path(map_report["png_path"]))
    assert abs(width - 2480) <= 3 and abs(height - 3507) <= 3
    assert Path(map_report["pdf_path"]).read_bytes()[:4] == b"%PDF"


def test_real_missing_dataset_and_all_nodata_raster_are_explicit_failures(
    qgis_installation, tmp_path
):
    out_dir = tmp_path / "fresh_output"
    out_dir.mkdir()
    nodata = _write_asc(
        tmp_path / "all_nodata.asc", [["-9999"] * 4 for _ in range(4)]
    )
    nodata_result = out_dir / "all_nodata_result.asc"
    shutil.copyfile(nodata, nodata_result)
    shutil.copyfile(nodata.with_suffix(".prj"), nodata_result.with_suffix(".prj"))
    missing = out_dir / "missing_result.tif"

    plan = {
        "goal": "失败结果显式报告",
        "inputs": [str(nodata)],
        "crs": CRS,
        "steps": [
            {"id": "missing", "action": "run_qgis_algorithm", "params": {}},
            {"id": "nodata", "action": "run_qgis_algorithm", "params": {}},
        ],
        "warnings": [],
    }
    results = [
        {"id": "nodata", "action": "run_qgis_algorithm", "path": str(nodata_result)},
        {"id": "missing", "action": "run_qgis_algorithm", "path": str(missing)},
    ]
    payload = _deliver(
        qgis_installation,
        tmp_path,
        {
            "output_dir": str(out_dir),
            "plan": plan,
            "results": results,
            "make_map": True,
        },
    )

    assert payload["quality"]["verdict"] == "fail"
    assert payload["review_required"] is True
    missing_qa = _result_by_id(payload, "missing")
    assert missing_qa["primary"] is True
    assert missing_qa["path_exists"] is False
    assert missing_qa["readable"] is False
    assert any(
        check["id"] == "dataset_exists" and check["status"] == "error"
        for check in missing_qa["checks"]
    )
    nodata_qa = _result_by_id(payload, "nodata")
    assert nodata_qa["readable"] is True
    assert nodata_qa["valid_cells"] == 0
    assert any(
        check["id"] == "raster_valid_cells" and check["status"] == "error"
        for check in nodata_qa["checks"]
    )
    map_report = payload["map"]
    assert map_report is not None
    assert map_report["requested"] is True
    assert map_report["ok"] is False
    assert map_report["png_path"] is None
    assert map_report["error"]["type"] == "PRIMARY_UNREADABLE"
    assert map_report["problems"]
    report = Path(payload["report_path"]).read_text(encoding="utf-8")
    assert "数据集不存在" in report
    assert "有效像元数为 0" in report
    assert "未通过" in report


def test_real_crs_and_metric_mismatches_are_flagged(qgis_installation, tmp_path):
    out_dir = tmp_path / "fresh_output"
    out_dir.mkdir()
    result_dataset = shutil.copyfile(
        _write_geojson(tmp_path / "mismatch.geojson", _polygon_features()),
        out_dir / "mismatch_result.geojson",
    )
    plan = {
        "goal": "坐标系与指标一致性检查",
        "inputs": [str(tmp_path / "mismatch.geojson")],
        "crs": "EPSG:4326",
        "steps": [{"id": "step", "action": "buffer_layer", "params": {}}],
        "warnings": [],
    }
    results = [
        {
            "id": "step",
            "action": "buffer_layer",
            "path": str(result_dataset),
            "metrics": {"feature_count": 99},
        }
    ]
    payload = _deliver(
        qgis_installation,
        tmp_path,
        {
            "output_dir": str(out_dir),
            "plan": plan,
            "results": results,
            "make_map": False,
        },
    )

    checks = _checks_by_id(payload["quality"])
    assert checks["crs_target_consistency"]["status"] == "error"
    assert checks["crs_target_consistency"]["requires_review"] is True
    assert checks["metrics_consistency"]["status"] == "warning"
    assert checks["metrics_consistency"]["requires_review"] is True
    assert payload["quality"]["verdict"] == "fail"
    assert payload["review_required"] is True
    info = _result_by_id(payload, "step")
    assert info["feature_count"] == 3  # measured, not the claimed 99
    report = Path(payload["report_path"]).read_text(encoding="utf-8")
    assert "EPSG:4326" in report
    assert "实测 3" in report
