"""Pure page geometry, panel bindings and output format validation."""
from __future__ import annotations
from pathlib import Path
from typing import Mapping, Any, Sequence
import math
import re
from gismap_mcp.utils.presets import LayoutPreset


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
    "Aksai Chin complete, and follow national map review (\u5ba1\u56fe\u53f7) "
    "requirements. "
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


def expected_pixel_size(
    width_mm: float, height_mm: float, dpi: float
) -> tuple[int, int]:
    return mm_to_pixels(width_mm, dpi), mm_to_pixels(height_mm, dpi)


def page_rect(preset: LayoutPreset) -> tuple[float, float, float, float]:
    return 0.0, 0.0, preset.width_mm, preset.height_mm


def grid_dimensions(preset: LayoutPreset) -> tuple[int, int]:
    columns = max(
        [
            int(cell.get("col", 0)) + int(cell.get("col_span", 1))
            for cell in preset.map_cells
        ]
        or [preset.columns]
    )
    rows = max(
        [
            int(cell.get("row", 0)) + int(cell.get("row_span", 1))
            for cell in preset.map_cells
        ]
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


def panel_letter_for_index(index: int, existing_labels: Sequence[str] = ()) -> str:
    """Return a consistent panel letter token for ``index`` (0='a', 1='b', ...).

    Matches the convention of ``existing_labels`` when present (``(a)`` vs ``(A)``
    vs bare ``a`` vs bare ``A``) and defaults to parenthesised lowercase ``(a)``.
    """
    idx = max(0, int(index))
    letter_lower = chr(97 + (idx % 26))
    letter_upper = chr(65 + (idx % 26))
    first = str(existing_labels[0]).strip() if existing_labels else ""
    if first:
        if re.match(r"^[（(][A-Z][）)]", first):
            return f"({letter_upper})"
        if re.match(r"^[（(][a-z][）)]", first):
            return f"({letter_lower})"
        if re.match(r"^[A-Z](?:$|[\s.:：])", first):
            return letter_upper
        if re.match(r"^[a-z](?:$|[\s.:：])", first):
            return letter_lower
    return f"({letter_lower})"


def short_panel_token(label: str | None, index: int) -> str:
    """Return the short panel identifier (e.g. ``'(a)'``) from a full panel caption."""
    text = str(label or "").strip()
    if not text:
        return f"({chr(97 + (max(0, int(index)) % 26))})"
    match = re.match(r"^([（(][A-Za-z][）)])", text)
    if match:
        return match.group(1).replace("（", "(").replace("）", ")")
    match = re.match(r"^([A-Za-z])(?:$|[\s.:：])", text)
    if match:
        return match.group(1)
    return f"({chr(97 + (max(0, int(index)) % 26))})"


def multi_panel_grid_for_width(
    map_count: int,
    width_mm: float,
    *,
    current_rows: int,
    current_cols: int,
    grid_locked: bool = False,
) -> tuple[int, int]:
    """Choose a legible ``(rows, cols)`` grid for single-column vs double-column widths.

    When ``grid_locked`` is True (e.g. via ``reference_layout.grid``), the existing
    grid is returned verbatim.  On narrow single-column pages (``<= 98 mm``), 2- and
    3-panel series stack vertically so each panel keeps full column width, while
    4- and 6-panel series use compact 2-column grids.
    """
    count = max(1, int(map_count))
    rows = max(1, int(current_rows))
    cols = max(1, int(current_cols))
    if grid_locked or count <= 1:
        return rows, cols
    width = float(width_mm)
    if width <= 98.0:
        if count == 2:
            return 2, 1
        if count == 3:
            return 3, 1
        if count == 4:
            return 2, 2
        if count == 6:
            return 3, 2
    return rows, cols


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


def _explicit_panel_layers(layer_specs, panel_layers, panel_count):
    if isinstance(panel_layers, (str, bytes)) or not isinstance(
        panel_layers, Sequence
    ):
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
        return _explicit_panel_layers(layer_specs, panel_layers, panel_count)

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
        len(str(text))
        * float(config.get("char_width_mm", 1.4))
        * max(0.6, float(font_pt) / 9.0)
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
    title_height = (
        float(title.get("height_mm", 12.0)) if title.get("visible", True) else 0.0
    )
    subtitle = preset.subtitle if isinstance(preset.subtitle, Mapping) else {}
    subtitle_height = (
        float(subtitle.get("height_mm", 8.0)) if subtitle.get("visible") else 0.0
    )
    footer = preset.footer if isinstance(preset.footer, Mapping) else {}
    footer_height = (
        float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0
    )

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
        default_allowance = 3.6 if preset.width_mm <= 95.0 else 4.0
        raw_allowance = grid_config.get("annotation_margin_mm")
        allowance = float(
            default_allowance if raw_allowance is None else raw_allowance or 0.0
        )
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
    footer_height = (
        float(footer.get("height_mm", 6.0)) if footer.get("visible") else 0.0
    )
    rects = map_cell_rects(preset)
    if position in ("left", "right"):
        # The title spans the full page, including the side legend column.
        top = min((rect["y_mm"] for rect in rects), default=top)
        if preset.grid.get("visible") and preset.grid.get("annotations"):
            gap += float(preset.grid.get("annotation_margin_mm", 0))
    if position == "right":
        map_right = max(
            (rect["x_mm"] + rect["width_mm"] for rect in rects), default=left
        )
        x = max(map_right + gap, preset.width_mm - right - width)
        x = min(x, max(left, preset.width_mm - right - 1.0))
        y = top
        height = max(1.0, preset.height_mm - top - bottom - footer_height)
        width = max(1.0, preset.width_mm - right - x)
    elif position == "left":
        map_left = min((rect["x_mm"] for rect in rects), default=left)
        width = max(width, 1.0)
        x = max(left, map_left - gap - width)
        y = top
        height = preset.height_mm - top - bottom - footer_height
    else:  # bottom
        map_bottom = max(
            (rect["y_mm"] + rect["height_mm"] for rect in rects), default=top
        )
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


def rect_within_page(
    rect: Mapping[str, Any], preset: LayoutPreset, tolerance_mm: float = 0.6
) -> bool:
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


def estimate_text_width_mm(text: str, font_pt: float = 7.5) -> float:
    """Approximate printed width in mm for mixed CJK/Latin strings."""
    scale = max(0.5, float(font_pt) / 7.5)
    total = 0.0
    for ch in str(text or ""):
        total += (2.55 if ord(ch) > 127 else 1.32) * scale
    return total


def auto_legend_columns(
    item_count: int,
    available_width_mm: float,
    max_label_width_mm: float = 16.0,
    *,
    position: str = "bottom",
    explicit_columns: int | None = None,
    symbol_width_mm: float = 4.6,
    column_space_mm: float = 3.0,
) -> int:
    """Choose a balanced legend column count for the available strip width.

    Respects ``explicit_columns`` whenever provided by the caller.
    """
    if explicit_columns is not None:
        return max(1, min(int(explicit_columns), 4))
    count = max(0, int(item_count))
    if count <= 2:
        return 1
    pos = str(position or "bottom").lower()
    if pos in ("left", "right"):
        if count >= 10 and available_width_mm >= 56.0:
            return 2
        return 1
    entry_width = max(
        14.0, float(symbol_width_mm) + max(8.0, float(max_label_width_mm)) + 3.0
    )
    max_fit = max(
        1,
        min(
            4,
            int(
                (float(available_width_mm) + float(column_space_mm))
                // (entry_width + float(column_space_mm))
            ),
        ),
    )
    if count <= 3:
        return min(count, max_fit)
    # Prefer balanced 2-3 rows for horizontal bottom legends so they stay compact.
    for cols in (3, 2):
        if cols <= max_fit and count >= cols * 2:
            return cols
    if max_fit >= 4 and count >= 8:
        return 4
    return min(2, max_fit) if count >= 4 and max_fit >= 2 else 1


def responsive_typography(
    width_mm: float,
    lang: str = "zh",
    *,
    explicit_fonts: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Return print-width- and language-calibrated font sizes (pt).

    All sizes stay >= 6.0 pt for print legibility.  Any key supplied in
    ``explicit_fonts`` is preserved verbatim.
    """
    width = float(width_mm)
    en = str(lang or "zh").lower() == "en"
    if width <= 95.0:
        sizes = {
            "title_pt": 9.8 if en else 9.5,
            "subtitle_pt": 7.5,
            "legend_pt": 7.2 if en else 7.0,
            "grid_pt": 6.0,
            "scale_bar_pt": 6.2,
            "panel_label_pt": 8.0,
            "footer_pt": 6.5,
        }
    elif width <= 135.0:
        sizes = {
            "title_pt": 10.8 if en else 10.5,
            "subtitle_pt": 8.2,
            "legend_pt": 7.6 if en else 7.5,
            "grid_pt": 6.2,
            "scale_bar_pt": 6.4,
            "panel_label_pt": 8.5,
            "footer_pt": 6.8,
        }
    else:
        sizes = {
            "title_pt": 11.5,
            "subtitle_pt": 9.0,
            "legend_pt": 8.0,
            "grid_pt": 6.5,
            "scale_bar_pt": 6.5,
            "panel_label_pt": 9.0,
            "footer_pt": 7.0,
        }
    for key, value in (explicit_fonts or {}).items():
        if value is not None:
            mapped = "panel_label_pt" if key == "panel_pt" else str(key)
            sizes[mapped] = float(value)
    return sizes


def choose_auto_layout_shape(
    aspect_ratio: float,
    width_mm: float,
    map_count: int,
    *,
    has_board: bool = False,
    explicit_legend_pos: str | None = None,
    explicit_grid: bool = False,
    legend_entries: int | None = None,
) -> dict[str, Any]:
    """Recommend grid stacking, legend placement and cell height from aspect ratio.

    ``aspect_ratio`` is ``study_width / study_height``.
    """
    ratio = max(0.15, min(6.0, float(aspect_ratio)))
    width = float(width_mm)
    count = max(1, int(map_count))
    shape: dict[str, Any] = {
        "aspect_ratio": round(ratio, 4),
        "stack_vertical": False,
        "legend_position": explicit_legend_pos,
        "legend_width_mm": None,
    }
    if count == 2 and not explicit_grid and ratio >= 1.50:
        shape["stack_vertical"] = True
    if count == 1 and not has_board and explicit_legend_pos is None:
        dense_portrait = (
            legend_entries is not None and int(legend_entries) >= 6 and ratio <= 0.82
        )
        if (ratio <= 0.58 or dense_portrait) and width >= 115.0:
            shape["legend_position"] = "right"
            shape["legend_width_mm"] = round(min(42.0, max(28.0, width * 0.24)), 2)
    return shape


def fit_auto_cell_height(
    cell_width_mm: float,
    aspect_ratio: float,
    page_width_mm: float,
    *,
    map_count: int = 1,
    has_board: bool = False,
) -> float:
    """Compute target map cell height in mm that tightly hugs the study area."""
    ratio = max(0.15, min(6.0, float(aspect_ratio)))
    ideal = float(cell_width_mm) / ratio
    # Allow wide corridors to stay compact instead of forcing a 70 mm square box.
    min_h = max(34.0, min(68.0, float(cell_width_mm) * 0.34))
    max_h = 194.0 if map_count == 1 else (110.0 if map_count == 2 else 95.0)
    target = max(min_h, min(max_h, ideal))
    if has_board and page_width_mm < 110.0:
        target = min(target, float(page_width_mm) * 1.05)
    return round(target, 2)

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
        raise LayoutError(
            "At least one export format is required", code="INVALID_PARAMETER"
        )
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


def _layer_path(layer_spec: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(layer_spec, Mapping):
        path = layer_spec.get("path") or layer_spec.get("input_path")
        if not path:
            raise LayoutError(
                "Layer entry is missing 'path'", code="INVALID_LAYER_SPEC"
            )
        return str(path), dict(layer_spec)
    return str(layer_spec), {}
