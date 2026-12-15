"""Real PyQGIS integration tests for field_semantics.profile_layer."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qgis_installation():
    try:
        inst = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if inst.python_executable is None:
        pytest.skip("QGIS Python executable is not available")
    return inst


def _run_pyqgis(qgis_installation, script: str, tmp_path: Path) -> dict:
    env = qgis_installation.build_env()
    src_dir = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    env["PYTHONUTF8"] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"

    runner_script = tmp_path / "run_probe.py"
    runner_script.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        [str(qgis_installation.python_executable), str(runner_script)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    return json.loads(proc.stdout)


def test_real_pyqgis_memory_layer_and_aliases(qgis_installation, tmp_path):
    script = """
import json
from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDate
from gismap_mcp.qgis_worker.field_semantics import profile_layer

app = QgsApplication([], False)
app.initQgis()

vl = QgsVectorLayer(
    "Point?crs=EPSG:4326"
    "&field=ORIG_FID:integer"
    "&field=adcode:integer"
    "&field=rkmd:double"
    "&field=zjz_pct:double"
    "&field=num_txt:string"
    "&field=dem_rms:double"
    "&field=AREA:double"
    "&field=AREA_M2:double"
    "&field=grid:double"
    "&field=flag:boolean"
    "&field=obs_date:date",
    "probe",
    "memory",
)
vl.setFieldAlias(2, "人口密度(人/km²)")
vl.setFieldAlias(3, "增长率(%)")

rows = [
    [1, 430102, 420.5, -3.2, "0012", 0.4, 0.001, 1200.0, 1.1, True, QDate(2026, 1, 1)],
    [2, 430103, 510.2, 0.0, "0034", 0.5, 0.002, 2400.0, 2.2, False, QDate(2026, 1, 2)],
    [3, 430104, float("nan"), 4.5, "0056", 0.2, 0.003, 3600.0, 3.3, True,
     QDate(2026, 1, 3)],
    [4, 430105, float("inf"), 6.1, None, 0.3, 0.004, 4800.0, 4.4, False,
     QDate(2026, 1, 4)],
]
feats = []
for idx, attrs in enumerate(rows):
    f = QgsFeature(vl.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(112.9 + idx * 0.1, 28.2)))
    f.setAttributes(attrs)
    feats.append(f)
vl.dataProvider().addFeatures(feats)

seen_no_geom = []
orig_get_features = vl.getFeatures
def _spy_get_features(req=None):
    if req is not None:
        seen_no_geom.append(bool(req.flags() & QgsFeatureRequest.NoGeometry))
    return orig_get_features(req) if req is not None else orig_get_features()
vl.getFeatures = _spy_get_features

prof = profile_layer(vl)
prof["_no_geom_used"] = seen_no_geom
print(json.dumps(prof, ensure_ascii=False, allow_nan=False))
vl = None
app.exitQgis()
"""
    prof = _run_pyqgis(qgis_installation, script, tmp_path)
    assert prof["_no_geom_used"] == [True]
    assert prof["scan"] == "full"
    assert prof["rows_scanned"] == 4
    assert prof["feature_count"] == 4
    assert prof["crs"]["is_geographic"] is True

    by_name = {f["name"]: f for f in prof["fields"]}
    assert by_name["ORIG_FID"]["role"] == "identifier"
    assert by_name["adcode"]["role"] == "code"
    assert by_name["rkmd"]["role"] == "density"
    assert by_name["rkmd"]["alias"] == "人口密度(人/km²)"
    assert by_name["rkmd"]["nan_count"] == 1
    assert by_name["rkmd"]["inf_count"] == 1
    assert by_name["rkmd"]["min"] == 420.5 and by_name["rkmd"]["max"] == 510.2
    assert by_name["zjz_pct"]["role"] == "change"
    assert by_name["num_txt"]["role"] == "numeric_text"
    assert by_name["num_txt"]["numeric"] is False
    assert by_name["num_txt"]["eligible"] is False
    assert by_name["num_txt"]["leading_zero_risk"] is True
    assert by_name["num_txt"]["null_count"] == 1
    assert by_name["dem_rms"]["role"] == "error"
    assert by_name["AREA"]["role"] == "geographic_measure"
    assert by_name["AREA"]["eligible"] is False
    assert by_name["AREA_M2"]["role"] == "total"
    assert by_name["AREA_M2"]["eligible"] is True
    assert by_name["grid"]["role"] == "continuous"
    assert by_name["grid"]["eligible"] is True
    assert by_name["flag"]["role"] == "category"
    assert by_name["flag"]["numeric"] is False
    assert by_name["flag"]["eligible"] is False
    assert by_name["obs_date"]["numeric"] is False


def test_real_pyqgis_shapefile_and_large_gpkg_sampling(qgis_installation, tmp_path):
    setup_script = f"""
import json
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QMetaType
from gismap_mcp.qgis_worker.field_semantics import profile_layer
from gismap_mcp.qgis_worker.loader import load_layer

app = QgsApplication([], False)
app.initQgis()

shp_path = {str(tmp_path / "sample.shp")!r}
fields = QgsFields()
fields.append(QgsField("FNODE_", QMetaType.Type.Int))
fields.append(QgsField("dlbm", QMetaType.Type.QString))
fields.append(QgsField("dbf_num", QMetaType.Type.QString))
fields.append(QgsField("LENGTH", QMetaType.Type.Double))
fields.append(QgsField("LENGTH_M", QMetaType.Type.Double))
fields.append(QgsField("valid", QMetaType.Type.Int))

opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "ESRI Shapefile"
opts.fileEncoding = "UTF-8"
writer = QgsVectorFileWriter.create(
    shp_path,
    fields,
    QgsWkbTypes.Point,
    QgsCoordinateReferenceSystem("EPSG:4326"),
    QgsProject.instance().transformContext(),
    opts,
)
for i in range(4):
    f = QgsFeature(fields)
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(113.0 + i * 0.01, 28.0)))
    f.setAttributes(
        [i + 1, f"010{{i}}", f"00{{i + 1}}", 0.01 * (i + 1), 100.0 * (i + 1), i % 2]
    )
    writer.addFeature(f)
del writer

gpkg_path = {str(tmp_path / "large.gpkg")!r}
gfields = QgsFields()
gfields.append(QgsField("const_col", QMetaType.Type.Int))
gfields.append(QgsField("tail_shift", QMetaType.Type.Int))
gfields.append(QgsField("pop_total", QMetaType.Type.Double))
gopts = QgsVectorFileWriter.SaveVectorOptions()
gopts.driverName = "GPKG"
gwriter = QgsVectorFileWriter.create(
    gpkg_path,
    gfields,
    QgsWkbTypes.Point,
    QgsCoordinateReferenceSystem("EPSG:4526"),
    QgsProject.instance().transformContext(),
    gopts,
)
for i in range(5600):
    f = QgsFeature(gfields)
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(500000.0 + i, 3100000.0)))
    f.setAttributes([42, 1 if i < 4500 else 2, 1000.0 + i * 0.5])
    gwriter.addFeature(f)
del gwriter

loaded_shp = load_layer(shp_path)
loaded_gpkg = load_layer(gpkg_path)
shp_prof = profile_layer(loaded_shp.layer)
gpkg_prof = profile_layer(loaded_gpkg.layer)
payload = {{"shp": shp_prof, "gpkg": gpkg_prof}}
print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
loaded_shp = None
loaded_gpkg = None
app.exitQgis()
"""
    res = _run_pyqgis(qgis_installation, setup_script, tmp_path)
    shp_before = hashlib.sha256((tmp_path / "sample.dbf").read_bytes()).hexdigest()

    shp_f = {f["name"]: f for f in res["shp"]["fields"]}
    assert shp_f["FNODE_"]["role"] == "identifier"
    assert shp_f["dlbm"]["role"] == "code"
    assert shp_f["dlbm"]["leading_zero_risk"] is True
    assert shp_f["dbf_num"]["role"] == "numeric_text"
    assert shp_f["dbf_num"]["leading_zero_risk"] is True
    assert shp_f["LENGTH"]["role"] == "geographic_measure"
    assert shp_f["LENGTH"]["eligible"] is False
    assert shp_f["LENGTH_M"]["role"] == "continuous"
    assert shp_f["LENGTH_M"]["unit"] == "m"
    assert shp_f["LENGTH_M"]["eligible"] is True
    assert shp_f["valid"]["role"] == "category"

    gpkg_prof = res["gpkg"]
    assert gpkg_prof["scan"] == "sample"
    assert gpkg_prof["feature_count"] == 5600
    assert gpkg_prof["rows_scanned"] < 5600
    gpkg_f = {f["name"]: f for f in gpkg_prof["fields"]}
    assert gpkg_f["const_col"]["role"] != "constant"
    assert gpkg_f["const_col"]["eligible"] is False
    assert gpkg_f["tail_shift"]["distinct"] == 2
    assert gpkg_f["pop_total"]["role"] == "total"
    assert gpkg_f["pop_total"]["eligible"] is True

    shp_after = hashlib.sha256((tmp_path / "sample.dbf").read_bytes()).hexdigest()
    assert shp_before == shp_after
