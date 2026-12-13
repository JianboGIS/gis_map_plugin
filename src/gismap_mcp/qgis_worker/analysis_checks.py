"""Analysis quality checks on measured datasets."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def _vector_checks(
    result_id: str,
    info: Mapping[str, Any],
    checks: list[dict[str, Any]],
    referenced_fields: set[str],
) -> None:
    crs = info.get("crs") or {}
    if not crs.get("valid"):
        checks.append(
            _check(
                "vector_crs",
                "error",
                "矢量结果缺少有效坐标系，无法确认空间参考。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "vector_crs",
                "pass",
                f"坐标系为 {crs.get('authid') or crs.get('description') or '未知'}。",
                requires_review=False,
                result_id=result_id,
            )
        )

    count = int(info.get("feature_count") or 0)
    if count <= 0:
        checks.append(
            _check(
                "vector_feature_count",
                "error",
                "矢量结果包含 0 个要素，属于空结果。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "vector_feature_count",
                "pass",
                f"矢量结果包含 {count} 个要素。",
                requires_review=False,
                result_id=result_id,
            )
        )

    geometry = info.get("geometry") or {}
    null_count = int(geometry.get("null") or 0)
    empty_count = int(geometry.get("empty") or 0)
    invalid_count = int(geometry.get("invalid") or 0)
    if null_count or empty_count or invalid_count:
        message = (
            f"几何检查发现空值 {null_count} 个、空几何 {empty_count} 个、"
            f"无效几何 {invalid_count} 个。"
        )
        checks.append(
            _check(
                "vector_geometry",
                "error",
                message,
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "vector_geometry",
                "pass",
                f"已检查 {count} 个要素，未发现空值、空几何或无效几何。",
                requires_review=False,
                result_id=result_id,
            )
        )

    _field_checks(info, referenced_fields, checks, result_id)


def _raster_checks(
    result_id: str, info: Mapping[str, Any], checks: list[dict[str, Any]]
) -> None:
    crs = info.get("crs") or {}
    if not crs.get("valid"):
        checks.append(
            _check(
                "raster_crs",
                "error",
                "栅格结果缺少有效坐标系，无法确认空间参考。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "raster_crs",
                "pass",
                f"坐标系为 {crs.get('authid') or crs.get('description') or '未知'}。",
                requires_review=False,
                result_id=result_id,
            )
        )
    band_count = int(info.get("band_count") or 0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    if band_count <= 0 or width <= 0 or height <= 0:
        checks.append(
            _check(
                "raster_dimensions",
                "error",
                f"栅格尺寸或波段无效（{width}×{height}，{band_count} 波段）。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "raster_dimensions",
                "pass",
                f"栅格尺寸 {width}×{height}，{band_count} 个波段。",
                requires_review=False,
                result_id=result_id,
            )
        )
    _cell_checks(info, checks, result_id)


def _cross_checks(
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    result_qa: Sequence[Mapping[str, Any]],
    planned_actions: Mapping[str, str],
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    result_ids = [str(result["id"]) for result in results]
    missing = [step_id for step_id in planned_actions if step_id not in result_ids]
    extra = [result_id for result_id in result_ids if result_id not in planned_actions]
    if missing:
        checks.append(
            _check(
                "plan_step_coverage",
                "warning",
                "以下计划步骤没有对应的成功结果：" + "、".join(missing) + "。",
                requires_review=True,
            )
        )
    else:
        checks.append(
            _check(
                "plan_step_coverage",
                "pass",
                "所有计划步骤均有对应的结果记录。",
                requires_review=False,
            )
        )
    if extra:
        checks.append(
            _check(
                "result_step_coverage",
                "warning",
                "以下结果在计划中没有对应步骤：" + "、".join(extra) + "。",
                requires_review=True,
            )
        )

    seen_paths: dict[str, str] = {}
    duplicates: list[str] = []
    for result in results:
        key = str(Path(str(result["path"])).resolve()).lower()
        if key in seen_paths:
            duplicates.append(f"{seen_paths[key]} 与 {result['id']}")
        else:
            seen_paths[key] = str(result["id"])
    if duplicates:
        checks.append(
            _check(
                "output_paths_unique",
                "error",
                "多个结果指向同一输出数据集：" + "；".join(duplicates) + "。",
                requires_review=True,
            )
        )
    else:
        checks.append(
            _check(
                "output_paths_unique",
                "pass",
                "各结果输出数据集路径互不重复。",
                requires_review=False,
            )
        )

    _target_crs_checks(plan, results, result_qa, checks)

    input_keys = {
        str(Path(str(item)).resolve()).lower()
        for item in plan.get("inputs") or []
    }
    overlaps = [
        result["id"]
        for result in results
        if str(Path(str(result["path"])).resolve()).lower() in input_keys
    ]
    if overlaps:
        checks.append(
            _check(
                "input_output_overlap",
                "error",
                "结果写回了输入数据集："
                + "、".join(overlaps)
                + "（违反非破坏性处理原则）。",
                requires_review=True,
            )
        )
    else:
        checks.append(
            _check(
                "input_output_overlap",
                "pass",
                "结果未覆盖任何输入数据集。",
                requires_review=False,
            )
        )
    return checks


# ---------------------------------------------------------------------------
# Metrics consistency
# ---------------------------------------------------------------------------


def _metrics_checks(
    result_id: str, info: Mapping[str, Any], checks: list[dict[str, Any]]
) -> None:
    metrics = info.get("metrics")
    if not isinstance(metrics, Mapping):
        return
    comparisons = {
        "feature_count": info.get("feature_count"),
        "valid_cells": info.get("valid_cells"),
        "band_count": info.get("band_count"),
        "width": info.get("width"),
        "height": info.get("height"),
    }
    mismatched: list[str] = []
    for key, measured in comparisons.items():
        if key not in metrics or measured is None:
            continue
        claimed = metrics.get(key)
        if isinstance(claimed, Mapping):
            claimed = claimed.get("value")
        try:
            claimed_number = float(claimed)
        except (TypeError, ValueError):
            mismatched.append(f"{key}（声明 {claimed!r}，实测 {measured}）")
            continue
        if not math.isfinite(claimed_number) or int(claimed_number) != int(measured):
            mismatched.append(f"{key}（声明 {claimed!r}，实测 {measured}）")
    if mismatched:
        checks.append(
            _check(
                "metrics_consistency",
                "warning",
                "步骤指标与实测输出不一致：" + "；".join(mismatched) + "。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "metrics_consistency",
                "pass",
                "步骤指标与实测输出一致或无可核对指标。",
                requires_review=False,
                result_id=result_id,
            )
        )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalize_authid(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().upper().replace(" ", "")


def _check(
    check_id: str,
    status: str,
    message: str,
    *,
    requires_review: bool,
    result_id: str | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "status": status,
        "message": message,
        "requires_review": bool(requires_review),
        "result_id": result_id,
    }


def _field_checks(info, referenced_fields, checks, result_id):
    relevant_nulls: list[str] = []
    all_null: list[str] = []
    for field in info.get("fields") or []:
        name = str(field.get("name"))
        nulls = int(field.get("null_count") or 0)
        total = nulls + int(field.get("count") or 0)
        if total and nulls == total:
            all_null.append(name)
            continue
        if nulls and (name in referenced_fields or nulls / total >= 0.5):
            relevant_nulls.append(f"{name}（{nulls}/{total}）")
    if all_null:
        checks.append(
            _check(
                "vector_all_null_fields",
                "warning",
                "以下字段全部为空：" + "、".join(all_null) + "。",
                requires_review=False,
                result_id=result_id,
            )
        )
    if relevant_nulls:
        checks.append(
            _check(
                "vector_relevant_nulls",
                "warning",
                "以下相关字段存在空值：" + "、".join(relevant_nulls) + "。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "vector_relevant_nulls",
                "pass",
                "相关字段未发现需要复核的空值模式。",
                requires_review=False,
                result_id=result_id,
            )
        )


def _cell_checks(info, checks, result_id):
    valid = info.get("valid_cells")
    if valid is None:
        checks.append(
            _check(
                "raster_valid_cells",
                "warning",
                "无法读取第 1 波段有效像元统计，需人工确认栅格内容。",
                requires_review=True,
                result_id=result_id,
            )
        )
    elif int(valid) <= 0:
        checks.append(
            _check(
                "raster_valid_cells",
                "error",
                "第 1 波段有效像元数为 0，栅格内容为空或全部为 NoData。",
                requires_review=True,
                result_id=result_id,
            )
        )
    else:
        checks.append(
            _check(
                "raster_valid_cells",
                "pass",
                f"第 1 波段有效像元 {valid} 个（有效比例 "
                f"{info.get('valid_fraction')}）。",
                requires_review=False,
                result_id=result_id,
            )
        )
    probe = info.get("read_probe") or {}
    if probe.get("ok") is False:
        checks.append(
            _check(
                "raster_read_probe",
                "error",
                "GDAL 抽样读取栅格像元失败：" + str(probe.get("error") or "未知错误"),
                requires_review=True,
                result_id=result_id,
            )
        )
    elif probe.get("ok") is True:
        checks.append(
            _check(
                "raster_read_probe",
                "pass",
                "GDAL 抽样读取栅格像元成功。",
                requires_review=False,
                result_id=result_id,
            )
        )
    stats = (info.get("bands") or [{}])[0].get("statistics") or {}
    if stats.get("min") is None and info.get("valid_cells") not in (None, 0):
        checks.append(
            _check(
                "raster_statistics",
                "warning",
                "栅格有效像元存在，但最小值/最大值/均值统计不可用。",
                requires_review=False,
                result_id=result_id,
            )
        )


def _target_crs_checks(plan, results, result_qa, checks):
    target = _normalize_authid(plan.get("crs"))
    mismatched: list[str] = []
    unchecked: list[str] = []
    for result, info in zip(results, result_qa):
        if not info.get("readable"):
            unchecked.append(result["id"])
            continue
        actual = _normalize_authid((info.get("crs") or {}).get("authid"))
        if not actual or not target:
            unchecked.append(result["id"])
        elif actual != target:
            mismatched.append(f"{result['id']}（{actual}）")
    if mismatched:
        checks.append(
            _check(
                "crs_target_consistency",
                "error",
                f"结果坐标系与计划目标 {target} 不一致："
                + "、".join(mismatched)
                + "。",
                requires_review=True,
            )
        )
    elif unchecked:
        checks.append(
            _check(
                "crs_target_consistency",
                "warning",
                f"以下结果无法核对目标坐标系 {target}：" + "、".join(unchecked) + "。",
                requires_review=True,
            )
        )
    else:
        checks.append(
            _check(
                "crs_target_consistency",
                "pass",
                f"全部结果坐标系与计划目标 {target} 一致。",
                requires_review=False,
            )
        )
