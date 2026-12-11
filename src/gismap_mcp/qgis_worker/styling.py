"""Vector/raster styling and Chinese labeling for the PyQGIS worker.

The module keeps its pure-Python helpers (palette interpolation, class-break
algorithms, font fallback selection) free of PyQGIS imports so the MCP
virtualenv can unit test them.  PyQGIS is imported lazily inside the functions
that actually touch a QGIS layer.

Supported vector renderers: ``single``, ``categorized``, ``graduated`` (jenks,
equal_interval, quantile, pretty, custom) and ``heatmap``.  Raster layers use
``singleband_pseudocolor`` with palette/min-max or quantile stretch.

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


VECTOR_RENDERER_TYPES = ("single", "categorized", "graduated", "heatmap")
RASTER_RENDERER_TYPES = ("singleband_pseudocolor", "paletted")
GRADUATED_MODES = ("jenks", "equal_interval", "quantile", "pretty", "custom")
DEFAULT_PALETTE = "viridis"
DEFAULT_CLASSES = 5

_LABEL_PLACEMENT = {
    "around_point": "AroundPoint",
    "over_point": "OverPoint",
    "above_point": "AbovePoint",
    "offset_from_point": "OffsetFromPoint",
    "line": "Line",
    "curved": "Curved",
    "horizontal": "Horizontal",
    "free": "Free",
    "perimeter_curved": "PerimeterCurved",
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
def hex_to_rgb(color: str) -> tuple[int, int, int]:
    text = str(color).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) not in (6, 8):
        raise StylingError(f"Invalid hex color: {color}", code="INVALID_COLOR")
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError as exc:
        raise StylingError(f"Invalid hex color: {color}", code="INVALID_COLOR") from exc


def rgb_to_hex(rgb: Sequence[float]) -> str:
    values = [max(0, min(255, int(round(v)))) for v in rgb[:3]]
    return "#{:02X}{:02X}{:02X}".format(*values)


def interpolate_palette(colors: Sequence[str], count: int) -> list[str]:
    """Sample *count* evenly spaced colors from a palette (linear RGB)."""

    if count <= 0:
        raise StylingError("count must be positive", code="INVALID_PARAMETER")
    palette = [hex_to_rgb(c) for c in colors]
    if not palette:
        raise StylingError("Palette is empty", code="INVALID_PALETTE")
    if count == 1:
        return [rgb_to_hex(palette[len(palette) // 2])]
    if len(palette) == 1:
        return [rgb_to_hex(palette[0])] * count
    result: list[str] = []
    for index in range(count):
        position = index * (len(palette) - 1) / (count - 1)
        lower = int(math.floor(position))
        upper = min(len(palette) - 1, lower + 1)
        fraction = position - lower
        mixed = [
            palette[lower][channel] * (1 - fraction) + palette[upper][channel] * fraction
            for channel in range(3)
        ]
        result.append(rgb_to_hex(mixed))
    return result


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


def _downsample(sorted_values: Sequence[float], limit: int) -> list[float]:
    if len(sorted_values) <= limit:
        return list(sorted_values)
    step = len(sorted_values) / float(limit)
    return [sorted_values[min(len(sorted_values) - 1, int(index * step))] for index in range(limit)]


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
    return QColor(text)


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
    family = resolve_font_family(families)
    return {
        "family": family,
        "available": bool(family),
        "families": families,
        "registered_fonts": loaded,
        "font_count": len(families),
    }


def cjk_font(size_pt: float, *, bold: bool = False, family: str | None = None):
    from qgis.PyQt.QtGui import QFont

    resolved = family or ensure_cjk_fonts().get("family") or default_cjk_family()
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
    return symbol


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

    sampled = interpolate_palette(colors, max(2, min(len(colors), 32)))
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
    )
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return {"renderer": "single", "color": str(color)}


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
    colors = interpolate_palette(palette.colors, max(1, len(breaks) - 1))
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
    renderer.setColorRamp(_gradient_ramp(palette.colors))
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
    if minimum == maximum:
        # A constant raster produces a degenerate shader (GDAL error 5); widen
        # the range slightly so QGIS still renders a valid uniform image.
        minimum -= 0.5
        maximum += 0.5
    palette = resolve_palette(style.get("palette") or "terrain_dem", library)
    classes = max(2, min(int(style.get("classes") or 10), 32))
    discrete = bool(style.get("discrete", False))
    colors = (
        categorical_colors(palette.colors, classes)
        if discrete
        else interpolate_palette(palette.colors, classes)
    )
    shader = QgsColorRampShader(float(minimum), float(maximum))
    shader.setColorRampType(
        QgsColorRampShader.Discrete if discrete else QgsColorRampShader.Interpolated
    )
    step = (maximum - minimum) / classes
    custom_labels = style.get("labels")
    items = []
    for index, color in enumerate(colors):
        val = minimum + step * index
        text = format_number(val)
        if isinstance(custom_labels, Mapping):
            text = str(custom_labels.get(str(index), custom_labels.get(index, text)))
        elif isinstance(custom_labels, Sequence) and not isinstance(custom_labels, (str, bytes)) and index < len(custom_labels):
            text = str(custom_labels[index])
        items.append(QgsColorRampShader.ColorRampItem(val, _qcolor(color), text))
    end_text = format_number(maximum)
    if isinstance(custom_labels, Mapping):
        end_text = str(custom_labels.get(str(len(colors)), custom_labels.get(len(colors), end_text)))
    elif isinstance(custom_labels, Sequence) and not isinstance(custom_labels, (str, bytes)) and len(colors) < len(custom_labels):
        end_text = str(custom_labels[len(colors)])
    items.append(
        QgsColorRampShader.ColorRampItem(maximum, _qcolor(colors[-1]), end_text)
    )
    shader.setColorRampItemList(items)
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


def apply_raster_style(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    renderer_type = str(style.get("renderer") or "singleband_pseudocolor").strip().lower()
    if renderer_type in {"singleband_pseudocolor", "pseudocolor", "single"}:
        return _apply_raster_pseudocolor(layer, style, library)
    if renderer_type in {"paletted", "palette", "classified", "discrete_classes"}:
        return _apply_raster_paletted(layer, style, library)
    raise StylingError(
        f"Unsupported raster renderer: {renderer_type}",
        code="UNSUPPORTED_RENDERER",
        details={"supported": list(RASTER_RENDERER_TYPES)},
    )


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
    else:
        raise StylingError(
            f"Unsupported vector renderer: {renderer_type}",
            code="UNSUPPORTED_RENDERER",
            details={"supported": list(VECTOR_RENDERER_TYPES)},
        )
    labels = style.get("labels")
    if isinstance(labels, Mapping) and labels.get("field"):
        result["labeling"] = apply_labeling(layer, style)
    layer.triggerRepaint()
    return result


def apply_labeling(layer, style: Mapping[str, Any]) -> dict[str, Any]:
    """Enable labels with CJK fallback, white halo and collision avoidance."""

    from qgis.core import (
        QgsPalLayerSettings,
        QgsTextBufferSettings,
        QgsTextFormat,
        QgsUnitTypes,
        QgsVectorLayerSimpleLabeling,
    )

    labels = style.get("labels")
    if not isinstance(labels, Mapping):
        labels = {}
    field = str(labels.get("field") or style.get("label_field") or "").strip()
    expression = labels.get("expression")
    if not field and not expression:
        raise StylingError(
            "labels require a field or expression", code="INVALID_PARAMETER"
        )
    settings = QgsPalLayerSettings()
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
    font = cjk_font(
        size, bold=bool(labels.get("bold", False)), family=labels.get("font_family")
    )
    text_format = QgsTextFormat.fromQFont(font)
    text_format.setSize(size)
    text_format.setSizeUnit(QgsUnitTypes.RenderPoints)
    text_format.setColor(_qcolor(labels.get("color") or "#1a1a1a"))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(bool(labels.get("halo", True)))
    buffer.setSize(float(labels.get("halo_size") or 0.8))
    buffer.setColor(_qcolor(labels.get("halo_color") or "#ffffff"))
    text_format.setBuffer(buffer)
    settings.setFormat(text_format)
    placement_name = _LABEL_PLACEMENT.get(
        str(labels.get("placement") or "around_point").lower()
    )
    if placement_name and hasattr(QgsPalLayerSettings, placement_name):
        settings.placement = getattr(QgsPalLayerSettings, placement_name)
    try:
        obstacle = settings.obstacleSettings()
        obstacle.setFactor(float(labels.get("obstacle_factor", 0.2)))
        obstacle.setIsObstacle(bool(labels.get("is_obstacle", False)))
    except Exception:
        pass
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    return {
        "enabled": True,
        "field": field or None,
        "expression": str(expression) if expression else None,
        "font_family": font.family(),
        "font_size_pt": size,
        "halo": bool(labels.get("halo", True)),
        "placement": str(labels.get("placement") or "around_point"),
    }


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
        and bool(style_spec["labels"].get("field"))
    )
    if labeling_only:
        result: dict[str, Any] = {
            "renderer": "unchanged",
            "labeling": apply_labeling(layer, style_spec),
        }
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
