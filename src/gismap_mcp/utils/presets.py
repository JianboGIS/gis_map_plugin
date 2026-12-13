"""Config-driven cartography presets.

All palettes, layout definitions and ``.qpt`` templates are external files so
users can override or extend them without touching Python:

1. built-ins live in :mod:`gismap_mcp.templates`
2. a user directory is merged on top.  It is resolved from, in order,
   ``GISMAP_PRESETS_DIR`` and ``~/.gismap/presets``.
3. same-name user entries replace built-ins; extra entries are appended.

The module is deliberately pure-Python (no PyQGIS imports) so it can be unit
tested inside the MCP virtualenv and reused by the worker.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

PACKAGE_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
PALETTES_FILE = "palettes.json"
LAYOUTS_FILE = "layout_presets.json"
QPT_SUFFIX = ".qpt"
ENV_PRESETS_DIR = "GISMAP_PRESETS_DIR"
USER_PRESETS_DIR = Path.home() / ".gismap" / "presets"


class PresetError(ValueError):
    """Invalid or missing cartography preset."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PRESET_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


@dataclass(frozen=True)
class Palette:
    name: str
    colors: tuple[str, ...]
    label: str = ""
    kind: str = "sequential"
    colorblind_friendly: bool = False
    source: str = "builtin"

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label or self.name,
            "kind": self.kind,
            "colorblind_friendly": self.colorblind_friendly,
            "colors": list(self.colors),
            "source": self.source,
        }


@dataclass(frozen=True)
class LayoutPreset:
    name: str
    label: str
    category: str
    page: dict[str, Any]
    margins_mm: dict[str, float]
    dpi: int
    fonts: dict[str, float]
    columns: int = 1
    rows: int = 1
    map_gap_mm: float = 4.0
    map_cells: tuple[dict[str, Any], ...] = ()
    map: dict[str, Any] = field(default_factory=dict)
    title: dict[str, Any] = field(default_factory=dict)
    subtitle: dict[str, Any] = field(default_factory=dict)
    legend: dict[str, Any] = field(default_factory=dict)
    north_arrow: dict[str, Any] = field(default_factory=dict)
    scale_bar: dict[str, Any] = field(default_factory=dict)
    grid: dict[str, Any] = field(default_factory=dict)
    footer: dict[str, Any] = field(default_factory=dict)
    panel_labels: tuple[str, ...] = ()
    panel_label_pt: float = 8.0
    panel_label_style: dict[str, Any] = field(default_factory=dict)
    dpi_options: tuple[int, ...] = (300,)
    source: str = "builtin"

    @property
    def width_mm(self) -> float:
        return float(self.page["width_mm"])

    @property
    def height_mm(self) -> float:
        return float(self.page["height_mm"])

    @property
    def map_count(self) -> int:
        return len(self.map_cells) or max(1, self.columns * self.rows)

    def font(self, key: str, default: float = 8.0) -> float:
        value = self.fonts.get(key, default)
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "category": self.category,
            "page": dict(self.page),
            "margins_mm": dict(self.margins_mm),
            "dpi": self.dpi,
            "dpi_options": list(self.dpi_options),
            "fonts": dict(self.fonts),
            "columns": self.columns,
            "rows": self.rows,
            "map_gap_mm": self.map_gap_mm,
            "map_cells": [dict(cell) for cell in self.map_cells],
            "map": dict(self.map),
            "title": dict(self.title),
            "subtitle": dict(self.subtitle),
            "legend": dict(self.legend),
            "north_arrow": dict(self.north_arrow),
            "scale_bar": dict(self.scale_bar),
            "grid": dict(self.grid),
            "footer": dict(self.footer),
            "panel_labels": list(self.panel_labels),
            "panel_label_pt": self.panel_label_pt,
            "panel_label_style": dict(self.panel_label_style),
            "source": self.source,
        }


@dataclass(frozen=True)
class PresetLibrary:
    palettes: dict[str, Palette]
    layouts: dict[str, LayoutPreset]
    qpt_templates: dict[str, Path]
    builtin_dir: Path
    user_dir: Path | None = None

    def palette(self, name: str) -> Palette:
        key = str(name or "").strip()
        if key not in self.palettes:
            # tolerate case differences
            lowered = {k.lower(): v for k, v in self.palettes.items()}
            if key.lower() in lowered:
                return lowered[key.lower()]
            raise PresetError(
                f"Unknown palette '{name}'",
                code="UNKNOWN_PALETTE",
                details={"available": sorted(self.palettes)},
            )
        return self.palettes[key]

    def layout(self, name: str) -> LayoutPreset:
        key = str(name or "").strip()
        if key not in self.layouts:
            lowered = {k.lower(): v for k, v in self.layouts.items()}
            if key.lower() in lowered:
                return lowered[key.lower()]
            raise PresetError(
                f"Unknown layout preset '{name}'",
                code="UNKNOWN_LAYOUT_PRESET",
                details={"available": sorted(self.layouts)},
            )
        return self.layouts[key]

    def qpt(self, name_or_path: str) -> Path:
        raw = str(name_or_path or "").strip()
        if not raw:
            raise PresetError("Template name is empty", code="UNKNOWN_QPT_TEMPLATE")
        direct = Path(raw).expanduser()
        if direct.is_file():
            return direct.resolve()
        key = direct.name
        for candidate in (key, key + QPT_SUFFIX):
            if candidate in self.qpt_templates:
                return self.qpt_templates[candidate]
            candidate_path = self.builtin_dir / candidate
            if candidate_path.is_file():
                return candidate_path
            if self.user_dir is not None and (self.user_dir / candidate).is_file():
                return (self.user_dir / candidate).resolve()
        raise PresetError(
            f"Unknown .qpt template '{name_or_path}'",
            code="UNKNOWN_QPT_TEMPLATE",
            details={"available": sorted(self.qpt_templates)},
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "palettes": [p.as_dict() for p in self.palettes.values()],
            "layout_presets": [p.as_dict() for p in self.layouts.values()],
            "qpt_templates": [
                {
                    "name": name,
                    "path": str(path),
                    "source": "user"
                    if self.user_dir and path.is_relative_to(self.user_dir)
                    else "builtin",
                }
                for name, path in sorted(self.qpt_templates.items())
            ],
            "builtin_dir": str(self.builtin_dir),
            "user_dir": str(self.user_dir) if self.user_dir else None,
        }


def default_user_presets_dir() -> Path | None:
    """Return the active user preset directory, if one exists or is requested."""

    env_value = os.environ.get(ENV_PRESETS_DIR)
    if env_value:
        return Path(env_value).expanduser()
    if USER_PRESETS_DIR.is_dir():
        return USER_PRESETS_DIR
    return None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PresetError(
            f"Could not read preset file {path}: {exc}",
            code="PRESET_READ_ERROR",
            details={"path": str(path)},
        ) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PresetError(
            f"Invalid JSON in preset file {path}: {exc}",
            code="PRESET_JSON_ERROR",
            details={"path": str(path), "line": exc.lineno, "column": exc.colno},
        ) from exc
    if not isinstance(data, dict):
        raise PresetError(
            f"Preset file must contain a JSON object: {path}",
            code="PRESET_JSON_ERROR",
            details={"path": str(path)},
        )
    return data


def _palette_entries(data: Mapping[str, Any]) -> dict[str, Any]:
    entries = data.get("palettes", data)
    if not isinstance(entries, dict):
        raise PresetError("'palettes' must be an object", code="PRESET_JSON_ERROR")
    return {
        str(k): v
        for k, v in entries.items()
        if str(k) not in {"version", "description"}
    }


def _layout_entries(data: Mapping[str, Any]) -> dict[str, Any]:
    entries = data.get("presets", data.get("layouts", data))
    if not isinstance(entries, dict):
        raise PresetError("'presets' must be an object", code="PRESET_JSON_ERROR")
    return {
        str(k): v
        for k, v in entries.items()
        if str(k) not in {"version", "description", "defaults"}
    }


def _normalise_palette(name: str, raw: Any, source: str) -> Palette:
    if isinstance(raw, list):
        raw = {"colors": raw}
    if not isinstance(raw, dict):
        raise PresetError(
            f"Palette '{name}' must be an object", code="PRESET_JSON_ERROR"
        )
    colors = raw.get("colors")
    if not isinstance(colors, list) or len(colors) < 2:
        raise PresetError(
            f"Palette '{name}' needs at least two colors",
            code="PRESET_JSON_ERROR",
            details={"palette": name},
        )
    cleaned: list[str] = []
    for color in colors:
        text = str(color).strip()
        if not text.startswith("#") or len(text) not in (4, 7, 9):
            raise PresetError(
                f"Palette '{name}' contains an invalid hex color: {color!r}",
                code="PRESET_JSON_ERROR",
                details={"palette": name},
            )
        cleaned.append(text.upper() if len(text) == 4 else text)
    return Palette(
        name=name,
        colors=tuple(cleaned),
        label=str(raw.get("label") or name),
        kind=str(raw.get("kind") or "sequential"),
        colorblind_friendly=bool(raw.get("colorblind_friendly", False)),
        source=source,
    )


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalise_layout(name: str, raw: Any, source: str) -> LayoutPreset:
    if not isinstance(raw, dict):
        raise PresetError(
            f"Layout preset '{name}' must be an object", code="PRESET_JSON_ERROR"
        )
    page = raw.get("page")
    if not isinstance(page, dict):
        raise PresetError(
            f"Layout preset '{name}' is missing a 'page' object",
            code="PRESET_JSON_ERROR",
            details={"preset": name},
        )
    width = _number(page.get("width_mm"), 0)
    height = _number(page.get("height_mm"), 0)
    if width <= 0 or height <= 0:
        raise PresetError(
            f"Layout preset '{name}' needs positive width_mm/height_mm",
            code="PRESET_JSON_ERROR",
            details={"preset": name},
        )
    margins = raw.get("margins_mm") or {}
    if isinstance(margins, (int, float)):
        margins = {side: margins for side in ("top", "right", "bottom", "left")}
    if not isinstance(margins, dict):
        margins = {}
    margin_values = {
        side: _number(margins.get(side), 5.0)
        for side in ("top", "right", "bottom", "left")
    }
    fonts = raw.get("fonts") or {}
    if not isinstance(fonts, dict):
        fonts = {}
    columns = int(_number(raw.get("columns"), 1))
    rows = int(_number(raw.get("rows"), 1))
    cells_raw = raw.get("map_cells") or []
    cells: list[dict[str, Any]] = []
    if isinstance(cells_raw, list):
        for index, cell in enumerate(cells_raw):
            if not isinstance(cell, dict):
                continue
            cells.append(
                {
                    "row": int(_number(cell.get("row"), 0)),
                    "col": int(_number(cell.get("col"), 0)),
                    "row_span": max(1, int(_number(cell.get("row_span"), 1))),
                    "col_span": max(1, int(_number(cell.get("col_span"), 1))),
                    "name": str(cell.get("name") or f"map_{index + 1}"),
                }
            )
    if not cells:
        cells = [
            {
                "row": r,
                "col": c,
                "row_span": 1,
                "col_span": 1,
                "name": f"map_{r * max(1, columns) + c + 1}",
            }
            for r in range(max(1, rows))
            for c in range(max(1, columns))
        ]

    def section(key: str) -> dict[str, Any]:
        value = raw.get(key)
        return dict(value) if isinstance(value, dict) else {}

    panel_labels_raw = raw.get("panel_labels") or []
    if isinstance(panel_labels_raw, str):
        panel_labels_raw = [panel_labels_raw]
    panel_labels = (
        tuple(str(value) for value in panel_labels_raw)
        if isinstance(panel_labels_raw, (list, tuple))
        else ()
    )
    panel_label_style = raw.get("panel_label_style")
    if not isinstance(panel_label_style, dict):
        panel_label_style = {}

    dpi_values = raw.get("dpi_options") or [raw.get("dpi", 300)]
    dpi_options = tuple(
        sorted({int(_number(v, 300)) for v in dpi_values if _number(v, 0) > 0})
    ) or (300,)
    return LayoutPreset(
        name=name,
        label=str(raw.get("label") or name),
        category=str(raw.get("category") or "generic"),
        page={
            "width_mm": width,
            "height_mm": height,
            "orientation": str(
                page.get("orientation")
                or ("landscape" if width > height else "portrait")
            ),
        },
        margins_mm=margin_values,
        dpi=int(_number(raw.get("dpi"), 300)),
        fonts={str(k): _number(v, 8.0) for k, v in fonts.items()},
        columns=max(1, columns),
        rows=max(1, rows),
        map_gap_mm=_number(raw.get("map_gap_mm"), 4.0),
        map_cells=tuple(cells),
        map=section("map"),
        title=section("title"),
        subtitle=section("subtitle"),
        legend=section("legend"),
        north_arrow=section("north_arrow"),
        scale_bar=section("scale_bar"),
        grid=section("grid"),
        footer=section("footer"),
        panel_labels=panel_labels,
        panel_label_pt=_number(raw.get("panel_label_pt"), 8.0),
        panel_label_style=dict(panel_label_style),
        dpi_options=dpi_options,
        source=source,
    )


def _discover_qpt(directory: Path | None) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if directory is None or not directory.is_dir():
        return found
    for path in sorted(directory.glob("*" + QPT_SUFFIX)):
        if path.is_file():
            found[path.name] = path.resolve()
            found.setdefault(path.stem, path.resolve())
    return found


_PRESET_CACHE: dict[tuple[Any, ...], PresetLibrary] = {}
_PRESET_CACHE_MAX = 8


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        if path.is_file():
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return None


def load_presets(
    user_dir: str | os.PathLike[str] | None = None,
    *,
    builtin_dir: str | os.PathLike[str] | None = None,
) -> PresetLibrary:
    """Load and merge built-in + user presets.

    ``user_dir`` defaults to :func:`default_user_presets_dir` so tests can pass
    an explicit temporary directory without mutating the environment.
    """

    base = (
        Path(builtin_dir).resolve()
        if builtin_dir is not None
        else PACKAGE_TEMPLATES_DIR
    )
    if user_dir is None:
        resolved_user = default_user_presets_dir()
    else:
        resolved_user = Path(user_dir).expanduser()
    if resolved_user is not None and not resolved_user.is_dir():
        # An explicitly configured but absent directory is not an error; it
        # simply contributes nothing.  This keeps CI setups simple.
        resolved_user = resolved_user if resolved_user.exists() else None

    builtin_palettes = base / PALETTES_FILE
    builtin_layouts = base / LAYOUTS_FILE
    user_palettes = resolved_user / PALETTES_FILE if resolved_user is not None else None
    user_layouts = resolved_user / LAYOUTS_FILE if resolved_user is not None else None
    qpt_base_sig = (
        tuple(sorted((p.name, _stat_sig(p)) for p in base.glob(f"*{QPT_SUFFIX}")))
        if base.is_dir()
        else ()
    )
    qpt_user_sig = (
        tuple(
            sorted((p.name, _stat_sig(p)) for p in resolved_user.glob(f"*{QPT_SUFFIX}"))
        )
        if resolved_user is not None and resolved_user.is_dir()
        else ()
    )
    cache_key = (
        str(base),
        str(resolved_user) if resolved_user is not None else None,
        _stat_sig(builtin_palettes),
        _stat_sig(builtin_layouts),
        _stat_sig(user_palettes) if user_palettes is not None else None,
        _stat_sig(user_layouts) if user_layouts is not None else None,
        qpt_base_sig,
        qpt_user_sig,
    )
    cached = _PRESET_CACHE.get(cache_key)
    if cached is not None:
        return cached

    palettes: dict[str, Palette] = {}
    if builtin_palettes.is_file():
        for name, raw in _palette_entries(_read_json(builtin_palettes)).items():
            palettes[name] = _normalise_palette(name, raw, "builtin")

    layouts: dict[str, LayoutPreset] = {}
    if builtin_layouts.is_file():
        entries = _layout_entries(_read_json(builtin_layouts))
        for name, raw in entries.items():
            # Journal variants reuse a single built-in geometry. Lists replace
            # whole lists, while a partial section inherits unspecified fields.
            if isinstance(raw, dict) and raw.get("base"):
                base_layout = entries[raw["base"]]
                raw = {
                    **base_layout,
                    **{
                        key: {**base_layout.get(key, {}), **value}
                        if isinstance(value, dict)
                        else value
                        for key, value in raw.items()
                        if key != "base"
                    },
                }
            layouts[name] = _normalise_layout(name, raw, "builtin")

    qpt_templates = _discover_qpt(base)

    if resolved_user is not None:
        if user_palettes is not None and user_palettes.is_file():
            for name, raw in _palette_entries(_read_json(user_palettes)).items():
                palettes[name] = _normalise_palette(name, raw, "user")
        if user_layouts is not None and user_layouts.is_file():
            for name, raw in _layout_entries(_read_json(user_layouts)).items():
                layouts[name] = _normalise_layout(name, raw, "user")
        qpt_templates.update(_discover_qpt(resolved_user))

    if not palettes:
        raise PresetError(
            f"No palettes found in {base}",
            code="PRESET_CONFIG_MISSING",
            details={"builtin_dir": str(base)},
        )
    if not layouts:
        raise PresetError(
            f"No layout presets found in {base}",
            code="PRESET_CONFIG_MISSING",
            details={"builtin_dir": str(base)},
        )
    library = PresetLibrary(
        palettes=palettes,
        layouts=layouts,
        qpt_templates=qpt_templates,
        builtin_dir=base,
        user_dir=resolved_user,
    )
    if len(_PRESET_CACHE) >= _PRESET_CACHE_MAX:
        _PRESET_CACHE.clear()
    _PRESET_CACHE[cache_key] = library
    return library


def palette_colors(name: str, library: PresetLibrary | None = None) -> list[str]:
    """Return the hex colors for *name*."""

    library = library or load_presets()
    return list(library.palette(name).colors)


def layout_preset(name: str, library: PresetLibrary | None = None) -> LayoutPreset:
    library = library or load_presets()
    return library.layout(name)


def list_presets(library: PresetLibrary | None = None) -> dict[str, Any]:
    library = library or load_presets()
    return library.as_dict()


def merge_preset_documents(
    documents: Iterable[Mapping[str, Any]], key: str
) -> dict[str, Any]:
    """Merge several preset documents (used by tests and future config packs)."""

    merged: dict[str, Any] = {}
    for document in documents:
        entries = document.get(key) or {}
        if isinstance(entries, dict):
            merged.update(entries)
    return merged
