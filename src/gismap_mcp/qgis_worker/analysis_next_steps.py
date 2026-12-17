"""Offline context-aware ``suggested_next_steps`` engine (0.9.0 B04).

Pure Python at module import time so unit tests and the MCP server can run
without PyQGIS.  When running inside a QGIS worker, ``probe_runtime_capabilities``
queries ``QgsApplication.processingRegistry()`` to filter recommendations against
the actually installed providers and algorithms.  Never writes files to disk.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker.analysis_next_steps_context import (
    normalise_single_input,
    normalise_step_name,
    post_plan_inputs,
    probe_runtime_capabilities as probe_runtime_capabilities,
    resolve_capabilities,
    resolve_context_inputs,
    summarize_context,
)

_RULES_PATH = (
    Path(__file__).resolve().parents[1] / "templates" / "next_steps_rules.json"
)


@lru_cache(maxsize=1)
def load_next_step_rules() -> dict[str, Any]:
    """Load and cache the external JSON rule catalog."""
    return json.loads(_RULES_PATH.read_bytes().decode("utf-8"))


def _effective_algo_id(
    rule: Mapping[str, Any], summary: Mapping[str, Any]
) -> str | None:
    algo_id = rule.get("algorithm_id")
    if (
        rule["id"] == "prereq_reproject_metric"
        and summary["has_vector"]
        and not summary["has_raster"]
    ):
        return rule.get("vector_algorithm_id") or "native:reprojectlayer"
    return str(algo_id) if algo_id else None


def _check_rule_providers(
    rule: Mapping[str, Any],
    summary: Mapping[str, Any],
    caps: Mapping[str, Any],
    provider_filter: str | None,
) -> list[dict[str, Any]]:
    providers = set(caps["providers"])
    algos = set(caps["algorithms"]) if caps["algorithms"] is not None else None
    algo_id = _effective_algo_id(rule, summary)

    if provider_filter:
        pf = provider_filter.strip().lower()
        rule_prov = (
            algo_id.split(":", 1)[0].lower()
            if algo_id and ":" in algo_id
            else "gismap"
        )
        allowed = {
            rule_prov,
            *(p.lower() for p in rule.get("required_providers") or []),
        }
        if pf not in allowed:
            return [
                {
                    "code": "PROVIDER_FILTER_MISMATCH",
                    "message": f"Excluded by provider filter '{provider_filter}'.",
                }
            ]

    required = [str(p).lower() for p in (rule.get("required_providers") or [])]
    if rule["id"] == "prereq_reproject_metric":
        if summary["has_raster"]:
            required.append("gdal")
        if summary["has_vector"]:
            required.append("native")
    missing = [p for p in dict.fromkeys(required) if p not in providers]
    if missing:
        return [
            {
                "code": "MISSING_PROVIDER",
                "message": (
                    f"Required QGIS provider(s) not installed: {', '.join(missing)}."
                ),
                "missing_providers": missing,
            }
        ]

    any_prov = [str(p).lower() for p in (rule.get("any_provider") or [])]
    if any_prov and not any(p in providers for p in any_prov):
        return [
            {
                "code": "MISSING_PROVIDER",
                "message": (
                    f"None of required providers ({', '.join(any_prov)}) are installed."
                ),
                "missing_providers": any_prov,
            }
        ]

    if algo_id and ":" in algo_id and not algo_id.startswith("gismap:"):
        if algos is not None and algo_id not in algos:
            return [
                {
                    "code": "ALGORITHM_NOT_INSTALLED",
                    "message": (
                        f"Algorithm '{algo_id}' is not in the installed QGIS registry."
                    ),
                }
            ]
    return []


def _check_input_type_blocks(
    rule: Mapping[str, Any], summary: Mapping[str, Any]
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    req_types = set(rule.get("required_input_types") or ["any"])
    if "any" not in req_types and summary["input_count"] > 0:
        if "raster" in req_types and not summary["has_raster"]:
            blocks.append(
                {
                    "code": "INPUT_TYPE_MISMATCH",
                    "message": "Requires a raster input layer, but none is present.",
                }
            )
        if "vector" in req_types and not summary["has_vector"]:
            blocks.append(
                {
                    "code": "INPUT_TYPE_MISMATCH",
                    "message": "Requires a vector input layer, but none is present.",
                }
            )
        if "polygon" in req_types and not summary["has_polygon"]:
            blocks.append(
                {
                    "code": "INPUT_TYPE_MISMATCH",
                    "message": "Requires a polygon zone layer alongside the raster.",
                }
            )
    req_geom = set(rule.get("required_geometry") or [])
    if req_geom and summary["geometries"] and not (req_geom & summary["geometries"]):
        blocks.append(
            {
                "code": "GEOMETRY_TYPE_MISMATCH",
                "message": (
                    f"Requires geometry {sorted(req_geom)}, "
                    f"got {sorted(summary['geometries'])}."
                ),
            }
        )
    return blocks


def _check_rule_safety(
    rule: Mapping[str, Any],
    summary: Mapping[str, Any],
) -> tuple[bool, list[dict[str, Any]]]:
    """Return (applicable_trigger, blocking_reasons)."""
    if rule.get("requires_geographic_or_mismatch") and not (
        summary["any_non_metric"] or summary["crs_mismatch"]
    ):
        return False, []
    if rule.get("requires_invalid_geometry") and not summary["any_invalid_geometry"]:
        return False, []
    if rule.get("requires_uninspected_or_id_only") and not (
        summary["needs_field_inspection"] or summary["any_missing_crs"]
    ):
        return False, []

    blocks = _check_input_type_blocks(rule, summary)
    if rule.get("requires_metric_crs") and (
        summary["any_non_metric"] or summary["any_missing_crs"]
    ):
        blocks.append(
            {
                "code": "GEOGRAPHIC_CRS_REQUIRES_METRIC",
                "message": (
                    "Requires a projected metric CRS; geographic or missing CRS "
                    "is unsafe."
                ),
            }
        )
    if rule.get("requires_aligned_crs") and summary["crs_mismatch"]:
        blocks.append(
            {
                "code": "CRS_MISMATCH",
                "message": (
                    f"Inputs use different CRS ({', '.join(summary['authids'])}); "
                    "align CRS first."
                ),
            }
        )
    if rule.get("requires_valid_geometry") and summary["any_invalid_geometry"]:
        blocks.append(
            {
                "code": "INVALID_GEOMETRY_REPAIR_REQUIRED",
                "message": (
                    "Input has invalid geometries; run fix_geometries before "
                    "overlay/clip."
                ),
            }
        )
    if rule.get("requires_project_file") and not summary["has_project_file"]:
        blocks.append(
            {
                "code": "MISSING_LAYOUT_PROJECT",
                "message": (
                    "No .qgz layout project exists yet; run create_map_layout first."
                ),
            }
        )
    if rule.get("requires_usable_numeric_field") and summary["needs_field_inspection"]:
        blocks.append(
            {
                "code": "FIELD_INSPECTION_REQUIRED",
                "message": (
                    "Vector thematic numeric fields are missing/uninspected or only "
                    "identifier fields exist."
                ),
            }
        )
    return True, blocks


_HYDROLOGY_CAPABILITY_GROUPS = frozenset(
    {
        "terrain_fillsinks",
        "terrain_contour",
        "terrain_ruggedness",
        "hydro_watershed",
        "hydro_twi",
    }
)


def _score_rule(
    rule: Mapping[str, Any],
    *,
    query_text: str,
    keyword: str | None,
    goal_kind: str | None,
    previous_step: str | None,
    summary: Mapping[str, Any],
) -> int:
    score = int(rule.get("base_score", 50))
    lowered = query_text.casefold()
    matched_kws = [
        kw.casefold() for kw in (rule.get("keywords") or []) if kw.casefold() in lowered
    ]
    # Avoid double-counting shorter keywords that are substrings of longer matches.
    distinct_hits = sum(
        1
        for kw in matched_kws
        if not any(other != kw and kw in other for other in matched_kws)
    )
    score += min(distinct_hits, 4) * 10
    if keyword and keyword.strip():
        kw_low = keyword.strip().casefold()
        if any(kw_low in k or k in kw_low for k in matched_kws):
            score += 14

    prev_list = [str(p).lower() for p in (rule.get("previous_steps") or [])]
    if previous_step and previous_step in prev_list:
        score += 18
    if previous_step and previous_step in {
        str(rule.get("tool") or "").lower(),
        str(rule.get("algorithm_id") or "").lower(),
    }:
        score -= 10

    if goal_kind:
        gk = goal_kind.lower()
        dom = rule["domain"]
        if gk == "terrain":
            if dom == "terrain_hydrology":
                score += 15
        elif gk in {"hydrology", "hydrology_prep"}:
            if dom == "terrain_hydrology":
                grp = str(rule.get("capability_group") or "")
                score += 15 if grp in _HYDROLOGY_CAPABILITY_GROUPS else 5
        elif gk in {"zonal_statistics", "raster_zonal"} and dom == "raster_zonal":
            score += 15
        elif gk in {"thematic_cartography", "cartography", "map"}:
            if dom == "thematic_cartography":
                score += 15
        elif gk in {
            "buffer",
            "clip",
            "overlay",
            "proximity_clip",
            "proximity_overlay",
            "spatial_join",
        }:
            if dom in {"vector_analysis", "thematic_cartography"}:
                score += 10

    if rule["id"] == "prereq_reproject_metric" and (
        summary["any_non_metric"] or summary["crs_mismatch"]
    ):
        score += 25
    if rule["id"] == "prereq_inspect_fields" and summary["needs_field_inspection"]:
        score += 20
    if rule["id"] == "export_map_pub" and previous_step == "create_map_layout":
        score += 20
    return score


def _build_suggestion_item(
    rule: Mapping[str, Any],
    *,
    score: int,
    summary: Mapping[str, Any],
    previous_step: str | None,
) -> dict[str, Any]:
    algo_id = _effective_algo_id(rule, summary)
    provider = algo_id.split(":", 1)[0] if algo_id and ":" in algo_id else "gismap"
    warnings: list[str] = []
    if summary["in_china"] and rule["tool"] in {"create_map_layout", "export_map"}:
        warnings.append(
            "CHINA_MAP_COMPLIANCE: Verify South China Sea inset, Taiwan, Tibet, "
            "and Aksai Chin."
        )
    if summary["any_non_metric"] and rule["tool"] == "create_map_layout":
        warnings.append(
            "Geographic CRS input: reproject first if metre-based scale bars or "
            "small-polygon mm checks are needed."
        )
    crs_note = (
        ", ".join(summary["authids"]) if summary["authids"] else "unspecified CRS"
    )
    prev_note = f" after {previous_step}" if previous_step else ""
    return {
        "id": rule["id"],
        "domain": rule["domain"],
        "capability_group": rule.get("capability_group") or rule["id"],
        "title": rule.get("title_zh") or rule["title"],
        "tool": rule["tool"],
        "algorithm_id": algo_id,
        "provider": provider,
        "executable_directly": True,
        "status": "ready",
        "score": score,
        "reason": f"{rule['reason']} [CRS: {crs_note}{prev_note}]",
        "suggested_parameters": dict(rule.get("suggested_parameters") or {}),
        "warnings": warnings,
    }


def _evaluate_rules(
    *,
    summary: Mapping[str, Any],
    caps: Mapping[str, Any],
    query_text: str,
    keyword: str | None,
    goal_kind: str | None,
    previous_step: str | None,
    provider_filter: str | None,
    limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eligible: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for rule in load_next_step_rules().get("rules") or []:
        applicable, safety_blocks = _check_rule_safety(rule, summary)
        if not applicable:
            continue
        provider_blocks = _check_rule_providers(rule, summary, caps, provider_filter)
        all_blocks = provider_blocks + safety_blocks
        score = _score_rule(
            rule,
            query_text=query_text,
            keyword=keyword,
            goal_kind=goal_kind,
            previous_step=previous_step,
            summary=summary,
        )
        if all_blocks:
            blocked.append(
                {
                    "id": rule["id"],
                    "domain": rule["domain"],
                    "tool": rule["tool"],
                    "algorithm_id": _effective_algo_id(rule, summary),
                    "executable_directly": False,
                    "score": score,
                    "reasons": all_blocks,
                }
            )
            continue
        eligible.append(
            _build_suggestion_item(
                rule, score=score, summary=summary, previous_step=previous_step
            )
        )

    eligible.sort(key=lambda item: (-item["score"], item["id"]))
    if not provider_filter:
        deduped: list[dict[str, Any]] = []
        seen_groups: set[str] = set()
        for item in eligible:
            grp = str(item.get("capability_group") or item["id"])
            if grp in seen_groups:
                continue
            seen_groups.add(grp)
            deduped.append(item)
        eligible = deduped

    bounded_limit = max(1, min(int(limit), 10))
    top: list[dict[str, Any]] = []
    for idx, item in enumerate(eligible[:bounded_limit], start=1):
        clean = {k: v for k, v in item.items() if k != "capability_group"}
        clean["rank"] = idx
        top.append(clean)
    blocked.sort(key=lambda item: (-item["score"], item["id"]))
    return top, blocked[:16]


def suggest_next_steps(
    *,
    goal: str | None = None,
    goal_kind: str | None = None,
    keyword: str | None = None,
    inputs: Sequence[Mapping[str, Any] | str] = (),
    previous_step: str | Mapping[str, Any] | None = None,
    previous_output: Mapping[str, Any] | None = None,
    target_crs: str | None = None,
    installed_providers: Sequence[str] | None = None,
    installed_algorithms: Sequence[str] | set[str] | None = None,
    provider_filter: str | None = None,
    has_layout_project: bool = False,
    limit: int = 3,
    registry_verified: bool | None = None,
) -> dict[str, Any]:
    """Compute filtered, safe, offline ``suggested_next_steps`` (no disk writes)."""
    prev_name = normalise_step_name(previous_step)
    raw_items = list(inputs)
    if previous_output is not None and isinstance(previous_output, Mapping):
        raw_items.append(previous_output)
    items = [
        item
        for raw in raw_items
        if (item := normalise_single_input(raw, previous_step=prev_name)) is not None
    ]
    summary = summarize_context(
        items=items,
        previous_step=prev_name,
        target_crs=target_crs,
        has_layout_project=has_layout_project,
    )
    caps = resolve_capabilities(
        installed_providers, installed_algorithms, registry_verified
    )
    query_text = " ".join(
        part for part in (goal or "", goal_kind or "", keyword or "") if part
    ).strip()
    top, blocked = _evaluate_rules(
        summary=summary,
        caps=caps,
        query_text=query_text,
        keyword=keyword,
        goal_kind=goal_kind,
        previous_step=prev_name,
        provider_filter=provider_filter,
        limit=limit,
    )
    return {
        "suggested_next_steps": top,
        "blocked_suggestions": blocked,
        "capabilities": {
            "installed_providers": caps["providers"],
            "registry_verified": caps["registry_verified"],
            "source": caps["source"],
        },
        "context_summary": {
            "input_types": sorted(summary["input_types"]),
            "crs": summary["authids"],
            "any_non_metric": summary["any_non_metric"],
            "crs_mismatch": summary["crs_mismatch"],
            "any_invalid_geometry": summary["any_invalid_geometry"],
            "has_project_file": summary["has_project_file"],
            "previous_step": prev_name,
        },
    }


def build_plan_next_steps(
    plan: Mapping[str, Any],
    *,
    inspected: Sequence[Mapping[str, Any]],
    capabilities: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Generate offline ``suggested_next_steps`` for a ``gismap:analysis`` plan."""
    steps = plan.get("steps") or []
    last_step = steps[-1] if steps else None
    post_inputs = post_plan_inputs(plan, inspected)
    caps = capabilities or {}
    result = suggest_next_steps(
        goal=str(plan.get("goal") or ""),
        goal_kind=str(plan.get("goal_kind") or ""),
        inputs=post_inputs,
        previous_step=last_step,
        target_crs=str(plan.get("crs") or ""),
        installed_providers=caps.get("providers"),
        installed_algorithms=caps.get("algorithms"),
        registry_verified=caps.get("registry_verified"),
        limit=3,
    )
    meta = {
        "capabilities": result["capabilities"],
        "blocked_count": len(result["blocked_suggestions"]),
        "blocked_suggestions": result["blocked_suggestions"],
    }
    return result["suggested_next_steps"], meta


def build_search_next_steps(
    registry: Any,
    context: Any,
    *,
    keyword: str,
    provider_filter: str,
) -> dict[str, Any]:
    """Build ``suggested_next_steps`` payload from a live QGIS registry."""
    installed_algorithms = {
        str(a.id()).strip()
        for a in registry.algorithms()
        if a is not None and a.id()
    }
    installed_providers = sorted(
        {
            str(a.provider().id()).strip().lower()
            for a in registry.algorithms()
            if a is not None and a.provider() is not None and a.provider().id()
        }
    )
    step_limit = max(1, min(int(context.get("limit", 3)), 10))
    return suggest_next_steps(
        goal=context.get("goal") or context.get("request"),
        goal_kind=context.get("goal_kind"),
        keyword=keyword,
        inputs=resolve_context_inputs(context.get("inputs")),
        previous_step=(
            context.get("previous_step")
            or context.get("previous_action")
            or context.get("last_step")
        ),
        previous_output=context.get("previous_output"),
        target_crs=context.get("target_crs") or context.get("crs"),
        installed_providers=installed_providers,
        installed_algorithms=installed_algorithms,
        provider_filter=provider_filter or None,
        has_layout_project=bool(
            context.get("has_layout_project") or context.get("project_path")
        ),
        limit=step_limit,
        registry_verified=True,
    )
