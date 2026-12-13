"""Bounded, content-addressed descriptors for local reference figures.

Phase 9.5 (``SCHEMA = 2``) keeps the Phase 8 coverage/aspect/grid descriptor and
adds page-normalized measurements that survive scaling: panel boxes, margins,
inter-panel gaps, legend geometry, palette distribution and typographic
hierarchy. Retrieval scores every candidate with :func:`match`, which returns a
normalized score, a confidence and a facet provenance map. Phase 8 cache rows
use a different key prefix, so they are ignored and pruned rather than
mis-read; descriptors may safely omit the new fields.
"""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3

import numpy as np

from . import reference_measure as measure
from .preferences import location

SCHEMA = 2
LOW_CONFIDENCE = 0.35
_STRUCTURAL_WEIGHTS = {"panels": 0.16, "margins": 0.04, "gap": 0.07, "legend": 0.03}


def _intervals(profile):
    """Count regularly spaced frames only if most of the page is spanned."""
    groups = measure.line_groups(profile)
    if not 2 <= len(groups) <= 4:
        return None
    centres = [group["center"] for group in groups]
    if centres[-1] - centres[0] < 0.60 * len(profile):
        return None
    gaps = np.diff(centres)
    if gaps.min() < 0.75 * gaps.max():
        return None
    return len(gaps)


def describe(image, dpi=None):
    """Estimate grid topology, page structure, palette and type hierarchy."""
    pixels = measure.array(image)
    height, width = pixels.shape[:2]
    hi, lo = pixels.max(axis=2), pixels.min(axis=2)
    rules = (hi < 185) & (hi - lo < 45)
    rows = _intervals(rules.mean(1))
    cols = _intervals(rules.mean(0))
    grid = [rows, cols] if rows and cols and rows * cols in (1, 2, 3, 4, 6) else None
    # Store coverage per block, never source pixels or file names.
    colored = (hi - lo > 35) & (hi > 65)
    ink = lo < 225
    coverage = [
        round(float(cell.mean()), 3)
        for channel in (ink, colored, rules)
        for row in np.array_split(channel, 5, axis=0)
        for cell in np.array_split(row, 5, axis=1)
    ]
    structural = measure.measure_image(image, dpi)
    panel = structural["panels"] or {}
    # Gapped frames break the Phase 8 projection heuristic; trust the measured
    # panel grid when it proves a supported topology.
    if grid is None and panel.get("panels"):
        panel_rows, panel_columns = panel.get("rows"), panel.get("columns")
        if (panel_rows and panel_columns
                and panel_rows * panel_columns in (1, 2, 3, 4, 6)):
            grid = [panel_rows, panel_columns]
    grid_measured = bool(grid)
    provenance = {
        "grid": {
            "source": "measured" if grid_measured else "unknown",
            "confidence": 0.6 if grid_measured else 0.0,
        },
        "panels": {
            "source": "measured" if structural["panels"] else "unknown",
            "confidence": structural["evidence"]["panels"],
        },
        "legend": {
            "source": "measured" if structural["legend"] else "unknown",
            "confidence": structural["evidence"]["legend"],
        },
        "palette": {
            "source": "measured" if structural["palette"]["histogram"] else "unknown",
            "confidence": structural["evidence"]["palette"],
        },
        "typography": {
            "source": "measured" if structural["typography"] else "unknown",
            "confidence": structural["evidence"]["typography"],
        },
    }
    panel = structural["panels"] or {}
    legend = structural["legend"]
    typography = structural["typography"]
    return dict(
        version=SCHEMA,
        aspect=round(width / height, 4),
        grid=grid,
        coverage=coverage,
        panels=panel.get("panels"),
        rows=panel.get("rows"),
        columns=panel.get("columns"),
        margins=panel.get("margins"),
        gap=panel.get("gap"),
        pixel=panel.get("pixel"),
        legend=(
            None
            if legend is None
            else {
                "side": legend["side"],
                "style": legend["style"],
                "width": legend["width"],
                "height": legend["height"],
            }
        ),
        palette=structural["palette"],
        typography=(
            None
            if typography is None
            else {
                "title_px": typography["title_px"],
                "legend_px": typography["legend_px"],
                "hierarchy": typography["hierarchy"],
                "pt": typography.get("pt"),
                "dpi": typography.get("dpi"),
                "confidence": typography["confidence"],
            }
        ),
        content=structural["content"],
        evidence=structural["evidence"],
        confidence=structural["confidence"],
        provenance=provenance,
    )


def _read(path):
    image, dpi = measure.load(path, max_side=420)
    return describe(image, dpi)


def descriptors(paths, *, cache=True):
    """Do not hold a database transaction during image decoding."""
    if not cache:
        return [_read(p) for p in paths], 0
    dbfile = location()
    dbfile.parent.mkdir(exist_ok=True, parents=True)
    output, hits = [], 0
    with closing(sqlite3.connect(dbfile, timeout=15)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS reference_layouts (key TEXT PRIMARY KEY, data "
            "TEXT)"
        )
        for path in paths:
            digest = sha256()
            with Path(path).open("rb") as file:
                for block in iter(lambda: file.read(1 << 20), b""):
                    digest.update(block)
            key = f"layout-{SCHEMA}:" + digest.hexdigest()
            row = db.execute(
                "SELECT data FROM reference_layouts WHERE key=?", (key,)
            ).fetchone()
            if row:
                try:
                    cached = json.loads(row[0])
                except (TypeError, ValueError):
                    cached = None
                if isinstance(cached, dict) and cached.get("version") == SCHEMA:
                    hits += 1
                    output.append(cached)
                    continue
            descriptor = _read(path)
            output.append(descriptor)
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO reference_layouts VALUES (?,?)",
                    (key, json.dumps(descriptor)),
                )
                db.execute(
                    "DELETE FROM reference_layouts WHERE rowid NOT IN "
                    "(SELECT rowid FROM reference_layouts ORDER BY rowid DESC LIMIT "
                    "1024)"
                )
    return output, hits


def _coverage_distance(query, candidate):
    a = np.asarray(query.get("coverage") or [], dtype=float)
    b = np.asarray(candidate.get("coverage") or [], dtype=float)
    if a.size == 0 or a.shape != b.shape:
        return 0.0
    return float(np.abs(a - b).mean())


def _aspect_penalty(query, candidate):
    qa, ca = query.get("aspect"), candidate.get("aspect")
    if not qa or not ca:
        return 0.0
    return min(1.0, abs(math.log2(float(qa) / float(ca))))


def _panel_iou(query, candidate):
    qp, cp = query.get("panels"), candidate.get("panels")
    if not qp or not cp:
        return None
    if len(qp) != len(cp):
        return 0.0
    total = 0.0
    for a, b in zip(qp, cp):
        ax0, ay0, ax1, ay1 = a
        bx0, by0, bx1, by1 = b
        inter = max(0.0, min(ax1, bx1) - max(ax0, bx0)) * max(
            0.0, min(ay1, by1) - max(ay0, by0)
        )
        union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
        total += inter / union if union > 0 else 0.0
    return total / len(qp)


def _margin_penalty(query, candidate):
    qm, cm = query.get("margins"), candidate.get("margins")
    if not qm or not cm:
        return 0.0
    difference = sum(
        abs(float(qm[k]) - float(cm[k])) for k in ("top", "right", "bottom", "left")
    )
    return min(1.0, difference)


def _gap_penalty(query, candidate):
    qg, cg = query.get("gap"), candidate.get("gap")
    if not qg or not cg:
        return 0.0
    return min(1.0, sum(abs(float(qg[k]) - float(cg[k])) for k in ("x", "y")))


def _legend_penalty(query, candidate):
    ql, cl = query.get("legend"), candidate.get("legend")
    if not ql or not cl:
        return 0.0
    if ql.get("side") != cl.get("side") or ql.get("style") != cl.get("style"):
        return 1.0
    return min(1.0, abs(float(ql.get("width", 0)) - float(cl.get("width", 0))) * 8)


def similarity(query, candidate):
    """Phase 8 coverage/aspect/grid score extended with structural penalties."""
    distance = _coverage_distance(query, candidate)
    aspect = _aspect_penalty(query, candidate)
    grid = int(query.get("grid") != candidate.get("grid"))
    base = max(0.0, 1 - 0.60 * min(1.0, distance * 3) - 0.20 * aspect - 0.20 * grid)
    panel = _panel_iou(query, candidate)
    penalty = 0.0
    if panel is not None:
        penalty += _STRUCTURAL_WEIGHTS["panels"] * (1 - panel)
    penalty += _STRUCTURAL_WEIGHTS["margins"] * _margin_penalty(query, candidate)
    penalty += _STRUCTURAL_WEIGHTS["gap"] * _gap_penalty(query, candidate)
    penalty += _STRUCTURAL_WEIGHTS["legend"] * _legend_penalty(query, candidate)
    return round(max(0.0, base - penalty), 4)


def palette_similarity(query, candidate):
    qp = query.get("palette") or {}
    cp = candidate.get("palette") or {}
    qh, ch = qp.get("histogram"), cp.get("histogram")
    if qh and ch and len(qh) == len(ch):
        return round(
            max(0.0, 1 - 0.5 * float(np.abs(np.asarray(qh) - np.asarray(ch)).sum())), 4
        )
    if qp.get("hue") is not None and cp.get("hue") is not None:
        difference = abs(int(qp["hue"]) - int(cp["hue"])) % 360
        difference = min(difference, 360 - difference)
        return round(1 - difference / 180.0, 4)
    return 0.5


def typography_similarity(query, candidate):
    qt = (query.get("typography") or {}).get("hierarchy")
    ct = (candidate.get("typography") or {}).get("hierarchy")
    if not qt or not ct:
        return 0.5
    return round(max(0.0, 1 - min(1.0, abs(math.log2(float(qt) / float(ct))) / 1.5)), 4)


def _evidence(query, candidate):
    """Average confidence of facets both descriptors actually measured."""
    labels = ("panels", "legend", "palette", "typography")
    q = query.get("evidence") or {}
    c = candidate.get("evidence") or {}
    supported = []
    for key in labels:
        left, right = q.get(key), c.get(key)
        if left is None or right is None:
            continue
        left, right = float(left), float(right)
        if left <= 0.0 or right <= 0.0:
            continue
        supported.append(min(left, right))
    if supported:
        return sum(supported) / len(supported)
    fallback = [
        float(value)
        for value in (query.get("confidence"), candidate.get("confidence"))
        if value is not None
    ]
    return min(fallback) if fallback else 0.0


def match(query, candidate):
    """Normalized match score with confidence and per-facet provenance."""
    geometry = similarity(query, candidate)
    palette = palette_similarity(query, candidate)
    typography = typography_similarity(query, candidate)
    structural = bool(
        (query.get("panels") and candidate.get("panels"))
        or (query.get("grid") and candidate.get("grid"))
    )
    if structural:
        # Structure dominates; palette and type hierarchy only break ties.
        score = 0.90 * geometry + 0.06 * palette + 0.04 * typography
    else:
        score = geometry
    score = round(min(1.0, max(0.0, score)), 4)
    evidence = _evidence(query, candidate)
    confidence = round(max(0.0, evidence) * (0.55 + 0.45 * geometry), 4)
    provenance = {}
    for key in ("grid", "panels", "legend", "palette", "typography"):
        left = (query.get("provenance") or {}).get(key) or {}
        right = (candidate.get("provenance") or {}).get(key) or {}
        provenance[key] = {
            "query": left.get("source", "unknown"),
            "candidate": right.get("source", "unknown"),
            "confidence": min(
                float(left.get("confidence", 0.0)), float(right.get("confidence", 0.0))
            ),
        }
    return {
        "score": score,
        "geometry": geometry,
        "palette": palette,
        "typography": typography,
        "confidence": confidence,
        "provenance": provenance,
    }
