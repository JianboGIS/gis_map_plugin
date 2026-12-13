"""Focused contract/unit tests for the Phase 11.0 analysis delivery layer.

These tests run in the plain project virtualenv (no PyQGIS imports) and cover
the strict input contract, unit inference, pure statistics and style inference.
Real QGIS data paths are covered by ``test_phase11_delivery_integration.py``.
"""

from __future__ import annotations

import json

import pytest

from gismap_mcp.qgis_worker import analysis_delivery, analysis_qa


# ---------------------------------------------------------------------------
# Unit inference / formatting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "unit"),
    [
        ("area_ha", "公顷"),
        ("distance_km", "千米"),
        ("distance_m", "米"),
        ("gap_mm", "毫米"),
        ("temp_c", "摄氏度"),
        ("rate_pct", "%"),
        ("population", "人"),
        ("pop", "人"),
        ("school_count", "个"),
        ("name", None),
        ("population_total", None),
    ],
)
def test_infer_field_unit_only_uses_explicit_suffixes(name, unit):
    assert analysis_delivery.infer_field_unit(name) == unit


def test_analysis_qa_and_delivery_agree_on_field_units():
    for name in ("area_ha", "distance_km", "distance_m", "pop", "population", "name"):
        assert analysis_qa.infer_field_unit(name) == analysis_delivery.infer_field_unit(
            name
        )


def test_map_unit_symbol_and_area_unit():
    assert analysis_delivery.map_unit_symbol("meters") == "米"
    assert analysis_delivery.map_unit_symbol("degrees") == "度"
    assert analysis_delivery.map_unit_symbol("unknown-unit") is None
    assert analysis_delivery._area_unit_for("meters") == "平方米"
    assert analysis_delivery._area_unit_for("degrees") == "平方度"


def test_json_safe_drops_non_finite_numbers_and_handles_paths(tmp_path):
    payload = {
        "ok": float("nan"),
        "inf": float("inf"),
        "path": tmp_path,
        "nested": [1.5, None, True],
    }
    safe = analysis_delivery._json_safe(payload)
    assert safe == {
        "ok": None,
        "inf": None,
        "path": str(tmp_path),
        "nested": [1.5, None, True],
    }
    json.dumps(safe)  # must be strictly JSON serialisable


def test_fmt_number_keeps_large_measurements_readable():
    assert analysis_delivery._fmt_number(5250000.0) == "5,250,000"
    assert analysis_delivery._fmt_number(None) == "—"


# ---------------------------------------------------------------------------
# Contract validation
# ---------------------------------------------------------------------------


def _valid_plan(tmp_path):
    source = tmp_path / "input.geojson"
    source.write_text("{}", encoding="utf-8")
    return {
        "goal": "测试目标",
        "inputs": [str(source)],
        "crs": "EPSG:32649",
        "steps": [
            {"id": "s1", "action": "buffer_layer", "params": {"distance_m": 100}}
        ],
        "warnings": ["提示"],
    }


def _valid_results(tmp_path):
    result = tmp_path / "result.geojson"
    result.write_text("{}", encoding="utf-8")
    return [
        {
            "id": "s1",
            "action": "buffer_layer",
            "path": str(result),
            "metrics": {"feature_count": 1},
        }
    ]


def test_normalize_plan_accepts_contract_and_preserves_extra_keys(tmp_path):
    plan = _valid_plan(tmp_path)
    plan["language"] = "zh"
    normalized = analysis_delivery._normalize_plan(plan)
    assert normalized["goal"] == "测试目标"
    assert normalized["crs"] == "EPSG:32649"
    assert normalized["steps"][0]["id"] == "s1"
    assert normalized["language"] == "zh"
    assert normalized["warnings"] == ["提示"]


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda p: p.update(goal=""), "INVALID_PLAN"),
        (lambda p: p.update(inputs="not-a-list"), "INVALID_PLAN"),
        (lambda p: p.update(crs=""), "INVALID_PLAN"),
        (
            lambda p: p.update(
                steps=[{"id": "a", "action": "x"}, {"id": "a", "action": "y"}]
            ),
            "INVALID_PLAN",
        ),
        (
            lambda p: p.update(steps=[{"id": "a", "action": "x", "params": []}]),
            "INVALID_PLAN",
        ),
        (lambda p: p.update(warnings=[1, 2]), "INVALID_PLAN"),
    ],
)
def test_normalize_plan_rejects_invalid_contract(tmp_path, mutate, code):
    plan = _valid_plan(tmp_path)
    mutate(plan)
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._normalize_plan(plan)
    assert excinfo.value.code == code


def test_normalize_plan_rejects_relative_and_uri_inputs(tmp_path):
    plan = _valid_plan(tmp_path)
    plan["inputs"] = ["relative/data.geojson"]
    with pytest.raises(analysis_delivery.DeliveryError):
        analysis_delivery._normalize_plan(plan)

    plan = _valid_plan(tmp_path)
    plan["inputs"] = ["F:/Work/memory:/x"]
    with pytest.raises(analysis_delivery.DeliveryError):
        analysis_delivery._normalize_plan(plan)


def test_normalize_results_orders_and_marks_primary(tmp_path):
    results = _valid_results(tmp_path)
    second = tmp_path / "result2.geojson"
    second.write_text("{}", encoding="utf-8")
    results.append({"id": "s2", "action": "clip_layer", "path": str(second)})
    normalized = analysis_delivery._normalize_results(results)
    assert [item["id"] for item in normalized] == ["s1", "s2"]
    assert normalized[0]["primary"] is False
    assert normalized[-1]["primary"] is True


@pytest.mark.parametrize(
    "bad_path",
    ["relative/result.geojson", "memory:/tmp/result", "https://example.com/data.geojson"],
)
def test_normalize_results_rejects_uri_and_relative_paths(tmp_path, bad_path):
    results = _valid_results(tmp_path)
    results[0]["path"] = bad_path
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._normalize_results(results)
    assert excinfo.value.code == "INVALID_PATH"


def test_normalize_results_rejects_duplicate_ids(tmp_path):
    results = _valid_results(tmp_path) * 2
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._normalize_results(results)
    assert excinfo.value.code == "INVALID_RESULTS"


def test_output_dir_must_be_existing_absolute_directory(tmp_path):
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._validate_output_dir("relative/output")
    assert excinfo.value.code == "INVALID_OUTPUT_DIR"

    missing = tmp_path / "missing"
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._validate_output_dir(str(missing))
    assert excinfo.value.code == "OUTPUT_DIR_NOT_FOUND"

    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery._validate_output_dir(str(file_path))
    assert excinfo.value.code == "INVALID_OUTPUT_DIR"


def test_delivery_refuses_to_overwrite_existing_artifacts(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "analysis_report.md").write_text("old", encoding="utf-8")
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery.deliver_analysis(
            output_dir=str(out_dir),
            plan=_valid_plan(tmp_path),
            results=_valid_results(tmp_path),
            make_map=False,
        )
    assert excinfo.value.code == "OUTPUT_EXISTS"


def test_make_map_must_be_boolean(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(analysis_delivery.DeliveryError) as excinfo:
        analysis_delivery.deliver_analysis(
            output_dir=str(out_dir),
            plan=_valid_plan(tmp_path),
            results=_valid_results(tmp_path),
            make_map="yes",  # type: ignore[arg-type]
        )
    assert excinfo.value.code == "INVALID_PARAMETER"


# ---------------------------------------------------------------------------
# Pure statistics and style inference
# ---------------------------------------------------------------------------


def test_streaming_median_matches_sorted_median():
    for values in ([1.0], [1.0, 3.0], [5.0, 1.0, 3.0, 9.0], list(range(101))):
        median = analysis_qa.StreamingMedian()
        for value in values:
            median.add(float(value))
        expected = sorted(values)
        middle = len(expected) // 2
        target = (
            expected[middle]
            if len(expected) % 2
            else (expected[middle - 1] + expected[middle]) / 2
        )
        assert median.value() == pytest.approx(target)


def test_number_accumulator_matches_manual_statistics():
    accumulator = analysis_qa.NumberAccumulator()
    for value in (2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0):
        accumulator.add(value)
    accumulator.add(float("nan"))
    accumulator.add("not-a-number")
    result = accumulator.result()
    assert result["count"] == 8
    assert result["mean"] == pytest.approx(5.0)
    assert result["min"] == 2.0 and result["max"] == 9.0
    assert result["median"] == pytest.approx(4.5)
    assert result["std_dev"] == pytest.approx(2.0)


def test_infer_style_uses_measured_fields_only():
    numeric = analysis_delivery._infer_style(
        {
            "layer_type": "vector",
            "fields": [
                {"name": "name", "kind": "categorical", "distinct": 3},
                {
                    "name": "area_ha",
                    "kind": "numeric",
                    "statistics": {"count": 3, "min": 1.0, "max": 9.0},
                },
            ],
        }
    )
    assert numeric == {
        "renderer": "graduated",
        "field": "area_ha",
        "classes": 5,
        "mode": "jenks",
        "palette": "crameri_batlow",
    }

    categorical = analysis_delivery._infer_style(
        {
            "layer_type": "vector",
            "fields": [{"name": "zone", "kind": "categorical", "distinct": 4}],
        }
    )
    assert categorical["renderer"] == "categorized"
    assert categorical["field"] == "zone"

    raster = analysis_delivery._infer_style(
        {
            "layer_type": "raster",
            "bands": [{"statistics": {"count": 10, "min": 0.0, "max": 1.0}}],
        }
    )
    assert raster["renderer"] == "singleband_pseudocolor"
    assert raster["band"] == 1

    assert (
        analysis_delivery._infer_style({"layer_type": "vector", "fields": []}) is None
    )


def test_quality_verdict_aggregates_checks(tmp_path):
    checks = [
        analysis_delivery._check("a", "pass", "ok", requires_review=False),
        analysis_delivery._check("b", "warning", "careful", requires_review=False),
    ]
    quality = analysis_delivery._build_quality(
        checks, tmp_path / "audit.json", tmp_path / "report.md", []
    )
    assert quality["verdict"] == "pass_with_warnings"
    assert quality["ok"] is True

    checks.append(
        analysis_delivery._check("c", "warning", "review", requires_review=True)
    )
    quality = analysis_delivery._build_quality(
        checks, tmp_path / "audit.json", tmp_path / "report.md", []
    )
    assert quality["verdict"] == "review_required"
    assert quality["review_required"] is True

    checks.append(analysis_delivery._check("d", "error", "bad", requires_review=True))
    quality = analysis_delivery._build_quality(
        checks, tmp_path / "audit.json", tmp_path / "report.md", []
    )
    assert quality["verdict"] == "fail"
    assert quality["ok"] is False
    assert quality["counts"] == {"checks": 4, "passed": 1, "warnings": 2, "errors": 1}
