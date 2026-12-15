"""Layout profile, page space and map occupancy metrics."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from gismap_mcp.utils.presets import LayoutPreset

from .layout_geometry import estimate_text_width_mm

# ---------------------------------------------------------------------------
# Centralized aesthetic configuration (no scattered magic numbers)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AdaptiveAestheticConfig:
    """Print-cartography thresholds calibrated for 89–297 mm publication pages."""

    # Geographic extent aspect thresholds (study_width / study_height)
    min_aspect: float = 0.18
    max_aspect: float = 5.5
    stack_2panel_min_aspect: float = 1.50
    tall_portrait_max_aspect: float = 0.58
    moderate_portrait_max_aspect: float = 0.82
    wide_landscape_min_aspect: float = 1.45

    # Usable page / map occupancy targets
    side_legend_min_page_width_mm: float = 115.0
    side_legend_min_width_mm: float = 26.0
    side_legend_max_width_mm: float = 52.0
    side_legend_max_width_fraction: float = 0.34
    bottom_legend_max_height_fraction: float = 0.42
    bottom_legend_min_height_mm: float = 14.0
    occupancy_switch_gain_ratio: float = 1.08

    # Legend density thresholds
    sparse_legend_max_entries: int = 5
    dense_legend_min_entries: int = 6
    legend_title_height_mm: float = 5.2
    legend_layer_header_mm: float = 4.2
    legend_row_padding_mm: float = 1.35

    # Visual hierarchy & title typography
    min_title_body_ratio: float = 1.25
    min_legible_pt: float = 6.0
    min_title_pt: float = 8.0
    max_title_pt_narrow: float = 11.5
    max_title_pt_medium: float = 13.0
    max_title_pt_wide: float = 15.0
    title_width_fill_limit: float = 0.94
    title_line_leading: float = 1.34
    title_vertical_pad_mm: float = 2.4

    # Proportional map furniture bounds (aligned with print_quality.composition)
    arrow_target_fraction: float = 0.088
    arrow_min_mm: float = 5.5
    arrow_max_mm: float = 11.5
    scale_narrow_max_fraction: float = 0.38
    scale_wide_max_fraction: float = 0.28
    furniture_clearance_mm: float = 1.6


DEFAULT_CONFIG = AdaptiveAestheticConfig()

_ALL_CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")


# ---------------------------------------------------------------------------
# Legend density & geometry profiling (pure)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LegendProfile:
    """Compact summary of visible legend content used for pre-build planning."""

    entry_count: int = 0
    layer_count: int = 0
    max_label_mm: float = 14.0
    has_continuous: bool = False
    has_title: bool = True
    legend_pt: float = 7.5
    min_height_mm: float = 0.0
    non_wrapping: bool = False

    @property
    def is_dense(self) -> bool:
        return (
            self.entry_count >= DEFAULT_CONFIG.dense_legend_min_entries
            or self.layer_count >= 3
            or (self.entry_count >= 4 and self.max_label_mm >= 26.0)
        )

    @property
    def is_sparse(self) -> bool:
        return (
            self.entry_count <= DEFAULT_CONFIG.sparse_legend_max_entries
            and self.layer_count <= 2
            and not self.has_continuous
        )


def estimate_legend_profile_from_specs(
    layer_specs: Sequence[Any],
    *,
    legend_pt: float = 7.5,
    legend_title: str | None = None,
) -> LegendProfile:
    """Estimate legend density from layer specs without requiring PyQGIS."""
    entry_count = 0
    layer_count = 0
    max_label_mm = 10.0
    has_continuous = False
    min_height_mm = 0.0
    non_wrapping = False

    for spec in layer_specs:
        if isinstance(spec, Mapping):
            if spec.get("visible") is False or spec.get("legend") is False:
                continue
            layer_count += 1
            name = str(spec.get("name") or spec.get("layer_name") or "")
            if name:
                max_label_mm = max(
                    max_label_mm, estimate_text_width_mm(name, legend_pt)
                )
            style = spec.get("style") if isinstance(spec.get("style"), Mapping) else {}
            renderer = str(style.get("renderer") or style.get("type") or "").lower()
            classes = style.get("classes")
            categories = style.get("categories")
            breaks = style.get("breaks")
            if isinstance(classes, (list, tuple)) and classes:
                entry_count += len(classes)
                for item in classes:
                    lbl = (
                        str(item.get("label", ""))
                        if isinstance(item, Mapping)
                        else str(item)
                    )
                    if lbl:
                        max_label_mm = max(
                            max_label_mm, estimate_text_width_mm(lbl, legend_pt)
                        )
            elif isinstance(categories, (list, tuple)) and categories:
                entry_count += len(categories)
                for item in categories:
                    lbl = (
                        str(item.get("label", ""))
                        if isinstance(item, Mapping)
                        else str(item)
                    )
                    if lbl:
                        max_label_mm = max(
                            max_label_mm, estimate_text_width_mm(lbl, legend_pt)
                        )
            elif isinstance(breaks, (list, tuple)) and len(breaks) >= 2:
                entry_count += len(breaks) - 1
            elif isinstance(classes, int) and classes > 0:
                entry_count += classes
            elif renderer == "bivariate":
                biv_fields = style.get("fields") or []
                entry_count += 7
                max_label_mm = max(max_label_mm, 34.0)
                non_wrapping = True
                min_height_mm = max(min_height_mm, 38.0)
                if isinstance(biv_fields, (list, tuple)):
                    for fname in biv_fields[:2]:
                        max_label_mm = max(
                            max_label_mm,
                            estimate_text_width_mm(f"{fname} →", legend_pt) + 4.0,
                        )
            elif renderer == "significance":
                entry_count += 1
                sig_lbl = str(style.get("label") or "")
                if sig_lbl:
                    max_label_mm = max(
                        max_label_mm, estimate_text_width_mm(sig_lbl, legend_pt)
                    )
            elif renderer in (
                "singleband_pseudocolor",
                "pseudocolor",
            ) and not style.get("discrete"):
                has_continuous = True
                entry_count += 5
            else:
                entry_count += 1
        else:
            layer_count += 1
            entry_count += 1

    return LegendProfile(
        entry_count=entry_count,
        layer_count=layer_count,
        max_label_mm=round(max_label_mm, 2),
        has_continuous=has_continuous,
        has_title=bool(legend_title is None or str(legend_title).strip()),
        legend_pt=float(legend_pt),
        min_height_mm=round(min_height_mm, 2),
        non_wrapping=non_wrapping,
    )


def estimate_legend_box_mm(
    profile: LegendProfile,
    *,
    position: str,
    available_width_mm: float,
    columns: int,
    symbol_width_mm: float = 4.2,
    symbol_height_mm: float = 2.8,
    column_space_mm: float = 3.0,
    box_space_mm: float = 0.8,
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> tuple[float, float]:
    """Estimate printed ``(width_mm, height_mm)`` for a legend configuration."""
    cols = max(1, min(4, int(columns)))
    entries = max(1, int(profile.entry_count))
    layers = max(1, int(profile.layer_count))
    pt = max(config.min_legible_pt, float(profile.legend_pt))
    line_mm = pt * 0.3528 * 1.28
    row_h = max(float(symbol_height_mm), line_mm) + config.legend_row_padding_mm
    title_h = config.legend_title_height_mm if profile.has_title else 0.0
    extra_layer_headers = layers if (layers > 1 or profile.entry_count > 1) else 0

    eff_cols = 1 if getattr(profile, "non_wrapping", False) else cols
    rows_per_col = math.ceil((entries + extra_layer_headers * 0.85) / eff_cols)
    if profile.has_continuous and cols == 1:
        rows_per_col = max(rows_per_col, 4)

    est_height = (
        float(box_space_mm) * 2.0
        + title_h
        + rows_per_col * row_h
        + 1.6
    )
    est_height = max(est_height, float(getattr(profile, "min_height_mm", 0.0) or 0.0))
    entry_w = float(symbol_width_mm) + max(8.0, float(profile.max_label_mm)) + 3.2
    est_width = (
        float(box_space_mm) * 2.0
        + cols * entry_w
        + max(0, cols - 1) * float(column_space_mm)
    )
    if str(position).lower() in ("left", "right"):
        est_width = max(
            config.side_legend_min_width_mm, min(est_width, available_width_mm)
        )
    else:
        est_width = min(est_width, available_width_mm)
    return round(est_width, 2), round(
        max(config.bottom_legend_min_height_mm, est_height), 2
    )


# ---------------------------------------------------------------------------
# Map occupancy & aspect match metrics (pure)
# ---------------------------------------------------------------------------

def extent_aspect_ratio(
    bbox: Sequence[float] | None,
    panel_extents: Sequence[Sequence[float] | None] | None = None,
    *,
    config: AdaptiveAestheticConfig = DEFAULT_CONFIG,
) -> float | None:
    """Compute geometric mean ``width / height`` across valid map extents."""
    boxes = (
        list(panel_extents)
        if isinstance(panel_extents, (list, tuple)) and panel_extents
        else [bbox]
    )
    ratios: list[float] = []
    for raw in boxes:
        box = bbox if raw is None else raw
        if (
            isinstance(box, (list, tuple))
            and len(box) == 4
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in box)
            and box[2] > box[0]
            and box[3] > box[1]
        ):
            ratios.append(
                (float(box[2]) - float(box[0])) / (float(box[3]) - float(box[1]))
            )
    if not ratios:
        return None
    geo_mean = math.sqrt(min(ratios) * max(ratios))
    return round(max(config.min_aspect, min(config.max_aspect, geo_mean)), 4)


def compute_map_occupancy(
    map_rects: Sequence[Mapping[str, Any]],
    page_width_mm: float,
    page_height_mm: float,
    extent_aspect: float | None,
) -> dict[str, float]:
    """Compute frame occupancy, aspect match ratio, and true data-filled occupancy.

    ``effective_occupancy`` discounts interior letterbox/pillarbox bands created
    when a map frame's aspect ratio diverges from the geographic extent aspect.
    """
    page_area = max(1.0, float(page_width_mm) * float(page_height_mm))
    frame_area = 0.0
    filled_area = 0.0
    match_ratios: list[float] = []
    for rect in map_rects:
        w = max(0.0, float(rect.get("width_mm", 0.0)))
        h = max(0.0, float(rect.get("height_mm", 0.0)))
        area = w * h
        frame_area += area
        if extent_aspect and extent_aspect > 0 and w > 0 and h > 0:
            frame_aspect = w / h
            match = min(frame_aspect / extent_aspect, extent_aspect / frame_aspect)
            match_ratios.append(match)
            filled_area += area * match
        else:
            filled_area += area
    return {
        "frame_occupancy": round(frame_area / page_area, 4),
        "effective_occupancy": round(filled_area / page_area, 4),
        "aspect_match_ratio": round(sum(match_ratios) / len(match_ratios), 4)
        if match_ratios
        else 1.0,
        "whitespace_ratio": round(max(0.0, 1.0 - filled_area / page_area), 4),
    }


def usable_page_space(preset: LayoutPreset) -> dict[str, float]:
    """Return inner usable page dimensions (mm) excluding outer margins & chrome."""
    margin = preset.margins_mm
    left = float(margin.get("left", 5.0))
    right = float(margin.get("right", 5.0))
    top = float(margin.get("top", 5.0))
    bottom = float(margin.get("bottom", 5.0))

    title = preset.title if isinstance(preset.title, Mapping) else {}
    subtitle = preset.subtitle if isinstance(preset.subtitle, Mapping) else {}
    footer = preset.footer if isinstance(preset.footer, Mapping) else {}
    grid = preset.grid if isinstance(preset.grid, Mapping) else {}

    title_h = float(title.get("height_mm", 12.0)) if title.get("visible", True) else 0.0
    subtitle_h = (
        float(subtitle.get("height_mm", 6.0)) if subtitle.get("visible") else 0.0
    )
    footer_h = float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0
    grid_pad = 0.0
    if grid.get("visible", True) and grid.get("annotations", True):
        default_pad = 3.6 if preset.width_mm <= 95.0 else 4.0
        raw = grid.get("annotation_margin_mm")
        grid_pad = float(default_pad if raw is None else raw or 0.0)

    inner_w = max(10.0, float(preset.width_mm) - left - right)
    inner_h = max(
        10.0, float(preset.height_mm) - top - bottom - title_h - subtitle_h - footer_h
    )
    return {
        "page_width_mm": round(float(preset.width_mm), 2),
        "page_height_mm": round(float(preset.height_mm), 2),
        "inner_width_mm": round(inner_w, 2),
        "inner_height_mm": round(inner_h, 2),
        "title_height_mm": round(title_h, 2),
        "subtitle_height_mm": round(subtitle_h, 2),
        "footer_height_mm": round(footer_h, 2),
        "grid_allowance_mm": round(grid_pad, 2),
    }
