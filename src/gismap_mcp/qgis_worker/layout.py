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

import math
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker import cartography_review, turbo
from gismap_mcp.qgis_worker.layout_furniture import (
    _add_grid,
    _add_scale_bar,
    _align_comparison_ticks,
    _grid_annotation_sides,
    nice_interval as nice_interval,
    scale_segment_candidates,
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
            b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
            b'<path fill="#162b35" d="M50 2 L82 96 L50 76 L18 96 Z"/>'
            b'<path fill="#ffffff" d="M50 17 L75 87 L50 71 Z"/>'
            b'</svg>'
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
                for filename in ("NorthArrow_02.svg", "NorthArrow_01.svg", "NorthArrow_03.svg"):
                    candidate = directory / filename
                    if candidate.is_file():
                        return str(candidate)
    return None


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


def apply_style_spec(layer, spec: Mapping[str, Any], library: PresetLibrary) -> dict[str, Any]:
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
        if not is_raster and isinstance(spec.get("labels"), Mapping) and (
            spec["labels"].get("field") or spec["labels"].get("expression") or spec["labels"].get("role")
        ):
            report["labeling"] = styling.apply_labeling(layer, spec)
        layer.triggerRepaint()
        return report

    has_renderer_spec = any(
        spec.get(key) is not None
        for key in ("renderer", "type", "palette", "color", "field", "classes", "categories", "breaks")
    )
    if not has_renderer_spec:
        report = {"renderer": "default"}
        compositor = getattr(styling, "apply_layer_compositing", None)
        if compositor is not None and (
            spec.get("opacity") is not None or spec.get("blend_mode") is not None
        ):
            report.update(compositor(layer, spec))
        if not is_raster and isinstance(spec.get("labels"), Mapping) and (
            spec["labels"].get("field") or spec["labels"].get("expression") or spec["labels"].get("role")
        ):
            report["labeling"] = styling.apply_labeling(layer, spec)
        layer.triggerRepaint()
        return report

    if is_raster:
        return styling.apply_raster_style(layer, spec, library)
    return styling.apply_vector_style(layer, spec, library)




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
        loaded = scale_plan["inputs"][index] if scale_plan else load_layer(path, layer_name=str(name) if name else None)
        layer = loaded.layer
        if not layer.isValid():
            raise LayoutError(
                f"Layer is invalid: {path}", code="LAYER_LOAD_ERROR", details={"path": path}
            )
        style_report: dict[str, Any] = {}
        spec = resolve_style(options.get("style"), library)
        generalized = None
        if scale_plan and index in scale_plan["vectors"]:
            generalized = scale_plan["vectors"][index]
            layer = load_layer(generalized["output_path"], layer_name=name or layer.name()).layer
        elif options.get("generalize") is not None:
            from .generalization import sieve_classes

            if (project_path is None or loaded.layer_type != "raster"
                    or not spec or spec.get("renderer") != "paletted"):
                raise LayoutError("generalize requires a paletted raster", code="INVALID_PARAMETER")
            try:
                config = options["generalize"]
                if scale_plan and isinstance(config, dict) and "min_area_mm2" in config:
                    from .generalization import pixel_threshold
                    if "min_pixels" in config:
                        raise ValueError("Choose min_pixels or min_area_mm2")
                    cell_area = layer.rasterUnitsPerPixelX() * layer.rasterUnitsPerPixelY()
                    threshold = pixel_threshold(config["min_area_mm2"], scale_plan["metres_per_mm"], cell_area)
                    config = {**config, "min_pixels": threshold}
                generalized = sieve_classes(loaded.path, project_path, config)
            except (ValueError, RuntimeError) as exc:
                raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
            if generalized:
                layer = load_layer(generalized["output_path"], layer_name=name or layer.name()).layer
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

def _legend_components():
    """Return the legend-component enum across QGIS 3.28-3.34 and 3.36+.

    QGIS 3.36+ exposed ``Qgis.LegendComponent`` while 3.28-3.34 LTR builds
    (such as Ubuntu 24.04's packaged QGIS 3.34) keep those members on
    ``QgsLegendStyle``.
    """

    from qgis.core import Qgis

    enum = getattr(Qgis, "LegendComponent", None)
    if enum is None:
        from qgis.core import QgsLegendStyle as enum
    return enum


def _style_legend_text(layout, legend, preset: LayoutPreset, *, font_pt: float | None = None) -> None:
    from qgis.core import QgsTextFormat

    components = _legend_components()
    family = _legend_font_family()
    base = float(font_pt) if font_pt is not None else preset.font("legend_pt", 8.0)
    for component, size in (
        (components.Title, base + 1.0),
        (components.Group, base),
        (components.Subgroup, base),
        (components.SymbolLabel, base),
    ):
        try:
            text_format = QgsTextFormat.fromQFont(cjk_font(size, family=family))
            text_format.setSize(size)
        except Exception:
            continue
        try:
            # ISSUE-021: legend.style(component) returns a *copy* in PyQGIS
            # 3.44; mutating it has no effect.  It must be written back with
            # setStyle(), otherwise legend titles fall back to huge defaults.
            style = legend.style(component)
            style.setTextFormat(text_format)
            legend.setStyle(component, style)
        except Exception:
            continue


def cjk_font(size_pt: float, *, bold: bool = False, family: str | None = None):
    from gismap_mcp.qgis_worker.styling import cjk_font as _cjk_font

    return _cjk_font(size_pt, bold=bold, family=family)


def _legend_font_family() -> str:
    from gismap_mcp.qgis_worker.styling import ensure_cjk_fonts, layout_family

    return layout_family.get() or ensure_cjk_fonts().get("family") or ""


def _polish_raster_legend_nodes(
    model,
    node,
    *,
    legend_pt: float = 7.5,
    colorbar_width_mm: float = 4.6,
    colorbar_height_mm: float = 15.0,
) -> None:
    """Strip redundant 'Band 1 (Gray)' headers and refine continuous colorbars."""

    if not hasattr(model, "layerLegendNodes"):
        return
    try:
        legend_nodes = list(model.layerLegendNodes(node))
    except Exception:
        return
    if not legend_nodes:
        return

    keep_indices: list[int] = []
    for index, lnode in enumerate(legend_nodes):
        cls_name = type(lnode).__name__
        try:
            label_text = str(lnode.data(0) or "").strip()
        except Exception:
            label_text = ""
        lowered = label_text.lower()
        is_band_header = len(legend_nodes) > 1 and index == 0 and (
            cls_name == "QgsSimpleLegendNode"
            or lowered.startswith("band ")
            or label_text.startswith("波段")
        )
        if not is_band_header:
            keep_indices.append(index)

    if len(keep_indices) < len(legend_nodes) and keep_indices:
        try:
            from qgis.core import QgsMapLayerLegendUtils

            QgsMapLayerLegendUtils.setLegendNodeOrder(node, keep_indices)
            model.refreshLayerLegend(node)
            legend_nodes = list(model.layerLegendNodes(node))
        except Exception:
            pass

    for lnode in legend_nodes:
        if type(lnode).__name__ != "QgsColorRampLegendNode":
            continue
        try:
            from qgis.PyQt.QtCore import QSizeF, Qt

            if hasattr(lnode, "setUserPatchSize"):
                horizontal = hasattr(lnode, "settings") and lnode.settings().orientation() == Qt.Horizontal
                dimensions = (float(colorbar_width_mm), float(colorbar_height_mm))
                lnode.setUserPatchSize(QSizeF(*(dimensions[::-1] if horizontal else dimensions)))
            if hasattr(lnode, "settings") and hasattr(lnode, "setSettings"):
                settings = lnode.settings()
                if settings is not None:
                    settings.setUseContinuousLegend(True)
                    try:
                        from qgis.core import QgsTextFormat

                        fmt = QgsTextFormat.fromQFont(cjk_font(max(6.0, float(legend_pt) - 0.5)))
                        fmt.setSize(max(6.0, float(legend_pt) - 0.5))
                        settings.setTextFormat(fmt)
                    except Exception:
                        pass
                    lnode.setSettings(settings)
        except Exception:
            pass


def filter_legend_nodes(
    legend,
    *,
    excluded_layer_ids: set[str] | None = None,
    legend_pt: float = 7.5,
) -> list[str]:
    """Remove hidden/excluded layers, duplicate groups, and raster 'Band 1' headers."""

    removed: list[str] = []
    model = legend.model()
    if model is None:
        return removed
    root = model.rootGroup()
    if root is None:
        return removed

    def prune(group) -> None:
        for node in list(group.children()):
            if hasattr(node, "children") and not hasattr(node, "layer"):
                # QgsLayerTreeGroup: recurse then drop empty groups.
                prune(node)
                if not node.children():
                    group.removeChildNode(node)
                    removed.append(node.name())
                continue
            if not hasattr(node, "layer"):
                continue
            # ISSUE-037: never keep a Python reference to the node or its layer
            # while removing it.  removeChildNode() can delete the C++ object
            # (hidden layers are invisible to the map), and the next attribute
            # access raises "QgsLayerTreeLayer has been deleted".  Read every
            # value first, delete, then only use the copied strings.
            name = node.name()
            try:
                layer = node.layer()
                checked = bool(node.itemVisibilityChecked())
                layer_id = layer.id() if layer is not None else ""
                layer_name = layer.name() if layer is not None else name
                is_raster = hasattr(layer, "bandCount") if layer is not None else False
            except RuntimeError:
                group.removeChildNode(node)
                removed.append(str(name))
                continue
            if not checked or (excluded_layer_ids and layer_id in excluded_layer_ids):
                group.removeChildNode(node)
                removed.append(str(name))
                continue
            node.setCustomProperty("legend/title-label", layer_label(layer_name))
            if is_raster:
                _polish_raster_legend_nodes(model, node, legend_pt=legend_pt)

    prune(root)
    return removed


def _add_label(layout, text: str, rect: Mapping[str, float], size_pt: float, *,
               align: str = "left", bold: bool = False, color: str = "#1a1a1a"):
    from qgis.core import QgsLayoutItemLabel

    label = QgsLayoutItemLabel(layout)
    label.setText(str(text))
    label.setTextFormat(_text_format(cjk_font(size_pt, bold=bold), color))
    label.setHAlign(_alignment(align))
    from qgis.PyQt.QtCore import Qt

    label.setVAlign(int(Qt.AlignTop))
    label.attemptMove(_point(rect["x_mm"], rect["y_mm"]))
    label.attemptResize(_size(rect["width_mm"], rect["height_mm"]))
    layout.addLayoutItem(label)
    return label


def _add_panel_label(
    layout,
    preset: LayoutPreset,
    rect: Mapping[str, float],
    text: str,
    *,
    font_pt: float | None = None,
    style: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Render a bold sans-serif panel badge at the map cell's top-left.

    ISSUE-044: the badge is drawn as two items sharing the same tight rect - a
    translucent white rounded box (``QgsLayoutItemShape``) and a transparent,
    fully centred glyph label.  Splitting them lets the glyph be nudged to the
    optical centre (QGIS centres on the font ascent/descent box, which sits a
    fraction of a millimetre low) while the visible box stays put.  The result
    is a crisp, compact badge with the bold ``a``/``b`` dead-centre.
    """

    from qgis.core import (
        QgsFillSymbol,
        QgsLayoutItemLabel,
        QgsLayoutItemShape,
        QgsLayoutSize,
        QgsUnitTypes,
    )
    from qgis.PyQt.QtCore import Qt

    config = dict(PANEL_LABEL_DEFAULTS)
    config.update(dict(style or {}))
    size_pt = float(font_pt if font_pt is not None else preset.panel_label_pt or 8.0)
    badge_rect = panel_label_rect(rect, text, font_pt=size_pt, style=config)
    width = float(badge_rect["width_mm"])
    height = float(badge_rect["height_mm"])

    background = _qcolor(str(config.get("background_color") or "#FFFFFF"))
    try:
        background.setAlpha(int(config.get("background_alpha", 215)))
    except Exception:
        pass
    frame = _qcolor(str(config.get("frame_color") or "#8A8A8A"))
    try:
        frame.setAlpha(int(config.get("frame_alpha", 150)))
    except Exception:
        pass

    badge = QgsLayoutItemShape(layout)
    badge.setShapeType(QgsLayoutItemShape.Rectangle)
    try:
        badge.setSymbol(
            QgsFillSymbol.createSimple(
                {
                    "color": "%d,%d,%d,%d"
                    % (background.red(), background.green(), background.blue(), background.alpha()),
                    "outline_color": "%d,%d,%d,%d"
                    % (frame.red(), frame.green(), frame.blue(), frame.alpha()),
                    "outline_width": "0.15",
                }
            )
        )
    except Exception:
        pass
    badge.attemptMove(_point(badge_rect["x_mm"], badge_rect["y_mm"]))
    badge.attemptResize(_size(width, height))
    layout.addLayoutItem(badge)

    label = QgsLayoutItemLabel(layout)
    label.setText(str(text))
    family = str(config.get("font_family") or "").strip() or None
    label.setTextFormat(
        _text_format(
            cjk_font(size_pt, bold=True, family=family),
            str(config.get("color") or "#111111"),
        )
    )
    label.setHAlign(int(Qt.AlignHCenter) | int(Qt.AlignVCenter))
    label.setVAlign(int(Qt.AlignVCenter))
    label.setMargin(0.0)
    try:
        label.setMarginX(0.0)
        label.setMarginY(0.0)
    except Exception:
        pass
    label.setBackgroundEnabled(False)
    label.setFrameEnabled(False)
    try:
        label.setFixedSize(
            QgsLayoutSize(width, height, QgsUnitTypes.LayoutMillimeters)
        )
    except Exception:
        pass
    # Optical centring: QGIS vertically centres the ascent/descent box, whose
    # visual middle is a little below the badge's geometric middle.
    optical_offset = float(config.get("optical_offset_mm", 0.22)) * (height / 4.4)
    label.attemptMove(
        _point(badge_rect["x_mm"], float(badge_rect["y_mm"]) - optical_offset)
    )
    label.attemptResize(_size(width, height))
    layout.addLayoutItem(label)
    return {
        "text": str(text),
        "font_pt": size_pt,
        "bold": True,
        "rect_mm": badge_rect,
        "background_alpha": int(config.get("background_alpha", 215)),
        "h_align": "center",
        "v_align": "center",
    }


def _alignment(name: str) -> int:
    # ISSUE-020: PyQt5 rejects a composite Qt.Alignment object in
    # QgsLayoutItemLabel.setHAlign(); the integer flag value is accepted.
    from qgis.PyQt.QtCore import Qt

    value = {
        "left": int(Qt.AlignLeft),
        "center": int(Qt.AlignHCenter),
        "right": int(Qt.AlignRight),
    }.get(str(name).lower(), int(Qt.AlignLeft))
    return value | int(Qt.AlignVCenter)

def fit_extent_to_aspect(
    extent: Sequence[float], width_mm: float, height_mm: float, padding: float = 0.03
) -> list[float]:
    """Expand a bbox so its aspect ratio matches the map frame (no distortion)."""

    min_x, min_y, max_x, max_y = (float(v) for v in extent[:4])
    if min_x > max_x:
        min_x, max_x = max_x, min_x
    if min_y > max_y:
        min_y, max_y = max_y, min_y
    width = max(max_x - min_x, 1e-9)
    height = max(max_y - min_y, 1e-9)
    target = max(float(width_mm), 1e-6) / max(float(height_mm), 1e-6)
    centre_x = (min_x + max_x) / 2.0
    centre_y = (min_y + max_y) / 2.0
    if width <= 1e-8 and height <= 1e-8:
        # ISSUE-032: a single-point layer has a zero-size extent.  Multiplication
        # by the aspect ratio never grows a zero, which produced a degenerate
        # map (and a 2.5e-10 degree graticule).  Fall back to a ~0.4 degree box.
        width = height = 0.4
    if width / height < target:
        width = height * target
    else:
        height = width / target
    width *= 1.0 + 2.0 * float(padding)
    height *= 1.0 + 2.0 * float(padding)
    return [
        centre_x - width / 2.0,
        centre_y - height / 2.0,
        centre_x + width / 2.0,
        centre_y + height / 2.0,
    ]



def _map_extent_for(rect: Mapping[str, float], preset: LayoutPreset, layer_extent, bbox):
    """Compute a padded extent matching the map frame's aspect ratio."""

    # ISSUE-044: the default 3% halo left a visible white band inside the map
    # frame (and made the panel badge look like a white square on white).
    # Presets that must fill the frame edge-to-edge set extent_padding: 0.
    try:
        padding = float(preset.map.get("extent_padding", 0.03))
    except Exception:
        padding = 0.03
    if bbox:
        base = [float(v) for v in bbox[:4]]
    elif layer_extent is not None and not layer_extent.isNull():
        base = [
            float(layer_extent.xMinimum()),
            float(layer_extent.yMinimum()),
            float(layer_extent.xMaximum()),
            float(layer_extent.yMaximum()),
        ]
    else:
        base = [0.0, 0.0, 1.0, 1.0]
    return fit_extent_to_aspect(base, rect["width_mm"], rect["height_mm"], padding=padding)


def _add_north_arrow(layout, map_item, preset: LayoutPreset, rect: Mapping[str, float]) -> dict[str, Any]:
    from qgis.core import QgsLayoutItemPicture

    config = preset.north_arrow if isinstance(preset.north_arrow, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    svg = north_arrow_svg(config.get("svg"))
    if not svg:
        return {"visible": False, "reason": "no bundled north arrow SVG"}
    size = float(config.get("size_mm", 9.0))
    margin = float(config.get("margin_mm", 2.0))
    anchor = str(config.get("anchor") or "top-right").lower()
    if anchor == "bottom-right":
        x = rect["x_mm"] + rect["width_mm"] - size - margin
        y = rect["y_mm"] + rect["height_mm"] - size - margin
    elif anchor == "top-left":
        x = rect["x_mm"] + margin
        y = rect["y_mm"] + margin
    else:
        x = rect["x_mm"] + rect["width_mm"] - size - margin
        y = rect["y_mm"] + margin
    picture = QgsLayoutItemPicture(layout)
    picture.setPicturePath(svg)
    # The default QgsLayoutItemPicture background is opaque dark grey, which
    # paints a large block over the map (ISSUE-023).
    picture.setBackgroundEnabled(False)
    picture.attemptMove(_point(x, y))
    picture.attemptResize(_size(size, size))
    layout.addLayoutItem(picture)
    return {"visible": True, "svg": svg, "x_mm": x, "y_mm": y, "size_mm": size, "_item": picture}


def _legend_entry_metrics(shown_layers: Sequence[Any], legend_pt: float) -> tuple[int, float]:
    """Estimate total legend class entries and widest label width (mm)."""
    count = 0
    max_width = 0.0
    for layer in shown_layers:
        renderer = layer.renderer() if hasattr(layer, "renderer") else None
        labels: list[str] = []
        if renderer is not None:
            if hasattr(renderer, "classes"):
                try:
                    labels = [str(c.label or "") for c in renderer.classes()]
                except Exception:
                    labels = []
            elif hasattr(renderer, "categories"):
                try:
                    labels = [str(c.label() or "") for c in renderer.categories()]
                except Exception:
                    labels = []
            elif hasattr(renderer, "ranges"):
                try:
                    labels = [str(r.label() or "") for r in renderer.ranges()]
                except Exception:
                    labels = []
        if labels:
            count += len(labels)
            for lbl in labels:
                max_width = max(max_width, estimate_text_width_mm(lbl, legend_pt))
        else:
            count += 1
            name = layer.name() if hasattr(layer, "name") else ""
            max_width = max(max_width, estimate_text_width_mm(name, legend_pt))
    return count, max_width


def _add_legend(layout, map_item, preset: LayoutPreset, rect: Mapping[str, float],
                *, visible_layers: Sequence[Any], legend_layers: Sequence[Any] | None = None,
                title: str | None = None, lang: str | None = None) -> dict[str, Any]:
    from qgis.core import QgsLayoutItemLegend

    config = preset.legend if isinstance(preset.legend, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    shown_layers = list(legend_layers) if legend_layers is not None else list(visible_layers)
    if legend_layers is not None and not shown_layers:
        return {"visible": False, "reason": "all layers excluded from legend"}
    legend = QgsLayoutItemLegend(layout)
    legend.setLinkedMap(map_item)
    # Keep empty legend box transparent so it never paints over adjacent graticule ticks.
    try:
        legend.setBackgroundEnabled(bool(config.get("background", False)))
    except Exception:
        pass
    # Multi-panel presets can disable map filtering so a shared legend keeps
    # every class from every styled layer (otherwise a comparison legend
    # collapses to the first class visible in map 1).
    legend.setLegendFilterByMapEnabled(bool(config.get("filter_by_map", True)))
    legend.setAutoUpdateModel(False)
    effective_lang = str(lang or config.get("lang") or "zh").lower()
    preset_title = str(config.get("title") or "").strip()
    if title is not None and str(title).strip():
        legend_title = str(title)
    elif effective_lang == "en" and (not preset_title or preset_title == "\u56fe\u4f8b"):
        legend_title = "Legend"
    else:
        legend_title = preset_title or ("Legend" if effective_lang == "en" else "\u56fe\u4f8b")
    legend.setTitle(legend_title)
    legend_pt = preset.font("legend_pt", 8.0)
    explicit_cols = config.get("explicit_columns")
    symbol_width = float(config.get("symbol_width_mm", 4.6))
    column_space = float(config.get("column_space_mm", 2.0))
    if explicit_cols is not None:
        columns = max(1, min(int(explicit_cols), 4))
    elif config.get("columns_auto"):
        entry_count, max_label_mm = _legend_entry_metrics(shown_layers, legend_pt)
        columns = auto_legend_columns(
            entry_count,
            float(rect["width_mm"]),
            max_label_mm,
            position=str(config.get("position") or "bottom"),
            symbol_width_mm=symbol_width,
            column_space_mm=column_space,
        )
    else:
        columns = max(1, min(int(config.get("columns", 1)), 4))
    legend.setColumnCount(columns)
    # ISSUE-044: never split a layer's classes unexpectedly on narrow presets,
    # but when multi-column layout is explicitly or automatically chosen for a
    # single layer, QGIS requires splitLayer=True to distribute classes across columns.
    if config.get("columns_auto") and columns > 1 and len(shown_layers) == 1:
        split_layer = True
    elif "split_layer" in config and config["split_layer"] is not None:
        split_layer = bool(config["split_layer"])
    else:
        split_layer = bool(columns > 1 and len(shown_layers) == 1)
    try:
        legend.setSplitLayer(split_layer)
    except Exception:
        pass
    legend.setResizeToContents(False)
    legend.setColumnSpace(column_space)
    legend.setBoxSpace(float(config.get("box_space_mm", 1.2)))
    legend.setSymbolWidth(symbol_width)
    symbol_height = float(config.get("symbol_height_mm", 3.6))
    if preset.map.get("shared_extent") and config.get("position") == "right" and len(shown_layers) == 1:
        from qgis.core import QgsSingleBandPseudoColorRenderer
        renderer = shown_layers[0].renderer()
        if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
            shader = renderer.shader().rasterShaderFunction()
            if shader.colorRampTypeAsQString().upper() == "INTERPOLATED":
                symbol_height = max(symbol_height, min(16, float(rect["height_mm"]) * .24))
    legend.setSymbolHeight(symbol_height)
    # Replace QGIS's default 0-mm cosmetic raster swatch pen with a print-safe
    # 0.15 mm stroke across all layouts while preserving explicit configuration.
    draw_raster_stroke = bool(config.get("draw_raster_stroke", True))
    raster_stroke_width = float(config.get("raster_stroke_width_mm", 0.15))
    raster_stroke_color = _qcolor(str(config.get("raster_stroke_color") or "#5f6c72"))
    for setter, value in (
        ("setDrawRasterStroke", draw_raster_stroke),
        ("setRasterStrokeWidth", raster_stroke_width),
        ("setRasterStrokeColor", raster_stroke_color),
    ):
        method = getattr(legend, setter, None)
        if method is not None:
            try:
                method(value)
            except Exception:
                pass
    _style_legend_text(layout, legend, preset)
    if config.get("row_gap_mm") is not None:
        from qgis.core import QgsLegendStyle

        parts = _legend_components()
        for part in (parts.Title, parts.Group, parts.Subgroup, parts.Symbol, parts.SymbolLabel):
            style = legend.style(part)
            style.setMargin(0)
            if part == parts.Title:
                style.setMargin(QgsLegendStyle.Bottom, 1.0)
            elif part == parts.SymbolLabel:
                style.setMargin(QgsLegendStyle.Left, .95)
            else:
                style.setMargin(QgsLegendStyle.Top, config["row_gap_mm"])
            legend.setStyle(part, style)
    shown_ids = {layer.id() for layer in shown_layers if hasattr(layer, "id")}
    excluded_ids = {
        layer.id()
        for layer in visible_layers
        if hasattr(layer, "id") and layer.id() not in shown_ids
    }
    removed = filter_legend_nodes(
        legend,
        excluded_layer_ids=excluded_ids or None,
        legend_pt=preset.font("legend_pt", 8.0),
    )
    legend.attemptMove(_point(rect["x_mm"], rect["y_mm"]))
    legend.attemptResize(_size(rect["width_mm"], rect["height_mm"]))
    layout.addLayoutItem(legend)
    # Force a legend rebuild now that the linked map + filtered model exist,
    # then shrink/grow the frame to the real rendered content.  Without this the
    # legend keeps the preset's full-height box and overflows the page
    # (ISSUE-025).
    try:
        legend.updateLegend()
    except Exception:
        pass
    fitted = _fit_legend_height(layout, legend, rect, preset)
    # Keep the legend frame equal to its real rendered content: QGIS grows the
    # item on export, so a box shorter than its content clips the last classes
    # (ISSUE-044).  The fitter may have reduced the font/symbols to make the
    # content fit inside the reserved strip.
    width = float(rect["width_mm"])
    height = float(fitted.get("height_mm", rect["height_mm"]))
    if config.get("horizontal_align") == "center" and fitted.get("content_width_mm"):
        content_width = min(width, fitted["content_width_mm"] + 1)
        rect = dict(rect, x_mm=rect["x_mm"] + (width - content_width) / 2)
        width = content_width
        legend.attemptMove(_point(rect["x_mm"], rect["y_mm"]))
    if config.get("vertical_align") == "center":
        rect = dict(rect, y_mm=rect["y_mm"] + max(0, (rect["height_mm"] - height) / 2))
        legend.attemptMove(_point(rect["x_mm"], rect["y_mm"]))
    try:
        legend.attemptResize(_size(width, height))
        legend.updateLegend()
    except Exception:
        pass
    return {
        "visible": True,
        "title": legend_title,
        "layers": [layer.name() for layer in shown_layers],
        "removed_hidden": removed,
        "_item": legend,
        "x_mm": rect["x_mm"],
        "y_mm": rect["y_mm"],
        "width_mm": width,
        "height_mm": height,
        "content_height_mm": fitted.get("content_height_mm"),
        "content_width_mm": fitted.get("content_width_mm"),
        "clamped": fitted.get("clamped", False),
        "columns": columns,
        "split_layer": split_layer,
        "legend_pt": fitted.get("legend_pt"),
    }


def _legend_content_size(legend) -> tuple[float, float] | None:
    """Return the real rendered legend size in millimetres, or ``None``.

    ``QgsLayoutExporter.legendSize`` does not exist on QGIS 3.44 and
    ``QgsLayoutItemLegend.minimumSize()`` reports 0x0 until a render context
    exists.  ``QgsLegendRenderer`` computes the true layout in millimetres from
    the item's own settings, which is what export will draw.
    """

    try:
        from qgis.core import QgsLegendRenderer

        renderer = QgsLegendRenderer(legend.model(), legend.legendSettings())
        size = renderer.minimumSize()
        if size is None:
            return None
        width = float(size.width())
        height = float(size.height())
        if not (width > 0 and 0 < height < 5000):
            return None
        return width, height
    except Exception:
        return None


def _fit_legend_height(layout, legend, rect: Mapping[str, float], preset: LayoutPreset) -> dict[str, Any]:
    """Resize a legend so every entry is visible with zero clipping.

    The legend is measured with ``QgsLegendRenderer`` (true mm size).  If the
    content is taller than the reserved strip, the symbol height, box spacing
    and font size are progressively reduced until it fits.  The final frame is
    always at least as tall as the content (ISSUE-044).
    """

    height = float(rect["height_mm"])
    content = _legend_content_size(legend)
    if content is None:
        # Fall back to the item's own box; adjustBoxSize() grows/shrinks to the
        # minimum content box when a render context is unavailable.
        try:
            legend.adjustBoxSize()
            size = legend.sizeWithUnits()
            if size is not None and size.height() > 0:
                content = (float(size.width()), float(size.height()))
        except Exception:
            content = None
    if content is None:
        return {"height_mm": height, "clamped": False}

    base_pt = preset.font("legend_pt", 8.0)
    symbol_height = float(legend.symbolHeight())
    symbol_width = float(legend.symbolWidth())
    box_space = float(legend.boxSpace())
    column_space = float(legend.columnSpace())
    content_width, content_height = content
    legend_pt = base_pt
    # Compact typography until the full content fits the reserved strip.  The
    # floor (5.5 pt / 1.6 mm symbols) is still print-legible at journal width.
    for _ in range(8):
        if content_height <= height - 0.4:
            break
        symbol_height = max(1.6, symbol_height - 0.35)
        symbol_width = max(2.2, symbol_width - 0.4)
        box_space = max(0.0, box_space - 0.2)
        column_space = max(0.6, column_space - 0.2)
        if content_height > height * 1.06 and legend_pt > 5.5:
            legend_pt = max(5.5, legend_pt - 0.5)
            _style_legend_text(layout, legend, preset, font_pt=legend_pt)
        try:
            legend.setSymbolHeight(symbol_height)
            legend.setSymbolWidth(symbol_width)
            legend.setBoxSpace(box_space)
            legend.setColumnSpace(column_space)
            legend.updateLegend()
        except Exception:
            break
        measured = _legend_content_size(legend)
        if measured is None:
            break
        content_width, content_height = measured

    # Never clip: the frame follows the measured content, with a hairline pad.
    target_height = max(4.0, content_height + 0.8)
    if target_height > height + 0.05:
        # Content still exceeds the preset strip (e.g. a very dense legend).
        # Keep the frame at the content height so the entries stay visible;
        # the page-level bounds check reports the overflow instead of silently
        # cutting classes off.
        target_height = content_height + 0.8
    legend.attemptResize(_size(rect["width_mm"], target_height))
    return {
        "height_mm": round(target_height, 2),
        "content_height_mm": round(content_height, 2),
        "content_width_mm": round(content_width, 2),
        "clamped": bool(target_height < height - 0.01),
        "legend_pt": round(legend_pt, 2),
        "symbol_height_mm": round(symbol_height, 2),
        "symbol_width_mm": round(symbol_width, 2),
    }



def _layout_item_bounds(layout, preset: LayoutPreset) -> list[dict[str, Any]]:
    """Return on-page bounds for every layout item (PIT-008 diagnostics)."""

    items: list[dict[str, Any]] = []
    try:
        layout_items = layout.items()
    except Exception:
        return items
    for item in layout_items:
        if not hasattr(item, "pagePositionWithUnits"):
            continue
        try:
            position = item.pagePositionWithUnits()
            size = item.sizeWithUnits()
            units = position.units()
            factor = 1.0
            layout_units = _units()
            if units == layout_units.LayoutInches:
                factor = MM_PER_INCH
            elif units == layout_units.LayoutCentimeters:
                factor = 10.0
            elif units == layout_units.LayoutPoints:
                factor = MM_PER_INCH / 72.0
            elif units == layout_units.LayoutPixels:
                factor = MM_PER_INCH / float(layout.renderContext().dpi() or 96.0)
            x_mm = float(position.x()) * factor
            y_mm = float(position.y()) * factor
            width_mm = float(size.width()) * factor
            height_mm = float(size.height()) * factor
        except Exception:
            continue
        items.append(
            {
                "id": str(getattr(item, "id", lambda: "")() or ""),
                "type": type(item).__name__,
                "x_mm": round(x_mm, 2),
                "y_mm": round(y_mm, 2),
                "width_mm": round(width_mm, 2),
                "height_mm": round(height_mm, 2),
                "within_page": (
                    x_mm >= -0.6
                    and y_mm >= -0.6
                    and x_mm + width_mm <= preset.width_mm + 0.6
                    and y_mm + height_mm <= preset.height_mm + 0.6
                ),
            }
        )
    return items


def _map_occupancy(map_item, rect, label_boxes=None, *, protect_labels=False):
    import numpy as np
    from qgis.core import QgsMapRendererSequentialJob
    from qgis.PyQt.QtCore import QSizeF
    from qgis.PyQt.QtGui import QColor, QImage

    size = QSizeF(round(rect["width_mm"] * 3), round(rect["height_mm"] * 3))
    settings = map_item.mapSettings(map_item.extent(), size, 76.2, True)
    settings.setBackgroundColor(QColor(0, 0, 0, 0))
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    protected = []
    if label_boxes is not None or protect_labels:
        from qgis.PyQt.QtCore import QPointF
        results = job.takeLabelingResults()
        for label in results.allLabels() if results else ():
            points = [map_item.mapToScene(map_item.mapToItemCoords(QPointF(p.x(), p.y())))
                      for p in label.cornerPoints]
            if points:
                protected.append((min(p.x() for p in points), min(p.y() for p in points),
                                  max(p.x() for p in points), max(p.y() for p in points)))
        if label_boxes is not None:
            label_boxes.extend(protected)
    image = job.renderedImage().convertToFormat(QImage.Format_RGBA8888)
    if job.errors() or image.isNull():
        return None
    pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8)
    occupied = pixels.reshape(image.height(), image.width(), 4)[:, :, 3] > 0
    if protect_labels:
        for left, top, right, bottom in protected:
            x, y = rect["x_mm"], rect["y_mm"]
            occupied[max(0, int((top-y)*3)-6):max(0, math.ceil((bottom-y)*3)+6),
                     max(0, int((left-x)*3)-6):max(0, math.ceil((right-x)*3)+6)] = True
    return occupied if occupied.any() else None


def _position_series(items, reports, masks, columns):
    """Reserve one footprint in the union of all panels, in frame coordinates."""
    import numpy as np

    for start in range(0, len(items), columns):
        _align_comparison_ticks(items[start:start+columns], reports[start:start+columns])
    for col in range(columns):
        _align_comparison_ticks(items[col::columns], reports[col::columns], vertical=True)
    for index, item in enumerate(items):
        item.setCustomProperty("gismap/seriesIndex", index)
        item.setCustomProperty("gismap/seriesColumns", columns)
    union = None
    if all(m is not None for m in masks):
        h, w = (min(m.shape[i] for m in masks) for i in (0, 1))
        union = np.logical_or.reduce([m[:h, :w] for m in masks])
    for key in ("scale_bar", "north_arrow"):
        parts = [(r["rect_mm"], r[key], r[key].pop("_item", None)) for r in reports]
        if union is None or any(item is None for _, _, item in parts):
            continue
        sizes = [item.sizeWithUnits() for _, _, item in parts]
        rect, info, _ = parts[0]
        preferred = info["x_mm"] - rect["x_mm"], info["y_mm"] - rect["y_mm"]
        width, height = max(s.width() for s in sizes), max(s.height() for s in sizes)
        position = _empty_position(union, width, height, preferred)
        if position is None:
            for item in items:
                item.setCustomProperty("gismap/noSpace/" + key, True)
            break
        for rect, info, item in parts:
            x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
            item.attemptMove(_point(x, y))
            info.update(x_mm=x, y_mm=y, placement="shared")
    for report in reports:
        for key in ("scale_bar", "north_arrow"):
            report[key].pop("_item", None)


def _empty_position(mask, width, height, preferred, *, lower_left=False):
    """Find the nearest clear rectangle, including a 1 mm buffer on each side."""
    import numpy as np

    rows, cols = mask.shape
    width = math.ceil(width * 3) + 6
    height = math.ceil(height * 3) + 6
    if width + 6 > cols or height + 6 > rows:
        return None
    summed = np.pad(mask.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    counts = (summed[height:, width:] - summed[:-height, width:]
              - summed[height:, :-width] + summed[:-height, :-width])
    ys, xs = np.where(counts[3:-3, 3:-3] == 0)
    if lower_left:
        fits = (xs + 3 + width/2 < cols/2) & (ys + 3 + height/2 > rows/2)
        xs, ys = xs[fits], ys[fits]
    if not len(xs):
        return None
    distances = (xs + 6 - preferred[0] * 3) ** 2 + (ys + 6 - preferred[1] * 3) ** 2
    best = distances.argmin()
    left, top = int(xs[best]) + 3, int(ys[best]) + 3
    mask[top:top + height, left:left + width] = True
    return left / 3 + 1, top / 3 + 1


def _place_in_map(mask, rect, report, item, width, height, preferred, *, lower_left=False):
    position = _empty_position(mask, width, height, preferred, lower_left=lower_left)
    if position is None:
        return False
    x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
    item.attemptMove(_point(x, y))
    report.update(x_mm=x, y_mm=y, placement="inside")
    return True


def _legend_opening(mask, width, height, side=None, target=(.20, .74), *, allow_upper=True):
    """Find a roomy opening at 3 px/mm, after reserving labels and decorations."""
    import numpy as np

    rows, cols = mask.shape
    w, h = math.ceil(width*3), math.ceil(height*3)
    summed = np.pad(mask.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    # Prefer breathing room on every side to a closer but cramped placement.
    # Keep at least 2.67 mm (8 px) clearance on medium/wide maps so inset legends
    # never crowd point labels (e.g. S01); on narrow single-column frames (< 86 mm)
    # allow down to 1.67 mm (5 px) because protect_labels already pads labels by 2 mm.
    if side:
        pads = (42, 33, 24, 18, 12, 8, 6)
    elif cols < 260:
        pads = (42, 33, 24, 18, 12, 8, 5)
    else:
        pads = (42, 33, 24, 18, 12, 8)
    bands = [("lower", target)]
    if allow_upper and not side:
        bands.append(("upper", (.20, .24)))
    for band, band_target in bands:
        for pad in pads:
            a, b = w + 2*pad, h + 2*pad
            if a >= cols or b >= rows:
                continue
            occupied = (summed[b:, a:] - summed[:-b, a:]
                        - summed[b:, :-a] + summed[:-b, :-a])
            yy, xx = np.where(occupied == 0)
            if not len(xx):
                continue
            cx, cy = xx + a/2, yy + b/2
            if band == "lower":
                good = (cy > rows*.52) & ((cx < cols*.42) | (cx > cols*.58))
                if side:
                    good &= (cx > cols/2) if side == "bottom-right" else (cx < cols/2)
            else:
                good = (cy < rows*.48) & ((cx < cols*.42) | (cx > cols*.58))
            if not good.any():
                continue
            dx = np.minimum(cx, cols-cx)/cols - band_target[0]
            score = dx**2 + (cy/rows - band_target[1])**2
            i = int(np.argmin(np.where(good, score, np.inf)))
            x, y = int(xx[i]), int(yy[i])
            mask[y:y+b, x:x+a] = True
            v_edge = "bottom" if band == "lower" else "top"
            h_edge = "right" if cx[i] > cols/2 else "left"
            return dict(left=(x+pad)/3, top=(y+pad)/3, clearance_mm=round(pad/3, 2),
                        anchor=f"{v_edge}-{h_edge}")
    return None


def _adaptive_sizes(rect, fraction=.088):
    short = min(rect["width_mm"], rect["height_mm"])
    return round(min(17, max(7, short*fraction)), 2), round(min(6, max(3, short*.032)), 2)


from .multiscale import (
    _add_detail_leaders, _link_detail, _leader_segment as _leader_segment,
    resolve_panel_extents as resolve_panel_extents, detail_grid, add_locator,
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
) -> tuple[Any, dict[str, Any]]:
    """Create a ``QgsPrintLayout`` from a preset (single or multi-map).

    ``panel_layer_indices`` optionally gives, per map cell, the indices into
    ``layers`` that the panel may draw.  When present every map item gets
    ``setKeepLayerSet(True)`` and its own ``setLayers()`` list, so comparison
    panels can show different layers (ISSUE-044).
    """

    from qgis.core import (
        QgsLayoutItemMap,
        QgsPrintLayout,
        QgsRectangle,
    )

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    page = layout.pageCollection().page(0)
    smart = (
        preset.map.get("smart_layout", False)
        and (preset.rows == 1 or (preset.map.get("automatic") and preset.columns == 1 and preset.rows == 2))
        and (
            preset.legend.get("position") == "bottom"
            or (preset.map.get("automatic") and preset.legend.get("position") == "right")
        )
    )
    charts = []
    summary = None
    original_title_height = preset.title.get("height_mm", 8)
    if map_statistics is not None:
        from . import map_charts

        if not isinstance(map_statistics, Mapping) or not smart or preset.map_count != 1:
            raise LayoutError("map_statistics needs a single smart map preset", code="INVALID_PARAMETER")
        charts = map_statistics.get("charts", ["donut", "marginals"])
        source = map_statistics.get("layer")
        if (preset.map.get("automatic") and "charts" not in map_statistics
                and isinstance(source, int) and 0 <= source < len(layers)):
            from qgis.core import QgsPalettedRasterRenderer

            renderer = layers[source].renderer()
            if isinstance(renderer, QgsPalettedRasterRenderer):
                # Avoid a crowded ring of percentages for many classes.
                charts = ["donut"] if len(renderer.classes()) <= 6 else ["marginals"]
        if (not isinstance(charts, list) or not charts or any(
                chart not in ("donut", "marginals", "bars", "profile", "board") for chart in charts)
                or not isinstance(source, int) or not 0 <= source < len(layers)):
            raise LayoutError("Invalid statistics charts or layer index", code="INVALID_PARAMETER")
        if "marginals" in charts:
            preset = replace(preset, page={**preset.page, "width_mm": preset.width_mm + 26,
                                          "height_mm": preset.height_mm + 26},
                             margins_mm={**preset.margins_mm, "left": preset.margins_mm["left"] + 26},
                             title={**preset.title, "visible": True,
                                    "height_mm": original_title_height + 26})
        if "board" in charts and not map_statistics.get("board"):
            raise LayoutError("Provide analysis board settings", code="INVALID_PARAMETER")
    if smart:
        preset = replace(
            preset,
            subtitle={**preset.subtitle, "visible": bool(subtitle) and preset.subtitle.get("visible")},
            footer={**preset.footer, "visible": bool(footer) and preset.footer.get("visible")},
            grid={**preset.grid, "frame": "interior_ticks", "frame_width_mm": 1.7,
                  "frame_pen_mm": preset.map.get("reference_pen_mm", 0.24)},
        )
    page.setPageSize(_size(preset.width_mm, preset.height_mm))
    # QGIS 3.44 QgsLayoutItemPage has no setPageMargins(); margins are applied
    # per-item through the preset geometry below (ISSUE-020).

    layers = list(layers)
    visible_layers = list(visible_layers) if visible_layers is not None else layers
    map_rects = map_cell_rects(preset)
    panel_texts = resolve_panel_labels(preset, panel_labels)
    detail_colors = preset.map.get("detail_colors", [])
    below = preset.panel_label_style.get("position") == "below"
    caption_space = 6.5 if (smart or below) and panel_texts else 0
    if below:
        for rect in map_rects:
            rect["height_mm"] -= caption_space
    # Leave room for the scale and arrow outside the outermost labelled
    # points on narrow pages. Explicit panel extents bypass this padding.
    if (preset.map.get("automatic") and len(map_rects) == 1
            and map_rects[0]["width_mm"] < 80 and not panel_extents
            and any(getattr(layer, "labelsEnabled", lambda: False)()
                    and getattr(layer, "geometryType", lambda: None)() == 0
                    for layer in visible_layers)):
        padding = max(0.20, float(preset.map.get("extent_padding", 0.03)))
        preset = replace(preset, map={**preset.map, "extent_padding": padding})
    extents = resolve_panel_extents(preset, map_rects, bbox or _bbox_from_layers(layers), panel_extents)
    masks = []
    leader_obstacles = [] if preset.map.get("detail_leaders") and detail_colors else None
    map_reports: list[dict[str, Any]] = []
    panel_reports: list[dict[str, Any]] = []
    map_items = []
    adjustments = []
    series = preset.map.get("shared_extent") and len(map_rects) > 1
    for index, rect in enumerate(map_rects):
        map_item = QgsLayoutItemMap(layout)
        map_item.attemptMove(_point(rect["x_mm"], rect["y_mm"]))
        map_item.attemptResize(_size(rect["width_mm"], rect["height_mm"]))
        layout.addLayoutItem(map_item)
        if panel_layer_indices is not None and index < len(panel_layer_indices):
            # ISSUE-044: per-panel layer isolation.  setLayers() alone is not
            # enough because QgsLayoutItemMap otherwise re-syncs from the
            # project's visible layers at export time; setKeepLayerSet(True)
            # freezes the per-panel set.
            panel_layers = [
                layers[layer_index]
                for layer_index in panel_layer_indices[index]
                if 0 <= layer_index < len(layers)
            ]
            map_item.setKeepLayerSet(True)
            map_item.setLayers(panel_layers if panel_layers else visible_layers)
        else:
            map_item.setLayers(visible_layers if visible_layers else layers)
            map_item.setKeepLayerSet(True)
        # Panels keep a shared extent in the map CRS (never WGS84 degrees when
        # layers are projected, see ISSUE-057); set CRS before extent so scale
        # bar and frame transforms match the project coordinate system.
        if layers and layers[0].crs().isValid():
            map_item.setCrs(layers[0].crs())
        extent = extents[index]
        map_item.setExtent(
            QgsRectangle(extent[0], extent[1], extent[2], extent[3])
        )
        detail = bool(detail_colors and index)
        frame_color = detail_colors[index - 1] if detail else "#333333"
        if detail or (below and not preset.grid.get("visible", True)):
            from qgis.core import QgsLayoutMeasurement

            map_item.setFrameEnabled(True)
            map_item.setFrameStrokeColor(_qcolor(frame_color))
            map_item.setFrameStrokeWidth(QgsLayoutMeasurement(0.45 if detail else preset.map.get("reference_pen_mm", 0.16)))
            grid_report = {"enabled": False}
        else:
            grid_report = _add_grid(
                map_item, preset, extent,
                annotation_sides=_grid_annotation_sides(preset, index, len(map_rects)),
            )
        if detail:
            _link_detail(map_items[0], map_item, frame_color, rect["name"])
            grid_report["overview_color"] = frame_color
        adaptive = bool(preset.map.get("adaptive_furniture") and len(map_rects) == 1)
        furniture = preset
        if adaptive:
            size, margin = _adaptive_sizes(rect, preset.north_arrow.get("fraction", .088))
            furniture = replace(preset, north_arrow={**preset.north_arrow, "size_mm": size, "margin_mm": margin},
                                scale_bar={"max_fraction": .38 if rect["width_mm"] < 80 else .26, **preset.scale_bar})
        north = {"visible": False} if detail else _add_north_arrow(layout, map_item, furniture, rect)
        scale = _add_scale_bar(layout, map_item, furniture, rect)
        mask = (_map_occupancy(map_item, rect, leader_obstacles if index == 0 else None,
                               protect_labels=True) if smart or below or adaptive else None)
        arrow, bar = north.get("_item"), scale.get("_item")
        if arrow is not None and bar is not None:
            arrow_box = arrow.mapRectToScene(arrow.rect())
            bar_box = bar.mapRectToScene(bar.rect())
            if arrow_box.intersects(bar_box):
                top = bar_box.top() - arrow_box.height() - 2
                if top >= rect["y_mm"] + 2:
                    adjustments.append({"action": "move_north_arrow", "panel": index,
                                        "from_y_mm": north["y_mm"], "to_y_mm": top})
                    north["y_mm"] = top
                    arrow.attemptMove(_point(north["x_mm"], top))
        if charts:
            if layers[source] not in map_item.layers():
                raise LayoutError("Statistics layer is hidden", code="INVALID_PARAMETER")
            try:
                summary = map_charts.raster_summary(layers[source], map_statistics, extent, map_item.crs(),
                                                    statistics_source)
                if "profile" in charts:
                    summary["profile"] = map_charts.elevation_profile(
                        layers, map_statistics.get("profile"), extent, map_item.crs())
                    map_charts.mark_profile(layout, summary["profile"], rect, extent, mask)
            except (ValueError, RuntimeError) as exc:
                raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
            if "marginals" in charts:
                map_charts.marginals(layout, summary, rect)
            summary["charts"] = charts
        if detail_colors and not index and mask is not None:
            rows, cols = mask.shape
            for left, bottom, right, top in extents[1:]:
                x0 = int(cols * (left - extent[0]) / (extent[2] - extent[0]))
                x1 = math.ceil(cols * (right - extent[0]) / (extent[2] - extent[0]))
                y0 = int(rows * (extent[3] - top) / (extent[3] - extent[1]))
                y1 = math.ceil(rows * (extent[3] - bottom) / (extent[3] - extent[1]))
                mask[y0:y1, x0:x1] = True
        for decoration in (scale, north):
            if series:
                continue
            item = decoration.pop("_item", None)
            if item is None or mask is None:
                if adaptive and item is not None:
                    decoration["placement"] = "unverified"
                continue
            size = item.sizeWithUnits()
            preferred = (decoration["x_mm"] - rect["x_mm"], decoration["y_mm"] - rect["y_mm"])
            if adaptive and decoration is scale and item.unitsPerSegment() > 0:
                # Test shorter round segments before moving the bar into the map centre.
                original = item.unitsPerSegment()
                # On a narrow column shrinking the bar can merge its numeric labels.
                for candidate in scale_segment_candidates(original, narrow=rect["width_mm"] < 80):
                    item.setUnitsPerSegment(candidate)
                    minimum = item.minimumSize()
                    item.attemptResize(_size(minimum.width(), minimum.height()))
                    s = item.sizeWithUnits()
                    if s.width() < 11 * scale["segments"] or s.height() <= 0:
                        break
                    probe = mask.copy()
                    position = _empty_position(probe, s.width(), s.height(), preferred)
                    if position and math.dist(position, preferred) <= 6:
                        size = s
                        scale.update(width_mm=s.width(), height_mm=s.height(),
                                     segment_divisor=original / candidate)
                        break
                if "segment_divisor" not in scale:
                    item.setUnitsPerSegment(original)
                    item.attemptResize(size)
                scale["units_per_segment"] = float(item.unitsPerSegment())
            if not _place_in_map(mask, rect, decoration, item, size.width(), size.height(), preferred):
                decoration["placement"] = "preset"
                left, top = preferred
                mask[max(0, int(top * 3) - 3):math.ceil((top + size.height()) * 3) + 3,
                     max(0, int(left * 3) - 3):math.ceil((left + size.width()) * 3) + 3] = True
        masks.append(mask)
        panel_report = {"visible": False}
        if "board" in charts and not panel_texts:
            panel_report = {"visible": True, **_add_panel_label(
                layout, preset, rect, "(a)", font_pt=preset.panel_label_pt or 8.5,
                style={"frame_alpha": 0, "background_alpha": 230},
            )}
            panel_reports.append(panel_report)
        elif (smart or below) and index < len(panel_texts):
            stacked_top = preset.map.get("automatic") and preset.rows == 2 and preset.columns == 1 and index == 0
            gap = 1.4 if stacked_top else (float(preset.grid.get("annotation_margin_mm", 4)) if grid_report["enabled"] else 1.1)
            if series and index // preset.columns < preset.rows - 1:
                gap = (float(preset.map_gap_mm) / 2)
            caption = dict(rect, y_mm=rect["y_mm"] + rect["height_mm"] + gap, height_mm=caption_space)
            _add_label(layout, panel_texts[index], caption, preset.panel_label_pt,
                       align="center", bold=True, color=frame_color)
            panel_report = {"visible": True, "bold": True, "text": panel_texts[index],
                            "rect_mm": caption, "placement": "below"}
            panel_reports.append(panel_report)
        elif index < len(panel_texts):
            panel_report = {
                "visible": True,
                **_add_panel_label(
                    layout,
                    preset,
                    rect,
                    panel_texts[index],
                    font_pt=preset.panel_label_pt,
                    style=preset.panel_label_style,
                ),
            }
            panel_reports.append(panel_report)
        if mask is not None and panel_report.get("visible") and panel_report.get("placement") != "below":
            pbox = panel_report.get("rect_mm")
            if isinstance(pbox, Mapping):
                pl = float(pbox["x_mm"]) - float(rect["x_mm"])
                pt_y = float(pbox["y_mm"]) - float(rect["y_mm"])
                pw = float(pbox["width_mm"])
                ph = float(pbox["height_mm"])
                mask[max(0, int(pt_y * 3) - 6):max(0, math.ceil((pt_y + ph) * 3) + 6),
                     max(0, int(pl * 3) - 6):max(0, math.ceil((pl + pw) * 3) + 6)] = True
        map_items.append(map_item)
        map_reports.append(
            {
                "name": rect["name"],
                "rect_mm": dict(rect),
                "extent": [round(v, 7) for v in extent],
                "layer_names": [
                    layer.name()
                    for layer in (
                        map_item.layers() if hasattr(map_item, "layers") else []
                    )
                ],
                "grid": grid_report,
                "north_arrow": north,
                "scale_bar": scale,
                "panel_label": panel_report,
            }
        )

    if series:
        _position_series(map_items, map_reports, masks, preset.columns)
    elif smart:
        _align_comparison_ticks(map_items, map_reports, vertical=(preset.rows > 1 and preset.columns == 1))
    legend_report: dict[str, Any] = {"visible": False}
    strip = legend_rect(preset)
    if smart:
        strip["y_mm"] += caption_space
    inset_legends = []
    inset_count = 1 if detail_colors else len(map_items)
    if (
        (smart or detail_colors)
        and preset.legend.get("visible", True)
        and not preset.legend.get("external_only")
        and not preset.legend.get("shared_external")
    ):
        for map_item, rect, mask in zip(map_items[:inset_count], map_rects, masks):
            if mask is None:
                break
            panel = map_item.layers()
            allowed = visible_layers if legend_layers is None else legend_layers
            shown = allowed if detail_colors else [layer for layer in allowed if layer in panel]
            compact = replace(preset, legend={**preset.legend, "column_space_mm": 3})
            if "donut" in charts and compact.legend.get("explicit_columns") is None:
                compact = replace(compact, legend={**compact.legend, "columns": 1})
            # Prefer the original typography. Only compact the legend when its
            # measured content will not fit the rendered opening.
            fit = preset.legend.get("fit_space")
            side = preset.legend.get("inset_side")
            spacious = adaptive or side == "bottom-right"
            if spacious:
                spacious_updates = {"row_gap_mm": 1.5, "box_space_mm": .6}
                if compact.legend.get("explicit_columns") is None:
                    spacious_updates["columns"] = 1
                compact = replace(compact, legend={**compact.legend, **spacious_updates})
            for gap in ((None, 1.5, 1.2, .95, .75) if fit else (None,)):
                attempt = compact
                if gap is not None:
                    small_pt = (max(6.5, compact.font("legend_pt", 8) - (1.5-gap)*2)
                                if spacious else 6.2)
                    cols = compact.legend.get("explicit_columns") or 2
                    attempt = replace(compact, fonts={**compact.fonts, "legend_pt": small_pt},
                                      legend={**compact.legend, "columns": cols, "row_gap_mm": gap,
                                              "column_space_mm": 2, "box_space_mm": .15,
                                              "symbol_height_mm": 1.8, "symbol_width_mm": 3})
                bounds = dict(strip, height_mm=rect["height_mm"]*.45) if spacious else strip
                info = _add_legend(layout, map_item, attempt, bounds, visible_layers=layers,
                                   legend_layers=shown, title=legend_title, lang=lang)
                item = info.pop("_item", None)
                if item is None:
                    break
                width = (info.get("content_width_mm") or strip["width_mm"]) + 1
                height = info["height_mm"]
                opening = _legend_opening(
                    mask, width, height, side,
                    preset.legend.get("target", (.20, .74)),
                    allow_upper=not side and not fit,
                )
                if opening:
                    x = rect["x_mm"] + opening.pop("left")
                    y = rect["y_mm"] + opening.pop("top")
                    item.attemptMove(_point(x, y))
                    info.update(placement="inside", x_mm=x, y_mm=y, **opening)
                placed = bool(opening)
                if placed:
                    if gap is not None:
                        info["row_gap_mm"] = gap
                    break
                layout.removeLayoutItem(item)
                item = None
            if item is None:
                break
            item.attemptResize(_size(width, height))
            info["width_mm"] = width
            inset_legends.append((item, info))
    removed_height = 0
    if map_items and len(inset_legends) == inset_count:
        for report, (_, info) in zip(map_reports, inset_legends):
            report["legend"] = info
        legend_report = inset_legends[0][1]
        map_bottom = max(rect["y_mm"] + rect["height_mm"] for rect in map_rects)
        removed_height = footer_rect(preset)["y_mm"] - map_bottom - float(
            preset.grid.get("annotation_margin_mm", 4)
        )
    elif map_items:
        for item, _ in inset_legends:
            layout.removeLayoutItem(item)
        ext_preset = preset
        if (
            (smart or preset.map.get("automatic"))
            and str(preset.legend.get("position") or "bottom").lower() == "bottom"
        ):
            ext_legend = dict(preset.legend)
            if ext_legend.get("explicit_columns") is None:
                ext_legend.setdefault("columns_auto", True)
                ext_legend.setdefault("column_space_mm", 4.0)
            ext_legend.setdefault("horizontal_align", "center")
            ext_preset = replace(preset, legend=ext_legend)
        legend_report = _add_legend(
            layout,
            map_items[0],
            ext_preset,
            strip,
            visible_layers=visible_layers,
            legend_layers=legend_layers,
            title=legend_title,
            lang=lang,
        )
        legend_report.pop("_item", None)
        if legend_title:
            legend_report["title"] = legend_title
        # Trim dead vertical space below a compact multi-column bottom legend.
        if (
            smart
            and str(ext_preset.legend.get("position") or "bottom").lower() == "bottom"
            and legend_report.get("visible")
        ):
            leg_bottom = float(legend_report["y_mm"]) + float(legend_report["height_mm"])
            target_bottom = footer_rect(preset)["y_mm"] - 2.0
            if target_bottom - leg_bottom > 4.0:
                removed_height = round(target_bottom - leg_bottom, 2)

    if "donut" in charts:
        rect, mask = map_rects[0], masks[0]
        preferred = (30, rect["height_mm"] - 56)
        position = _empty_position(mask, 40, 35, preferred) if mask is not None else None
        if position:
            x, y = rect["x_mm"] + position[0], rect["y_mm"] + position[1]
        else:
            x, y = preset.width_mm, rect["y_mm"]
            preset = replace(preset, page={**preset.page, "width_mm": preset.width_mm + 50},
                             margins_mm={**preset.margins_mm, "right": preset.margins_mm["right"] + 50})
        map_charts.donut(layout, summary, x, y)
        summary["donut_placement"] = "inside" if position else "outside"

    if smart or (detail_colors and removed_height):
        height = preset.height_mm + caption_space - removed_height
        if "bars" in charts or "profile" in charts:
            row = max(46, 10+5*len(summary["classes"]) if "bars" in charts else 0)
            if preset.width_mm < (140 if "bars" in charts and "profile" in charts else 85):
                raise LayoutError("Choose a wider preset for analysis charts", code="INVALID_PARAMETER")
            large = map_statistics.get("chart_size") == "large"
            if large:
                row += 12
            map_charts.analysis_row(layout, summary, preset.width_mm, height-6, row, large)
            height += row
        preset = replace(preset, page={**preset.page, "height_mm": height})
        page.setPageSize(_size(preset.width_mm, height))

    if "marginals" in charts:
        preset = replace(preset, title={**preset.title, "height_mm": original_title_height})

    if "board" in charts:
        from .board import draw
        try:
            preset = draw(layout, preset, map_rects[0], summary, map_statistics["board"])
        except ValueError as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc

    title_text = title if title is not None else (preset.title or {}).get("text")
    title_report = {"visible": False}
    if (preset.title or {}).get("visible", True) and title_text:
        rect = title_rect(preset)
        _add_label(
            layout,
            str(title_text),
            rect,
            preset.font("title_pt", 14.0),
            align=str((preset.title or {}).get("align") or "center"),
            bold=True,
        )
        title_report = {"visible": True, "text": str(title_text), "rect_mm": rect}

    subtitle_report = {"visible": False}
    if (preset.subtitle or {}).get("visible") and subtitle:
        top = float(preset.margins_mm.get("top", 5))
        title_height = float((preset.title or {}).get("height_mm", 12))
        rect = {
            "x_mm": float(preset.margins_mm.get("left", 5)),
            "y_mm": top + title_height,
            "width_mm": preset.width_mm
            - float(preset.margins_mm.get("left", 5))
            - float(preset.margins_mm.get("right", 5)),
            "height_mm": float((preset.subtitle or {}).get("height_mm", 8)),
        }
        _add_label(
            layout,
            str(subtitle),
            rect,
            preset.font("subtitle_pt", 9.0),
            align=str((preset.subtitle or {}).get("align") or "center"),
            color="#444444",
        )
        subtitle_report = {"visible": True, "text": str(subtitle), "rect_mm": rect}

    footer_report = {"visible": False}
    if (preset.footer or {}).get("visible") and footer:
        rect = footer_rect(preset)
        _add_label(
            layout,
            str(footer),
            rect,
            preset.font("scale_bar_pt", 7.0),
            align=str((preset.footer or {}).get("align") or "right"),
            color="#555555",
        )
        footer_report = {"visible": True, "text": str(footer), "rect_mm": rect}

    if "locator" in preset.map:
        map_reports[0]["locator"] = add_locator(
            layout, layers, map_items[0], map_rects[0], masks[0], preset.map["locator"]
        )
    if leader_obstacles is not None:
        _add_detail_leaders(layout, map_reports, detail_colors, leader_obstacles)

    adjustments.extend(cartography_review.prepare_layout(layout))
    bounds = _layout_item_bounds(layout, preset)
    report = {
        "layout_name": layout_name,
        "preset": preset.name,
        "page": {
            "width_mm": preset.width_mm,
            "height_mm": preset.height_mm,
            "orientation": ("portrait" if preset.height_mm > preset.width_mm else "landscape")
            if preset.map.get("automatic") else preset.page.get("orientation"),
        },
        "dpi": preset.dpi,
        "maps": map_reports,
        "adjustments": adjustments,
        "map_statistics": summary,
        "title": title_report,
        "subtitle": subtitle_report,
        "legend": legend_report,
        "footer": footer_report,
        "panel_labels": panel_reports,
        "items": bounds,
        "all_items_within_page": all(item["within_page"] for item in bounds),
        "font_family": _legend_font_family(),
    }
    return layout, report


def _combined_extent(layers: Sequence[Any], *, target_crs=None, strict=False):
    from qgis.core import QgsCoordinateTransform, QgsProject, QgsRectangle

    # ISSUE-024: QGIS 3.44 renamed QgsRectangle.combinedExtent() to
    # combineExtentWith(); the old call raises AttributeError at runtime.
    combined = QgsRectangle()
    combined.setNull()
    base_crs = target_crs if target_crs is not None else (layers[0].crs() if layers else None)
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
    if not project.write(str(target)):
        raise LayoutError(
            f"Could not write QGIS project: {target}",
            code="PROJECT_SAVE_ERROR",
            details={"path": str(target)},
        )
    return str(target.resolve())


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



def _auto_preset_name(params):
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
    names = {1: "cn_journal_double_portrait", 2: "cn_journal_compare_2x1_portrait",
             3: "atlas_detail_2", 4: "atlas_compare_2x2"}
    extents = params.get("panel_extents")
    if (isinstance(extents, (list, tuple)) and 2 <= len(extents) <= 7 and
            count == len(extents) and count != 3 and extents[0] is None and all(extents[1:])):
        return "journal_detail_pair"
    if count not in names or (count == 3 and not (
            isinstance(extents, (list, tuple)) and len(extents) == 3 and all(extents[1:]))):
        raise LayoutError("auto supports one, two or four maps, or an overview with two explicit detail extents",
                          code="INVALID_PARAMETER")
    return names[count]


def _fit_auto_page(preset, params, bbox):
    """Match frame aspect and layout shape to the study area while keeping publication width."""
    if preset.map_count not in (1, 2, 4):
        return preset
    boxes = params.get("panel_extents") or [bbox]
    if not isinstance(boxes, (list, tuple)):
        return preset
    ratios = []
    for box in boxes:
        box = bbox if box is None else box
        if (isinstance(box, (list, tuple)) and len(box) == 4
                and all(isinstance(v, (int, float)) and math.isfinite(v) for v in box)
                and box[2] > box[0] and box[3] > box[1]):
            ratios.append((box[2] - box[0]) / (box[3] - box[1]))
    if not ratios:
        return preset
    preset = replace(preset, **{
        key: {**getattr(preset, key), "visible": bool(params.get(key)) and getattr(preset, key).get("visible")}
        for key in ("title", "subtitle", "footer")
    })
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
        preset = replace(preset, rows=2, columns=1, map_cells=cells, map_gap_mm=max(float(preset.map_gap_mm or 3.0), 8.5))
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
    return replace(preset, page={**preset.page, "height_mm": height,
                                 "orientation": "portrait" if height > preset.width_mm else "landscape"})


def _auto_style(spec, default_palette="crameri_batlow", relief_gamma=None):
    if not isinstance(spec, Mapping) or not isinstance(spec.get("style"), Mapping):
        return spec
    style = spec["style"]
    renderer = str(style.get("renderer") or style.get("type") or "").lower()
    defaults = dict.fromkeys(("categorized", "category", "paletted", "palette", "classified",
                              "discrete_classes"), "okabe_ito")
    defaults.update(dict.fromkeys(("graduated", "graduation", "singleband_pseudocolor",
                                  "pseudocolor"), default_palette))
    if renderer not in defaults or style.get("palette") not in (None, "auto"):
        return spec
    selected = {**style, "palette": defaults[renderer]}
    if (relief_gamma is not None and renderer in ("singleband_pseudocolor", "pseudocolor")
            and not style.get("discrete") and str(style.get("stretch")).lower() != "log"):
        selected.setdefault("gamma", relief_gamma)
    return {**spec, "style": selected}


def _series_legend(layers, assignments, legend_layers):
    """Only collapse matching thematic layers after checking their actual breaks."""
    from qgis.core import QgsPalettedRasterRenderer, QgsSingleBandPseudoColorRenderer

    def signature(layer):
        renderer = layer.renderer()
        from qgis.core import QgsGraduatedSymbolRenderer, QgsCategorizedSymbolRenderer
        if isinstance(renderer, QgsGraduatedSymbolRenderer):
            return "graduated", tuple((r.lowerValue(), r.upperValue(), r.label(),
                                       r.symbol().color().rgba(), r.renderState())
                                      for r in renderer.ranges())
        if isinstance(renderer, QgsCategorizedSymbolRenderer):
            return "categorized", tuple((repr(c.value()), c.label(), c.symbol().color().rgba(),
                                         c.renderState()) for c in renderer.categories())
        if isinstance(renderer, QgsPalettedRasterRenderer):
            entries = renderer.classes()
            kind = "paletted"
        elif isinstance(renderer, QgsSingleBandPseudoColorRenderer):
            shader = renderer.shader().rasterShaderFunction()
            entries = shader.colorRampItemList()
            kind = (shader.colorRampTypeAsQString(), shader.clip(),
                    renderer.classificationMin(), renderer.classificationMax())
        else:
            return None
        return kind, tuple((e.value, e.color.rgba(), e.label) for e in entries)

    keys = [signature(layer) for layer in layers]
    signatures = [tuple(keys[i] for i in panel if keys[i]) for panel in assignments]
    if len(set(signatures)) > 1:
        raise LayoutError("Series maps require matching raster ranges or vector classes, breaks, colors and labels",
                          code="INVALID_PARAMETER")
    # Only deduplicate corresponding slots across panels, never two different
    # variables in a single panel just because their color scales match.
    if not assignments:
        return legend_layers
    used = {i for panel in assignments for i in panel}
    slots = {}
    for panel in assignments:
        for slot, index in enumerate(i for i in panel if keys[i]):
            slots.setdefault(index, set()).add(slot)
    seen = set()
    result = []
    for i, layer in enumerate(layers):
        if i not in used:
            continue
        key = (next(iter(slots[i])), keys[i]) if len(slots.get(i, ())) == 1 else None
        if layer in legend_layers and (key is None or key not in seen):
            result.append(layer)
            seen.add(key)
    return result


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
        if (not crs.isValid() or crs.isGeographic() or crs.mapUnits() != QgsUnitTypes.DistanceMeters
                or (inputs and crs != inputs[0].layer.crs())):
            raise ValueError("scale_adaptive requires one shared projected CRS in metres")
        inputs.append(loaded)
        if opts.get("visible", True):
            visible.append(loaded.layer)
        config = opts.get("generalize")
        if isinstance(config, dict) and "tolerance_mm" in config:
            if loaded.layer_type != "vector" or len(config) != 1:
                raise ValueError("Use tolerance_mm alone on vector layers")
            vectors.append((i, loaded.layer, positive_mm(config["tolerance_mm"], "tolerance_mm")))
    all_layers = [item.layer for item in inputs]
    bbox = _bbox_from_layers(visible if (automatic or journal) and visible else all_layers)
    if automatic:
        preset = _fit_auto_page(preset, params, bbox)
    if preset.map.get("smart_layout"):
        preset = replace(preset, **{key: {**getattr(preset, key),
                                "visible": bool(params.get(key)) and getattr(preset, key).get("visible")}
                                for key in ("subtitle", "footer")})
    rect = map_cell_rects(preset)[0]
    extent = resolve_panel_extents(preset, [rect], bbox, params.get("panel_extents"))[0]
    factor = (extent[2] - extent[0]) / rect["width_mm"]
    target.parent.mkdir(parents=True, exist_ok=True)
    copies = vector_copies([(i, layer, mm * factor) for i, layer, mm in vectors], target) if vectors else {}
    return dict(inputs=inputs, vectors=copies, bbox=bbox, metres_per_mm=factor, width_mm=rect["width_mm"])


def _resolve_preset(params: Mapping[str, Any], library: PresetLibrary) -> tuple[LayoutPreset | None, Path | None]:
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

    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject

    extent = _combined_extent(layers)
    if extent is None or extent.isNull():
        return None
    if not layers:
        return [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()]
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
            params = dict(params, map_statistics={"lang": params["lang"], **params["map_statistics"]})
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
    from qgis.core import QgsProject

    library = load_presets()
    layers_spec = params.get("layers")
    if not layers_spec:
        raise LayoutError("create_map_layout requires 'layers'", code="MISSING_PARAMETER")
    if isinstance(layers_spec, (str, Mapping)):
        layers_spec = [layers_spec]
    if not isinstance(layers_spec, Sequence):
        raise LayoutError("'layers' must be a list", code="INVALID_PARAMETER")

    project_path = params.get("project_path") or params.get("output_path")
    if not project_path:
        raise LayoutError(
            "create_map_layout requires project_path", code="MISSING_PARAMETER"
        )
    target = Path(str(project_path)).expanduser()
    if target.suffix.lower() != ".qgz":
        target = target.with_suffix(".qgz")
    for raw in layers_spec:
        path, _ = _layer_path(raw)
        if _canonical(path) == _canonical(target):
            raise LayoutError(
                "project_path must not overwrite an input layer",
                code="OUTPUT_OVERLAPS_INPUT",
                details={"path": str(target)},
            )

    preset, template_path = _resolve_preset(params, library)
    if preset and preset.name == "journal_detail_pair" and params.get("panel_extents"):
        preset = detail_grid(preset, len(params["panel_extents"]) - 1)
    if params.get("locator") is not None:
        if (not preset or (preset.map_count != 1 and preset.name != "journal_detail_pair")
                or (params.get("map_statistics") or {}).get("ranked")):
            raise LayoutError("Locator requires a single map or journal_detail_pair", code="INVALID_PARAMETER")
        preset = replace(preset, map={**preset.map, "locator": params["locator"], "adaptive_furniture": True})
    if preset and params.get("_paper_style"):
        from .series_style import harmonize
        preset = harmonize(preset)
    design = params.get("_design") or {}
    if design and preset:
        grid = dict(preset.grid)
        if design.get("ticks"):
            grid.update(frame=design["ticks"], frame_width_mm=1.7,
                        frame_pen_mm=grid.get("frame_pen_mm") or .24)
        panel = dict(preset.panel_label_style)
        if design.get("captions"):
            panel.update(position=design["captions"])
        preset = replace(preset, grid=grid, panel_label_style=panel,
                         panel_label_pt=design.get("panel_pt", preset.panel_label_pt),
                         fonts={**preset.fonts, **{k: design[k] for k in ("title_pt", "legend_pt") if k in design}})
    if preset and params.get("_reference_layout"):
        reference = params["_reference_layout"]
        pen = reference.get("frame_mm", .2)
        preset = replace(preset, grid={**preset.grid, "frame_pen_mm": pen},
                         map={**preset.map, "reference_pen_mm": pen})
        if preset.map.get("shared_extent"):
            if reference.get("grid"):
                rows, columns = reference["grid"]
                if rows*columns != preset.map_count:
                    raise LayoutError("Reference grid and preset disagree", code="INVALID_PARAMETER")
                cells = tuple(dict(cell, row=i//columns, col=i%columns, row_span=1, col_span=1)
                              for i,cell in enumerate(preset.map_cells))
                height = min(245, max(92, 46 + rows*(preset.width_mm-16)/columns*.76))
                preset = replace(preset, rows=rows, columns=columns, map_cells=cells,
                                 page=dict(preset.page, height_mm=height,
                                           orientation="portrait" if height>preset.width_mm else "landscape"))
            preset = replace(preset, map_gap_mm=reference.get("gap_mm", preset.map_gap_mm),
                             legend={**preset.legend, "width_mm": reference.get("legend_mm", 25)})
    if preset and (params.get("_adaptive_furniture") or design.get("arrow_fraction")):
        preset = replace(preset, map={**preset.map, "adaptive_furniture": True},
                         north_arrow={**preset.north_arrow, "fraction": design.get("arrow_fraction", .088)},
                         legend={**preset.legend, "fit_space": True})
    if preset and design.get("north_arrow"):
        preset = replace(preset, north_arrow={**preset.north_arrow, "anchor": design["north_arrow"]})
    if preset and design.get("legend"):
        preset = replace(preset, legend={**preset.legend, "fit_space": True, "external_only": False,
                                         "inset_side": design["legend"]})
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
    if preset and (params.get("_print_width") or
                   isinstance(params.get("map_statistics"), dict) and "board" in params["map_statistics"]):
        from .board import reserve
        try:
            width = params.get("_print_width")
            stats = params.get("map_statistics")
            # Linked details share one legend and use a two-column overview.
            if (preset.name == "journal_detail_pair" and preset.columns == 4
                    and not stats and width and width >= 180):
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
    if automatic or journal:
        layers_spec = [_auto_style(spec, preset.map.get("default_palette", "crameri_batlow"),
                                   preset.map.get("relief_gamma"))
                       for spec in layers_spec]
    if journal and preset.map.get("requires_statistics") and params.get("map_statistics") is None:
        raise LayoutError("journal_statistics requires map_statistics with a layer and class values",
                          code="INVALID_PARAMETER")
    layout_name = str(params.get("layout_name") or (preset.name if preset else target.stem))

    scale_plan = None
    if params.get("scale_adaptive"):
        try:
            scale_plan = _print_plan(params, preset, layers_spec, target, automatic, journal)
        except (ValueError, RuntimeError, ImportError) as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
    loaded, layer_reports = load_project_layers(layers_spec, library=library, project_path=target,
                                               scale_plan=scale_plan)
    if not loaded:
        raise LayoutError("No layers could be loaded", code="LAYER_LOAD_ERROR")
    visible = [
        layer
        for layer, report in zip(loaded, layer_reports)
        if report.get("visible", True)
    ]
    if not visible:
        visible = loaded
    legend_layers = [
        layer
        for layer, report in zip(loaded, layer_reports)
        if report.get("visible", True) and report.get("legend", True)
    ]
    panel_labels = resolve_panel_labels(preset, params.get("panel_labels")) if preset else ()
    panel_layer_indices = (
        resolve_panel_layer_indices(
            layers_spec,
            panel_count=preset.map_count,
            panel_labels=panel_labels,
            panel_layers=params.get("panel_layers"),
        )
        if preset is not None
        else []
    )
    if journal and preset.map.get("shared_extent"):
        if panel_layer_indices and (len(panel_layer_indices) != preset.map_count or not all(panel_layer_indices)):
            raise LayoutError("Series needs one nonempty layer list per map", code="INVALID_PARAMETER")
        boxes = params.get("panel_extents")
        if boxes and any(box != boxes[0] for box in boxes):
            raise LayoutError("Series panels require a common extent", code="INVALID_PARAMETER")
        legend_layers = _series_legend(loaded, panel_layer_indices, legend_layers)
    elif automatic and preset and preset.map_count > 1 and panel_layer_indices:
        legend_layers, shared = _dedupe_shared_legend(loaded, panel_layer_indices, legend_layers)
        if shared:
            preset = replace(
                preset,
                legend={
                    **preset.legend,
                    "shared_external": True,
                    "filter_by_map": False,
                },
            )
    if panel_layer_indices:
        for index, indices in enumerate(panel_layer_indices):
            layer_reports_by_index = layer_reports
            for layer_index in indices:
                if 0 <= layer_index < len(layer_reports_by_index):
                    layer_reports_by_index[layer_index].setdefault("panels", []).append(index)

    build_project(loaded, target)
    project = QgsProject.instance()
    # Honour per-layer visibility in the layer tree (feeds the legend filter).
    tree = project.layerTreeRoot()
    for layer, report in zip(loaded, layer_reports):
        node = tree.findLayer(layer.id())
        if node is not None:
            node.setItemVisibilityChecked(bool(report.get("visible", True)))

    bbox_project = (scale_plan["bbox"] if scale_plan else
                    _bbox_from_layers(visible if automatic or journal else loaded, target_crs=loaded[0].crs()))
    if automatic:
        preset = _fit_auto_page(preset, params, bbox_project)
        preset = replace(preset, map={**preset.map, "automatic": True})
    bbox_wgs84 = _to_wgs84_bbox(loaded)
    notice = compliance_notice(bbox_wgs84)
    title = params.get("title")
    subtitle = params.get("subtitle")
    footer = params.get("footer")
    if footer is None and not (preset and preset.map.get("smart_layout")):
        footer = "QGISMap \u00b7 " + target.stem

    stats_config = params.get("map_statistics")
    if isinstance(stats_config, Mapping) and "ranked" in stats_config:
        from .ranked import build
        try:
            ranked_config = stats_config["ranked"]
            if isinstance(ranked_config, dict) and "lang" in stats_config:
                ranked_config = {"lang": stats_config["lang"], **ranked_config}
            layout, layout_report = build(project, loaded, ranked_config, layout_name,
                                          title, footer, design)
        except ValueError as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
    elif template_path is not None:
        if params.get("panel_extents") is not None or params.get("map_statistics") is not None:
            raise LayoutError("Panel extents and statistics require a preset layout", code="INVALID_PARAMETER")
        layout, layout_report = load_qpt_layout(
            project, str(template_path), layout_name=layout_name
        )
        _bind_layout_layers(
            layout,
            visible,
            bbox_project,
            preset=preset,
            title=title,
            subtitle=subtitle,
        )
    else:
        assert preset is not None
        stats = params.get("map_statistics")
        stats_index = stats.get("layer") if isinstance(stats, Mapping) else None
        stats_path = next((entry["path"] for entry in layer_reports
                           if entry["index"] == stats_index and entry.get("generalization")), None)
        layout, layout_report = build_layout(
            project,
            preset,
            loaded,
            layout_name=layout_name,
            title=title,
            subtitle=subtitle,
            footer=footer,
            bbox=bbox_project,
            legend_title=params.get("legend_title"),
            visible_layers=visible,
            legend_layers=legend_layers,
            panel_labels=panel_labels or None,
            panel_layer_indices=panel_layer_indices or None,
            panel_extents=params.get("panel_extents"),
            map_statistics=params.get("map_statistics"),
            statistics_source=stats_path,
            lang=params.get("lang"),
        )
    from .print_quality import typography
    layout_report["typography"] = typography(layout, title)
    if preset and params.get("_paper_style"):
        from .series_style import observe
        layout_report["paper_style"] = observe(layout, preset, layout_report)
    if preset and layout_report.get("panel_labels"):
        layout_report["panel_pt"] = preset.panel_label_pt
    project.layoutManager().addLayout(layout)
    if scale_plan:
        layout_report["print_scale"] = {"denominator": round(scale_plan["metres_per_mm"] * 1000),
                                        "metres_per_mm": scale_plan["metres_per_mm"],
                                        "frame_width_mm": scale_plan["width_mm"]}
    qpt_path = params.get("qpt_path")
    if not qpt_path:
        qpt_path = str(target.with_suffix(".qpt"))
    saved_qpt = save_qpt(layout, qpt_path)
    saved_project = save_project(project, target)
    turbo.set_loaded_project_sig(saved_project if template_path is None else None)
    report = {
        "project_path": saved_project,
        "output_paths": [entry["generalization"]["output_path"] for entry in layer_reports
                         if entry.get("generalization")],
        "qpt_path": saved_qpt,
        "layout_name": layout.name(),
        "preset": preset.name if preset else None,
        "automatic_layout": automatic,
        "template_path": str(template_path) if template_path else None,
        "layers": layer_reports,
        "visible_layers": [layer.name() for layer in visible],
        "layout": layout_report,
        "compliance_notice": notice,
        "relative_paths": True,
    }
    if notice:
        report["compliance_notice"]["map_review_required"] = True
    export_spec = params.get("export")
    if isinstance(export_spec, Mapping):
        exp_params = {**export_spec, "project_path": saved_project, "layout_name": layout.name()}
        report["export"] = export_map(exp_params)
    return report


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

from .layout_export import (
    _export_one as _export_one,
    _project_page_size as _project_page_size,
    _read_layout_metadata as _read_layout_metadata,
    export_map as export_map,
    _PresetProxy as _PresetProxy,
    inspect_png as inspect_png,
)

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
    payload["compliance_notice_policy"] = "bbox intersects China extent 73-135.5E / 3.5-53.8N"
    return payload
