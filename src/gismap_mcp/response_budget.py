"""Opt-in UTF-8 budget for the structured MCP result (not the protocol envelope)."""

import json


def size(data):
    return len(
        json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    )


def invalid(limit):
    if limit is not None and (type(limit) is not int or not 2048 <= limit <= 32768):
        return {
            "ok": False,
            "error": {
                "code": "INVALID_PARAMETER",
                "message": "max_response_bytes must be an integer from 2048 to 32768",
            },
        }
    return None


def _signals(obj, output):
    if isinstance(obj, list):
        for value in obj:
            _signals(value, output)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if (
                key
                in ("warnings", "warning", "design_flags", "flags", "small_polygons")
                and value
            ):
                for item in value if isinstance(value, list) else [value]:
                    if item not in output["warnings"]:
                        output["warnings"].append(item)
            elif key == "review_required" and value:
                output["review_required"] = True
            elif isinstance(value, (dict, list)):
                _signals(value, output)


def _prefix(summary, rows, limit, key):
    low, high = 0, len(rows)
    while low < high:
        n = (low + high + 1) // 2
        if size(dict(summary, **{key: rows[:n]})) <= limit:
            low = n
        else:
            high = n - 1
    summary[key] = rows[:low]


def _too_large(result, writing, failed, limit):
    fallback = {
        "ok": False,
        "truncated": True,
        "error": {
            "code": "RESPONSE_BUDGET_EXCEEDED",
            "required_bytes": size(result),
            "message": (
                "Do not repeat this write. Inspect the project and quality report."
                if writing
                else "Requery without max_response_bytes for full details."
            ),
        },
    }
    if failed:
        fallback["error"]["original_code"] = result.get("error", {}).get("code")
    if writing:
        fallback.update(
            execution="unknown" if failed else "completed", review_required=True
        )
        for key in ("quality_path", "project_path"):
            if result.get(key) and size({**fallback, key: result[key]}) <= limit:
                fallback[key] = result[key]
    return fallback


def bounded(result, limit, kind, *, exact=False):
    if limit is None or size(result) <= limit:
        return result
    writing = kind == "layout"
    failed = not result.get("ok")
    fallback = _too_large(result, writing, failed, limit)
    if failed or exact:
        return fallback
    summary = {
        "ok": True,
        "truncated": True,
        "warnings": [],
        "details": "Read quality_path or open project_path. Do not rerun."
        if writing
        else "Requery without max_response_bytes.",
    }
    if kind == "layout":
        keys = (
            "project_path",
            "qpt_path",
            "layout_name",
            "preset",
            "quality_path",
            "comparison_path",
            "review_required",
            "compliance_notice",
            "map_deliverables",
            "output_paths",
        )
        summary.update({k: result[k] for k in keys if k in result})
        _signals(result, summary)
        if "quality_loop" in result:
            loop = result["quality_loop"]
            summary["quality_loop"] = {
                k: loop[k] for k in ("mode", "preview_count", "selected") if k in loop
            }
            final = loop.get("final", {})
            summary["quality_loop"]["final"] = {
                k: final[k]
                for k in (
                    "lost_labels",
                    "export_ok",
                    "warnings",
                    "layout_problems",
                    "unmet_preferences",
                )
                if k in final
            }
        if not any(k in summary for k in ("project_path", "quality_path")):
            return fallback
    elif kind == "search":
        summary.update(
            {
                k: result[k]
                for k in ("query", "total_matched", "kind", "guidance")
                if k in result
            }
        )
        rows = result["algorithms"]
        summary["count"] = len(rows)
        _prefix(summary, rows, limit, "algorithms")
        summary["count"] = len(summary["algorithms"])
        if rows and not summary["count"]:
            return fallback
    else:
        keys = (
            "path",
            "layer_type",
            "crs",
            "geometry_type",
            "geometry_class",
            "feature_count",
            "field_count",
            "bbox",
            "encoding",
            "invalid_geometry_count",
            "recommended_cgcs2000",
            "band_count",
            "dimensions",
        )
        summary.update({k: result[k] for k in keys if k in result})
        summary["sample_rows"] = []
        if "profile" in result:
            p = result["profile"]
            summary["profile"] = {k: v for k, v in p.items() if k != "fields"}
            summary["profile"]["fields_truncated"] = True
            _signals(p, summary)
            rows = sorted(p["fields"], key=lambda r: not r["auto_numeric"])
            _prefix(summary, rows, limit - 1, "fields")
            summary["profile"]["fields"] = summary.pop("fields")
        else:
            rows = result.get("fields", result.get("bands", []))
            _prefix(summary, rows, limit, "fields" if "fields" in result else "bands")
    return summary if size(summary) <= limit else fallback
