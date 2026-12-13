"""Pure preset/style resolution and pre-render candidate equivalence planning.

Extracted from ``layout.py`` so preset configuration, style normalization and
candidate signature computation can be unit-tested independently without PyQGIS
and shared as a single source of truth between ``layout.py`` and ``quality_loop.py``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

from gismap_mcp.utils.presets import LayoutPreset, PresetLibrary, load_presets

from .adaptive_layout import (
    LegendProfile,
    estimate_legend_profile_from_specs,
    plan_adaptive_layout,
)
from .layout_geometry import (
    LayoutError,
    _layer_path,
    _resolve_panel_token,
    multi_panel_grid_for_width,
    responsive_typography,
)
from .layout_geometry import choose_auto_layout_shape as choose_auto_layout_shape
from .layout_geometry import fit_auto_cell_height as fit_auto_cell_height
from .layout_geometry import map_cell_rects as map_cell_rects
from .multiscale import detail_grid


def _canonical_path(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))


def resolve_style(spec: Any, library: PresetLibrary) -> dict[str, Any] | None:
    """Resolve an inline style dict or a ``.qml`` path reference."""

    if spec is None:
        return None
    if isinstance(spec, Mapping):
        return {str(k): v for k, v in spec.items()}
    text = str(spec)
    if text.lower().endswith(".qml"):
        path = Path(text).expanduser()
        if not path.is_file():
            # Allow a bare style name relative to a preset directory?  No:
            # silently guessing would mask a typo, so raise a clear error.
            raise LayoutError(
                f"QML style file not found: {path}",
                code="QML_NOT_FOUND",
                details={"path": str(path)},
            )
        return {"qml_path": str(path.resolve())}
    raise LayoutError(
        "Layer styles must be a style object or a .qml path",
        code="INVALID_STYLE",
        details={"value": text},
    )


def _auto_preset_name(params: Mapping[str, Any]) -> str:
    labels = params.get("panel_labels") or []
    if isinstance(labels, str):
        labels = [s.strip() for s in re.split("[,;]", labels) if s.strip()]
    count = 1
    for entries in (labels, params.get("panel_layers"), params.get("panel_extents")):
        if isinstance(entries, (list, tuple)):
            count = max(count, len(entries))
    for spec in params.get("layers", []):
        if isinstance(spec, Mapping):
            for key in ("panel", "panel_index", "map_index"):
                value = spec.get(key)
                if value is not None:
                    for token in value if isinstance(value, (list, tuple)) else [value]:
                        count = max(
                            count,
                            1
                            + _resolve_panel_token(
                                token, panel_count=4, panel_labels=labels
                            ),
                        )
                    break
    names = {
        1: "cn_journal_double_portrait",
        2: "cn_journal_compare_2x1_portrait",
        3: "atlas_detail_2",
        4: "atlas_compare_2x2",
    }
    extents = params.get("panel_extents")
    if (
        isinstance(extents, (list, tuple))
        and 2 <= len(extents) <= 7
        and count == len(extents)
        and count != 3
        and extents[0] is None
        and all(extents[1:])
    ):
        return "journal_detail_pair"
    if count not in names or (
        count == 3
        and not (
            isinstance(extents, (list, tuple))
            and len(extents) == 3
            and all(extents[1:])
        )
    ):
        raise LayoutError(
            "auto supports one, two or four maps, or an overview "
            "with two explicit detail extents",
            code="INVALID_PARAMETER",
        )
    return names[count]


def locked_options_from_params(params: Mapping[str, Any]) -> set[str]:
    """Collect explicit layout locks, including ranked mode."""
    opts = (
        params.get("quality_loop")
        if isinstance(params.get("quality_loop"), Mapping)
        else {}
    )
    design = {
        **(params.get("_design") if isinstance(params.get("_design"), Mapping) else {}),
        **(opts.get("design") if isinstance(opts.get("design"), Mapping) else {}),
    }
    feedback = (
        opts.get("visual_feedback")
        if isinstance(opts.get("visual_feedback"), Mapping)
        else {}
    )
    ref_layout = {
        **(
            params.get("_reference_layout")
            if isinstance(params.get("_reference_layout"), Mapping)
            else {}
        ),
        **(
            opts.get("reference_layout")
            if isinstance(opts.get("reference_layout"), Mapping)
            else {}
        ),
    }
    locked = {str(k) for k, v in design.items() if v is not None}
    locked.update(str(k) for k, v in feedback.items() if v is not None)
    if "legend_mm" in ref_layout:
        locked.add("legend_width_mm")
    if "gap_mm" in ref_layout:
        locked.add("map_gap_mm")
    if "grid" in ref_layout:
        locked.add("grid")
    if "frame_mm" in ref_layout:
        locked.add("frame_mm")
    stats = params.get("map_statistics")
    if isinstance(stats, Mapping) and "ranked" in stats:
        locked.update(
            {
                "north_arrow",
                "legend",
                "legend_columns",
                "scale_fraction",
                "arrow_fraction",
                "scale_anchor",
            }
        )
    return locked


def _fit_auto_page(
    preset: LayoutPreset,
    params: Mapping[str, Any],
    bbox: Sequence[float] | None,
    *,
    legend_profile: LegendProfile | None = None,
    locked: set[str] | frozenset[str] | None = None,
) -> LayoutPreset:
    """Fit frames to the study area at the publication width."""
    adapted, _ = plan_adaptive_for_render(
        preset,
        params,
        bbox,
        automatic=True,
        legend_profile=legend_profile,
        locked=locked,
    )
    return adapted


def _adaptive_locks(params, locked, variant):
    effective_locked = set(locked_options_from_params(params))
    if locked:
        effective_locked.update(locked)
    if isinstance(variant, Mapping):
        if variant.get("locked"):
            effective_locked.update(str(k) for k in variant["locked"])
        # Preserve explicit variant furniture/title choices during quality_loop
        # candidate
        # comparison.
        if variant.get("name") in ("alternative", "visual", "repair") or variant.get(
            "review85"
        ):
            if (
                variant.get("north_arrow")
                or (variant.get("preferences") or {}).get("north_arrow")
                or (variant.get("actions") or {}).get("north_anchor")
            ):
                effective_locked.add("north_arrow")
            if (
                variant.get("legend")
                or (variant.get("preferences") or {}).get("legend")
                or (variant.get("actions") or {}).get("legend_external")
            ):
                effective_locked.add("legend")
            if (variant.get("actions") or {}).get(
                "legend_columns"
            ) is not None or variant.get("name") == "alternative":
                effective_locked.add("legend_columns")
            if (variant.get("actions") or {}).get("title_pt_delta") is not None:
                effective_locked.add("title_pt")
            if (variant.get("actions") or {}).get("legend_pt_delta") is not None:
                effective_locked.add("legend_pt")
            if (variant.get("actions") or {}).get("scale_anchor") is not None:
                effective_locked.add("scale_anchor")
            if (variant.get("actions") or {}).get("scale_max_fraction") is not None:
                effective_locked.add("scale_fraction")
            if (variant.get("actions") or {}).get("north_scale") is not None:
                effective_locked.add("arrow_fraction")
    return effective_locked


def plan_adaptive_for_render(
    preset: LayoutPreset,
    params: Mapping[str, Any],
    bbox: Sequence[float] | None,
    *,
    automatic: bool = False,
    legend_profile: LegendProfile | None = None,
    locked: set[str] | frozenset[str] | None = None,
    variant: Mapping[str, Any] | None = None,
) -> tuple[LayoutPreset, dict[str, Any]]:
    """Run Phase 9.0 adaptive planning for a preset layout, respecting all locks."""
    stats = params.get("map_statistics")
    if isinstance(stats, Mapping) and "ranked" in stats:
        return preset, {"applied": False, "reason": "ranked_fixed_layout"}
    has_board = bool(isinstance(stats, Mapping) and stats.get("board"))
    has_locator = params.get("locator") is not None or "locator" in preset.map
    effective_locked = _adaptive_locks(params, locked, variant)
    in_quality_loop = bool(params.get("_adaptive_layout"))
    smart = bool(preset.map.get("smart_layout"))
    # Only rewrite legend side or auto-wrap title for auto presets or quality_loop runs;
    # keep direct static/user presets untouched for backward compatibility.
    allow_full = bool(automatic or in_quality_loop)
    if not allow_full and not smart and not has_locator:
        return preset, {"applied": False, "reason": "static_preset_preserved"}

    profile = legend_profile
    if profile is None:
        raw_layers = params.get("layers") or []
        if isinstance(raw_layers, (str, Mapping)):
            raw_layers = [raw_layers]
        profile = estimate_legend_profile_from_specs(
            raw_layers,
            legend_pt=preset.font("legend_pt", 7.5),
            legend_title=params.get("legend_title"),
        )
    allow_resize = bool(
        (automatic and preset.map_count in (1, 2, 4))
        or (
            preset.map.get("shared_extent")
            and preset.map_count in (2, 3, 4, 6)
            and (
                params.get("_print_width") is not None
                or preset.map.get("narrow_stacked")
                or has_board
            )
        )
    )
    adapted, report = plan_adaptive_layout(
        preset,
        bbox=bbox,
        panel_extents=params.get("panel_extents"),
        title=params.get("title"),
        subtitle=params.get("subtitle"),
        footer=params.get("footer"),
        legend_profile=profile,
        automatic=automatic,
        allow_page_resize=allow_resize,
        allow_legend_position_switch=allow_full,
        allow_title_wrap=allow_full,
        has_board=has_board,
        has_locator=has_locator,
        paper_style=bool(params.get("_paper_style")),
        locked=effective_locked,
    )
    return adapted, report


def _auto_style(
    spec: Any,
    default_palette: str = "crameri_batlow",
    relief_gamma: float | None = None,
) -> Any:
    if not isinstance(spec, Mapping) or not isinstance(spec.get("style"), Mapping):
        return spec
    style = spec["style"]
    renderer = str(style.get("renderer") or style.get("type") or "").lower()
    defaults = dict.fromkeys(
        (
            "categorized",
            "category",
            "paletted",
            "palette",
            "classified",
            "discrete_classes",
        ),
        "okabe_ito",
    )
    defaults.update(
        dict.fromkeys(
            ("graduated", "graduation", "singleband_pseudocolor", "pseudocolor"),
            default_palette,
        )
    )
    if renderer not in defaults or style.get("palette") not in (None, "auto"):
        return spec
    selected = {**style, "palette": defaults[renderer]}
    if (
        relief_gamma is not None
        and renderer in ("singleband_pseudocolor", "pseudocolor")
        and not style.get("discrete")
        and str(style.get("stretch")).lower() != "log"
    ):
        selected.setdefault("gamma", relief_gamma)
    return {**spec, "style": selected}


def _resolve_preset(
    params: Mapping[str, Any],
    library: PresetLibrary,
) -> tuple[LayoutPreset | None, Path | None]:
    template = (
        params.get("template_path") or params.get("qpt_path") or params.get("template")
    )
    preset_name = params.get("preset") or params.get("layout_preset")
    if template:
        path = library.qpt(str(template))
        return None, path
    if not preset_name:
        preset_name = "standard_a4_landscape"
    if preset_name == "auto":
        preset_name = _auto_preset_name(params)
    return library.layout(str(preset_name)), None


def _apply_layout_design(params, preset, design):
    if preset and preset.name == "journal_detail_pair" and params.get("panel_extents"):
        preset = detail_grid(preset, len(params["panel_extents"]) - 1)
    if params.get("locator") is not None:
        if (
            not preset
            or (preset.map_count != 1 and preset.name != "journal_detail_pair")
            or (params.get("map_statistics") or {}).get("ranked")
        ):
            raise LayoutError(
                "Locator requires a single map or journal_detail_pair",
                code="INVALID_PARAMETER",
            )
        preset = replace(
            preset,
            map={
                **preset.map,
                "locator": params["locator"],
                "adaptive_furniture": True,
            },
        )
    if preset and params.get("_paper_style"):
        from .series_style import harmonize
        preset = harmonize(preset)
    if design and preset:
        grid = dict(preset.grid)
        if design.get("ticks"):
            grid.update(
                frame=design["ticks"],
                frame_width_mm=1.7,
                frame_pen_mm=grid.get("frame_pen_mm") or 0.24,
            )
        panel = dict(preset.panel_label_style)
        if design.get("captions"):
            panel.update(position=design["captions"])
        preset = replace(
            preset,
            grid=grid,
            panel_label_style=panel,
            panel_label_pt=design.get("panel_pt", preset.panel_label_pt),
            fonts={
                **preset.fonts,
                **{k: design[k] for k in ("title_pt", "legend_pt") if k in design},
            },
        )
    return preset


def _apply_reference_geometry(preset, ref_cfg, requested_width, board_cfg):
    if preset and ref_cfg:
        reference = ref_cfg
        pen = reference.get("frame_mm", 0.2)
        preset = replace(
            preset,
            grid={**preset.grid, "frame_pen_mm": pen},
            map={**preset.map, "reference_pen_mm": pen},
        )
        if preset.map.get("shared_extent"):
            if reference.get("grid"):
                rows, columns = reference["grid"]
                if rows * columns != preset.map_count:
                    raise LayoutError(
                        "Reference grid and preset disagree", code="INVALID_PARAMETER"
                    )
                cells = tuple(
                    dict(
                        cell, row=i // columns, col=i % columns, row_span=1, col_span=1
                    )
                    for i, cell in enumerate(preset.map_cells)
                )
                ref_w = float(requested_width or preset.width_mm)
                if board_cfg and board_cfg.get("placement") == "right":
                    ref_w = max(85.0, ref_w - 59.0)
                height = min(245, max(92, 46 + rows * (ref_w - 16) / columns * 0.76))
                preset = replace(
                    preset,
                    rows=rows,
                    columns=columns,
                    map_cells=cells,
                    page=dict(
                        preset.page,
                        height_mm=height,
                        orientation="portrait" if height > ref_w else "landscape",
                    ),
                )
            legend_update = (
                {**preset.legend, "width_mm": reference["legend_mm"]}
                if "legend_mm" in reference
                else {**preset.legend, "width_mm": preset.legend.get("width_mm", 25)}
            )
            preset = replace(
                preset,
                map_gap_mm=reference.get("gap_mm", preset.map_gap_mm),
                legend=legend_update,
            )
    return preset


def _fit_panel_grid(preset, ref_cfg, requested_width, board_cfg, design):
    if preset and preset.map_count > 1:
        grid_locked = bool(ref_cfg and "grid" in ref_cfg)
        legend_locked = bool(
            (design.get("legend") is not None)
            or (ref_cfg and "legend_mm" in ref_cfg)
        )
        target_page_w = float(requested_width or preset.width_mm)
        map_zone_w = (
            target_page_w - 59.0
            if (board_cfg and board_cfg.get("placement") == "right")
            else target_page_w
        )
        if map_zone_w <= 98.0 and not grid_locked:
            new_rows, new_cols = multi_panel_grid_for_width(
                preset.map_count,
                map_zone_w,
                current_rows=preset.rows,
                current_cols=preset.columns,
                grid_locked=False,
            )
            if (new_rows, new_cols) != (preset.rows, preset.columns):
                cells = tuple(
                    dict(
                        cell,
                        row=i // new_cols,
                        col=i % new_cols,
                        row_span=1,
                        col_span=1,
                    )
                    for i, cell in enumerate(preset.map_cells)
                )
                new_h = min(
                    260.0,
                    max(110.0, 44.0 + new_rows * (map_zone_w - 12.0) / new_cols * 0.80),
                )
                preset = replace(
                    preset,
                    rows=new_rows,
                    columns=new_cols,
                    map_cells=cells,
                    map={**preset.map, "narrow_stacked": True},
                    page=dict(
                        preset.page,
                        height_mm=round(new_h, 2),
                        orientation="portrait" if new_h > map_zone_w else "landscape",
                    ),
                )
        need_bottom_legend = (
            (
                map_zone_w <= 105.0
                or (board_cfg and board_cfg.get("placement") == "right")
            )
            and not legend_locked
            and preset.legend.get("visible", True)
            and str(preset.legend.get("position") or "right").lower() == "right"
        )
        if need_bottom_legend:
            preset = replace(
                preset,
                legend={
                    **preset.legend,
                    "position": "bottom",
                    "columns_auto": True,
                    "horizontal_align": "center",
                    "min_height_mm": float(preset.legend.get("min_height_mm", 22.0)),
                    "box_space_mm": min(
                        float(preset.legend.get("box_space_mm", 0.8)), 0.8
                    ),
                    "symbol_height_mm": min(
                        float(preset.legend.get("symbol_height_mm", 2.6)), 2.6
                    ),
                    "filter_by_map": False,
                },
            )
        if map_zone_w <= 98.0:
            compact_margins = {
                side: min(float(val), 3.0)
                for side, val in preset.margins_mm.items()
            }
            new_grid = dict(preset.grid)
            if new_grid.get("annotations", True):
                raw_am = new_grid.get("annotation_margin_mm")
                if raw_am is None or float(raw_am) > 3.2:
                    new_grid["annotation_margin_mm"] = 3.2
            preset = replace(preset, margins_mm=compact_margins, grid=new_grid)
    return preset


def _apply_furniture_design(params, preset, design):
    if preset and (params.get("_adaptive_furniture") or design.get("arrow_fraction")):
        preset = replace(
            preset,
            map={**preset.map, "adaptive_furniture": True},
            north_arrow={
                **preset.north_arrow,
                "fraction": design.get("arrow_fraction", 0.088),
            },
            legend={**preset.legend, "fit_space": True},
        )
    if preset and design.get("north_arrow"):
        preset = replace(
            preset, north_arrow={**preset.north_arrow, "anchor": design["north_arrow"]}
        )
    if preset and design.get("legend"):
        preset = replace(
            preset,
            legend={
                **preset.legend,
                "fit_space": True,
                "external_only": False,
                "inset_side": design["legend"],
            },
        )
    if preset and design.get("legend_columns"):
        preset = replace(
            preset,
            legend={
                **preset.legend,
                "columns": design["legend_columns"],
                "explicit_columns": design["legend_columns"],
            },
        )
    if preset and design.get("scale_fraction"):
        preset = replace(
            preset,
            scale_bar={**preset.scale_bar, "max_fraction": design["scale_fraction"]},
        )
    return preset


def _reserve_board(params, preset):
    if preset and (
        params.get("_print_width")
        or isinstance(params.get("map_statistics"), dict)
        and "board" in params["map_statistics"]
    ):
        from .board import reserve
        try:
            width = params.get("_print_width")
            stats = params.get("map_statistics")
            # Linked details share one legend and use a two-column overview.
            if (
                preset.name == "journal_detail_pair"
                and preset.columns == 4
                and not stats
                and width
                and width >= 180
            ):
                preset = replace(preset, page=dict(preset.page, width_mm=width))
            else:
                preset = reserve(preset, width, stats)
        except ValueError as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
    return preset


def _apply_typography(
    params, preset, automatic, journal, design, variant_font_overrides
):
    if preset and (
        automatic or params.get("_paper_style") or params.get("_print_width")
    ):
        explicit_fonts = {
            k: design[k]
            for k in ("title_pt", "legend_pt", "panel_pt", "grid_pt", "scale_bar_pt")
            if k in design and design[k] is not None
        }
        for k, v in variant_font_overrides.items():
            if k not in explicit_fonts and v is not None:
                explicit_fonts[k] = v
        effective_width = float(params.get("_print_width") or preset.width_mm)
        # Keep the journal series caption size when no print width was chosen.
        if params.get("_paper_style") and not params.get("_print_width"):
            explicit_fonts.setdefault("panel_pt", preset.panel_label_pt)
        typo = responsive_typography(
            effective_width,
            lang=str(params.get("lang") or "zh"),
            explicit_fonts=explicit_fonts,
        )
        preset = replace(
            preset,
            fonts={
                **preset.fonts,
                "title_pt": typo["title_pt"],
                "subtitle_pt": typo["subtitle_pt"],
                "legend_pt": typo["legend_pt"],
                "grid_pt": typo["grid_pt"],
                "scale_bar_pt": typo["scale_bar_pt"],
                "footer_pt": typo["footer_pt"],
            },
            panel_label_pt=typo["panel_label_pt"],
        )
    return preset


def configure_preset(
    params: Mapping[str, Any],
    preset: LayoutPreset | None,
    *,
    variant: Mapping[str, Any] | None = None,
    template_path: Path | None = None,
) -> tuple[LayoutPreset | None, bool, bool]:
    """Apply layout overrides to a preset."""

    design = params.get("_design") or {}
    preset = _apply_layout_design(params, preset, design)
    stats_cfg = (
        params.get("map_statistics")
        if isinstance(params.get("map_statistics"), Mapping)
        else None
    )
    board_cfg = (
        stats_cfg.get("board")
        if isinstance(stats_cfg, Mapping)
        and isinstance(stats_cfg.get("board"), Mapping)
        else None
    )
    requested_width = params.get("_print_width")
    ref_cfg = (
        params.get("_reference_layout")
        if isinstance(params.get("_reference_layout"), Mapping)
        else None
    )
    preset = _apply_reference_geometry(preset, ref_cfg, requested_width, board_cfg)
    preset = _fit_panel_grid(preset, ref_cfg, requested_width, board_cfg, design)
    preset = _apply_furniture_design(params, preset, design)
    variant_font_overrides: dict[str, Any] = {}
    if variant and preset:
        from .quality_loop import adjust
        before_fonts = dict(preset.fonts)
        preset = adjust(preset, variant)
        if variant.get("review85"):
            for k in ("title_pt", "legend_pt", "panel_pt", "grid_pt", "scale_bar_pt"):
                if k in preset.fonts and preset.fonts.get(k) != before_fonts.get(k):
                    variant_font_overrides[k] = preset.fonts[k]
    preset = _reserve_board(params, preset)
    automatic = (
        template_path is None
        and (params.get("preset") or params.get("layout_preset")) == "auto"
    )
    journal = preset is not None and preset.category == "journal"
    preset = _apply_typography(
        params, preset, automatic, journal, design, variant_font_overrides,
    )
    return preset, automatic, journal


def resolve_effective_layers(
    layers_spec: Sequence[Any],
    preset: LayoutPreset | None,
    *,
    automatic: bool = False,
    journal: bool = False,
) -> list[Any]:
    """Apply automatic or journal palettes to layer specs."""
    layers = list(layers_spec)
    if (automatic or journal) and preset is not None:
        return [
            _auto_style(
                spec,
                preset.map.get("default_palette", "crameri_batlow"),
                preset.map.get("relief_gamma"),
            )
            for spec in layers
        ]
    return layers


def _normalize_section(
    section: Mapping[str, Any], *, default_visible: bool = True, has_text: bool = True
) -> dict[str, Any]:
    if not section.get("visible", default_visible) or not has_text:
        return {"visible": False}
    return {str(k): v for k, v in section.items()}


def normalize_preset_for_signature(
    preset: LayoutPreset, params: Mapping[str, Any]
) -> dict[str, Any]:
    """Normalize a configured LayoutPreset into an equivalence-comparable dict."""
    return {
        "name": preset.name,
        "category": preset.category,
        "page": dict(preset.page),
        "margins_mm": dict(preset.margins_mm),
        "rows": preset.rows,
        "columns": preset.columns,
        "map_cells": [dict(c) for c in preset.map_cells],
        "map_gap_mm": preset.map_gap_mm,
        "map": dict(preset.map),
        "fonts": dict(preset.fonts),
        "title": _normalize_section(
            preset.title, default_visible=True, has_text=bool(params.get("title"))
        ),
        "subtitle": _normalize_section(
            preset.subtitle,
            default_visible=False,
            has_text=bool(params.get("subtitle")),
        ),
        "footer": _normalize_section(
            preset.footer, default_visible=False, has_text=True
        ),
        "legend": _normalize_section(
            preset.legend, default_visible=True, has_text=True
        ),
        "north_arrow": _normalize_section(
            preset.north_arrow, default_visible=True, has_text=True
        ),
        "scale_bar": _normalize_section(
            preset.scale_bar, default_visible=True, has_text=True
        ),
        "grid": _normalize_section(preset.grid, default_visible=True, has_text=True),
        "panel_labels": list(preset.panel_labels),
        "panel_label_pt": preset.panel_label_pt,
        "panel_label_style": dict(preset.panel_label_style),
    }


def _normalize_layer_for_signature(spec: Any, library: PresetLibrary) -> dict[str, Any]:
    path, options = _layer_path(spec)
    style = (
        resolve_style(options.get("style"), library)
        if options.get("style") is not None
        else None
    )
    entry: dict[str, Any] = {
        "path": _canonical_path(path),
        "name": options.get("name") or options.get("layer_name"),
        "visible": bool(options.get("visible", True)),
        "legend": bool(options.get("legend", True)),
        "style": style,
    }
    for key in (
        "opacity",
        "blend_mode",
        "labels",
        "generalize",
        "panel",
        "panel_index",
        "map_index",
    ):
        if options.get(key) is not None:
            entry[key] = options[key]
    return entry


def candidate_plan_snapshot(
    params: Mapping[str, Any],
    *,
    variant: Mapping[str, Any] | None = None,
    library: PresetLibrary | None = None,
) -> dict[str, Any]:
    """Build the effective layout and style plan before rendering."""
    lib = library or load_presets()
    effective_params = dict(params)
    if variant and "wrap" in variant:
        effective_params["title"] = variant["wrap"]
    layers_spec = effective_params.get("layers") or []
    if isinstance(layers_spec, (str, Mapping)):
        layers_spec = [layers_spec]
    preset, template_path = _resolve_preset(effective_params, lib)
    preset, automatic, journal = configure_preset(
        effective_params, preset, variant=variant, template_path=template_path
    )
    effective_layers = resolve_effective_layers(
        layers_spec, preset, automatic=automatic, journal=journal
    )
    return {
        "preset": normalize_preset_for_signature(preset, effective_params)
        if preset
        else None,
        "template_path": _canonical_path(template_path) if template_path else None,
        "title": effective_params.get("title"),
        "subtitle": effective_params.get("subtitle"),
        "footer": effective_params.get("footer"),
        "legend_title": effective_params.get("legend_title"),
        "lang": effective_params.get("lang"),
        "panel_labels": effective_params.get("panel_labels"),
        "panel_layers": effective_params.get("panel_layers"),
        "panel_extents": effective_params.get("panel_extents"),
        "locator": effective_params.get("locator"),
        "map_statistics": effective_params.get("map_statistics"),
        "scale_adaptive": bool(effective_params.get("scale_adaptive")),
        "layers": [
            _normalize_layer_for_signature(spec, lib) for spec in effective_layers
        ],
    }


def candidate_signature(
    params: Mapping[str, Any],
    *,
    variant: Mapping[str, Any] | None = None,
    library: PresetLibrary | None = None,
) -> str:
    """Hash the effective layout and style with SHA-256."""
    snapshot = candidate_plan_snapshot(params, variant=variant, library=library)
    encoded = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def can_curated_have_alternative(
    decision: Mapping[str, Any],
    base: Mapping[str, Any],
    *,
    library: PresetLibrary | None = None,
) -> tuple[bool, str | None]:
    """Check whether curated mode can yield a distinct alternative."""
    stats = base.get("map_statistics")
    if isinstance(stats, Mapping) and "ranked" in stats:
        return False, "ranked_fixed_furniture"
    if decision.get("purpose") not in ("regional", "terrain", "statistics"):
        return False, "multi_panel_no_movable_furniture"
    lib = library or load_presets()
    preset, template_path = _resolve_preset(base, lib)
    preset, _, _ = configure_preset(
        base, preset, variant=None, template_path=template_path
    )
    if preset is None or preset.map_count != 1:
        return False, "multi_panel_no_movable_furniture"
    if not preset.north_arrow.get("visible", True):
        return False, "north_arrow_hidden"
    design = base.get("_design") or {}
    legend_visible = bool(preset.legend.get("visible", True))
    if "north_arrow" in design and ("legend" in design or not legend_visible):
        return False, "furniture_locked_by_design"
    return True, None
