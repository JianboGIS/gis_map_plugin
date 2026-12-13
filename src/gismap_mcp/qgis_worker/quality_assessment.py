"""Evaluate print evidence and propose bounded layout repairs."""

import json
from collections import Counter

MAX_REVIEW85_REPAIRS = 2
_REVIEW85_KINDS = frozenset(
    {"text", "label", "title", "legend", "map", "scale", "north", "inset", "other"}
)


def review85_summary(exported):
    """Extract the primary Phase 8.5 ``layout_review`` payload from an export report."""
    if not isinstance(exported, dict):
        return None
    direct = exported.get("layout_review")
    if isinstance(direct, dict):
        return direct
    entries = exported.get("exports") or []
    for fmt_pref in ("png", None):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if fmt_pref is not None and entry.get("format") != fmt_pref:
                continue
            lr = (entry.get("review") or {}).get("layout_review")
            if isinstance(lr, dict):
                return lr
    return None


def has_review85_defects(row):
    """Check for collisions, overflow or missing labels in review85."""
    if not isinstance(row, dict):
        return False
    lr = row.get("layout_review")
    if not isinstance(lr, dict) or not lr.get("available"):
        return False
    return bool(
        int(lr.get("collision_count", 0)) > 0
        or bool(lr.get("overflow"))
        or int(lr.get("missing_labels", 0)) > 0
    )


def _review85_item_kind(item_id, flagged_items):
    info = (flagged_items or {}).get(item_id)
    if isinstance(info, dict) and info.get("kind") in _REVIEW85_KINDS:
        return info["kind"]
    if isinstance(item_id, str) and ":" in item_id:
        prefix = item_id.split(":", 1)[0].strip().lower()
        if prefix in _REVIEW85_KINDS:
            return prefix
    return "other"


def _wrap_title_text(title):
    if not isinstance(title, str) or len(title) < 12 or "\n" in title:
        return None
    mid = len(title) // 2
    breaks = [
        i for i, ch in enumerate(title) if ch.isspace() or "\u3400" <= ch <= "\u9fff"
    ]
    if not breaks:
        return None
    pos = min(breaks, key=lambda i: abs(i - mid) - (3 if title[i] in "与及和" else 0))
    if len(title) / 4 < pos < len(title) * .75:
        return title[:pos].rstrip() + "\n" + title[pos:].lstrip()
    return None


def _north_actions(row, step, locked_set, collision_kinds, actions):
    current_north = (
        row.get("visual", {}).get("positions", {}).get("north_arrow", "top-right")
    )
    if "north_arrow" not in locked_set:
        if step == 1:
            actions["north_anchor"] = (
                "top-left" if current_north != "top-left" else "top-right"
            )
        else:
            if "scale" not in collision_kinds:
                actions["north_anchor"] = "bottom-right"
            else:
                actions["north_anchor"] = (
                    "top-right" if current_north == "top-left" else "top-left"
                )
        actions["north_margin_mm"] = 3.0 if step == 1 else 4.0
    if "arrow_fraction" not in locked_set and (
        step >= 2
        or "north_arrow" in locked_set
        or "label" in collision_kinds
        or "inset" in collision_kinds
    ):
        actions["north_scale"] = 0.82 if step == 1 else 0.72


def _repair_actions(
    row, base, step, locked_set, overflow_kinds, collision_kinds, lr,
    missing_labels, collision_pairs, collision_count,
):
    actions = {}
    triggers = []
    wrap_title = None

    # 1. Title / text overflow or collision.
    if (
        "title" in overflow_kinds
        or "title" in collision_kinds
        or "text" in overflow_kinds
    ):
        triggers.append("title_overflow_or_collision")
        wrap_title = _wrap_title_text(base.get("title"))
        if wrap_title:
            actions["title_height_bump_mm"] = 5.0
        else:
            actions["title_height_bump_mm"] = 2.5 if step == 1 else 4.5
        if "title_pt" not in locked_set:
            actions["title_pt_delta"] = -1.5 if step == 1 else -2.5

    # 2. Legend overflow or collision.
    if "legend" in overflow_kinds or "legend" in collision_kinds:
        triggers.append("legend_overflow_or_collision")
        if "legend" not in locked_set:
            actions["legend_external"] = True
        if "legend_columns" not in locked_set:
            actions["legend_columns"] = 2 if step == 1 else 3
        if "legend" in overflow_kinds and "legend_width_mm" not in locked_set:
            actions["legend_expand_mm"] = 9.0 if step == 1 else 14.0
            page_mm = lr.get("page_mm")
            if (
                step >= 2
                and "legend" not in locked_set
                and isinstance(page_mm, (list, tuple))
                and len(page_mm) == 2
                and float(page_mm[0]) >= 115.0
                and len(base.get("panel_layers") or []) <= 1
                and not (
                    isinstance(base.get("map_statistics"), dict)
                    and base["map_statistics"].get("board")
                )
            ):
                actions["legend_position"] = "right"
        if "legend_pt" not in locked_set and (
            step >= 2 or "legend" in locked_set or "legend" in overflow_kinds
        ):
            actions["legend_pt_delta"] = -1.0 if step == 1 else -1.5

    # 3. North arrow collision or overflow.
    if "north" in overflow_kinds or "north" in collision_kinds:
        triggers.append("north_collision_or_overflow")
        _north_actions(row, step, locked_set, collision_kinds, actions)
    # 4. Scale bar collision or overflow.
    if "scale" in overflow_kinds or "scale" in collision_kinds:
        triggers.append("scale_collision_or_overflow")
        if "scale_anchor" not in locked_set and any(
            k in collision_kinds for k in ("legend", "north", "inset", "label")
        ):
            actions["scale_anchor"] = "bottom-right" if step == 1 else "bottom-left"
        if "scale_fraction" not in locked_set:
            actions["scale_max_fraction"] = 0.22 if step == 1 else 0.17
        if "scale" in overflow_kinds or step >= 2:
            actions["scale_bottom_clearance_mm"] = 4.0 if step == 1 else 5.0

    # 5. Locator inset collision or overflow.
    if "inset" in overflow_kinds or "inset" in collision_kinds:
        triggers.append("inset_collision_or_overflow")
        if "legend" not in locked_set and "legend_external" not in actions:
            actions["legend_external"] = True
        if "north_arrow" not in locked_set and "north_anchor" not in actions:
            actions["north_anchor"] = "top-left" if step == 1 else "bottom-right"

    # 6. Label crowding, missing labels, or generic untracked collisions.
    if (
        missing_labels > 0
        or ("label", "label") in collision_pairs
        or (collision_count > 0 and not actions and not wrap_title)
    ):
        triggers.append("label_crowding_or_missing")
        if "legend" not in locked_set and "legend_external" not in actions:
            actions["legend_external"] = True
        if "scale_fraction" not in locked_set and "scale_max_fraction" not in actions:
            actions["scale_max_fraction"] = 0.22 if step == 1 else 0.17
        if (
            "arrow_fraction" not in locked_set
            and "north_scale" not in actions
            and step >= 2
        ):
            actions["north_scale"] = 0.80

    return actions, triggers, wrap_title


def propose_review85_repair(row, base, locked, *, step=1, tried_actions=()):
    """Propose a bounded, layout-only correction from ``review85`` diagnostics.

    Strictly respects ``locked`` options and never alters layer data, styles,
    classification breaks, fields, extents or filenames.
    """
    if step > MAX_REVIEW85_REPAIRS or not has_review85_defects(row):
        return None
    lr = row["layout_review"]
    locked_set = set(locked or ())
    flagged = lr.get("flagged_items") or {}
    collisions = lr.get("collisions") or []
    overflow = lr.get("overflow") or []
    collision_count = int(lr.get("collision_count", 0))
    missing_labels = int(lr.get("missing_labels", 0))

    overflow_kinds = {_review85_item_kind(item_id, flagged) for item_id in overflow}
    collision_kinds = set()
    collision_pairs = set()
    for pair in collisions:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            ka = _review85_item_kind(pair[0], flagged)
            kb = _review85_item_kind(pair[1], flagged)
            collision_kinds.update((ka, kb))
            collision_pairs.add(tuple(sorted((ka, kb))))

    actions, triggers, wrap_title = _repair_actions(
        row, base, step, locked_set, overflow_kinds, collision_kinds, lr,
        missing_labels, collision_pairs, collision_count,
    )
    if not actions and not wrap_title:
        return None
    action_key = json.dumps(
        {"actions": actions, "wrap": wrap_title}, sort_keys=True, ensure_ascii=False
    )
    if action_key in set(tried_actions):
        return None
    proposal = {
        "name": f"review85_fix_{step}",
        "review85": True,
        "step": int(step),
        "triggers": sorted(set(triggers)),
        "actions": actions,
        "locked": sorted(locked_set),
        "_action_key": action_key,
    }
    if wrap_title:
        proposal["wrap"] = wrap_title
    return proposal


def check_regression_guard(candidate, baseline):
    """Return regression reasons if ``candidate`` regresses compared to ``baseline``."""
    if baseline is None or candidate is baseline:
        return []
    if not candidate.get("export_ok"):
        return ["export_failed"]
    if not baseline.get("export_ok"):
        return []
    reasons = []
    if (candidate.get("labels") or 0) < (baseline.get("labels") or 0):
        reasons.append("lost_labels")
    if len(candidate.get("layout_problems") or []) > len(
        baseline.get("layout_problems") or []
    ):
        reasons.append("more_layout_problems")
    base_lr = baseline.get("layout_review")
    cand_lr = candidate.get("layout_review")
    if (
        isinstance(base_lr, dict)
        and base_lr.get("available")
        and isinstance(cand_lr, dict)
        and cand_lr.get("available")
    ):
        if int(cand_lr.get("collision_count", 0)) > int(
            base_lr.get("collision_count", 0)
        ):
            reasons.append("more_collisions")
        if len(cand_lr.get("overflow") or []) > len(base_lr.get("overflow") or []):
            reasons.append("more_overflow")
        if int(cand_lr.get("missing_labels", 0)) > int(
            base_lr.get("missing_labels", 0)
        ):
            reasons.append("more_missing_labels")
        if float(cand_lr.get("score", 0.0)) < float(base_lr.get("score", 0.0)):
            reasons.append("lower_review85_score")
    if not baseline.get("warnings") and bool(candidate.get("warnings")):
        reasons.append("new_warnings")
    return reasons


def assessment(created, exported):
    """Score layout evidence separately from export failures."""
    from .print_quality import composition, distribution, evaluate

    layout = created["layout"]
    page = layout["page"]
    coverage = sum(m["rect_mm"]["height_mm"] * m["rect_mm"]["width_mm"]
                   for m in layout["maps"]) / (page["height_mm"] * page["width_mm"])
    warnings = Counter()
    counts = []
    for entry in exported["exports"]:
        review = entry["review"]
        warnings |= Counter(w["code"] for w in review["warnings"])
        counts.append(sum(m["label_count"] or 0 for m in review["maps"]))
    reductions = [1 - a["to_pt"] / a["from_pt"] for a in layout["adjustments"]
                  if a["action"] == "fit_text" and a["from_pt"] > 0]
    drift = max(
        (
            layer.get("generalization", {}).get("changed_fraction", 0)
            for layer in created["layers"]
        ),
        default=0,
    )
    png = next((e["path"] for e in exported["exports"] if e["format"] == "png"), None)
    evidence = distribution(png) if png else {}
    quality, design = evaluate({**layout.get("typography", {}), **evidence})
    geometry, costs = composition(quality, layout)
    mixed = bool(layout.get("ranked") or layout.get("map_statistics"))
    layout_review = review85_summary(exported)
    penalties = {
        **design,
        **costs,
        "warnings": sum(
            n * (4 if code in ("high_whitespace", "similar_adjacent_colors") else 20)
            for code, n in warnings.items()
        ),
        "unused_page": 0 if mixed else round(max(0, 0.85 - coverage) * 30, 2),
        "font_reduction": round(max(reductions, default=0) * 25, 2),
        "changed_cells": round(drift * 50, 2),
    }
    if isinstance(layout_review, dict) and layout_review.get("available"):
        lr_score = float(layout_review.get("score", 100.0))
        if (
            int(layout_review.get("collision_count", 0)) > 0
            or bool(layout_review.get("overflow"))
            or int(layout_review.get("missing_labels", 0)) > 0
            or lr_score < 100.0
        ):
            penalties["layout_review"] = round(max(0.0, 100.0 - lr_score) * 0.35, 2)
    series = {
        e["format"]: e["review"]["series"]
        for e in exported["exports"]
        if e["review"].get("series")
    }
    result = dict(
        export_ok=bool(exported["ok"]),
        warnings=dict(warnings),
        labels=min(counts),
        series=series,
        print_quality=quality,
        composition=geometry,
        frame_fraction=round(coverage, 4),
        penalties=penalties,
        page_mm=page,
        layout_problems=exported["layout_problems"],
        preset=created["preset"],
    )
    if layout_review is not None:
        result["layout_review"] = layout_review
    adaptive_info = layout.get("adaptive_layout")
    if isinstance(adaptive_info, dict):
        result["adaptive_layout"] = {
            k: adaptive_info[k]
            for k in (
                "applied",
                "mode",
                "extent_aspect",
                "page_orientation",
                "map_occupancy",
                "frame_occupancy",
                "aspect_match_ratio",
                "whitespace_ratio",
                "adjustments",
                "inset_avoidance",
            )
            if k in adaptive_info
        }
    return result


def _repair(rows, title):
    triggers = sorted({code for row in rows for code in row["warnings"]})
    if not triggers:
        return None
    proposal = {"name": "repair", "triggers": triggers}
    if (
        isinstance(title, str)
        and len(title) >= 12
        and "\n" not in title
        and (
            "text_overflow" in triggers
            or rows[0]["penalties"].get("font_reduction", 0) > 4
        )
    ):
        mid = len(title) // 2
        breaks = [
            i
            for i, ch in enumerate(title)
            if ch.isspace() or "\u3400" <= ch <= "\u9fff"
        ]
        if breaks:
            pos = min(
                breaks, key=lambda i: abs(i - mid) - (3 if title[i] in "与及和" else 0)
            )
            if len(title) / 4 < pos < len(title) * .75:
                proposal["wrap"] = title[:pos].rstrip() + "\n" + title[pos:].lstrip()
    if proposal.get("wrap") or {"layout_overlap", "legend_overflow"}.intersection(
        triggers
    ):
        return proposal
    return None


def _curated_alternative(baseline, design):
    """Only move visible, unlocked furniture to a different corner."""
    positions = baseline.get("visual", {}).get("positions", {})
    moves = {}
    for key, edge in (("north_arrow", "top"), ("legend", "bottom")):
        if key in design or key not in positions:
            continue
        side = "left" if positions[key].endswith("right") else "right"
        moves[key] = f"{edge}-{side}"
    return dict(name="alternative", curated=True, **moves) if moves else None
