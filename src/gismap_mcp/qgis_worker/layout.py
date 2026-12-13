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

import json
import math
import os
import re
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from gismap_mcp.qgis_worker import cartography_review, turbo
from gismap_mcp.utils.presets import (
    LayoutPreset,
    PresetLibrary,
    load_presets,
)

MM_PER_INCH = 25.4
DEFAULT_DPI = 300
EXPORT_FORMATS = ("png", "tiff", "pdf", "svg")
IMAGE_FORMATS = ("png", "tiff")
MIN_IMAGE_UNIQUE_COLORS = 4
MIN_INK_FRACTION = 0.0005

COMPLIANCE_NOTICE = (
    "This map extent intersects China. For publication or public release, use an "
    "official standard basemap (e.g. the Ministry of Natural Resources standard "
    "map service), keep the South China Sea islands inset, Taiwan, Tibet and "
    "Aksai Chin complete, and follow national map review (\u5ba1\u56fe\u53f7) requirements. "
    "Do not construct or redistribute unofficial boundary lines."
)


class LayoutError(RuntimeError):
    """Structured worker-side layout/export failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "LAYOUT_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Pure geometry helpers
# ---------------------------------------------------------------------------
def mm_to_pixels(mm: float, dpi: float) -> int:
    return int(round(float(mm) / MM_PER_INCH * float(dpi)))


def pixels_to_mm(pixels: int, dpi: float) -> float:
    return float(pixels) * MM_PER_INCH / float(dpi)


def expected_pixel_size(width_mm: float, height_mm: float, dpi: float) -> tuple[int, int]:
    return mm_to_pixels(width_mm, dpi), mm_to_pixels(height_mm, dpi)


def page_rect(preset: LayoutPreset) -> tuple[float, float, float, float]:
    return 0.0, 0.0, preset.width_mm, preset.height_mm


def grid_dimensions(preset: LayoutPreset) -> tuple[int, int]:
    columns = max(
        [int(cell.get("col", 0)) + int(cell.get("col_span", 1)) for cell in preset.map_cells]
        or [preset.columns]
    )
    rows = max(
        [int(cell.get("row", 0)) + int(cell.get("row_span", 1)) for cell in preset.map_cells]
        or [preset.rows]
    )
    return max(1, columns), max(1, rows)


def _span(cell: Mapping[str, Any], key: str) -> int:
    return max(1, int(cell.get(key, 1)))


PANEL_LABEL_DEFAULTS = {
    "offset_mm": 1.8,
    "padding_mm": 0.45,
    "height_mm": 4.4,
    "char_width_mm": 1.4,
    "min_width_mm": 3.8,
    "background_color": "#FFFFFF",
    "background_alpha": 215,
    "frame_color": "#8A8A8A",
    "frame_alpha": 150,
    "color": "#111111",
}


def resolve_panel_labels(
    preset: LayoutPreset,
    override: Sequence[str] | str | None = None,
) -> tuple[str, ...]:
    """Return the panel labels for a preset, honouring a runtime override.

    The override may be a list (``["a", "b"]``) or a comma-separated string
    (``"a,b"``).  Labels are truncated to the number of map cells; blank labels
    are dropped.  Preset labels are used when no override is supplied.
    """

    values: Sequence[Any]
    if override is None:
        values = preset.panel_labels
    elif isinstance(override, str):
        values = [item for item in override.replace(";", ",").split(",")]
    elif isinstance(override, (list, tuple)):
        values = override
    else:
        raise LayoutError(
            "panel_labels must be a list or comma-separated string",
            code="INVALID_PANEL_LABELS",
        )
    labels = tuple(str(value).strip() for value in values if str(value).strip())
    return labels[: preset.map_count]


def _resolve_panel_token(
    token: Any,
    *,
    panel_count: int,
    panel_labels: Sequence[str],
) -> int:
    """Map a panel label or zero-based index to a panel index."""

    if isinstance(token, bool):
        raise LayoutError(
            "panel assignment must be an index or label, not a boolean",
            code="INVALID_PANEL_LAYER",
        )
    if isinstance(token, int):
        index = token
    else:
        text = str(token).strip()
        lowered = [str(label).strip().lower() for label in panel_labels]
        if text.lower() in lowered:
            index = lowered.index(text.lower())
        elif text.isdigit():
            index = int(text)
        else:
            raise LayoutError(
                f"Unknown panel assignment '{token}'",
                code="INVALID_PANEL_LAYER",
                details={"panels": list(panel_labels) or list(range(panel_count))},
            )
    if not 0 <= index < panel_count:
        raise LayoutError(
            f"Panel index {index} is outside the {panel_count} available panels",
            code="INVALID_PANEL_LAYER",
            details={"panel_count": panel_count},
        )
    return index


def _layer_spec_identity(spec: Any, index: int) -> set[str]:
    path, options = _layer_path(spec)
    stem = Path(path).stem
    name = str(options.get("name") or options.get("layer_name") or stem)
    return {str(index), stem.lower(), name.lower()}


def resolve_panel_layer_indices(
    layer_specs: Sequence[Any],
    *,
    panel_count: int,
    panel_labels: Sequence[str] = (),
    panel_layers: Sequence[Any] | None = None,
) -> list[list[int]]:
    """Resolve which loaded layers belong to each panel.

    Two configuration styles are supported:

    * per-layer ``panel`` / ``panel_index`` / ``map_index`` keys.  A list value
      assigns the layer to several panels.  Layers without an assignment are
      treated as shared and appear in every panel (for example a basemap).
    * an explicit ``panel_layers`` list of per-panel layer indices, names or
      path stems.  This is exact: unlisted layers are not drawn in any panel.

    Returns an empty list when no panel assignment is configured, meaning the
    caller should keep the historical behaviour of drawing every layer in every
    map item.  The function is pure so it can be unit-tested without PyQGIS.
    """

    panel_count = max(1, int(panel_count))
    layer_specs = list(layer_specs)

    if panel_layers is not None:
        if isinstance(panel_layers, (str, bytes)) or not isinstance(panel_layers, Sequence):
            raise LayoutError(
                "panel_layers must be a list of per-panel layer lists",
                code="INVALID_PANEL_LAYER",
            )
        if len(panel_layers) > panel_count:
            raise LayoutError(
                "panel_layers has more entries than the layout has panels",
                code="INVALID_PANEL_LAYER",
                details={"panel_layers": len(panel_layers), "panel_count": panel_count},
            )
        identities = [
            _layer_spec_identity(spec, index) for index, spec in enumerate(layer_specs)
        ]
        resolved: list[list[int]] = []
        for entry in panel_layers:
            if isinstance(entry, (str, int)) and not isinstance(entry, bool):
                tokens: Sequence[Any] = [entry]
            elif isinstance(entry, Sequence):
                tokens = list(entry)
            else:
                raise LayoutError(
                    "Each panel_layers entry must be a layer list",
                    code="INVALID_PANEL_LAYER",
                )
            indices: list[int] = []
            for token in tokens:
                match = None
                if isinstance(token, int) and not isinstance(token, bool):
                    if 0 <= token < len(layer_specs):
                        match = token
                else:
                    text = str(token).strip().lower()
                    for index, values in enumerate(identities):
                        if text in values:
                            match = index
                            break
                if match is None:
                    raise LayoutError(
                        f"Unknown layer in panel_layers: {token!r}",
                        code="INVALID_PANEL_LAYER",
                    )
                if match not in indices:
                    indices.append(match)
            resolved.append(indices)
        return resolved

    per_layer: list[list[int] | None] = [None] * len(layer_specs)
    assigned = False
    for index, spec in enumerate(layer_specs):
        if not isinstance(spec, Mapping):
            continue
        raw = spec.get("panel")
        if raw is None:
            raw = spec.get("panel_index")
        if raw is None:
            raw = spec.get("map_index")
        if raw is None:
            continue
        tokens = raw if isinstance(raw, (list, tuple, set)) else [raw]
        panels = sorted(
            {
                _resolve_panel_token(
                    token, panel_count=panel_count, panel_labels=panel_labels
                )
                for token in tokens
            }
        )
        per_layer[index] = panels
        assigned = True
    if not assigned:
        return []
    result: list[list[int]] = [[] for _ in range(panel_count)]
    for index, panels in enumerate(per_layer):
        for panel in panels if panels is not None else range(panel_count):
            result[panel].append(index)
    return result


def panel_label_rect(
    rect: Mapping[str, Any],
    text: str,
    *,
    font_pt: float = 8.0,
    style: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Compute a compact top-left badge rectangle inside a map cell.

    Kept pure so tests can verify that labels stay inside the frame and leave
    the top-right corner free for the north arrow.
    """

    config = dict(PANEL_LABEL_DEFAULTS)
    config.update(dict(style or {}))
    offset = max(0.0, float(config.get("offset_mm", 1.8)))
    padding = max(0.0, float(config.get("padding_mm", 0.45)))
    # ISSUE-044: a tight box that hugs the glyph.  The previous 5-6 mm box was
    # much taller than the text and looked off-centre even when aligned.
    width = max(
        float(config.get("min_width_mm", 3.8)),
        len(str(text)) * float(config.get("char_width_mm", 1.4)) * max(0.6, float(font_pt) / 9.0)
        + padding * 2.0,
    )
    height = float(config.get("height_mm", 4.4)) * max(0.75, float(font_pt) / 9.0)
    x = float(rect["x_mm"]) + offset
    y = float(rect["y_mm"]) + offset
    return {
        "x_mm": round(x, 3),
        "y_mm": round(y, 3),
        "width_mm": round(min(width, float(rect["width_mm"]) * 0.3), 3),
        "height_mm": round(min(height, float(rect["height_mm"]) * 0.18), 3),
    }


def map_cell_rects(preset: LayoutPreset) -> list[dict[str, Any]]:
    """Return each map item rectangle in millimetres.

    Layout: title (top), optional subtitle, map area, optional legend strip
    (bottom) or legend column (right), footer.  All sizes come from the preset.
    """

    margin = preset.margins_mm
    top = float(margin.get("top", 5.0))
    right = float(margin.get("right", 5.0))
    bottom = float(margin.get("bottom", 5.0))
    left = float(margin.get("left", 5.0))

    title = preset.title if isinstance(preset.title, Mapping) else {}
    title_height = float(title.get("height_mm", 12.0)) if title.get("visible", True) else 0.0
    subtitle = preset.subtitle if isinstance(preset.subtitle, Mapping) else {}
    subtitle_height = float(subtitle.get("height_mm", 8.0)) if subtitle.get("visible") else 0.0
    footer = preset.footer if isinstance(preset.footer, Mapping) else {}
    footer_height = float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0

    legend = preset.legend if isinstance(preset.legend, Mapping) else {}
    legend_visible = bool(legend.get("visible", True))
    legend_position = str(legend.get("position") or "right").lower()
    legend_width = float(legend.get("width_mm", 50.0) or 0.0)
    legend_height = float(legend.get("min_height_mm", 18.0) or 0.0)

    gap = float(preset.map_gap_mm or 0.0)
    columns, rows = grid_dimensions(preset)

    content_top = top + title_height + subtitle_height
    content_bottom = preset.height_mm - bottom - footer_height
    content_left = left
    content_right = preset.width_mm - right
    if legend_visible and legend_position == "right" and legend_width > 0:
        content_right -= legend_width + gap
    if legend_visible and legend_position == "bottom" and legend_height > 0:
        # Never reserve more than half the available vertical space; a legend
        # that needs more must wrap into columns (see legend "columns").
        available = max(0.0, content_bottom - content_top)
        reserve = min(legend_height, available * 0.5)
        content_bottom -= reserve + gap

    # Outside-frame grid annotations need room between the map frame and the
    # page edge; without this inset they get clipped at the page boundary
    # (ISSUE-022).  The allowance is configurable per preset.  Reserve it on
    # all four sides even when a side has no annotations (comparison maps only
    # label top/bottom) so every map frame keeps an identical footprint.
    grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
    if grid_config.get("visible", True) and grid_config.get("annotations", True):
        allowance = float(grid_config.get("annotation_margin_mm", 4.0) or 0.0)
        content_left += allowance
        content_right -= allowance
        content_top += allowance
        content_bottom -= allowance

    content_width = max(1.0, content_right - content_left)
    content_height = max(1.0, content_bottom - content_top)
    cell_width = (content_width - gap * (columns - 1)) / columns
    cell_height = (content_height - gap * (rows - 1)) / rows

    rects: list[dict[str, Any]] = []
    for index, cell in enumerate(preset.map_cells):
        row = int(cell.get("row", 0))
        col = int(cell.get("col", 0))
        row_span = _span(cell, "row_span")
        col_span = _span(cell, "col_span")
        x = content_left + col * (cell_width + gap)
        y = content_top + row * (cell_height + gap)
        width = cell_width * col_span + gap * (col_span - 1)
        height = cell_height * row_span + gap * (row_span - 1)
        rects.append(
            {
                "name": str(cell.get("name") or f"map_{index + 1}"),
                "index": index,
                "x_mm": round(x, 3),
                "y_mm": round(y, 3),
                "width_mm": round(width, 3),
                "height_mm": round(height, 3),
            }
        )
    return rects


def legend_rect(preset: LayoutPreset) -> dict[str, float]:
    legend = preset.legend if isinstance(preset.legend, Mapping) else {}
    if not legend.get("visible", True):
        return {"x_mm": 0.0, "y_mm": 0.0, "width_mm": 0.0, "height_mm": 0.0}
    margin = preset.margins_mm
    gap = float(preset.map_gap_mm or 0.0)
    top = float(margin.get("top", 5.0))
    right = float(margin.get("right", 5.0))
    bottom = float(margin.get("bottom", 5.0))
    left = float(margin.get("left", 5.0))
    width = float(legend.get("width_mm", 50.0) or 0.0)
    height = float(legend.get("min_height_mm", 18.0) or 0.0)
    position = str(legend.get("position") or "right").lower()
    footer = preset.footer if isinstance(preset.footer, Mapping) else {}
    footer_height = float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0
    rects = map_cell_rects(preset)
    if position in ("left", "right"):
        # The title spans the full page, including the side legend column.
        top = min((rect["y_mm"] for rect in rects), default=top)
        if preset.grid.get("visible") and preset.grid.get("annotations"):
            gap += float(preset.grid.get("annotation_margin_mm", 0))
    if position == "right":
        map_right = max((rect["x_mm"] + rect["width_mm"] for rect in rects), default=left)
        x = min(preset.width_mm - right - width, map_right + gap)
        y = top
        height = preset.height_mm - top - bottom - footer_height
        width = max(width, preset.width_mm - right - x)
    elif position == "left":
        map_left = min((rect["x_mm"] for rect in rects), default=left)
        width = max(width, 1.0)
        x = max(left, map_left - gap - width)
        y = top
        height = preset.height_mm - top - bottom - footer_height
    else:  # bottom
        map_bottom = max((rect["y_mm"] + rect["height_mm"] for rect in rects), default=top)
        grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
        grid_allowance = (
            float(grid_config.get("annotation_margin_mm", 4.0) or 0.0)
            if grid_config.get("visible", True) and grid_config.get("annotations", True)
            else 0.0
        )
        x = left
        # Clear bottom outside-frame graticule labels before placing the legend strip.
        y = map_bottom + grid_allowance + (min(gap, 1.5) if grid_allowance > 0 else gap)
        width = preset.width_mm - left - right
        # ISSUE-025: clamp to the space between the maps and the page/footer so
        # a tall legend cannot overflow the page.  QgsLayoutItemLegend grows to
        # its content during export, so the box itself must already fit.
        limit = preset.height_mm - bottom - footer_height - y
        height = min(max(height, 4.0), max(4.0, limit))
    return {
        "x_mm": round(x, 3),
        "y_mm": round(y, 3),
        "width_mm": round(max(width, 1.0), 3),
        "height_mm": round(max(height, 1.0), 3),
    }


def title_rect(preset: LayoutPreset) -> dict[str, float]:
    margin = preset.margins_mm
    title = preset.title if isinstance(preset.title, Mapping) else {}
    height = float(title.get("height_mm", 12.0)) if title.get("visible", True) else 0.0
    return {
        "x_mm": float(margin.get("left", 5.0)),
        "y_mm": float(margin.get("top", 5.0)),
        "width_mm": preset.width_mm
        - float(margin.get("left", 5.0))
        - float(margin.get("right", 5.0)),
        "height_mm": height,
    }


def footer_rect(preset: LayoutPreset) -> dict[str, float]:
    margin = preset.margins_mm
    # ISSUE-042: this line referenced the *local* footer before assignment, so
    # enabling a preset footer raised UnboundLocalError.  Inspect preset.footer.
    footer = preset.footer if isinstance(preset.footer, Mapping) else {}
    height = float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0
    return {
        "x_mm": float(margin.get("left", 5.0)),
        "y_mm": preset.height_mm - float(margin.get("bottom", 5.0)) - height,
        "width_mm": preset.width_mm
        - float(margin.get("left", 5.0))
        - float(margin.get("right", 5.0)),
        "height_mm": height,
    }


def rect_within_page(rect: Mapping[str, Any], preset: LayoutPreset, tolerance_mm: float = 0.6) -> bool:
    x = float(rect.get("x_mm", 0.0))
    y = float(rect.get("y_mm", 0.0))
    width = float(rect.get("width_mm", 0.0))
    height = float(rect.get("height_mm", 0.0))
    if width <= 0 or height <= 0:
        return False
    return (
        x >= -tolerance_mm
        and y >= -tolerance_mm
        and x + width <= preset.width_mm + tolerance_mm
        and y + height <= preset.height_mm + tolerance_mm
    )

# ---------------------------------------------------------------------------
# Compliance / diagnostics helpers (pure)
# ---------------------------------------------------------------------------
CHINA_BBOX = (73.0, 3.5, 135.5, 53.8)


def bbox_intersects_china(bbox: Sequence[float] | None) -> bool:
    if not bbox or len(bbox) < 4:
        return False
    try:
        min_x, min_y, max_x, max_y = (float(v) for v in bbox[:4])
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) for v in (min_x, min_y, max_x, max_y)):
        return False
    if min_x > max_x:
        min_x, max_x = max_x, min_x
    if min_y > max_y:
        min_y, max_y = max_y, min_y
    west, south, east, north = CHINA_BBOX
    return not (max_x < west or min_x > east or max_y < south or min_y > north)


def compliance_notice(bbox: Sequence[float] | None) -> dict[str, Any] | None:
    if not bbox_intersects_china(bbox):
        return None
    return {
        "severity": "info",
        "code": "CHINA_MAP_COMPLIANCE",
        "message": COMPLIANCE_NOTICE,
        "bbox": [float(v) for v in bbox[:4]] if bbox else None,
        "requirements": [
            "Use an official standard basemap / boundary dataset",
            "Keep the South China Sea islands inset and full national territory",
            "Record the map review number (\u5ba1\u56fe\u53f7) before publication",
            "Do not hand-draw or invent boundary lines",
        ],
    }


def normalize_formats(formats: Sequence[str] | str | None) -> list[str]:
    if formats is None:
        formats = ["png", "pdf"]
    if isinstance(formats, str):
        raw = re.split(r"[,;\s]+", formats.strip())
    else:
        raw = [str(item) for item in formats]
    result: list[str] = []
    for item in raw:
        value = item.strip().lower().lstrip(".")
        if not value:
            continue
        if value == "tif":
            value = "tiff"
        if value not in EXPORT_FORMATS:
            raise LayoutError(
                f"Unsupported export format: {item}",
                code="UNSUPPORTED_EXPORT_FORMAT",
                details={"supported": list(EXPORT_FORMATS)},
            )
        if value not in result:
            result.append(value)
    if not result:
        raise LayoutError("At least one export format is required", code="INVALID_PARAMETER")
    return result


def format_suffix(fmt: str) -> str:
    return ".tif" if fmt == "tiff" else f".{fmt}"


def safe_filename(text: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\s]+", "_", str(text)).strip("._")
    return cleaned or "map"


def layer_label(name: str) -> str:
    """Clean technical layer names for legends (``roads_2023`` -> ``Roads 2023``)."""

    text = str(name or "").strip()
    if not text:
        return ""
    text = re.sub(r"\.(shp|gpkg|geojson|tif|tiff|json)$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[_\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Only ordinaryise purely-ASCII names; CJK names must keep their case and
    # acronyms such as POI must not become "Poi".
    if all(ord(ch) < 128 for ch in text) and (text.islower() or text.isupper()):
        text = text.title()
    return text

# ---------------------------------------------------------------------------
# PyQGIS helpers
# ---------------------------------------------------------------------------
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

    relative = name or "arrows/NorthArrow_02.svg"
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


def _layer_path(layer_spec: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(layer_spec, Mapping):
        path = layer_spec.get("path") or layer_spec.get("input_path")
        if not path:
            raise LayoutError("Layer entry is missing 'path'", code="INVALID_LAYER_SPEC")
        return str(path), dict(layer_spec)
    return str(layer_spec), {}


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
    from gismap_mcp.qgis_worker.styling import ensure_cjk_fonts

    return ensure_cjk_fonts().get("family") or ""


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
            from qgis.PyQt.QtCore import QSizeF

            if hasattr(lnode, "setUserPatchSize"):
                lnode.setUserPatchSize(QSizeF(float(colorbar_width_mm), float(colorbar_height_mm)))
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
                    "outline_width": "0.12",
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


def nice_interval(span: float, target_divisions: int = 5) -> float:
    """Choose a 1/2/2.5/5 x 10^k grid interval for a map span."""

    span = abs(float(span))
    divisions = max(1, int(target_divisions))
    if span <= 0:
        return 1.0
    raw = span / divisions
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiplier in (1.0, 2.0, 2.5, 5.0, 10.0):
        candidate = multiplier * magnitude
        if candidate >= raw:
            return float(candidate)
    return float(10 * magnitude)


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

def _add_grid(
    map_item,
    preset: LayoutPreset,
    extent: Sequence[float],
    *,
    annotation_sides: Sequence[str] | None = None,
) -> dict[str, Any]:
    from qgis.core import QgsCoordinateReferenceSystem, QgsLayoutItemMapGrid, QgsTextFormat

    grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
    try:
        grid = map_item.grid()
        if grid is None:
            return {"enabled": False, "reason": "no grid stack"}
        grid.setEnabled(bool(grid_config.get("visible", True)))
        if not grid_config.get("visible", True):
            return {"enabled": False}
        grid.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        grid_extent = extent
        try:
            map_crs = map_item.crs()
            if map_crs.isValid() and map_crs.authid() != "EPSG:4326":
                from qgis.core import QgsCoordinateTransform, QgsProject, QgsRectangle

                transform = QgsCoordinateTransform(
                    map_crs,
                    QgsCoordinateReferenceSystem("EPSG:4326"),
                    QgsProject.instance(),
                )
                transformed = transform.transformBoundingBox(
                    QgsRectangle(
                        float(extent[0]),
                        float(extent[1]),
                        float(extent[2]),
                        float(extent[3]),
                    )
                )
                if not transformed.isNull():
                    grid_extent = [
                        float(transformed.xMinimum()),
                        float(transformed.yMinimum()),
                        float(transformed.xMaximum()),
                        float(transformed.yMaximum()),
                    ]
        except Exception:
            grid_extent = extent
        span_x = abs(float(grid_extent[2]) - float(grid_extent[0]))
        span_y = abs(float(grid_extent[3]) - float(grid_extent[1]))
        interval = grid_config.get("interval_deg")
        if interval in (None, "auto"):
            interval = max(nice_interval(span_x, 6), nice_interval(span_y, 5))
        interval = float(interval)
        grid.setIntervalX(interval)
        grid.setIntervalY(interval)
        try:
            grid.setCrossLength(float(grid_config.get("cross_length_mm", 1.6)))
        except Exception:
            pass
        style_name = str(grid_config.get("style") or "cross").lower()
        grid.setStyle(
            QgsLayoutItemMapGrid.Cross
            if style_name == "cross"
            else QgsLayoutItemMapGrid.Solid
        )
        frame_name = str(grid_config.get("frame") or "zebra").lower()
        frame = {
            "zebra": QgsLayoutItemMapGrid.Zebra,
            "line": QgsLayoutItemMapGrid.LineBorder,
            "none": QgsLayoutItemMapGrid.NoFrame,
        }.get(frame_name, QgsLayoutItemMapGrid.Zebra)
        if frame_name == "interior_ticks":
            from qgis.core import QgsLayoutMeasurement

            grid.setStyle(QgsLayoutItemMapGrid.FrameAnnotationsOnly)
            frame = QgsLayoutItemMapGrid.InteriorTicks
            map_item.setFrameEnabled(True)
            map_item.setFrameStrokeWidth(QgsLayoutMeasurement(float(grid_config["frame_pen_mm"])))
        grid.setFrameStyle(frame)
        try:
            grid.setFrameWidth(float(grid_config.get("frame_width_mm", 0.5)))
            grid.setFramePenSize(float(grid_config.get("frame_pen_mm", 0.15)))
        except Exception:
            pass
        grid.setAnnotationEnabled(bool(grid_config.get("annotations", True)))
        fmt_name = str(grid_config.get("annotation_format") or "degree_minute").lower()
        formats = {
            "degree_minute": QgsLayoutItemMapGrid.DegreeMinuteNoSuffix,
            "degree_minute_second": QgsLayoutItemMapGrid.DegreeMinuteSecondNoSuffix,
            "decimal": QgsLayoutItemMapGrid.Decimal,
        }
        grid.setAnnotationFormat(formats.get(fmt_name, QgsLayoutItemMapGrid.DegreeMinuteNoSuffix))
        custom_expression = str(grid_config.get("annotation_expression") or "").strip()
        if custom_expression:
            if abs(interval - round(interval)) > 1e-6:
                decimals = 1 if abs(interval * 10 - round(interval * 10)) < 1e-6 else 2
                custom_expression = custom_expression.replace(
                    "format_number(@grid_number, 0)",
                    f"format_number(@grid_number, {decimals})",
                ).replace(
                    "format_number(abs(@grid_number), 0)",
                    f"format_number(abs(@grid_number), {decimals})",
                )
            try:
                grid.setAnnotationFormat(QgsLayoutItemMapGrid.CustomFormat)
                grid.setAnnotationExpression(custom_expression)
            except Exception:
                pass
        # Whole-degree graticules read better as 115\u00b0 than 115\u00b00.000\u2032.
        try:
            grid.setAnnotationPrecision(0 if span_x >= 1 or span_y >= 1 else 2)
        except Exception:
            pass
        # ISSUE-028: annotations only render when a text format is set.  Without
        # setAnnotationTextFormat() the grid frame and crosses appear but every
        # coordinate label silently disappears.
        annotation_format = QgsTextFormat.fromQFont(cjk_font(preset.font("grid_pt", 6.0)))
        annotation_format.setSize(preset.font("grid_pt", 6.0))
        try:
            grid.setAnnotationTextFormat(annotation_format)
        except Exception:
            grid.setAnnotationFont(cjk_font(preset.font("grid_pt", 6.0)))
        # ISSUE-026: adjacent comparison maps would print duplicate longitude
        # labels in the 4 mm gutter ("50\u00b060").  Presets therefore choose which
        # sides carry annotations; hidden sides are switched off explicitly.
        sides = {
            QgsLayoutItemMapGrid.Top: "top",
            QgsLayoutItemMapGrid.Bottom: "bottom",
            QgsLayoutItemMapGrid.Left: "left",
            QgsLayoutItemMapGrid.Right: "right",
        }
        enabled = [str(value).lower() for value in (annotation_sides or [])]
        for side, name in sides.items():
            if enabled and name not in enabled:
                grid.setAnnotationDisplay(QgsLayoutItemMapGrid.HideAll, side)
                continue
            grid.setAnnotationPosition(QgsLayoutItemMapGrid.OutsideMapFrame, side)
            # ISSUE-029: AllProperties is a data-defined property flag, not a
            # DisplayMode.  It silently maps to LatitudeOnly, which hides every
            # longitude label on the top/bottom edges.  ShowAll is required.
            grid.setAnnotationDisplay(QgsLayoutItemMapGrid.ShowAll, side)
            grid.setAnnotationDirection(
                QgsLayoutItemMapGrid.Vertical
                if name in ("left", "right")
                else QgsLayoutItemMapGrid.Horizontal,
                side,
            )
        grid.setAnnotationPrecision(
            1 if abs(interval - round(interval)) > 1e-6 else 0
        )
        return {
            "enabled": True,
            "interval_deg": interval,
            "style": style_name,
            "frame": frame_name,
            "annotation_format": fmt_name,
        }
    except Exception as exc:  # diagnose rather than fail the whole layout
        return {"enabled": False, "error": f"{type(exc).__name__}: {exc}"}


def _align_comparison_ticks(items, reports, *, vertical=False):
    """Project at the central meridian/parallel only for facing edges."""
    if len(items) < 2:
        return
    a = reports[0]
    if any(r["grid"].get("frame") != "interior_ticks" or a["extent"] != r["extent"]
           or items[0].crs() != item.crs()
           or any(a["rect_mm"][key] != r["rect_mm"][key]
                  for key in ("x_mm" if vertical else "y_mm", "height_mm", "width_mm"))
           or a["grid"].get("interval_deg") != r["grid"]["interval_deg"]
           for item, r in zip(items, reports)):
        return
    from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject,
                           QgsLayoutItemMapGrid as Grid, QgsCsException)

    crs = items[0].crs()
    if crs.isGeographic() or not crs.isValid():
        return
    geo = QgsCoordinateReferenceSystem("EPSG:4326")
    extent = items[0].extent()
    step = a["grid"]["interval_deg"]
    if step <= 0:
        return
    try:
        to_geo = QgsCoordinateTransform(crs, geo, QgsProject.instance())
        to_map = QgsCoordinateTransform(geo, crs, QgsProject.instance())
        center = to_geo.transform(extent.center())
        reference = center.y() if vertical else center.x()
        bounds = to_geo.transformBoundingBox(extent)
        def limits(box):
            return (box.xMinimum(), box.xMaximum()) if vertical else (box.yMinimum(), box.yMaximum())
        low, high = limits(bounds)
        start, end = math.ceil(low / step), math.floor(high / step)
        low, high = limits(extent)
        if end - start > 100:
            return
        ticks = []
        for n in range(start, end + 1):
            pos = (to_map.transform(n * step, reference).x() if vertical
                   else to_map.transform(reference, n * step).y())
            if low < pos < high:
                ticks.append((n * step, pos))
    except QgsCsException:
        return
    if not ticks:
        return
    # A separate native grid per parallel preserves non-uniform projected spacing
    # and keeps ticks attached to the map when a layout is moved in QGIS.
    for index, (item, report) in enumerate(zip(items, reports)):
        original = item.grid()
        sides = Grid.FrameSideFlags()
        after, before = (Grid.FrameBottom, Grid.FrameTop) if vertical else (Grid.FrameRight, Grid.FrameLeft)
        for side, inner in ((after, index < len(items) - 1), (before, index > 0)):
            if inner:
                original.setFrameSideFlag(side, False)
                sides |= side
        for degree, pos in ticks:
            grid = Grid(f"Shared {degree:g}° @ {reference:.5f}°", item)
            grid.setCrs(crs)
            grid.setEnabled(True)
            grid.setStyle(Grid.FrameAnnotationsOnly)
            grid.setFrameStyle(Grid.InteriorTicks)
            grid.setFrameSideFlags(sides)
            grid.setFrameWidth(original.frameWidth())
            grid.setFramePenSize(original.framePenSize())
            grid.setAnnotationEnabled(False)
            period = 2 * (high - low)
            grid.setIntervalX(period if vertical else 0)
            grid.setIntervalY(0 if vertical else period)
            if vertical:
                grid.setOffsetX(pos % period)
            else:
                grid.setOffsetY(pos % period)
            item.grids().addGrid(grid)
        degrees = [deg for deg, _ in ticks]
        if vertical:
            report["grid"].update(reference_latitude=reference, shared_longitudes=degrees)
        else:
            report["grid"].update(reference_longitude=reference, shared_latitudes=degrees)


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


def Qt_AlignHCenter() -> int:
    from qgis.PyQt.QtCore import Qt

    return int(Qt.AlignHCenter)


def _add_scale_bar(layout, map_item, preset: LayoutPreset, rect: Mapping[str, float]) -> dict[str, Any]:
    from qgis.core import QgsLayoutItemScaleBar, QgsUnitTypes

    config = preset.scale_bar if isinstance(preset.scale_bar, Mapping) else {}
    if not config.get("visible", True):
        return {"visible": False}
    bar = QgsLayoutItemScaleBar(layout)
    bar.setLinkedMap(map_item)
    try:
        units = bar.guessUnits()
    except Exception:
        units = QgsUnitTypes.DistanceKilometers
    bar.setUnits(units)
    segments = max(1, min(int(config.get("segments", 2)), 5))
    bar.setNumberOfSegments(segments)
    bar.applyDefaultSize(units)
    bar.setStyle(str(config.get("style") or "Single Box"))
    bar.setFont(cjk_font(preset.font("scale_bar_pt", 7.0)))
    # ISSUE-044: compact, publication-grade scale bar.  The default bar is
    # ~3 mm tall with 3 mm label gap and 1 mm box padding; at 300 DPI its white
    # backing covered a quarter of a small comparison panel.  A shorter bar,
    # tight label gap and tight box padding keep the backing minimal.
    scale_height = float(config.get("height_mm", 2.0))
    label_gap = float(config.get("label_bar_space_mm", 1.0))
    box_space = float(config.get("box_content_space_mm", 0.4))
    for setter, value in (
        ("setHeight", scale_height),
        ("setLabelBarSpace", label_gap),
        ("setBoxContentSpace", box_space),
    ):
        method = getattr(bar, setter, None)
        if method is None:
            continue
        try:
            method(float(value))
        except Exception:
            pass
    # A translucent white backing keeps the bar and its labels legible over
    # graticule crosses and dark rasters (ISSUE-023/038).  Alpha 210 is enough
    # for contrast without hiding map data.
    bar.setBackgroundEnabled(bool(config.get("background", True)))
    background = _qcolor(str(config.get("background_color") or "#ffffff"))
    try:
        background.setAlpha(int(config.get("background_alpha", 210)))
    except Exception:
        pass
    bar.setBackgroundColor(background)
    # ISSUE-023: the default "Single Box" style paints its bar with opaque black
    # fill boxes; set explicit white/dark colours for publication output.
    fill_color = _qcolor(str(config.get("fill_color") or "#ffffff"))
    line_color = _qcolor(str(config.get("line_color") or "#222222"))
    for setter, value in (
        ("setFillColor", fill_color),
        ("setFillColor2", _qcolor(config["alternate_fill_color"]) if config.get("alternate_fill_color") else fill_color),
        ("setLineColor", line_color),
        ("setLineWidth", 0.2),
        ("setTextColor", line_color),
    ):
        method = getattr(bar, setter, None)
        if method is None:
            continue
        try:
            method(value)
        except Exception:
            pass
    try:
        bar.setAlignment(Qt_AlignHCenter())
    except Exception:
        pass
    # ISSUE-027: attemptResize() is ignored by QgsLayoutItemScaleBar because its
    # width is derived from segment count x segment size.  Resizing anyway
    # produced overlapping "0 250 500 km" labels.  Choose a nice round segment
    # size from the map scale instead and let the item auto-size.
    scale = 0.0
    try:
        scale = float(map_item.scale())
    except Exception:
        scale = 0.0
    target_width_mm = max(24.0, min(40.0, rect["width_mm"] * 0.34))
    units_are_km = units == QgsUnitTypes.DistanceKilometers
    # ISSUE-030: applyDefaultSize() resets unitsPerSegment and the segment
    # count, so it must run *before* any explicit sizing, otherwise the labels
    # collapse to "0 100200 km".
    bar.applyDefaultSize(units)
    if scale > 0:
        metres = target_width_mm * scale / 1000.0
        if units_are_km:
            value = nice_interval(metres / 1000.0, max(1, segments))
        else:
            value = nice_interval(metres, max(1, segments))
        try:
            if config.get("max_fraction"):
                limit = rect["width_mm"] * float(config["max_fraction"]) * scale / 1000
                if units_are_km:
                    limit /= 1000
                while value * segments > limit > 0:
                    value /= 2
            bar.setUnitsPerSegment(float(value))
        except Exception:
            pass
    try:
        bar.setNumberOfSegments(segments)
        bar.setNumberOfSegmentsLeft(0)
    except Exception:
        pass
    try:
        bar.setMinimumBarWidth(8.0)
        bar.setMaximumBarWidth(60.0)
    except Exception:
        pass
    # Re-apply the compact geometry after applyDefaultSize(), which otherwise
    # restores the tall default bar/label spacing.
    for setter, value in (
        ("setHeight", scale_height),
        ("setLabelBarSpace", label_gap),
        ("setBoxContentSpace", box_space),
    ):
        method = getattr(bar, setter, None)
        if method is not None:
            try:
                method(float(value))
            except Exception:
                pass
    # ISSUE-044: QgsLayoutItemScaleBar keeps a fixed default box (e.g.
    # 35 x 13.8 mm) and paints its translucent background over the whole box,
    # even though the bar + labels only need ~25 x 6 mm.  Shrink the item to
    # its true minimum box so the white backing hugs the scale bar.
    try:
        minimum = bar.minimumSize()
        if minimum is not None and minimum.width() > 0 and minimum.height() > 0:
            bar.attemptResize(
                _size(float(minimum.width()), float(minimum.height()))
            )
    except Exception:
        pass
    actual = bar.sizeWithUnits()
    width = float(actual.width()) if actual is not None else target_width_mm
    height = float(actual.height()) if actual is not None else float(config.get("height_mm", 6.0))
    if width <= 0 or width > rect["width_mm"] * 0.9:
        width = min(rect["width_mm"] * 0.5, 30.0)
    # If the chosen segments leave less than ~11 mm per label pair, fall back to
    # a single segment so "0 / total km" stays legible.
    if width / max(1, segments) < 11.0 and segments > 1:
        try:
            bar.setNumberOfSegments(1)
            bar.setNumberOfSegmentsLeft(0)
            segments = 1
            actual = bar.sizeWithUnits()
            if actual is not None and actual.width() > 0:
                width = float(actual.width())
                height = float(actual.height())
        except Exception:
            pass
    try:
        minimum = bar.minimumSize()
        if minimum is not None and minimum.width() > 0 and minimum.height() > 0:
            bar.attemptResize(
                _size(float(minimum.width()), float(minimum.height()))
            )
            actual = bar.sizeWithUnits()
            if actual is not None:
                width = float(actual.width())
                height = float(actual.height())
    except Exception:
        pass
    anchor = str(config.get("anchor") or "bottom-left").lower()
    margin = float(config.get("margin_mm", 2.0))
    # Keep the bar clear of the bottom graticule row / crossed ticks.
    bottom_clearance = float(config.get("bottom_clearance_mm", 3.0))
    if anchor == "bottom-right":
        x = rect["x_mm"] + rect["width_mm"] - width - margin
    else:
        x = rect["x_mm"] + margin
    y = rect["y_mm"] + rect["height_mm"] - height - margin - bottom_clearance
    bar.attemptMove(_point(x, y))
    layout.addLayoutItem(bar)
    return {
        "visible": True,
        "units": str(bar.unitLabel() or ""),
        "_item": bar,
        "segments": segments,
        "x_mm": x,
        "y_mm": y,
        "width_mm": round(width, 2),
        "height_mm": round(height, 2),
    }

def _add_legend(layout, map_item, preset: LayoutPreset, rect: Mapping[str, float],
                *, visible_layers: Sequence[Any], legend_layers: Sequence[Any] | None = None,
                title: str | None = None) -> dict[str, Any]:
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
    legend_title = str(title or config.get("title") or "\u56fe\u4f8b")
    legend.setTitle(legend_title)
    legend.setColumnCount(max(1, min(int(config.get("columns", 1)), 4)))
    # ISSUE-044: never split a layer's classes across columns.  With
    # splitLayer=True a six-class ramp was chopped as 1 + 4 entries between
    # two columns, which reads as a broken legend.  One column per layer is
    # both cleaner and denser; dense ramps are handled by compact symbols and
    # a slightly smaller font instead of splitting.
    split_layer = bool(config.get("split_layer", False))
    try:
        legend.setSplitLayer(split_layer)
    except Exception:
        pass
    legend.setResizeToContents(False)
    legend.setColumnSpace(float(config.get("column_space_mm", 2.0)))
    legend.setBoxSpace(float(config.get("box_space_mm", 1.2)))
    legend.setSymbolWidth(float(config.get("symbol_width_mm", 4.6)))
    legend.setSymbolHeight(float(config.get("symbol_height_mm", 3.6)))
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


def _grid_annotation_sides(
    preset: LayoutPreset, index: int, map_count: int
) -> list[str]:
    grid_config = preset.grid if isinstance(preset.grid, Mapping) else {}
    configured = grid_config.get("annotation_sides")
    if preset.map.get("shared_extent"):
        row, col = divmod(index, preset.columns)
        return [name for name, outer in (("top", row == 0), ("bottom", row == preset.rows-1),
                                         ("left", col == 0), ("right", col == preset.columns-1)) if outer]
    if preset.map.get("automatic") and map_count == 2:
        return ["top", "bottom"] + (["left"] if index == 0 else ["right"] if index == map_count - 1 else [])
    if isinstance(configured, list) and configured:
        return [str(value) for value in configured]
    if map_count > 1:
        # Keep comparison grids readable: no duplicated left/right labels in
        # the narrow gutter between maps.
        return ["top", "bottom"]
    return ["top", "bottom", "left", "right"]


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
            occupied[max(0, int((top-y)*3)-4):max(0, math.ceil((bottom-y)*3)+4),
                     max(0, int((left-x)*3)-4):max(0, math.ceil((right-x)*3)+4)] = True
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


def _legend_opening(mask, width, height, side=None, target=(.20, .74)):
    """Find a roomy lower opening at 3 px/mm, after reserving labels and decorations."""
    import numpy as np

    rows, cols = mask.shape
    w, h = math.ceil(width*3), math.ceil(height*3)
    summed = np.pad(mask.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    # Prefer breathing room on every side to a closer but cramped placement.
    for pad in (42, 33, 24, 18, 12, 8, 5):
        a, b = w + 2*pad, h + 2*pad
        if a >= cols or b >= rows:
            continue
        occupied = (summed[b:, a:] - summed[:-b, a:]
                    - summed[b:, :-a] + summed[:-b, :-a])
        yy, xx = np.where(occupied == 0)
        cx, cy = xx + a/2, yy + b/2
        good = (cy > rows*.52) & ((cx < cols*.42) | (cx > cols*.58))
        if side:
            good &= (cx > cols/2) if side == "bottom-right" else (cx < cols/2)
        if not good.any():
            continue
        dx = np.minimum(cx, cols-cx)/cols - target[0]
        score = dx**2 + (cy/rows - target[1])**2
        i = int(np.argmin(np.where(good, score, np.inf)))
        x, y = int(xx[i]), int(yy[i])
        mask[y:y+b, x:x+a] = True
        return dict(left=(x+pad)/3, top=(y+pad)/3, clearance_mm=round(pad/3, 2),
                    anchor="bottom-right" if cx[i] > cols/2 else "bottom-left")
    return None


def _adaptive_sizes(rect, fraction=.088):
    short = min(rect["width_mm"], rect["height_mm"])
    return round(min(17, max(7, short*fraction)), 2), round(min(6, max(3, short*.032)), 2)


def resolve_panel_extents(preset, rects, bbox, panel_extents):
    colors = preset.map.get("detail_colors")
    if panel_extents is None:
        panel_extents = [None] * len(rects)
    if not isinstance(panel_extents, (list, tuple)) or len(panel_extents) != len(rects):
        raise LayoutError("Supply one panel_extents entry per map", code="INVALID_PARAMETER")
    if colors and (len(colors) != len(rects) - 1 or any(box is None for box in panel_extents[1:])):
        raise LayoutError("Each linked detail needs an explicit extent in map CRS", code="INVALID_PARAMETER")
    extents = []
    for index, (rect, box) in enumerate(zip(rects, panel_extents)):
        if box is None:
            extent = _map_extent_for(rect, preset, None, bbox)
        else:
            if (not isinstance(box, (list, tuple)) or len(box) != 4
                    or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                raise LayoutError(f"Invalid panel_extents[{index}]", code="INVALID_PARAMETER")
            extent = fit_extent_to_aspect(box, rect["width_mm"], rect["height_mm"], padding=0)
        if colors and index:
            main = extents[0]
            if not (main[0] <= extent[0] and main[1] <= extent[1]
                    and main[2] >= extent[2] and main[3] >= extent[3]):
                raise LayoutError(f"Detail {index} extends outside overview after aspect fitting",
                                  code="INVALID_PARAMETER")
        extents.append(extent)
    return extents


def _leader_segment(source, target, obstacles, previous):
    """Choose a short straight leader clear of map furniture and earlier lines."""
    left, top, right, bottom = source
    end = target["x_mm"]
    if end <= right:
        return None

    def height(line, x):
        (x0, y0), (x1, y1) = line
        return y0 + (y1 - y0) * (x - x0) / (x1 - x0)

    def blocked(line):
        for x0, y0, x1, y1 in obstacles:
            lo, hi = max(right, x0 - 1), min(end, x1 + 1)
            if lo <= hi:
                low, high = sorted((height(line, lo), height(line, hi)))
                if low <= y1 + 1 and high >= y0 - 1:
                    return True
        for other in previous:
            lo, hi = max(right, other[0][0]), min(end, other[1][0])
            if lo < hi and ((height(line, lo) - height(other, lo)) *
                            (height(line, hi) - height(other, hi))) <= 0:
                return True
        return False

    candidates = []
    for start in (.5, .25, .75, .1, .9):
        for finish in (.5, .35, .65, .2, .8, .1, .9):
            line = [(right, top + (bottom - top) * start),
                    (end, target["y_mm"] + target["height_mm"] * finish)]
            if not blocked(line):
                penalty = abs(start - .5) * 5 + abs(finish - .5) * 10
                candidates.append((math.dist(*line) + penalty, line))
    return min(candidates)[1] if candidates else None


def _add_detail_leaders(layout, reports, colors, obstacles):
    from qgis.core import QgsLayoutItemPolyline, QgsLineSymbol
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    main = reports[0]
    r = main["rect_mm"]
    west, south, east, north = main["extent"]
    sx, sy = r["width_mm"] / (east - west), r["height_mm"] / (north - south)
    boxes = []
    for panel in reports[1:]:
        x0, y0, x1, y1 = panel["extent"]
        boxes.append((r["x_mm"] + (x0 - west) * sx, r["y_mm"] + (north - y1) * sy,
                      r["x_mm"] + (x1 - west) * sx, r["y_mm"] + (north - y0) * sy))
    for key in ("north_arrow", "scale_bar", "legend"):
        obj = main.get(key, {})
        if obj.get("visible") and "x_mm" in obj:
            x, y = obj["x_mm"], obj["y_mm"]
            obstacles.append((x, y, x + obj.get("width_mm", obj.get("size_mm", 0)),
                              y + obj.get("height_mm", obj.get("size_mm", 0))))
    previous = []
    for i, (panel, color) in enumerate(zip(reports[1:], colors)):
        line = _leader_segment(boxes[i], panel["rect_mm"], obstacles + boxes[:i] + boxes[i+1:], previous)
        if not line:
            panel["leader"] = {"visible": False, "reason": "no_clear_path"}
            continue
        previous.append(line)
        item = QgsLayoutItemPolyline(QPolygonF([QPointF(*p) for p in line]), layout)
        symbol = QgsLineSymbol.createSimple({"line_color": "#ffffff", "line_width": "0.62", "capstyle": "flat"})
        stroke = QgsLineSymbol.createSimple({"line_color": color, "line_width": "0.24", "capstyle": "flat"})
        symbol.appendSymbolLayer(stroke.symbolLayer(0).clone())
        item.setSymbol(symbol)
        item.setId("Leader " + panel["name"])
        layout.addLayoutItem(item)
        panel["leader"] = {"visible": True, "points_mm": line, "color": color}


def _link_detail(overview_map, detail, color, name):
    from qgis.core import QgsFillSymbol, QgsLayoutItemMapOverview

    link = QgsLayoutItemMapOverview(name, overview_map)
    link.setLinkedMap(detail)
    link.setFrameSymbol(QgsFillSymbol.createSimple({
        "style": "no", "outline_color": color, "outline_width": "0.55",
        "outline_style": "solid", "joinstyle": "miter",
    }))
    overview_map.overviews().addOverview(link)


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
) -> tuple[Any, dict[str, Any]]:
    """Create a ``QgsPrintLayout`` from a preset (single or multi-map).

    ``panel_layer_indices`` optionally gives, per map cell, the indices into
    ``layers`` that the panel may draw.  When present every map item gets
    ``setKeepLayerSet(True)`` and its own ``setLayers()`` list, so comparison
    panels can show different layers (ISSUE-044).
    """

    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsLayoutItemMap,
        QgsPrintLayout,
        QgsRectangle,
    )

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(layout_name)
    page = layout.pageCollection().page(0)
    smart = preset.map.get("smart_layout", False) and preset.rows == 1 and preset.legend.get("position") == "bottom"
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
                               protect_labels=adaptive) if smart or below or adaptive else None)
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
                # On a narrow column halving the bar can merge its numeric labels.
                for divisor in ((1,) if rect["width_mm"] < 80 else (1, 2, 4)):
                    item.setUnitsPerSegment(original/divisor)
                    minimum = item.minimumSize()
                    item.attemptResize(_size(minimum.width(), minimum.height()))
                    s = item.sizeWithUnits()
                    if s.width() < 11 * scale["segments"] or s.height() <= 0:
                        break
                    probe = mask.copy()
                    position = _empty_position(probe, s.width(), s.height(), preferred)
                    if position and math.dist(position, preferred) <= 6:
                        size = s
                        scale.update(width_mm=s.width(), height_mm=s.height(), segment_divisor=divisor)
                        break
                if "segment_divisor" not in scale:
                    item.setUnitsPerSegment(original)
                    item.attemptResize(size)
            if not _place_in_map(mask, rect, decoration, item, size.width(), size.height(), preferred):
                decoration["placement"] = "preset"
                left, top = preferred
                mask[max(0, int(top * 3) - 3):math.ceil((top + size.height()) * 3) + 3,
                     max(0, int(left * 3) - 3):math.ceil((left + size.width()) * 3) + 3] = True
        masks.append(mask)
        panel_report = {"visible": False}
        if (smart or below) and index < len(panel_texts):
            gap = float(preset.grid.get("annotation_margin_mm", 4)) if grid_report["enabled"] else 1.1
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
        _align_comparison_ticks(map_items, map_reports)
    legend_report: dict[str, Any] = {"visible": False}
    strip = legend_rect(preset)
    if smart:
        strip["y_mm"] += caption_space
    inset_legends = []
    inset_count = 1 if detail_colors else len(map_items)
    if (smart or detail_colors) and preset.legend.get("visible", True) and not preset.legend.get("external_only"):
        for map_item, rect, mask in zip(map_items[:inset_count], map_rects, masks):
            if mask is None:
                break
            panel = map_item.layers()
            allowed = visible_layers if legend_layers is None else legend_layers
            shown = allowed if detail_colors else [layer for layer in allowed if layer in panel]
            compact = replace(preset, legend={**preset.legend, "column_space_mm": 3})
            if "donut" in charts:
                compact = replace(compact, legend={**compact.legend, "columns": 1})
            # Prefer the original typography. Only compact the legend when its
            # measured content will not fit the rendered opening.
            fit = preset.legend.get("fit_space")
            side = preset.legend.get("inset_side")
            spacious = adaptive or side == "bottom-right"
            if spacious:
                compact = replace(compact, legend={**compact.legend, "columns": 1,
                                                    "row_gap_mm": 1.5, "box_space_mm": .6})
            for gap in ((None, 1.5, 1.2, .95, .75) if fit else (None,)):
                attempt = compact
                if gap is not None:
                    small_pt = (max(6.5, compact.font("legend_pt", 8) - (1.5-gap)*2)
                                if spacious else 6.2)
                    attempt = replace(compact, fonts={**compact.fonts, "legend_pt": small_pt},
                                      legend={**compact.legend, "columns": 2, "row_gap_mm": gap,
                                              "column_space_mm": 2, "box_space_mm": .15,
                                              "symbol_height_mm": 1.8, "symbol_width_mm": 3})
                bounds = dict(strip, height_mm=rect["height_mm"]*.45) if spacious else strip
                info = _add_legend(layout, map_item, attempt, bounds, visible_layers=layers,
                                   legend_layers=shown, title=legend_title)
                item = info.pop("_item", None)
                if item is None:
                    break
                width = (info.get("content_width_mm") or strip["width_mm"]) + 1
                height = info["height_mm"]
                preferred = (2.5, rect["height_mm"] - height - 10) if fit else (3, rect["height_mm"] - height - 12)
                if spacious:
                    opening = _legend_opening(mask, width, height, side, preset.legend.get("target", (.20, .74)))
                    if opening:
                        x = rect["x_mm"] + opening.pop("left")
                        y = rect["y_mm"] + opening.pop("top")
                        item.attemptMove(_point(x, y))
                        info.update(placement="inside", x_mm=x, y_mm=y, **opening)
                    placed = bool(opening)
                else:
                    placed = _place_in_map(mask, rect, info, item, width, height, preferred, lower_left=fit)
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
        legend_report = _add_legend(
            layout,
            map_items[0],
            preset,
            strip,
            visible_layers=visible_layers,
            legend_layers=legend_layers,
            title=legend_title,
        )
        legend_report.pop("_item", None)
        if legend_title:
            legend_report["title"] = legend_title

    if leader_obstacles is not None:
        _add_detail_leaders(layout, map_reports, detail_colors, leader_obstacles)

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
        preset = draw(layout, preset, map_rects[0], summary, map_statistics["board"])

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


def _combined_extent(layers: Sequence[Any], *, target_crs=None):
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
                pass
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


def inspect_png(path: Path, *, expected_width: int | None = None,
                expected_height: int | None = None,
                tolerance_px: int = 3) -> dict[str, Any]:
    """Decode an exported raster and verify it is non-blank (PIT-008)."""

    fast = turbo.fast_inspect_png(
        path,
        expected_width=expected_width,
        expected_height=expected_height,
        tolerance_px=tolerance_px,
        min_unique_colors=MIN_IMAGE_UNIQUE_COLORS,
        min_ink_fraction=MIN_INK_FRACTION,
    )
    if fast is not None:
        return fast

    from qgis.PyQt.QtGui import QImage

    image = QImage(str(path))
    diagnostics: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }
    if image.isNull():
        diagnostics.update(
            {
                "readable": False,
                "blank": True,
                "problems": ["image could not be decoded"],
                "ok": False,
            }
        )
        return diagnostics
    width, height = image.width(), image.height()
    sampling = max(1, min(width, height) // 180)
    colors: dict[str, int] = {}
    samples = 0
    dark = 0
    non_white = 0
    for y in range(0, height, sampling):
        for x in range(0, width, sampling):
            color = image.pixelColor(x, y)
            key = f"#{color.red():02x}{color.green():02x}{color.blue():02x}"
            colors[key] = colors.get(key, 0) + 1
            samples += 1
            if color.red() < 245 or color.green() < 245 or color.blue() < 245:
                non_white += 1
            if color.red() < 128 and color.green() < 128 and color.blue() < 128:
                dark += 1
    dominant = max(colors.values()) if colors else 0
    unique = len(colors)
    ink_fraction = (samples - dominant) / samples if samples else 0.0
    problems: list[str] = []
    if unique < MIN_IMAGE_UNIQUE_COLORS:
        problems.append(f"image has only {unique} unique sampled colors")
    if ink_fraction < MIN_INK_FRACTION:
        problems.append(f"image appears blank (ink fraction {ink_fraction:.5f})")
    if dark == 0:
        problems.append("image contains no dark pixels (labels/grid missing?)")
    if expected_width is not None and abs(width - expected_width) > tolerance_px:
        problems.append(f"width {width}px != expected {expected_width}px")
    if expected_height is not None and abs(height - expected_height) > tolerance_px:
        problems.append(f"height {height}px != expected {expected_height}px")
    blank = bool(problems) and unique < MIN_IMAGE_UNIQUE_COLORS or ink_fraction < MIN_INK_FRACTION
    diagnostics.update(
        {
            "readable": True,
            "width_px": width,
            "height_px": height,
            "expected_width_px": expected_width,
            "expected_height_px": expected_height,
            "unique_sampled_colors": unique,
            "dominant_color": max(colors, key=colors.get) if colors else None,
            "dominant_fraction": round(dominant / samples, 5) if samples else 0.0,
            "non_white_fraction": round(non_white / samples, 5) if samples else 0.0,
            "dark_fraction": round(dark / samples, 5) if samples else 0.0,
            "blank": blank,
            "problems": problems,
            "ok": not problems,
        }
    )
    return diagnostics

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
    if count not in names or (count == 3 and not (
            isinstance(extents, (list, tuple)) and len(extents) == 3 and all(extents[1:]))):
        raise LayoutError("auto supports one, two or four maps, or an overview with two explicit detail extents",
                          code="INVALID_PARAMETER")
    return names[count]


def _fit_auto_page(preset, params, bbox):
    """Match frame aspect to the study area while keeping the publication width."""
    if preset.map_count > 2:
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
    rect = map_cell_rects(preset)[0]
    ratio = math.sqrt(min(ratios) * max(ratios))
    target = max(70, min(194, rect["width_mm"] / ratio))
    height = round(preset.height_mm - rect["height_mm"] + target, 2)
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
    if relief_gamma is not None and renderer in ("singleband_pseudocolor", "pseudocolor") and not style.get("discrete"):
        selected.setdefault("gamma", relief_gamma)
    return {**spec, "style": selected}


def _series_legend(layers, assignments, legend_layers):
    """Only collapse matching thematic rasters after checking their actual breaks."""
    from qgis.core import QgsPalettedRasterRenderer, QgsSingleBandPseudoColorRenderer

    def signature(layer):
        renderer = layer.renderer()
        if isinstance(renderer, QgsPalettedRasterRenderer):
            entries = renderer.classes()
            kind = "paletted"
        elif isinstance(renderer, QgsSingleBandPseudoColorRenderer):
            shader = renderer.shader().rasterShaderFunction()
            entries = shader.colorRampItemList()
            kind = shader.colorRampTypeAsQString()
        else:
            return None
        return kind, tuple((e.value, e.color.rgba(), e.label) for e in entries)

    keys = [signature(layer) for layer in layers]
    signatures = [tuple(keys[i] for i in panel if keys[i]) for panel in assignments]
    if len(set(signatures)) > 1:
        raise LayoutError("Series maps require matching raster ranges, breaks, colors and labels",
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

    from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRectangle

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
    if preset and design.get("scale_fraction"):
        preset = replace(preset, scale_bar={**preset.scale_bar, "max_fraction": design["scale_fraction"]})
    if preset and params.get("_paper_style"):
        from .series_style import harmonize
        preset = harmonize(preset)
    if variant and preset:
        from .quality_loop import adjust
        preset = adjust(preset, variant)
    if preset and (params.get("_print_width") or
                   isinstance(params.get("map_statistics"), dict) and "board" in params["map_statistics"]):
        from .board import reserve
        try:
            preset = reserve(preset, params.get("_print_width"), params.get("map_statistics"))
        except ValueError as exc:
            raise LayoutError(str(exc), code="INVALID_PARAMETER") from exc
    automatic = template_path is None and (params.get("preset") or params.get("layout_preset")) == "auto"
    journal = preset is not None and preset.category == "journal"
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
            layout, layout_report = build(project, loaded, stats_config["ranked"], layout_name,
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

def _export_one(
    layout, fmt: str, path: Path, dpi: int, *, pdf_vector_text: bool = True
) -> dict[str, Any]:
    from qgis.core import QgsLayoutExporter

    exporter = QgsLayoutExporter(layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            path.unlink()
        except OSError as exc:
            raise LayoutError(
                f"Could not replace existing export: {path}",
                code="EXPORT_WRITE_ERROR",
                details={"path": str(path), "error": str(exc)},
            ) from exc
    if fmt == "png":
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToImage(str(path), settings)
    elif fmt == "tiff":
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToImage(str(path), settings)
    elif fmt == "pdf":
        settings = QgsLayoutExporter.PdfExportSettings()
        settings.dpi = int(dpi)
        settings.rasterizeWholeImage = False
        # ISSUE-033: QGIS 3.44 defaults PDF text to
        # QgsRenderContext.TextFormatAlwaysOutlines, which converts every label
        # to vector paths.  That hides fonts from PDF inspection/extraction and
        # breaks copy/paste and journal text search.  AlwaysText embeds the CJK
        # font subset (verified: /BaseFont /MicrosoftYaHei + /FontFile2) while
        # 3.44 still vectorises map geometry.
        try:
            from qgis.core import QgsRenderContext

            settings.textRenderFormat = (
                QgsRenderContext.TextFormatAlwaysText
                if pdf_vector_text
                else QgsRenderContext.TextFormatAlwaysOutlines
            )
            settings.forceVectorOutput = bool(pdf_vector_text)
        except Exception:
            pass
        result = exporter.exportToPdf(str(path), settings)
    elif fmt == "svg":
        settings = QgsLayoutExporter.SvgExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToSvg(str(path), settings)
    else:  # normalized earlier
        raise LayoutError(f"Unsupported format: {fmt}", code="UNSUPPORTED_EXPORT_FORMAT")
    if result != QgsLayoutExporter.Success:
        raise LayoutError(
            f"QGIS layout export failed for {fmt} (status {result})",
            code="EXPORT_FAILED",
            details={"path": str(path), "format": fmt, "status": int(result)},
        )
    if not path.exists() or path.stat().st_size == 0:
        raise LayoutError(
            f"QGIS reported success but produced no {fmt} file: {path}",
            code="EXPORT_EMPTY_FILE",
            details={"path": str(path), "format": fmt},
        )
    return {
        "format": fmt,
        "path": str(path.resolve()),
        "size_bytes": path.stat().st_size,
        "dpi": int(dpi),
        "review": cartography_review.review(layout, exporter),
    }


def _project_page_size(layout) -> tuple[float, float]:
    page = layout.pageCollection().page(0)
    size = page.pageSize()
    return float(size.width()), float(size.height())


def _read_layout_metadata(project_path: Path) -> dict[str, Any] | None:
    """Read a ``.qgz`` ZIP to confirm layouts/layers were really persisted."""

    if not project_path.is_file() or project_path.suffix.lower() != ".qgz":
        return None
    try:
        with zipfile.ZipFile(project_path) as archive:
            names = archive.namelist()
            qgs = [name for name in names if name.lower().endswith(".qgs")]
            if not qgs:
                return {"members": names, "has_project_xml": False}
            raw = archive.read(qgs[0]).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile):
        return None
    datasources = re.findall(r"<datasource>(.*?)</datasource>", raw)
    return {
        "members": names,
        "has_project_xml": True,
        "has_layout": "<Layout" in raw,
        "datasources": [item for item in datasources if item],
        "uses_relative_paths": all(
            not re.match(r"^[A-Za-z]:[\\/]", item) and not item.startswith("/")
            for item in datasources
            if item
        ),
    }


def export_map(params: Mapping[str, Any], *, _retry_blank: bool = True) -> dict[str, Any]:
    """Worker action ``export_map``: export a named layout with diagnostics."""

    from qgis.core import QgsLayoutExporter, QgsProject

    project_path = params.get("project_path")
    if not project_path:
        raise LayoutError("export_map requires project_path", code="MISSING_PARAMETER")
    project_file = Path(str(project_path)).expanduser().resolve()
    if not project_file.is_file():
        raise LayoutError(
            f"Project not found: {project_file}",
            code="PROJECT_NOT_FOUND",
            details={"path": str(project_file)},
        )
    formats = normalize_formats(params.get("formats") or params.get("format"))
    dpi = int(params.get("dpi") or 0) or DEFAULT_DPI
    if dpi < 30 or dpi > 2400:
        raise LayoutError(
            f"DPI {dpi} is outside the supported range 30-2400",
            code="INVALID_DPI",
            details={"dpi": dpi},
        )
    output_dir = params.get("output_dir")
    layout_name = params.get("layout_name")

    project = QgsProject.instance()
    if params.get("template_path") or not (
        turbo.is_loaded_project_fresh(project_file) and project.layoutManager().printLayouts()
    ):
        turbo.set_loaded_project_sig(None)
        project.clear()
        project.setFileName(str(project_file))
        if not project.read(str(project_file)):
            raise LayoutError(
                f"Could not open QGIS project: {project_file}",
                code="PROJECT_READ_ERROR",
                details={"path": str(project_file)},
            )
        turbo.set_loaded_project_sig(project_file)
    if not project.layoutManager().printLayouts():
        # A .qgz can carry a layout saved through a template only; try to add
        # the sibling .qpt when callers pass one explicitly.
        template = params.get("template_path")
        if template:
            path = Path(str(template))
            layout, _ = load_qpt_layout(project, str(path), layout_name=str(layout_name or path.stem))
            project.layoutManager().addLayout(layout)
        else:
            raise LayoutError(
                "The project contains no print layouts and no template_path was given",
                code="LAYOUT_NOT_FOUND",
                details={"path": str(project_file)},
            )

    layout = _resolve_layout(layout_name)
    page_width_mm, page_height_mm = _project_page_size(layout)
    expected_width, expected_height = expected_pixel_size(page_width_mm, page_height_mm, dpi)

    target_dir = Path(str(output_dir)).expanduser() if output_dir else project_file.parent / "exports"
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_filename(params.get("filename") or layout.name())
    exports: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for fmt in formats:
        target = target_dir / f"{stem}{format_suffix(fmt)}"
        if _canonical(target) == _canonical(project_file):
            raise LayoutError(
                "Export path must not overwrite the project",
                code="OUTPUT_OVERLAPS_INPUT",
                details={"path": str(target)},
            )
        entry = _export_one(
            layout,
            fmt,
            target,
            dpi,
            pdf_vector_text=bool(params.get("pdf_vector_text", True)),
        )
        exports.append(entry)
        if fmt in IMAGE_FORMATS:
            image_diagnostics = inspect_png(
                target,
                expected_width=expected_width,
                expected_height=expected_height,
            )
            image_diagnostics["format"] = fmt
            if "non_white_fraction" in image_diagnostics:
                white = round(1 - image_diagnostics["non_white_fraction"], 5)
                entry["review"]["white_fraction"] = white
                if white > .9:
                    entry["review"]["warnings"].append({"code": "high_whitespace", "fraction": white})
            if _retry_blank and image_diagnostics.get("blank"):
                turbo.set_loaded_project_sig(None)
                retry = export_map(params, _retry_blank=False)
                retry["blank_retry"] = image_diagnostics
                return retry
            diagnostics.append(image_diagnostics)
        else:
            diagnostics.append(
                {
                    "format": fmt,
                    "path": str(target.resolve()),
                    "size_bytes": target.stat().st_size,
                    "ok": target.stat().st_size > 0,
                }
            )

    items = _layout_item_bounds(
        layout,
        _PresetProxy(page_width_mm, page_height_mm),
    )
    layout_problems = [
        f"{item['type']} '{item['id']}' extends outside the page"
        for item in items
        if not item.get("within_page", True)
    ]
    raster_ok = all(entry.get("ok") for entry in diagnostics)
    report = {
        "project_path": str(project_file),
        "layout_name": layout.name(),
        "dpi": dpi,
        "page_mm": {"width": page_width_mm, "height": page_height_mm},
        "expected_pixels": {"width": expected_width, "height": expected_height},
        "exports": exports,
        "diagnostics": diagnostics,
        "layout_items": items,
        "layout_problems": layout_problems,
        "layout_ok": not layout_problems,
        "raster_checks_ok": raster_ok,
        "review_required": bool(layout_problems) or not raster_ok or any(
            entry["review"]["warnings"] for entry in exports
        ),
        "ok": bool(exports) and raster_ok and not layout_problems,
        "project_metadata": _read_layout_metadata(project_file),
        "pdf_vector_text": bool(params.get("pdf_vector_text", True)),
    }
    if params.get("include_png_base64"):
        # Reserved for future preview support; deliberately not implemented to
        # keep worker frames small.
        report["png_base64_supported"] = False
    return report


class _PresetProxy:
    """Minimal stand-in so shared geometry helpers can measure a loaded layout."""

    def __init__(self, width_mm: float, height_mm: float) -> None:
        self.width_mm = width_mm
        self.height_mm = height_mm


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
