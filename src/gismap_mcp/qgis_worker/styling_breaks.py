"""Pure-Python color interpolation, classification breaks and paletted class helpers.

Extracted from ``styling.py`` so classification math, color-space interpolation
and paletted class normalization can be unit-tested independently without PyQGIS.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

GRADUATED_MODES = ("jenks", "equal_interval", "quantile", "pretty", "custom")
DEFAULT_CLASSES = 5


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
    x, y, z = (
        0.95047 * inverse(fy + a / 500),
        inverse(fy),
        1.08883 * inverse(fy - b / 200),
    )
    return (
        encode(3.2404542 * x - 1.5371385 * y - 0.4985314 * z),
        encode(-0.969266 * x + 1.8760108 * y + 0.041556 * z),
        encode(0.0556434 * x - 0.2040259 * y + 1.0572252 * z),
    )


def interpolate_palette(
    colors: Sequence[str], count: int, *, space: str = "rgb"
) -> list[str]:
    """Sample ordered stops, retaining Qt alpha and exact anchor colors."""
    from .color_spaces import mix_oklch, to_oklch

    if space not in ("rgb", "cielab", "oklch"):
        raise StylingError(
            "color_space must be rgb, cielab or oklch", code="INVALID_PARAMETER"
        )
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
        position = index * (len(rgb) - 1) / (count - 1) if count > 1 else len(rgb) // 2
        i = int(position)
        t = position - i
        if not t:
            result.append(
                "#" + raw[i].upper() if len(raw[i]) == 8 else rgb_to_hex(rgb[i])
            )
            continue
        left, right = palette[i:i + 2]
        if space == "oklch":
            mixed = mix_oklch(left, right, t)
        else:
            mixed = [a * (1 - t) + b * t for a, b in zip(left, right)]
            if space == "cielab":
                mixed = _lab_to_rgb(mixed)
        color = rgb_to_hex(mixed)
        if alpha[i] != 255 or alpha[i + 1] != 255:
            opacity = round(alpha[i] * (1 - t) + alpha[i + 1] * t)
            color = f"#{opacity:02X}" + color[1:]
        result.append(color)
    return result


def _ordered_colors(palette, count, space, *, discrete=False):
    kind = palette.kind.lower()
    if kind in ("categorical", "qualitative", "nominal"):
        raise StylingError(
            "Use categorized or paletted for nominal colors", code="INVALID_PALETTE"
        )
    colors = palette.colors
    cyclic = kind in ("cyclic", "circular")
    if cyclic and colors and colors[0] != colors[-1]:
        colors = (*colors, colors[0])
    # Discrete angular classes must not repeat the first class at the seam.
    return interpolate_palette(colors, count + int(cyclic and discrete), space=space)[
        :count
    ]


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
        ordered = [
            ordered[0],
            float(last) if float(last) > ordered[0] else ordered[0] + 1.0,
        ]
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
    return [
        sorted_values[index * (len(sorted_values) - 1) // (limit - 1)]
        for index in range(limit)
    ]


def _segment_cost(
    prefix: Sequence[float], prefix_sq: Sequence[float], start: int, end: int
) -> float:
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
            raise StylingError(
                "custom classification requires breaks", code="INVALID_BREAKS"
            )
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
                num = (
                    int(raw_val)
                    if str(raw_val).lstrip("-").isdigit()
                    else float(raw_val)
                )
            except (TypeError, ValueError) as exc:
                raise StylingError(
                    f"Paletted class key must be numeric: {raw_val!r}",
                    code="INVALID_PARAMETER",
                ) from exc
            if isinstance(entry, Mapping):
                raw_entries.append((num, entry.get("color"), entry.get("label")))
            else:
                raw_entries.append((num, None, None if entry is None else str(entry)))
    elif isinstance(classes_spec, Sequence) and not isinstance(
        classes_spec, (str, bytes)
    ):
        for item in classes_spec:
            if isinstance(item, Mapping):
                if item.get("value") is None:
                    raise StylingError(
                        "Each paletted class entry requires a 'value'",
                        code="INVALID_PARAMETER",
                    )
                raw_val = item["value"]
                num = (
                    int(raw_val)
                    if isinstance(raw_val, bool) or str(raw_val).lstrip("-").isdigit()
                    else float(raw_val)
                )
                raw_entries.append(
                    (
                        int(raw_val)
                        if isinstance(raw_val, int) and not isinstance(raw_val, bool)
                        else num,
                        item.get("color"),
                        item.get("label"),
                    )
                )
            elif (
                isinstance(item, Sequence)
                and not isinstance(item, (str, bytes))
                and len(item) >= 2
            ):
                raw_val = item[0]
                num = (
                    int(raw_val)
                    if str(raw_val).lstrip("-").isdigit()
                    else float(raw_val)
                )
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


def chinese_labels(breaks, unit=""):
    def text(v):
        if unit.startswith(("%", "％", "万", "亿")) or abs(v) < 10000:
            return format_number(v)+unit
        if abs(v) >= 1e8:
            return f"{v/1e8:,.2f} 亿{unit}"
        return f"{v/1e4:,.0f} 万{unit}"

    labels = [text(v) for v in breaks]
    if len(set(labels)) < len(labels):
        labels = [f"{v:,}"+unit for v in breaks]
    return [f"{a} – {b}" for a,b in zip(labels,labels[1:])]
