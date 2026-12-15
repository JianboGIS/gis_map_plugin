"""Offline Chinese-English GIS intent and synonym index for algorithm search.

This module is deliberately pure-Python (no PyQGIS imports) so it can be unit
tested in the standard virtualenv and reused inside the PyQGIS worker.  All
synonym definitions live in ``templates/algorithm_synonyms.json`` (with optional
user overrides under ``GISMAP_PRESETS_DIR`` or ``~/.gismap/presets``).
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

PACKAGE_SYNONYMS_PATH = (
    Path(__file__).resolve().parents[1] / "templates" / "algorithm_synonyms.json"
)
SYNONYMS_FILENAME = "algorithm_synonyms.json"
ENV_PRESETS_DIR = "GISMAP_PRESETS_DIR"
USER_PRESETS_DIR = Path.home() / ".gismap" / "presets"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_:*.-]*")
_COMPACT_STRIP_RE = re.compile(
    r"[\s\-_/\\,，。、；;：:()（）\[\]【】?？!！'\"`~·]+"
)
_FILLER_RE = re.compile(
    r"(请问|帮我|怎么|如何|怎样|进行|做一下|做一个|执行|实现|使用|利用|工具|算法|功能|的|把|将|对|用)"
)

# Single generic words that should not trigger broad query-in-term expansion.
_GENERIC_TERMS = frozenset(
    {
        "分析",
        "计算",
        "处理",
        "提取",
        "转换",
        "统计",
        "填充",
        "裁剪",
        "合并",
        "空间",
        "图层",
        "栅格",
        "矢量",
        "地图",
        "数据",
        "工具",
        "算法",
        "连接",
        "插值",
        "密度",
        "缓冲",
    }
)

_CACHE: dict[str, tuple[float | None, tuple[dict[str, Any], ...]]] = {}


@dataclass(frozen=True)
class IntentHit:
    """Scored match between a user query and one curated GIS intent."""

    intent: dict[str, Any]
    score: int
    matched_terms: tuple[str, ...]
    exact_hit: bool
    longest_term_len: int


def has_cjk(text: str) -> bool:
    """Return True when *text* contains at least one CJK unified ideograph."""

    return bool(text and _CJK_RE.search(text))


def _compact(text: str) -> str:
    return _COMPACT_STRIP_RE.sub("", text.lower().strip())


def _strip_fillers(text: str) -> str:
    return _FILLER_RE.sub("", text)


def _phrase_matches(
    term: str, norm_space: str, compact_q: str, stripped_q: str
) -> bool:
    term_lower = term.lower().strip()
    if not term_lower:
        return False
    if term_lower.isascii():
        tail = r"(?![a-z0-9])" if term_lower[-1].isalnum() else ""
        pattern = r"(?<![a-z0-9])" + re.escape(term_lower) + tail
        if re.search(pattern, norm_space):
            return True
        term_compact = _compact(term_lower)
        if len(term_compact) >= 3 and term_compact.isalnum():
            pat_c = r"(?<![a-z0-9])" + re.escape(term_compact) + r"(?![a-z0-9])"
            return bool(re.search(pat_c, compact_q) or re.search(pat_c, stripped_q))
        return False
    term_compact = _compact(term_lower)
    if not term_compact:
        return False
    return term_compact in compact_q or term_compact in stripped_q


def _override_synonyms_path() -> Path | None:
    env_dir = os.environ.get(ENV_PRESETS_DIR, "").strip()
    candidates = []
    if env_dir:
        candidates.append(Path(env_dir).expanduser() / SYNONYMS_FILENAME)
    candidates.append(USER_PRESETS_DIR / SYNONYMS_FILENAME)
    for path in candidates:
        if path.is_file():
            return path
    return None


def _string_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(item) for item in raw if item is not None and str(item))


def _normalise_intent(raw: Mapping[str, Any]) -> dict[str, Any]:
    availability = str(raw.get("availability") or "direct").strip().lower()
    if availability not in {"direct", "workflow", "missing_provider"}:
        availability = "direct"
    raw_steps = raw.get("workflow_steps")
    steps = (
        tuple(dict(s) for s in raw_steps if isinstance(s, Mapping))
        if isinstance(raw_steps, (list, tuple))
        else ()
    )
    return {
        "id": str(raw.get("id") or "").strip(),
        "name_zh": str(raw.get("name_zh") or "").strip(),
        "name_en": str(raw.get("name_en") or "").strip(),
        "category": str(raw.get("category") or "general").strip(),
        "availability": availability,
        "exact_terms": _string_tuple(raw.get("exact_terms")),
        "related_terms": _string_tuple(raw.get("related_terms")),
        "algorithms": _string_tuple(raw.get("algorithms")),
        "english_terms": _string_tuple(raw.get("english_terms")),
        "mcp_tools": _string_tuple(raw.get("mcp_tools")),
        "workflow_summary": str(raw.get("workflow_summary") or "").strip(),
        "workflow_steps": steps,
        "required_providers": _string_tuple(raw.get("required_providers")),
        "missing_reason": str(raw.get("missing_reason") or "").strip(),
        "local_alternatives": _string_tuple(raw.get("local_alternatives")),
    }


def _read_catalog_entries(src: Path, *, is_override: bool) -> list[dict[str, Any]]:
    try:
        payload = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        if is_override:
            sys.stderr.write(
                f"[gismap-synonyms] Ignoring unreadable override {src}: {exc}\n"
            )
            return []
        raise
    if not isinstance(payload, Mapping) or not isinstance(
        payload.get("intents"), list
    ):
        if is_override:
            sys.stderr.write(
                f"[gismap-synonyms] Ignoring malformed override {src}: "
                "expected object with 'intents' list\n"
            )
            return []
        raise ValueError(f"Invalid synonym catalog format in {src}")
    entries: list[dict[str, Any]] = []
    for item in payload["intents"]:
        if not isinstance(item, Mapping):
            continue
        entry = _normalise_intent(item)
        if entry["id"]:
            entries.append(entry)
    return entries


def load_synonym_catalog(
    path: Path | None = None,
) -> tuple[dict[str, Any], ...]:
    """Load and cache the external JSON synonym index."""

    target = path or PACKAGE_SYNONYMS_PATH
    override = None if path is not None else _override_synonyms_path()
    try:
        base_mtime = target.stat().st_mtime
    except OSError:
        base_mtime = None
    try:
        ovr_mtime = override.stat().st_mtime if override else None
    except OSError:
        ovr_mtime = None

    cache_key = f"{target}|{override}"
    cached = _CACHE.get(cache_key)
    combined_stamp = (base_mtime or 0.0) + (ovr_mtime or 0.0)
    if cached is not None and cached[0] == combined_stamp:
        return cached[1]

    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for src, is_override in ((target, False), (override, True)):
        if src is None or not src.is_file():
            continue
        for entry in _read_catalog_entries(src, is_override=is_override):
            if entry["id"] not in by_id:
                order.append(entry["id"])
            by_id[entry["id"]] = entry

    result = tuple(by_id[iid] for iid in order)
    _CACHE[cache_key] = (combined_stamp, result)
    return result


def _score_intent(
    entry: Mapping[str, Any],
    norm_space: str,
    compact_q: str,
    stripped_q: str,
) -> IntentHit | None:
    best_score = 0
    matched: list[str] = []
    exact_hit = False
    longest_len = 0

    for term in entry["exact_terms"]:
        t_comp = _compact(term)
        if not t_comp:
            continue
        score = 0
        if t_comp == compact_q or (stripped_q and t_comp == stripped_q):
            score = 240 + min(len(t_comp), 14) * 8
            exact_hit = True
        elif _phrase_matches(term, norm_space, compact_q, stripped_q):
            score = 130 + min(len(t_comp), 14) * 8
            exact_hit = True
        elif (
            len(compact_q) >= 2
            and compact_q not in _GENERIC_TERMS
            and not compact_q.isascii()
            and compact_q in t_comp
        ):
            score = 55 + min(len(compact_q), 10) * 4
        if score:
            matched.append(term)
            longest_len = max(longest_len, len(t_comp))
            best_score = max(best_score, score)

    for term in entry["related_terms"]:
        t_comp = _compact(term)
        if not t_comp:
            continue
        score = 0
        if t_comp == compact_q or (stripped_q and t_comp == stripped_q):
            score = 80 + min(len(t_comp), 12) * 4
        elif _phrase_matches(term, norm_space, compact_q, stripped_q):
            score = 40 + min(len(t_comp), 12) * 4
        if score:
            matched.append(term)
            longest_len = max(longest_len, len(t_comp))
            best_score = max(best_score, score)

    name_comp = _compact(entry["name_zh"])
    if (
        len(compact_q) >= 2
        and compact_q not in _GENERIC_TERMS
        and not compact_q.isascii()
        and compact_q in name_comp
    ):
        best_score = max(best_score, 50 + min(len(compact_q), 10) * 3)
        if not matched:
            matched.append(entry["name_zh"])
        longest_len = max(longest_len, len(compact_q))

    if best_score == 0:
        return None
    bonus = min(30, max(0, len(set(matched)) - 1) * 10)
    return IntentHit(
        intent=dict(entry),
        score=best_score + bonus,
        matched_terms=tuple(dict.fromkeys(matched)),
        exact_hit=exact_hit,
        longest_term_len=longest_len,
    )


def _prune_subsumed_hits(hits: list[IntentHit]) -> list[IntentHit]:
    if not hits:
        return []
    top = hits[0]
    top_terms = [_compact(t) for t in top.matched_terms if _compact(t)]
    threshold = max(45, int(top.score * 0.65))
    kept: list[IntentHit] = [top]
    for hit in hits[1:]:
        if hit.score < threshold:
            continue
        hit_terms = [_compact(t) for t in hit.matched_terms if _compact(t)]
        if hit_terms and all(
            any(ht != tt and ht in tt for tt in top_terms) for ht in hit_terms
        ):
            # Suppress weaker intents whose only matched term is a strict
            # substring of the top intent's matched term (e.g. "插值" inside
            # "克里金插值" or "热点" inside "冷热点分析").
            if (
                top.intent["availability"] == "missing_provider"
                or hit.score < top.score
            ):
                continue
        kept.append(hit)
    return kept


def match_intents(
    keyword: str,
    *,
    catalog: Iterable[Mapping[str, Any]] | None = None,
) -> list[IntentHit]:
    """Match a Chinese/English/mixed query against the offline synonym index."""

    cleaned = str(keyword or "").strip()
    if not cleaned:
        return []
    norm_space = " ".join(cleaned.lower().split())
    compact_q = _compact(cleaned)
    stripped_q = _strip_fillers(compact_q)
    entries = tuple(catalog) if catalog is not None else load_synonym_catalog()

    hits: list[IntentHit] = []
    for entry in entries:
        hit = _score_intent(entry, norm_space, compact_q, stripped_q)
        if hit is not None:
            hits.append(hit)
    hits.sort(
        key=lambda item: (
            -item.score,
            -int(item.exact_hit),
            -item.longest_term_len,
            item.intent["id"],
        )
    )
    return _prune_subsumed_hits(hits)


def extract_ascii_tokens(keyword: str) -> list[str]:
    """Extract meaningful ASCII tokens (e.g. ``native:buffer``, ``idw``)."""

    tokens = _ASCII_TOKEN_RE.findall(keyword.lower())
    return [tok for tok in tokens if len(tok) >= 2]


def _infer_providers(algorithms: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for aid in algorithms:
        if ":" in aid:
            prov = aid.split(":", 1)[0].strip()
            if prov and prov not in seen:
                seen.append(prov)
    return seen


def _resolve_workflow_steps(
    raw_steps: Iterable[Mapping[str, Any]],
    *,
    all_live_ids: set[str],
    filtered_live_ids: set[str],
    provider_filter: str | None,
) -> tuple[list[dict[str, Any]], bool, list[Any]]:
    resolved: list[dict[str, Any]] = []
    unavailable_steps: list[Any] = []
    for raw in raw_steps:
        step_num = raw.get("step")
        primary = str(raw.get("algorithm_id") or "").strip()
        alts = _string_tuple(raw.get("alternative_algorithms"))
        note = str(raw.get("note") or "").strip()
        item: dict[str, Any] = {
            "step": step_num,
            "action": str(raw.get("action") or "").strip(),
            "note": note,
        }
        runnable_alts = [a for a in alts if a.lower() in filtered_live_ids]
        if primary and primary.lower() in filtered_live_ids:
            item["algorithm_id"] = primary
            item["available"] = True
            if runnable_alts:
                item["available_alternatives"] = runnable_alts
        elif runnable_alts:
            item["algorithm_id"] = runnable_alts[0]
            item["available"] = True
            if primary:
                item["substituted_from"] = primary
            item["available_alternatives"] = runnable_alts
        else:
            item["algorithm_id"] = None
            item["available"] = False
            if primary:
                item["unavailable_algorithm_id"] = primary
            unavailable_steps.append(step_num)
            other_provs = [
                a for a in (primary, *alts) if a and a.lower() in all_live_ids
            ]
            if other_provs:
                item["availability_reason"] = "filtered_by_provider"
                item["available_in_other_providers"] = other_provs
                others = ", ".join(other_provs)
                item["note"] = (
                    f"{note} [不可用：所需算法（{others}）"
                    f"被 provider='{provider_filter}' 过滤]"
                ).strip()
            else:
                item["availability_reason"] = "missing_from_registry"
                item["note"] = (
                    f"{note} [不可用：本机未注册 {primary or '所需算法'} 及可替代算法]"
                ).strip()
        resolved.append(item)
    return resolved, not unavailable_steps, unavailable_steps


def _build_workflow_item(
    entry: Mapping[str, Any],
    info: dict[str, Any],
    *,
    avail_filtered: list[str],
    all_live_ids: set[str],
    filtered_live_ids: set[str],
    provider_filter: str | None,
) -> dict[str, Any]:
    resolved_steps, wf_complete, unavailable_steps = _resolve_workflow_steps(
        entry["workflow_steps"],
        all_live_ids=all_live_ids,
        filtered_live_ids=filtered_live_ids,
        provider_filter=provider_filter,
    )
    summary = entry["workflow_summary"]
    if not wf_complete:
        missing_lbl = "、".join(str(s) for s in unavailable_steps)
        summary = (
            f"警告：第 {missing_lbl} 步在本机缺失或被过滤，当前无法完整串联执行。"
            f"{summary}"
        )
    info["workflow_summary"] = summary
    info["workflow_steps"] = resolved_steps
    info["workflow_complete"] = wf_complete
    if unavailable_steps:
        info["unavailable_steps"] = unavailable_steps
    workflow_item: dict[str, Any] = {
        "id": entry["id"],
        "name_zh": entry["name_zh"],
        "summary": summary,
        "steps": resolved_steps,
        "workflow_complete": wf_complete,
        "available_algorithms": avail_filtered,
        "mcp_tools": list(entry["mcp_tools"]),
    }
    if unavailable_steps:
        workflow_item["unavailable_steps"] = unavailable_steps
    return workflow_item


def _intent_guidance_entry(
    hit: IntentHit,
    *,
    all_live_ids: set[str],
    filtered_live_ids: set[str],
    provider_filter: str | None,
    related_ids: Iterable[str] = (),
) -> tuple[str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    entry = hit.intent
    avail_unfiltered = [
        aid for aid in entry["algorithms"] if aid.lower() in all_live_ids
    ]
    avail_filtered = [
        aid for aid in entry["algorithms"] if aid.lower() in filtered_live_ids
    ]
    curated_lower = {aid.lower() for aid in avail_filtered}
    related_filtered = [
        aid
        for aid in related_ids
        if aid.lower() in filtered_live_ids and aid.lower() not in curated_lower
    ]

    if avail_filtered:
        effective_status = (
            "workflow" if entry["availability"] == "workflow" else "direct"
        )
    elif avail_unfiltered:
        effective_status = "filtered_out"
    elif related_filtered:
        effective_status = "related_only"
    else:
        effective_status = "missing_provider"

    info: dict[str, Any] = {
        "id": entry["id"],
        "name_zh": entry["name_zh"],
        "name_en": entry["name_en"],
        "category": entry["category"],
        "availability": effective_status,
        "matched_terms": list(hit.matched_terms),
        "available_algorithms": avail_filtered,
    }
    if related_filtered:
        info["related_algorithms"] = related_filtered
    if entry["mcp_tools"]:
        info["mcp_tools"] = list(entry["mcp_tools"])

    workflow_item: dict[str, Any] | None = None
    missing_item: dict[str, Any] | None = None
    if effective_status == "workflow":
        workflow_item = _build_workflow_item(
            entry,
            info,
            avail_filtered=avail_filtered,
            all_live_ids=all_live_ids,
            filtered_live_ids=filtered_live_ids,
            provider_filter=provider_filter,
        )
    elif effective_status == "filtered_out":
        info["available_in_other_providers"] = avail_unfiltered
        if provider_filter:
            info["filtered_by_provider"] = provider_filter
    elif effective_status in {"missing_provider", "related_only"}:
        req_provs = list(entry["required_providers"]) or _infer_providers(
            entry["algorithms"]
        )
        reason = entry["missing_reason"] or (
            f"本机当前 QGIS 注册表中未找到“{entry['name_zh']}”所需算法"
            f"（涉及 Provider: {', '.join(req_provs) or '未知'}）。"
        )
        alts = [
            aid
            for aid in entry["local_alternatives"]
            if aid.lower() in filtered_live_ids
        ]
        info["required_providers"] = req_provs
        info["missing_reason"] = reason
        if alts:
            info["local_alternatives"] = alts
        if effective_status == "missing_provider":
            info["local_alternatives"] = alts
            missing_item = {
                "id": entry["id"],
                "name_zh": entry["name_zh"],
                "required_providers": req_provs,
                "reason": reason,
                "local_alternatives": alts,
            }

    return effective_status, info, workflow_item, missing_item


def _guidance_message(
    keyword: str,
    mode: str,
    ambiguous: bool,
    matched_intents: list[dict[str, Any]],
    missing_providers: list[dict[str, Any]],
    workflows: list[dict[str, Any]],
    provider_filter: str | None,
) -> str:
    if mode == "missing_provider":
        return missing_providers[0]["reason"]
    if mode == "filtered_out":
        first = matched_intents[0]
        others = ", ".join(first.get("available_in_other_providers") or [])
        return (
            f"本机存在“{first['name_zh']}”相关算法（{others}），"
            f"当前已被 provider='{provider_filter}' 过滤。"
        )
    if mode == "related_only":
        first = matched_intents[0]
        rel = ", ".join(first.get("related_algorithms") or [])
        return (
            f"本机未注册“{first['name_zh']}”的精确业务算法，"
            f"仅返回名称相近的相关建议（{rel}）供参考。"
        )
    if mode == "workflow":
        return workflows[0]["summary"]
    if mode == "mixed":
        names = "、".join(item["name_zh"] for item in matched_intents[:4])
        return (
            f"检索词 '{keyword}' 对应多种可用性状态的业务意图（{names}），"
            "请核对各意图结果。"
        )
    if ambiguous:
        names = "、".join(item["name_zh"] for item in matched_intents[:4])
        return (
            f"检索词 '{keyword}' 存在多种可能业务意图（{names}），"
            "已按相关度返回候选算法。"
        )
    return (
        f"已匹配业务意图“{matched_intents[0]['name_zh']}”"
        "并按本机可用算法优先级排序。"
    )


def build_search_guidance(
    keyword: str,
    hits: list[IntentHit],
    *,
    all_live_ids: set[str],
    filtered_live_ids: set[str],
    provider_filter: str | None = None,
    has_direct_matches: bool = False,
    related_by_intent: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, Any]:
    """Build structured availability/workflow/missing-provider guidance."""

    if not hits:
        if has_direct_matches:
            return {
                "mode": "direct",
                "ambiguous": False,
                "matched_intents": [],
                "missing_providers": [],
                "workflows": [],
                "message": (
                    f"已通过英文或算法 ID 关键词 '{keyword}' 匹配到本机可用算法。"
                ),
            }
        return {
            "mode": "no_match",
            "ambiguous": False,
            "matched_intents": [],
            "missing_providers": [],
            "workflows": [],
            "message": (
                f"未找到与 '{keyword}' 匹配的本地 QGIS 算法或内置业务同义词；"
                "请检查关键词、尝试英文算法名或确认相关 Provider 是否已安装。"
            ),
        }

    matched_intents: list[dict[str, Any]] = []
    missing_providers: list[dict[str, Any]] = []
    workflows: list[dict[str, Any]] = []
    statuses: set[str] = set()
    rel_map = related_by_intent or {}

    for hit in hits:
        iid = hit.intent["id"]
        status, info, wf_item, miss_item = _intent_guidance_entry(
            hit,
            all_live_ids=all_live_ids,
            filtered_live_ids=filtered_live_ids,
            provider_filter=provider_filter,
            related_ids=rel_map.get(iid, ()),
        )
        statuses.add(status)
        matched_intents.append(info)
        if wf_item is not None:
            workflows.append(wf_item)
        if miss_item is not None:
            missing_providers.append(miss_item)

    ambiguous = len(hits) >= 2
    mode = next(iter(statuses)) if len(statuses) == 1 else "mixed"
    msg = _guidance_message(
        keyword,
        mode,
        ambiguous,
        matched_intents,
        missing_providers,
        workflows,
        provider_filter,
    )
    return {
        "mode": mode,
        "ambiguous": ambiguous,
        "matched_intents": matched_intents,
        "missing_providers": missing_providers,
        "workflows": workflows,
        "message": msg,
    }


def _score_live_entry(
    premade: Mapping[str, Any] | None,
    algo: Any,
    term: str,
    synthetic_score_fn: Any,
    algo_score_fn: Any,
) -> int:
    if premade is not None:
        return int(synthetic_score_fn(premade, term))
    return int(algo_score_fn(algo, term))


def _apply_direct_and_mixed_tokens(
    keyword: str,
    direct_matches: list[tuple[int, dict[str, Any] | None, Any | None, str]],
    filtered_live_map: dict[str, tuple[dict[str, Any] | None, Any | None, str]],
    synthetic_score_fn: Any,
    algo_score_fn: Any,
    keep_fn: Any,
) -> bool:
    strong_hit = False
    for score, premade, algo, aid in direct_matches:
        if score >= 100:
            keep_fn(100_000 + score, premade, algo, aid)
            strong_hit = True
        elif score >= 80:
            keep_fn(50_000 + score, premade, algo, aid)
            strong_hit = True
        elif score >= 40:
            keep_fn(10_000 + score, premade, algo, aid)
            strong_hit = True
        else:
            keep_fn(score * 10, premade, algo, aid)

    if has_cjk(keyword):
        for token in extract_ascii_tokens(keyword):
            for key, (premade, algo, aid) in filtered_live_map.items():
                tok_score = _score_live_entry(
                    premade, algo, token, synthetic_score_fn, algo_score_fn
                )
                if token == key:
                    keep_fn(100_000 + tok_score, premade, algo, aid)
                    strong_hit = True
                elif tok_score >= 80:
                    keep_fn(50_000 + tok_score, premade, algo, aid)
                    strong_hit = True
                elif tok_score >= 40:
                    keep_fn(10_000 + tok_score, premade, algo, aid)
                    strong_hit = True
    return strong_hit


def apply_synonym_search(
    keyword: str,
    provider_filter: str,
    direct_matches: list[tuple[int, dict[str, Any] | None, Any | None, str]],
    all_live_ids: set[str],
    filtered_live_map: dict[str, tuple[dict[str, Any] | None, Any | None, str]],
    *,
    synthetic_score_fn: Any,
    algo_score_fn: Any,
) -> tuple[list[tuple[int, dict[str, Any] | None, Any | None, str]], dict[str, Any]]:
    """Combine direct/mixed-ID scoring with offline synonym matching."""

    best_by_id: dict[str, tuple[int, dict[str, Any] | None, Any | None, str]] = {}

    def _keep(score: int, premade: Any, algo: Any, aid: str) -> None:
        key = aid.lower()
        prev = best_by_id.get(key)
        if prev is None or score > prev[0]:
            best_by_id[key] = (score, premade, algo, aid)

    has_strong_direct = _apply_direct_and_mixed_tokens(
        keyword,
        direct_matches,
        filtered_live_map,
        synthetic_score_fn,
        algo_score_fn,
        _keep,
    )
    hits = match_intents(keyword)
    related_by_intent: dict[str, list[str]] = {}
    for hit_idx, hit in enumerate(hits):
        entry = hit.intent
        base = hit.score * 10 + max(0, 25 - hit_idx * 5)
        curated_lower = {aid.lower() for aid in entry["algorithms"]}
        for algo_idx, aid in enumerate(entry["algorithms"]):
            target = filtered_live_map.get(aid.lower())
            if target is not None:
                premade, algo, real_id = target
                _keep(base + max(0, 40 - algo_idx * 4), premade, algo, real_id)
        if entry["availability"] != "missing_provider" and entry["english_terms"]:
            rel_ids: list[str] = []
            for premade, algo, aid in filtered_live_map.values():
                if aid.lower() in curated_lower:
                    continue
                for en_term in entry["english_terms"]:
                    en_score = _score_live_entry(
                        premade, algo, en_term, synthetic_score_fn, algo_score_fn
                    )
                    if en_score >= 8:
                        _keep(hit.score * 3 + en_score, premade, algo, aid)
                        if aid not in rel_ids:
                            rel_ids.append(aid)
            if rel_ids:
                related_by_intent[entry["id"]] = rel_ids

    guidance = build_search_guidance(
        keyword,
        hits,
        all_live_ids=all_live_ids,
        filtered_live_ids=set(filtered_live_map),
        provider_filter=provider_filter or None,
        has_direct_matches=has_strong_direct or bool(best_by_id),
        related_by_intent=related_by_intent,
    )
    return list(best_by_id.values()), guidance
