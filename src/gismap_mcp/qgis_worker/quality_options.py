"""Validate quality search inputs and apply layout variants."""

from dataclasses import replace

from .layout import LayoutError, _auto_preset_name


def _invalid(message):
    raise LayoutError(message, code="INVALID_PARAMETER")


def _continuous(layer):
    return (
        isinstance(layer, dict)
        and not _context(layer)
        and isinstance(layer.get("style"), dict)
        and layer["style"].get("renderer") in ("pseudocolor", "singleband_pseudocolor")
    )


def _context(layer):
    return isinstance(layer, dict) and layer.get("context_layer") is True


def _revise_layers(layers, design):
    revised = []
    for layer in layers:
        if "context_opacity" in design and _context(layer):
            layer = dict(layer, opacity=design["context_opacity"])
        elif design.get("palette") is not None and _continuous(layer):
            layer = dict(layer, style=dict(layer["style"], palette=design["palette"]))
        revised.append(layer)
    return revised


def _validate_options(params):
    opts = params["quality_loop"]
    if not isinstance(opts, dict) or set(opts) - {
        "purpose",
        "dpi",
        "column",
        "visual_feedback",
        "reference_layout",
        "mode",
        "reuse",
        "compact",
        "paper_style",
        "print_width_mm",
        "design",
    }:
        _invalid("Unknown quality_loop option")
    if opts.get("mode", "publication") not in (
        "fast",
        "standard",
        "publication",
        "curated",
    ):
        _invalid("mode must be fast, standard, curated or publication")
    if any(
        type(opts.get(k, False)) is not bool
        for k in ("reuse", "compact", "paper_style")
    ):
        _invalid("reuse, compact and paper_style must be booleans")
    width = opts.get("print_width_mm", 180)
    if type(width) not in (int,float) or not 85 <= width <= 220:
        _invalid("print_width_mm must be between 85 and 220")
    geometry = opts.get("reference_layout", {})
    if isinstance(geometry, dict) and "grid" in geometry:
        geometry = dict(geometry)
        grid = geometry.pop("grid")
        if (not isinstance(grid, list) or len(grid) != 2 or
                any(type(v) is not int or not 1 <= v <= 6 for v in grid)
                or grid[0]*grid[1] != len(params.get("panel_layers") or [])
                or opts.get("purpose", "auto") not in ("series", "comparison", "auto")):
            _invalid("reference grid must match the series panel count")
    limits = {"gap_mm": (2, 4), "frame_mm": (.14, .26), "legend_mm": (24, 30)}
    if not isinstance(geometry, dict) or any(
        k not in limits
        or type(v) not in (int, float)
        or not limits[k][0] <= v <= limits[k][1]
        for k, v in geometry.items()
    ):
        _invalid("Invalid reference layout measurements")
    feedback = opts.get("visual_feedback", {})
    if (
        not isinstance(feedback, dict)
        or set(feedback) - {"north_arrow", "legend"}
        or feedback.get("north_arrow", "top-left") not in ("top-left", "top-right")
        or feedback.get("legend", "bottom-left") not in ("bottom-left", "bottom-right")
    ):
        _invalid(
            "visual_feedback accepts north_arrow top-left/top-right "
            "and legend bottom-left/bottom-right"
        )
    if any(params.get(k) for k in ("template_path", "template", "qpt_path", "export")):
        _invalid(
            "quality_loop manages preset layouts and exports. "
            "Omit QPT templates and export overrides"
        )
    dpi = opts.get("dpi", 600)
    if type(dpi) is not int or not 72 <= dpi <= 1200:
        _invalid("quality_loop.dpi must be an integer between 72 and 1200")
    layers = params.get("layers")
    if not isinstance(layers, (list, tuple)) or not layers:
        _invalid("quality_loop needs a nonempty layer list")
    purpose = opts.get("purpose", "auto")
    column = opts.get("column", "auto")
    if column not in ("auto", "single", "double"):
        _invalid("column must be auto, single or double")
    return opts, feedback, dpi, layers, purpose, column


def _validate_design(opts, purpose, layers):
    from gismap_mcp.preferences import validate
    scope = {"regional": "zoning", "comparison": "series"}.get(purpose, purpose)
    try:
        if not isinstance(opts["design"], dict):
            _invalid("design must be an object")
        design = dict(opts["design"])
        if "context_opacity" in design:
            value = design.pop("context_opacity")
            if type(value) not in (int, float) or not .15 <= value <= .85:
                _invalid("context_opacity must be between 0.15 and 0.85")
            if not any(_context(layer) for layer in layers):
                _invalid("Mark background layers with context_layer=true")
        columns = design.pop("legend_columns", 1)
        if type(columns) is not int or not 1 <= columns <= 4:
            _invalid("legend_columns must be an integer between 1 and 4")
        palette = design.pop("palette", None)
        if palette is not None:
            validate("surface", {"palette": palette})
            if not any(_continuous(layer) for layer in layers):
                _invalid("Palette revisions require explicit pseudocolor layers")
        validate(scope, design)
    except ValueError as exc:
        _invalid(str(exc))


def _choose_preset(params, explicit, purpose, column, counts):
    preset = explicit
    if explicit == "auto":
        if purpose == "series" or (
            purpose in ("comparison", "statistics")
            and max(counts) in (2, 3, 4, 6)
            and (
                purpose == "statistics"
                or max(counts) in (3, 6)
                or column == "single"
                or params.get("map_statistics") is not None
            )
        ):
            if max(counts) not in (2, 3, 4, 6):
                _invalid("Series needs 2, 3, 4 or 6 panels")
            preset = f"journal_series_{max(counts)}"
        elif column == "single":
            preset = "journal_compact"
        elif purpose == "comparison":
            preset = "journal_series_3" if max(counts) == 3 else "auto"
        elif purpose == "regional" and column == "double":
            preset = "cn_journal_double_portrait"
        else:
            preset = {
                "statistics": "journal_statistics",
                "terrain": "journal_study_area",
                "detail": "journal_detail_pair",
            }.get(purpose, "auto")
    if (
        explicit == "auto"
        and purpose == "statistics"
        and max(counts) <= 1
        and isinstance(params.get("map_statistics"), dict)
        and params["map_statistics"].get("board")
    ):
        preset = "auto"
    if preset == "auto":
        _auto_preset_name(params)
    return preset


def plan(params):
    opts, feedback, dpi, layers, purpose, column = _validate_options(params)
    explicit = params.get("preset") or params.get("layout_preset") or "auto"
    raw_labels = params.get("panel_labels") or []
    if isinstance(raw_labels, str):
        raw_labels = [x for x in raw_labels.replace(";", ",").split(",") if x.strip()]
    counts = [
        len(raw_labels),
        len(params.get("panel_layers") or []),
        len(params.get("panel_extents") or []),
    ]
    has_detail_extents = bool(
        params.get("panel_extents")
        and 2 <= len(params["panel_extents"]) <= 7
        and any(params["panel_extents"][1:])
    )
    has_multi_panels = max(counts) > 1 or any(
        isinstance(x, dict)
        and any(k in x for k in ("panel", "panel_index", "map_index"))
        for x in layers
    )
    if purpose == "auto":
        if params.get("map_statistics") is not None:
            if (
                has_multi_panels
                and not has_detail_extents
                and max(counts) in (2, 3, 4, 6)
                and (
                    params.get("panel_layers")
                    or (
                        isinstance(opts.get("reference_layout"), dict)
                        and "grid" in opts["reference_layout"]
                    )
                )
            ):
                purpose = "series"
            else:
                purpose = "statistics"
        elif has_detail_extents:
            purpose = "detail"
        elif has_multi_panels:
            purpose = "comparison"
        elif any(
            isinstance(x, dict)
            and isinstance(x.get("style"), dict)
            and x["style"].get("palette") in ("terrain_dem", "journal_relief")
            for x in layers
        ):
            purpose = "terrain"
        else:
            purpose = "regional"
    if purpose not in (
        "regional",
        "terrain",
        "comparison",
        "series",
        "detail",
        "statistics",
    ):
        _invalid("Unknown quality_loop purpose")
    if purpose == "statistics" and params.get("map_statistics") is None:
        _invalid("Provide map_statistics with explicit class codes")
    if column == "single" and purpose not in (
        "regional",
        "terrain",
        "series",
        "comparison",
        "statistics",
    ):
        _invalid(
            "Single-column search supports regional, terrain, statistics "
            "and multi-panel series maps"
        )
    preset = _choose_preset(params, explicit, purpose, column, counts)
    if feedback and (
        purpose not in ("regional", "terrain", "statistics") or max(counts) > 1
    ):
        _invalid("visual_feedback requires a regional, terrain or statistics map")
    if "design" in opts:
        _validate_design(opts, purpose, layers)
    return {
        "purpose": purpose,
        "column": column,
        "preset": preset,
        "dpi": dpi,
        "visual_feedback": feedback,
    }


def locked_options(params, decision=None):
    """Collect caller locks that auto-repair must respect."""
    opts = (
        params.get("quality_loop")
        if isinstance(params.get("quality_loop"), dict)
        else {}
    )
    design = {
        **(params.get("_design") if isinstance(params.get("_design"), dict) else {}),
        **(opts.get("design") if isinstance(opts.get("design"), dict) else {}),
    }
    feedback = {
        **(
            (decision or {}).get("visual_feedback")
            if isinstance((decision or {}).get("visual_feedback"), dict)
            else {}
        ),
        **(
            opts.get("visual_feedback")
            if isinstance(opts.get("visual_feedback"), dict)
            else {}
        ),
    }
    ref_layout = {
        **(
            params.get("_reference_layout")
            if isinstance(params.get("_reference_layout"), dict)
            else {}
        ),
        **(
            opts.get("reference_layout")
            if isinstance(opts.get("reference_layout"), dict)
            else {}
        ),
    }
    locked = {k for k, v in design.items() if v is not None}
    locked.update(k for k, v in feedback.items() if v is not None)
    if "legend_mm" in ref_layout:
        locked.add("legend_width_mm")
    if "gap_mm" in ref_layout:
        locked.add("map_gap_mm")
    if "grid" in ref_layout:
        locked.add("grid")
    stats = params.get("map_statistics")
    if isinstance(stats, dict) and "ranked" in stats:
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


def _adjust_review(preset, variant, legend, title, arrow, scale, fonts, locked):
    actions = variant.get("actions") or {}
    if actions.get("legend_external") and "legend" not in locked:
        legend.update(
            external_only=True, horizontal_align="center", vertical_align="center"
        )
        legend.pop("inset_side", None)
    if (
        actions.get("legend_position") in ("bottom", "right")
        and "legend" not in locked
        and "legend_width_mm" not in locked
    ):
        pos = str(actions["legend_position"])
        legend["position"] = pos
        if pos == "right":
            legend["width_mm"] = round(
                min(44.0, max(28.0, preset.width_mm * 0.24)), 2
            )
            legend["external_only"] = True
            legend["vertical_align"] = "center"
            legend.pop("inset_side", None)
    if "legend_columns" in actions and "legend_columns" not in locked:
        cols = int(actions["legend_columns"])
        legend.update(
            columns=cols,
            explicit_columns=cols,
            column_space_mm=max(3.5, float(legend.get("column_space_mm", 2.0))),
        )
    if "legend_expand_mm" in actions and "legend_width_mm" not in locked:
        bump = float(actions["legend_expand_mm"])
        if legend.get("position") == "bottom":
            legend["min_height_mm"] = float(legend.get("min_height_mm", 20)) + bump
        else:
            legend["width_mm"] = float(legend.get("width_mm", 30)) + min(bump, 8.0)
    if "legend_pt_delta" in actions and "legend_pt" not in locked:
        base_pt = float(fonts.get("legend_pt", 8.0))
        fonts["legend_pt"] = round(
            max(6.0, base_pt + float(actions["legend_pt_delta"])), 2
        )
    if "north_anchor" in actions and "north_arrow" not in locked:
        arrow["anchor"] = str(actions["north_anchor"])
    if "north_margin_mm" in actions and "north_arrow" not in locked:
        arrow["margin_mm"] = max(
            float(arrow.get("margin_mm", 2.0)), float(actions["north_margin_mm"])
        )
    if "north_scale" in actions and "arrow_fraction" not in locked:
        factor = float(actions["north_scale"])
        arrow["size_mm"] = round(
            max(6.0, float(arrow.get("size_mm", 9.0)) * factor), 2
        )
        if "fraction" in arrow:
            arrow["fraction"] = round(
                max(0.065, float(arrow["fraction"]) * factor), 4
            )
    if "scale_anchor" in actions and "scale_anchor" not in locked:
        scale["anchor"] = str(actions["scale_anchor"])
    if "scale_max_fraction" in actions and "scale_fraction" not in locked:
        current_frac = float(scale.get("max_fraction", 0.32))
        scale["max_fraction"] = round(
            min(current_frac, float(actions["scale_max_fraction"])), 3
        )
    if "scale_bottom_clearance_mm" in actions:
        scale["bottom_clearance_mm"] = max(
            float(scale.get("bottom_clearance_mm", 2.5)),
            float(actions["scale_bottom_clearance_mm"]),
        )
    if "title_height_bump_mm" in actions:
        title["height_mm"] = round(
            float(title.get("height_mm", 8.0))
            + float(actions["title_height_bump_mm"]),
            2,
        )
    if "title_pt_delta" in actions and "title_pt" not in locked:
        base_title_pt = float(fonts.get("title_pt", 12.0))
        fonts["title_pt"] = round(
            max(8.0, base_title_pt + float(actions["title_pt_delta"])), 2
        )
    return replace(
        preset,
        legend=legend,
        north_arrow=arrow,
        title=title,
        scale_bar=scale,
        fonts=fonts,
    )


def adjust(preset, variant):
    """Change layout geometry only. Never rewrite classes, weights or layer styles."""
    legend = dict(preset.legend)
    title = dict(preset.title)
    arrow = dict(preset.north_arrow)
    scale = dict(preset.scale_bar)
    fonts = dict(preset.fonts)
    locked = set(variant.get("locked") or ())
    if variant.get("review85"):
        return _adjust_review(
            preset, variant, legend, title, arrow, scale, fonts, locked
        )
    if variant.get("curated"):
        if "north_arrow" in variant and "north_arrow" not in locked:
            arrow["anchor"] = variant["north_arrow"]
        if "legend" in variant and "legend" not in locked:
            legend.update(
                fit_space=True, external_only=False, inset_side=variant["legend"]
            )
    elif variant["name"] == "visual":
        if "north_arrow" in variant["preferences"]:
            arrow.update(anchor=variant["preferences"]["north_arrow"], margin_mm=3)
        if "legend" in variant["preferences"]:
            legend.update(
                fit_space=True,
                external_only=False,
                inset_side=variant["preferences"]["legend"],
            )
    elif variant["name"] == "alternative":
        if "legend_columns" not in locked:
            legend.update(columns=1 if legend.get("columns", 1) != 1 else 2,
                          column_space_mm=2.5, horizontal_align="center")
        if "north_arrow" not in locked:
            arrow["anchor"] = (
                "bottom-right" if arrow.get("anchor") != "bottom-right" else "top-right"
            )
    elif not variant.get("wrap") or any(
        k in variant["triggers"] for k in ("legend_overflow", "layout_overlap")
    ):
        if "legend" not in locked:
            legend.update(horizontal_align="center", vertical_align="center")
        if legend.get("position") == "bottom":
            if "legend" not in locked:
                legend["external_only"] = True
            if "legend_columns" not in locked:
                legend.update(columns=2, column_space_mm=5)
            if (
                "legend_overflow" in variant["triggers"]
                and "legend_width_mm" not in locked
            ):
                legend["min_height_mm"] = float(legend.get("min_height_mm", 20)) + 9
        elif "legend_width_mm" not in locked:
            legend["width_mm"] = float(legend.get("width_mm", 30)) + 5
    if variant.get("wrap"):
        title["height_mm"] = float(title.get("height_mm", 8)) + 5
    return replace(
        preset,
        legend=legend,
        north_arrow=arrow,
        title=title,
        scale_bar=scale,
        fonts=fonts,
    )
