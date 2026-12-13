"""Bounded, content-addressed descriptors for local reference figures."""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3

import numpy as np
from PIL import Image

from .preferences import location

SCHEMA = 1


def _intervals(profile):
    """Count regularly spaced frames only if most of the page is spanned."""
    peaks = np.flatnonzero(profile > 0.62)
    if len(peaks) < 2:
        return None
    groups = np.split(peaks, np.flatnonzero(np.diff(peaks) > 0.045 * len(profile)) + 1)
    if not 2 <= len(groups) <= 4 or any(
        np.ptp(g) > 0.09 * len(profile) for g in groups
    ):
        return None
    centres = [float(np.mean(group)) for group in groups]
    if centres[-1] - centres[0] < 0.60 * len(profile):
        return None
    gaps = np.diff(centres)
    if gaps.min() < 0.75 * gaps.max():
        return None
    return len(gaps)


def describe(image):
    """Estimate grid topology from long thin rules, and ink/color spatial layout."""
    thumb = image.copy()
    thumb.thumbnail((420, 420))
    rgb = np.asarray(thumb, dtype=np.int16)
    h, w = rgb.shape[:2]
    hi, lo = rgb.max(2), rgb.min(2)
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
    return dict(version=SCHEMA, aspect=round(w / h, 4), grid=grid, coverage=coverage)


def _read(path):
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as image:
        if min(image.size) < 64 or image.width * image.height > 50_000_000:
            raise ValueError("Reference outside 64 px minimum or 50 MP maximum")
        image.thumbnail((420, 420))
        canvas = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return describe(canvas)


def descriptors(paths, *, cache=True):
    """Do not hold a database transaction during image decoding."""
    if not cache:
        return [_read(p) for p in paths], 0
    dbfile = location()
    dbfile.parent.mkdir(exist_ok=True, parents=True)
    output, hits = [], 0
    with closing(sqlite3.connect(dbfile, timeout=15)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS reference_layouts (key TEXT PRIMARY KEY, data TEXT)"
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
                hits += 1
                output.append(json.loads(row[0]))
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
                    "(SELECT rowid FROM reference_layouts ORDER BY rowid DESC LIMIT 1024)"
                )
    return output, hits


def similarity(query, candidate):
    distance = np.abs(np.subtract(query["coverage"], candidate["coverage"])).mean()
    aspect = min(1, abs(math.log2(query["aspect"] / candidate["aspect"])))
    grid = query["grid"] != candidate["grid"]
    return round(
        max(
            0.0, 1 - 0.60 * min(1.0, float(distance) * 3) - 0.20 * aspect - 0.20 * grid
        ),
        4,
    )
