"""Bounded, scale-invariant measurements shared by offline reference matching.

Phase 9.5 adds structural measurements on top of the Phase 8 coverage/aspect
descriptor: page frames (panel boxes), margins, inter-panel gaps, legend
geometry, palette distribution and typographic hierarchy. Everything here is
deterministic, never reads file names or subject labels, and stays inside the
same 64 px / 50 MP bounds as the rest of the reference pipeline.

Measurements are page-normalized (0..1) so the same plate renders as a match at
any resolution. Physical units are only produced when the image itself carries
a plausible DPI tag; otherwise callers mark the facet low-confidence and fall
back to their existing heuristics. No function here decides what to transfer.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image

MIN_SIDE = 64
MAX_PIXELS = 50_000_000
MAX_SIDE = 900
MIN_DPI, MAX_DPI = 60.0, 2400.0

# Panels are only trusted for the grid sizes the layout engine supports.
PANEL_PRODUCTS = (1, 2, 3, 4, 6)


def _dpi(image):
    """Return the embedded physical resolution when it is plausible."""
    raw = image.info.get("dpi")
    if not raw:
        return None
    values = raw if isinstance(raw, (tuple, list)) else [raw]
    usable = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and MIN_DPI <= number <= MAX_DPI:
            usable.append(number)
    if not usable:
        return None
    return round(sum(usable) / len(usable), 2)


def load(path, max_side=MAX_SIDE):
    """Open a supported reference, validate bounds, flatten alpha on white.

    The returned DPI is scaled to the decoded pixels, so ``px * 25.4 / dpi``
    stays correct even when a large plate is downsampled for measurement.
    """
    path = Path(path).expanduser()
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as src:
        if min(src.size) < MIN_SIDE or src.width * src.height > MAX_PIXELS:
            raise ValueError("Reference size outside 64 px minimum or 50 MP maximum")
        dpi = _dpi(src)
        original_width = src.width
        src.thumbnail((max_side, max_side))
        if dpi:
            dpi = round(dpi * src.width / original_width, 2)
        canvas = Image.new("RGB", src.size, "white")
        rgba = src.convert("RGBA")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
    return canvas, dpi


def array(image):
    return np.asarray(image, dtype=np.int16)


def rule_mask(pixels):
    """Long dark neutral rules (page frames) rather than coloured content."""
    hi, lo = pixels.max(axis=2), pixels.min(axis=2)
    return (hi < 185) & (hi - lo < 45)


def bands(profile, threshold):
    """Contiguous runs of indices whose profile is at least ``threshold``."""
    runs = []
    for index, value in enumerate(profile):
        if value >= threshold:
            if runs and index == runs[-1][1] + 1:
                runs[-1][1] = index
            else:
                runs.append([index, index])
    return runs


def line_groups(profile, *, strength=0.62, merge=0.045, max_thickness=0.09):
    """Group a projection profile into thin, regularly separated rules."""
    peaks = np.flatnonzero(profile > strength)
    if len(peaks) < 2:
        return []
    runs = np.split(peaks, np.flatnonzero(np.diff(peaks) > merge * len(profile)) + 1)
    groups = []
    for run in runs:
        if np.ptp(run) > max_thickness * len(profile):
            return []
        groups.append(
            dict(
                start=int(run[0]),
                end=int(run[-1]),
                center=float(np.mean(run)),
                thickness=int(run[-1] - run[0] + 1),
                strength=float(np.mean(profile[run])),
            )
        )
    return groups


def _panel_spans(centers, length):
    """Return (spans, gap_px) for shared-border or paired-frame layouts."""
    centers = sorted(float(c) for c in centers)
    if len(centers) < 2:
        return None
    if centers[0] > 0.30 * length or centers[-1] < 0.70 * length:
        return None
    gaps = np.diff(centers)
    if not len(gaps) or gaps.min() <= 0:
        return None
    # Contiguous panels share a single rule: every inter-rule gap is a pane.
    if gaps.max() / gaps.min() <= 1.45:
        return [(centers[i], centers[i + 1]) for i in range(len(centers) - 1)], 0.0
    # Gapped panels are framed individually: rules come in pairs.
    if len(centers) % 2 == 0 and len(centers) >= 4:
        widths = [centers[i + 1] - centers[i] for i in range(0, len(centers), 2)]
        separators = [
            centers[i + 1] - centers[i] for i in range(1, len(centers) - 1, 2)
        ]
        if (
            widths
            and min(widths) > 0
            and max(widths) / min(widths) <= 1.35
            and separators
            and min(separators) > 0
            and max(separators) / min(separators) <= 1.6
            and max(separators) < 0.75 * min(widths)
        ):
            return [
                (centers[i], centers[i + 1]) for i in range(0, len(centers), 2)
            ], float(np.median(separators))
    return None


def _adaptive_strength(profile):
    peak = float(np.max(profile)) if len(profile) else 0.0
    return max(0.18, min(0.62, 0.55 * peak))


def _frame_groups(profile):
    """Thin, strong rules only; text blocks and colour bars are rejected."""
    length = len(profile)
    groups = line_groups(
        profile,
        strength=_adaptive_strength(profile),
        merge=0.01,
        max_thickness=0.06,
    )
    limit = max(4.0, 0.02 * length)
    return [group for group in groups if group["thickness"] <= limit]


def panel_geometry(pixels, rules):
    """Detect a regular map grid and normalize its boxes, margins and gaps."""
    height, width = rules.shape
    columns_profile, rows_profile = rules.mean(axis=0), rules.mean(axis=1)
    xs = _frame_groups(columns_profile)
    ys = _frame_groups(rows_profile)
    if not xs or not ys:
        return None
    if any(group["thickness"] > 0.035 * width for group in xs):
        return None
    if any(group["thickness"] > 0.035 * height for group in ys):
        return None
    span_x = _panel_spans([group["center"] for group in xs], width)
    span_y = _panel_spans([group["center"] for group in ys], height)
    if not span_x or not span_y:
        return None
    columns, rows = len(span_x[0]), len(span_y[0])
    if not (1 <= columns <= 3 and 1 <= rows <= 3 and rows * columns in PANEL_PRODUCTS):
        return None
    x_spans, x_gap = span_x
    y_spans, y_gap = span_y
    panels = []
    for top, bottom in y_spans:
        for left, right in x_spans:
            panels.append(
                [
                    round(left / width, 4),
                    round(top / height, 4),
                    round(right / width, 4),
                    round(bottom / height, 4),
                ]
            )
    margins = {
        "left": round(x_spans[0][0] / width, 4),
        "right": round(1 - x_spans[-1][1] / width, 4),
        "top": round(y_spans[0][0] / height, 4),
        "bottom": round(1 - y_spans[-1][1] / height, 4),
    }
    strength = min(
        1.0,
        0.5
        * (
            float(np.mean([g["strength"] for g in xs]))
            + float(np.mean([g["strength"] for g in ys]))
        ),
    )
    return dict(
        rows=rows,
        columns=columns,
        panels=panels,
        margins=margins,
        gap={"x": round(x_gap / width, 4), "y": round(y_gap / height, 4)},
        pixel={
            "width": width,
            "height": height,
            "gap_x": round(x_gap, 2),
            "gap_y": round(y_gap, 2),
            "frame": round(
                float(
                    np.median(
                        [g["thickness"] for g in xs] + [g["thickness"] for g in ys]
                    )
                ),
                2,
            ),
        },
        confidence=round(min(0.9, max(0.35, strength)), 4),
    )


def _visible(arr):
    hi, lo = arr.max(axis=2), arr.min(axis=2)
    coloured = (hi - lo > 38) & (hi > 70)
    greyscale = (hi - lo <= 38) & (lo < 200)
    return coloured | greyscale, coloured


def _box_legend(pixels, rules, panels):
    """Find a light-interior bordered key below the map grid."""
    height, width = rules.shape
    start = (
        int(round((1 - panels["margins"]["bottom"]) * height)) + 2
        if panels
        else int(0.62 * height)
    )
    if start >= height - 4:
        return None
    best = None
    for side, (lo_fraction, hi_fraction) in (
        ("bottom-left", (0.0, 0.55)),
        ("bottom-right", (0.45, 1.0)),
    ):
        x_lo, x_hi = int(lo_fraction * width), int(hi_fraction * width)
        local = rules[start:height, x_lo:x_hi]
        if not local.any():
            continue
        horizontal = [b for b in bands(local.mean(axis=1), 0.22) if b[1] - b[0] <= 2]
        for i in range(len(horizontal)):
            for j in range(i + 1, len(horizontal)):
                y0, y1 = horizontal[i][0], horizontal[j][0]
                box_height = y1 - y0
                if not 0.04 * height <= box_height <= 0.30 * height:
                    continue
                verticals = [
                    band for band in bands(local[y0 : y1 + 1].mean(axis=0), 0.5)
                ]
                if not 2 <= len(verticals) <= 6:
                    continue
                x0, x1 = verticals[0][0], verticals[-1][1]
                box_width = x1 - x0
                if not 0.08 * width <= box_width <= 0.55 * width:
                    continue
                px0, px1, py0, py1 = x_lo + x0, x_lo + x1, start + y0, start + y1
                interior = pixels[py0 + 1 : py1, px0 + 1 : px1]
                if interior.size == 0:
                    continue
                hi, lo = interior.max(axis=2), interior.min(axis=2)
                light = float(((lo > 185) & (hi - lo < 40)).mean())
                if light < 0.55:
                    continue
                score = light * box_width * box_height
                if best is None or score > best[0]:
                    best = (
                        score,
                        dict(
                            side=side,
                            style="box",
                            box=[
                                round(px0 / width, 4),
                                round(py0 / height, 4),
                                round(px1 / width, 4),
                                round(py1 / height, 4),
                            ],
                            width=round(box_width / width, 4),
                            height=round(box_height / height, 4),
                            confidence=0.7 if light >= 0.65 else 0.65,
                        ),
                    )
    return best[1] if best else None


def _colorbar_legend(pixels, rules):
    """Locate a continuous colour bar in the right or bottom margin."""
    height, width = rules.shape
    visible, _ = _visible(pixels)
    # Vertical colour bar hugging the right side of the plate.
    column_fill = visible.sum(axis=0)
    right_edge = int(0.88 * width)
    for start, end in bands(column_fill, 0.40 * height):
        if start < right_edge:
            continue
        width_fraction = (end - start + 1) / width
        if not 0.012 <= width_fraction <= 0.06:
            continue
        rows = np.flatnonzero(visible[:, start : end + 1].any(axis=1))
        if not len(rows):
            continue
        height_fraction = (rows[-1] - rows[0] + 1) / height
        if height_fraction < 0.2:
            continue
        return dict(
            side="right",
            style="colorbar",
            box=[
                round(start / width, 4),
                round(rows[0] / height, 4),
                round((end + 1) / width, 4),
                round((rows[-1] + 1) / height, 4),
            ],
            width=round(width_fraction, 4),
            height=round(height_fraction, 4),
            confidence=0.85,
        )
    # Horizontal colour bar in the bottom margin.
    row_fill = visible.sum(axis=1)
    bottom_edge = int(0.78 * height)
    for start, end in bands(row_fill, 0.40 * width):
        if start < bottom_edge:
            continue
        height_fraction = (end - start + 1) / height
        if not 0.015 <= height_fraction <= 0.18:
            continue
        cols = np.flatnonzero(visible[start : end + 1].any(axis=0))
        if not len(cols):
            continue
        width_fraction = (cols[-1] - cols[0] + 1) / width
        if not 0.15 <= width_fraction <= 0.95:
            continue
        centre = (cols[0] + cols[-1]) / 2 / width
        return dict(
            side="bottom-left" if centre < 0.5 else "bottom-right",
            style="colorbar",
            box=[
                round(cols[0] / width, 4),
                round(start / height, 4),
                round((cols[-1] + 1) / width, 4),
                round((end + 1) / height, 4),
            ],
            width=round(width_fraction, 4),
            height=round(height_fraction, 4),
            confidence=0.8,
        )
    return None


def legend_geometry(pixels, rules, panels):
    """Locate a colour bar or a bordered corner key, page-normalized."""
    return _colorbar_legend(pixels, rules) or _box_legend(pixels, rules, panels)


def palette_geometry(pixels):
    """Hue histogram of coloured ink plus a coverage confidence."""
    height, width = pixels.shape[:2]
    hi, lo = pixels.max(axis=2), pixels.min(axis=2)
    spread = hi - lo
    coloured = (spread > 38) & (hi > 70)
    count = int(coloured.sum())
    total = height * width
    if count < max(64, 0.002 * total):
        return dict(
            hue=None, histogram=None, coverage=round(count / total, 4), confidence=0.0
        )
    red, green, blue = pixels[coloured].T
    top, delta = hi[coloured], spread[coloured]
    sectors = np.where(
        top == red,
        (green - blue) / delta,
        np.where(top == green, 2 + (blue - red) / delta, 4 + (red - green) / delta),
    )
    bins = np.bincount(np.rint(sectors * 4).astype(int) % 24, minlength=24).astype(
        float
    )
    histogram = bins / bins.sum()
    return dict(
        hue=int(histogram.argmax()) * 15,
        histogram=[round(float(value), 4) for value in histogram],
        coverage=round(count / total, 4),
        confidence=0.85 if count >= 0.01 * total else 0.5,
    )


def _text_bands(row_counts, region_height, width):
    """Row bands that look like glyphs rather than full-width rules."""
    hits = []
    ceiling = max(4, int(0.45 * region_height))
    for start, end in bands(row_counts, max(3, 0.015 * width)):
        height = end - start + 1
        if 2 <= height <= ceiling and row_counts[start] <= 0.85 * width:
            hits.append((start, end, height))
    return hits


def typography_geometry(pixels, panels, legend, dpi):
    """Relative title/legend glyph heights; absolute pt only with embedded DPI."""
    height, width = pixels.shape[:2]
    hi, lo = pixels.max(axis=2), pixels.min(axis=2)
    dark = (lo < 140) & (hi - lo < 70)
    top = (
        int(round(panels["margins"]["top"] * height)) if panels else int(0.12 * height)
    )
    if top < 0.035 * height:
        return None
    header = dark[:top]
    if header.size == 0:
        return None
    rows = header.sum(axis=1)
    header_bands = _text_bands(rows, header.shape[0], width)
    title_px = max((band[2] for band in header_bands), default=None)
    legend_px = None
    if legend and legend.get("style") == "box":
        x0, y0, x1, y1 = (
            int(round(legend["box"][i] * size))
            for i, size in enumerate((width, height, width, height))
        )
        interior = dark[y0 + 1 : y1, x0 + 1 : x1]
        if interior.size:
            legend_bands = _text_bands(
                interior.sum(axis=1), interior.shape[0], max(1, x1 - x0)
            )
            if legend_bands:
                legend_px = sorted(band[2] for band in legend_bands)[
                    len(legend_bands) // 2
                ]
    if not title_px:
        return None
    scale = 72.0 / dpi if dpi else None
    pt = None
    if scale is not None:
        pt = {
            "title": round(title_px * scale, 2),
            "legend": round(legend_px * scale, 2) if legend_px else None,
        }
    hierarchy = round(title_px / legend_px, 3) if legend_px else None
    confidence = 0.0
    if title_px and legend_px:
        confidence = 0.85 if dpi else 0.5
    elif title_px:
        confidence = 0.4 if dpi else 0.25
    return dict(
        title_px=title_px,
        legend_px=legend_px,
        hierarchy=hierarchy,
        pt=pt,
        dpi=dpi,
        confidence=round(confidence, 4),
    )


def content_ratio(pixels):
    """Share of the page carrying ink, used to reject blank references."""
    return round(float((pixels.min(axis=2) < 225).mean()), 4)


def measure_image(image, dpi=None):
    """All Phase 9.5 page measurements for one already-decoded image."""
    pixels = array(image)
    rules = rule_mask(pixels)
    height, width = rules.shape
    bar = _colorbar_legend(pixels, rules)
    masked = rules
    if bar:
        # A colour bar is not a page frame; keep it out of grid detection.
        masked = rules.copy()
        x0, y0, x1, y1 = bar["box"]
        masked[
            int(y0 * height) : int(y1 * height) + 1,
            int(x0 * width) : int(x1 * width) + 1,
        ] = False
    panels = panel_geometry(pixels, masked)
    legend = bar or _box_legend(pixels, rules, panels)
    palette = palette_geometry(pixels)
    typography = typography_geometry(pixels, panels, legend, dpi)
    evidence = {
        "panels": panels["confidence"] if panels else 0.0,
        "legend": legend["confidence"] if legend else 0.0,
        "palette": palette["confidence"],
        "typography": typography["confidence"] if typography else 0.0,
    }
    confidence = (
        0.40 * evidence["panels"]
        + 0.15 * evidence["legend"]
        + 0.20 * evidence["palette"]
        + 0.25 * evidence["typography"]
    )
    return dict(
        panels=panels,
        legend=legend,
        palette=palette,
        typography=typography,
        content=content_ratio(pixels),
        evidence=evidence,
        confidence=round(min(1.0, confidence), 4),
    )
