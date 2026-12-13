"""Vector/raster styling and Chinese labeling for the PyQGIS worker.

The module keeps its pure-Python helpers (palette interpolation, class-break
algorithms, font fallback selection) free of PyQGIS imports so the MCP
virtualenv can unit test them.  PyQGIS is imported lazily inside the functions
that actually touch a QGIS layer.

Vector renderers include graduated, bivariate and significance fills.
Raster renderers include continuous or discrete pseudocolor, paletted
classes and multiband RGB. See docs/phase7-styling.md for examples.

Chinese labeling is runtime-resolved (PIT-007): a fallback chain of installed
CJK families is detected, and with PIT-001 the worker must run a GUI-enabled
QgsApplication under ``QT_QPA_PLATFORM=offscreen`` for fonts to render.
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from gismap_mcp.utils.presets import (
    Palette,
    PresetError,
    PresetLibrary,
    load_presets,
)

CJK_FONT_CANDIDATES = {
    "win32": (
        "Microsoft YaHei",
        "SimHei",
        "SimSun",
        "Source Han Sans SC",
        "Noto Sans CJK SC",
        "Microsoft JhengHei",
        "WenQuanYi Micro Hei",
    ),
    "darwin": (
        "PingFang SC",
        "Hiragino Sans GB",
        "Heiti SC",
        "Songti SC",
        "STHeiti",
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "Arial Unicode MS",
    ),
    "linux": (
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "WenQuanYi Zen Hei",
        "Droid Sans Fallback",
        "Sarasa Gothic SC",
        "LXGW WenKai",
        "SimHei",
        "Microsoft YaHei",
    ),
}

CJK_FONT_FILES = {
    "Microsoft YaHei": ("msyh.ttc", "msyhbd.ttc", "msyh.ttf"),
    "Microsoft YaHei UI": ("msyh.ttc",),
    "SimHei": ("simhei.ttf",),
    "SimSun": ("simsun.ttc", "simsun.ttf"),
    "NSimSun": ("simsun.ttc",),
    "Noto Sans CJK SC": (
        "NotoSansCJK-Regular.ttc",
        "NotoSansCJKsc-Regular.otf",
        "NotoSansCJK-Regular.otf",
        "NotoSansCJKsc-Regular.ttc",
        "NotoSansCJKsc-Regular.ttf",
    ),
    "Source Han Sans SC": (
        "SourceHanSansSC-Regular.otf",
        "SourceHanSansSC-Regular.ttc",
        "SourceHanSansSC-Regular.ttf",
    ),
    "WenQuanYi Micro Hei": ("wqy-microhei.ttc", "wqy-microhei.ttf"),
    "WenQuanYi Zen Hei": ("wqy-zenhei.ttc", "wqy-zenhei.ttf"),
    "PingFang SC": ("PingFang.ttc",),
    "PingFang HK": ("PingFang.ttc",),
    "Hiragino Sans GB": ("Hiragino Sans GB.ttc", "HiraginoSansGB.ttc"),
    "Heiti SC": ("STHeiti Light.ttc", "STHeiti Medium.ttc"),
    "STHeiti": ("STHeiti Light.ttc", "STHeiti Medium.ttc"),
    "Songti SC": ("Songti.ttc",),
    "Arial Unicode MS": ("Arial Unicode.ttf", "Arial Unicode MS.ttf"),
    "Droid Sans Fallback": ("DroidSansFallback.ttf", "DroidSansFallbackFull.ttf"),
    "Sarasa Gothic SC": ("SarasaGothicSC-Regular.ttf", "SarasaGothic-Regular.ttf"),
    "LXGW WenKai": ("LXGWWenKai-Regular.ttf", "LXGWWenKai.ttf"),
}

#: Font file extensions that can hold a usable CJK face.  ``.otf`` matters:
#: Noto/Source Han and several macOS faces ship OpenType rather than TrueType.
CJK_FONT_SUFFIXES = frozenset({".ttf", ".ttc", ".otf"})

#: Case-insensitive filename tokens that identify a CJK-capable face.
CJK_FONT_TOKENS = (
    "cjk",
    "noto",
    "wqy",
    "han",
    "hei",
    "song",
    "kai",
    "fang",
    "pingfang",
    "hiragino",
    "sarasa",
    "lxgw",
    "sourcehan",
    "droidsansfallback",
)

#: Family used when no CJK face can be detected at all.
DEFAULT_CJK_FAMILIES = {
    "win32": "Microsoft YaHei",
    "darwin": "PingFang SC",
    "linux": "Noto Sans CJK SC",
}


VECTOR_RENDERER_TYPES = ("single", "categorized", "graduated", "heatmap", "significance", "bivariate")
RASTER_RENDERER_TYPES = ("singleband_pseudocolor", "paletted", "multiband_rgb")
GRADUATED_MODES = ("jenks", "equal_interval", "quantile", "pretty", "custom")
DEFAULT_PALETTE = "viridis"
DEFAULT_CLASSES = 5

_LABEL_PLACEMENT = {
    "ordered_points": "OrderedPositionsAroundPoint",
    "around_point": "AroundPoint",
    "over_point": "OverPoint",
    "above_point": "AbovePoint",
    "offset_from_point": "OffsetFromPoint",
    "offset": "OffsetFromPoint",
    "point": "OverPoint",
    "centroid": "Horizontal",
    "over_polygon": "Horizontal",
    "above_polygon": "Horizontal",
    "line": "Line",
    "curved": "Curved",
    "horizontal": "Horizontal",
    "free": "Free",
    "perimeter_curved": "PerimeterCurved",
}

#: Supported layer blend modes and the matching ``QPainter.CompositionMode_*``
#: suffix.  ``normal`` maps to ``SourceOver``, which is Qt's default.
BLEND_MODE_ENUM_SUFFIXES = {
    "normal": "SourceOver",
    "multiply": "Multiply",
    "screen": "Screen",
    "overlay": "Overlay",
    "darken": "Darken",
    "lighten": "Lighten",
    "soft_light": "SoftLight",
    "hard_light": "HardLight",
}

_BLEND_MODE_ALIASES = {
    "source_over": "normal",
    "src_over": "normal",
    "default": "normal",
    "softlight": "soft_light",
    "hardlight": "hard_light",
}

#: Qt pen style names for the vector ``line_style`` dash patterns.
LINE_STYLE_NAMES = {
    "solid": "SolidLine",
    "dash": "DashLine",
    "dashed": "DashLine",
    "dot": "DotLine",
    "dotted": "DotLine",
    "dash_dot": "DashDotLine",
    "dashdot": "DashDotLine",
    "dash_dot_dot": "DashDotDotLine",
}


class StylingError(RuntimeError):
    """Structured, worker-side styling failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "STYLING_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable without QGIS)
# ---------------------------------------------------------------------------
def normalize_opacity(value: Any) -> float:
    """Normalize an opacity given as ``0..1`` or as a percentage ``1..100``.

    ``None`` means fully opaque (``1.0``); booleans and anything outside the two
    supported ranges raise a structured ``INVALID_PARAMETER`` error.
    """

    if value is None:
        return 1.0
    if isinstance(value, bool):
        raise StylingError(
            "opacity must be a number, not a boolean",
            code="INVALID_PARAMETER",
            details={"value": value},
        )
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise StylingError(
            f"opacity must be a number: {value!r}",
            code="INVALID_PARAMETER",
            details={"value": value},
        ) from exc
    if not math.isfinite(number):
        raise StylingError(
            f"opacity must be finite: {value!r}",
            code="INVALID_PARAMETER",
            details={"value": value},
        )
    if 0.0 <= number <= 1.0:
        return number
    if 1.0 < number <= 100.0:
        return number / 100.0
    raise StylingError(
        f"opacity must be between 0 and 1 (or a 0-100 percentage): {value!r}",
        code="INVALID_PARAMETER",
        details={"value": value},
    )


def _normalize_halo_alpha(value: Any) -> int:
    """Normalize a halo alpha given as ``0..1`` float or ``0..255`` integer."""

    if isinstance(value, bool):
        raise StylingError(
            "halo_alpha must be a number, not a boolean",
            code="INVALID_PARAMETER",
            details={"value": value},
        )
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise StylingError(
            f"halo_alpha must be a number: {value!r}",
            code="INVALID_PARAMETER",
            details={"value": value},
        ) from exc
    if not math.isfinite(number):
        raise StylingError(
            f"halo_alpha must be finite: {value!r}",
            code="INVALID_PARAMETER",
            details={"value": value},
        )
    if 0.0 <= number <= 1.0:
        return int(round(number * 255.0))
    if 1.0 < number <= 255.0:
        return int(round(number))
    raise StylingError(
        f"halo_alpha must be between 0 and 1 (or 0-255): {value!r}",
        code="INVALID_PARAMETER",
        details={"value": value},
    )


def _composition_mode(name: str) -> Any:
    """Resolve a canonical blend mode to a ``QPainter.CompositionMode_*`` enum.

    Returns ``None`` when PyQGIS/Qt is unavailable so the helper stays usable in
    the plain server virtualenv (unit tests import this module without QGIS).
    """

    suffix = BLEND_MODE_ENUM_SUFFIXES.get(name)
    if suffix is None:
        return None
    try:
        from qgis.PyQt.QtGui import QPainter
    except Exception:
        return None
    mode = getattr(QPainter, f"CompositionMode_{suffix}", None)
    if mode is None:
        # Qt6 bindings expose the enum on QPainter.CompositionMode.
        enum = getattr(QPainter, "CompositionMode", None)
        mode = getattr(enum, suffix, None) if enum is not None else None
    return mode


def resolve_blend_mode(name: Any) -> tuple[str, Any]:
    """Validate a blend-mode name and return ``(canonical_name, Qt mode)``.

    The mode is ``None`` when Qt is not importable, so callers must guard the
    ``layer.setBlendMode()`` call (all PyQGIS code paths always have Qt).
    """

    key = str(name if name is not None else "normal").strip().lower()
    key = key.replace("-", "_").replace(" ", "_")
    key = _BLEND_MODE_ALIASES.get(key, key)
    if key not in BLEND_MODE_ENUM_SUFFIXES:
        raise StylingError(
            f"Unsupported blend_mode: {name!r}. Supported: "
            f"{sorted(BLEND_MODE_ENUM_SUFFIXES)}",
            code="INVALID_PARAMETER",
            details={"value": name, "supported": sorted(BLEND_MODE_ENUM_SUFFIXES)},
        )
    return key, _composition_mode(key)


def _qt_pen_style(name: Any) -> Any:
    """Resolve a dash-pattern name to a Qt ``PenStyle`` value."""

    key = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    attribute = LINE_STYLE_NAMES.get(key)
    if attribute is None:
        raise StylingError(
            f"Unsupported line_style: {name!r}. Supported: "
            f"{sorted(LINE_STYLE_NAMES)}",
            code="INVALID_PARAMETER",
            details={"value": name, "supported": sorted(LINE_STYLE_NAMES)},
        )
    try:
        from qgis.PyQt.QtCore import Qt
    except Exception:
        return None
    pen_style = getattr(Qt, attribute, None)
    if pen_style is None:
        enum = getattr(Qt, "PenStyle", None)
        pen_style = getattr(enum, attribute, None) if enum is not None else None
    return pen_style


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    text = str(color).strip().removeprefix("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) not in (6, 8) or any(c not in "0123456789abcdefABCDEF" for c in text):
        raise StylingError(f"Invalid hex color: {color}", code="INVALID_COLOR")
    text = text[-6:]  # Qt #AARRGGBB
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError as exc:
        raise StylingError(f"Invalid hex color: {color}", code="INVALID_COLOR") from exc


def rgb_to_hex(rgb: Sequence[float]) -> str:
    values = [max(0, min(255, int(round(v)))) for v in rgb[:3]]
    return "#{:02X}{:02X}{:02X}".format(*values)


def _rgb_to_lab(rgb: Sequence[float]) -> tuple[float, float, float]:
    """sRGB to CIELAB using a D65 reference white."""
    def linear(v):
        v /= 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    def f(t):
        return t ** (1 / 3) if t > (6 / 29) ** 3 else t / (3 * (6 / 29) ** 2) + 4 / 29

    r, g, b = map(linear, rgb)
    x = f((0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047)
    y = f(0.2126729 * r + 0.7151522 * g + 0.072175 * b)
    z = f((0.0193339 * r + 0.119192 * g + 0.9503041 * b) / 1.08883)
    return 116 * y - 16, 500 * (x - y), 200 * (y - z)


def _lab_to_rgb(lab: Sequence[float]) -> tuple[float, float, float]:
    def inverse(t):
        return t ** 3 if t > 6 / 29 else 3 * (6 / 29) ** 2 * (t - 4 / 29)

    def encode(v):
        return 255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)

    lightness, a, b = lab
    fy = (lightness + 16) / 116
    x, y, z = 0.95047 * inverse(fy + a / 500), inverse(fy), 1.08883 * inverse(fy - b / 200)
    return (
        encode(3.2404542 * x - 1.5371385 * y - 0.4985314 * z),
        encode(-0.969266 * x + 1.8760108 * y + 0.041556 * z),
        encode(0.0556434 * x - 0.2040259 * y + 1.0572252 * z),
    )


def interpolate_palette(colors: Sequence[str], count: int, *, space: str = "rgb") -> list[str]:
    """Sample ordered stops, retaining Qt alpha and exact anchor colors."""
    from .color_spaces import mix_oklch, to_oklch

    if space not in ("rgb", "cielab", "oklch"):
        raise StylingError("color_space must be rgb, cielab or oklch", code="INVALID_PARAMETER")
    if type(count) is not int or count <= 0:
        raise StylingError("count must be positive", code="INVALID_PARAMETER")
    rgb = [hex_to_rgb(c) for c in colors]
    if not rgb:
        raise StylingError("Palette is empty", code="INVALID_PALETTE")
    raw = [str(c).strip().removeprefix("#") for c in colors]
    alpha = [int(c[:2], 16) if len(c) == 8 else 255 for c in raw]
    convert = {"rgb": tuple, "cielab": _rgb_to_lab, "oklch": to_oklch}[space]
    palette = list(map(convert, rgb))
    result = []
    for index in range(count):
        position = (index * (len(rgb) - 1) / (count - 1) if count > 1 else len(rgb) // 2)
        i = int(position)
        t = position - i
        if not t:
            result.append("#" + raw[i].upper() if len(raw[i]) == 8 else rgb_to_hex(rgb[i]))
            continue
        left, right = palette[i:i+2]
        if space == "oklch":
            mixed = mix_oklch(left, right, t)
        else:
            mixed = [a * (1-t) + b * t for a, b in zip(left, right)]
            if space == "cielab":
                mixed = _lab_to_rgb(mixed)
        color = rgb_to_hex(mixed)
        if alpha[i] != 255 or alpha[i+1] != 255:
            opacity = round(alpha[i] * (1-t) + alpha[i+1] * t)
            color = f"#{opacity:02X}" + color[1:]
        result.append(color)
    return result


def _ordered_colors(palette, count, space, *, discrete=False):
    kind = palette.kind.lower()
    if kind in ("categorical", "qualitative", "nominal"):
        raise StylingError("Use categorized or paletted for nominal colors", code="INVALID_PALETTE")
    colors = palette.colors
    cyclic = kind in ("cyclic", "circular")
    if cyclic and colors and colors[0] != colors[-1]:
        colors = (*colors, colors[0])
    # Discrete angular classes must not repeat the first class at the seam.
    return interpolate_palette(colors, count + int(cyclic and discrete), space=space)[:count]


def categorical_colors(colors: Sequence[str], count: int) -> list[str]:
    """Cycle palette colors for categories (never interpolate categorical ramps)."""

    if count <= 0:
        raise StylingError("count must be positive", code="INVALID_PARAMETER")
    if not colors:
        raise StylingError("Palette is empty", code="INVALID_PALETTE")
    return [str(colors[i % len(colors)]) for i in range(count)]


def _finite(values: Iterable[Any]) -> list[float]:
    result: list[float] = []
    for value in values:
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            result.append(number)
    return result


def _dedupe_breaks(breaks: Iterable[float], last: float) -> list[float]:
    ordered: list[float] = []
    for value in breaks:
        number = float(value)
        if not ordered or number > ordered[-1] + 1e-12:
            ordered.append(number)
    if not ordered:
        ordered = [0.0, float(last)]
    elif len(ordered) < 2:
        ordered = [ordered[0], float(last) if float(last) > ordered[0] else ordered[0] + 1.0]
    return ordered

def quantile_breaks(values: Sequence[float], classes: int) -> list[float]:
    data = sorted(_finite(values))
    if not data:
        raise StylingError("No finite values to classify", code="EMPTY_CLASSIFICATION")
    classes = max(1, int(classes))
    breaks = [data[0]]
    for index in range(1, classes):
        position = (len(data) - 1) * index / classes
        lower = int(math.floor(position))
        upper = min(len(data) - 1, lower + 1)
        fraction = position - lower
        breaks.append(data[lower] * (1 - fraction) + data[upper] * fraction)
    breaks.append(data[-1])
    return _dedupe_breaks(breaks, data[-1])


def equal_interval_breaks(values: Sequence[float], classes: int) -> list[float]:
    data = _finite(values)
    if not data:
        raise StylingError("No finite values to classify", code="EMPTY_CLASSIFICATION")
    minimum, maximum = min(data), max(data)
    classes = max(1, int(classes))
    if minimum == maximum:
        return [minimum, maximum]
    step = (maximum - minimum) / classes
    return [minimum + step * i for i in range(classes)] + [maximum]


def pretty_breaks(values: Sequence[float], classes: int) -> list[float]:
    """Round data-driven breaks to human-friendly 1/2/2.5/5 x 10^k steps."""

    data = _finite(values)
    if not data:
        raise StylingError("No finite values to classify", code="EMPTY_CLASSIFICATION")
    minimum, maximum = min(data), max(data)
    if minimum == maximum:
        return [minimum, maximum]
    classes = max(1, int(classes))
    raw_step = (maximum - minimum) / classes
    magnitude = 10 ** math.floor(math.log10(raw_step))
    step = magnitude
    for multiplier in (1.0, 2.0, 2.5, 5.0, 10.0):
        candidate = multiplier * magnitude
        if candidate >= raw_step:
            step = candidate
            break
    start = math.floor(minimum / step) * step
    breaks = [start]
    while breaks[-1] < maximum and len(breaks) <= classes + 2:
        breaks.append(breaks[-1] + step)
    breaks[-1] = max(breaks[-1], maximum)
    if breaks[0] > minimum:
        breaks.insert(0, minimum)
    rounded = []
    for value in breaks:
        if abs(value) >= 100:
            rounded.append(round(value, 1))
        elif abs(value) >= 1:
            rounded.append(round(value, 2))
        else:
            rounded.append(round(value, 4))
    return _dedupe_breaks(rounded, rounded[-1])


def jenks_breaks(values: Sequence[float], classes: int) -> list[float]:
    """Fisher-Jenks natural breaks using dynamic programming.

    The DP is genuinely quadratic in the number of samples, so large layers are
    deterministically down-sampled to 1200 observations.  This keeps the worker
    responsive while preserving the natural-break structure of the data.
    """

    data = sorted(_finite(values))
    if not data:
        raise StylingError("No finite values to classify", code="EMPTY_CLASSIFICATION")
    classes = max(1, int(classes))
    if classes < 2 or len(data) < 3:
        return _dedupe_breaks(data, data[-1])
    sample = _downsample(data, 1200)
    n = len(sample)
    classes = min(classes, max(2, n // 2))
    if n >= 64:
        try:
            import numpy as np
        except ImportError:
            pass
        else:
            return _jenks_numpy(sample, classes, np)
    # cost[j][k] = minimum within-class variance for first j items in k classes
    cost = [[math.inf] * (classes + 1) for _ in range(n + 1)]
    split = [[0] * (classes + 1) for _ in range(n + 1)]
    prefix = [0.0] * (n + 1)
    prefix_sq = [0.0] * (n + 1)
    for i, value in enumerate(sample, start=1):
        prefix[i] = prefix[i - 1] + value
        prefix_sq[i] = prefix_sq[i - 1] + value * value
    for k in range(1, classes + 1):
        cost[1][k] = 0.0
        split[1][k] = 1
    for j in range(2, n + 1):
        cost[j][1] = _segment_cost(prefix, prefix_sq, 1, j)
        for k in range(2, classes + 1):
            best = math.inf
            best_at = 1
            for i in range(1, j):
                candidate = cost[i][k - 1] + _segment_cost(prefix, prefix_sq, i + 1, j)
                if candidate < best:
                    best = candidate
                    best_at = i + 1
            cost[j][k] = best
            split[j][k] = best_at
    boundaries = [sample[-1]]
    j = n
    for k in range(classes, 1, -1):
        start = split[j][k]
        boundaries.append(sample[max(0, start - 2)])
        j = start - 1
    boundaries.append(sample[0])
    return _dedupe_breaks(sorted(set(boundaries)), sample[-1])


def _jenks_numpy(sample, classes, np):
    """Evaluate all candidate partitions per end index in one array operation."""
    n = len(sample)
    # Shift the values to limit cancellation in sums of squares.
    values = np.asarray(sample, dtype=np.float64) - sample[n // 2]
    prefix = np.r_[0.0, values.cumsum()]
    squares = np.r_[0.0, (values * values).cumsum()]
    costs = np.full((n + 1, classes + 1), np.inf)
    costs[0, 0] = 0.0
    split = np.zeros((n + 1, classes), dtype=np.int32)
    lengths = np.arange(n, 0, -1)
    for end in range(1, n + 1):
        totals = prefix[end] - prefix[:end]
        variance = squares[end] - squares[:end] - totals * totals / lengths[-end:]
        choices = costs[:end, :-1] + np.maximum(0.0, variance)[:, None]
        split[end] = choices.argmin(axis=0)
        costs[end, 1:] = choices.min(axis=0)
    boundaries = [sample[0], sample[-1]]
    end = n
    for k in range(classes - 1, 0, -1):
        end = int(split[end, k])
        boundaries.append(sample[end - 1])
    return _dedupe_breaks(sorted(set(boundaries)), sample[-1])


def _downsample(sorted_values: Sequence[float], limit: int) -> list[float]:
    if len(sorted_values) <= limit:
        return list(sorted_values)
    return [sorted_values[index * (len(sorted_values) - 1) // (limit - 1)] for index in range(limit)]


def _segment_cost(prefix: Sequence[float], prefix_sq: Sequence[float], start: int, end: int) -> float:
    count = end - start + 1
    if count <= 0:
        return 0.0
    total = prefix[end] - prefix[start - 1]
    total_sq = prefix_sq[end] - prefix_sq[start - 1]
    return max(0.0, total_sq - (total * total) / count)


def custom_breaks(values: Sequence[float], breaks: Sequence[float]) -> list[float]:
    ordered = sorted({float(b) for b in _finite(breaks)})
    if len(ordered) < 2:
        raise StylingError(
            "custom breaks need at least two finite values",
            code="INVALID_BREAKS",
            details={"breaks": list(breaks)},
        )
    return ordered


def compute_breaks(
    values: Sequence[float],
    mode: str = "jenks",
    classes: int = DEFAULT_CLASSES,
    *,
    breaks: Sequence[float] | None = None,
) -> list[float]:
    normalised = str(mode or "jenks").strip().lower()
    if normalised in {"jenks", "natural_breaks", "natural"}:
        return jenks_breaks(values, classes)
    if normalised in {"equal_interval", "equal", "equalinterval"}:
        return equal_interval_breaks(values, classes)
    if normalised in {"quantile", "quantiles"}:
        return quantile_breaks(values, classes)
    if normalised in {"pretty", "pretty_breaks"}:
        return pretty_breaks(values, classes)
    if normalised in {"custom", "manual"}:
        if not breaks:
            raise StylingError("custom classification requires breaks", code="INVALID_BREAKS")
        return custom_breaks(values, breaks)
    raise StylingError(
        f"Unsupported graduated mode: {mode}",
        code="INVALID_CLASSIFICATION_MODE",
        details={"supported": list(GRADUATED_MODES)},
    )


def format_number(value: float) -> str:
    if value is None or not math.isfinite(float(value)):
        return "-"
    number = float(value)
    if abs(number) >= 1000:
        return f"{number:,.0f}"
    if abs(number) >= 10:
        return f"{number:.1f}".rstrip("0").rstrip(".")
    return f"{number:.2f}".rstrip("0").rstrip(".")


def break_labels(breaks: Sequence[float]) -> list[str]:
    return [
        f"{format_number(lower)} - {format_number(upper)}"
        for lower, upper in zip(breaks, breaks[1:])
    ]


def platform_key(platform: str | None = None) -> str:
    """Map a ``sys.platform``-style string to a CJK candidate table key."""

    key = platform or sys.platform
    if key.startswith("win"):
        return "win32"
    if key.startswith("darwin"):
        return "darwin"
    return "linux"


def resolve_font_family(available: Iterable[str], platform: str | None = None) -> str:
    """Pick the first installed CJK family from the runtime fallback chain."""

    names = {str(name) for name in available}
    for candidate in CJK_FONT_CANDIDATES[platform_key(platform)]:
        if candidate in names:
            return candidate
    return ""


def default_cjk_family(platform: str | None = None) -> str:
    """Family to request when nothing CJK is installed (keeps labels readable)."""

    return DEFAULT_CJK_FAMILIES[platform_key(platform)]


def font_directories(platform: str | None = None) -> list[Path]:
    """Return the platform's conventional font directories."""

    key = platform or sys.platform
    if key.startswith("win"):
        windir = os.environ.get("WINDIR", r"C:\Windows")
        return [Path(windir) / "Fonts"]
    if key.startswith("darwin"):
        return [
            Path("/System/Library/Fonts"),
            Path("/System/Library/Fonts/Supplemental"),
            Path("/Library/Fonts"),
            Path.home() / "Library/Fonts",
            Path("/Library/Fonts/Microsoft"),
        ]
    return [
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".fonts",
        Path.home() / ".local/share/fonts",
    ]


def _is_cjk_font_filename(name: str) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in CJK_FONT_TOKENS)


def font_file_candidates(
    platform: str | None = None,
    directories: Iterable[Path | str] | None = None,
) -> list[Path]:
    """Return existing CJK font files for *platform*.

    ``directories`` overrides the platform defaults (handy for tests).  On
    POSIX the trees are walked recursively and matched by lowercase suffix
    (``.ttf``/``.ttc``/``.otf``) plus a CJK filename token, so OpenType and
    uppercase-extension fonts are not skipped.

    Pass a proper ``platform`` value (``"darwin"``/``"linux"``) rather than
    relying on the host when searching synthetic directories.
    """

    key = platform or sys.platform
    if directories is not None:
        search_dirs = [Path(directory) for directory in directories]
    else:
        search_dirs = font_directories(key)
    files: list[Path] = []
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for filenames in CJK_FONT_FILES.values():
            for filename in filenames:
                candidate = directory / filename
                if candidate.is_file():
                    files.append(candidate)
        if key.startswith("win"):
            continue
        try:
            for dirpath, _dirnames, filenames in os.walk(directory):
                for filename in filenames:
                    suffix = os.path.splitext(filename)[1].lower()
                    if suffix not in CJK_FONT_SUFFIXES:
                        continue
                    if not _is_cjk_font_filename(filename):
                        continue
                    files.append(Path(dirpath) / filename)
        except OSError:
            continue
    deduped: list[Path] = []
    seen: set[str] = set()
    for path in files:
        text = os.path.normcase(str(path))
        if text not in seen:
            seen.add(text)
            deduped.append(path)
    return deduped


def fc_list_cjk_fonts(timeout: float = 2.0) -> dict[str, list[str]]:
    """Best-effort fontconfig lookup used only when Qt reports no families.

    The call is bounded by *timeout*, never raises and never writes to the
    worker protocol channel.  Returns ``{"families": [...], "files": [...]}``.
    """

    result: dict[str, list[str]] = {"families": [], "files": []}
    if sys.platform.startswith("win"):
        return result
    try:
        import subprocess

        completed = subprocess.run(
            ["fc-list", "-f", "%{family}|%{file}\n", ":lang=zh"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return result
    except Exception:  # pragma: no cover - defensive for exotic environments
        return result
    for line in (completed.stdout or "").splitlines():
        text = line.strip()
        if not text:
            continue
        if "|" in text:
            family_part, _, file_part = text.partition("|")
        else:
            family_part, _, file_part = text.partition(":")
        path_text = file_part.strip()
        if path_text.startswith("file="):
            path_text = path_text[5:].strip()
        if path_text and Path(path_text).suffix.lower() in CJK_FONT_SUFFIXES:
            if path_text not in result["files"]:
                result["files"].append(path_text)
        for family in family_part.split(","):
            family = family.strip()
            if family and family not in result["families"]:
                result["families"].append(family)
    return result



def resolve_palette(spec: Any, library: PresetLibrary) -> Palette:
    """Accept a palette name, ``{"palette": name}`` or an explicit color list."""

    if isinstance(spec, Mapping):
        if spec.get("colors"):
            return Palette(
                name=str(spec.get("name") or "custom"),
                colors=tuple(str(c) for c in spec["colors"]),
                label=str(spec.get("label") or "custom"),
                kind=str(spec.get("kind") or "sequential"),
            )
        spec = spec.get("palette") or spec.get("name")
    if isinstance(spec, (list, tuple)):
        if len(spec) < 2:
            raise StylingError(
                "Custom palette needs at least two colors", code="INVALID_PALETTE"
            )
        return Palette(
            name="custom", colors=tuple(str(c) for c in spec), label="custom"
        )
    name = str(spec or DEFAULT_PALETTE)
    try:
        return library.palette(name)
    except PresetError as exc:
        raise StylingError(str(exc), code=exc.code, details=exc.details) from exc


# ---------------------------------------------------------------------------
# PyQGIS font + symbol helpers
# ---------------------------------------------------------------------------
def _qcolor(value: str):
    from qgis.PyQt.QtGui import QColor

    if value is None:
        return QColor("#000000")
    if isinstance(value, QColor):
        return QColor(value)
    text = str(value).strip()
    if text.lower() in {"transparent", "none"}:
        return QColor(0, 0, 0, 0)
    color = QColor(text)
    if not color.isValid():
        raise StylingError(f"Invalid color: {value}", code="INVALID_COLOR")
    return color


def _font_database_families(database=None) -> list[str]:
    """Read font families from Qt5/Qt6 bindings safely.

    Qt5 exposes ``QFontDatabase.families()`` on an instance, while Qt6 bindings
    expose it only as a static method (and refuse instantiation).  The helper
    tries the instance first and falls back to the class.
    """

    from qgis.PyQt.QtGui import QFontDatabase

    sources = []
    if database is not None:
        sources.append(database)
    else:
        try:
            sources.append(QFontDatabase())
        except (TypeError, AttributeError):
            pass
    sources.append(QFontDatabase)
    for source in sources:
        getter = getattr(source, "families", None)
        if getter is None:
            continue
        try:
            return [str(name) for name in getter()]
        except (TypeError, AttributeError):
            continue
    return []


def ensure_cjk_fonts() -> dict[str, Any]:
    """Register CJK font files with Qt and report the resolved family.

    PIT-001/ISSUE-006: a headless ``QgsApplication`` exposes an empty
    ``QFontDatabase`` on this Windows build.  We explicitly add the font files
    shipped with Windows (or the platform equivalents) so layout labels and map
    labeling resolve a real CJK family instead of painting tofu boxes.
    """

    from qgis.PyQt.QtGui import QFontDatabase

    try:
        database = QFontDatabase()
    except (TypeError, AttributeError):
        database = None
    add_font = getattr(database, "addApplicationFont", None)
    if add_font is None:
        add_font = getattr(QFontDatabase, "addApplicationFont", None)
    families = _font_database_families(database)
    loaded: list[str] = []

    def register(path: str) -> None:
        if add_font is None:
            return
        try:
            identifier = add_font(str(path))
        except (TypeError, AttributeError, RuntimeError, OSError):
            identifier = -1
        if identifier >= 0 and str(path) not in loaded:
            loaded.append(str(path))

    if resolve_font_family(families) == "":
        for path in font_file_candidates():
            register(str(path))
        families = _font_database_families(database)
    if resolve_font_family(families) == "":
        # Qt may not index system fonts in a minimal container; ask fontconfig
        # (POSIX only, bounded, never raises) as a last resort.
        discovered = fc_list_cjk_fonts()
        for path in discovered.get("files", []):
            register(path)
        if loaded:
            families = _font_database_families(database)
        if resolve_font_family(families) == "" and discovered.get("families"):
            families = list(dict.fromkeys([*families, *discovered["families"]]))
    # Offscreen Qt can serialize Arial in a QPT while silently painting CJK
    # glyphs in the PDF. Register both weights before reading layouts.
    if sys.platform == "win32" and "Arial" not in families:
        directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for filename in ("arial.ttf", "arialbd.ttf"):
            path = directory / filename
            if path.is_file():
                register(str(path))
        families = list(dict.fromkeys([*families, *_font_database_families(database)]))
    family = resolve_font_family(families)
    return {
        "family": family,
        "available": bool(family),
        "families": families,
        "registered_fonts": loaded,
        "font_count": len(families),
    }


from contextvars import ContextVar

layout_family = ContextVar("layout_family", default=None)


def cjk_font(size_pt: float, *, bold: bool = False, family: str | None = None):
    from qgis.PyQt.QtGui import QFont

    resolved = family or layout_family.get() or ensure_cjk_fonts().get("family") or default_cjk_family()
    font = QFont(resolved)
    font.setPointSizeF(max(1.0, float(size_pt)))
    font.setBold(bool(bold))
    return font


def _symbol_for(
    layer,
    color: str,
    *,
    stroke: str | None = None,
    size: float | None = None,
    stroke_width: float | None = None,
    line_style: str | None = None,
):
    from qgis.core import QgsSymbol

    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
    if symbol is None:
        raise StylingError(
            "Could not create a default symbol for this geometry type",
            code="SYMBOL_ERROR",
        )
    symbol.setColor(_qcolor(color))
    if size is not None:
        for setter in ("setWidth", "setSize"):
            method = getattr(symbol, setter, None)
            if method is None:
                continue
            try:
                method(float(size))
                break
            except Exception:
                continue
    if symbol.symbolLayerCount():
        symbol_layer = symbol.symbolLayer(0)
        resolved_stroke_width = float(stroke_width) if stroke_width is not None else 0.2
        for setter, value in (
            ("setStrokeColor", stroke or "#333333"),
            ("setStrokeWidth", resolved_stroke_width),
            ("setWidth", float(stroke_width) if stroke_width is not None else size),
        ):
            if value is None:
                continue
            method = getattr(symbol_layer, setter, None)
            if method is None:
                continue
            try:
                method(_qcolor(value) if setter.endswith("Color") else float(value))
            except Exception:
                pass
        if line_style is not None:
            _apply_line_style(symbol, line_style)
    elif line_style is not None:
        # Validate the name even for symbols with no configurable layers.
        _qt_pen_style(line_style)
    return symbol


def _apply_line_style(symbol, line_style: str) -> None:
    """Apply a Qt dash pattern to polygon outlines or line symbols."""

    pen_style = _qt_pen_style(line_style)
    if pen_style is None:
        return
    for index in range(symbol.symbolLayerCount()):
        symbol_layer = symbol.symbolLayer(index)
        for setter_name in ("setStrokeStyle", "setPenStyle"):
            setter = getattr(symbol_layer, setter_name, None)
            if setter is None:
                continue
            try:
                setter(pen_style)
                break
            except Exception:
                continue


def normalize_paletted_classes(
    classes_spec: Any,
    palette_colors: Sequence[str],
) -> list[dict[str, Any]]:
    """Normalize explicit paletted raster class definitions.

    Accepts either a list of ``{value, color?, label?}`` dicts (or ``[value,
    color, label]`` sequences), or a dict mapping pixel values to labels or
    ``{color?, label?}`` objects.  Missing colors cycle cleanly across
    ``palette_colors``.
    """

    raw_entries: list[tuple[float | int, str | None, str | None]] = []
    if isinstance(classes_spec, Mapping):
        for raw_val, entry in classes_spec.items():
            try:
                num = int(raw_val) if str(raw_val).lstrip("-").isdigit() else float(raw_val)
            except (TypeError, ValueError) as exc:
                raise StylingError(
                    f"Paletted class key must be numeric: {raw_val!r}",
                    code="INVALID_PARAMETER",
                ) from exc
            if isinstance(entry, Mapping):
                raw_entries.append((num, entry.get("color"), entry.get("label")))
            else:
                raw_entries.append((num, None, None if entry is None else str(entry)))
    elif isinstance(classes_spec, Sequence) and not isinstance(classes_spec, (str, bytes)):
        for item in classes_spec:
            if isinstance(item, Mapping):
                if item.get("value") is None:
                    raise StylingError(
                        "Each paletted class entry requires a 'value'",
                        code="INVALID_PARAMETER",
                    )
                raw_val = item["value"]
                num = int(raw_val) if isinstance(raw_val, bool) or str(raw_val).lstrip("-").isdigit() else float(raw_val)
                raw_entries.append(
                    (
                        int(raw_val) if isinstance(raw_val, int) and not isinstance(raw_val, bool) else num,
                        item.get("color"),
                        item.get("label"),
                    )
                )
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) >= 2:
                raw_val = item[0]
                num = int(raw_val) if str(raw_val).lstrip("-").isdigit() else float(raw_val)
                color = None if item[1] is None else str(item[1])
                label = str(item[2]) if len(item) >= 3 and item[2] is not None else None
                raw_entries.append((num, color, label))
            else:
                raise StylingError(
                    f"Invalid paletted class definition: {item!r}",
                    code="INVALID_PARAMETER",
                )
    else:
        raise StylingError(
            "paletted styling requires 'classes' as a list or object",
            code="INVALID_PARAMETER",
        )

    if not raw_entries:
        raise StylingError(
            "paletted 'classes' must not be empty",
            code="EMPTY_CLASSIFICATION",
        )

    assigned_colors = categorical_colors(palette_colors, len(raw_entries))
    normalized: list[dict[str, Any]] = []
    for index, (val, color, label) in enumerate(raw_entries):
        resolved_color = str(color or assigned_colors[index])
        hex_to_rgb(resolved_color)  # validate hex early
        normalized.append(
            {
                "value": val,
                "color": resolved_color,
                "label": str(label) if label not in (None, "") else str(val),
            }
        )
    return normalized


def _field_values(layer, field: str) -> list[float]:
    index = layer.fields().indexOf(field)
    if index < 0:
        raise StylingError(
            f"Field '{field}' does not exist in layer '{layer.name()}'",
            code="UNKNOWN_FIELD",
            details={"available": [f.name() for f in layer.fields()]},
        )
    values = _finite(feature[index] for feature in layer.getFeatures())
    if not values:
        raise StylingError(
            f"Field '{field}' has no numeric values",
            code="EMPTY_CLASSIFICATION",
            details={"field": field},
        )
    return values


def _gradient_ramp(colors: Sequence[str]):
    from qgis.core import QgsGradientColorRamp, QgsGradientStop

    sampled = interpolate_palette(colors, max(2, len(colors)))
    ramp = QgsGradientColorRamp(_qcolor(sampled[0]), _qcolor(sampled[-1]))
    if len(sampled) > 2:
        stops = [
            QgsGradientStop(index / (len(sampled) - 1), _qcolor(color))
            for index, color in enumerate(sampled[1:-1], start=1)
        ]
        ramp.setStops(stops)
    return ramp

# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------
def _apply_single(layer, style: Mapping[str, Any], library: PresetLibrary) -> dict[str, Any]:
    from qgis.core import QgsSingleSymbolRenderer

    color = style.get("color")
    if not color:
        palette = resolve_palette(style.get("palette") or DEFAULT_PALETTE, library)
        color = palette.colors[0]
    stroke_width = style.get("stroke_width", style.get("width"))
    symbol = _symbol_for(
        layer,
        str(color),
        stroke=style.get("stroke_color"),
        size=style.get("size"),
        stroke_width=stroke_width,
        line_style=style.get("line_style"),
    )
    report = {"renderer": "single", "color": str(color)}
    labels = style.get("labels")
    shape = style.get("marker_shape")
    if shape is None and isinstance(labels, Mapping) and labels.get("role") == "peak" and int(layer.geometryType()) == 0:
        shape = "triangle"
    if shape is not None:
        from qgis.core import QgsSimpleMarkerSymbolLayer

        names = {"triangle": QgsSimpleMarkerSymbolLayer.Triangle, "circle": QgsSimpleMarkerSymbolLayer.Circle,
                 "square": QgsSimpleMarkerSymbolLayer.Square, "diamond": QgsSimpleMarkerSymbolLayer.Diamond}
        if int(layer.geometryType()) != 0 or str(shape) not in names:
            raise StylingError("marker_shape needs points and triangle, circle, square or diamond",
                               code="INVALID_PARAMETER")
        symbol.symbolLayer(0).setShape(names[shape])
        report["marker_shape"] = shape
    if "casing_mm" in style:
        casing = style["casing_mm"]
        if (int(layer.geometryType()) != 1 or type(casing) not in (int, float)
                or not math.isfinite(casing) or casing <= 0):
            raise StylingError("casing_mm requires a positive line casing width", code="INVALID_PARAMETER")
        inner = symbol.symbolLayer(0).clone()
        outer = symbol.symbolLayer(0)
        outer.setColor(_qcolor(style.get("casing_color", "#ffffff")))
        outer.setWidth(inner.width() + 2 * casing)
        symbol.appendSymbolLayer(inner)
        report["casing_mm"] = casing
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return report


def _apply_categorized(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRendererCategory

    field = str(style.get("field") or "").strip()
    if not field:
        raise StylingError(
            "categorized styling requires a field", code="INVALID_PARAMETER"
        )
    index = layer.fields().indexOf(field)
    if index < 0:
        raise StylingError(
            f"Field '{field}' does not exist in layer '{layer.name()}'",
            code="UNKNOWN_FIELD",
            details={"available": [f.name() for f in layer.fields()]},
        )
    explicit = style.get("categories")
    entries: list[tuple[str, str]] = []
    if isinstance(explicit, Mapping):
        entries = [(str(key), str(value)) for key, value in explicit.items()]
    elif isinstance(explicit, list):
        for item in explicit:
            if not isinstance(item, Mapping) or item.get("color") is None:
                continue
            entries.append((str(item.get("value")), str(item["color"])))
    else:
        values = sorted({str(v) for v in layer.uniqueValues(index) if v is not None})
        if not values:
            raise StylingError(
                f"Field '{field}' has no distinct values",
                code="EMPTY_CLASSIFICATION",
                details={"field": field},
            )
        palette = resolve_palette(style.get("palette") or DEFAULT_PALETTE, library)
        entries = list(zip(values, categorical_colors(palette.colors, len(values))))
    stroke_width = style.get("stroke_width", style.get("width"))
    categories = []
    for value, color in entries:
        symbol = _symbol_for(
            layer,
            color,
            stroke=style.get("stroke_color"),
            size=style.get("size"),
            stroke_width=stroke_width,
            line_style=style.get("line_style"),
        )
        categories.append(QgsRendererCategory(value, symbol, value))
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, categories))
    return {
        "renderer": "categorized",
        "field": field,
        "categories": [{"value": value, "color": color} for value, color in entries],
    }


def _apply_graduated(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsGraduatedSymbolRenderer, QgsRendererRange

    field = str(style.get("field") or "").strip()
    if not field:
        raise StylingError(
            "graduated styling requires a field", code="INVALID_PARAMETER"
        )
    values = _field_values(layer, field)
    mode = str(style.get("mode") or "jenks").strip().lower()
    classes = max(2, min(int(style.get("classes") or DEFAULT_CLASSES), 32))
    breaks = compute_breaks(values, mode, classes, breaks=style.get("breaks"))
    palette = resolve_palette(style.get("palette") or DEFAULT_PALETTE, library)
    colors = _ordered_colors(palette, max(1, len(breaks) - 1),
                                 space=str(style.get("color_space", "cielab")).lower(), discrete=True)
    labels = break_labels(breaks)
    stroke_width = style.get("stroke_width", style.get("width"))
    ranges = []
    for index in range(len(breaks) - 1):
        symbol = _symbol_for(
            layer,
            colors[index],
            stroke=style.get("stroke_color"),
            size=style.get("size"),
            stroke_width=stroke_width,
            line_style=style.get("line_style"),
        )
        ranges.append(
            QgsRendererRange(
                float(breaks[index]), float(breaks[index + 1]), symbol, labels[index]
            )
        )
    renderer = QgsGraduatedSymbolRenderer(field, ranges)
    layer.setRenderer(renderer)
    return {
        "renderer": "graduated",
        "field": field,
        "mode": mode,
        "classes": len(ranges),
        "breaks": [float(b) for b in breaks],
        "labels": labels,
        "palette": palette.name,
        "colors": list(colors),
        "colorblind_friendly": bool(palette.colorblind_friendly),
    }


def _apply_heatmap(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsHeatmapRenderer

    if int(layer.geometryType()) != 0:
        raise StylingError(
            "heatmap renderer requires a point layer",
            code="WRONG_LAYER_TYPE",
            details={"geometry_type": int(layer.geometryType())},
        )
    renderer = QgsHeatmapRenderer()
    palette = resolve_palette(style.get("palette") or "inferno", library)
    space = str(style.get("color_space", "rgb")).lower()
    closed = palette.kind.lower() in ("cyclic", "circular") and palette.colors[0] != palette.colors[-1]
    segments = max(1, len(palette.colors) - 1 + int(closed))
    samples = segments * (1 if space == "rgb" else math.ceil(32 / segments)) + 1
    renderer.setColorRamp(_gradient_ramp(_ordered_colors(palette, samples, space)))
    if style.get("radius") is not None:
        renderer.setRadius(float(style["radius"]))
    if style.get("weight_field"):
        renderer.setWeightExpression(str(style["weight_field"]))
    try:
        from qgis.core import QgsUnitTypes

        mapping = {
            "millimeters": QgsUnitTypes.RenderMillimeters,
            "mm": QgsUnitTypes.RenderMillimeters,
            "pixels": QgsUnitTypes.RenderPixels,
            "map_units": QgsUnitTypes.RenderMapUnits,
            "points": QgsUnitTypes.RenderPoints,
        }
        unit = str(style.get("radius_unit") or "millimeters").lower()
        renderer.setRadiusUnit(mapping.get(unit, QgsUnitTypes.RenderMillimeters))
    except Exception:
        pass
    if style.get("max_value") is not None:
        try:
            renderer.setMaximumValue(float(style["max_value"]))
        except Exception:
            pass
    layer.setRenderer(renderer)
    return {
        "renderer": "heatmap",
        "palette": palette.name,
        "radius": float(renderer.radius()),
        "weight_field": style.get("weight_field"),
    }


def _apply_raster_pseudocolor(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import (
        QgsColorRampShader,
        QgsRasterShader,
        QgsSingleBandPseudoColorRenderer,
    )

    band = int(style.get("band") or 1)
    if band < 1 or band > layer.bandCount():
        raise StylingError(
            f"Band {band} is out of range (layer has {layer.bandCount()} bands)",
            code="INVALID_BAND",
        )
    provider = layer.dataProvider()
    stretch = str(style.get("stretch") or "minmax").strip().lower()
    minimum: float | None = None
    maximum: float | None = None
    if style.get("min_value") is not None and style.get("max_value") is not None:
        minimum = float(style["min_value"])
        maximum = float(style["max_value"])
    elif stretch in {"quantile", "cumulative_cut", "percentile"}:
        try:
            minimum, maximum = provider.cumulativeCut(
                band,
                float(style.get("lower_percentile", 0.02)),
                float(style.get("upper_percentile", 0.98)),
            )
        except Exception:
            minimum = maximum = None
    if minimum is None or maximum is None or not (
        math.isfinite(minimum) and math.isfinite(maximum)
    ):
        stats = provider.bandStatistics(band)
        minimum, maximum = float(stats.minimumValue), float(stats.maximumValue)
    if not (math.isfinite(minimum) and math.isfinite(maximum)):
        raise StylingError(
            "Raster band has no usable min/max statistics",
            code="RASTER_STATISTICS_ERROR",
            details={"band": band},
        )
    if minimum > maximum or (stretch == "log" and not 0 < minimum < maximum):
        raise StylingError("Require min_value < max_value and a positive minimum for log stretch",
                           code="INVALID_PARAMETER")
    if minimum == maximum:
        # A constant raster produces a degenerate shader (GDAL error 5); widen
        # the range slightly so QGIS still renders a valid uniform image.
        minimum -= 0.5
        maximum += 0.5
    palette = resolve_palette(style.get("palette") or "terrain_dem", library)
    classes = max(2, min(int(style.get("classes") or 10), 32))
    discrete = bool(style.get("discrete", False))
    gamma = style.get("gamma")
    if stretch == "log" and (discrete or gamma is not None):
        raise StylingError("Log stretch requires a continuous ramp without gamma",
                           code="INVALID_PARAMETER")
    if gamma is not None and (discrete or isinstance(gamma, bool) or not isinstance(gamma, (int, float))
                              or not math.isfinite(gamma) or not 0.1 <= gamma <= 10):
        raise StylingError("gamma requires a continuous ramp and a number from 0.1 to 10",
                           code="INVALID_PARAMETER")
    space = str(style.get("color_space", "cielab")).lower()
    # QGIS discrete items are upper bounds. Continuous items include both
    # endpoints, so N intervals need N+1 distinct samples.
    colors = _ordered_colors(palette, classes if discrete else classes + 1, space, discrete=discrete)
    shader = QgsColorRampShader(float(minimum), float(maximum))
    shader.setColorRampType(
        QgsColorRampShader.Discrete if discrete else QgsColorRampShader.Interpolated
    )
    step = (maximum - minimum) / classes
    custom_labels = style.get("labels")
    items = []
    for index, color in enumerate(colors):
        val = minimum + step * (index + int(discrete))
        if stretch == "log" and 0 < index < classes:
            val = math.exp(math.log(minimum) + (math.log(maximum) - math.log(minimum)) * index / classes)
        if gamma is not None:
            # Invert the display transfer function to locate stops in source units.
            val = minimum + (maximum - minimum) * (index / classes) ** (1 / gamma)
        if index == len(colors) - 1:
            val = maximum
        text = f"{val:.6g}" if stretch == "log" else format_number(val)
        if isinstance(custom_labels, Mapping):
            text = str(custom_labels.get(str(index), custom_labels.get(index, text)))
        elif isinstance(custom_labels, Sequence) and not isinstance(custom_labels, (str, bytes)) and index < len(custom_labels):
            text = str(custom_labels[index])
        items.append(QgsColorRampShader.ColorRampItem(val, _qcolor(color), text))
    shader.setColorRampItemList(items)
    extend = style.get("extend", "neither")
    if extend not in ("neither", "min", "max", "both"):
        raise StylingError("extend must be neither, min, max or both", code="INVALID_PARAMETER")
    orientation = style.get("colorbar")
    if orientation is None and (extend != "neither" or stretch == "log"):
        orientation = "vertical"
    if orientation is not None:
        if discrete or orientation not in ("horizontal", "vertical"):
            raise StylingError("colorbar requires horizontal or vertical and a continuous ramp",
                               code="INVALID_PARAMETER")
        from qgis.PyQt.QtCore import Qt
        from qgis.core import QgsColorRampLegendNodeSettings

        settings = QgsColorRampLegendNodeSettings()
        settings.setUseContinuousLegend(True)
        settings.setOrientation(Qt.Horizontal if orientation == "horizontal" else Qt.Vertical)
        settings.setDirection(QgsColorRampLegendNodeSettings.MinimumToMaximum)
        low_arrow, high_arrow = ("← ", " →") if orientation == "horizontal" else ("↓ ", " ↑")
        low = (low_arrow if extend in ("min", "both") else "") + items[0].label
        high = items[-1].label + (high_arrow if extend in ("max", "both") else "")
        settings.setMinimumLabel(low)
        settings.setMaximumLabel(high)
        settings.setSuffix(str(style.get("unit_suffix", "")))
        shader.setLegendSettings(settings)
        # The log legend axis represents equal ratios. Its source ramp is
        # uniformly sampled even though the raster shader uses geometric stops.
        shader.setSourceColorRamp(_gradient_ramp(colors) if stretch == "log" else shader.createColorRamp())
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(shader)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), band, raster_shader)
    renderer.setClassificationMin(minimum)
    renderer.setClassificationMax(maximum)
    layer.setRenderer(renderer)
    return {
        "renderer": "singleband_pseudocolor",
        "band": band,
        "minimum": minimum,
        "maximum": maximum,
        "stretch": stretch,
        "gamma": gamma,
        "color_space": space,
        "colorbar": orientation,
        "extend": extend,
        "palette": palette.name,
        "classes": classes,
        "discrete": discrete,
    }


def _apply_raster_paletted(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    from qgis.core import QgsPalettedRasterRenderer

    band = int(style.get("band") or 1)
    if band < 1 or band > layer.bandCount():
        raise StylingError(
            f"Band {band} is out of range (layer has {layer.bandCount()} bands)",
            code="INVALID_BAND",
        )
    palette = resolve_palette(style.get("palette") or "okabe_ito", library)
    normalized = normalize_paletted_classes(style.get("classes"), palette.colors)
    qgs_classes = [
        QgsPalettedRasterRenderer.Class(
            entry["value"], _qcolor(entry["color"]), entry["label"]
        )
        for entry in normalized
    ]
    renderer = QgsPalettedRasterRenderer(layer.dataProvider(), band, qgs_classes)
    layer.setRenderer(renderer)
    return {
        "renderer": "paletted",
        "band": band,
        "palette": palette.name,
        "classes": normalized,
    }


def apply_layer_compositing(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Apply optional ``opacity`` / ``blend_mode`` to a loaded layer.

    Standalone on purpose: ``layout.py`` can call it after loading a ``.qml`` or
    after applying explicit style overrides, and the vector/raster styling
    entry points call it themselves.  Only the configured keys are reported.
    """

    report: dict[str, Any] = {}
    if not isinstance(style, Mapping):
        return report
    opacity_configured = style.get("opacity") is not None
    blend_configured = style.get("blend_mode") is not None
    if not opacity_configured and not blend_configured:
        return report

    if opacity_configured:
        value = normalize_opacity(style.get("opacity"))
        setter = getattr(layer, "setOpacity", None)
        if callable(setter):
            try:
                setter(value)
            except Exception:
                pass
        getter = getattr(layer, "renderer", None)
        renderer = None
        if callable(getter):
            try:
                renderer = getter()
            except Exception:
                renderer = None
        if renderer is not None:
            renderer_setter = getattr(renderer, "setOpacity", None)
            if callable(renderer_setter):
                try:
                    renderer_setter(value)
                except Exception:
                    pass
        report["opacity"] = value

    if blend_configured:
        name, mode = resolve_blend_mode(style.get("blend_mode"))
        if mode is not None:
            setter = getattr(layer, "setBlendMode", None)
            if callable(setter):
                try:
                    setter(mode)
                except Exception:
                    pass
        report["blend_mode"] = name
    return report


def _apply_multiband_rgb(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Map three ordered bands to RGB, including non-byte satellite imagery."""
    from qgis.core import QgsContrastEnhancement, QgsMultiBandColorRenderer

    bands = style.get("bands", [1, 2, 3])
    if (not isinstance(bands, (tuple, list)) or len(bands) != 3
            or any(type(i) is not int or not 1 <= i <= layer.bandCount() for i in bands)):
        raise StylingError("bands must contain three valid 1-based indices", code="INVALID_BAND")
    stretch = style.get("stretch", "minmax")
    if stretch not in ("none", "minmax", "percentile"):
        raise StylingError("stretch must be none, minmax or percentile", code="INVALID_PARAMETER")
    provider = layer.dataProvider()
    renderer = QgsMultiBandColorRenderer(provider, *bands)
    ranges = []
    for channel, band in zip(("Red", "Green", "Blue"), bands):
        if stretch == "none":
            continue
        if stretch == "percentile":
            low, high = provider.cumulativeCut(band, 0.02, 0.98)
        else:
            stats = provider.bandStatistics(band)
            low, high = stats.minimumValue, stats.maximumValue
        if not (math.isfinite(low) and math.isfinite(high) and low <= high):
            raise StylingError("RGB band has invalid statistics", code="RASTER_STATISTICS_ERROR")
        ranges.append([low, high])
        if low == high:
            continue
        enhancement = QgsContrastEnhancement(provider.dataType(band))
        enhancement.setMinimumValue(low)
        enhancement.setMaximumValue(high)
        enhancement.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum)
        getattr(renderer, f"set{channel}ContrastEnhancement")(enhancement)
    layer.setRenderer(renderer)
    return {"renderer": "multiband_rgb", "bands": list(bands), "stretch": stretch, "ranges": ranges}


def _apply_bivariate(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """A 3×3 polygon key with independent boundaries on the two variables."""
    from qgis.core import QgsExpression, QgsFillSymbol, QgsRuleBasedRenderer

    fields = style.get("fields")
    if (int(layer.geometryType()) != 2 or not isinstance(fields, (list, tuple))
            or len(fields) != 2 or fields[0] == fields[1]
            or any(not isinstance(name, str) or layer.fields().indexFromName(name) < 0
                   or not layer.fields().field(name).isNumeric() for name in fields)):
        raise StylingError("bivariate requires two numeric polygon fields", code="INVALID_PARAMETER")
    matrix = style.get("colors", [
        ["#E8E8E8", "#ACD6CF", "#5AC8B7"],
        ["#D4B3D4", "#A0A4C1", "#5698B9"],
        ["#BC80BD", "#856DB0", "#3B4994"],
    ])
    if (not isinstance(matrix, (list, tuple)) or len(matrix) != 3
            or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in matrix)):
        raise StylingError("colors must be a 3×3 matrix", code="INVALID_PARAMETER")
    axes = []
    cuts = {}
    for key, name in zip(("x_cuts", "y_cuts"), fields):
        pair = style.get(key)
        if pair is None:
            pair = quantile_breaks(_field_values(layer, name), 3)[1:-1]
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(type(v) in (int, float) and math.isfinite(v) for v in pair)
                or not pair[0] < pair[1]):
            raise StylingError(f"Provide two increasing numeric {key} for {name}",
                               code="INVALID_BREAKS")
        cuts[key] = list(pair)
        a, b = pair
        col = QgsExpression.quotedColumnRef(name)
        axes.append([
            (f"{col} <= {a}", f"{name} ≤ {a:g}"),
            (f"{col} > {a} AND {col} <= {b}", f"{a:g} < {name} ≤ {b:g}"),
            (f"{col} > {b}", f"{name} > {b:g}"),
        ])
    root = QgsRuleBasedRenderer.Rule(None)
    for row, (y_predicate, y_label) in enumerate(axes[1]):
        for col, (x_predicate, x_label) in enumerate(axes[0]):
            color = _qcolor(str(matrix[row][col]))
            symbol = QgsFillSymbol.createSimple({"color": color.name(), "outline_style": "no"})
            symbol.setColor(color)
            rule = QgsRuleBasedRenderer.Rule(symbol)
            rule.setFilterExpression(f"({x_predicate}) AND ({y_predicate})")
            rule.setLabel(f"{x_label}, {y_label}")
            root.appendChild(rule)
    layer.setRenderer(QgsRuleBasedRenderer(root))
    return {"renderer": "bivariate", "fields": list(fields), "colors": matrix, **cuts}


def _apply_significance(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay an editable pattern on polygons passing a supplied p-value test."""
    from qgis.core import QgsExpression, QgsFillSymbol, QgsRuleBasedRenderer

    field = str(style.get("field") or "")
    if (int(layer.geometryType()) != 2 or layer.fields().indexFromName(field) < 0
            or not layer.fields().field(field).isNumeric()):
        raise StylingError("significance requires a polygon layer and p-value field",
                           code="INVALID_PARAMETER")
    threshold = style.get("threshold", 0.05)
    if type(threshold) not in (float, int) or not 0 < threshold <= 1:
        raise StylingError("threshold must be in (0, 1]", code="INVALID_PARAMETER")
    patterns = {"hatch": "b_diagonal", "cross": "diagonal_x", "dots": "dense7"}
    pattern = str(style.get("pattern", "hatch"))
    if pattern not in patterns:
        raise StylingError("pattern must be hatch, cross or dots", code="INVALID_PARAMETER")
    color = _qcolor(str(style.get("color", "#333333")))
    symbol = QgsFillSymbol.createSimple({
        "color": color.name(), "style": patterns[pattern], "outline_style": "no",
    })
    symbol.setColor(color)
    column = QgsExpression.quotedColumnRef(field)
    expression = f"{column} >= 0 AND {column} < {threshold}"
    root = QgsRuleBasedRenderer.Rule(None)
    rule = QgsRuleBasedRenderer.Rule(symbol)
    rule.setFilterExpression(expression)
    rule.setLabel(str(style.get("label") or f"p < {threshold}"))
    root.appendChild(rule)
    layer.setRenderer(QgsRuleBasedRenderer(root))
    return {"renderer": "significance", "field": field, "threshold": threshold, "pattern": pattern}


def apply_raster_style(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    renderer_type = str(style.get("renderer") or "singleband_pseudocolor").strip().lower()
    if renderer_type in {"singleband_pseudocolor", "pseudocolor", "single"}:
        result = _apply_raster_pseudocolor(layer, style, library)
    elif renderer_type in {"paletted", "palette", "classified", "discrete_classes"}:
        result = _apply_raster_paletted(layer, style, library)
    elif renderer_type in {"multiband_rgb", "rgb"}:
        result = _apply_multiband_rgb(layer, style)
    else:
        raise StylingError(
            f"Unsupported raster renderer: {renderer_type}",
            code="UNSUPPORTED_RENDERER",
            details={"supported": list(RASTER_RENDERER_TYPES)},
        )
    result.update(apply_layer_compositing(layer, style))
    layer.triggerRepaint()
    return result


def apply_vector_style(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    renderer_type = str(style.get("renderer") or style.get("type") or "single").strip().lower()
    if renderer_type in {"single", "single_symbol"}:
        result = _apply_single(layer, style, library)
    elif renderer_type in {"categorized", "category"}:
        result = _apply_categorized(layer, style, library)
    elif renderer_type in {"graduated", "graduation"}:
        result = _apply_graduated(layer, style, library)
    elif renderer_type in {"heatmap", "heat_map"}:
        result = _apply_heatmap(layer, style, library)
    elif renderer_type == "significance":
        result = _apply_significance(layer, style)
    elif renderer_type == "bivariate":
        result = _apply_bivariate(layer, style)
    else:
        raise StylingError(
            f"Unsupported vector renderer: {renderer_type}",
            code="UNSUPPORTED_RENDERER",
            details={"supported": list(VECTOR_RENDERER_TYPES)},
        )
    labels = style.get("labels")
    if isinstance(labels, Mapping) and (labels.get("field") or labels.get("expression") or labels.get("role")):
        result["labeling"] = apply_labeling(layer, style)
    result.update(apply_layer_compositing(layer, style))
    layer.triggerRepaint()
    return result


_GEOGRAPHIC_LABELS = {
    "city": dict(font_size=9, bold=True, priority=10, color="#142437", halo_size=0.65),
    "district": dict(font_size=7, priority=6, color="#273442", halo_size=0.42, min_feature_mm=9),
    "river": dict(font_size=7, priority=7, color="#005387", halo_size=0.45,
                  placement="curved", italic=True, min_feature_mm=14),
    "tributary": dict(font_size=6.5, priority=5, color="#195e84", halo_size=0.35,
                      placement="curved", min_feature_mm=12, line_side="either", distance_mm=.55),
    "peak": dict(font_size=6.5, priority=4, color="#573b23", halo_size=0.42, distance_mm=1.3),
}


def _geographic_labels(layer, labels):
    role = labels["role"]
    if not isinstance(role, str) or role not in _GEOGRAPHIC_LABELS:
        raise StylingError("Unknown geographic label role", code="INVALID_PARAMETER")
    placement = {0: "around_point", 1: "curved", 2: "horizontal"}.get(int(layer.geometryType()))
    resolved = {"placement": placement, **_GEOGRAPHIC_LABELS[role], **labels}
    if not resolved.get("field") and not resolved.get("expression"):
        fields = {name.casefold(): name for name in layer.fields().names()}
        for candidate in ("name:zh", "name_zh", "中文名", "名称", "地名", "name", role + "_name"):
            if candidate in fields:
                resolved["field"] = fields[candidate]
                break
        else:
            raise StylingError("Specify a label field for this layer", code="UNKNOWN_FIELD")
    return resolved


def _ranked_label_ids(layer, labels, field):
    from qgis.core import NULL, QgsFeatureRequest

    limit = labels["limit"]
    if type(limit) is not int or limit < 1 or not field or labels.get("expression"):
        raise StylingError("A positive label limit requires a name field", code="INVALID_PARAMETER")
    rank = labels.get("rank_field")
    if rank and (not isinstance(rank, str) or layer.fields().indexOf(rank) < 0):
        raise StylingError(f"Unknown rank field: {rank}", code="UNKNOWN_FIELD")
    request = QgsFeatureRequest()
    if labels.get("filter"):
        request.setFilterExpression(str(labels["filter"]))
    group = labels.get("group_field")
    if group is not None and (not isinstance(group, str) or layer.fields().indexOf(group) < 0):
        raise StylingError(f"Unknown group field: {group}", code="UNKNOWN_FIELD")
    best = {}
    for feature in layer.getFeatures(request):
        if not feature.hasGeometry() or feature[field] == NULL:
            continue
        name = str(feature[field]).strip()
        if not name:
            continue
        if rank:
            try:
                score = float(feature[rank])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(score):
                continue
        else:
            geometry = feature.geometry()
            score = geometry.area() if int(layer.geometryType()) == 2 else geometry.length()
        key = (-score, feature.id())
        identity = (str(feature[group]) if group else "", name)
        if identity not in best or key < best[identity]:
            best[identity] = key
    # Each parent receives its first choice before a second is considered.
    counts = {}
    candidates = []
    for (parent, _), key in sorted(best.items(), key=lambda pair: pair[1]):
        position = counts.get(parent, 0)
        candidates.append((position, key))
        counts[parent] = position + 1
    return [fid for _, (_, fid) in sorted(candidates)[:limit]]


def _spread_point_order(layer):
    """Prefer the side away from the nearest city, with alternatives for PAL."""
    from qgis.core import QgsSpatialIndex, QgsFeatureRequest

    request = QgsFeatureRequest().setNoAttributes()
    index = QgsSpatialIndex(layer.getFeatures(request))
    points = {f.id(): f.geometry().centroid().asPoint() for f in layer.getFeatures(request)
              if f.hasGeometry() and not f.geometry().isEmpty()}
    orders = {}
    for fid, point in points.items():
        other = next((points[i] for i in index.nearestNeighbor(point, 2) if i != fid and i in points), None)
        if other is None:
            continue
        dx, dy = point.x() - other.x(), point.y() - other.y()
        if abs(dx) >= abs(dy):
            order = "L,TL,BL,T,B,TR,BR,R" if dx < 0 else "R,TR,BR,T,B,TL,BL,L"
        else:
            order = "TR,TL,T,R,L,BR,BL,B" if dy >= 0 else "BR,BL,B,R,L,TR,TL,T"
        orders.setdefault(order, []).append(str(fid))
    if not orders:
        return None
    cases = " ".join(f"WHEN $id IN ({','.join(ids)}) THEN '{order}'" for order, ids in orders.items())
    return f"CASE {cases} ELSE 'TR,TL,BR,BL,R,L' END"


def apply_labeling(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Enable labels with CJK fallback, halo, filters and placement control."""

    from qgis.core import (
        QgsPalLayerSettings,
        QgsProperty,
        QgsTextBufferSettings,
        QgsTextFormat,
        QgsUnitTypes,
        QgsVectorLayerSimpleLabeling,
    )

    labels = style.get("labels")
    if not isinstance(labels, Mapping):
        labels = {}
    if labels.get("role"):
        labels = _geographic_labels(layer, labels)
    spread = labels.get("spread_points", False)
    if spread:
        if int(layer.geometryType()) != 0:
            raise StylingError("spread_points requires point geometry", code="INVALID_PARAMETER")
        labels = {**labels, "placement": "ordered_points"}
    field = str(labels.get("field") or style.get("label_field") or "").strip()
    expression = labels.get("expression")
    if not field and not expression:
        raise StylingError(
            "labels require a field or expression", code="INVALID_PARAMETER"
        )
    settings = QgsPalLayerSettings()
    if labels.get("role"):
        settings.displayAll = False
        settings.minFeatureSize = float(labels.get("min_feature_mm", 0))
        if int(layer.geometryType()) == 0:
            settings.dist = float(labels.get("distance_mm", 1.2))
            settings.distUnits = QgsUnitTypes.RenderMillimeters
    if labels.get("group_field") is not None and labels.get("limit") is None:
        raise StylingError("group_field requires a label limit", code="INVALID_PARAMETER")
    configure_line = labels.get("role") in ("river", "tributary") or "line_side" in labels or "repeat_mm" in labels
    if configure_line:
        from qgis.core import Qgis

        if int(layer.geometryType()) != 1:
            raise StylingError("River and line label settings require line geometry", code="INVALID_PARAMETER")
        line = settings.lineSettings()
        line.setMergeLines(bool(labels.get("merge_lines", True)))
        side = labels.get("line_side", "on")
        flags = {"on": QgsPalLayerSettings.OnLine, "above": QgsPalLayerSettings.AboveLine,
                 "below": QgsPalLayerSettings.BelowLine,
                 "either": QgsPalLayerSettings.AboveLine | QgsPalLayerSettings.BelowLine}
        if str(side) not in flags:
            raise StylingError("line_side must be on, above, below or either", code="INVALID_PARAMETER")
        line.setPlacementFlags(Qgis.LabelLinePlacementFlags(flags[side]))
        settings.setLineSettings(line)
        distance = labels.get("distance_mm", 0 if side == "on" else .65)
        repeat = labels.get("repeat_mm", 0)
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in (distance, repeat)):
            raise StylingError("Line distances must be non-negative millimeters", code="INVALID_PARAMETER")
        settings.dist = distance
        settings.distUnits = QgsUnitTypes.RenderMillimeters
        settings.repeatDistance = repeat
        settings.repeatDistanceUnit = QgsUnitTypes.RenderMillimeters
    if expression:
        settings.fieldName = str(expression)
        settings.isExpression = True
    else:
        if layer.fields().indexOf(field) < 0:
            raise StylingError(
                f"Label field '{field}' does not exist",
                code="UNKNOWN_FIELD",
                details={"available": [f.name() for f in layer.fields()]},
            )
        settings.fieldName = field
        settings.isExpression = False
    size = float(labels.get("font_size") or style.get("font_size") or 8.0)
    italic = bool(labels.get("italic", False))
    font = cjk_font(
        size, bold=bool(labels.get("bold", False)), family=labels.get("font_family")
    )
    if italic:
        try:
            font.setItalic(True)
        except Exception:
            pass
    text_format = QgsTextFormat.fromQFont(font)
    text_format.setSize(size)
    text_format.setSizeUnit(QgsUnitTypes.RenderPoints)
    text_format.setColor(_qcolor(labels.get("color") or "#1a1a1a"))

    letter_spacing: float | None = None
    if labels.get("letter_spacing") is not None:
        try:
            letter_spacing = float(labels["letter_spacing"])
        except (TypeError, ValueError) as exc:
            raise StylingError(
                f"letter_spacing must be a number: {labels['letter_spacing']!r}",
                code="INVALID_PARAMETER",
            ) from exc
        if not math.isfinite(letter_spacing):
            raise StylingError(
                "letter_spacing must be finite", code="INVALID_PARAMETER"
            )
        spacing_setter = getattr(text_format, "setFontLetterSpacing", None)
        applied = False
        if callable(spacing_setter):
            try:
                spacing_setter(letter_spacing)
                applied = True
            except Exception:
                applied = False
        if not applied:
            try:
                from qgis.PyQt.QtGui import QFont

                font.setLetterSpacing(QFont.AbsoluteSpacing, letter_spacing)
                font_setter = getattr(text_format, "setFont", None)
                if callable(font_setter):
                    font_setter(font)
            except Exception:
                pass

    halo_enabled = bool(labels.get("halo", True))
    halo_alpha_value: int | None = None
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(halo_enabled)
    buffer.setSize(float(labels.get("halo_size") or 0.8))
    buffer_color = _qcolor(labels.get("halo_color") or "#ffffff")
    if labels.get("halo_alpha") is not None:
        halo_alpha_value = _normalize_halo_alpha(labels["halo_alpha"])
        try:
            buffer_color.setAlpha(halo_alpha_value)
        except Exception:
            pass
    buffer.setColor(buffer_color)
    text_format.setBuffer(buffer)
    settings.setFormat(text_format)

    placement_requested = (
        str(labels.get("placement") or "around_point").strip().lower()
    )
    placement_name = _LABEL_PLACEMENT.get(
        placement_requested.replace("-", "_").replace(" ", "_")
    )
    if placement_name and hasattr(QgsPalLayerSettings, placement_name):
        settings.placement = getattr(QgsPalLayerSettings, placement_name)

    def _set_data_defined(enum_name: str, prop) -> bool:
        enum_value = getattr(QgsPalLayerSettings, enum_name, None)
        if enum_value is None:
            return False
        try:
            properties = settings.dataDefinedProperties()
            if properties is None:
                return False
            properties.setProperty(enum_value, prop)
        except Exception:
            return False
        return True

    if spread:
        order = _spread_point_order(layer)
        if order and not _set_data_defined("PredefinedPositionOrder", QgsProperty.fromExpression(order)):
            raise StylingError("Cannot apply point position priorities", code="UNSUPPORTED_FEATURE")

    filter_text: str | None = None
    if labels.get("limit") is not None:
        ids = _ranked_label_ids(layer, labels, field)
        filter_text = "$id IN (" + ",".join(map(str, ids)) + ")" if ids else "FALSE"
    elif labels.get("filter") not in (None, ""):
        filter_text = str(labels.get("filter"))
    if filter_text:
        if not _set_data_defined("Show", QgsProperty.fromExpression(filter_text)):
            raise StylingError(
                "This QGIS build does not support label filter expressions",
                code="UNSUPPORTED_FEATURE",
                details={"filter": filter_text},
            )

    priority: float | None = None
    if labels.get("priority") is not None:
        try:
            priority = float(labels["priority"])
        except (TypeError, ValueError) as exc:
            raise StylingError(
                f"priority must be a number: {labels['priority']!r}",
                code="INVALID_PARAMETER",
            ) from exc
        if not math.isfinite(priority) or not 0.0 <= priority <= 10.0:
            raise StylingError(
                "priority must be between 0 and 10",
                code="INVALID_PARAMETER",
                details={"value": labels["priority"]},
            )
        settings.priority = int(priority)
        _set_data_defined("Priority", QgsProperty.fromValue(priority))

    def _scale_denominator(name: str) -> float | None:
        raw = labels.get(name)
        if raw is None or raw == "":
            return None
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise StylingError(
                f"{name} must be a number: {raw!r}", code="INVALID_PARAMETER"
            ) from exc
        if not math.isfinite(number) or number <= 0.0:
            raise StylingError(
                f"{name} must be a positive scale denominator",
                code="INVALID_PARAMETER",
                details={"value": raw},
            )
        return number

    min_scale = _scale_denominator("min_scale")
    max_scale = _scale_denominator("max_scale")
    if min_scale is not None or max_scale is not None:
        settings.scaleVisibility = True
        if min_scale is not None:
            settings.minimumScale = min_scale
        if max_scale is not None:
            settings.maximumScale = max_scale

    obstacle_factor = 0.2
    if labels.get("obstacle_factor") is not None:
        try:
            obstacle_factor = float(labels["obstacle_factor"])
        except (TypeError, ValueError) as exc:
            raise StylingError(
                f"obstacle_factor must be a number: {labels['obstacle_factor']!r}",
                code="INVALID_PARAMETER",
            ) from exc
    is_obstacle = bool(labels.get("is_obstacle", False))
    try:
        obstacle = settings.obstacleSettings()
        obstacle.setFactor(obstacle_factor)
        obstacle.setIsObstacle(is_obstacle)
        obstacle_setter = getattr(settings, "setObstacleSettings", None)
        if callable(obstacle_setter):
            obstacle_setter(obstacle)
    except Exception:
        pass

    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)

    report: dict[str, Any] = {
        "enabled": True,
        "field": field or None,
        "expression": str(expression) if expression else None,
        "font_family": font.family(),
        "font_size_pt": size,
        "bold": bool(labels.get("bold", False)),
        "italic": italic,
        "halo": halo_enabled,
        "placement": placement_requested,
        "is_obstacle": is_obstacle,
        "obstacle_factor": obstacle_factor,
        "scale_visibility": bool(min_scale is not None or max_scale is not None),
    }
    if halo_alpha_value is not None:
        report["halo_alpha"] = halo_alpha_value
    if letter_spacing is not None:
        report["letter_spacing"] = letter_spacing
    if labels.get("role"):
        report["role"] = labels["role"]
        report["min_feature_mm"] = settings.minFeatureSize
    if labels.get("group_field"):
        report["group_field"] = labels["group_field"]
    if spread:
        report["spread_points"] = True
    if configure_line:
        report.update(line_side=side, distance_mm=distance, repeat_mm=repeat)
    if filter_text is not None:
        report["filter"] = filter_text
    if priority is not None:
        report["priority"] = priority
    if min_scale is not None:
        report["min_scale"] = min_scale
    if max_scale is not None:
        report["max_scale"] = max_scale
    report["options"] = {
        key: report[key]
        for key in (
            "italic",
            "letter_spacing",
            "filter",
            "priority",
            "min_scale",
            "max_scale",
            "halo_alpha",
            "is_obstacle",
            "obstacle_factor",
        )
        if key in report
    }
    return report


# ---------------------------------------------------------------------------
# Worker entry point
# ---------------------------------------------------------------------------
def style_layer(params: Mapping[str, Any]) -> dict[str, Any]:
    """Worker action ``style_layer``: style a layer and optionally save ``.qml``."""

    from gismap_mcp.qgis_worker.loader import load_layer

    input_path = params.get("input_path") or params.get("path")
    if not input_path:
        raise StylingError("style_layer requires input_path", code="MISSING_PARAMETER")
    style_spec = params.get("style") or {}
    if not isinstance(style_spec, Mapping):
        raise StylingError("style must be an object", code="INVALID_PARAMETER")
    library = load_presets()
    loaded = load_layer(str(input_path), layer_name=params.get("layer_name"))
    layer = loaded.layer
    font_report = ensure_cjk_fonts()
    renderer_type = str(
        style_spec.get("renderer") or style_spec.get("type") or ""
    ).strip().lower()
    labeling_only = (
        not renderer_type
        and isinstance(style_spec.get("labels"), Mapping)
        and bool(
            style_spec["labels"].get("field")
            or style_spec["labels"].get("expression")
            or style_spec["labels"].get("role")
        )
    )
    if labeling_only:
        result: dict[str, Any] = {
            "renderer": "unchanged",
            "labeling": apply_labeling(layer, style_spec),
        }
        result.update(apply_layer_compositing(layer, style_spec))
        layer.triggerRepaint()
    elif loaded.layer_type == "raster":
        result = apply_raster_style(layer, style_spec, library)
    else:
        result = apply_vector_style(layer, style_spec, library)
    style_path = params.get("style_path")
    if not style_path and params.get("output_dir"):
        style_path = str(Path(str(params["output_dir"])) / f"{loaded.path.stem}.qml")
    qml_path = None
    if style_path:
        target = Path(str(style_path)).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        message, ok = layer.saveNamedStyle(str(target))
        if not ok:
            raise StylingError(
                f"Could not save QML style: {message}",
                code="QML_SAVE_ERROR",
                details={"path": str(target)},
            )
        qml_path = str(target.resolve())
    return {
        "input_path": str(loaded.path),
        "layer_name": layer.name(),
        "layer_type": loaded.layer_type,
        "style": result,
        "qml_path": qml_path,
        "font": {
            "family": font_report["family"],
            "available": font_report["available"],
            "registered_fonts": font_report["registered_fonts"],
        },
    }
