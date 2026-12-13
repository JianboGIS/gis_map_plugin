"""Shared print conventions, panel compatibility checks, and evidence from rendered
QGIS items."""

from __future__ import annotations

from dataclasses import replace
import re
from typing import Any, Mapping, Sequence


# Canonical physical-unit tokens for strict cross-panel compatibility checking.
# Only exact synonyms map to the same canonical token; unrelated or uncertain
# units are never silently harmonized.
_UNIT_SYNONYMS: dict[str, str] = {
    "°c": "°c",
    "℃": "°c",
    "degc": "°c",
    "c": "°c",
    "k": "k",
    "kelvin": "k",
    "°f": "°f",
    "℉": "°f",
    "mm": "mm",
    "毫米": "mm",
    "cm": "cm",
    "厘米": "cm",
    "m": "m",
    "米": "m",
    "km": "km",
    "千米": "km",
    "公里": "km",
    "%": "%",
    "％": "%",
    "percent": "%",
    "pct": "%",
    "‰": "‰",
    "m²": "m²",
    "m2": "m²",
    "平方米": "m²",
    "km²": "km²",
    "km2": "km²",
    "平方公里": "km²",
    "平方千米": "km²",
    "ha": "ha",
    "公顷": "ha",
    "mm/yr": "mm/yr",
    "mm/a": "mm/yr",
    "mm/y": "mm/yr",
    "mm yr-1": "mm/yr",
    "mm/d": "mm/d",
    "mm/day": "mm/d",
    "mm/h": "mm/h",
    "m/s": "m/s",
    "m s-1": "m/s",
    "km/h": "km/h",
    "kg/m²": "kg/m²",
    "kg/m2": "kg/m²",
    "g/m²": "g/m²",
    "g/m2": "g/m²",
    "t/ha": "t/ha",
    "t/hm²": "t/ha",
    "t/hm2": "t/ha",
    "mg/l": "mg/l",
    "ug/m³": "ug/m³",
    "μg/m³": "ug/m³",
    "ug/m3": "ug/m³",
    "μg/m3": "ug/m³",
    "ppm": "ppm",
    "ppb": "ppb",
    "w/m²": "w/m²",
    "w/m2": "w/m²",
    "hpa": "hpa",
    "pa": "pa",
    "db": "db",
    "°": "°",
    "deg": "°",
    "rad": "rad",
    "people/km²": "people/km²",
    "people/km2": "people/km²",
    "人/km²": "people/km²",
    "人/km2": "people/km²",
    "元": "cny",
    "万元": "10k_cny",
    "usd": "usd",
}

# Bracketed or trailing slash unit expressions: "(°C)", "[mm/yr]", "（毫米）", "/ km²"
_BRACKET_UNIT_RE = re.compile(
    r"[\(\[（【]\s*([^()\[\]（）【】]{1,24}?)\s*[\)\]）】]\s*$"
)
_SLASH_UNIT_RE = re.compile(r"(?:\s*/\s*)([A-Za-z%％°℃℉μ²³/\-\u4e00-\u9fff]{1,16})\s*$")

# Temporal / scenario / panel labels that legitimately differ across comparable panels
# of the SAME variable (e.g., "Date 0" vs "Date 1", "Scenario A" vs "Scenario B",
# "NDVI 2020" vs "NDVI 2025", "ssp126" vs "ssp585").
_VARIANT_TOKEN_RE = re.compile(
    r"^(?:"
    r"\d+(?:\.\d+)?"
    r"|[a-z]"
    r"|(?:t|s|p|q|m|y|r|c|v|f|fig|panel|date|day|year|yr|month|mon|period|stage|phase|step|case|run|exp|model|scenario|scen|ssp|rcp|epoch|time|season)[-_]?\d*(?:\.\d+)?[a-z]?"
    r"|(?:baseline|control|ctrl|ref|reference|historical|hist|current|present|past|future|projected|proj|before|after|pre|post|obs|observed|sim|simulated|dry|wet|low|mid|high|mean|min|max)"
    r"|(?:spring|summer|autumn|fall|winter|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)"
    r"|(?:情景|场景|方案|时期|年份|阶段|春季|夏季|秋季|冬季|基准|现状|未来|历史|预测|对照|图)"
    r")$",
    re.IGNORECASE,
)


def _canonical_unit(token: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", str(token or "").strip()).lower()
    if not cleaned:
        return None
    if cleaned in _UNIT_SYNONYMS:
        return _UNIT_SYNONYMS[cleaned]
    compact = cleaned.replace(" ", "")
    if compact in _UNIT_SYNONYMS:
        return _UNIT_SYNONYMS[compact]
    return None


def extract_layer_unit(text: str | None) -> str | None:
    """Return a canonical physical unit from a layer/variable name, or ``None``."""
    raw = str(text or "").strip()
    if not raw:
        return None
    match = _BRACKET_UNIT_RE.search(raw)
    if match:
        unit = _canonical_unit(match.group(1))
        if unit is not None:
            return unit
    # Also inspect any parenthesized/bracketed unit anywhere in the name
    for inner in re.findall(
        r"[\(\[（【]\s*([^()\[\]（）【】]{1,24}?)\s*[\)\]）】]", raw
    ):
        unit = _canonical_unit(inner)
        if unit is not None:
            return unit
    slash = _SLASH_UNIT_RE.search(raw)
    if slash:
        unit = _canonical_unit(slash.group(1))
        if unit is not None:
            return unit
    return None


def strip_layer_unit(text: str | None) -> str:
    """Remove trailing or bracketed physical-unit annotations from a layer name."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    out = _BRACKET_UNIT_RE.sub(
        lambda m: "" if _canonical_unit(m.group(1)) is not None else m.group(0),
        raw,
    )
    out = _SLASH_UNIT_RE.sub(
        lambda m: "" if _canonical_unit(m.group(1)) is not None else m.group(0),
        out,
    )
    return out.strip()


def normalize_variable_stem(text: str | None) -> str:
    """Strip units and temporal/scenario tokens to identify the core variable stem.

    Examples:
    * ``"Date 0"`` / ``"Date 1"`` -> ``""`` (pure temporal/scenario label)
    * ``"NDVI 2020"`` / ``"NDVI 2025"`` -> ``"ndvi"``
    * ``"Temperature (°C)"`` -> ``"temperature"``
    * ``"Precipitation (mm)"`` -> ``"precipitation"``
    * ``"气温_2020"`` -> ``"气温"``
    """
    base = strip_layer_unit(text)
    if not base:
        return ""
    # Drop leading panel letters like "(a) " or "a. "
    base = re.sub(r"^\s*[\(\[（]?[a-zA-Z][\)\]）.]?\s+", "", base)
    # Split on whitespace, underscores, hyphens, colons, middle dots, and slashes
    raw_tokens = [tok for tok in re.split(r"[\s_\-:：·•,，;；/\\]+", base) if tok]
    kept: list[str] = []
    for tok in raw_tokens:
        # Remove leading/trailing year+年 or scenario prefixes/suffixes in CJK strings
        cjk_stripped = re.sub(r"^(?:19|20)\d{2}年?", "", tok)
        cjk_stripped = re.sub(r"(?:19|20)\d{2}年?$", "", cjk_stripped)
        cjk_stripped = re.sub(
            r"^(?:情景|场景|方案|时期|年份|阶段)[一二三四五六\dA-Za-z]*",
            "",
            cjk_stripped,
        )
        cjk_stripped = re.sub(
            r"(?:情景|场景|方案|时期|年份|阶段)[一二三四五六\dA-Za-z]*$",
            "",
            cjk_stripped,
        )
        if not cjk_stripped:
            continue
        if _VARIANT_TOKEN_RE.fullmatch(cjk_stripped):
            continue
        trimmed = re.sub(r"(?:19|20)\d{2}$", "", cjk_stripped)
        if not trimmed or _VARIANT_TOKEN_RE.fullmatch(trimmed):
            continue
        kept.append(trimmed.lower())
    return " ".join(kept)


def shared_legend_label(names: Sequence[str]) -> str | None:
    """Derive the shared legend label without scenario suffixes.

    Return None when names have no shared variable stem.
    """
    cleaned = [str(n or "").strip() for n in names if str(n or "").strip()]
    if not cleaned:
        return None
    if len(set(cleaned)) == 1:
        return cleaned[0]
    stem = normalize_variable_stem(cleaned[0])
    if not stem or any(normalize_variable_stem(n) != stem for n in cleaned[1:]):
        return None
    # Preserve original capitalization/CJK from the first name by stripping only
    # the trailing scenario/temporal tokens while keeping any explicit unit suffix.
    unit_match = _BRACKET_UNIT_RE.search(cleaned[0])
    unit_suffix = (
        f" {unit_match.group(0).strip()}"
        if (unit_match and _canonical_unit(unit_match.group(1)))
        else ""
    )
    base = strip_layer_unit(cleaned[0])
    base = re.sub(r"^\s*[\(\[（]?[a-zA-Z][\)\]）.]?\s+", "", base)
    tokens = [t for t in re.split(r"[\s_\-:：·•]+", base) if t]
    kept: list[str] = []
    for tok in tokens:
        cjk_stripped = re.sub(r"^(?:19|20)\d{2}年?", "", tok)
        cjk_stripped = re.sub(r"(?:19|20)\d{2}年?$", "", cjk_stripped)
        cjk_stripped = re.sub(
            r"^(?:情景|场景|方案|时期|年份|阶段)[一二三四五六\dA-Za-z]*",
            "",
            cjk_stripped,
        )
        cjk_stripped = re.sub(
            r"(?:情景|场景|方案|时期|年份|阶段)[一二三四五六\dA-Za-z]*$",
            "",
            cjk_stripped,
        )
        if not cjk_stripped or _VARIANT_TOKEN_RE.fullmatch(cjk_stripped):
            continue
        trimmed = re.sub(r"(?:19|20)\d{2}$", "", cjk_stripped)
        if not trimmed or _VARIANT_TOKEN_RE.fullmatch(trimmed):
            continue
        kept.append(trimmed)
    if not kept:
        return None
    joiner = (
        "" if all(any("\u3400" <= ch <= "\u9fff" for ch in t) for t in kept) else " "
    )
    return (joiner.join(kept) + unit_suffix).strip()


def check_slot_compatibility(
    slot_entries: Sequence[Mapping[str, Any]],
    *,
    slot_index: int = 0,
) -> list[dict[str, Any]]:
    """Check compatibility of thematic layers in the same panel slot.

    Each entry in ``slot_entries`` contains:
    * ``panel``: zero-based panel index
    * ``name``: display layer name
    * renderer_kind must match across panels.
    * ``signature``: comparable tuple of breaks, ranges, colors and labels
    * ``field``: optional vector classification attribute name
    * ``unit``: optional explicit unit (auto-extracted from ``name`` when omitted)

    Returns a list of structured conflict dicts (empty list means fully compatible).
    """
    if len(slot_entries) <= 1:
        return []

    conflicts: list[dict[str, Any]] = []
    ref = slot_entries[0]
    ref_kind = ref.get("renderer_kind")
    ref.get("signature")
    ref_name = str(ref.get("name") or "")
    ref.get("unit") if ref.get("unit") is not None else extract_layer_unit(ref_name)
    ref_stem = normalize_variable_stem(ref_name)
    ref_field = str(ref.get("field") or "").strip()
    normalize_variable_stem(ref_field) if ref_field else ""

    # 1. Renderer kind and exact breaks / colors / labels check
    kinds = {entry.get("renderer_kind") for entry in slot_entries}
    if len(kinds) > 1:
        conflicts.append(
            {
                "slot": slot_index,
                "code": "renderer_mismatch",
                "message": (
                    "incompatible renderers across panels "
                    f"({', '.join(sorted(str(k) for k in kinds))})"
                ),
                "panels": [entry.get("panel") for entry in slot_entries],
            }
        )
    else:
        sigs = {entry.get("signature") for entry in slot_entries}
        if len(sigs) > 1:
            is_vector = ref_kind in ("graduated", "categorized")
            conflicts.append(
                {
                    "slot": slot_index,
                    "code": "vector_style_mismatch"
                    if is_vector
                    else "raster_style_mismatch",
                    "message": (
                        "vector classes, breaks, colors or labels differ across panels"
                        if is_vector
                        else (
                            "matching raster ranges, breaks, colors or labels differ "
                            "across panels"
                        )
                    ),
                    "panels": [entry.get("panel") for entry in slot_entries],
                }
            )

    # 2. Explicit unit check (never silently harmonize differing or uncertain units)
    units = [
        entry.get("unit")
        if entry.get("unit") is not None
        else extract_layer_unit(entry.get("name"))
        for entry in slot_entries
    ]
    present_units = {u for u in units if u is not None}
    if len(present_units) > 1:
        conflicts.append(
            {
                "slot": slot_index,
                "code": "unit_mismatch",
                "message": (
                    f"conflicting units across panels "
                    f"({', '.join(sorted(present_units))})"
                ),
                "units": [u for u in units],
                "panels": [entry.get("panel") for entry in slot_entries],
            }
        )
    elif len(present_units) == 1 and any(u is None for u in units):
        conflicts.append(
            {
                "slot": slot_index,
                "code": "uncertain_unit",
                "message": (
                    f"unit '{next(iter(present_units))}' is declared on some panels "
                    "but omitted on others; declare matching units explicitly"
                ),
                "units": [u for u in units],
                "panels": [entry.get("panel") for entry in slot_entries],
            }
        )

    # 3. Unrelated variable / attribute stem check
    stems = [normalize_variable_stem(entry.get("name")) for entry in slot_entries]
    non_empty_stems = {s for s in stems if s}
    if len(non_empty_stems) > 1:
        conflicts.append(
            {
                "slot": slot_index,
                "code": "variable_mismatch",
                "message": (
                    f"unrelated variables cannot share one legend "
                    f"({', '.join(sorted(non_empty_stems))})"
                ),
                "variables": [str(entry.get("name") or "") for entry in slot_entries],
                "panels": [entry.get("panel") for entry in slot_entries],
            }
        )

    fields = [str(entry.get("field") or "").strip() for entry in slot_entries]
    if any(fields):
        unique_fields = {f.lower() for f in fields if f}
        if len(unique_fields) > 1:
            field_stems = {normalize_variable_stem(f) for f in fields if f}
            # Allow temporal field variants like ndvi_2020 vs ndvi_2025 (same
            # non-empty stem)
            # or identical explicit variable stems; reject unrelated fields like
            # temp vs pop.
            if len(field_stems) > 1 or (
                "" in field_stems and not (ref_stem and len(non_empty_stems) == 1)
            ):
                conflicts.append(
                    {
                        "slot": slot_index,
                        "code": "field_mismatch",
                        "message": (
                            f"vector classification fields differ across panels "
                            f"({', '.join(sorted(unique_fields))})"
                        ),
                        "fields": fields,
                        "panels": [entry.get("panel") for entry in slot_entries],
                    }
                )

    return conflicts


def _qgis_layer_signature(layer) -> dict[str, Any] | None:
    """Extract comparable thematic renderer metadata from a live QGIS layer."""
    from qgis.core import (
        QgsCategorizedSymbolRenderer,
        QgsGraduatedSymbolRenderer,
        QgsPalettedRasterRenderer,
        QgsSingleBandPseudoColorRenderer,
    )

    renderer = layer.renderer()
    name = layer.name() if hasattr(layer, "name") else ""
    if isinstance(renderer, QgsGraduatedSymbolRenderer):
        field = ""
        try:
            field = str(renderer.classAttribute() or "")
        except Exception:
            field = ""
        sig = (
            "graduated",
            tuple(
                (
                    r.lowerValue(),
                    r.upperValue(),
                    r.label(),
                    r.symbol().color().rgba(),
                    r.renderState(),
                )
                for r in renderer.ranges()
            ),
        )
        return {
            "renderer_kind": "graduated",
            "signature": sig,
            "name": name,
            "field": field,
        }
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        field = ""
        try:
            field = str(renderer.classAttribute() or "")
        except Exception:
            field = ""
        sig = (
            "categorized",
            tuple(
                (repr(c.value()), c.label(), c.symbol().color().rgba(), c.renderState())
                for c in renderer.categories()
            ),
        )
        return {
            "renderer_kind": "categorized",
            "signature": sig,
            "name": name,
            "field": field,
        }
    if isinstance(renderer, QgsPalettedRasterRenderer):
        entries = renderer.classes()
        sig = ("paletted", tuple((e.value, e.color.rgba(), e.label) for e in entries))
        return {
            "renderer_kind": "paletted",
            "signature": sig,
            "name": name,
            "field": "",
        }
    if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
        shader = renderer.shader().rasterShaderFunction()
        entries = shader.colorRampItemList()
        kind = (
            shader.colorRampTypeAsQString(),
            shader.clip(),
            renderer.classificationMin(),
            renderer.classificationMax(),
        )
        sig = (kind, tuple((e.value, e.color.rgba(), e.label) for e in entries))
        return {
            "renderer_kind": "pseudocolor",
            "signature": sig,
            "name": name,
            "field": "",
        }
    return None


def analyze_panel_compatibility(
    layers: Sequence[Any],
    assignments: Sequence[Sequence[int]],
    legend_layers: Sequence[Any],
) -> dict[str, Any]:
    """Check panel compatibility and deduplicate shared legend layers.

    Never silently harmonizes mismatched variables, units, breaks, colors, or labels.
    """
    if not assignments or len(assignments) < 2:
        return {
            "compatible": True,
            "shared_legend": False,
            "conflicts": [],
            "legend_layers": list(legend_layers),
            "slot_count": 0,
            "summary_error": None,
        }

    metas = [_qgis_layer_signature(layer) for layer in layers]
    panel_thematic: list[list[int]] = [
        [i for i in panel if 0 <= i < len(layers) and metas[i] is not None]
        for panel in assignments
    ]
    slot_counts = {len(items) for items in panel_thematic}
    conflicts: list[dict[str, Any]] = []
    if len(slot_counts) > 1:
        conflicts.append(
            {
                "slot": None,
                "code": "thematic_slot_count_mismatch",
                "message": (
                    "panels contain different numbers of thematic layers "
                    f"({[len(items) for items in panel_thematic]})"
                ),
            }
        )
    else:
        slot_count = next(iter(slot_counts), 0)
        for slot in range(slot_count):
            entries = []
            for panel_idx, items in enumerate(panel_thematic):
                layer_idx = items[slot]
                meta = dict(metas[layer_idx] or {})
                meta["panel"] = panel_idx
                meta["layer_index"] = layer_idx
                entries.append(meta)
            conflicts.extend(check_slot_compatibility(entries, slot_index=slot))

    if conflicts:
        reasons = "; ".join(c["message"] for c in conflicts[:3])
        summary_error = (
            "Series maps require matching raster ranges or vector classes, "
            f"breaks, colors and labels ({reasons})"
        )
        return {
            "compatible": False,
            "shared_legend": False,
            "conflicts": conflicts,
            "legend_layers": list(legend_layers),
            "slot_count": max((len(items) for items in panel_thematic), default=0),
            "summary_error": summary_error,
        }

    # Only deduplicate corresponding thematic slots across panels, never two
    # different variables inside a single panel.
    used = {i for panel in assignments for i in panel}
    slots: dict[int, set[int]] = {}
    for panel in assignments:
        for slot, index in enumerate(
            i for i in panel if 0 <= i < len(layers) and metas[i] is not None
        ):
            slots.setdefault(index, set()).add(slot)
    seen: set[Any] = set()
    result: list[Any] = []
    shared_labels: dict[int, str] = {}
    slot_names: dict[int, list[str]] = {}
    for panel in assignments:
        for slot, index in enumerate(
            i for i in panel if 0 <= i < len(layers) and metas[i] is not None
        ):
            slot_names.setdefault(slot, []).append(str(metas[index]["name"] or ""))
    for i, layer in enumerate(layers):
        if i not in used:
            continue
        meta = metas[i]
        slot_id = (
            next(iter(slots[i]))
            if (meta is not None and len(slots.get(i, ())) == 1)
            else None
        )
        key = (slot_id, meta["signature"]) if slot_id is not None else None
        if layer in legend_layers and (key is None or key not in seen):
            result.append(layer)
            if key is not None:
                seen.add(key)
                label = shared_legend_label(slot_names.get(slot_id, []))
                if label:
                    shared_labels[i] = label

    return {
        "compatible": True,
        "shared_legend": len(result) < len(legend_layers)
        or (bool(result) and len(assignments) > 1),
        "conflicts": [],
        "legend_layers": result,
        "shared_labels": shared_labels,
        "slot_count": max((len(items) for items in panel_thematic), default=0),
        "summary_error": None,
    }


def harmonize(preset):
    pen = preset.map.get("reference_pen_mm", .22)
    return replace(
        preset,
        fonts=dict(
            preset.fonts,
            title_pt=11.5,
            legend_pt=8,
            grid_pt=6.5,
            scale_bar_pt=6.5,
            footer_pt=7,
        ),
        panel_label_pt=8.5,
        panel_label_style=dict(preset.panel_label_style, position="below"),
        map=dict(preset.map, reference_pen_mm=pen),
        grid=dict(preset.grid, frame_pen_mm=pen),
        north_arrow=dict(preset.north_arrow, fraction=0.09),
        scale_bar=dict(
            preset.scale_bar,
            style="Single Box",
            segments=2,
            height_mm=1.8,
            line_color="#253f4b",
            fill_color="#253f4b",
            alternate_fill_color="#ffffff",
        ),
        legend=dict(preset.legend, symbol_width_mm=4, symbol_height_mm=2.6),
    )


def observe(layout, preset, report):
    from qgis.core import (
        QgsLayoutItemScaleBar,
        QgsLayoutItemMap,
        QgsPalettedRasterRenderer,
    )
    from qgis.core import QgsSingleBandPseudoColorRenderer
    scales, frames, palettes = set(), set(), {}
    ramps = {}
    distances = []
    for item in layout.items():
        if not item.isVisible():
            continue
        if isinstance(item, QgsLayoutItemScaleBar):
            distances.append(
                dict(
                    unit=item.unitLabel(),
                    segments=item.numberOfSegments(),
                    step=item.unitsPerSegment(),
                )
            )
            scales.add(
                (item.style(), round(item.height(), 2), item.textFormat().size())
            )
        if isinstance(item, QgsLayoutItemMap):
            if item.frameEnabled():
                frames.add(round(item.frameStrokeWidth().length(), 3))
            for layer in item.layers():
                renderer = layer.renderer()
                if isinstance(renderer, QgsPalettedRasterRenderer):
                    palettes[layer.name()] = [
                        [c.value, c.label, c.color.name()] for c in renderer.classes()
                    ]
                elif isinstance(renderer, QgsSingleBandPseudoColorRenderer):
                    entries = (
                        renderer.shader().rasterShaderFunction().colorRampItemList()
                    )
                    # Measure visible stops separately from nominal swatches.
                    if len(entries) >= 2:
                        indices = sorted(
                            {round(i * (len(entries) - 1) / 8) for i in range(9)}
                        )
                        ramps[layer.name()] = [
                            [entries[i].value, entries[i].color.name()] for i in indices
                        ]
    legends = [m.get("legend", {}) for m in report["maps"]] + [report["legend"] or {}]
    return dict(
        grid_pt=preset.font("grid_pt", 6.5),
        scale_distances=distances,
        family=report.get("font_family"),
        title_pt=report["typography"]["title_pt"],
        legend_pt=sorted(
            {layer["legend_pt"] for layer in legends if layer.get("legend_pt")}
        ),
        frame_mm=sorted(frames),
        scale_styles=[list(s) for s in sorted(scales)],
        panels=[p["text"] for p in report["panel_labels"] if p.get("visible")],
        panel_pt=preset.panel_label_pt,
        palettes=palettes,
        ramps=ramps,
    )
