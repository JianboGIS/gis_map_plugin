"""Phase 9.0 adaptive QGIS layout planning and cartographic aesthetics.

Pure-Python planner (no module-level PyQGIS imports, no stdout output) that
optimizes map occupancy, legend placement/density, title typography/hierarchy,
proportional furniture sizing, and corner/inset avoidance while strictly
honouring explicit caller locks, ``reference_layout`` measurements, templates,
and map extents.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from gismap_mcp.utils.presets import LayoutPreset

from .adaptive_legend import plan_legend_placement
from .adaptive_metrics import _ALL_CORNERS as _ALL_CORNERS
from .adaptive_metrics import (
    DEFAULT_CONFIG,
    LegendProfile,
    compute_map_occupancy,
    estimate_legend_box_mm as estimate_legend_box_mm,
    extent_aspect_ratio,
    usable_page_space,
)
from .adaptive_metrics import AdaptiveAestheticConfig as AdaptiveAestheticConfig
from .adaptive_metrics import (
    estimate_legend_profile_from_specs as estimate_legend_profile_from_specs,
)
from .layout_geometry import (
    auto_legend_columns as auto_legend_columns,
    estimate_text_width_mm,
    fit_auto_cell_height,
    map_cell_rects,
)

# ---------------------------------------------------------------------------
# Title typography, wrapping & visual hierarchy (pure)
# ---------------------------------------------------------------------------

def smart_wrap_title(text: str, available_width_mm: float, font_pt: float) -> str:
    """Wrap a long single-line title into 2 balanced lines at clean boundaries."""
    raw = str(text or "").strip()
    if not raw or "\n" in raw:
        return raw
    total_w = estimate_text_width_mm(raw, font_pt)
    if total_w <= available_width_mm * DEFAULT_CONFIG.title_width_fill_limit:
        return raw

    # Find candidate break indices (whitespace, punctuation, or CJK boundaries).
    candidates: list[tuple[int, float]] = []
    n = len(raw)
    for i in range(1, n):
        ch = raw[i]
        prev = raw[i - 1]
        is_space = ch.isspace()
        is_cjk_break = (
            ("\u3400" <= prev <= "\u9fff" or prev in "：，、·—-")
            and ("\u3400" <= ch <= "\u9fff" or ch.isalnum())
        )
        is_punct = prev in ":,;·—-" and not ch.isspace()
        if not (is_space or is_cjk_break or is_punct):
            continue
        left = raw[:i].rstrip()
        right = raw[i:].lstrip()
        if not left or not right:
            continue
        lw = estimate_text_width_mm(left, font_pt)
        rw = estimate_text_width_mm(right, font_pt)
        # Prefer balanced lines where neither line overflows and natural
        # connectors (与/及/和/的/of/and/in) start the second line or end clean.
        max_w = max(lw, rw)
        balance_pen = abs(lw - rw) * 0.45
        overflow_pen = max(0.0, max_w - available_width_mm * 0.94) * 4.0
        bonus = -2.2 if (is_space or prev in "：，、·—-") else 0.0
        if ch in "与及和":
            bonus -= 1.8
        candidates.append((i, max_w + balance_pen + overflow_pen + bonus))

    if not candidates:
        return raw
    best_i = min(candidates, key=lambda pair: pair[1])[0]
    left = raw[:best_i].rstrip()
    right = raw[best_i:].lstrip()
    if not left or not right:
        return raw
    return f"{left}\n{right}"


def _fit_title_lines(
    text, target_pt, avail_w, config, allow_wrap, title_pt_locked, body
):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    widest = max(
        (estimate_text_width_mm(line, target_pt) for line in lines), default=0.0
    )
    wrapped_text = text
    wrapped = False

    if len(lines) == 1 and widest > avail_w * config.title_width_fill_limit:
        if allow_wrap:
            candidate = smart_wrap_title(text, avail_w, target_pt)
            if "\n" in candidate:
                wrapped_text = candidate
                wrapped = True
                lines = [
                    line.strip() for line in wrapped_text.splitlines() if line.strip()
                ]
                widest = max(
                    (estimate_text_width_mm(line, target_pt) for line in lines),
                    default=0.0,
                )
        if widest > avail_w * config.title_width_fill_limit and not title_pt_locked:
            # Gently step down font size while preserving hierarchy floor.
            ratio = (avail_w * config.title_width_fill_limit) / max(1.0, widest)
            floor_pt = max(config.min_title_pt, round(body * 1.22, 1))
            scaled = math.floor(target_pt * ratio * 10.0) / 10.0
            target_pt = round(max(floor_pt, min(target_pt, scaled)), 2)

    return lines, wrapped_text, wrapped, target_pt


def plan_title_typography(
    title_text: str | None,
    available_width_mm: float,
    *,
    base_title_pt: float,
    body_pt: float,
    current_height_mm: float,
    page_width_mm: float,
    title_pt_locked: bool = False,
    allow_wrap: bool = True,
    preserve_fitted_pt: bool = False,
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Compute adaptive title font size, wrapped text, and box height.

    Guarantees:
    * Locked ``title_pt`` is never altered.
    * When unlocked, enforces visual hierarchy (``title_pt / body_pt >= 1.25``)
      unless the title cannot fit even on 2 lines.
    * Allocates exact vertical strip height so QGIS ``fit_text`` never crushes
      long titles down to 6 pt.
    """
    text = str(title_text or "").strip()
    if not text:
        return {
            "applied": False,
            "text": text,
            "wrapped": False,
            "lines": 0,
            "title_pt": round(float(base_title_pt), 2),
            "height_mm": round(float(current_height_mm), 2),
            "title_body_ratio": None,
            "locked": bool(title_pt_locked),
        }

    avail_w = max(25.0, float(available_width_mm))
    body = max(config.min_legible_pt, float(body_pt or 7.5))
    max_pt = (
        config.max_title_pt_narrow
        if page_width_mm <= 95.0
        else (
            config.max_title_pt_medium
            if page_width_mm <= 135.0
            else config.max_title_pt_wide
        )
    )
    target_pt = float(base_title_pt)
    if not title_pt_locked and not preserve_fitted_pt:
        min_hierarchy_pt = round(
            max(config.min_title_pt, body * config.min_title_body_ratio), 1
        )
        if target_pt < min_hierarchy_pt:
            target_pt = min(max_pt, min_hierarchy_pt)

    lines, wrapped_text, wrapped, target_pt = _fit_title_lines(
        text, target_pt, avail_w, config, allow_wrap, title_pt_locked, body
    )
    line_count = max(1, len(lines))
    line_height_mm = target_pt * 0.3528 * config.title_line_leading
    needed_height_mm = round(
        line_count * line_height_mm + config.title_vertical_pad_mm, 2
    )
    # Never shrink below current height for 1-line clean titles unless excess is huge;
    # always expand enough for wrapped 2-line titles so text never overflows.
    if line_count > 1:
        height_mm = round(max(float(current_height_mm), needed_height_mm), 2)
    else:
        height_mm = round(max(float(current_height_mm), needed_height_mm), 2)

    applied = bool(
        wrapped
        or abs(target_pt - float(base_title_pt)) >= 0.05
        or abs(height_mm - float(current_height_mm)) >= 0.25
    )
    return {
        "applied": applied,
        "text": wrapped_text,
        "wrapped": wrapped,
        "lines": line_count,
        "title_pt": round(target_pt, 2),
        "height_mm": height_mm,
        "title_body_ratio": round(target_pt / body, 2),
        "locked": bool(title_pt_locked),
    }


# ---------------------------------------------------------------------------
# Proportional furniture sizing & corner / inset avoidance (pure)
# ---------------------------------------------------------------------------

def _furniture_corners(north_cfg, scale_cfg, locked, has_inside_panel_label):
    # Coordinate default corners when panel badge / locator inset / scale / north
    # share a frame.
    north_anchor = str(north_cfg.get("anchor") or "top-right").lower()
    scale_anchor = str(scale_cfg.get("anchor") or "bottom-left").lower()
    occupied_corners: set[str] = set()
    if has_inside_panel_label:
        occupied_corners.add("top-left")

    # Avoid north arrow landing on top-left panel badge if unlocked.
    if (
        north_cfg.get("visible", True)
        and "north_arrow" not in locked
        and north_anchor in occupied_corners
    ):
        north_anchor = "top-right"
    if north_cfg.get("visible", True):
        occupied_corners.add(north_anchor)

    # Avoid scale bar colliding with north arrow in the same corner (e.g.
    # bottom-right/bottom-left).
    if (
        scale_cfg.get("visible", True)
        and "scale_anchor" not in locked
        and scale_anchor == north_anchor
    ):
        scale_anchor = (
            "bottom-left" if north_anchor == "bottom-right" else "bottom-right"
        )
    if scale_cfg.get("visible", True):
        occupied_corners.add(scale_anchor)

    locator_corners = rank_locator_corners(
        occupied_corners=occupied_corners,
        north_anchor=north_anchor if north_cfg.get("visible", True) else None,
        scale_anchor=scale_anchor if scale_cfg.get("visible", True) else None,
    )

    return north_anchor, scale_anchor, locator_corners


def plan_furniture_sizing(
    map_rects: Sequence[Mapping[str, Any]],
    preset: LayoutPreset,
    *,
    locked: set[str] | frozenset[str] = frozenset(),
    has_locator: bool = False,
    has_inside_panel_label: bool = False,
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Size the north arrow and scale bar and suggest corners."""
    if not map_rects:
        return {"applied": False}
    primary = map_rects[0]
    w = max(20.0, float(primary["width_mm"]))
    h = max(20.0, float(primary["height_mm"]))
    short = min(w, h)
    narrow = w < 85.0

    north_cfg = preset.north_arrow if isinstance(preset.north_arrow, Mapping) else {}
    scale_cfg = preset.scale_bar if isinstance(preset.scale_bar, Mapping) else {}

    arrow_size = float(north_cfg.get("size_mm", 9.0))
    arrow_margin = float(north_cfg.get("margin_mm", 2.0))
    if "arrow_fraction" not in locked and north_cfg.get("visible", True):
        fraction = float(north_cfg.get("fraction") or config.arrow_target_fraction)
        arrow_min = (
            4.5 if (len(map_rects) > 1 and short < 55.0) else config.arrow_min_mm
        )
        arrow_size = round(
            max(arrow_min, min(config.arrow_max_mm, short * fraction)), 2
        )
        arrow_margin = round(max(1.5, min(4.0, short * 0.028)), 2)

    scale_max_fraction = float(
        scale_cfg.get("max_fraction")
        or (
            config.scale_narrow_max_fraction
            if narrow
            else config.scale_wide_max_fraction
        )
    )
    if "scale_fraction" not in locked and scale_cfg.get("visible", True):
        # Keep scale bar compact on very narrow or short cells so it never crowds
        # corners.
        target_frac = (
            config.scale_narrow_max_fraction
            if narrow
            else config.scale_wide_max_fraction
        )
        if w < 70.0:
            target_frac = min(target_frac, 0.36)
        scale_max_fraction = round(
            min(scale_max_fraction, target_frac)
            if scale_cfg.get("max_fraction")
            else target_frac,
            3,
        )

    north_anchor, scale_anchor, locator_corners = _furniture_corners(
        north_cfg, scale_cfg, locked, has_inside_panel_label
    )
    applied = bool(
        abs(arrow_size - float(north_cfg.get("size_mm", 9.0))) >= 0.2
        or north_anchor != str(north_cfg.get("anchor") or "top-right").lower()
        or scale_anchor != str(scale_cfg.get("anchor") or "bottom-left").lower()
        or (has_locator and locator_corners[0] != "top-right")
    )
    return {
        "applied": applied,
        "north_size_mm": arrow_size,
        "north_margin_mm": arrow_margin,
        "north_anchor": north_anchor,
        "scale_max_fraction": scale_max_fraction,
        "scale_anchor": scale_anchor,
        "locator_corner_order": locator_corners,
        "narrow_frame": narrow,
    }


def rank_locator_corners(
    *,
    occupied_corners: Sequence[str] | set[str] = (),
    north_anchor: str | None = None,
    scale_anchor: str | None = None,
    legend_anchor: str | None = None,
) -> list[str]:
    """Rank locator corners, preferring unoccupied corners.

    Aesthetic preference for an inset locator when all corners are free is:
    ``top-right`` -> ``bottom-right`` -> ``top-left`` -> ``bottom-left``.
    Any corner already holding a north arrow, scale bar, panel badge, or inside
    legend is deprioritized behind free corners so insets avoid furniture collisions.
    """
    occupied = {str(c).lower() for c in occupied_corners if c}
    for anchor in (north_anchor, scale_anchor, legend_anchor):
        if anchor:
            occupied.add(str(anchor).lower())
    base_order = ("top-right", "bottom-right", "top-left", "bottom-left")
    free = [c for c in base_order if c not in occupied]
    busy = [c for c in base_order if c in occupied]
    return free + busy


def corner_coordinates_mm(
    rect: Mapping[str, float],
    width_mm: float,
    height_mm: float,
    corner: str,
    *,
    margin_mm: float = 2.0,
    bottom_clearance_mm: float = 0.0,
) -> tuple[float, float]:
    """Return ``(x_mm, y_mm)`` in frame-relative coordinates for a named corner."""
    fw = float(rect["width_mm"])
    fh = float(rect["height_mm"])
    m = float(margin_mm)
    c = str(corner).lower()
    if c == "top-left":
        return m, m
    if c == "top-right":
        return max(m, fw - width_mm - m), m
    if c == "bottom-right":
        return max(m, fw - width_mm - m), max(
            m, fh - height_mm - m - bottom_clearance_mm
        )
    # bottom-left
    return m, max(m, fh - height_mm - m - bottom_clearance_mm)


def boxes_overlap_mm(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    *,
    clearance_mm: float = 0.0,
) -> bool:
    """True when ``(x, y, w, h)`` boxes overlap or come closer than ``clearance_mm``."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    pad = float(clearance_mm)
    return (
        ax < bx + bw + pad
        and ax + aw + pad > bx
        and ay < by + bh + pad
        and ay + ah + pad > by
    )


def resolve_corner_collision(
    item_size_mm: tuple[float, float],
    rect: Mapping[str, float],
    obstacles_page_mm: Sequence[tuple[float, float, float, float]],
    preferred_corners: Sequence[str],
    *,
    margin_mm: float = 2.0,
    bottom_clearance_mm: float = 0.0,
    clearance_mm: float = DEFAULT_CONFIG.furniture_clearance_mm,
) -> tuple[str, float, float] | None:
    """Pick the first corner in ``preferred_corners`` clear of ``obstacles_page_mm``."""
    iw, ih = float(item_size_mm[0]), float(item_size_mm[1])
    rx, ry = float(rect["x_mm"]), float(rect["y_mm"])
    for corner in preferred_corners:
        bc = bottom_clearance_mm if corner.startswith("bottom") else 0.0
        rel_x, rel_y = corner_coordinates_mm(
            rect, iw, ih, corner, margin_mm=margin_mm, bottom_clearance_mm=bc
        )
        cand = (rx + rel_x, ry + rel_y, iw, ih)
        if not any(
            boxes_overlap_mm(cand, obs, clearance_mm=clearance_mm)
            for obs in obstacles_page_mm
        ):
            return corner, round(rx + rel_x, 3), round(ry + rel_y, 3)
    return None


# ---------------------------------------------------------------------------
# Unified end-to-end adaptive layout planner (pure)
# ---------------------------------------------------------------------------

def _adapt_text(
    adapted,
    automatic,
    title,
    subtitle,
    footer,
    locked_set,
    allow_title_wrap,
    paper_style,
    config,
    adjustments,
):
    # 1. Hide empty optional chrome on automatic / smart layouts (reclaims wasted
    # whitespace).
    if automatic or adapted.map.get("smart_layout"):
        chrome_updates: dict[str, Any] = {}
        for key, text_val in (
            ("title", title),
            ("subtitle", subtitle),
            ("footer", footer),
        ):
            sec = getattr(adapted, key)
            if isinstance(sec, Mapping):
                visible = bool(text_val) and bool(sec.get("visible", key == "title"))
                if visible != bool(sec.get("visible", False)):
                    chrome_updates[key] = {**sec, "visible": visible}
        if chrome_updates:
            adapted = replace(adapted, **chrome_updates)

    # 2. Title typography, hierarchy & smart wrapping.
    title_cfg = adapted.title if isinstance(adapted.title, Mapping) else {}
    title_plan: dict[str, Any] = {
        "applied": False,
        "text": str(title or "").strip(),
        "wrapped": False,
        "lines": 1 if title else 0,
        "title_pt": adapted.font("title_pt", 11.0),
        "height_mm": float(title_cfg.get("height_mm", 8.0))
        if title_cfg.get("visible", True)
        else 0.0,
        "locked": "title_pt" in locked_set,
    }
    if title_cfg.get("visible", True) and title:
        margin = adapted.margins_mm
        avail_title_w = (
            float(adapted.width_mm)
            - float(margin.get("left", 5.0))
            - float(margin.get("right", 5.0))
        )
        body_pt = adapted.font("legend_pt", 7.5)
        title_plan = plan_title_typography(
            title,
            avail_title_w,
            base_title_pt=adapted.font("title_pt", 11.0),
            body_pt=body_pt,
            current_height_mm=float(title_cfg.get("height_mm", 8.0)),
            page_width_mm=adapted.width_mm,
            title_pt_locked=("title_pt" in locked_set),
            allow_wrap=allow_title_wrap,
            preserve_fitted_pt=paper_style,
            config=config,
        )
        if title_plan["applied"]:
            new_fonts = dict(adapted.fonts)
            if "title_pt" not in locked_set:
                new_fonts["title_pt"] = title_plan["title_pt"]
            new_title = {**title_cfg, "height_mm": title_plan["height_mm"]}
            adapted = replace(adapted, fonts=new_fonts, title=new_title)
            adjustments.append("title_typography")
    return adapted, title_plan


def _stack_panels(
    adapted,
    automatic,
    allow_page_resize,
    has_board,
    locked_set,
    aspect,
    config,
    adjustments,
):
    # 3. Aspect-driven 2-panel stacking (only for auto presets without a board or
    # series grid).
    stacked_vertical = False
    if (
        automatic
        and allow_page_resize
        and adapted.map_count == 2
        and not has_board
        and not adapted.map.get("shared_extent")
        and "grid" not in locked_set
        and aspect is not None
        and aspect >= config.stack_2panel_min_aspect
    ):
        cells = (
            dict(adapted.map_cells[0], row=0, col=0, row_span=1, col_span=1),
            dict(adapted.map_cells[1], row=1, col=0, row_span=1, col_span=1),
        )
        gap_mm = (
            float(adapted.map_gap_mm or 3.0)
            if "map_gap_mm" in locked_set
            else max(float(adapted.map_gap_mm or 3.0), 8.5)
        )
        adapted = replace(
            adapted,
            rows=2,
            columns=1,
            map_cells=cells,
            map_gap_mm=gap_mm,
        )
        stacked_vertical = True
        adjustments.append("stack_2panel_vertical")
    return adapted, stacked_vertical


def _adapt_legend(
    adapted,
    automatic,
    aspect,
    profile,
    allow_page_resize,
    has_board,
    locked_set,
    allow_legend_position_switch,
    config,
    adjustments,
):
    # 4. Adaptive legend placement, columns & strip/side sizing.
    preserve_split = (
        not automatic
        and isinstance(adapted.legend, Mapping)
        and adapted.legend.get("split_layer") is False
    )
    legend_plan = plan_legend_placement(
        adapted,
        aspect,
        profile,
        automatic=allow_page_resize,
        has_board=has_board,
        locked=locked_set,
        allow_position_switch=allow_legend_position_switch,
        preserve_split_layer=preserve_split,
        config=config,
    )
    if legend_plan.get("visible") and legend_plan.get("applied"):
        new_legend = dict(adapted.legend)
        new_legend["position"] = legend_plan["position"]
        if legend_plan["position"] == "right":
            if "legend_width_mm" not in locked_set:
                new_legend["width_mm"] = legend_plan["width_mm"]
            new_legend["vertical_align"] = "center"
            new_legend["external_only"] = True
        else:
            if "legend_width_mm" not in locked_set:
                new_legend["min_height_mm"] = legend_plan["min_height_mm"]
            if legend_plan["external_only"] and "legend" not in locked_set:
                new_legend["external_only"] = True
        if not legend_plan.get("locked_columns"):
            new_legend["columns"] = legend_plan["columns"]
            # Allow multi-column single-layer legends unless explicitly disabled on
            # non-auto
            # presets.
            if (
                not preserve_split
                and legend_plan["columns"] > 1
                and profile.layer_count == 1
            ):
                new_legend["split_layer"] = True
        adapted = replace(adapted, legend=new_legend)
        adjustments.append(f"legend_{legend_plan['position']}_{legend_plan['columns']}col")
    return adapted, legend_plan


def _fit_page_height(
    adapted, allow_page_resize, aspect, config, has_board, adjustments
):
    # 5. Automatic page height fitting (strictly only when allow_page_resize=True).
    if (
        allow_page_resize
        and adapted.map_count in (1, 2, 3, 4, 6)
        and aspect is not None
    ):
        rects_now = map_cell_rects(adapted)
        if rects_now:
            target_cell_h = fit_auto_cell_height(
                rects_now[0]["width_mm"],
                aspect,
                adapted.width_mm,
                map_count=adapted.map_count,
                has_board=has_board,
            )
            if (
                adapted.map_count > 1
                and adapted.panel_label_style.get("position") == "below"
            ):
                target_cell_h = round(target_cell_h + 6.5, 2)
            current_grid_h = adapted.rows * float(rects_now[0]["height_mm"])
            target_grid_h = adapted.rows * float(target_cell_h)
            new_height = round(
                max(70.0, adapted.height_mm - current_grid_h + target_grid_h), 2
            )
            if abs(new_height - adapted.height_mm) >= 0.5:
                adapted = replace(
                    adapted,
                    page={
                        **adapted.page,
                        "height_mm": new_height,
                        "orientation": "portrait"
                        if new_height > adapted.width_mm
                        else "landscape",
                    },
                )
                adjustments.append("fit_page_height")
    return adapted


def _adapt_furniture(adapted, locked_set, has_locator, config, adjustments):
    # 6. Proportional map furniture sizing & corner coordination (north arrow, scale
    # bar, inset).
    final_rects = map_cell_rects(adapted)
    has_inside_badge = bool(
        adapted.panel_labels
        and adapted.panel_label_style.get("position") != "below"
        and not adapted.map.get("smart_layout")
    )
    furniture_plan = plan_furniture_sizing(
        final_rects,
        adapted,
        locked=locked_set,
        has_locator=has_locator,
        has_inside_panel_label=has_inside_badge,
        config=config,
    )
    if furniture_plan.get("applied"):
        new_north = dict(adapted.north_arrow)
        new_scale = dict(adapted.scale_bar)
        if "arrow_fraction" not in locked_set and new_north.get("visible", True):
            new_north["size_mm"] = furniture_plan["north_size_mm"]
            new_north["margin_mm"] = furniture_plan["north_margin_mm"]
        if "north_arrow" not in locked_set and new_north.get("visible", True):
            new_north["anchor"] = furniture_plan["north_anchor"]
        if "scale_fraction" not in locked_set and new_scale.get("visible", True):
            new_scale["max_fraction"] = furniture_plan["scale_max_fraction"]
        if "scale_anchor" not in locked_set and new_scale.get("visible", True):
            new_scale["anchor"] = furniture_plan["scale_anchor"]
        adapted = replace(adapted, north_arrow=new_north, scale_bar=new_scale)
        adjustments.append("furniture_proportions")
    return adapted, final_rects, furniture_plan


def _layout_report(
    adapted, final_rects, aspect, adjustments, allow_page_resize, stacked_vertical,
    before_occ, legend_plan, title_plan, furniture_plan, locked_set,
):
    after_occ = compute_map_occupancy(
        final_rects, adapted.width_mm, adapted.height_mm, aspect
    )
    space_after = usable_page_space(adapted)

    report: dict[str, Any] = {
        "applied": bool(adjustments),
        "mode": "automatic" if allow_page_resize else "in_page_adaptive",
        "extent_aspect": aspect,
        "stacked_vertical": stacked_vertical,
        "page_orientation": "portrait"
        if adapted.height_mm > adapted.width_mm
        else "landscape",
        "usable_space_mm": space_after,
        "before_occupancy": before_occ,
        "after_occupancy": after_occ,
        "map_occupancy": after_occ["effective_occupancy"],
        "frame_occupancy": after_occ["frame_occupancy"],
        "aspect_match_ratio": after_occ["aspect_match_ratio"],
        "whitespace_ratio": after_occ["whitespace_ratio"],
        "legend_plan": legend_plan,
        "title_plan": title_plan,
        "furniture_plan": furniture_plan,
        "locked_options": sorted(locked_set),
        "adjustments": adjustments,
    }
    return report


def plan_adaptive_layout(
    preset: LayoutPreset,
    *,
    bbox: Sequence[float] | None,
    panel_extents: Sequence[Sequence[float] | None] | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    footer: str | None = None,
    legend_profile: LegendProfile | None = None,
    automatic: bool = False,
    allow_page_resize: bool = False,
    allow_legend_position_switch: bool = True,
    allow_title_wrap: bool = True,
    has_board: bool = False,
    has_locator: bool = False,
    paper_style: bool = False,
    locked: Sequence[str] | set[str] | frozenset[str] = (),
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> tuple[LayoutPreset, dict[str, Any]]:
    """Produce an adapted ``LayoutPreset`` and structured Phase 9.0 diagnostics.

    Strictly preserves:
    * All locked keys in ``locked``.
    * Fixed page width/height when ``allow_page_resize`` is ``False``.
    * Multi-panel grid when ``"grid"`` is locked (e.g. via ``reference_layout``).
    * Existing ``split_layer=False`` contracts on non-auto presets.
    """
    locked_set = frozenset(str(k) for k in (locked or ()))
    aspect = extent_aspect_ratio(bbox, panel_extents, config=config)
    profile = legend_profile or LegendProfile(legend_pt=preset.font("legend_pt", 7.5))

    before_rects = map_cell_rects(preset)
    before_occ = compute_map_occupancy(
        before_rects, preset.width_mm, preset.height_mm, aspect
    )

    adapted = preset
    adjustments: list[str] = []

    adapted, title_plan = _adapt_text(
        adapted,
        automatic,
        title,
        subtitle,
        footer,
        locked_set,
        allow_title_wrap,
        paper_style,
        config,
        adjustments,
    )

    adapted, stacked_vertical = _stack_panels(
        adapted,
        automatic,
        allow_page_resize,
        has_board,
        locked_set,
        aspect,
        config,
        adjustments,
    )

    adapted, legend_plan = _adapt_legend(
        adapted,
        automatic,
        aspect,
        profile,
        allow_page_resize,
        has_board,
        locked_set,
        allow_legend_position_switch,
        config,
        adjustments,
    )

    adapted = _fit_page_height(
        adapted, allow_page_resize, aspect, config, has_board, adjustments
    )

    adapted, final_rects, furniture_plan = _adapt_furniture(
        adapted, locked_set, has_locator, config, adjustments,
    )

    return adapted, _layout_report(
        adapted, final_rects, aspect, adjustments, allow_page_resize, stacked_vertical,
        before_occ, legend_plan, title_plan, furniture_plan, locked_set,
    )
