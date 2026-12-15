"""Unit tests for smart inspect_layer plumbing, validation, compaction and safety."""

from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from gismap_mcp.backends.base import QGISBackend
from gismap_mcp.qgis_worker import inspect as inspect_mod
from gismap_mcp.qgis_worker import runner, workflow
from gismap_mcp.qgis_worker.loader import LoadedLayer
from gismap_mcp.qgis_worker.processing_inputs import ProcessingError
from gismap_mcp.server import create_server


class _FakeBackend(QGISBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(
        self, action: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        payload = dict(params or {})
        self.calls.append((action, payload))
        return {
            "path": payload.get("path"),
            "layer_type": "vector",
            "feature_count": 3,
            "sample_rows": [],
        }

    def close(self) -> None:
        pass


class _DummyField:
    def __init__(self, name: str, type_name: str = "Real") -> None:
        self._name = name
        self._type_name = type_name

    def name(self) -> str:
        return self._name

    def typeName(self) -> str:
        return self._type_name

    def type(self) -> int:
        return 6 if self._type_name == "Real" else 10

    def length(self) -> int:
        return 10

    def precision(self) -> int:
        return 2 if self._type_name == "Real" else 0

    def alias(self) -> str:
        return ""


class _DummyLayer:
    def __init__(
        self, name: str = "demo", fields: list[_DummyField] | None = None
    ) -> None:
        self._name = name
        self._fields = fields or [_DummyField("pop"), _DummyField("id", "Integer")]

    def name(self) -> str:
        return self._name

    def fields(self):
        return self._fields


def _tool(server, name: str):
    return server._tool_manager.get_tool(name)


def _sample_profile(
    *, field_count: int = 4, scan: str = "full", rows: int = 50
) -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    for idx in range(field_count):
        if idx == 0:
            fields.append(
                {
                    "name": "id",
                    "role": "identifier",
                    "numeric": True,
                    "eligible": False,
                    "min": 1,
                    "max": rows,
                    "distinct": rows,
                    "null_count": 0,
                    "unit": None,
                    "reasons": ["唯一标识符字段"],
                    "warnings": [],
                    "samples": ["secret_id_1", "secret_id_2"],
                }
            )
        elif idx == field_count - 1:
            fields.append(
                {
                    "name": "pop_density",
                    "role": "density",
                    "numeric": True,
                    "eligible": True,
                    "min": 12.5,
                    "max": 980.4,
                    "distinct": 2048 if rows >= 2048 else rows,
                    "distinct_capped": rows >= 2048,
                    "null_count": 0,
                    "unit": "人/km²",
                    "reasons": [
                        "密度指标适合分级设色",
                        "连续正值",
                        "额外第三条理由",
                    ],
                    "warnings": [
                        "偏态分布",
                        "存在高值区",
                        "额外第三条警告",
                    ],
                    "extra_histogram": [1, 2, 3],
                    "examples": [12.5, 45.2],
                }
            )
        else:
            fields.append(
                {
                    "name": f"metric_{idx}",
                    "role": "continuous",
                    "numeric": True,
                    "eligible": True,
                    "min": 0.0,
                    "max": float(idx * 10),
                    "distinct": 10,
                    "distinct_capped": False,
                    "null_count": 0,
                    "unit": None,
                    "reasons": ["连续数值"],
                    "warnings": [],
                }
            )
    return {
        "scan": scan,
        "rows_scanned": rows,
        "feature_count": rows,
        "sampling": {
            "strategy": "strided" if scan == "sample" else "full",
            "distinct_cap": 2048,
            "precision": "sampled" if scan == "sample" else "exact",
        },
        "warnings": (
            ["大表已采用全表等距代表抽样，统计量为抽样估计值"]
            if scan == "sample"
            else []
        ),
        "fields": fields,
    }


def _sample_suggestions(geometry: str, request: str = "") -> dict[str, Any]:
    return {
        "recommended_fields": [
            {
                "field": "pop_density",
                "role": "density",
                "confidence": 0.92,
                "why": f"适配{geometry}图层的密度分级",
            }
        ],
        "ignored_fields": [
            {"field": "id", "reason": "主键标识符不参与制图分级"}
        ],
        "warnings": [f"request={request}"] if request else [],
        "styles": [
            {
                "style": {
                    "renderer": "graduated",
                    "field": "pop_density",
                    "mode": "jenks",
                    "classes": 5,
                    "palette": "viridis",
                },
                "why": "推荐连续密度分级设色",
                "confidence": 0.92,
            }
        ],
    }


@contextmanager
def _mock_inspect_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    *,
    layer_type: str = "vector",
    geometry_class: str = "Polygon",
    field_count: int = 4,
    track_calls: list[tuple[str, Any]] | None = None,
):
    calls = track_calls if track_calls is not None else []
    dummy_layer = _DummyLayer()

    def _fake_load(path: str) -> LoadedLayer:
        return LoadedLayer(
            layer=dummy_layer,
            path=Path(path),
            layer_type=layer_type,
            source_uri=path,
            encoding="UTF-8",
        )

    def _fake_vector(layer, sample_limit, include_invalid, source_path=None):
        rows = (
            []
            if sample_limit == 0
            else [{"fid": 1, "attributes": {"id": 1, "pop_density": 12.5}}]
        )
        return {
            "geometry_type": geometry_class,
            "geometry_class": geometry_class,
            "has_z": False,
            "has_m": False,
            "is_single_type": True,
            "feature_count": 50,
            "fields": [{"name": "id"}, {"name": "pop_density"}],
            "field_count": 2,
            "sample_rows": rows[:sample_limit],
            "bbox": {
                "min_x": 0.0,
                "min_y": 0.0,
                "max_x": 1.0,
                "max_y": 1.0,
                "crs_authid": "EPSG:4326",
                "is_empty": False,
            },
            "bbox_list": [0.0, 0.0, 1.0, 1.0],
            "crs": {
                "authid": "EPSG:4326",
                "description": "WGS 84",
                "is_geographic": True,
                "wkt": "",
                "valid": True,
            },
            "provider": "ogr",
            "encoding": "UTF-8",
            "invalid_geometry_count": 0 if include_invalid else None,
        }

    def _fake_raster(layer):
        return {
            "band_count": 1,
            "dimensions": {"width": 10, "height": 10},
            "bands": [
                {
                    "index": 1,
                    "data_type": "Float32",
                    "no_data_value": None,
                    "statistics": None,
                }
            ],
            "pixel_size": {"x": 1.0, "y": 1.0},
            "bbox": {
                "min_x": 0.0,
                "min_y": 0.0,
                "max_x": 10.0,
                "max_y": 10.0,
                "crs_authid": "EPSG:4326",
                "is_empty": False,
            },
            "bbox_list": [0.0, 0.0, 10.0, 10.0],
            "crs": {
                "authid": "EPSG:4326",
                "description": "WGS 84",
                "is_geographic": True,
                "wkt": "",
                "valid": True,
            },
            "provider": "gdal",
            "invalid_geometry_count": None,
            "sample_rows": [],
        }

    fake_semantics = types.ModuleType("gismap_mcp.qgis_worker.field_semantics")

    def _profile_layer(layer, *, mode="auto"):
        calls.append(("profile_layer", mode))
        scan = "sample" if mode == "sample" else "full"
        rows = 10 if scan == "sample" else 50
        return _sample_profile(field_count=field_count, scan=scan, rows=rows)

    fake_semantics.profile_layer = _profile_layer  # type: ignore[attr-defined]

    fake_prediction = types.ModuleType("gismap_mcp.qgis_worker.style_prediction")

    def _predict_styles(profile, geometry, request=""):
        calls.append(("predict_styles", geometry, request))
        return _sample_suggestions(geometry, request=request)

    fake_prediction.predict_styles = _predict_styles  # type: ignore[attr-defined]

    monkeypatch.setattr(inspect_mod, "load_layer", _fake_load)
    monkeypatch.setattr(inspect_mod, "_inspect_vector", _fake_vector)
    monkeypatch.setattr(inspect_mod, "_inspect_raster", _fake_raster)
    monkeypatch.setitem(
        sys.modules, "gismap_mcp.qgis_worker.field_semantics", fake_semantics
    )
    monkeypatch.setitem(
        sys.modules, "gismap_mcp.qgis_worker.style_prediction", fake_prediction
    )
    yield calls


# ---------------------------------------------------------------------------
# Server boundary & legacy request shape tests
# ---------------------------------------------------------------------------


def test_server_keeps_17_tools_and_legacy_request_shape_by_default(tmp_path):
    backend = _FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    try:
        assert len(server._tool_manager.list_tools()) == 17
        data = tmp_path / "layer.geojson"
        data.write_text("{}", encoding="utf-8")

        res = _tool(server, "inspect_layer").fn(path=str(data), sample_limit=99)
        assert res["ok"] is True
        assert backend.calls == [
            (
                "inspect_layer",
                {
                    "path": str(data.resolve()),
                    "sample_limit": 5,
                    "include_invalid_geometry_count": True,
                },
            )
        ]

        # Explicit default field_profile="auto" also preserves legacy request shape
        backend.calls.clear()
        _tool(server, "inspect_layer").fn(path=str(data), field_profile="AUTO")
        assert backend.calls == [
            (
                "inspect_layer",
                {
                    "path": str(data.resolve()),
                    "sample_limit": 5,
                    "include_invalid_geometry_count": True,
                },
            )
        ]
    finally:
        backend.close()


def test_server_forwards_explicit_field_profile_and_request(tmp_path):
    backend = _FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    try:
        data = tmp_path / "layer.geojson"
        data.write_text("{}", encoding="utf-8")
        res = _tool(server, "inspect_layer").fn(
            path=str(data),
            sample_limit=0,
            field_profile="full",
            request="按人口密度分级设色",
        )
        assert res["ok"] is True
        assert backend.calls == [
            (
                "inspect_layer",
                {
                    "path": str(data.resolve()),
                    "sample_limit": 0,
                    "include_invalid_geometry_count": True,
                    "field_profile": "full",
                    "request": "按人口密度分级设色",
                },
            )
        ]
    finally:
        backend.close()


@pytest.mark.parametrize("bad_mode", [None, "", "bad", "summary", True, 123, ["auto"]])
def test_server_rejects_invalid_field_profile_without_backend_call(tmp_path, bad_mode):
    backend = _FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    try:
        data = tmp_path / "layer.geojson"
        data.write_text("{}", encoding="utf-8")
        res = _tool(server, "inspect_layer").fn(
            path=str(data), field_profile=bad_mode  # type: ignore[arg-type]
        )
        assert res["ok"] is False
        assert res["error"]["code"] == "INVALID_PARAMETER"
        assert backend.calls == []
    finally:
        backend.close()


@pytest.mark.parametrize("bad_request", [123, True, ["a"], {"x": 1}])
def test_server_rejects_non_string_request_without_backend_call(tmp_path, bad_request):
    backend = _FakeBackend()
    server = create_server(backend_factory=lambda: backend)
    try:
        data = tmp_path / "layer.geojson"
        data.write_text("{}", encoding="utf-8")
        res = _tool(server, "inspect_layer").fn(
            path=str(data), request=bad_request  # type: ignore[arg-type]
        )
        assert res["ok"] is False
        assert res["error"]["code"] == "INVALID_PARAMETER"
        assert backend.calls == []
    finally:
        backend.close()


# ---------------------------------------------------------------------------
# Worker inspect_dataset / inspect_from_params / compaction / safety tests
# ---------------------------------------------------------------------------


def test_internal_inspect_dataset_defaults_to_none_avoiding_duplicate_diagnostics(
    monkeypatch, tmp_path
):
    data = tmp_path / "in.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch) as calls:
        result = inspect_mod.inspect_dataset(str(data), sample_limit=0)
    assert calls == []
    assert "field_profile" not in result
    assert "style_suggestions" not in result
    assert result["sample_rows"] == []


def test_auto_mode_returns_compact_profile_and_truncates_wide_tables(
    monkeypatch, tmp_path
):
    data = tmp_path / "wide.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, field_count=24) as calls:
        result = inspect_mod.inspect_from_params(
            {"path": str(data), "request": "人口密度"}
        )
    assert calls == [
        ("profile_layer", "auto"),
        ("predict_styles", "polygon", "人口密度"),
    ]
    fp = result["field_profile"]
    assert fp["mode"] == "auto"
    assert fp["scan"] == "full"
    assert fp["rows_scanned"] == 50
    assert fp["feature_count"] == 50
    assert fp["field_count"] == 24
    assert fp["returned_field_count"] == inspect_mod.MAX_COMPACT_FIELDS
    assert fp["truncated"] is True
    assert fp["omitted_field_count"] == 24 - inspect_mod.MAX_COMPACT_FIELDS
    assert "field_profile='full'" in fp["truncation_note"]
    # High-priority thematic field appears even when positioned last in a wide table
    names = [f["name"] for f in fp["fields"]]
    assert "pop_density" in names
    assert "id" not in names
    pop_entry = next(f for f in fp["fields"] if f["name"] == "pop_density")
    assert "extra_histogram" not in pop_entry
    assert len(pop_entry["reasons"]) == 2
    assert len(pop_entry["warnings"]) == 2
    recs = result["style_suggestions"]["recommended_fields"]
    assert recs[0]["field"] == "pop_density"


def test_full_mode_returns_complete_untruncated_profile(monkeypatch, tmp_path):
    data = tmp_path / "wide.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, field_count=24) as calls:
        result = inspect_mod.inspect_from_params(
            {"path": str(data), "field_profile": "full"}
        )
    assert calls == [
        ("profile_layer", "full"),
        ("predict_styles", "polygon", ""),
    ]
    fp = result["field_profile"]
    assert fp["mode"] == "full"
    assert fp["truncated"] is False
    assert len(fp["fields"]) == 24
    pop_entry = next(f for f in fp["fields"] if f["name"] == "pop_density")
    assert pop_entry["extra_histogram"] == [1, 2, 3]
    assert len(pop_entry["reasons"]) == 3


def test_sample_mode_and_none_mode_behavior(monkeypatch, tmp_path):
    data = tmp_path / "pts.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, geometry_class="Point") as calls:
        sample_res = inspect_mod.inspect_from_params(
            {"path": str(data), "field_profile": "sample"}
        )
        none_res = inspect_mod.inspect_from_params(
            {"path": str(data), "field_profile": "none"}
        )
    assert calls == [
        ("profile_layer", "sample"),
        ("predict_styles", "point", ""),
    ]
    assert sample_res["field_profile"]["scan"] == "sample"
    assert sample_res["field_profile"]["precision"] == "sampled"
    assert sample_res["field_profile"]["sampling"]["distinct_cap"] == 2048
    assert sample_res["field_profile"]["rows_scanned"] == 10
    assert sample_res["field_profile"]["warnings"] == [
        "大表已采用全表等距代表抽样，统计量为抽样估计值"
    ]
    assert "field_profile" not in none_res
    assert "style_suggestions" not in none_res


def test_wide_100_column_table_caps_suggestions_and_keeps_key_stats(
    monkeypatch, tmp_path
):
    data = tmp_path / "wide100.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, field_count=105):
        # Build a dense 105-field profile & suggestions payload
        raw_profile = _sample_profile(field_count=105, scan="sample", rows=2500)
        raw_profile["feature_count"] = 6000
        raw_suggestions = {
            "recommended_fields": [
                {
                    "field": "pop_density",
                    "role": "density",
                    "confidence": 0.95,
                    "why": "首选密度字段",
                },
                *[
                    {
                        "field": f"metric_{i}",
                        "role": "continuous",
                        "confidence": 0.7 - i * 0.002,
                        "why": "连续数值",
                    }
                    for i in range(1, 35)
                ],
            ],
            "ignored_fields": [
                {"field": f"ignored_{i}", "reason": "编码忽略"} for i in range(40)
            ],
            "warnings": [
                *[f"字段 'numtxt_{i}' 为数字文本（numeric_text）" for i in range(25)],
                "当前几何类型为 polygon，热力图仅适用于 point 点图层。",
                "图层存在抽样偏差风险，请谨慎解读极值。",
            ],
            "styles": [
                {
                    "style": {"renderer": "graduated", "field": "pop_density"},
                    "why": "首选样式",
                    "confidence": 0.95,
                },
                *[
                    {
                        "style": {"renderer": "graduated", "field": f"metric_{i}"},
                        "why": "备选样式",
                        "confidence": 0.7 - i * 0.002,
                    }
                    for i in range(1, 35)
                ],
            ],
        }
        fake_sem = sys.modules["gismap_mcp.qgis_worker.field_semantics"]
        fake_pred = sys.modules["gismap_mcp.qgis_worker.style_prediction"]
        monkeypatch.setattr(
            fake_sem, "profile_layer", lambda layer, mode="auto": raw_profile
        )
        monkeypatch.setattr(
            fake_pred, "predict_styles", lambda prof, geom, request="": raw_suggestions
        )

        auto_res = inspect_mod.inspect_from_params({"path": str(data)})
        full_res = inspect_mod.inspect_from_params(
            {"path": str(data), "field_profile": "full"}
        )

    fp = auto_res["field_profile"]
    assert fp["field_count"] == 105
    assert fp["returned_field_count"] == inspect_mod.MAX_COMPACT_FIELDS
    assert fp["precision"] == "sampled"
    assert fp["sampling"]["distinct_cap"] == 2048
    assert fp["warnings"] == ["大表已采用全表等距代表抽样，统计量为抽样估计值"]
    pop_fp = next(f for f in fp["fields"] if f["name"] == "pop_density")
    assert pop_fp["distinct"] == 2048
    assert pop_fp["distinct_capped"] is True

    sug = auto_res["style_suggestions"]
    assert sug["truncated"] is True
    assert sug["counts"] == {
        "recommended_fields": 35,
        "styles": 35,
        "ignored_fields": 40,
        "warnings": 27,
    }
    assert sug["returned_counts"] == {
        "recommended_fields": inspect_mod.MAX_COMPACT_RECOMMENDED,
        "styles": inspect_mod.MAX_COMPACT_STYLES,
        "ignored_fields": inspect_mod.MAX_COMPACT_IGNORED,
        "warnings": inspect_mod.MAX_COMPACT_WARNINGS,
    }
    assert sug["styles"][0]["style"]["field"] == "pop_density"
    assert "当前几何类型为 polygon，热力图仅适用于 point 点图层。" in sug["warnings"]
    assert "图层存在抽样偏差风险，请谨慎解读极值。" in sug["warnings"]
    assert "field_profile='full'" in sug["truncation_note"]

    # full mode preserves every item without truncation
    assert full_res["field_profile"]["truncated"] is False
    assert len(full_res["field_profile"]["fields"]) == 105
    assert full_res["style_suggestions"]["truncated"] is False
    assert len(full_res["style_suggestions"]["recommended_fields"]) == 35
    assert len(full_res["style_suggestions"]["styles"]) == 35
    assert len(full_res["style_suggestions"]["ignored_fields"]) == 40
    assert len(full_res["style_suggestions"]["warnings"]) == 27


def test_geometryless_vector_skips_style_prediction_gracefully(monkeypatch, tmp_path):
    csv_path = tmp_path / "table.csv"
    csv_path.write_text("id,val\n1,10\n", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, geometry_class="No Geometry") as calls:
        res = inspect_mod.inspect_from_params({"path": str(csv_path)})
    assert calls == [("profile_layer", "auto")]
    assert res["style_suggestions"]["styles"] == []
    assert res["style_suggestions"]["warnings"]


def test_sample_limit_zero_leaks_no_raw_sample_values(monkeypatch, tmp_path):
    data = tmp_path / "secret.geojson"
    data.write_text("{}", encoding="utf-8")
    with _mock_inspect_pipeline(monkeypatch, field_count=4):
        res_auto = inspect_mod.inspect_from_params(
            {"path": str(data), "sample_limit": 0, "field_profile": "auto"}
        )
        res_full = inspect_mod.inspect_from_params(
            {"path": str(data), "sample_limit": 0, "field_profile": "full"}
        )
    assert res_auto["sample_rows"] == []
    assert res_full["sample_rows"] == []
    for res in (res_auto, res_full):
        serialized = str(res)
        assert "secret_id_1" not in serialized
        for fld in res["field_profile"]["fields"]:
            assert "samples" not in fld
            assert "examples" not in fld


def test_raster_keeps_legacy_behavior_across_all_valid_modes(monkeypatch, tmp_path):
    tif = tmp_path / "dem.tif"
    tif.write_bytes(b"II*\x00")
    with _mock_inspect_pipeline(monkeypatch, layer_type="raster") as calls:
        for mode in ("auto", "sample", "full", "none"):
            res = inspect_mod.inspect_from_params(
                {"path": str(tif), "field_profile": mode}
            )
            assert res["layer_type"] == "raster"
            assert "field_profile" not in res
            assert "style_suggestions" not in res
    assert calls == []


# ---------------------------------------------------------------------------
# Runner and workflow parity tests
# ---------------------------------------------------------------------------


def test_runner_and_workflow_inspect_layer_are_identical(monkeypatch, tmp_path):
    data = tmp_path / "lines.geojson"
    data.write_text("{}", encoding="utf-8")
    params = {
        "path": str(data),
        "sample_limit": 2,
        "field_profile": "sample",
        "request": "道路等级",
    }
    with _mock_inspect_pipeline(monkeypatch, geometry_class="Line"):
        direct = runner._dispatch(None, "inspect_layer", params)  # type: ignore[arg-type]
        via_handler = workflow._default_handler("inspect_layer", params)
        via_wf = workflow.run_workflow(
            {"steps": [{"id": "inspect", "action": "inspect_layer", "params": params}]}
        )
        via_batch = workflow.run_batch(
            {"action": "inspect_layer", "items": [params]}
        )
    assert direct == via_handler
    assert via_wf["steps"]["inspect"]["result"] == direct
    assert via_batch["results"][0] == direct


def test_workflow_rejects_invalid_field_profile_during_dag_validation(tmp_path):
    data = tmp_path / "x.geojson"
    data.write_text("{}", encoding="utf-8")
    with pytest.raises(ProcessingError) as excinfo:
        workflow.run_workflow(
            {
                "steps": [
                    {
                        "id": "bad_inspect",
                        "action": "inspect_layer",
                        "params": {"path": str(data), "field_profile": "invalid"},
                    }
                ]
            },
            executor=lambda a, p: {},
        )
    assert excinfo.value.code == "INVALID_PARAMETER"


def test_workflow_prevents_mem_only_upstream_when_inspect_layer_consumes_it():
    steps = [
        {"id": "buf", "action": "buffer_layer", "persist": False, "params": {}},
        {
            "id": "ins",
            "action": "inspect_layer",
            "params": {"path": "$buf.output_path"},
        },
    ]
    assert workflow._can_stay_in_memory(steps[0], steps) is False
