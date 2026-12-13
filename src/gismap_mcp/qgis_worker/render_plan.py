"""Pure preset/style resolution and pre-render candidate equivalence planning.

Extracted from ``layout.py`` so preset configuration, style normalization and
candidate signature computation can be unit-tested independently without PyQGIS
and shared as a single source of truth between ``layout.py`` and ``quality_loop.py``.
"""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import LayoutPreset, PresetLibrary, load_presets

from .layout_geometry import (
    LayoutError,
    _layer_path,
    _resolve_panel_token,
    choose_auto_layout_shape,
    fit_auto_cell_height,
    map_cell_rects,
    responsive_typography,
)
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
                        count = max(count, 1 + _resolve_panel_token(token, panel_count=4, panel_labels=labels))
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
        and not (isinstance(extents, (list, tuple)) and len(extents) == 3 and all(extents[1:]))
    ):
        raise LayoutError(
            "auto supports one, two or four maps, or an overview with two explicit detail extents",
            code="INVALID_PARAMETER",
        )
    return names[count]


def _fit_auto_page(
    preset: LayoutPreset,
    params: Mapping[str, Any],
    bbox: Sequence[float] | None,
) -> LayoutPreset:
    """Match frame aspect and layout shape to the study area while keeping publication width."""
    if preset.map_count not in (1, 2, 4):
        return preset
    boxes = params.get("panel_extents") or [bbox]
    if not isinstance(boxes, (list, tuple)):
        return preset
    ratios = []
    for box in boxes:
        box = bbox if box is None else box
        if (
            isinstance(box, (list, tuple))
            and len(box) == 4
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in box)
            and box[2] > box[0]
            and box[3] > box[1]
        ):
            ratios.append((box[2] - box[0]) / (box[3] - box[1]))
    if not ratios:
        return preset
    preset = replace(
        preset,
        **{
            key: {**getattr(preset, key), "visible": bool(params.get(key)) and getattr(preset, key).get("visible")}
            for key in ("title", "subtitle", "footer")
        },
    )
    ratio = math.sqrt(min(ratios) * max(ratios))
    stats = params.get("map_statistics")
    has_board = bool(isinstance(stats, Mapping) and stats.get("board"))
    design = params.get("_design") or {}
    explicit_legend_pos = design.get("legend")
    explicit_grid = bool((params.get("_reference_layout") or {}).get("grid"))
    shape = choose_auto_layout_shape(
        ratio,
        preset.width_mm,
        preset.map_count,
        has_board=has_board,
        explicit_legend_pos=explicit_legend_pos,
        explicit_grid=explicit_grid,
    )
    if shape["stack_vertical"] and preset.map_count == 2:
        cells = (
            dict(preset.map_cells[0], row=0, col=0, row_span=1, col_span=1),
            dict(preset.map_cells[1], row=1, col=0, row_span=1, col_span=1),
        )
        preset = replace(
            preset,
            rows=2,
            columns=1,
            map_cells=cells,
            map_gap_mm=max(float(preset.map_gap_mm or 3.0), 8.5),
        )
    elif shape["legend_position"] == "right" and preset.map_count == 1:
        preset = replace(
            preset,
            legend={
                **preset.legend,
                "position": "right",
                "width_mm": shape["legend_width_mm"],
                "external_only": True,
                "vertical_align": "center",
            },
        )
    rects = map_cell_rects(preset)
    rect = rects[0]
    target = fit_auto_cell_height(
        rect["width_mm"],
        ratio,
        preset.width_mm,
        map_count=preset.map_count,
        has_board=has_board,
    )
    current_grid_h = preset.rows * rect["height_mm"]
    target_grid_h = preset.rows * target
    height = round(preset.height_mm - current_grid_h + target_grid_h, 2)
    return replace(
        preset,
        page={
            **preset.page,
            "height_mm": height,
            "orientation": "portrait" if height > preset.width_mm else "landscape",
        },
    )


def _auto_style(spec: Any, default_palette: str = "crameri_batlow", relief_gamma: float | None = None) -> Any:
    if not isinstance(spec, Mapping) or not isinstance(spec.get("style"), Mapping):
        return spec
    style = spec["style"]
    renderer = str(style.get("renderer") or style.get("type") or "").lower()
    defaults = dict.fromkeys(
        ("categorized", "category", "paletted", "palette", "classified", "discrete_classes"),
        "okabe_ito",
    )
    defaults.update(
        dict.fromkeys(("graduated", "graduation", "singleband_pseudocolor", "pseudocolor"), default_palette)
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
    template = params.get("template_path") or params.get("qpt_path") or params.get("template")
    preset_name = params.get("preset") or params.get("layout_preset")
    if template:
        path = library.qpt(str(template))
        return None, path
    if not preset_name:
        preset_name = "standard_a4_landscape"
    if preset_name == "auto":
        preset_name = _auto_preset_name(params)
    return library.layout(str(preset_name)), None


def configure_preset(
    params: Mapping[str, Any],
    preset: LayoutPreset | None,
    *,
    variant: Mapping[str, Any] | None = None,
    template_path: Path | None = None,
) -> tuple[LayoutPreset | None, bool, bool]:
    """Apply all pure layout overrides (design, reference, variant, board, typography)."""

    if preset and preset.name == "journal_detail_pair" and params.get("panel_extents"):
        preset = detail_grid(preset, len(params["panel_extents"]) - 1)
    if params.get("locator") is not None:
        if (
            not preset
            or (preset.map_count != 1 and preset.name != "journal_detail_pair")
            or (params.get("map_statistics") or {}).get("ranked")
        ):
            raise LayoutError("Locator requires a single map or journal_detail_pair", code="INVALID_PARAMETER")
        preset = replace(preset, map={**preset.map, "locator": params["locator"], "adaptive_furniture": True})
    if preset and params.get("_paper_style"):
        from .series_style import harmonize
        preset = harmonize(preset)
    design = params.get("_design") or {}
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
            fonts={**preset.fonts, **{k: design[k] for k in ("title_pt", "legend_pt") if k in design}},
        )
    if preset and params.get("_reference_layout"):
        reference = params["_reference_layout"]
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
                    raise LayoutError("Reference grid and preset disagree", code="INVALID_PARAMETER")
                cells = tuple(
                    dict(cell, row=i // columns, col=i % columns, row_span=1, col_span=1)
                    for i, cell in enumerate(preset.map_cells)
                )
                height = min(245, max(92, 46 + rows * (preset.width_mm - 16) / columns * 0.76))
                preset = replace(
                    preset,
                    rows=rows,
                    columns=columns,
                    map_cells=cells,
                    page=dict(
                        preset.page,
                        height_mm=height,
                        orientation="portrait" if height > preset.width_mm else "landscape",
                    ),
                )
            preset = replace(
                preset,
                map_gap_mm=reference.get("gap_mm", preset.map_gap_mm),
                legend={**preset.legend, "width_mm": reference.get("legend_mm", 25)},
            )
    if preset and (params.get("_adaptive_furniture") or design.get("arrow_fraction")):
        preset = replace(
            preset,
            map={**preset.map, "adaptive_furniture": True},
            north_arrow={**preset.north_arrow, "fraction": design.get("arrow_fraction", 0.088)},
            legend={**preset.legend, "fit_space": True},
        )
    if preset and design.get("north_arrow"):
        preset = replace(preset, north_arrow={**preset.north_arrow, "anchor": design["north_arrow"]})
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
        preset = replace(preset, scale_bar={**preset.scale_bar, "max_fraction": design["scale_fraction"]})
    if variant and preset:
        from .quality_loop import adjust
        preset = adjust(preset, variant)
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
    automatic = template_path is None and (params.get("preset") or params.get("layout_preset")) == "auto"
    journal = preset is not None and preset.category == "journal"
    if preset and (automatic or params.get("_paper_style") or params.get("_print_width")):
        explicit_fonts = {
            k: design[k]
            for k in ("title_pt", "legend_pt", "panel_pt", "grid_pt", "scale_bar_pt")
            if k in design and design[k] is not None
        }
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
    return preset, automatic, journal


def resolve_effective_layers(
    layers_spec: Sequence[Any],
    preset: LayoutPreset | None,
    *,
    automatic: bool = False,
    journal: bool = False,
) -> list[Any]:
    """Return effective layer specs after applying automatic/journal default palettes."""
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


def _normalize_section(section: Mapping[str, Any], *, default_visible: bool = True, has_text: bool = True) -> dict[str, Any]:
    if not section.get("visible", default_visible) or not has_text:
        return {"visible": False}
    return {str(k): v for k, v in section.items()}


def normalize_preset_for_signature(preset: LayoutPreset, params: Mapping[str, Any]) -> dict[str, Any]:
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
        "title": _normalize_section(preset.title, default_visible=True, has_text=bool(params.get("title"))),
        "subtitle": _normalize_section(preset.subtitle, default_visible=False, has_text=bool(params.get("subtitle"))),
        "footer": _normalize_section(preset.footer, default_visible=False, has_text=True),
        "legend": _normalize_section(preset.legend, default_visible=True, has_text=True),
        "north_arrow": _normalize_section(preset.north_arrow, default_visible=True, has_text=True),
        "scale_bar": _normalize_section(preset.scale_bar, default_visible=True, has_text=True),
        "grid": _normalize_section(preset.grid, default_visible=True, has_text=True),
        "panel_labels": list(preset.panel_labels),
        "panel_label_pt": preset.panel_label_pt,
        "panel_label_style": dict(preset.panel_label_style),
    }


def _normalize_layer_for_signature(spec: Any, library: PresetLibrary) -> dict[str, Any]:
    path, options = _layer_path(spec)
    style = resolve_style(options.get("style"), library) if options.get("style") is not None else None
    entry: dict[str, Any] = {
        "path": _canonical_path(path),
        "name": options.get("name") or options.get("layer_name"),
        "visible": bool(options.get("visible", True)),
        "legend": bool(options.get("legend", True)),
        "style": style,
    }
    for key in ("opacity", "blend_mode", "labels", "generalize", "panel", "panel_index", "map_index"):
        if options.get(key) is not None:
            entry[key] = options[key]
    return entry


def candidate_plan_snapshot(
    params: Mapping[str, Any],
    *,
    variant: Mapping[str, Any] | None = None,
    library: PresetLibrary | None = None,
) -> dict[str, Any]:
    """Return the effective layout + style plan dict for a candidate before rendering."""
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
    effective_layers = resolve_effective_layers(layers_spec, preset, automatic=automatic, journal=journal)
    return {
        "preset": normalize_preset_for_signature(preset, effective_params) if preset else None,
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
        "layers": [_normalize_layer_for_signature(spec, lib) for spec in effective_layers],
    }


def candidate_signature(
    params: Mapping[str, Any],
    *,
    variant: Mapping[str, Any] | None = None,
    library: PresetLibrary | None = None,
) -> str:
    """Compute a deterministic SHA-256 digest of a candidate's effective layout and style."""
    snapshot = candidate_plan_snapshot(params, variant=variant, library=library)
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return sha256(encoded).hexdigest()


def can_curated_have_alternative(
    decision: Mapping[str, Any],
    base: Mapping[str, Any],
    *,
    library: PresetLibrary | None = None,
) -> tuple[bool, str | None]:
    """Determine before rendering whether ``curated`` mode can yield a distinct alternative."""
    stats = base.get("map_statistics")
    if isinstance(stats, Mapping) and "ranked" in stats:
        return False, "ranked_fixed_furniture"
    if decision.get("purpose") not in ("regional", "terrain", "statistics"):
        return False, "multi_panel_no_movable_furniture"
    lib = library or load_presets()
    preset, template_path = _resolve_preset(base, lib)
    preset, _, _ = configure_preset(base, preset, variant=None, template_path=template_path)
    if preset is None or preset.map_count != 1:
        return False, "multi_panel_no_movable_furniture"
    if not preset.north_arrow.get("visible", True):
        return False, "north_arrow_hidden"
    design = base.get("_design") or {}
    legend_visible = bool(preset.legend.get("visible", True))
    if "north_arrow" in design and ("legend" in design or not legend_visible):
        return False, "furniture_locked_by_design"
    return True, None
