from __future__ import annotations

from typing import Any, Mapping, Sequence

from gismap_mcp.utils.presets import LayoutPreset
from .adaptive_layout import LegendProfile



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


def _style_legend_text(
    layout, legend, preset: LayoutPreset, *, font_pt: float | None = None
) -> None:
    from . import layout as api

    from qgis.core import QgsTextFormat

    components = api._legend_components()
    family = api._legend_font_family()
    base = float(font_pt) if font_pt is not None else preset.font("legend_pt", 8.0)
    for component, size in (
        (components.Title, base + 1.0),
        (components.Group, base),
        (components.Subgroup, base),
        (components.SymbolLabel, base),
    ):
        try:
            text_format = QgsTextFormat.fromQFont(api.cjk_font(size, family=family))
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


def _apply_zh_colorbar_labels(
    layer, settings, *, force: bool = False, precision: int | None = None
) -> None:
    """Populate continuous colorbar endpoints with unified ``万``/``亿`` labels."""
    from .styling_breaks import format_chinese_numbers

    if settings is None or layer is None:
        return
    try:
        min_cur = str(settings.minimumLabel() or "").strip()
        max_cur = str(settings.maximumLabel() or "").strip()
    except Exception:
        return
    if not force and min_cur and max_cur:
        return
    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if renderer is None or not hasattr(renderer, "shader"):
        return
    try:
        shader = renderer.shader().rasterShaderFunction()
        items = list(shader.colorRampItemList()) if shader is not None else []
        if len(items) >= 2:
            lo, hi = float(items[0].value), float(items[-1].value)
        else:
            lo = float(renderer.classificationMin())
            hi = float(renderer.classificationMax())
    except Exception:
        return
    formatted, _ = format_chinese_numbers([lo, hi], precision=precision)
    if force or not min_cur:
        settings.setMinimumLabel(formatted[0])
    if force or not max_cur:
        settings.setMaximumLabel(formatted[1])
    try:
        shader = renderer.shader().rasterShaderFunction()
        if (
            shader is not None
            and hasattr(shader, "legendSettings")
            and hasattr(shader, "setLegendSettings")
        ):
            sh_settings = shader.legendSettings()
            if sh_settings is not None:
                if force or not str(sh_settings.minimumLabel() or "").strip():
                    sh_settings.setMinimumLabel(formatted[0])
                if force or not str(sh_settings.maximumLabel() or "").strip():
                    sh_settings.setMaximumLabel(formatted[1])
                shader.setLegendSettings(sh_settings)
    except Exception:
        pass


def _format_layer_legend_nodes_zh(
    model, node, layer, *, precision: int | None = None
) -> None:
    """Apply Chinese ``万``/``亿`` legend labels without altering breakpoints."""
    import math
    from .styling_breaks import break_labels, format_chinese_numbers

    if layer is None or not hasattr(model, "layerLegendNodes"):
        return
    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if renderer is None:
        return
    try:
        from qgis.core import QgsMapLayerLegendUtils
    except Exception:
        return

    if hasattr(renderer, "ranges"):
        try:
            ranges = list(renderer.ranges())
        except Exception:
            return
        if not ranges:
            return
        contiguous = all(
            math.isclose(
                float(a.upperValue()), float(b.lowerValue()), rel_tol=1e-9, abs_tol=1e-9
            )
            for a, b in zip(ranges, ranges[1:])
        )
        if contiguous:
            bounds = [float(ranges[0].lowerValue())] + [
                float(r.upperValue()) for r in ranges
            ]
            labels = break_labels(bounds, number_format="zh", precision=precision)
        else:
            flat = [
                v for r in ranges
                for v in (float(r.lowerValue()), float(r.upperValue()))
            ]
            fmt, _ = format_chinese_numbers(flat, precision=precision)
            labels = [f"{fmt[2 * i]} - {fmt[2 * i + 1]}" for i in range(len(ranges))]
        for idx, text in enumerate(labels):
            try:
                QgsMapLayerLegendUtils.setLegendNodeUserLabel(node, idx, text)
            except Exception:
                break
        try:
            model.refreshLayerLegend(node)
        except Exception:
            pass
    elif hasattr(renderer, "shader"):
        try:
            shader = renderer.shader().rasterShaderFunction()
            items = list(shader.colorRampItemList()) if shader is not None else []
            lnodes = list(model.layerLegendNodes(node))
        except Exception:
            return
        if not items or len(lnodes) != len(items):
            return
        if any(type(ln).__name__ == "QgsColorRampLegendNode" for ln in lnodes):
            return
        labels, _ = format_chinese_numbers(
            [float(it.value) for it in items], precision=precision
        )
        for idx, text in enumerate(labels):
            try:
                QgsMapLayerLegendUtils.setLegendNodeUserLabel(node, idx, text)
            except Exception:
                break
        try:
            model.refreshLayerLegend(node)
        except Exception:
            pass


def _polish_raster_legend_nodes(
    model,
    node,
    *,
    legend_pt: float = 7.5,
    colorbar_width_mm: float = 4.6,
    colorbar_height_mm: float = 15.0,
    number_format: str | None = None,
    precision: int | None = None,
) -> None:
    """Strip redundant 'Band 1 (Gray)' headers and refine continuous colorbars."""

    from . import layout as api
    from .styling_validation import normalize_number_format

    if not hasattr(model, "layerLegendNodes"):
        return
    try:
        legend_nodes = list(model.layerLegendNodes(node))
    except Exception:
        return
    if not legend_nodes:
        return

    layer = node.layer() if hasattr(node, "layer") else None
    layer_fmt = ""
    layer_prec = precision
    if layer is not None and hasattr(layer, "customProperty"):
        try:
            layer_fmt = str(layer.customProperty("gismap/number_format", "") or "")
            raw_prec = layer.customProperty("gismap/number_precision", "")
            if layer_prec is None and str(raw_prec).isdigit():
                layer_prec = int(raw_prec)
        except Exception:
            pass
    eff_fmt = normalize_number_format(
        number_format if number_format is not None else layer_fmt
    )
    explicit_layout_zh = number_format is not None and eff_fmt == "zh"

    keep_indices = [
        idx
        for idx, lnode in enumerate(legend_nodes)
        if not (
            len(legend_nodes) > 1
            and idx == 0
            and (
                type(lnode).__name__ == "QgsSimpleLegendNode"
                or str(lnode.data(0) or "").strip().lower().startswith("band ")
                or str(lnode.data(0) or "").strip().startswith("波段")
            )
        )
    ]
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
                horiz = (
                    hasattr(lnode, "settings")
                    and lnode.settings().orientation() == Qt.Horizontal
                )
                dims = (float(colorbar_width_mm), float(colorbar_height_mm))
                lnode.setUserPatchSize(QSizeF(*(dims[::-1] if horiz else dims)))
            settings = lnode.settings() if hasattr(lnode, "settings") else None
            if settings is not None and hasattr(lnode, "setSettings"):
                settings.setUseContinuousLegend(True)
                if eff_fmt == "zh":
                    _apply_zh_colorbar_labels(
                        layer, settings,
                        force=explicit_layout_zh, precision=layer_prec,
                    )
                try:
                    from qgis.core import QgsTextFormat

                    fmt = QgsTextFormat.fromQFont(
                        api.cjk_font(max(6.0, float(legend_pt) - 0.5))
                    )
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
    label_overrides: Mapping[str, str] | None = None,
    hide_layer_title: bool = False,
    number_format: str | None = None,
    precision: int | None = None,
) -> list[str]:
    """Remove hidden/excluded layers, duplicate groups, and raster 'Band 1' headers."""

    from . import layout as api
    from .styling_validation import normalize_number_format

    removed: list[str] = []
    model = legend.model()
    if model is None:
        return removed
    root = model.rootGroup()
    if root is None:
        return removed
    eff_fmt = normalize_number_format(number_format)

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
            display_name = (
                str(label_overrides[layer_id])
                if (label_overrides and layer_id in label_overrides)
                else api.layer_label(layer_name)
            )
            node.setCustomProperty("legend/title-label", display_name)
            if hide_layer_title:
                try:
                    from qgis.core import QgsLegendRenderer, QgsLegendStyle

                    QgsLegendRenderer.setNodeLegendStyle(node, QgsLegendStyle.Hidden)
                except Exception:
                    pass
            if is_raster:
                api._polish_raster_legend_nodes(
                    model,
                    node,
                    legend_pt=legend_pt,
                    number_format=number_format,
                    precision=precision,
                )
            if eff_fmt == "zh" and layer is not None:
                _format_layer_legend_nodes_zh(model, node, layer, precision=precision)

    prune(root)
    return removed


def _rule_based_labels(renderer) -> list[str]:
    """Collect visible rule labels from a ``QgsRuleBasedRenderer`` recursively."""

    labels: list[str] = []
    try:
        root = renderer.rootRule()
    except Exception:
        return labels
    if root is None:
        return labels

    def _walk(rule) -> None:
        try:
            children = list(rule.children())
        except Exception:
            children = []
        if not children:
            try:
                active = bool(rule.active()) if hasattr(rule, "active") else True
            except Exception:
                active = True
            if active:
                lbl = str(
                    (rule.label() if hasattr(rule, "label") else "")
                    or (rule.description() if hasattr(rule, "description") else "")
                    or ""
                ).strip()
                if lbl:
                    labels.append(lbl)
            return
        for child in children:
            _walk(child)

    for child in list(root.children() or []):
        _walk(child)
    return labels


def _legend_entry_metrics(
    shown_layers: Sequence[Any], legend_pt: float
) -> tuple[int, float]:
    """Estimate total legend class entries and widest label width (mm)."""
    from . import layout as api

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
            elif hasattr(renderer, "rootRule"):
                labels = _rule_based_labels(renderer)
            elif hasattr(renderer, "shader"):
                try:
                    shader = renderer.shader().rasterShaderFunction()
                    if shader is not None and hasattr(shader, "colorRampItemList"):
                        labels = [
                            str(item.label or "") for item in shader.colorRampItemList()
                        ]
                except Exception:
                    labels = []
        if labels:
            count += len(labels)
            for lbl in labels:
                max_width = max(max_width, api.estimate_text_width_mm(lbl, legend_pt))
        else:
            count += 1
            name = layer.name() if hasattr(layer, "name") else ""
            max_width = max(max_width, api.estimate_text_width_mm(name, legend_pt))
    return count, max_width


def _build_legend_profile(
    shown_layers: Sequence[Any],
    legend_pt: float,
    legend_title: str | None = None,
) -> LegendProfile:
    """Inspect loaded QGIS layers to build an accurate Phase 9.0 LegendProfile."""
    from . import layout as api
    from .bivariate_legend import (
        estimate_bivariate_legend_profile,
        extract_bivariate_spec,
    )

    biv_specs: list[dict[str, Any]] = []
    non_biv_layers: list[Any] = []
    for layer in shown_layers:
        spec = extract_bivariate_spec(layer)
        if spec is not None:
            biv_specs.append(spec)
        else:
            non_biv_layers.append(layer)

    if biv_specs:
        extra_count, extra_max_width = api._legend_entry_metrics(
            non_biv_layers, legend_pt
        )
        for layer in non_biv_layers:
            name = layer.name() if hasattr(layer, "name") else ""
            if name:
                extra_max_width = max(
                    extra_max_width, api.estimate_text_width_mm(name, legend_pt)
                )
        biv_est = estimate_bivariate_legend_profile(
            biv_specs,
            extra_entries=extra_count,
            extra_max_label_mm=extra_max_width,
            legend_pt=float(legend_pt),
            header_title=legend_title,
        )
        return api.LegendProfile(
            entry_count=biv_est["entry_count"],
            layer_count=len(shown_layers),
            max_label_mm=biv_est["max_label_mm"],
            has_continuous=False,
            has_title=bool(legend_title is None or str(legend_title).strip()),
            legend_pt=float(legend_pt),
            min_height_mm=float(biv_est["matrix_height_mm"]),
            non_wrapping=True,
        )

    entry_count, max_width = api._legend_entry_metrics(shown_layers, legend_pt)
    has_continuous = False
    for layer in shown_layers:
        name = layer.name() if hasattr(layer, "name") else ""
        if name:
            max_width = max(max_width, api.estimate_text_width_mm(name, legend_pt))
        renderer = layer.renderer() if hasattr(layer, "renderer") else None
        if renderer is not None and hasattr(renderer, "shader"):
            try:
                shader = renderer.shader().rasterShaderFunction()
                if (
                    shader is not None
                    and shader.colorRampTypeAsQString().upper() == "INTERPOLATED"
                ):
                    has_continuous = True
            except Exception:
                pass
    return api.LegendProfile(
        entry_count=entry_count,
        layer_count=len(shown_layers),
        max_label_mm=round(max(10.0, max_width), 2),
        has_continuous=has_continuous,
        has_title=bool(legend_title is None or str(legend_title).strip()),
        legend_pt=float(legend_pt),
    )


def _item_corner_in_rect(
    item_info: Mapping[str, Any], rect: Mapping[str, float]
) -> str | None:
    """Return which corner of ``rect`` an item occupies, or ``None`` if absent."""
    if not isinstance(item_info, Mapping) or not item_info.get("visible", True):
        return None
    box = (
        item_info.get("rect_mm")
        if isinstance(item_info.get("rect_mm"), Mapping)
        else item_info
    )
    if "x_mm" not in box or "y_mm" not in box:
        return None
    w = float(box.get("width_mm", box.get("size_mm", 0.0)) or 0.0)
    h = float(box.get("height_mm", box.get("size_mm", 0.0)) or 0.0)
    cx = float(box["x_mm"]) + w / 2.0 - float(rect["x_mm"])
    cy = float(box["y_mm"]) + h / 2.0 - float(rect["y_mm"])
    fw = float(rect["width_mm"])
    fh = float(rect["height_mm"])
    if not (0.0 <= cx <= fw and 0.0 <= cy <= fh):
        return None
    v_edge = "top" if cy < fh / 2.0 else "bottom"
    h_edge = "left" if cx < fw / 2.0 else "right"
    return f"{v_edge}-{h_edge}"


def _configure_columns(layout, legend, preset, config, shown_layers, rect):
    from . import layout as api

    legend_pt = preset.font("legend_pt", 8.0)
    explicit_cols = config.get("explicit_columns")
    symbol_width = float(config.get("symbol_width_mm", 4.6))
    column_space = float(config.get("column_space_mm", 2.0))
    if explicit_cols is not None:
        columns = max(1, min(int(explicit_cols), 4))
    elif config.get("columns_auto"):
        entry_count, max_label_mm = api._legend_entry_metrics(shown_layers, legend_pt)
        columns = api.auto_legend_columns(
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
    if (
        preset.map.get("shared_extent")
        and config.get("position") == "right"
        and len(shown_layers) == 1
    ):
        from qgis.core import QgsSingleBandPseudoColorRenderer
        renderer = shown_layers[0].renderer()
        if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
            shader = renderer.shader().rasterShaderFunction()
            if shader.colorRampTypeAsQString().upper() == "INTERPOLATED":
                symbol_height = max(
                    symbol_height, min(16, float(rect["height_mm"]) * 0.24)
                )
    legend.setSymbolHeight(symbol_height)
    # Replace QGIS's default 0-mm cosmetic raster swatch pen with a print-safe
    # 0.15 mm stroke across all layouts while preserving explicit configuration.
    draw_raster_stroke = bool(config.get("draw_raster_stroke", True))
    raster_stroke_width = float(config.get("raster_stroke_width_mm", 0.15))
    raster_stroke_color = api._qcolor(
        str(config.get("raster_stroke_color") or "#5f6c72")
    )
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
    api._style_legend_text(layout, legend, preset)
    if config.get("row_gap_mm") is not None:
        from qgis.core import QgsLegendStyle

        parts = api._legend_components()
        for part in (
            parts.Title,
            parts.Group,
            parts.Subgroup,
            parts.Symbol,
            parts.SymbolLabel,
        ):
            style = legend.style(part)
            style.setMargin(0)
            if part == parts.Title:
                style.setMargin(QgsLegendStyle.Bottom, 1.0)
            elif part == parts.SymbolLabel:
                style.setMargin(QgsLegendStyle.Left, .95)
            else:
                style.setMargin(QgsLegendStyle.Top, config["row_gap_mm"])
            legend.setStyle(part, style)
    return columns, split_layer


def _place_legend(layout, legend, rect, preset, config):
    from . import layout as api

    legend.attemptMove(api._point(rect["x_mm"], rect["y_mm"]))
    legend.attemptResize(api._size(rect["width_mm"], rect["height_mm"]))
    layout.addLayoutItem(legend)
    # Force a legend rebuild now that the linked map + filtered model exist,
    # then shrink/grow the frame to the real rendered content.  Without this the
    # legend keeps the preset's full-height box and overflows the page
    # (ISSUE-025).
    try:
        legend.updateLegend()
    except Exception:
        pass
    fitted = api._fit_legend_height(layout, legend, rect, preset)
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
        legend.attemptMove(api._point(rect["x_mm"], rect["y_mm"]))
    if config.get("vertical_align") == "center":
        rect = dict(rect, y_mm=rect["y_mm"] + max(0, (rect["height_mm"] - height) / 2))
        legend.attemptMove(api._point(rect["x_mm"], rect["y_mm"]))
    try:
        legend.attemptResize(api._size(width, height))
        legend.updateLegend()
    except Exception:
        pass
    return fitted, rect, width, height


def _resolve_legend_title(
    config: Mapping[str, Any], title: str | None, lang: str | None
) -> str:
    effective_lang = str(lang or config.get("lang") or "zh").lower()
    preset_title = str(config.get("title") or "").strip()
    if title is not None and str(title).strip():
        return str(title)
    if effective_lang == "en" and (
        not preset_title or preset_title == "\u56fe\u4f8b"
    ):
        return "Legend"
    return preset_title or ("Legend" if effective_lang == "en" else "\u56fe\u4f8b")


def _add_legend(
    layout,
    map_item,
    preset: LayoutPreset,
    rect: Mapping[str, float],
    *,
    visible_layers: Sequence[Any],
    legend_layers: Sequence[Any] | None = None,
    title: str | None = None,
    lang: str | None = None,
    label_overrides: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    from . import layout as api
    from .bivariate_legend import add_bivariate_legend_to_layout, extract_bivariate_spec
    from qgis.core import QgsLayoutItemLegend

    config = preset.legend if isinstance(preset.legend, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    shown_layers = (
        list(legend_layers) if legend_layers is not None else list(visible_layers)
    )
    if legend_layers is not None and not shown_layers:
        return {"visible": False, "reason": "all layers excluded from legend"}
    legend_title = _resolve_legend_title(config, title, lang)
    biv_entries = [
        (lyr, spec)
        for lyr in shown_layers
        if (spec := extract_bivariate_spec(lyr)) is not None
    ]
    if biv_entries:
        return add_bivariate_legend_to_layout(
            layout, map_item, preset, rect, config,
            visible_layers=visible_layers, shown_layers=shown_layers,
            biv_entries=biv_entries, legend_title=legend_title,
            label_overrides=label_overrides,
        )

    legend = QgsLayoutItemLegend(layout)
    legend.setLinkedMap(map_item)
    legend.setCustomProperty("gismap/role", "legend")
    try:
        legend.setBackgroundEnabled(bool(config.get("background", False)))
    except Exception:
        pass
    legend.setLegendFilterByMapEnabled(bool(config.get("filter_by_map", True)))
    legend.setAutoUpdateModel(False)
    legend.setTitle(legend_title)
    columns, split_layer = _configure_columns(
        layout, legend, preset, config, shown_layers, rect
    )
    shown_ids = {layer.id() for layer in shown_layers if hasattr(layer, "id")}
    excluded_ids = {
        layer.id()
        for layer in visible_layers
        if hasattr(layer, "id") and layer.id() not in shown_ids
    }
    hide_single_layer_title = False
    if split_layer and columns > 1 and len(shown_layers) == 1:
        sole_layer = shown_layers[0]
        sole_id = sole_layer.id() if hasattr(sole_layer, "id") else ""
        sole_label = (
            str(label_overrides[sole_id])
            if (label_overrides and sole_id in label_overrides)
            else api.layer_label(
                sole_layer.name() if hasattr(sole_layer, "name") else ""
            )
        )
        if sole_label and (title is None or not str(title).strip()):
            legend_title = sole_label
            legend.setTitle(legend_title)
            hide_single_layer_title = True
    removed = api.filter_legend_nodes(
        legend, excluded_layer_ids=excluded_ids or None,
        legend_pt=preset.font("legend_pt", 8.0), label_overrides=label_overrides,
        hide_layer_title=hide_single_layer_title,
        number_format=config.get("number_format"), precision=config.get("precision"),
    )
    fitted, rect, width, height = _place_legend(layout, legend, rect, preset, config)
    return {
        "visible": True, "title": legend_title,
        "layers": [layer.name() for layer in shown_layers],
        "removed_hidden": removed, "_item": legend,
        "x_mm": rect["x_mm"], "y_mm": rect["y_mm"],
        "width_mm": width, "height_mm": height,
        "content_height_mm": fitted.get("content_height_mm"),
        "content_width_mm": fitted.get("content_width_mm"),
        "clamped": fitted.get("clamped", False), "columns": columns,
        "split_layer": split_layer, "legend_pt": fitted.get("legend_pt"),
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


def _fit_legend_height(
    layout, legend, rect: Mapping[str, float], preset: LayoutPreset
) -> dict[str, Any]:
    """Resize a legend so every entry is visible with zero clipping.

    The legend is measured with ``QgsLegendRenderer`` (true mm size).  If the
    content is taller than the reserved strip, the symbol height, box spacing
    and font size are progressively reduced until it fits.  The final frame is
    always at least as tall as the content (ISSUE-044).
    """

    from . import layout as api

    height = float(rect["height_mm"])
    content = api._legend_content_size(legend)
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
            api._style_legend_text(layout, legend, preset, font_pt=legend_pt)
        try:
            legend.setSymbolHeight(symbol_height)
            legend.setSymbolWidth(symbol_width)
            legend.setBoxSpace(box_space)
            legend.setColumnSpace(column_space)
            legend.updateLegend()
        except Exception:
            break
        measured = api._legend_content_size(legend)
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
    legend.attemptResize(api._size(rect["width_mm"], target_height))
    return {
        "height_mm": round(target_height, 2),
        "content_height_mm": round(content_height, 2),
        "content_width_mm": round(content_width, 2),
        "clamped": bool(target_height < height - 0.01),
        "legend_pt": round(legend_pt, 2),
        "symbol_height_mm": round(symbol_height, 2),
        "symbol_width_mm": round(symbol_width, 2),
    }
