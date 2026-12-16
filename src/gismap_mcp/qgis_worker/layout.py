"""Print layout construction and headless map export for the PyQGIS worker.

All geometry comes from ``templates/layout_presets.json`` or a user-supplied
``.qpt`` template; nothing here hard-codes a journal size.  The module is split
into pure helpers (page geometry, unit conversion, compliance detection) and
PyQGIS builders so the pure half is unit-testable.

Verified on QGIS 3.44.15 LTR / Windows:
* ``QgsApplication([], True)`` + ``QT_QPA_PLATFORM=offscreen`` is required for
  fonts, legends, scale bars and grids to render (PIT-001, ISSUE-017).
* ``QFontDatabase`` is empty in that mode until font files are registered
  explicitly with ``addApplicationFont`` (ISSUE-018).
* ``QgsLayoutExporter.exportToLayout`` no longer exists; use
  ``QgsPrintLayout.saveAsTemplate(path, QgsReadWriteContext())`` (ISSUE-019).
"""

from __future__ import annotations

import math as math
import os
import re as re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker import (
    cartography_review as cartography_review,
    turbo as turbo,
)
from gismap_mcp.qgis_worker.layout_furniture import (
    _add_grid as _add_grid,
    _add_scale_bar as _add_scale_bar,
    _align_comparison_ticks as _align_comparison_ticks,
    _grid_annotation_sides as _grid_annotation_sides,
    nice_interval as nice_interval,
    scale_segment_candidates as scale_segment_candidates,
)
from gismap_mcp.utils.presets import (
    LayoutPreset,
    PresetLibrary,
    load_presets,
)

from .layout_geometry import (
    MM_PER_INCH as MM_PER_INCH,
    DEFAULT_DPI as DEFAULT_DPI,
    EXPORT_FORMATS as EXPORT_FORMATS,
    IMAGE_FORMATS as IMAGE_FORMATS,
    MIN_IMAGE_UNIQUE_COLORS as MIN_IMAGE_UNIQUE_COLORS,
    MIN_INK_FRACTION as MIN_INK_FRACTION,
    COMPLIANCE_NOTICE as COMPLIANCE_NOTICE,
    LayoutError as LayoutError,
    mm_to_pixels as mm_to_pixels,
    pixels_to_mm as pixels_to_mm,
    expected_pixel_size as expected_pixel_size,
    page_rect as page_rect,
    grid_dimensions as grid_dimensions,
    _span as _span,
    PANEL_LABEL_DEFAULTS as PANEL_LABEL_DEFAULTS,
    resolve_panel_labels as resolve_panel_labels,
    _resolve_panel_token as _resolve_panel_token,
    _layer_spec_identity as _layer_spec_identity,
    resolve_panel_layer_indices as resolve_panel_layer_indices,
    panel_label_rect as panel_label_rect,
    map_cell_rects as map_cell_rects,
    legend_rect as legend_rect,
    title_rect as title_rect,
    footer_rect as footer_rect,
    rect_within_page as rect_within_page,
    estimate_text_width_mm as estimate_text_width_mm,
    auto_legend_columns as auto_legend_columns,
    responsive_typography as responsive_typography,
    choose_auto_layout_shape as choose_auto_layout_shape,
    fit_auto_cell_height as fit_auto_cell_height,
    CHINA_BBOX as CHINA_BBOX,
    bbox_intersects_china as bbox_intersects_china,
    compliance_notice as compliance_notice,
    normalize_formats as normalize_formats,
    format_suffix as format_suffix,
    safe_filename as safe_filename,
    layer_label as layer_label,
    _layer_path as _layer_path,
)
from .adaptive_layout import (
    LegendProfile as LegendProfile,
    compute_map_occupancy as compute_map_occupancy,
    rank_locator_corners as rank_locator_corners,
    resolve_corner_collision as resolve_corner_collision,
)
from .render_plan import (
    _auto_preset_name as _auto_preset_name,
    _auto_style as _auto_style,
    _fit_auto_page as _fit_auto_page,
    _resolve_preset as _resolve_preset,
    configure_preset as configure_preset,
    plan_adaptive_for_render as plan_adaptive_for_render,
    resolve_effective_layers as resolve_effective_layers,
    resolve_style as resolve_style,
)

from .layout_legend import (
    _legend_components as _legend_components,
    _style_legend_text as _style_legend_text,
    cjk_font as cjk_font,
    _legend_font_family as _legend_font_family,
    _polish_raster_legend_nodes as _polish_raster_legend_nodes,
    filter_legend_nodes as filter_legend_nodes,
    _legend_entry_metrics as _legend_entry_metrics,
    _build_legend_profile as _build_legend_profile,
    _item_corner_in_rect as _item_corner_in_rect,
    _add_legend as _add_legend,
    _legend_content_size as _legend_content_size,
    _fit_legend_height as _fit_legend_height,
)
from .layout_items import (
    _add_label as _add_label,
    _add_panel_label as _add_panel_label,
    _alignment as _alignment,
    fit_extent_to_aspect as fit_extent_to_aspect,
    _map_extent_for as _map_extent_for,
    _add_north_arrow as _add_north_arrow,
    _layout_item_bounds as _layout_item_bounds,
    _map_occupancy as _map_occupancy,
    _position_series as _position_series,
    _empty_position as _empty_position,
    _place_in_map as _place_in_map,
    _legend_opening as _legend_opening,
    _adaptive_sizes as _adaptive_sizes,
)


from .multiscale import (
    _add_detail_leaders as _add_detail_leaders,
    _link_detail as _link_detail,
    _leader_segment as _leader_segment,
    resolve_panel_extents as resolve_panel_extents,
    detail_grid as detail_grid,
    add_locator as add_locator,
)
from .layout_export import (
    _export_one as _export_one,
    _project_page_size as _project_page_size,
    _read_layout_metadata as _read_layout_metadata,
    export_map as export_map,
    _PresetProxy as _PresetProxy,
    inspect_png as inspect_png,
)


def _units():
    from qgis.core import QgsUnitTypes

    return QgsUnitTypes


def _point(x_mm: float, y_mm: float):
    from qgis.core import QgsLayoutPoint

    return QgsLayoutPoint(float(x_mm), float(y_mm), _units().LayoutMillimeters)


def _size(width_mm: float, height_mm: float):
    from qgis.core import QgsLayoutSize

    return QgsLayoutSize(float(width_mm), float(height_mm), _units().LayoutMillimeters)


def _text_format(font, color: str = "#1a1a1a"):
    from qgis.core import QgsTextFormat

    text_format = QgsTextFormat.fromQFont(font)
    text_format.setFont(font)
    text_format.setColor(_qcolor(color))
    return text_format


def _qcolor(value: str):
    from qgis.PyQt.QtGui import QColor

    return QColor(str(value))


def north_arrow_svg(name: str | None = None) -> str | None:
    from qgis.core import QgsApplication

    if not name or name == "gismap:print":
        # Embed the default so QPT and QGZ remain portable. Filled halves
        # avoid the fine hatching of the stock arrow at single-column sizes.
        import base64

        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" '
            b'viewBox="0 0 100 100">'
            b'<path fill="#162b35" d="M50 2 L82 96 L50 76 L18 96 Z"/>'
            b'<path fill="#ffffff" d="M50 17 L75 87 L50 71 Z"/>'
            b"</svg>"
        )
        return "base64:" + base64.b64encode(svg).decode("ascii")
    relative = name
    for root in QgsApplication.svgPaths():
        candidate = Path(root) / relative
        if candidate.is_file():
            return str(candidate)
    # Some builds expose north arrows in a dedicated folder.
    for root in QgsApplication.svgPaths():
        base = Path(root)
        for sub in ("arrows", "north_arrows"):
            directory = base / sub
            if directory.is_dir():
                for filename in (
                    "NorthArrow_02.svg",
                    "NorthArrow_01.svg",
                    "NorthArrow_03.svg",
                ):
                    candidate = directory / filename
                    if candidate.is_file():
                        return str(candidate)
    return None


# resolve_style lives in render_plan.py and is re-exported above.


def apply_style_spec(
    layer, spec: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from gismap_mcp.qgis_worker import styling

    is_raster = isinstance(layer, object) and hasattr(layer, "bandCount")
    if spec.get("qml_path"):
        message, ok = layer.loadNamedStyle(str(spec["qml_path"]))
        if not ok:
            raise LayoutError(
                f"Could not load QML style: {message}",
                code="QML_LOAD_ERROR",
                details={"path": spec["qml_path"]},
            )
        report: dict[str, Any] = {"renderer": "qml", "qml_path": spec["qml_path"]}
        compositor = getattr(styling, "apply_layer_compositing", None)
        if compositor is not None and (
            spec.get("opacity") is not None or spec.get("blend_mode") is not None
        ):
            report.update(compositor(layer, spec))
        if (
            not is_raster
            and isinstance(spec.get("labels"), Mapping)
            and (
                spec["labels"].get("field")
                or spec["labels"].get("expression")
                or spec["labels"].get("role")
            )
        ):
            report["labeling"] = styling.apply_labeling(layer, spec)
        layer.triggerRepaint()
        return report

    has_renderer_spec = any(
        spec.get(key) is not None
        for key in (
            "renderer",
            "type",
            "palette",
            "color",
            "field",
            "classes",
            "categories",
            "breaks",
        )
    )
    if not has_renderer_spec:
        from .style_contract import validate

        validate(spec, library, "default")
        report = {"renderer": "default"}
        compositor = getattr(styling, "apply_layer_compositing", None)
        if compositor is not None and (
            spec.get("opacity") is not None or spec.get("blend_mode") is not None
        ):
            report.update(compositor(layer, spec))
        if (
            not is_raster
            and isinstance(spec.get("labels"), Mapping)
            and (
                spec["labels"].get("field")
                or spec["labels"].get("expression")
                or spec["labels"].get("role")
            )
        ):
            report["labeling"] = styling.apply_labeling(layer, spec)
        layer.triggerRepaint()
        return report

    if is_raster:
        return styling.apply_raster_style(layer, spec, library)
    return styling.apply_vector_style(layer, spec, library)


def _generalize_raster(loaded, project_path, spec, options, scale_plan):
    layer = loaded.layer
    from .generalization import sieve_classes

    if (project_path is None or loaded.layer_type != "raster"
            or not spec or spec.get("renderer") != "paletted"):
        raise LayoutError(
            "generalize requires a paletted raster", code="INVALID_PARAMETER"
        )
    try:
        config = options["generalize"]
        if scale_plan and isinstance(config, dict) and "min_area_mm2" in config:
            from .generalization import pixel_threshold
            if "min_pixels" in config:
                raise ValueError("Choose min_pixels or min_area_mm2")
            cell_area = (
                layer.rasterUnitsPerPixelX() * layer.rasterUnitsPerPixelY()
            )
            threshold = pixel_threshold(
                config["min_area_mm2"], scale_plan["metres_per_mm"], cell_area
            )
            config = {**config, "min_pixels": threshold}
        return sieve_classes(loaded.path, project_path, config)
    except (ValueError, RuntimeError) as exc:
        raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc


def load_project_layers(
    layers: Sequence[Any],
    *,
    library: PresetLibrary,
    project_path: Path | None = None,
    scale_plan=None,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Load layers read-only, apply styles, and keep raw inputs untouched."""

    from gismap_mcp.qgis_worker.loader import load_layer

    loaded_layers: list[Any] = []
    reports: list[dict[str, Any]] = []
    for index, layer_spec in enumerate(layers):
        path, options = _layer_path(layer_spec)
        name = options.get("name") or options.get("layer_name")
        loaded = (
            scale_plan["inputs"][index]
            if scale_plan
            else load_layer(path, layer_name=str(name) if name else None)
        )
        layer = loaded.layer
        if not layer.isValid():
            raise LayoutError(
                f"Layer is invalid: {path}",
                code="LAYER_LOAD_ERROR",
                details={"path": path},
            )
        style_report: dict[str, Any] = {}
        spec = resolve_style(options.get("style"), library)
        generalized = None
        if scale_plan and index in scale_plan["vectors"]:
            generalized = scale_plan["vectors"][index]
            layer = load_layer(
                generalized["output_path"], layer_name=name or layer.name()
            ).layer
        elif options.get("generalize") is not None:
            generalized = _generalize_raster(
                loaded, project_path, spec, options, scale_plan
            )
            if generalized:
                layer = load_layer(
                    generalized["output_path"], layer_name=name or layer.name()
                ).layer
        overlay_overrides = {
            key: options[key]
            for key in ("opacity", "blend_mode", "labels")
            if options.get(key) is not None
        }
        if spec is None and overlay_overrides:
            spec = overlay_overrides
        elif spec is not None and overlay_overrides:
            spec = {**spec, **overlay_overrides}
        if scale_plan and loaded.layer_type == "vector":
            from .generalization import print_style
            spec = print_style(spec, scale_plan["width_mm"])
        if spec:
            style_report = apply_style_spec(layer, spec, library)
        if options.get("visible") is False:
            style_report["visible"] = False
        layer.setName(str(options.get("name") or layer_label(layer.name())))
        report = {
            "index": index,
            "path": str(loaded.path),
            "name": layer.name(),
            "layer_type": loaded.layer_type,
            "visible": bool(options.get("visible", True)),
            "legend": bool(options.get("legend", True)),
            "style": style_report,
        }
        if generalized:
            report["generalization"] = generalized
        if options.get("style_path"):
            # Save the effective style (inline/`.qml`-loaded or the layer's own
            # default renderer) next to the project so it can be reused.
            target = Path(str(options["style_path"])).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            message, ok = layer.saveNamedStyle(str(target))
            if not ok:
                raise LayoutError(
                    f"Could not save layer style: {message}",
                    code="QML_SAVE_ERROR",
                    details={"path": str(target)},
                )
            report["qml_path"] = str(target.resolve())
        loaded_layers.append(layer)
        reports.append(report)
    return loaded_layers, reports


def build_project(layers: Sequence[Any], project_path: Path) -> None:
    """Create a fresh project with ordered layers and relative paths."""

    from qgis.core import QgsProject

    project = QgsProject.instance()
    project.clear()
    project.setFileName(str(project_path))
    if layers and layers[0].crs().isValid():
        project.setCrs(layers[0].crs())
    for layer in layers:
        project.addMapLayer(layer, False)
    root = project.layerTreeRoot()
    # Legend rendering order is bottom-to-top; the input order is expressed as
    # top-most first, so insert each layer at the top of the tree.
    for layer in layers:
        node = root.addLayer(layer)
        node.setItemVisibilityChecked(True)
    project.writeEntry("Paths", "/Absolute", False)


class _NoInsetSpace(Exception):
    """The full-width trial has no safe opening for the measured legend."""


def _inset_trial(preset, plan, *, automatic, constrained):
    """Try reclaiming an automatically allocated right rail on a single map."""
    legend_plan = (plan or {}).get("legend_plan") or {}
    locked = set((plan or {}).get("locked_options") or ())
    if (
        not automatic
        or constrained
        or preset.map_count != 1
        or not preset.map.get("smart_layout")
        or "locator" in preset.map
        or not preset.legend.get("visible", True)
        or preset.legend.get("shared_external")
        or preset.legend.get("position") != "right"
        or preset.legend.get("inset_side")
        or legend_plan.get("locked_position")
        or legend_plan.get("position") != "right"
        or locked.intersection({"legend", "legend_width_mm"})
    ):
        return None
    old = map_cell_rects(preset)[0]
    full = map_cell_rects(replace(preset, legend={"visible": False}))[0]
    if old["width_mm"] <= 0 or full["width_mm"] <= old["width_mm"]:
        return None
    # Keep print width and map aspect. Do not trade a side rail for a tall,
    # mostly empty page on very narrow study areas.
    extra = old["height_mm"] * (full["width_mm"] / old["width_mm"] - 1)
    height = preset.height_mm + extra
    if height > 297:
        return None
    return replace(
        preset,
        page={**preset.page, "height_mm": height},
        legend={**preset.legend, "external_only": False, "_trial_inset": True},
    )


def build_layout(
    project,
    preset: LayoutPreset,
    layers: Sequence[Any],
    *,
    layout_name: str,
    title: str | None = None,
    subtitle: str | None = None,
    footer: str | None = None,
    bbox: Sequence[float] | None = None,
    legend_title: str | None = None,
    visible_layers: Sequence[Any] | None = None,
    legend_layers: Sequence[Any] | None = None,
    panel_labels: Sequence[str] | str | None = None,
    panel_layer_indices: Sequence[Sequence[int]] | None = None,
    panel_extents: Sequence[Sequence[float] | None] | None = None,
    map_statistics: Mapping[str, Any] | None = None,
    statistics_source: str | None = None,
    lang: str | None = None,
    adaptive_plan: Mapping[str, Any] | None = None,
    panel_consistency: Mapping[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Create a ``QgsPrintLayout`` from a preset (single or multi-map).

    ``panel_layer_indices`` optionally gives, per map cell, the indices into
    ``layers`` that the panel may draw.  When present every map item gets
    ``setKeepLayerSet(True)`` and its own ``setLayers()`` list, so comparison
    panels can show different layers (ISSUE-044).
    """

    from .layout_builder import LayoutBuilder

    return LayoutBuilder(
        project=project,
        preset=preset,
        layers=layers,
        layout_name=layout_name,
        title=title,
        subtitle=subtitle,
        footer=footer,
        bbox=bbox,
        legend_title=legend_title,
        visible_layers=visible_layers,
        legend_layers=legend_layers,
        panel_labels=panel_labels,
        panel_layer_indices=panel_layer_indices,
        panel_extents=panel_extents,
        map_statistics=map_statistics,
        statistics_source=statistics_source,
        lang=lang,
        adaptive_plan=adaptive_plan,
        panel_consistency=panel_consistency,
    ).build()


def _combined_extent(layers: Sequence[Any], *, target_crs=None, strict=False):
    from qgis.core import QgsCoordinateTransform, QgsProject, QgsRectangle

    # ISSUE-024: QGIS 3.44 renamed QgsRectangle.combinedExtent() to
    # combineExtentWith(); the old call raises AttributeError at runtime.
    combined = QgsRectangle()
    combined.setNull()
    base_crs = (
        target_crs if target_crs is not None else (layers[0].crs() if layers else None)
    )
    for layer in layers:
        extent = layer.extent()
        if extent is None or extent.isNull():
            continue
        if (
            base_crs is not None
            and base_crs.isValid()
            and layer.crs().isValid()
            and layer.crs() != base_crs
        ):
            try:
                transform = QgsCoordinateTransform(
                    layer.crs(), base_crs, QgsProject.instance()
                )
                extent = transform.transformBoundingBox(extent)
            except Exception:
                if strict:
                    raise
        if combined.isNull():
            combined = QgsRectangle(extent)
        else:
            combined.combineExtentWith(extent)
    return combined

def load_qpt_layout(project, template_path: str, *, layout_name: str):
    """Load a ``.qpt`` template and return ``(layout, report)``.

    QGIS 3.44 ``loadFromTemplate`` takes a ``QDomDocument``, not a path.
    """

    from qgis.core import QgsPrintLayout, QgsReadWriteContext
    from qgis.PyQt.QtXml import QDomDocument

    path = Path(template_path)
    if not path.is_file():
        raise LayoutError(
            f"Layout template not found: {path}",
            code="QPT_NOT_FOUND",
            details={"path": str(path)},
        )
    document = QDomDocument()
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        content = path.read_text(encoding="utf-8", errors="replace")
    # ISSUE-035: PyQt5 returns a 3-tuple (ok, line, column) from setContent(),
    # while some bindings return (ok, message).  Unpack defensively.
    parsed = document.setContent(content)
    if isinstance(parsed, tuple):
        ok = bool(parsed[0])
        message = "" if len(parsed) == 3 else str(parsed[1])
    else:
        ok, message = bool(parsed), ""
    if not ok:
        raise LayoutError(
            f"Could not parse .qpt template: {message or 'malformed XML'}",
            code="QPT_PARSE_ERROR",
            details={"path": str(path), "parse_result": str(parsed)[:200]},
        )
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    # ISSUE-035: loadFromTemplate() returns a *tuple* of
    # (list[QgsLayoutItem], bool), so it must not be unpacked into two scalars.
    result = layout.loadFromTemplate(document, QgsReadWriteContext(), True)
    if isinstance(result, tuple) and len(result) == 2:
        loaded, loaded_ok = result
    else:  # pragma: no cover - older bindings returned only the item list
        loaded, loaded_ok = result, True
    if not loaded_ok:
        raise LayoutError(
            "QGIS rejected the .qpt template",
            code="QPT_LOAD_ERROR",
            details={"path": str(path)},
        )
    page = layout.pageCollection().page(0)
    size = page.pageSize()
    report = {
        "layout_name": layout_name,
        "template": str(path.resolve()),
        "items": len(loaded),
        "page": {"width_mm": size.width(), "height_mm": size.height()},
    }
    return layout, report


def save_qpt(layout, path: str | Path) -> str:
    from qgis.core import QgsReadWriteContext

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ok = layout.saveAsTemplate(str(target), QgsReadWriteContext())
    if not ok:
        raise LayoutError(
            f"Could not save .qpt template: {target}",
            code="QPT_SAVE_ERROR",
            details={"path": str(target)},
        )
    return str(target.resolve())


def save_project(project, path: str | Path) -> str:
    """Write a ``.qgz`` project with relative paths (non-destructive)."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    project.setFileName(str(target))
    project.writeEntry("Paths", "/Absolute", False)
    fresh = not os.path.lexists(target)
    errors = []
    for attempt in range(2):
        if attempt:
            time.sleep(0.1)
            if os.path.lexists(target):
                break
        if project.write(str(target)):
            return str(target.resolve())
        errors.append(project.error())
        # Retry a transient failure only while no project has been created.
        if not fresh or os.path.lexists(target):
            break
    raise LayoutError(
        f"Could not write QGIS project: {target}",
        code="PROJECT_SAVE_ERROR",
        details={"path": str(target), "write_errors": errors},
    )


def _resolve_layout(layout_name: str | None):
    from qgis.core import QgsProject

    project = QgsProject.instance()
    manager = project.layoutManager()
    layouts = list(manager.printLayouts())
    if not layouts:
        raise LayoutError(
            "The project contains no print layouts",
            code="LAYOUT_NOT_FOUND",
            details={"path": project.fileName()},
        )
    if layout_name:
        layout = manager.layoutByName(str(layout_name))
        if layout is None:
            names = [item.name() for item in layouts]
            raise LayoutError(
                f"Layout '{layout_name}' not found",
                code="LAYOUT_NOT_FOUND",
                details={"available": names},
            )
        return layout
    return layouts[0]


# _auto_preset_name, _fit_auto_page and _auto_style live in render_plan.py.


def _series_legend(layers, assignments, legend_layers):
    """Collapse only series with matching breaks, colors, units and variables."""
    from .series_style import analyze_panel_compatibility

    analysis = analyze_panel_compatibility(layers, assignments, legend_layers)
    if not analysis["compatible"]:
        raise LayoutError(
            analysis["summary_error"]
            or "Series maps require matching raster ranges or vector classes, "
               "breaks, colors and labels",
            code="INVALID_PARAMETER",
            details={"conflicts": analysis["conflicts"]},
        )
    return analysis["legend_layers"]


def _dedupe_shared_legend(layers, assignments, legend_layers):
    """Collapse matching thematic layers across comparison panels without raising."""
    if not assignments or len(assignments) < 2:
        return legend_layers, False
    try:
        deduped = _series_legend(layers, assignments, legend_layers)
    except LayoutError:
        return legend_layers, False
    return deduped, len(deduped) < len(legend_layers)


def _print_plan(params, preset, layers, target, automatic, journal):
    from qgis.core import QgsUnitTypes
    from .loader import load_layer
    from .generalization import positive_mm, vector_copies

    if not preset or preset.map_count != 1:
        raise ValueError("scale_adaptive needs a single-map preset")
    inputs, visible, vectors = [], [], []
    for i, entry in enumerate(layers):
        path, opts = _layer_path(entry)
        loaded = load_layer(path, layer_name=opts.get("name") or opts.get("layer_name"))
        crs = loaded.layer.crs()
        if (
            not crs.isValid()
            or crs.isGeographic()
            or crs.mapUnits() != QgsUnitTypes.DistanceMeters
            or (inputs and crs != inputs[0].layer.crs())
        ):
            raise ValueError(
                "scale_adaptive requires one shared projected CRS in metres"
            )
        inputs.append(loaded)
        if opts.get("visible", True):
            visible.append(loaded.layer)
        config = opts.get("generalize")
        if isinstance(config, dict) and "tolerance_mm" in config:
            if loaded.layer_type != "vector" or len(config) != 1:
                raise ValueError("Use tolerance_mm alone on vector layers")
            vectors.append(
                (i, loaded.layer, positive_mm(config["tolerance_mm"], "tolerance_mm"))
            )
    all_layers = [item.layer for item in inputs]
    bbox = _bbox_from_layers(
        visible if (automatic or journal) and visible else all_layers
    )
    if automatic:
        preset = _fit_auto_page(preset, params, bbox)
    if preset.map.get("smart_layout"):
        preset = replace(
            preset,
            **{
                key: {
                    **getattr(preset, key),
                    "visible": bool(params.get(key))
                    and getattr(preset, key).get("visible"),
                }
                for key in ("subtitle", "footer")
            },
        )
    rect = map_cell_rects(preset)[0]
    extent = resolve_panel_extents(preset, [rect], bbox, params.get("panel_extents"))[0]
    factor = (extent[2] - extent[0]) / rect["width_mm"]
    target.parent.mkdir(parents=True, exist_ok=True)
    copies = (
        vector_copies([(i, layer, mm * factor) for i, layer, mm in vectors], target)
        if vectors
        else {}
    )
    return dict(
        inputs=inputs,
        vectors=copies,
        bbox=bbox,
        metres_per_mm=factor,
        width_mm=rect["width_mm"],
    )


# _resolve_preset lives in render_plan.py and is re-exported above.


def _bbox_from_layers(layers: Sequence[Any], *, target_crs=None) -> list[float] | None:
    extent = _combined_extent(layers, target_crs=target_crs)
    if extent is None or extent.isNull():
        return None
    return [
        float(extent.xMinimum()),
        float(extent.yMinimum()),
        float(extent.xMaximum()),
        float(extent.yMaximum()),
    ]


def _to_wgs84_bbox(layers: Sequence[Any]) -> list[float] | None:
    """Return the combined extent in EPSG:4326 for the China compliance check."""

    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsProject,
    )

    extent = _combined_extent(layers)
    if extent is None or extent.isNull():
        return None
    if not layers:
        return [
            extent.xMinimum(),
            extent.yMinimum(),
            extent.xMaximum(),
            extent.yMaximum(),
        ]
    crs = layers[0].crs()
    try:
        if not crs.isValid() or crs.authid() == "EPSG:4326":
            return [
                float(extent.xMinimum()),
                float(extent.yMinimum()),
                float(extent.xMaximum()),
                float(extent.yMaximum()),
            ]
        transform = QgsCoordinateTransform(
            crs, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
        )
        transformed = transform.transformBoundingBox(extent)
        return [
            float(transformed.xMinimum()),
            float(transformed.yMinimum()),
            float(transformed.xMaximum()),
            float(transformed.yMaximum()),
        ]
    except Exception:
        return [
            float(extent.xMinimum()),
            float(extent.yMinimum()),
            float(extent.xMaximum()),
            float(extent.yMaximum()),
        ]


def create_map_layout(params: Mapping[str, Any]) -> dict[str, Any]:
    """Worker action ``create_map_layout``.

    Layers are loaded read-only; the generated ``.qgz`` stores relative paths,
    and a matching ``.qpt`` is always written next to it.
    """

    if "recipe" in params:
        from gismap_mcp.recipes import prepare_layout
        try:
            params = prepare_layout(params)
        except (ValueError, TypeError, KeyError) as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
    if params.get("lang") is not None:
        if params["lang"] not in ("zh", "en"):
            raise LayoutError("lang must be zh or en", code="INVALID_PARAMETER")
        if params.get("map_statistics"):
            params = dict(
                params,
                map_statistics={"lang": params["lang"], **params["map_statistics"]},
            )
    if "auto_recipe" in params:
        from .auto_map import resolve
        from .quality_loop import plan
        try:
            job, report, dry = resolve(params)
            report["preset"] = plan(job)["preset"]
        except (ValueError, TypeError) as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
        if dry:
            return {"ok": True, "plan_only": True, "match": report}
        return dict(create_map_layout(job), match=report)
    if params.get("quality_loop") is not None:
        from .quality_loop import run
        return run(params, _create_layout)
    return _create_layout(params)


def _create_layout(params, variant=None):
    from .styling import layout_family
    token = layout_family.set("Arial" if params.get("lang") == "en" else None)
    try:
        return _render_layout(params, variant)
    finally:
        layout_family.reset(token)


def _render_layout(params, variant=None):
    from .layout_render import LayoutRender

    return LayoutRender(params, variant).render()


def _canonical(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))


def _bind_layout_layers(
    layout,
    layers: Sequence[Any],
    bbox: Sequence[float] | None,
    *,
    preset: LayoutPreset | None = None,
    title: str | None = None,
    subtitle: str | None = None,
) -> None:
    """Point every map item in a user ``.qpt`` at the supplied layers.

    A loaded template keeps the labels it was saved with, so a caller-supplied
    title/subtitle must be written back into the existing label items (the
    first two by vertical position) and re-typeset with the CJK fallback font.
    """

    from qgis.core import QgsLayoutItemLabel, QgsLayoutItemMap, QgsRectangle

    try:
        items = layout.items()
    except Exception:
        return
    labels = []
    for item in items:
        if isinstance(item, QgsLayoutItemMap):
            item.setLayers(list(layers))
            item.setKeepLayerSet(True)
            if layers and layers[0].crs().isValid():
                item.setCrs(layers[0].crs())
            if bbox:
                rect = item.sizeWithUnits()
                extent = fit_extent_to_aspect(bbox, rect.width(), rect.height())
                item.setExtent(QgsRectangle(*extent))
        elif isinstance(item, QgsLayoutItemLabel):
            labels.append(item)

    new_texts = [value for value in (title, subtitle) if value]
    if not new_texts:
        return
    labels.sort(key=lambda label: -float(label.sizeWithUnits().height()))
    for item, value in zip(labels, new_texts):
        item.setText(str(value))
        size = preset.font("title_pt", 14.0) if preset else 13.0
        if item is labels[0]:
            item.setTextFormat(_text_format(cjk_font(size, bold=True)))
        else:
            item.setTextFormat(_text_format(cjk_font(size * 0.65), "#444444"))


def list_cartography_presets(params: Mapping[str, Any]) -> dict[str, Any]:
    """Worker action ``list_cartography_presets``."""

    library = load_presets()
    payload = library.as_dict()
    category = params.get("category")
    if category:
        payload["layout_presets"] = [
            item for item in payload["layout_presets"] if item["category"] == category
        ]
    payload["export_formats"] = list(EXPORT_FORMATS)
    payload["compliance_notice_policy"] = (
        "bbox intersects China extent 73-135.5E / 3.5-53.8N"
    )
    return payload
