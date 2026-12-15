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
from typing import Any, Iterable, Mapping

from gismap_mcp.utils.presets import (
    Palette,
    PresetError,
    PresetLibrary,
    load_presets,
)

from .styling_labels import (
    _geographic_labels as _geographic_labels,
    _ranked_label_ids as _ranked_label_ids,
    _spread_point_order as _spread_point_order,
    apply_labeling as apply_labeling,
)
from .styling_renderers import (
    _symbol_for as _symbol_for,
    _apply_line_style as _apply_line_style,
    _field_values as _field_values,
    _gradient_ramp as _gradient_ramp,
    _apply_single as _apply_single,
    _apply_categorized as _apply_categorized,
    _apply_graduated as _apply_graduated,
    _apply_heatmap as _apply_heatmap,
    _apply_raster_pseudocolor as _apply_raster_pseudocolor,
    _apply_raster_paletted as _apply_raster_paletted,
    _apply_multiband_rgb as _apply_multiband_rgb,
    _apply_bivariate as _apply_bivariate,
    _apply_significance as _apply_significance,
)


from .styling_breaks import (
    DEFAULT_CLASSES as DEFAULT_CLASSES,
    GRADUATED_MODES as GRADUATED_MODES,
    StylingError as StylingError,
    _dedupe_breaks as _dedupe_breaks,
    _downsample as _downsample,
    _finite as _finite,
    _jenks_numpy as _jenks_numpy,
    _lab_to_rgb as _lab_to_rgb,
    _ordered_colors as _ordered_colors,
    _rgb_to_lab as _rgb_to_lab,
    _segment_cost as _segment_cost,
    break_labels as break_labels,
    categorical_colors as categorical_colors,
    centered_breaks as centered_breaks,
    centered_palette_colors as centered_palette_colors,
    choose_chinese_unit as choose_chinese_unit,
    compute_breaks as compute_breaks,
    custom_breaks as custom_breaks,
    equal_interval_breaks as equal_interval_breaks,
    format_chinese_numbers as format_chinese_numbers,
    format_number as format_number,
    format_numbers as format_numbers,
    hex_to_rgb as hex_to_rgb,
    interpolate_palette as interpolate_palette,
    jenks_breaks as jenks_breaks,
    normalize_paletted_classes as normalize_paletted_classes,
    pretty_breaks as pretty_breaks,
    quantile_breaks as quantile_breaks,
    rgb_to_hex as rgb_to_hex,
)
from .styling_validation import (
    ValidationResult as ValidationResult,
    normalize_number_format as normalize_number_format,
    normalize_tiny_polygon_stroke as normalize_tiny_polygon_stroke,
    tiny_polygon_stroke_expressions as tiny_polygon_stroke_expressions,
    validate_style_spec as validate_style_spec,
)
from contextvars import ContextVar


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


VECTOR_RENDERER_TYPES = (
    "single",
    "categorized",
    "graduated",
    "heatmap",
    "significance",
    "bivariate",
)
RASTER_RENDERER_TYPES = ("singleband_pseudocolor", "paletted", "multiband_rgb")
DEFAULT_PALETTE = "viridis"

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


# StylingError is defined in styling_breaks.py and re-exported above.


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


# Color conversion, palette interpolation and classification breaks live in
# styling_breaks.py.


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
        from .styling_validation import _suggest

        suggestions = _suggest(name, library.palettes.keys())
        hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
        details = dict(exc.details or {})
        if suggestions:
            details["suggestions"] = suggestions
        raise StylingError(
            f"{exc}.{hint}" if hint else str(exc),
            code=exc.code,
            details=details,
        ) from exc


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


layout_family = ContextVar("layout_family", default=None)


def cjk_font(size_pt: float, *, bold: bool = False, family: str | None = None):
    from qgis.PyQt.QtGui import QFont

    resolved = (
        family
        or layout_family.get()
        or ensure_cjk_fonts().get("family")
        or default_cjk_family()
    )
    font = QFont(resolved)
    font.setPointSizeF(max(1.0, float(size_pt)))
    font.setBold(bool(bold))
    return font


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


def apply_raster_style(
    layer, style: Mapping[str, Any], library: PresetLibrary
) -> dict[str, Any]:
    validate_style_spec(style, library=library, layer=layer, layer_type="raster")
    renderer_type = (
        str(style.get("renderer") or style.get("type") or "singleband_pseudocolor")
        .strip()
        .lower()
    )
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
    validate_style_spec(style, library=library, layer=layer, layer_type="vector")
    renderer_type = (
        str(style.get("renderer") or style.get("type") or "single").strip().lower()
    )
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
    if isinstance(labels, Mapping) and (
        labels.get("field") or labels.get("expression") or labels.get("role")
    ):
        result["labeling"] = apply_labeling(layer, style)
    result.update(apply_layer_compositing(layer, style))
    layer.triggerRepaint()
    return result


_GEOGRAPHIC_LABELS = {
    "city": dict(font_size=9, bold=True, priority=10, color="#142437", halo_size=0.65),
    "district": dict(
        font_size=7, priority=6, color="#273442", halo_size=0.42, min_feature_mm=9
    ),
    "river": dict(
        font_size=7,
        priority=7,
        color="#005387",
        halo_size=0.45,
        placement="curved",
        italic=True,
        min_feature_mm=14,
    ),
    "tributary": dict(
        font_size=6.5,
        priority=5,
        color="#195e84",
        halo_size=0.35,
        placement="curved",
        min_feature_mm=12,
        line_side="either",
        distance_mm=0.55,
    ),
    "peak": dict(
        font_size=6.5, priority=4, color="#573b23", halo_size=0.42, distance_mm=1.3
    ),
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
    validate_style_spec(style_spec, library=library, allow_empty=False)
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
        validation = validate_style_spec(
            style_spec, library=library, layer=layer, layer_type=loaded.layer_type
        )
        result: dict[str, Any] = {
            "renderer": "unchanged",
            "labeling": apply_labeling(layer, style_spec),
        }
        result.update(apply_layer_compositing(layer, style_spec))
        if validation.warnings:
            result["warnings"] = list(validation.warnings)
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
    payload: dict[str, Any] = {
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
    if result.get("warnings"):
        payload["warnings"] = list(result["warnings"])
    return payload
