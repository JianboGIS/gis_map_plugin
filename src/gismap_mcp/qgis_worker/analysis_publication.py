"""Publication map generation and artifact checks."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gismap_mcp.qgis_worker.analysis_report import (
    _as_finite_float,
)

MAP_DIRNAME = "map"
MAP_STEM = "analysis_map"
# A4 portrait is a robust publication default for an arbitrary analysis result
# aspect ratio; the existing create_map_layout pipeline may override/adapt it.
MAP_PRESET = "standard_a4_portrait"


def _make_publication_map(
    out_dir: Path,
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    qa: Mapping[str, Any],
) -> dict[str, Any]:
    """Create a publication map for the primary result via the existing layout
    engine."""

    primary = results[-1]
    primary_qa = qa["results"][-1]
    map_dir = out_dir / MAP_DIRNAME
    project_path = map_dir / f"{MAP_STEM}.qgz"
    qpt_path = map_dir / f"{MAP_STEM}.qpt"
    png_path = map_dir / f"{MAP_STEM}.png"
    pdf_path = map_dir / f"{MAP_STEM}.pdf"
    report = _empty_map_report()
    checks: list[dict[str, Any]] = report["checks"]

    if not primary_qa.get("readable"):
        return _preflight_map_error(
            report,
            checks,
            "map_primary_readable",
            "PRIMARY_UNREADABLE",
            f"主结果「{primary['id']}」不可读取，已跳过制图。",
            result_id=primary["id"],
        )

    for target in (project_path, qpt_path, png_path, pdf_path):
        if target.exists():
            return _preflight_map_error(
                report,
                checks,
                "map_output_exists",
                "OUTPUT_EXISTS",
                f"拒绝覆盖已有的制图产物：{target}",
            )

    try:
        map_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        if not map_dir.is_dir():
            return _preflight_map_error(
                report,
                checks,
                "map_output_dir",
                "OUTPUT_DIR_INVALID",
                f"制图输出目录不是文件夹：{map_dir}",
            )

    params, report["style_plan"] = _layout_params(
        primary_qa, primary, plan, project_path, map_dir
    )
    try:
        from gismap_mcp.qgis_worker import layout

        created = layout.create_map_layout(params)
    except Exception as exc:
        report["error"] = {
            "stage": "create_map_layout",
            "type": exc.__class__.__name__,
            "message": str(exc),
        }
        report["problems"].append(
            f"create_map_layout 失败：{exc.__class__.__name__}: {exc}"
        )
        checks.append(
            _check(
                "map_create",
                "warning",
                f"出版级地图创建失败：{exc.__class__.__name__}: {exc}",
                requires_review=True,
            )
        )
        _cleanup_project()
        return report

    export = _record_exports(
        report, created, project_path, qpt_path, png_path, pdf_path
    )

    _check_artifacts(report, project_path, qpt_path, png_path, pdf_path, export, checks)
    _cleanup_project()
    return report


def _preflight_map_error(
    report: dict[str, Any],
    checks: list[dict[str, Any]],
    check_id: str,
    err_type: str,
    message: str,
    *,
    result_id: str | None = None,
) -> dict[str, Any]:
    report["problems"].append(message)
    report["error"] = {"stage": "preflight", "type": err_type, "message": message}
    checks.append(
        _check(
            check_id,
            "warning",
            message,
            requires_review=True,
            result_id=result_id,
        )
    )
    return report


def _export_path(map_report: Mapping[str, Any], fmt: str) -> str | None:
    for entry in map_report.get("exports") or []:
        if entry.get("format") == fmt and entry.get("path"):
            return str(entry["path"])
    return None


def _cleanup_project() -> None:
    """Release QGIS project references after layout export (PIT-002 hygiene)."""

    try:
        from qgis.core import QgsProject

        QgsProject.instance().clear()
    except Exception:
        pass


def _infer_style(qa: Mapping[str, Any]) -> dict[str, Any] | None:
    """Pick a conservative style from measured QA facts (no user data guessing)."""

    if qa.get("layer_type") == "vector":
        for field in qa.get("fields") or []:
            stats = field.get("statistics") or {}
            if field.get("kind") != "numeric" or not stats.get("count"):
                continue
            minimum = _as_finite_float(stats.get("min"))
            maximum = _as_finite_float(stats.get("max"))
            if minimum is None or maximum is None or maximum <= minimum:
                continue
            return {
                "renderer": "graduated",
                "field": field.get("name"),
                "classes": 5,
                "mode": "jenks",
                "palette": "crameri_batlow",
            }
        for field in qa.get("fields") or []:
            distinct = field.get("distinct")
            if field.get("kind") == "numeric" or not distinct:
                continue
            if 1 < int(distinct) <= 24:
                return {
                    "renderer": "categorized",
                    "field": field.get("name"),
                    "palette": "okabe_ito",
                }
        return None
    if qa.get("layer_type") == "raster":
        band = (qa.get("bands") or [{}])[0]
        stats = band.get("statistics") or {}
        if stats.get("min") is not None and stats.get("max") is not None:
            return {
                "renderer": "singleband_pseudocolor",
                "band": 1,
                "stretch": "minmax",
                "palette": "crameri_batlow",
            }
        return None
    return None


def _single_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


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


def _layout_params(primary_qa, primary, plan, project_path, map_dir):
    explicit_style = (plan.get("settings") or {}).get("style")
    if isinstance(explicit_style, Mapping) and explicit_style:
        style = dict(explicit_style)
        style_plan = {
            "source": "user_declared",
            "reason": "Explicit style specification declared by caller in options.",
            "style": style,
        }
    else:
        style = _infer_style(primary_qa)
        style_plan = {
            "source": "rule_recommended" if style else "unknown",
            "reason": (
                "Conservative style inferred from measured QA field/band statistics."
                if style
                else "No suitable numeric/categorical/raster statistics for styling."
            ),
            "style": style,
        }
    layer_spec: dict[str, Any] = {
        "path": primary["path"],
        "name": primary["id"],
    }
    if style:
        layer_spec["style"] = style
    title = _single_line(plan["goal"])
    if len(title) > 120:
        title = title[:119] + "…"
    subtitle = f"Phase 11.0 智能空间分析 · 主结果：{primary['id']}"
    params = {
        "layers": [layer_spec],
        "project_path": str(project_path),
        "preset": MAP_PRESET,
        "title": title,
        "subtitle": subtitle,
        "export": {
            "formats": ["png", "pdf"],
            "dpi": 300,
            "output_dir": str(map_dir),
            "filename": MAP_STEM,
        },
    }
    return params, style_plan


def _record_exports(report, created, project_path, qpt_path, png_path, pdf_path):
    report["project_path"] = created.get("project_path") or str(project_path)
    report["qpt_path"] = created.get("qpt_path") or str(qpt_path)
    report["layout_name"] = created.get("layout_name")
    report["preset"] = created.get("preset")
    report["compliance_notice"] = created.get("compliance_notice")
    layer_styles: list[dict[str, Any]] = []
    for entry in created.get("layers") or []:
        if not isinstance(entry, Mapping):
            continue
        layer_styles.append(
            {
                "name": entry.get("name"),
                "layer_type": entry.get("layer_type"),
                "style": dict(entry.get("style") or {}),
            }
        )
    report["layer_styles"] = layer_styles
    export = created.get("export") if isinstance(created.get("export"), Mapping) else {}
    if export:
        report["page_mm"] = export.get("page_mm")
        report["layout_ok"] = export.get("layout_ok")
        report["raster_checks_ok"] = export.get("raster_checks_ok")
        report["diagnostics"] = export.get("diagnostics") or []
        for entry in export.get("exports") or []:
            report["exports"].append(
                {
                    "format": entry.get("format"),
                    "path": entry.get("path"),
                    "size_bytes": entry.get("size_bytes"),
                    "dpi": entry.get("dpi"),
                }
            )
        report["review_required"] = bool(export.get("review_required"))
        report["project_metadata"] = export.get("project_metadata")
        for problem in export.get("layout_problems") or []:
            report["problems"].append(str(problem))
    report["png_path"] = _export_path(report, "png") or (
        str(png_path) if png_path.is_file() else None
    )
    report["pdf_path"] = _export_path(report, "pdf") or (
        str(pdf_path) if pdf_path.is_file() else None
    )
    return export


def _check_artifacts(
    report, project_path, qpt_path, png_path, pdf_path, export, checks
):
    artifact_problems: list[str] = []
    for label, path, magic in (
        ("项目工程", Path(str(report["project_path"] or project_path)), None),
        ("布局模板", Path(str(report["qpt_path"] or qpt_path)), None),
        (
            "PNG",
            Path(report["png_path"]) if report["png_path"] else png_path,
            b"\x89PNG\r\n\x1a\n",
        ),
        ("PDF", Path(report["pdf_path"]) if report["pdf_path"] else pdf_path, b"%PDF"),
    ):
        if not path.is_file():
            artifact_problems.append(f"{label} 未生成：{path}")
            continue
        try:
            size = path.stat().st_size
        except OSError as exc:
            artifact_problems.append(f"{label} 无法读取大小：{exc}")
            continue
        if size <= 0:
            artifact_problems.append(f"{label} 为空文件：{path}")
            continue
        if magic is not None:
            try:
                head = path.open("rb").read(len(magic))
            except OSError as exc:
                artifact_problems.append(f"{label} 无法读取：{exc}")
                continue
            if head != magic:
                artifact_problems.append(f"{label} 文件头不匹配，可能损坏：{path}")
    for problem in artifact_problems:
        report["problems"].append(problem)
    report["ok"] = (
        not artifact_problems
        and bool(export)
        and bool(export.get("ok"))
        and bool(export.get("layout_ok", False))
        and report["png_path"] is not None
        and report["pdf_path"] is not None
    )
    if artifact_problems:
        checks.append(
            _check(
                "map_artifacts",
                "warning",
                "出版级地图产物检查失败：" + "；".join(artifact_problems),
                requires_review=True,
            )
        )
    elif not report["ok"]:
        checks.append(
            _check(
                "map_export",
                "warning",
                "制图已生成文件，但布局或导出诊断要求人工复核。",
                requires_review=True,
            )
        )
    elif report["review_required"]:
        checks.append(
            _check(
                "map_review",
                "warning",
                "出版级地图已导出，但制图诊断存在需要人工复核的提示。",
                requires_review=True,
            )
        )
    else:
        checks.append(
            _check(
                "map_artifacts",
                "pass",
                "可编辑工程、PNG 与 PDF 均存在且文件头有效。",
                requires_review=False,
            )
        )
    if report["problems"]:
        report["review_required"] = True


def _empty_map_report() -> dict[str, Any]:
    return {
        "requested": True,
        "ok": False,
        "project_path": None,
        "qpt_path": None,
        "png_path": None,
        "pdf_path": None,
        "layout_name": None,
        "preset": None,
        "page_mm": None,
        "exports": [],
        "diagnostics": [],
        "layout_ok": None,
        "raster_checks_ok": None,
        "review_required": True,
        "problems": [],
        "error": None,
        "compliance_notice": None,
        "checks": [],
    }
