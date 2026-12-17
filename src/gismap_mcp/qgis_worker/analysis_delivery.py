"""Phase 11.0 analysis delivery: quality assurance, Chinese report, audit, map.

``deliver_analysis`` is the shared interface between the Phase 11.0 analysis
engine (planning / execution) and this delivery layer.  It is called **inside
the PyQGIS worker after a workflow has actually executed**, never in the MCP
server process.  The module therefore keeps every QGIS import function-local:
the plain project virtualenv can import it for unit tests and static checks.

Contract (also documented in ``docs/guides/phase11-delivery.md``)::

    deliver_analysis(
        *,
        output_dir: str,          # fresh, existing, absolute output folder
        plan: dict,               # goal, inputs, crs, steps, warnings
        results: list[dict],      # ordered id/action/path[/metrics], last = primary
        make_map: bool = False,
    ) -> dict                     # quality, summary, report_path, map, review_required

All checks are measured from the actual output datasets with PyQGIS/GDAL.  No
value is invented: unavailable statistics are reported as ``null`` with the
reason, and units are only stated when they are declared by the caller or
encoded unambiguously in a field name or the layer CRS.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker import analysis_publication as _analysis_publication
from gismap_mcp.qgis_worker import analysis_report as _analysis_report
from gismap_mcp.qgis_worker.analysis_decisions import (
    finalize_decision_records,
    summarize_decision_bundle,
)
from gismap_mcp.qgis_worker.analysis_methods import (
    generate_methods_bundle,
    write_methods_bundle,
)
from gismap_mcp.qgis_worker.analysis_publication import _make_publication_map
from gismap_mcp.qgis_worker.analysis_report import (
    _VERDICT_LABELS,
    _fmt_number,
    _render_report,
)

# Preserve existing imports from this module.
MAP_DIRNAME = _analysis_publication.MAP_DIRNAME
MAP_PRESET = _analysis_publication.MAP_PRESET
MAP_STEM = _analysis_publication.MAP_STEM
_check = _analysis_publication._check
_cleanup_project = _analysis_publication._cleanup_project
_export_path = _analysis_publication._export_path
_infer_style = _analysis_publication._infer_style
_single_line = _analysis_publication._single_line
_AREA_UNIT_SYMBOLS = _analysis_report._AREA_UNIT_SYMBOLS
_MAP_UNIT_SYMBOLS = _analysis_report._MAP_UNIT_SYMBOLS
_MAX_REPORT_TEXT = _analysis_report._MAX_REPORT_TEXT
_UNIT_EXACT_NAMES = _analysis_report._UNIT_EXACT_NAMES
_UNIT_SUFFIXES = _analysis_report._UNIT_SUFFIXES
_area_unit_for = _analysis_report._area_unit_for
_as_finite_float = _analysis_report._as_finite_float
_flatten_metrics = _analysis_report._flatten_metrics
_fmt_bytes = _analysis_report._fmt_bytes
_md = _analysis_report._md
_metric_unit = _analysis_report._metric_unit
_status_label = _analysis_report._status_label
_truncate = _analysis_report._truncate
_yes_no = _analysis_report._yes_no
infer_field_unit = _analysis_report.infer_field_unit
map_unit_symbol = _analysis_report.map_unit_symbol

DELIVERY_SCHEMA_VERSION = "11.0"
REPORT_FILENAME = "analysis_report.md"
AUDIT_FILENAME = "analysis_audit.json"
WORKFLOW_MMD_FILENAME = "workflow.mmd"
METHODS_ZH_FILENAME = "methods_zh.md"
METHODS_EN_FILENAME = "methods_en.md"


_URI_MARKERS = ("://", "|", "memory:", "MEM::", "PG:")


class DeliveryError(RuntimeError):
    """Raised when the delivery contract itself is invalid.

    Dataset-level QA failures do not raise: they are recorded as quality
    errors so that successful analyses are still reported.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "DELIVERY_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Contract validation
# ---------------------------------------------------------------------------


def deliver_analysis(
    *,
    output_dir: str,
    plan: dict,
    results: list[dict],
    make_map: bool = False,
    execution_events: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """QA the executed results, then write a Chinese report, JSON audit and map.

    Parameters are validated strictly; dataset problems are reported through
    ``quality`` instead of aborting so that successful results are preserved.
    """

    if not isinstance(make_map, bool):
        raise DeliveryError(
            "make_map must be a boolean", code="INVALID_PARAMETER"
        )

    out_dir = _validate_output_dir(output_dir)
    normalized_plan = _normalize_plan(plan)
    normalized_results = _normalize_results(results)
    report_path = out_dir / REPORT_FILENAME
    audit_path = out_dir / AUDIT_FILENAME
    for target in (
        report_path,
        audit_path,
        out_dir / WORKFLOW_MMD_FILENAME,
        out_dir / METHODS_ZH_FILENAME,
        out_dir / METHODS_EN_FILENAME,
    ):
        if target.exists():
            raise DeliveryError(
                f"Refusing to overwrite an existing delivery artifact: {target}",
                code="OUTPUT_EXISTS",
                details={"path": str(target)},
            )

    started = datetime.now(timezone.utc)
    from gismap_mcp.qgis_worker.analysis_qa import qa_results  # local import

    qa = qa_results(normalized_plan, normalized_results)
    map_report = (
        _make_publication_map(out_dir, normalized_plan, normalized_results, qa)
        if make_map
        else None
    )
    checks = list(qa["checks"]) + (list(map_report["checks"]) if map_report else [])
    quality = _build_quality(checks, audit_path, report_path, qa["results"])
    summary = _build_summary(
        normalized_plan, normalized_results, qa, quality, map_report
    )
    _write_delivery_artifacts(
        out_dir=out_dir,
        report_path=report_path,
        audit_path=audit_path,
        started=started,
        normalized_plan=normalized_plan,
        normalized_results=normalized_results,
        qa=qa,
        quality=quality,
        summary=summary,
        map_report=map_report,
        execution_events=execution_events,
    )

    review_required = bool(quality["review_required"]) or bool(
        map_report is not None and map_report.get("review_required")
    )
    payload = _json_safe(
        {
            "quality": quality,
            "summary": summary,
            "report_path": str(report_path),
            "map": map_report,
            "review_required": review_required,
        }
    )
    assert isinstance(payload, dict)
    payload["review_required"] = review_required
    return payload


def _build_methods_audit_meta(
    methods_bundle: Mapping[str, Any],
) -> dict[str, Any]:
    val = methods_bundle.get("mermaid_validation") or {}
    return {
        "workflow_mmd": WORKFLOW_MMD_FILENAME,
        "methods_zh": METHODS_ZH_FILENAME,
        "methods_en": METHODS_EN_FILENAME,
        "patterns": methods_bundle.get("patterns"),
        "mermaid_validation": {
            "valid": bool(val.get("valid")),
            "direction": val.get("direction"),
            "node_count": val.get("node_count"),
            "edge_count": val.get("edge_count"),
        },
    }


def _write_delivery_artifacts(
    *,
    out_dir: Path,
    report_path: Path,
    audit_path: Path,
    started: datetime,
    normalized_plan: Mapping[str, Any],
    normalized_results: Sequence[Mapping[str, Any]],
    qa: Mapping[str, Any],
    quality: Mapping[str, Any],
    summary: dict[str, Any],
    map_report: Mapping[str, Any] | None,
    execution_events: Sequence[Mapping[str, Any]] | None,
) -> None:
    elapsed_seconds = round((datetime.now(timezone.utc) - started).total_seconds(), 3)
    provenance = _build_provenance(
        out_dir,
        normalized_plan,
        normalized_results,
        started,
        map_report,
        elapsed_seconds,
    )
    decision_records = finalize_decision_records(
        normalized_plan,
        execution_events=execution_events,
        results=normalized_results,
        qa=qa,
        map_report=map_report,
        mode="execute",
    )
    summary["decision_summary"] = summarize_decision_bundle(
        decision_records, audit_path=str(audit_path)
    )
    audit_plan = {
        k: v for k, v in normalized_plan.items() if k != "decision_records"
    }
    try:
        methods_bundle = generate_methods_bundle(
            plan=normalized_plan,
            decision_records=decision_records,
            execution_events=decision_records.get("execution_events"),
            results=normalized_results,
            qa=qa,
            map_report=map_report,
            provenance=provenance,
            output_dir=str(out_dir),
        )
        markdown = _render_report(
            normalized_plan,
            normalized_results,
            qa,
            quality,
            summary,
            map_report,
            provenance,
            decision_records=decision_records,
            methods_bundle=methods_bundle,
        )
    except Exception as exc:  # report formatting must not discard the QA work
        raise DeliveryError(
            f"Could not render the delivery report: {exc}",
            code="REPORT_RENDER_ERROR",
            details={"exception": exc.__class__.__name__},
        ) from exc
    audit = _json_safe(
        {
            "schema_version": DELIVERY_SCHEMA_VERSION,
            "kind": "gismap_analysis_audit",
            "generated_at_utc": started.isoformat(),
            "output_dir": str(out_dir),
            "plan": audit_plan,
            "results": normalized_results,
            "quality": quality,
            "summary": summary,
            "map": map_report,
            "provenance": provenance,
            "decision_records": decision_records,
            "methods_artifacts": _build_methods_audit_meta(methods_bundle),
            "report_path": str(report_path),
            "audit_path": str(audit_path),
        }
    )
    _write_new_text(report_path, markdown)
    _write_new_text(audit_path, json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    _write_new_text(out_dir / WORKFLOW_MMD_FILENAME, str(methods_bundle["mermaid"]))
    _write_new_text(out_dir / METHODS_ZH_FILENAME, str(methods_bundle["methods_zh"]))
    _write_new_text(out_dir / METHODS_EN_FILENAME, str(methods_bundle["methods_en"]))


def deliver_failure_methods(
    *,
    output_dir: str,
    failure_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Generate standalone bilingual Methods, Mermaid, and failure report."""
    out_dir = _validate_output_dir(output_dir)
    if not isinstance(failure_payload, Mapping):
        raise DeliveryError(
            "failure_payload must be an object", code="INVALID_PARAMETER"
        )
    bundle = generate_methods_bundle(failure_payload, output_dir=str(out_dir))
    try:
        written = write_methods_bundle(
            out_dir, bundle, include_failure_report=True
        )
    except FileExistsError as exc:
        raise DeliveryError(
            str(exc), code="OUTPUT_EXISTS"
        ) from exc
    return _json_safe(
        {
            "ok": True,
            "written": written,
            "patterns": bundle["patterns"],
            "mermaid_validation": bundle["mermaid_validation"],
        }
    )


def _validate_output_dir(output_dir: str) -> Path:
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise DeliveryError(
            "output_dir must be a non-empty absolute path string",
            code="INVALID_OUTPUT_DIR",
        )
    if "://" in output_dir or "|" in output_dir:
        raise DeliveryError(
            "output_dir must be a local filesystem path, not a dataset URI",
            code="INVALID_OUTPUT_DIR",
            details={"output_dir": output_dir},
        )
    path = Path(output_dir).expanduser()
    if not path.is_absolute():
        raise DeliveryError(
            "output_dir must be absolute", code="INVALID_OUTPUT_DIR",
            details={"output_dir": output_dir},
        )
    path = path.resolve()
    if not path.exists():
        raise DeliveryError(
            f"output_dir does not exist: {path}", code="OUTPUT_DIR_NOT_FOUND",
            details={"output_dir": str(path)},
        )
    if not path.is_dir():
        raise DeliveryError(
            f"output_dir is not a directory: {path}", code="INVALID_OUTPUT_DIR",
            details={"output_dir": str(path)},
        )
    return path


def _normalize_plan(plan: dict) -> dict:
    if not isinstance(plan, Mapping):
        raise DeliveryError("plan must be an object", code="INVALID_PLAN")
    goal = plan.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise DeliveryError(
            "plan.goal must be a non-empty string", code="INVALID_PLAN",
            details={"field": "goal"},
        )
    inputs_raw = plan.get("inputs")
    if not isinstance(inputs_raw, (list, tuple)):
        raise DeliveryError(
            "plan.inputs must be a list of absolute local paths",
            code="INVALID_PLAN", details={"field": "inputs"},
        )
    inputs = [
        _validate_local_path(item, "plan.inputs", require_file=False)
        for item in inputs_raw
    ]
    crs = plan.get("crs")
    if not isinstance(crs, str) or not crs.strip():
        raise DeliveryError(
            "plan.crs must be a target CRS authority id string",
            code="INVALID_PLAN", details={"field": "crs"},
        )
    steps_raw = plan.get("steps")
    if not isinstance(steps_raw, (list, tuple)):
        raise DeliveryError(
            "plan.steps must be a list", code="INVALID_PLAN", details={"field": "steps"}
        )
    steps: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(steps_raw):
        if not isinstance(raw, Mapping):
            raise DeliveryError(
                f"plan.steps[{index}] must be an object", code="INVALID_PLAN"
            )
        step_id = raw.get("id")
        if not isinstance(step_id, str) or not step_id.strip():
            raise DeliveryError(
                f"plan.steps[{index}].id must be a non-empty string",
                code="INVALID_PLAN",
            )
        step_id = step_id.strip()
        if step_id in seen:
            raise DeliveryError(
                f"Duplicate plan step id: {step_id}", code="INVALID_PLAN",
                details={"step_id": step_id},
            )
        seen.add(step_id)
        action = raw.get("action")
        if not isinstance(action, str) or not action.strip():
            raise DeliveryError(
                f"plan.steps[{index}].action must be a non-empty string",
                code="INVALID_PLAN", details={"step_id": step_id},
            )
        params = raw.get("params")
        if params is None:
            params = {}
        if not isinstance(params, Mapping):
            raise DeliveryError(
                f"plan.steps[{index}].params must be an object",
                code="INVALID_PLAN", details={"step_id": step_id},
            )
        steps.append(
            {
                "id": step_id,
                "action": action.strip(),
                "params": _json_safe(dict(params)),
            }
        )
    warnings = plan.get("warnings")
    if warnings is None:
        warnings = []
    if not isinstance(warnings, (list, tuple)) or not all(
        isinstance(item, str) for item in warnings
    ):
        raise DeliveryError(
            "plan.warnings must be a list of strings", code="INVALID_PLAN",
            details={"field": "warnings"},
        )
    normalized = {
        "goal": goal.strip(),
        "inputs": [str(item) for item in inputs],
        "crs": crs.strip(),
        "steps": steps,
        "warnings": [item.strip() for item in warnings if item.strip()],
    }
    for key, value in plan.items():
        if key not in normalized:
            normalized[key] = _json_safe(value)
    return _json_safe(normalized)


def _normalize_results(results: list[dict]) -> list[dict]:
    if not isinstance(results, (list, tuple)) or not results:
        raise DeliveryError(
            "results must be a non-empty ordered list", code="INVALID_RESULTS"
        )
    normalized: list[dict] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(results):
        if not isinstance(raw, Mapping):
            raise DeliveryError(
                f"results[{index}] must be an object", code="INVALID_RESULTS"
            )
        result_id = raw.get("id")
        if not isinstance(result_id, str) or not result_id.strip():
            raise DeliveryError(
                f"results[{index}].id must be a non-empty string",
                code="INVALID_RESULTS",
            )
        result_id = result_id.strip()
        if result_id in seen_ids:
            raise DeliveryError(
                f"Duplicate result id: {result_id}", code="INVALID_RESULTS",
                details={"result_id": result_id},
            )
        seen_ids.add(result_id)
        action = raw.get("action")
        if not isinstance(action, str) or not action.strip():
            raise DeliveryError(
                f"results[{index}].action must be a non-empty string",
                code="INVALID_RESULTS", details={"result_id": result_id},
            )
        path = _validate_local_path(
            raw.get("path"), f"results[{index}].path", require_file=False
        )
        metrics = raw.get("metrics")
        if metrics is not None and not isinstance(metrics, Mapping):
            raise DeliveryError(
                f"results[{index}].metrics must be an object",
                code="INVALID_RESULTS", details={"result_id": result_id},
            )
        entry = {
            "id": result_id,
            "action": action.strip(),
            "path": str(path),
            "metrics": _json_safe(dict(metrics)) if metrics else None,
            "primary": index == len(results) - 1,
        }
        for key, value in raw.items():
            if key not in entry:
                entry[key] = _json_safe(value)
        normalized.append(entry)
    return normalized


def _validate_local_path(value: Any, field: str, *, require_file: bool) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise DeliveryError(
            f"{field} must be an absolute local path string",
            code="INVALID_PATH", details={"field": field},
        )
    text = os.fspath(value).strip()
    if not text:
        raise DeliveryError(
            f"{field} must not be empty", code="INVALID_PATH", details={"field": field}
        )
    if any(marker in text for marker in _URI_MARKERS):
        raise DeliveryError(
            f"{field} must be a plain local dataset path, not a URI",
            code="INVALID_PATH", details={"field": field, "path": text},
        )
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise DeliveryError(
            f"{field} must be absolute", code="INVALID_PATH",
            details={"field": field, "path": text},
        )
    path = path.resolve()
    if require_file and not path.is_file():
        raise DeliveryError(
            f"{field} does not exist as a file: {path}",
            code="INVALID_PATH", details={"field": field, "path": str(path)},
        )
    return path


def _json_safe(value: Any) -> Any:
    """Convert QGIS/Qt/Python values to strict JSON-compatible types."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, datetime):
        return value.isoformat()
    for method in ("isoformat", "toString"):
        method_obj = getattr(value, method, None)
        if callable(method_obj):
            try:
                return str(method_obj())
            except Exception:
                pass
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def _write_new_text(path: Path, text: str) -> None:
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError as exc:
        raise DeliveryError(
            f"Refusing to overwrite an existing delivery artifact: {path}",
            code="OUTPUT_EXISTS", details={"path": str(path)},
        ) from exc


def _file_digest(path: Path) -> dict[str, Any]:
    if path.is_dir():
        return {
            "path": str(path),
            "exists": True,
            "kind": "directory",
            "size_bytes": None,
            "sha256": None,
        }
    if not path.is_file():
        return {"path": str(path), "exists": False, "size_bytes": None, "sha256": None}
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return {
            "path": str(path),
            "exists": True,
            "size_bytes": size,
            "sha256": digest.hexdigest(),
            "mtime_utc": mtime.isoformat(),
        }
    except OSError as exc:
        return {
            "path": str(path),
            "exists": True,
            "size_bytes": None,
            "sha256": None,
            "error": f"{exc.__class__.__name__}: {exc}",
        }


def _sidecar_files(path: Path) -> list[Path]:
    files = [path]
    if path.suffix.lower() == ".shp":
        for suffix in (".shx", ".dbf", ".prj", ".cpg"):
            candidate = path.with_suffix(suffix)
            if candidate.exists():
                files.append(candidate)
    elif path.suffix.lower() == ".asc":
        candidate = path.with_suffix(".prj")
        if candidate.exists():
            files.append(candidate)
    return files


def _plan_fingerprint(plan: Mapping[str, Any]) -> str:
    payload = json.dumps(_json_safe(plan), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _results_fingerprint(results: Sequence[Mapping[str, Any]]) -> str:
    payload = json.dumps(_json_safe(list(results)), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _software_versions() -> dict[str, Any]:
    versions: dict[str, Any] = {
        "python": None,
        "qgis": None,
        "gdal": None,
        "proj": None,
    }
    try:
        import sys

        versions["python"] = sys.version.split()[0]
    except Exception:
        pass
    try:
        from qgis.core import Qgis

        versions["qgis"] = Qgis.QGIS_VERSION
    except Exception as exc:
        versions["qgis_error"] = f"{exc.__class__.__name__}: {exc}"
    try:
        from osgeo import gdal

        version = gdal.VersionInfo("--version")
        versions["gdal"] = re.sub(r"^GDAL\s+", "", str(version)) if version else None
    except Exception as exc:
        versions["gdal_error"] = f"{exc.__class__.__name__}: {exc}"
    try:
        from qgis.core import QgsProjUtils

        versions["proj"] = (
            f"{QgsProjUtils.projVersionMajor()}.{QgsProjUtils.projVersionMinor()}"
        )
    except Exception:
        pass
    return versions


# ---------------------------------------------------------------------------
# Quality / summary assembly
# ---------------------------------------------------------------------------


def _build_quality(
    checks: Sequence[Mapping[str, Any]],
    audit_path: Path,
    report_path: Path,
    result_qa: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    errors = [check for check in checks if check["status"] == "error"]
    warnings = [check for check in checks if check["status"] == "warning"]
    passed = [check for check in checks if check["status"] == "pass"]
    review_required = any(check.get("requires_review") for check in checks)
    if errors:
        verdict = "fail"
    elif review_required:
        verdict = "review_required"
    elif warnings:
        verdict = "pass_with_warnings"
    else:
        verdict = "pass"
    return {
        "schema_version": DELIVERY_SCHEMA_VERSION,
        "verdict": verdict,
        "verdict_label": _VERDICT_LABELS[verdict],
        "ok": not errors,
        "review_required": review_required,
        "counts": {
            "checks": len(checks),
            "passed": len(passed),
            "warnings": len(warnings),
            "errors": len(errors),
        },
        "checks": list(checks),
        "results": list(result_qa),
        "audit_path": str(audit_path),
        "report_path": str(report_path),
        "interpretation_policy": (
            "仅基于已生成数据的描述性统计与质量检查；不进行因果推断，"
            "未声明或无法从字段名/CRS 确认的单位不做假定。"
        ),
    }


def _build_summary(
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    qa: Mapping[str, Any],
    quality: Mapping[str, Any],
    map_report: Mapping[str, Any] | None,
) -> dict[str, Any]:
    primary = results[-1]
    primary_qa = qa["results"][-1]
    result_count = len(results)
    step_count = len(plan["steps"])
    verdict_label = quality["verdict_label"]
    headline = (
        f"共执行 {result_count} 个分析步骤（计划 {step_count} 步），"
        f"主结果为「{primary['id']}」；质量结论：{verdict_label}。"
    )
    key_findings = _key_findings(results, qa)
    review_items = [
        check["message"]
        for check in quality["checks"]
        if check.get("requires_review")
    ]
    limitations = _limitations(plan, qa, map_report)
    return {
        "headline": headline,
        "goal": plan["goal"],
        "step_count": step_count,
        "result_count": result_count,
        "primary_result": {
            "id": primary["id"],
            "action": primary["action"],
            "path": primary["path"],
            "layer_type": primary_qa.get("layer_type"),
        },
        "key_findings": key_findings,
        "limitations": limitations,
        "review_items": review_items,
        "quality_verdict": quality["verdict"],
        "report_path": quality["report_path"],
        "audit_path": quality["audit_path"],
    }


def _key_findings(
    results: Sequence[Mapping[str, Any]], qa: Mapping[str, Any]
) -> list[str]:
    findings: list[str] = []
    for result, info in zip(results, qa["results"]):
        layer_type = info.get("layer_type")
        crs = (info.get("crs") or {}).get("authid") or "未定义"
        if not info.get("readable"):
            findings.append(f"「{result['id']}」不可读取，未能得到描述性统计。")
            continue
        if layer_type == "vector":
            count = info.get("feature_count")
            findings.append(
                f"「{result['id']}」（{result['action']}）为"
                f"{info.get('geometry_type') or '矢量'}图层，"
                f"共 {_fmt_number(count)} 个要素，坐标系 {crs}。"
            )
            interesting = _top_numeric_field(info)
            if interesting:
                field, stats = interesting
                unit = stats.get("unit") or "未标注单位"
                findings.append(
                    f"字段「{field}」非空 { _fmt_number(stats.get('count')) } 个，"
                    f"均值 {_fmt_number(stats.get('mean'))}、中位数 "
                    f"{_fmt_number(stats.get('median'))}、范围 "
                    f"{_fmt_number(stats.get('min'))}–{_fmt_number(stats.get('max'))}（"
                    f"{unit}）。"
                )
        elif layer_type == "raster":
            valid = info.get("valid_cells")
            findings.append(
                f"「{result['id']}」（{result['action']}）为 {info.get('band_count')} "
                "波段栅格，"
                f"{info.get('width')}×{info.get('height')} 像元，"
                f"第 1 波段有效像元 {_fmt_number(valid)}，坐标系 {crs}。"
            )
            band = (info.get("bands") or [{}])[0]
            stats = band.get("statistics") or {}
            if stats.get("min") is not None:
                findings.append(
                    f"第 1 波段最小值 {_fmt_number(stats.get('min'))}、"
                    f"最大值 {_fmt_number(stats.get('max'))}、"
                    f"均值 {_fmt_number(stats.get('mean'))}（地图值，未声明物理单位）。"
                )
    return findings


def _top_numeric_field(info: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    best: tuple[str, dict[str, Any]] | None = None
    for field in info.get("fields") or []:
        stats = field.get("statistics") or {}
        if field.get("kind") != "numeric" or not stats.get("count"):
            continue
        if best is None or int(stats.get("count") or 0) > int(
            best[1].get("count") or 0
        ):
            best = (str(field.get("name")), {**stats, "unit": field.get("unit")})
    return best


def _limitations(
    plan: Mapping[str, Any],
    qa: Mapping[str, Any],
    map_report: Mapping[str, Any] | None,
) -> list[str]:
    limitations = [
        "本报告仅对已生成结果做描述性统计与质量检查，不进行统计推断或因果判断。",
        "字段单位仅来自调用方声明或字段名中明确的后缀；未标注单位时报告为“未标注单位”，不做假定。",
        "面积与长度统计使用图层坐标系的地图单位；地理坐标系（度）下的面积/长度不能直接换算为米制。",
    ]
    for warning in plan.get("warnings") or []:
        limitations.append(f"执行阶段警告：{warning}")
    for assumption in plan.get("assumptions") or []:
        limitations.append(f"计划假设：{assumption}")
    for info in qa["results"]:
        for issue in info.get("issues") or []:
            limitations.append(f"「{info['id']}」检查提示：{issue}")
    if map_report is None:
        limitations.append("本次未请求出版级地图输出。")
    elif not map_report.get("ok"):
        limitations.append("出版级地图输出未通过完整检查，详见制图诊断。")
    return limitations


def _build_provenance(
    out_dir: Path,
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    started: datetime,
    map_report: Mapping[str, Any] | None,
    elapsed_seconds: float,
) -> dict[str, Any]:
    inputs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in plan["inputs"]:
        for path in _sidecar_files(Path(raw)):
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            entry = _file_digest(path)
            entry["role"] = "input"
            inputs.append(entry)
    outputs: list[dict[str, Any]] = []
    for result in results:
        path = Path(result["path"])
        entry = _file_digest(path)
        entry.update({"role": "result", "id": result["id"], "action": result["action"]})
        outputs.append(entry)
    map_artifacts: list[dict[str, Any]] = []
    if map_report:
        for fmt in ("project", "qpt", "png", "pdf"):
            path_value = map_report.get(f"{fmt}_path")
            if not path_value:
                continue
            entry = _file_digest(Path(str(path_value)))
            entry.update({"role": f"map_{fmt}"})
            map_artifacts.append(entry)
    return {
        "generated_at_utc": started.isoformat(),
        "elapsed_seconds": elapsed_seconds,
        "delivery_schema_version": DELIVERY_SCHEMA_VERSION,
        "software": _software_versions(),
        "output_dir": str(out_dir),
        "inputs": inputs,
        "outputs": outputs,
        "map_artifacts": map_artifacts,
        "plan_fingerprint_sha256": _plan_fingerprint(plan),
        "results_fingerprint_sha256": _results_fingerprint(results),
    }
