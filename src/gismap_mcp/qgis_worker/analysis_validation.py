"""Validate delivery payloads and output locations."""

from __future__ import annotations

import json
import math
import os
from typing import Any, Mapping

DELIVERY_REQUIRED_KEYS = ("quality", "summary", "report_path", "map", "review_required")


def _canonical(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def _is_within(path: str, root: str) -> bool:
    canonical = _canonical(path)
    root_key = _canonical(root)
    return canonical == root_key or canonical.startswith(root_key + os.sep)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json_safe(value: Any) -> bool:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _delivery_error(code: str, message: str, **details: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {"code": code, "message": message, "details": dict(details)},
    }


def validate_delivery_payload(
    payload: Any, *, output_dir: str | None = None
) -> dict[str, Any] | None:
    """Return an error dict when ``deliver_analysis`` broke the agreed contract."""

    if not isinstance(payload, Mapping):
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            "deliver_analysis must return a JSON object",
            actual_type=type(payload).__name__,
        )
    missing = [key for key in DELIVERY_REQUIRED_KEYS if key not in payload]
    if missing:
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            f"deliver_analysis result is missing required key(s): {missing}",
            missing=missing,
            required=list(DELIVERY_REQUIRED_KEYS),
        )
    if not isinstance(payload.get("review_required"), bool):
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            "deliver_analysis review_required must be a boolean",
            field="review_required",
            value=payload.get("review_required"),
        )
    map_value = payload.get("map")
    if map_value is not None and not isinstance(map_value, Mapping):
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            "deliver_analysis map must be an object or null",
            field="map",
            value_type=type(map_value).__name__,
        )
    report_path = payload.get("report_path")
    if report_path is not None and not isinstance(report_path, str):
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            "deliver_analysis report_path must be a path string or null",
            field="report_path",
            value_type=type(report_path).__name__,
        )
    if not _json_safe(dict(payload)):
        return _delivery_error(
            "DELIVERY_CONTRACT_INVALID",
            "deliver_analysis result is not JSON-safe (NaN, bytes or unsupported "
            "objects)",
        )
    if output_dir is not None:
        if isinstance(report_path, str) and report_path:
            if not os.path.isabs(report_path):
                return _delivery_error(
                    "DELIVERY_OUTSIDE_OUTPUT_DIR",
                    "deliver_analysis report_path must be an absolute path",
                    report_path=report_path,
                )
            if os.path.exists(report_path) and not _is_within(report_path, output_dir):
                return _delivery_error(
                    "DELIVERY_OUTSIDE_OUTPUT_DIR",
                    "deliver_analysis wrote its report outside output_dir",
                    report_path=report_path,
                    output_dir=output_dir,
                )
        if isinstance(map_value, Mapping):
            outside = _delivery_map_paths_outside(map_value, output_dir)
            if outside:
                return _delivery_error(
                    "DELIVERY_OUTSIDE_OUTPUT_DIR",
                    "deliver_analysis map artifacts must stay inside output_dir",
                    paths=outside,
                    output_dir=output_dir,
                )
    return None


_PATH_KEYS = {
    "path",
    "paths",
    "project_path",
    "png_path",
    "pdf_path",
    "image_path",
    "report_path",
    "export_paths",
    "output_paths",
}


def _delivery_map_paths_outside(value: Any, output_dir: str) -> list[str]:
    found: list[str] = []

    def visit(node: Any, key: str = "") -> None:
        if isinstance(node, str):
            if key in _PATH_KEYS or key.endswith("_path"):
                if os.path.isabs(node) and os.path.exists(node):
                    if not _is_within(node, output_dir):
                        found.append(node)
            return
        if isinstance(node, Mapping):
            for child_key, child in node.items():
                visit(child, str(child_key))
            return
        if isinstance(node, (list, tuple)):
            for child in node:
                visit(child, key)

    visit(value)
    return found
