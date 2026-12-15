"""Unified smart-styling validation, typo suggestions and semantic guardrails.

Pure-Python module (no PyQGIS imports) shared between the MCP server input
boundary (``cartography_tools.py``) and the PyQGIS worker (``styling.py`` /
``styling_renderers.py`` / ``styling_labels.py``).
"""

from __future__ import annotations

import difflib
import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from gismap_mcp.utils.presets import PresetError, PresetLibrary

from .styling_breaks import StylingError

VECTOR_RENDERERS = tuple(
    "single single_symbol categorized category graduated graduation heatmap "
    "heat_map significance bivariate".split()
)
RASTER_RENDERERS = tuple(
    "singleband_pseudocolor pseudocolor single paletted palette classified "
    "discrete_classes multiband_rgb rgb".split()
)
ALL_RENDERERS = frozenset(VECTOR_RENDERERS) | frozenset(RASTER_RENDERERS)
RENDERER_SUGGESTION_TARGETS = tuple(
    "single categorized graduated heatmap significance bivariate "
    "singleband_pseudocolor pseudocolor paletted multiband_rgb".split()
)

SEMANTIC_MODES = frozenset("sequential diverging ratio categorical".split())
CHINESE_NUMBER_FORMATS = frozenset("zh cn chinese wan_yi zh_cn zh-cn".split())
STANDARD_NUMBER_FORMATS = frozenset("default standard en".split())
ALL_NUMBER_FORMATS = CHINESE_NUMBER_FORMATS | STANDARD_NUMBER_FORMATS

GRADUATED_MODE_NAMES = frozenset(
    "jenks natural_breaks natural equal_interval equal equalinterval "
    "quantile quantiles pretty pretty_breaks custom manual".split()
)
COLOR_SPACES = frozenset("rgb cielab oklch".split())
RASTER_STRETCHES = frozenset("minmax quantile cumulative_cut percentile log".split())
RGB_STRETCHES = frozenset("none minmax percentile".split())
EXTEND_MODES = frozenset("neither min max both".split())
COLORBAR_MODES = frozenset("horizontal vertical".split())
MARKER_SHAPES = frozenset("triangle circle square diamond".split())
SIGNIFICANCE_PATTERNS = frozenset("hatch cross dots".split())
RADIUS_UNITS = frozenset("millimeters mm pixels map_units points".split())
LINE_SIDES = frozenset("on above below either".split())
LABEL_ROLES = frozenset("city district river tributary peak".split())
LABEL_PLACEMENTS = frozenset(
    "ordered_points around_point over_point above_point offset_from_point offset "
    "point centroid over_polygon above_polygon line curved horizontal free "
    "perimeter_curved".split()
)
BLEND_MODES = frozenset(
    "normal source_over src_over default multiply screen overlay darken "
    "lighten soft_light softlight hard_light hardlight".split()
)
LINE_STYLES = frozenset(
    "solid dash dashed dot dotted dash_dot dashdot dash_dot_dot".split()
)

STYLE_KEYS = frozenset(
    "renderer type qml_path palette color_space color stroke_color stroke_width "
    "width size line_style marker_shape casing_mm casing_color opacity blend_mode "
    "field fields mode classes breaks categories colors x_cuts y_cuts threshold "
    "pattern label radius radius_unit weight_field band bands stretch min_value "
    "max_value lower_percentile upper_percentile discrete gamma colorbar extend "
    "unit_suffix labels label_field font_size measurement semantics diverging center "
    "midpoint number_format precision tiny_polygon_stroke override_warnings "
    "ignore_warnings strict".split()
)
LABEL_KEYS = frozenset(
    "field expression role font_size font_family bold italic color halo "
    "halo_size halo_color halo_alpha letter_spacing placement spread_points limit "
    "rank_field group_field filter priority min_scale max_scale is_obstacle "
    "obstacle_factor min_feature_mm distance_mm line_side merge_lines "
    "repeat_mm".split()
)
TINY_POLYGON_STROKE_KEYS = frozenset(
    "enabled min_size_mm min_area_mm2 stroke_width_mm stroke_color "
    "reference_scale".split()
)
_RASTER_ONLY_KEYS = frozenset(
    "band bands stretch gamma discrete colorbar extend unit_suffix "
    "lower_percentile upper_percentile".split()
)
_VECTOR_ONLY_KEYS = frozenset(
    "field fields mode breaks categories x_cuts y_cuts threshold pattern "
    "stroke_color stroke_width width line_style marker_shape casing_mm "
    "casing_color weight_field radius radius_unit label_field "
    "tiny_polygon_stroke".split()
)

_COMMON_KEY_TYPOS: dict[str, str] = dict(
    pair.split("=")
    for pair in (
        "pallete=palette pallette=palette colormap=palette cmap=palette "
        "color_ramp=palette colour_ramp=palette render=renderer style_type=renderer "
        "colour=color fill_color=color stroke_colour=stroke_color "
        "outline_color=stroke_color border_color=stroke_color "
        "outline_width=stroke_width border_width=stroke_width line_width=stroke_width "
        "class_count=classes num_classes=classes n_classes=classes bins=classes "
        "method=mode classify=mode classification=mode min=min_value vmin=min_value "
        "max=max_value vmax=max_value alpha=opacity colorspace=color_space "
        "colour_space=color_space semantic=semantics data_type=semantics "
        "value_type=semantics midpoint_value=center neutral=center "
        "neutral_value=center legend_format=number_format num_format=number_format "
        "format=number_format tiny_stroke=tiny_polygon_stroke "
        "small_polygon_stroke=tiny_polygon_stroke allow_warnings=override_warnings "
        "haloo=halo font=font_family fontsize=font_size text_size=font_size "
        "halosize=halo_size halo_colour=halo_color min_size=min_size_mm "
        "min_area=min_area_mm2 stroke_mm=stroke_width_mm"
    ).split()
)

_ENUM_TYPOS: dict[str, dict[str, str]] = {
    "color_space": {"lab": "cielab", "ci_lab": "cielab", "lch": "oklch"},
    "stretch": {
        "min_max": "minmax", "min-max": "minmax",
        "logarithmic": "log", "pct": "percentile",
    },
    "semantics": {
        "diverge": "diverging", "divergent": "diverging", "anomaly": "diverging",
        "ratios": "ratio", "fold": "ratio", "seq": "sequential",
        "category": "categorical", "nominal": "categorical",
    },
    "number_format": {
        "zh-hans": "zh", "zh_hans": "zh", "wany": "wan_yi",
        "wan": "wan_yi", "std": "standard", "english": "en",
    },
}
_GEOMETRY_NAMES = {0: "Point", 1: "Line", 2: "Polygon"}


@dataclass
class ValidationResult:
    """Normalized style options and non-fatal risk warnings."""

    renderer: str | None = None
    semantics: str | None = None
    center: float | None = None
    center_explicit: bool = False
    number_format: str = "default"
    warnings: list[dict[str, Any]] = field(default_factory=list)
    overridden_warnings: list[str] = field(default_factory=list)
    tiny_polygon_stroke: dict[str, Any] | None = None


def _suggest(
    value: str, candidates: Iterable[str], *, field_name: str | None = None
) -> list[str]:
    lowered = str(value).strip().lower()
    hints: list[str] = []
    if field_name and field_name in _ENUM_TYPOS and lowered in _ENUM_TYPOS[field_name]:
        hints.append(_ENUM_TYPOS[field_name][lowered])
    elif lowered in _COMMON_KEY_TYPOS:
        hints.append(_COMMON_KEY_TYPOS[lowered])
    pool = sorted({str(c) for c in candidates})
    for match in difflib.get_close_matches(lowered, pool, n=3, cutoff=0.5):
        if match not in hints:
            hints.append(match)
    return hints


def _err(msg: str, code: str = "INVALID_PARAMETER", **details: Any) -> StylingError:
    return StylingError(msg, code=code, details=details or None)


def _norm_token(value: Any, *, slug: bool = False) -> str:
    txt = str(value).strip().lower()
    return txt.replace("-", "_").replace(" ", "_") if slug else txt


def _unknown_key_error(
    key: str, allowed: Iterable[str], *, context: str
) -> StylingError:
    allowed_list = sorted(allowed)
    suggestions = _suggest(key, allowed_list)
    hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
    return _err(
        f"Unknown {context} parameter '{key}'.{hint}", "UNKNOWN_PARAMETER",
        parameter=key, context=context, suggestions=suggestions, supported=allowed_list,
    )


def _invalid_enum_error(
    param: str, value: Any, allowed: Iterable[str], *, code: str = "INVALID_PARAMETER"
) -> StylingError:
    allowed_list = sorted(allowed)
    suggestions = _suggest(str(value), allowed_list, field_name=param)
    hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
    return _err(
        f"Unsupported {param}: {value!r}.{hint} Supported: {allowed_list}", code,
        parameter=param, value=value, suggestions=suggestions, supported=allowed_list,
    )


def _check_bounds(
    num: float, value: Any, name: str,
    min_val: float | None, max_val: float | None, exclusive_min: bool = False,
) -> None:
    if min_val is not None and (num <= min_val if exclusive_min else num < min_val):
        op = ">" if exclusive_min else ">="
        raise _err(
            f"{name} must be {op} {min_val}, got {value!r}",
            parameter=name, value=value, min=min_val,
        )
    if max_val is not None and num > max_val:
        raise _err(
            f"{name} must be <= {max_val}, got {value!r}",
            parameter=name, value=value, max=max_val,
        )


def _require_finite_number(
    value: Any, name: str, *,
    min_val: float | None = None, max_val: float | None = None,
    exclusive_min: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(
            f"{name} must be a finite number, got {type(value).__name__}: {value!r}",
            parameter=name, value=value,
        )
    num = float(value)
    if not math.isfinite(num):
        raise _err(f"{name} must be finite, got {value!r}", parameter=name, value=value)
    _check_bounds(num, value, name, min_val, max_val, exclusive_min)
    return num


def _require_int(
    value: Any, name: str, *, min_val: int | None = None, max_val: int | None = None
) -> int:
    if isinstance(value, bool) or type(value) is not int:
        raise _err(
            f"{name} must be an integer, got {value!r}", parameter=name, value=value
        )
    _check_bounds(float(value), value, name, min_val, max_val)
    return value


def normalize_number_format(value: Any) -> str:
    """Validate and normalize ``number_format`` into ``'default'`` or ``'zh'``."""
    if value is None:
        return "default"
    if not isinstance(value, str):
        raise _err(
            f"number_format must be a string, got {value!r}",
            parameter="number_format", value=value,
        )
    token = value.strip().lower()
    if not token or token in STANDARD_NUMBER_FORMATS:
        return "default"
    if token in CHINESE_NUMBER_FORMATS:
        return "zh"
    raise _invalid_enum_error("number_format", value, sorted(ALL_NUMBER_FORMATS))


def normalize_tiny_polygon_stroke(
    spec: Any, *,
    base_stroke_width: float | None = None,
    base_stroke_color: str | None = None,
) -> dict[str, Any] | None:
    """Validate optional ``tiny_polygon_stroke`` into normalized dict or ``None``."""
    if spec is None or spec is False:
        return None
    if spec is True:
        cfg: dict[str, Any] = {}
    elif isinstance(spec, Mapping):
        for key in spec:
            if str(key) not in TINY_POLYGON_STROKE_KEYS:
                raise _unknown_key_error(
                    str(key), TINY_POLYGON_STROKE_KEYS, context="tiny_polygon_stroke"
                )
        if spec.get("enabled") is False:
            return None
        enabled = spec.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise _err("tiny_polygon_stroke.enabled must be a boolean")
        cfg = dict(spec)
    else:
        raise _err(
            "tiny_polygon_stroke must be a boolean or object",
            parameter="tiny_polygon_stroke", value=spec,
        )
    if "min_size_mm" in cfg and "min_area_mm2" in cfg:
        raise _err(
            "Specify either tiny_polygon_stroke.min_size_mm or min_area_mm2, not both"
        )
    def _req_pos(k: str) -> float:
        return _require_finite_number(
            cfg[k], f"tiny_polygon_stroke.{k}", min_val=0.0, exclusive_min=True
        )
    min_area = _req_pos("min_area_mm2") if cfg.get("min_area_mm2") is not None else None
    min_size = _req_pos("min_size_mm") if cfg.get("min_size_mm") is not None else 0.8
    default_base = 0.2 if base_stroke_width is None else float(base_stroke_width)
    tiny_w = (
        _req_pos("stroke_width_mm") if cfg.get("stroke_width_mm") is not None
        else max(0.35, default_base + 0.15)
    )
    ref_scale = (
        _require_finite_number(
            cfg["reference_scale"], "tiny_polygon_stroke.reference_scale", min_val=1.0
        )
        if cfg.get("reference_scale") is not None else 1_000_000.0
    )
    scolor = cfg.get("stroke_color")
    if scolor is not None and (not isinstance(scolor, str) or not scolor.strip()):
        raise _err(
            "tiny_polygon_stroke.stroke_color must be a non-empty color string",
            "INVALID_COLOR",
        )
    return {
        "enabled": True, "min_size_mm": min_size if min_area is None else None,
        "min_area_mm2": min_area, "stroke_width_mm": tiny_w,
        "stroke_color": str(scolor).strip() if scolor is not None else None,
        "base_stroke_width_mm": default_base,
        "base_stroke_color": base_stroke_color, "reference_scale": ref_scale,
    }


def tiny_polygon_stroke_expressions(
    tiny_cfg: Mapping[str, Any], *,
    is_geographic: bool, unit_factor_to_meters: float = 1.0,
    base_stroke: str | None = None, base_stroke_width: float | None = None,
) -> dict[str, str | None]:
    """Build QGIS expressions for scale-aware physical-mm tiny polygon strokes."""
    if is_geographic:
        area_expr = (
            "area($geometry) * 111319.49 * 111132.92 * "
            "max(0.05, cos(radians(y(centroid($geometry)))))"
        )
    else:
        fac = (
            unit_factor_to_meters
            if math.isfinite(unit_factor_to_meters) and unit_factor_to_meters > 0
            else 1.0
        )
        area_expr = (
            "area($geometry)" if abs(fac - 1.0) < 1e-9
            else f"(area($geometry) * {fac * fac:.12g})"
        )
    ref_scale = float(tiny_cfg.get("reference_scale") or 1_000_000.0)
    scale_expr = f"max(1.0, coalesce(@map_scale, {ref_scale:.12g}))"
    if tiny_cfg.get("min_area_mm2") is not None:
        thresh = float(tiny_cfg["min_area_mm2"])
        size_cond = f"({area_expr}) / (({scale_expr} / 1000.0) ^ 2) < {thresh:.12g}"
    else:
        min_size = float(tiny_cfg.get("min_size_mm") or 0.8)
        size_cond = (
            f"sqrt(max(0.0, {area_expr})) / ({scale_expr} / 1000.0) < {min_size:.12g}"
        )
    cond = f"($geometry IS NOT NULL AND area($geometry) > 0 AND {size_cond})"
    transparent = bool(
        base_stroke and _norm_token(base_stroke) in {"transparent", "none"}
    )
    base_w = (
        float(base_stroke_width) if base_stroke_width is not None
        else (0.0 if transparent else 0.2)
    )
    width_expr = f"if({cond}, {float(tiny_cfg['stroke_width_mm']):.6g}, {base_w:.6g})"
    color_expr: str | None = None
    tiny_color = tiny_cfg.get("stroke_color")
    if tiny_color is not None:
        color_expr = f"if({cond}, '{tiny_color}', '{base_stroke or '#333333'}')"
    elif transparent:
        color_expr = f"if({cond}, @symbol_color, '0,0,0,0')"
    return {"condition": cond, "width_expr": width_expr, "color_expr": color_expr}


def _validate_labels_dict(labels: Mapping[str, Any]) -> None:
    for key in labels:
        if str(key) not in LABEL_KEYS:
            raise _unknown_key_error(str(key), LABEL_KEYS, context="labels")
    role = labels.get("role")
    if role is not None and (not isinstance(role, str) or role not in LABEL_ROLES):
        raise _invalid_enum_error("labels.role", role, LABEL_ROLES)
    if labels.get("placement") is not None:
        if _norm_token(labels["placement"], slug=True) not in LABEL_PLACEMENTS:
            raise _invalid_enum_error(
                "labels.placement", labels["placement"], LABEL_PLACEMENTS
            )
    line_side = labels.get("line_side")
    if line_side is not None and str(line_side) not in LINE_SIDES:
        raise _invalid_enum_error("labels.line_side", line_side, LINE_SIDES)
    for k, lo, hi, exc in (
        ("font_size", 0.0, None, True), ("min_scale", 0.0, None, True),
        ("max_scale", 0.0, None, True), ("halo_size", 0.0, None, False),
        ("min_feature_mm", 0.0, None, False), ("distance_mm", 0.0, None, False),
        ("repeat_mm", 0.0, None, False), ("obstacle_factor", 0.0, None, False),
        ("halo_alpha", 0.0, 255.0, False), ("letter_spacing", None, None, False),
        ("priority", 0.0, 10.0, False),
    ):
        if labels.get(k) is not None:
            _require_finite_number(
                labels[k], f"labels.{k}", min_val=lo, max_val=hi, exclusive_min=exc
            )
    if labels.get("limit") is not None:
        _require_int(labels["limit"], "labels.limit", min_val=1)
    if labels.get("group_field") is not None and labels.get("limit") is None:
        raise _err("labels.group_field requires labels.limit")
    for k in ("bold", "italic", "halo", "spread_points", "is_obstacle", "merge_lines"):
        if labels.get(k) is not None and not isinstance(labels.get(k), bool):
            raise _err(f"labels.{k} must be a boolean")


def _validate_numeric_options(style: Mapping[str, Any], renderer: str | None) -> None:
    num_rules = (
        ("opacity", 0.0, 100.0, False), ("stroke_width", 0.0, None, False),
        ("width", 0.0, None, False), ("size", 0.0, None, True),
        ("casing_mm", 0.0, None, True), ("radius", 0.0, None, True),
        ("font_size", 0.0, None, True), ("gamma", 0.1, 10.0, False),
        ("threshold", 0.0, 1.0, True),
    )
    for k, lo, hi, exc in num_rules:
        if style.get(k) is not None:
            _require_finite_number(
                style[k], k, min_val=lo, max_val=hi, exclusive_min=exc
            )
    if style.get("precision") is not None:
        _require_int(style["precision"], "precision", min_val=0, max_val=10)
    if style.get("max_value") is not None and renderer == "heatmap":
        _require_finite_number(
            style["max_value"], "max_value", min_val=0.0, exclusive_min=True
        )
    if style.get("band") is not None:
        _require_int(style["band"], "band", min_val=1)
    if style.get("bands") is not None:
        bands = style["bands"]
        if (
            not isinstance(bands, (list, tuple)) or len(bands) != 3
            or any(isinstance(i, bool) or type(i) is not int or i < 1 for i in bands)
        ):
            raise _err(
                "bands must be a 3-element list of positive 1-based integers",
                "INVALID_BAND",
            )
    has_min, has_max = (
        style.get("min_value") is not None, style.get("max_value") is not None
    )
    if renderer != "heatmap":
        if has_min != has_max:
            raise _err("Provide both min_value and max_value together")
        if has_min and has_max:
            lo = _require_finite_number(style["min_value"], "min_value")
            hi = _require_finite_number(style["max_value"], "max_value")
            if lo >= hi:
                raise _err(f"min_value ({lo}) must be < max_value ({hi})")
            if str(style.get("stretch") or "").strip().lower() == "log" and lo <= 0:
                raise _err("log stretch requires min_value > 0")
    if (
        style.get("lower_percentile") is not None
        or style.get("upper_percentile") is not None
    ):
        lo_p = _require_finite_number(
            style.get("lower_percentile", 0.02), "lower_percentile",
            min_val=0.0, max_val=1.0,
        )
        hi_p = _require_finite_number(
            style.get("upper_percentile", 0.98), "upper_percentile",
            min_val=0.0, max_val=1.0,
        )
        if lo_p >= hi_p:
            raise _err("lower_percentile must be < upper_percentile")


def _validate_classification_options(
    style: Mapping[str, Any], renderer: str | None
) -> None:
    classes = style.get("classes")
    if (
        renderer in ("graduated", "graduation", "singleband_pseudocolor", "pseudocolor")
        and classes is not None
    ):
        _require_int(classes, "classes", min_val=2, max_val=32)
    mode = style.get("mode")
    if mode is not None and (
        not isinstance(mode, str) or mode.strip().lower() not in GRADUATED_MODE_NAMES
    ):
        raise _invalid_enum_error(
            "mode", mode, GRADUATED_MODE_NAMES, code="INVALID_CLASSIFICATION_MODE"
        )
    breaks = style.get("breaks")
    if breaks is not None:
        if mode is not None and str(mode).strip().lower() not in {"custom", "manual"}:
            raise _err(f"'breaks' requires mode='custom' (got mode={mode!r})")
        if (
            not isinstance(breaks, Sequence) or isinstance(breaks, (str, bytes))
            or len(breaks) < 2
        ):
            raise _err(
                "breaks must be a sequence of at least 2 increasing numbers",
                "INVALID_BREAKS",
            )
        parsed = [
            _require_finite_number(b, f"breaks[{i}]") for i, b in enumerate(breaks)
        ]
        if any(b <= a for a, b in zip(parsed, parsed[1:])):
            raise _err(
                "breaks must be strictly increasing without duplicates",
                "INVALID_BREAKS", breaks=parsed,
            )
    elif mode is not None and str(mode).strip().lower() in {"custom", "manual"}:
        raise _err("custom classification requires breaks", "INVALID_BREAKS")
    stretch = str(style.get("stretch") or "").strip().lower()
    if style.get("discrete") and (style.get("gamma") is not None or stretch == "log"):
        raise _err("discrete pseudocolor cannot be combined with gamma or log stretch")
    if style.get("gamma") is not None and stretch == "log":
        raise _err("log stretch cannot be combined with gamma")


def _validate_renderer_requirements(
    style: Mapping[str, Any], renderer: str | None
) -> None:
    need_field = ("categorized", "category", "graduated", "graduation", "significance")
    if renderer in need_field and not str(style.get("field") or "").strip():
        raise _err(f"{renderer} styling requires a 'field'")
    if renderer == "bivariate":
        fields = style.get("fields")
        if (
            not isinstance(fields, (list, tuple)) or len(fields) != 2
            or any(not isinstance(f, str) or not f.strip() for f in fields)
            or fields[0] == fields[1]
        ):
            raise _err(
                "bivariate styling requires 'fields' as two distinct field names"
            )
    if (
        renderer in ("paletted", "palette", "classified", "discrete_classes")
        and style.get("classes") is None
    ):
        raise _err("paletted styling requires 'classes'")


def _validate_enums_and_palettes(
    style: Mapping[str, Any], renderer: str | None,
    library: PresetLibrary | None, *, allow_auto_palette: bool,
) -> tuple[Any, bool]:
    for param, allowed, slug in (
        ("color_space", COLOR_SPACES, False), ("line_style", LINE_STYLES, True),
        ("blend_mode", BLEND_MODES, True), ("marker_shape", MARKER_SHAPES, False),
        ("pattern", SIGNIFICANCE_PATTERNS, False), ("radius_unit", RADIUS_UNITS, False),
    ):
        val = style.get(param)
        if val is not None and _norm_token(val, slug=slug) not in allowed:
            raise _invalid_enum_error(param, val, allowed)
    for param, allowed in (("extend", EXTEND_MODES), ("colorbar", COLORBAR_MODES)):
        if style.get(param) is not None and str(style[param]) not in allowed:
            raise _invalid_enum_error(param, style[param], allowed)
    if style.get("stretch") is not None:
        allowed_st = (
            RGB_STRETCHES if renderer in ("multiband_rgb", "rgb") else RASTER_STRETCHES
        )
        if str(style["stretch"]).strip().lower() not in allowed_st:
            raise _invalid_enum_error("stretch", style["stretch"], allowed_st)
    pspec = style.get("palette")
    if pspec is None or (
        isinstance(pspec, str) and pspec.strip().lower() == "auto"
        and (allow_auto_palette or library is None)
    ):
        return None, False
    if isinstance(pspec, (list, tuple)):
        if len(pspec) < 2:
            raise _err("Custom palette needs at least two colors", "INVALID_PALETTE")
        return {"name": "custom", "kind": "custom_list", "colors": list(pspec)}, True
    if isinstance(pspec, Mapping):
        if pspec.get("colors"):
            colors = pspec["colors"]
            if not isinstance(colors, (list, tuple)) or len(colors) < 2:
                raise _err(
                    "Custom palette needs at least two colors", "INVALID_PALETTE"
                )
            ekind = pspec.get("kind")
            return {
                "name": str(pspec.get("name") or "custom"),
                "kind": str(ekind).lower() if ekind else "custom_list",
                "colors": list(colors),
            }, ekind is None
        pspec = pspec.get("palette") or pspec.get("name")
    if pspec is None or library is None:
        return None, False
    name = str(pspec)
    try:
        pal = library.palette(name)
        return {
            "name": pal.name, "kind": pal.kind.lower(), "colors": list(pal.colors)
        }, False
    except PresetError as exc:
        suggestions = _suggest(name, library.palettes.keys())
        hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
        details = dict(exc.details or {}, suggestions=suggestions)
        raise StylingError(
            f"{exc}.{hint}" if hint else str(exc), code=exc.code, details=details
        ) from exc


def _resolve_semantics_and_center(
    style: Mapping[str, Any], renderer: str | None,
    palette_info: Mapping[str, Any] | None, is_custom_untyped: bool,
    library: PresetLibrary | None,
) -> tuple[str | None, float | None, bool, list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    raw_sem, div_flag = style.get("semantics"), style.get("diverging")
    if div_flag is not None and not isinstance(div_flag, bool):
        raise _err("diverging must be a boolean")
    if raw_sem is not None:
        if (
            not isinstance(raw_sem, str)
            or raw_sem.strip().lower() not in SEMANTIC_MODES
        ):
            raise _invalid_enum_error("semantics", raw_sem, SEMANTIC_MODES)
        semantics = raw_sem.strip().lower()
        if div_flag is True and semantics not in ("diverging", "ratio"):
            raise _err(f"diverging=True conflicts with semantics={semantics!r}")
    else:
        semantics = "diverging" if div_flag is True else None
    raw_center = style.get("center") if "center" in style else style.get("midpoint")
    center_explicit = raw_center is not None
    center = _require_finite_number(raw_center, "center") if center_explicit else None
    if semantics in ("sequential", "categorical") and center_explicit:
        raise _err(
            f"center/midpoint requires diverging or ratio semantics, not {semantics!r}"
        )
    if semantics is None and center_explicit:
        semantics = "diverging"
    if semantics in ("diverging", "ratio"):
        allowed_sem = (
            "graduated", "graduation", "singleband_pseudocolor", "pseudocolor", "single"
        )
        if renderer is not None and renderer not in allowed_sem:
            raise _err(f"semantics={semantics!r} does not apply to {renderer!r}")
        if center is None:
            center = 1.0 if semantics == "ratio" else 0.0
        if semantics == "ratio" and center <= 0.0:
            raise _err(
                "Ratio semantics require positive center (e.g. 1 or 100); "
                "use semantics='diverging' for values centered at 0.",
                "INVALID_CENTER", center=center, semantics=semantics,
            )
        if palette_info is not None:
            pkind = palette_info["kind"]
            if pkind not in ("diverging", "custom_list"):
                div_names = (
                    sorted(p.name for p in library.palettes.values()
                           if p.kind.lower() == "diverging")
                    if library is not None else [
                        "brewer_rdbu", "brewer_spectral",
                        "crameri_roma", "crameri_vik",
                    ]
                )
                raise _err(
                    f"Palette '{palette_info['name']}' (kind='{pkind}') conflicts "
                    f"with semantics='{semantics}'. Use diverging: {div_names}.",
                    "PALETTE_SEMANTIC_CONFLICT", palette=palette_info["name"],
                    palette_kind=pkind, semantics=semantics,
                    suggested_palettes=div_names,
                )
            if is_custom_untyped:
                warnings.append(_risk_warn(
                    "CUSTOM_PALETTE_SEMANTICS_UNVERIFIED",
                    f"Custom list with semantics='{semantics}' lacks kind='diverging'.",
                    "Pass palette={'colors': [...], 'kind': 'diverging'} or override.",
                ))
    return semantics, center, center_explicit, warnings


def _infer_static_range(style: Mapping[str, Any]) -> tuple[float, float] | None:
    if style.get("min_value") is not None and style.get("max_value") is not None:
        return float(style["min_value"]), float(style["max_value"])
    breaks = style.get("breaks")
    if (
        isinstance(breaks, Sequence) and not isinstance(breaks, (str, bytes))
        and len(breaks) >= 2
    ):
        return float(breaks[0]), float(breaks[-1])
    return None


def _risk_warn(code: str, message: str, suggestion: str) -> dict[str, Any]:
    return {
        "code": code, "message": message, "suggestion": suggestion, "overridable": True
    }


def _check_range_risks(
    style: Mapping[str, Any], semantics: str | None, center: float | None,
    center_explicit: bool, palette_info: Mapping[str, Any] | None,
    data_range: tuple[float, float] | None,
) -> list[dict[str, Any]]:
    if data_range is None or not all(math.isfinite(v) for v in data_range):
        return []
    lo, hi = data_range
    warnings: list[dict[str, Any]] = []
    if semantics in ("diverging", "ratio") and center is not None:
        if semantics == "ratio" and lo <= 0.0:
            warnings.append(_risk_warn(
                "RATIO_NON_POSITIVE_VALUES",
                f"Ratio layer includes non-positive minimum value {lo:g}.",
                "Verify ratio domain (> 0) or switch to semantics='diverging'.",
            ))
        if center < lo or center > hi:
            warnings.append(_risk_warn(
                "CENTER_OUTSIDE_RANGE",
                f"Center {center:g} lies outside data range [{lo:g}, {hi:g}].",
                "Confirm custom center or override if part of a shared multi-panel.",
            ))
        elif not center_explicit and (lo >= center or hi <= center):
            warnings.append(_risk_warn(
                "UNSPECIFIED_CENTER_ON_ONE_SIDED_DATA",
                f"Default {semantics} center {center:g} hits [{lo:g}, {hi:g}] edge.",
                "Specify an explicit 'center' or switch to sequential semantics.",
            ))
        elif lo < center < hi:
            span_min = max(1e-12, min(center - lo, hi - center))
            ratio = max(center - lo, hi - center) / span_min
            if (
                ratio > 3.0 and style.get("min_value") is None
                and style.get("breaks") is None
            ):
                warnings.append(_risk_warn(
                    "ASYMMETRIC_DIVERGING_RANGE",
                    f"Range [{lo:g}, {hi:g}] is asymmetric around "
                    f"{center:g} ({ratio:.1f}x).",
                    "Provide symmetric min_value/max_value or override_warnings=True.",
                ))
        breaks = style.get("breaks")
        if (
            isinstance(breaks, Sequence) and not isinstance(breaks, (str, bytes))
            and lo < center < hi
            and not any(
                math.isclose(float(b), center, rel_tol=1e-9, abs_tol=1e-9)
                for b in breaks
            )
        ):
            warnings.append(_risk_warn(
                "DIVERGING_CENTER_NOT_IN_BREAKS",
                f"Custom breaks do not include diverging center {center:g}.",
                f"Include {center:g} in 'breaks' so classes split at the midpoint.",
            ))
    elif (
        semantics is None and palette_info is not None
        and palette_info["kind"] == "diverging"
    ):
        pname = palette_info["name"]
        msg = (
            f"Diverging palette '{pname}' on [{lo:g}, {hi:g}] has no declared center."
            if lo < 0.0 < hi
            else f"Diverging palette '{pname}' on [{lo:g}, {hi:g}] lacks semantics."
        )
        warnings.append(_risk_warn(
            "IMPLICIT_DIVERGING_PALETTE_RISK", msg,
            "Set semantics='diverging' and center=0 (or custom), or override_warnings.",
        ))
    return warnings


def _require_layer_field(
    fields_obj: Any, available: list[str], name: str,
    layer_name: str, label: str = "Field",
) -> int:
    idx = fields_obj.indexOf(name)
    if idx < 0:
        suggestions = _suggest(name, available)
        hint = f" Did you mean '{suggestions[0]}'?" if suggestions else ""
        raise _err(
            f"{label} '{name}' does not exist in layer '{layer_name}'.{hint}",
            "UNKNOWN_FIELD", field=name, available=available, suggestions=suggestions,
        )
    return idx


def _validate_vector_fields(
    style: Mapping[str, Any], layer: Any, geom: int, geom_name: str
) -> None:
    fields_obj = layer.fields()
    available = [f.name() for f in fields_obj]
    for fkey in ("field", "weight_field", "label_field"):
        fname = style.get(fkey)
        if fname is not None and str(fname).strip():
            _require_layer_field(
                fields_obj, available, str(fname).strip(), layer.name()
            )
    if isinstance(style.get("fields"), (list, tuple)):
        for fname in style["fields"]:
            if not isinstance(fname, str) or not fname.strip():
                continue
            idx = _require_layer_field(fields_obj, available, fname, layer.name())
            if not fields_obj.field(idx).isNumeric():
                raise _err(
                    f"Field '{fname}' is not numeric; bivariate needs numeric fields.",
                    field=fname,
                    numeric_fields=[f.name() for f in fields_obj if f.isNumeric()],
                )
    if isinstance(style.get("labels"), Mapping):
        lcfg = style["labels"]
        for lkey in ("field", "rank_field", "group_field"):
            lname = lcfg.get(lkey)
            if lname is not None and str(lname).strip():
                _require_layer_field(
                    fields_obj, available, str(lname).strip(),
                    layer.name(), label=f"Label {lkey}",
                )
        if lcfg.get("spread_points") and geom != 0:
            raise _err(
                f"labels.spread_points requires Point geometry, got {geom_name}",
                "GEOMETRY_MISMATCH",
            )
        if (
            lcfg.get("role") in ("river", "tributary")
            or lcfg.get("line_side") is not None
            or lcfg.get("repeat_mm") is not None
        ) and geom != 1:
            raise _err(
                f"Line label options require Line geometry, got {geom_name}",
                "GEOMETRY_MISMATCH",
            )


def _validate_layer_context(
    style: Mapping[str, Any], renderer: str | None, layer: Any, layer_type: str | None
) -> None:
    is_raster = (
        layer_type == "raster"
        if layer_type is not None else hasattr(layer, "bandCount")
    )
    if is_raster:
        if renderer is not None and renderer not in RASTER_RENDERERS:
            raise _err(
                f"Renderer '{renderer}' is for vector, not raster. "
                f"Supported: {sorted(set(RASTER_RENDERERS))}",
                "WRONG_LAYER_TYPE", renderer=renderer, layer_type="raster",
            )
        bad = sorted(k for k in style if k in _VECTOR_ONLY_KEYS)
        if bad:
            raise _err(
                f"Vector-only parameter(s) {bad} cannot be used on a raster layer.",
                "WRONG_LAYER_TYPE", parameters=bad,
            )
        return
    if renderer is not None and renderer not in VECTOR_RENDERERS:
        raise _err(
            f"Renderer '{renderer}' is for raster, not vector. "
            f"Supported: {sorted(set(VECTOR_RENDERERS))}",
            "WRONG_LAYER_TYPE", renderer=renderer, layer_type="vector",
        )
    bad = sorted(k for k in style if k in _RASTER_ONLY_KEYS)
    if bad:
        raise _err(
            f"Raster-only parameter(s) {bad} cannot be used on a vector layer.",
            "WRONG_LAYER_TYPE", parameters=bad,
        )
    geom = int(layer.geometryType())
    gn = _GEOMETRY_NAMES.get(geom, str(geom))
    casing = style.get("casing_mm") is not None or style.get("casing_color") is not None
    checks = (
        (renderer in ("heatmap", "heat_map") and geom != 0,
         f"heatmap requires Point geometry, got {gn}", "WRONG_LAYER_TYPE"),
        (renderer in ("bivariate", "significance") and geom != 2,
         f"{renderer} requires Polygon geometry, got {gn}", "WRONG_LAYER_TYPE"),
        (style.get("marker_shape") is not None and geom != 0,
         f"marker_shape requires Point geometry, got {gn}", "GEOMETRY_MISMATCH"),
        (casing and geom != 1, f"casing requires Line, got {gn}", "GEOMETRY_MISMATCH"),
        (style.get("line_style") is not None and geom == 0,
         "line_style requires Line or Polygon, got Point", "GEOMETRY_MISMATCH"),
        (style.get("tiny_polygon_stroke") not in (None, False) and geom != 2,
         f"tiny_polygon_stroke requires Polygon, got {gn}", "GEOMETRY_MISMATCH"),
    )
    for bad_g, msg, code in checks:
        if bad_g:
            raise _err(msg, code, geometry_type=geom)
    _validate_vector_fields(style, layer, geom, gn)


def _filter_warnings(
    warnings: list[dict[str, Any]], style: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_ov = style.get("override_warnings", style.get("ignore_warnings"))
    if raw_ov is not None and not isinstance(raw_ov, (bool, list, tuple)):
        raise _err("override_warnings must be a boolean or list of warning codes")
    strict = style.get("strict", False)
    if not isinstance(strict, bool):
        raise _err("strict must be a boolean")
    if raw_ov is True:
        return [], [w["code"] for w in warnings]
    sup = (
        {str(c).strip().upper() for c in raw_ov}
        if isinstance(raw_ov, (list, tuple)) else set()
    )
    codes = [str(w["code"]).upper() for w in warnings]
    remaining = [w for w, c in zip(warnings, codes) if c not in sup]
    overridden = [c for c in codes if c in sup]
    if strict and remaining:
        raise _err(
            "Styling validation failed in strict mode: "
            + "; ".join(w["message"] for w in remaining),
            "STYLING_WARNING_AS_ERROR", warnings=remaining,
        )
    return remaining, overridden


def _validate_qml_style(style: Mapping[str, Any], layer: Any) -> ValidationResult:
    if style.get("opacity") is not None:
        _require_finite_number(style["opacity"], "opacity", min_val=0.0, max_val=100.0)
    if style.get("blend_mode") is not None:
        if _norm_token(style["blend_mode"], slug=True) not in BLEND_MODES:
            raise _invalid_enum_error("blend_mode", style["blend_mode"], BLEND_MODES)
    if isinstance(style.get("labels"), Mapping):
        _validate_labels_dict(style["labels"])
        if layer is not None:
            geom = int(layer.geometryType())
            _validate_vector_fields(
                style, layer, geom, _GEOMETRY_NAMES.get(geom, "unknown")
            )
    return ValidationResult()


def _validate_labels_option(
    labels_val: Any, renderer: str | None, layer_type: str | None
) -> None:
    if labels_val is None:
        return
    if isinstance(labels_val, Mapping):
        is_raster_hint = layer_type == "raster" or renderer in (
            "singleband_pseudocolor", "pseudocolor"
        )
        has_idx = bool(labels_val) and all(
            isinstance(k, int) or str(k).isdigit() for k in labels_val
        )
        if not is_raster_hint and not (renderer in ("single", None) and has_idx):
            _validate_labels_dict(labels_val)
        return
    if not (
        isinstance(labels_val, Sequence) and not isinstance(labels_val, (str, bytes))
        and renderer in ("singleband_pseudocolor", "pseudocolor", "single", None)
    ):
        raise _err("labels must be an object or raster label list")


def validate_style_spec(
    style: Any, *, library: PresetLibrary | None = None,
    layer: Any = None, layer_type: str | None = None,
    allow_auto_palette: bool = False, allow_empty: bool = False,
    data_range: tuple[float, float] | None = None,
) -> ValidationResult:
    """Validate an inline style dict uniformly for ``style_layer`` and layouts."""
    if not isinstance(style, Mapping):
        raise _err("style must be an object")
    if not style:
        if allow_empty:
            return ValidationResult()
        raise _err("style must be a non-empty object")
    for key in style:
        if str(key) not in STYLE_KEYS:
            raise _unknown_key_error(str(key), STYLE_KEYS, context="style")
    if style.get("qml_path"):
        return _validate_qml_style(style, layer)
    raw_renderer = style.get("renderer") or style.get("type")
    renderer = str(raw_renderer).strip().lower() if raw_renderer is not None else None
    if renderer is not None and renderer not in ALL_RENDERERS:
        raise _invalid_enum_error(
            "renderer", raw_renderer, RENDERER_SUGGESTION_TARGETS,
            code="UNSUPPORTED_RENDERER",
        )
    number_format = normalize_number_format(style.get("number_format"))
    _validate_numeric_options(style, renderer)
    _validate_classification_options(style, renderer)
    _validate_renderer_requirements(style, renderer)
    _validate_labels_option(style.get("labels"), renderer, layer_type)
    palette_info, is_custom_untyped = _validate_enums_and_palettes(
        style, renderer, library, allow_auto_palette=allow_auto_palette
    )
    semantics, center, center_explicit, sem_warnings = _resolve_semantics_and_center(
        style, renderer, palette_info, is_custom_untyped, library
    )
    raw_w = (
        style["stroke_width"] if style.get("stroke_width") is not None
        else style.get("width")
    )
    tiny_cfg = normalize_tiny_polygon_stroke(
        style.get("tiny_polygon_stroke"),
        base_stroke_width=float(raw_w) if raw_w is not None else None,
        base_stroke_color=style.get("stroke_color"),
    )
    if layer is not None:
        _validate_layer_context(style, renderer, layer, layer_type)
    eff_range = data_range if data_range is not None else _infer_static_range(style)
    risk_warnings = _check_range_risks(
        style, semantics, center, center_explicit, palette_info, eff_range
    )
    remaining, overridden = _filter_warnings([*sem_warnings, *risk_warnings], style)
    return ValidationResult(
        renderer=renderer, semantics=semantics, center=center,
        center_explicit=center_explicit, number_format=number_format,
        warnings=remaining, overridden_warnings=overridden,
        tiny_polygon_stroke=tiny_cfg,
    )
