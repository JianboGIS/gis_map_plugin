"""Compare side and bottom legend candidates against map occupancy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from gismap_mcp.utils.presets import LayoutPreset

from .adaptive_metrics import (
    DEFAULT_CONFIG,
    AdaptiveAestheticConfig,
    LegendProfile,
    compute_map_occupancy,
    estimate_legend_box_mm,
    usable_page_space,
)
from .layout_geometry import auto_legend_columns, map_cell_rects


def _right_legend(
    preset, extent_aspect, profile, legend, locked_cols, config, locked_size
):
    symbol_w = float(legend.get("symbol_width_mm", 4.2))
    symbol_h = float(legend.get("symbol_height_mm", 2.8))
    col_space = float(legend.get("column_space_mm", 3.0))
    box_space = float(legend.get("box_space_mm", 0.8))

    space = usable_page_space(preset)
    inner_w = space["inner_width_mm"]
    inner_h = space["inner_height_mm"]
    max_side_w = min(
        config.side_legend_max_width_mm, inner_w * config.side_legend_max_width_fraction
    )
    raw_w = symbol_w + max(10.0, profile.max_label_mm) + box_space * 2.0 + 4.5
    width_mm = float(legend.get("width_mm", 32.0)) if locked_size else round(
        max(config.side_legend_min_width_mm, min(max_side_w, raw_w)), 2
    )
    cols = (
        int(legend.get("explicit_columns") or legend.get("columns", 1))
        if locked_cols
        else auto_legend_columns(
            profile.entry_count,
            width_mm,
            profile.max_label_mm,
            position="right",
            symbol_width_mm=symbol_w,
            column_space_mm=col_space,
        )
    )
    est_w, est_h = estimate_legend_box_mm(
        profile,
        position="right",
        available_width_mm=width_mm,
        columns=cols,
        symbol_width_mm=symbol_w,
        symbol_height_mm=symbol_h,
        column_space_mm=col_space,
        box_space_mm=box_space,
        config=config,
    )
    if not locked_size and est_w > width_mm and max_side_w > width_mm:
        width_mm = round(min(max_side_w, est_w + 1.0), 2)
    cand_preset = replace(
        preset,
        legend={**legend, "position": "right", "width_mm": width_mm, "columns": cols},
    )
    rects = map_cell_rects(cand_preset)
    occ = compute_map_occupancy(rects, preset.width_mm, preset.height_mm, extent_aspect)
    fits = est_h <= max(10.0, inner_h - 1.0)
    return {
        "position": "right",
        "columns": cols,
        "width_mm": width_mm,
        "min_height_mm": float(legend.get("min_height_mm", 18.0)),
        "estimated_width_mm": est_w,
        "estimated_height_mm": est_h,
        "fits": fits,
        "occupancy": occ,
        "external_only": True,
    }


def _strip_occupancy(preset, legend, cols, height, extent_aspect):
    candidate = replace(
        preset,
        legend={
            **legend,
            "position": "bottom",
            "min_height_mm": height,
            "columns": cols,
        },
    )
    return compute_map_occupancy(
        map_cell_rects(candidate), preset.width_mm, preset.height_mm, extent_aspect
    )


def _bottom_legend(
    preset,
    extent_aspect,
    profile,
    legend,
    locked_cols,
    config,
    automatic,
    preserve_split_layer,
    allow_position_switch,
    locked_size,
):
    symbol_w = float(legend.get("symbol_width_mm", 4.2))
    symbol_h = float(legend.get("symbol_height_mm", 2.8))
    col_space = float(legend.get("column_space_mm", 3.0))
    box_space = float(legend.get("box_space_mm", 0.8))

    space = usable_page_space(preset)
    inner_w = space["inner_width_mm"]
    inner_h = space["inner_height_mm"]
    cols = (
        int(legend.get("explicit_columns") or legend.get("columns", 1))
        if locked_cols
        else auto_legend_columns(
            profile.entry_count,
            inner_w,
            profile.max_label_mm,
            position="bottom",
            symbol_width_mm=symbol_w,
            column_space_mm=col_space,
        )
    )
    # Preserve multi-layer single-column-per-layer balance when split_layer is
    # explicitly False.
    if preserve_split_layer and not locked_cols and profile.layer_count >= 2:
        cols = min(cols, profile.layer_count)
    est_w, est_h = estimate_legend_box_mm(
        profile,
        position="bottom",
        available_width_mm=inner_w,
        columns=cols,
        symbol_width_mm=symbol_w,
        symbol_height_mm=symbol_h,
        column_space_mm=col_space,
        box_space_mm=box_space,
        config=config,
    )
    max_strip = max(
        config.bottom_legend_min_height_mm,
        inner_h * config.bottom_legend_max_height_fraction,
    )
    if automatic:
        strip_h = round(
            max(config.bottom_legend_min_height_mm, min(max_strip, est_h + 1.2)), 2
        )
    else:
        # On fixed-height pages, expand moderately to prevent clipping; only tighten
        # dead excess when doing so genuinely increases data-filled effective occupancy
        # (never enlarge a frame beyond the data's aspect just to create white
        # letterbox bands).
        orig_h = float(legend.get("min_height_mm", 28.0))
        if est_h > orig_h:
            strip_h = round(min(max_strip, est_h + 1.2), 2)
        elif allow_position_switch and orig_h - est_h > 8.0 and not locked_size:
            tighter_h = round(max(config.bottom_legend_min_height_mm, est_h + 2.5), 2)
            orig_occ = _strip_occupancy(preset, legend, cols, orig_h, extent_aspect)
            tight_occ = _strip_occupancy(
                preset, legend, cols, tighter_h, extent_aspect
            )
            strip_h = (
                tighter_h
                if tight_occ["effective_occupancy"]
                > orig_occ["effective_occupancy"] + 0.01
                else round(orig_h, 2)
            )
        else:
            strip_h = round(orig_h, 2)
    cand_preset = replace(
        preset,
        legend={
            **legend,
            "position": "bottom",
            "min_height_mm": strip_h,
            "columns": cols,
        },
    )
    rects = map_cell_rects(cand_preset)
    occ = compute_map_occupancy(rects, preset.width_mm, preset.height_mm, extent_aspect)
    fits = est_h <= max_strip + 1.5
    return {
        "position": "bottom",
        "columns": cols,
        "width_mm": round(inner_w, 2),
        "min_height_mm": strip_h,
        "estimated_width_mm": est_w,
        "estimated_height_mm": est_h,
        "fits": fits,
        "occupancy": occ,
        "external_only": bool(legend.get("external_only", False)),
    }


def _choose_legend(
    orig_pos,
    bottom_cand,
    right_cand,
    can_consider_side,
    extent_aspect,
    automatic,
    profile,
    config,
):
    chosen = (
        right_cand if (orig_pos == "right" and right_cand is not None) else bottom_cand
    )
    reason = "preset_default"

    if can_consider_side and right_cand is not None and extent_aspect is not None:
        if automatic:
            # Automatic page height adapts to extent aspect:
            # - Truly tall portrait (<=0.58): side legend eliminates vertical bloat.
            # - Moderate portrait (<=0.82) with dense legend: side legend avoids
            # tall bottom
            # strip & crowding.
            # - Sparse legend on moderate portrait (>0.58): keep bottom
            # (smart_layout can tuck
            # inside empty corner!).
            if extent_aspect <= config.tall_portrait_max_aspect:
                chosen = right_cand
                reason = "tall_portrait_side_legend"
            elif (
                extent_aspect <= config.moderate_portrait_max_aspect
                and profile.is_dense
                and right_cand["fits"]
            ):
                chosen = right_cand
                reason = "portrait_dense_side_legend"
            else:
                chosen = bottom_cand
                reason = "aspect_balanced_bottom_legend"
        else:
            # Fixed page size: pick whichever gives higher effective data occupancy
            # (with hysteresis so clean defaults stay stable).
            b_eff = bottom_cand["occupancy"]["effective_occupancy"]
            r_eff = right_cand["occupancy"]["effective_occupancy"]
            if orig_pos == "right":
                if (
                    extent_aspect >= config.wide_landscape_min_aspect
                    and bottom_cand["fits"]
                    and b_eff >= r_eff * config.occupancy_switch_gain_ratio
                ):
                    chosen = bottom_cand
                    reason = "wide_extent_bottom_occupancy_gain"
                elif not right_cand["fits"] and bottom_cand["fits"]:
                    chosen = bottom_cand
                    reason = "side_legend_overflow_avoidance"
            else:
                if (
                    (
                        extent_aspect <= config.tall_portrait_max_aspect
                        or (
                            extent_aspect <= config.moderate_portrait_max_aspect
                            and profile.is_dense
                        )
                    )
                    and right_cand["fits"]
                    and r_eff >= b_eff * config.occupancy_switch_gain_ratio
                ):
                    chosen = right_cand
                    reason = "portrait_extent_side_occupancy_gain"
                elif not bottom_cand["fits"] and right_cand["fits"]:
                    chosen = right_cand
                    reason = "bottom_legend_overflow_avoidance"
    return chosen, reason


def _legend_report(
    chosen, reason, locked_pos, locked_cols, profile, legend, orig_pos
):
    # For very dense legends on smart single-map layouts, avoid stuffing 10+ classes
    # inside the map frame where they obscure features and trigger review85 collisions.
    force_external = chosen["external_only"]
    if (
        not locked_pos
        and chosen["position"] == "bottom"
        and profile.entry_count >= 9
        and not legend.get("inset_side")
    ):
        force_external = True
        reason = f"{reason}+dense_external"

    return {
        "visible": True,
        "applied": bool(
            chosen["position"] != orig_pos
            or chosen["columns"] != int(legend.get("columns", 1))
            or abs(chosen["min_height_mm"] - float(legend.get("min_height_mm", 18.0)))
            >= 1.0
            or (
                chosen["position"] == "right"
                and abs(chosen["width_mm"] - float(legend.get("width_mm", 50.0))) >= 1.0
            )
            or force_external != bool(legend.get("external_only", False))
        ),
        "position": chosen["position"],
        "columns": chosen["columns"],
        "width_mm": chosen["width_mm"],
        "min_height_mm": chosen["min_height_mm"],
        "estimated_width_mm": chosen["estimated_width_mm"],
        "estimated_height_mm": chosen["estimated_height_mm"],
        "fits": chosen["fits"],
        "external_only": force_external,
        "reason": reason,
        "entry_count": profile.entry_count,
        "layer_count": profile.layer_count,
        "max_label_mm": profile.max_label_mm,
        "dense": profile.is_dense,
        "locked_position": locked_pos,
        "locked_columns": locked_cols,
    }


def plan_legend_placement(
    preset: LayoutPreset,
    extent_aspect: float | None,
    profile: LegendProfile,
    *,
    automatic: bool,
    has_board: bool = False,
    locked: set[str] | frozenset[str] = frozenset(),
    allow_position_switch: bool = True,
    preserve_split_layer: bool = False,
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Optimize legend side (``bottom`` vs ``right``), columns and reserved space.

    Respects explicit locks (``legend``, ``legend_columns``, ``legend_width_mm``,
    ``legend_pt``) and never switches legend position on multi-panel or board
    layouts where side/bottom geometry is structural.
    """
    legend = dict(preset.legend) if isinstance(preset.legend, Mapping) else {}
    if not legend.get("visible", True):
        return {"visible": False, "applied": False}

    locked_pos = "legend" in locked or "legend_width_mm" in locked or has_board
    locked_cols = (
        "legend_columns" in locked or legend.get("explicit_columns") is not None
    )
    locked_size = "legend_width_mm" in locked

    orig_pos = str(legend.get("position") or "bottom").lower()
    can_consider_side = (
        allow_position_switch
        and not locked_pos
        and preset.map_count == 1
        and float(preset.width_mm) >= config.side_legend_min_page_width_mm
        and not preset.map.get("shared_extent")
    )

    bottom_cand = _bottom_legend(
        preset,
        extent_aspect,
        profile,
        legend,
        locked_cols,
        config,
        automatic,
        preserve_split_layer,
        allow_position_switch,
        locked_size,
    )
    right_cand = None
    if can_consider_side or orig_pos == "right":
        right_cand = _right_legend(
            preset, extent_aspect, profile, legend, locked_cols, config, locked_size,
        )
    chosen, reason = _choose_legend(
        orig_pos,
        bottom_cand,
        right_cand,
        can_consider_side,
        extent_aspect,
        automatic,
        profile,
        config,
    )

    return _legend_report(
        chosen, reason, locked_pos, locked_cols, profile, legend, orig_pos
    )
