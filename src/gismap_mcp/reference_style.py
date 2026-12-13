"""Bounded reference image measurements for editable cartographic designs.

Phase 9.5 extends the Phase 8 measurements with page-normalized panel boxes,
margins, gaps, legend geometry, palette distribution and typographic hierarchy.
Each learned value carries an evidence record (source + confidence + sample
count) so callers can fall back to their existing heuristics when the reference
does not prove a measurement. Only values that map onto existing quality-loop
fields are ever suggested for transfer; explicit declarations and user locks
always win because the paper planner applies these suggestions with
``setdefault``.
"""
import colorsys
import math
from collections import Counter
from pathlib import Path
from statistics import median

import numpy as np

from . import reference_measure
from .reference_index import describe

# Accepted quality_loop.reference_layout measurements (see quality_loop.plan).
REFERENCE_LIMITS = {
    "gap_mm": (2.0, 4.0),
    "frame_mm": (0.14, 0.26),
    "legend_mm": (24.0, 30.0),
}
# Accepted typography sizes (see preferences.SIZES).
TYPOGRAPHY_LIMITS = {"title_pt": (9.0, 15.0), "legend_pt": (6.0, 10.0)}
# Below this, an inferred value is dropped and the preset default is kept.
MEASURE_CONFIDENCE = 0.5
TRANSFER_CONFIDENCE = 0.6


def _bands(values, threshold):
    runs = []
    for i, value in enumerate(values):
        if value >= threshold:
            if runs and i == runs[-1][1] + 1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
    return runs


def ring_count(image):
    """Look for repeated colored annuli with pale centres and clear surrounds."""
    small = image.copy()
    small.thumbnail((480, 480))
    w, h = small.size
    px = small.load()
    centers = []
    for r in range(6, min(35, min(w, h) // 4) + 1, 2):
        offsets = [
            [
                (
                    round(scale * r * math.cos(i * math.pi / 8)),
                    round(scale * r * math.sin(i * math.pi / 8)),
                )
                for i in range(16)
            ]
            for scale in (1, 0.42, 1.55)
        ]
        margin = math.ceil(r * 1.56)
        for y in range(margin, h - margin, max(2, r // 4)):
            for x in range(margin, w - margin, max(2, r // 4)):
                if min(px[x, y]) < 206:
                    continue
                for dx, dy in offsets[0][::4]:
                    rgb = px[x + dx, y + dy]
                    if max(rgb) - min(rgb) < 28:
                        break
                else:
                    if (
                        all(min(px[x + dx, y + dy]) > 200 for dx, dy in offsets[1])
                        and sum(min(px[x + dx, y + dy]) > 198 for dx, dy in offsets[2])
                        >= 9
                        and sum(
                            max(px[x + dx, y + dy]) - min(px[x + dx, y + dy]) >= 28
                            for dx, dy in offsets[0]
                        )
                        >= 14
                        and all(math.dist((x, y), p) > r for p in centers)
                    ):
                        centers.append((x, y))
    return len(centers)


def _clamp(value, limits):
    low, high = limits
    return round(min(high, max(low, float(value))), 3)


def measure(path):
    """Measure one reference image; every learned value reports its evidence."""
    path = Path(path).expanduser()
    image, dpi = reference_measure.load(path, max_side=900)
    width, height = image.size
    pixels = reference_measure.array(image)
    descriptor = describe(image, dpi)
    hi, lo = pixels.max(axis=2), pixels.min(axis=2)
    spread = hi - lo
    dark = (spread < 35) & (hi < 156)
    cols, rows = dark.sum(axis=0), dark.sum(axis=1)
    white = int((lo > 237).sum())
    colored = (spread > 38) & (hi > 70)
    edge = colored.sum(axis=0)
    edge[: math.ceil(width * 0.9)] = 0
    red, green, blue = pixels[colored].T
    top, delta = hi[colored], spread[colored]
    sectors = np.where(
        top == red,
        (green - blue) / delta,
        np.where(top == green, 2 + (blue - red) / delta, 4 + (red - green) / delta),
    )
    hues = np.bincount(np.rint(sectors * 4).astype(int) % 24, minlength=24)
    measured = None
    for start, end in _bands(edge, 0.53 * height):
        if not 2 <= end - start <= 0.07 * width:
            continue
        x = (start + end) // 2
        runs = _bands(colored[:, x], 1)
        for first, last in runs:
            if last - first < 0.5 * height:
                continue
            samples = pixels[np.linspace(last, first, 7).astype(int), x]
            light = samples @ np.array([0.2126, 0.7152, 0.0722])
            if np.ptp(light) > 60 and (
                np.all(np.diff(light) > 0) or np.all(np.diff(light) < 0)
            ):
                measured = ["#%02x%02x%02x" % tuple(c) for c in samples]
                break
    vertical = _bands(cols, 0.43 * height)
    horizontal = _bands(rows, 0.43 * width)
    thickness = [b - a + 1 for a, b in vertical + horizontal if b - a < 6]
    pixel = descriptor.get("pixel") or {}
    if dpi:
        frame_mm = _clamp(
            pixel.get("frame", 0) * 25.4 / dpi, REFERENCE_LIMITS["frame_mm"]
        )
    else:
        frame_mm = _clamp(
            max(0.14, min(0.26, median(thickness) * 180 / width)) if thickness else 0.2,
            REFERENCE_LIMITS["frame_mm"],
        )
    gap_px = max(pixel.get("gap_x", 0.0), pixel.get("gap_y", 0.0))
    gap_mm = (
        round(min(4.0, gap_px * 25.4 / dpi), 3)
        if dpi and gap_px >= 2.0
        else None
    )
    legend = descriptor.get("legend")
    typography = descriptor.get("typography")
    palette = descriptor.get("palette") or {}
    evidence = _measurement_evidence(
        frame_mm, dpi, pixel, gap_mm, edge, height, legend, typography, descriptor,
    )
    return dict(
        grid=descriptor["grid"],
        measured_ramp=measured,
        source=path.name,
        aspect=round(width / height, 3),
        whitespace=round(white / (width * height), 3),
        vertical_rules=len(vertical),
        horizontal_rules=len(horizontal),
        rings=ring_count(image),
        pen_mm=frame_mm,
        right_colorbar=any(b - a >= 2 for a, b in _bands(edge, 0.53 * height)),
        hue_degrees=int(hues.argmax()) * 15
        if palette.get("coverage", 0) > 0.005
        else None,
        panels=descriptor.get("panels"),
        rows=descriptor.get("rows"),
        columns=descriptor.get("columns"),
        margins=descriptor.get("margins"),
        gap=descriptor.get("gap"),
        legend=legend,
        palette=palette,
        typography=typography,
        content=descriptor.get("content", 0.0),
        dpi=dpi,
        frame_mm=frame_mm,
        gap_mm=gap_mm,
        confidence=descriptor.get("confidence", 0.0),
        evidence=evidence,
    )


def ramp(hue, count):
    """Use a monotone lightness scale instead of reproducing a categorical key."""
    colors = []
    for i in range(count):
        t = i / max(1, count - 1)
        rgb = colorsys.hls_to_rgb(
            ((hue + 48 * t) % 360) / 360, 0.91 - 0.73 * t, 0.28 + 0.21 * t
        )
        colors.append("#%02x%02x%02x" % tuple(round(v * 255) for v in rgb))
    return colors


def _median(values):
    values = [value for value in values if value is not None]
    return median(values) if values else None


def _evidence(value, source, confidence, samples=1):
    return {
        "value": value,
        "source": source,
        "confidence": round(confidence, 3),
        "samples": samples,
    }


def learn(paths):
    if (
        not isinstance(paths, list)
        or not 1 <= len(paths) <= 8
        or not all(isinstance(p, str) for p in paths)
    ):
        raise ValueError("Supply 1鈥? local reference images")
    images = [measure(p) for p in paths]
    if all(i["whitespace"] > 0.995 for i in images):
        raise ValueError("Blank reference images")
    hues = [i["hue_degrees"] for i in images if i["hue_degrees"] is not None]
    hue = Counter(hues).most_common(1)[0][0] if hues else None
    dense = any(i["vertical_rules"] >= 3 and i["horizontal_rules"] >= 2 for i in images)
    measured = next((im["measured_ramp"] for im in images if im["measured_ramp"]), None)
    grids = {tuple(im["grid"]) for im in images if im["grid"]}
    structure = (
        dict(grid=list(next(iter(grids))), grid_source="measured")
        if len(grids) == 1
        else {}
    )
    grid_confidence = 0.6 if len(grids) == 1 else 0.0

    measured_gap = [im["gap_mm"] for im in images if im["gap_mm"] is not None]
    gap_mm = round(_median(measured_gap), 2) if measured_gap else (2 if dense else 3.5)
    frame_mm = _clamp(
        _median([im["pen_mm"] for im in images]) or 0.2, REFERENCE_LIMITS["frame_mm"]
    )
    legend_measured = [im["legend"] for im in images if im["legend"]]
    legend_mm = 25.0 if any(im["right_colorbar"] for im in images) else 28.0
    confidence, evidence, placement, typography = _profile_evidence(
        images, grid_confidence, measured_gap, structure, grids, frame_mm, gap_mm,
        legend_mm,
    )
    margins = None
    margin_sets = [im["margins"] for im in images if im["margins"]]
    if margin_sets:
        margins = {
            key: round(_median([item[key] for item in margin_sets]) or 0.0, 4)
            for key in ("top", "right", "bottom", "left")
        }
    profile_confidence = sum(confidence.values()) / len(confidence)
    return dict(
        structure=structure,
        images=images,
        hue=hue,
        ramp=measured or (ramp(hue, 7) if hue is not None else None),
        ramp_source="colorbar" if measured else "hue" if hue is not None else None,
        composition=any(i["rings"] >= 2 for i in images),
        frame_mm=frame_mm,
        gap_mm=gap_mm,
        legend_mm=legend_mm,
        panels=next((im["panels"] for im in images if im["panels"]), None),
        margins=margins,
        legend=legend_measured[0] if legend_measured else None,
        placement={"legend": placement} if placement else None,
        typography=typography,
        confidence=round(profile_confidence, 4),
        provenance={
            key: {
                "source": record["source"],
                "confidence": record["confidence"],
                "samples": record["samples"],
            }
            for key, record in evidence.items()
        },
        evidence=evidence,
    )


def reference_layout(profile):
    """Return only accepted, in-range layout measurements backed by evidence."""
    if not isinstance(profile, dict):
        return {}
    evidence = profile.get("evidence") or {}
    fallback = profile.get("confidence")
    selected = {}
    for key, limits in REFERENCE_LIMITS.items():
        value = profile.get(key)
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            continue
        record = evidence.get(key) or {}
        confidence = record.get("confidence", fallback if fallback is not None else 1.0)
        if confidence is not None and float(confidence) < MEASURE_CONFIDENCE:
            continue
        selected[key] = _clamp(value, limits)
    return selected


def grid_evidence(profile):
    """Return (grid, confidence, source) for the series panel grid."""
    if not isinstance(profile, dict):
        return None, 0.0, "unknown"
    structure = profile.get("structure") or {}
    grid = structure.get("grid")
    record = (profile.get("evidence") or {}).get("grid") or {}
    confidence = float(record.get("confidence", profile.get("confidence", 0.0) or 0.0))
    source = structure.get("grid_source", record.get("source", "unknown"))
    return grid, confidence, source


def typography_design(profile):
    """Suggest accepted typography sizes only when physical unit evidence exists."""
    if not isinstance(profile, dict):
        return {}
    evidence = (profile.get("evidence") or {}).get("typography") or {}
    if float(evidence.get("confidence", 0.0)) < TRANSFER_CONFIDENCE:
        return {}
    typography = profile.get("typography") or {}
    points = typography.get("pt") or evidence.get("value", {}).get("pt") or {}
    selected = {}
    for key, limits in TYPOGRAPHY_LIMITS.items():
        value = points.get(key.replace("_pt", ""))
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            continue
        selected[key] = _clamp(value, limits)
    return selected


def placement_design(profile):
    """Suggest an accepted legend placement when the reference proves one."""
    if not isinstance(profile, dict):
        return {}
    evidence = (profile.get("evidence") or {}).get("placement") or {}
    if float(evidence.get("confidence", 0.0)) < TRANSFER_CONFIDENCE:
        return {}
    value = (evidence.get("value") or {}).get("legend")
    return {"legend": value} if value in ("bottom-left", "bottom-right") else {}


def transfer(layer, profile):
    if not profile or layer.get("role") not in ("scenario", "classes"):
        return layer
    style = layer.get("style", {})
    if style.get("palette") not in (None, "auto"):
        return layer
    if layer["role"] == "scenario":
        # Avoid transferring a nominal, cyclic or diverging scale onto an
        # unspecified numerical metric. Preserve explicit data semantics.
        semantics = profile.get("structure", {}).get("palette", [])
        if set(semantics) & {"nominal", "cyclic", "diverging"} or not profile.get(
            "ramp"
        ):
            return layer
        return {**layer, "style": {**style, "palette": profile["ramp"]}}
    entries = style.get("classes")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("Ordinal classes require a list of labeled class objects")
    style = dict(style)
    scale = style.pop("measurement", "nominal")
    if scale not in ("ordinal", "nominal"):
        raise ValueError("measurement must be nominal or ordinal")
    count = sum(not e.get("color") for e in entries)
    if scale == "ordinal":
        colors = iter(
            ramp(profile["hue"] if profile.get("hue") is not None else 165, count)
        )
    else:
        from .recipes import COLORS
        fixed = {str(e.get("color")).lower() for e in entries}
        choices = [c for c in COLORS if c.lower() not in fixed]
        for i in range(len(entries) + len(fixed)):
            rgb = colorsys.hls_to_rgb(
                (i * 0.381966 + 0.08) % 1, 0.43 + 0.15 * (i % 2), 0.54
            )
            color = "#%02x%02x%02x" % tuple(round(v * 255) for v in rgb)
            if color not in fixed and color not in choices:
                choices.append(color)
        colors = iter(choices)
    entries = [e if e.get("color") else dict(e, color=next(colors)) for e in entries]
    return {**layer, "style": {**style, "classes": entries}}


def _measurement_evidence(
    frame_mm, dpi, pixel, gap_mm, edge, height, legend, typography, descriptor,
):
    evidence = {
        "frame_mm": {
            "value": frame_mm,
            "source": "dpi" if dpi and pixel.get("frame") else "pen_heuristic",
            "confidence": 0.85 if dpi and pixel.get("frame") else 0.55,
        },
        "gap_mm": {
            "value": gap_mm,
            "source": "dpi" if gap_mm is not None else "density_heuristic",
            "confidence": 0.9 if gap_mm is not None else 0.55,
        },
        "legend_mm": {
            "value": 25.0
            if any(b - a >= 2 for a, b in _bands(edge, 0.53 * height))
            else 28.0,
            "source": "colorbar"
            if legend and legend.get("style") == "colorbar"
            else "density_heuristic",
            "confidence": 0.85
            if legend and legend.get("style") == "colorbar"
            else 0.45,
        },
        "typography": {
            "value": typography,
            "source": "dpi" if typography and typography.get("pt") else "pixels",
            "confidence": typography["confidence"] if typography else 0.0,
        },
        "panels": {
            "value": descriptor.get("panels"),
            "source": "measured" if descriptor.get("panels") else "unknown",
            "confidence": (descriptor.get("evidence") or {}).get("panels", 0.0),
        },
        "legend": {
            "value": legend,
            "source": "measured" if legend else "unknown",
            "confidence": (descriptor.get("evidence") or {}).get("legend", 0.0),
        },
    }
    return evidence


def _profile_evidence(
    images, grid_confidence, measured_gap, structure, grids, frame_mm, gap_mm,
    legend_mm,
):
    typographies = [
        im["typography"]
        for im in images
        if im["typography"] and im["typography"].get("pt")
    ]
    hierarchy = _median(
        [im["typography"].get("hierarchy") for im in images if im["typography"]]
    )
    title_pt = _median([t["pt"]["title"] for t in typographies if t["pt"].get("title")])
    legend_pt = _median(
        [t["pt"]["legend"] for t in typographies if t["pt"].get("legend")]
    )
    bottom_sides = [
        im["legend"]["side"]
        for im in images
        if im["legend"] and im["legend"]["side"] in ("bottom-left", "bottom-right")
    ]
    placement = Counter(bottom_sides).most_common(1)[0][0] if bottom_sides else None

    def image_confidence(key):
        values = []
        for image in images:
            record = (image.get("evidence") or {}).get(key) or {}
            values.append(float(record.get("confidence", 0.0)))
        return sum(values) / len(values) if values else 0.0

    def image_source(key, default):
        sources = [
            (image.get("evidence") or {}).get(key, {}).get("source")
            for image in images
        ]
        usable = [source for source in sources if source and source != "unmeasured"]
        return Counter(usable).most_common(1)[0][0] if usable else default

    confidence = {
        "grid": grid_confidence,
        "frame_mm": min(0.9, image_confidence("frame_mm")),
        "gap_mm": min(0.9, image_confidence("gap_mm")) if measured_gap else 0.55,
        "legend_mm": min(0.9, image_confidence("legend_mm")),
        "typography": min(0.9, image_confidence("typography")),
        "panels": min(0.9, image_confidence("panels")),
        "legend": min(0.9, image_confidence("legend")),
    }
    evidence = {
        "grid": _evidence(
            structure.get("grid"),
            structure.get("grid_source", "unknown"),
            grid_confidence,
            len(grids),
        ),
        "frame_mm": _evidence(
            frame_mm,
            image_source("frame_mm", "pen_heuristic"),
            confidence["frame_mm"],
            len(images),
        ),
        "gap_mm": _evidence(
            gap_mm,
            image_source("gap_mm", "density_heuristic")
            if measured_gap
            else "density_heuristic",
            confidence["gap_mm"],
            len(images),
        ),
        "legend_mm": _evidence(
            legend_mm,
            image_source("legend_mm", "density_heuristic"),
            confidence["legend_mm"],
            len(images),
        ),
        "typography": _evidence(
            {
                "pt": {"title": round(title_pt, 2), "legend": round(legend_pt, 2)}
                if title_pt and legend_pt
                else None,
                "hierarchy": round(hierarchy, 3) if hierarchy else None,
            },
            image_source("typography", "unmeasured"),
            confidence["typography"],
            len(typographies),
        ),
        "placement": _evidence(
            {"legend": placement} if placement else None,
            "measured" if placement else "unmeasured",
            min(0.9, image_confidence("legend")) if placement else 0.0,
            len(bottom_sides),
        ),
    }
    typography = {
        "hierarchy": round(hierarchy, 3) if hierarchy else None,
        "pt": {"title": round(title_pt, 2), "legend": round(legend_pt, 2)}
        if title_pt and legend_pt
        else None,
        "confidence": confidence["typography"],
    }
    return confidence, evidence, placement, typography
