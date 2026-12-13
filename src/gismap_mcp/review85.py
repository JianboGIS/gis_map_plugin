"""Phase 8.5 layout review: pure-Python collision, overflow and scoring.

The public entry point is :func:`assess_layout`.  It receives page-space
geometry measured from a layout (for example by
``qgis_worker.layout._layout_item_bounds``) and returns a small JSON-safe
verdict that callers can place directly in an MCP response.

Geometry conventions
--------------------
* ``bbox_mm`` is ``[x, y, width, height]`` in millimetres.
* The page origin is the top-left corner, ``x`` grows to the right and ``y``
  grows downwards, matching QGIS layout page coordinates.
* Rectangles that merely touch, or that overlap by no more than
  :data:`TOUCH_TOLERANCE_MM` on either axis, are not collisions.  The tolerance
  absorbs sub-pixel rounding from export-time measurements and deliberate
  hairline alignment.
* ``kind="map"`` items are backdrops: text, labels, legends, decorations and
  insets drawn on a map are intentional and never reported as collisions.
  Maps themselves are still checked for page overflow.
* A ``parent_id`` link marks an intentional containment relation.  Overlaps
  between an item and any of its ancestors are ignored, so a label inside a
  legend inside a panel is treated as one family.  Two children of the same
  parent still collide with each other.

Scoring
-------
The score starts at 100 and subtracts bounded penalties::

    100
    - min(45, 12 * overflow_count)
    - min(50, 5 * collision_count + 2 * text_collision_count)
    - min(30, 6 * missing_labels)
    - min(10, 2 * invalid_item_count)

A review with a malformed page, or one whose item entries are all malformed,
scores zero because no geometry could be verified.  ``items=None`` is treated
as an empty review (score 100); any other non-iterable container is malformed.

Determinism and scale
---------------------
Input order drives output order.  Collisions are returned as ``[id, id]`` with
the earlier item first, at most :data:`MAX_COLLISIONS` pairs.  The detector is
a sweep line over sorted left edges, so sparse or moderately dense layouts do
not pay the full quadratic pair cost, while the worst case necessarily follows
the number of overlapping pairs.  ``collision_count`` counts every pair even
when the returned list is truncated.
"""

from __future__ import annotations

import heapq
import math
import numbers
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = ["assess_layout"]

#: Kinds accepted by the contract.  Anything else is reported as ``other``.
KINDS = frozenset(
    {"text", "label", "title", "legend", "map", "scale", "north", "inset", "other"}
)

#: Kinds that form the page backdrop and never collide with foreground items.
BACKDROP_KINDS = frozenset({"map"})

#: Kinds whose overlaps are weighted more heavily in the score.
TEXT_KINDS = frozenset({"text", "label", "title"})

#: Sub-pixel print tolerance, in millimetres.
TOUCH_TOLERANCE_MM = 0.05

#: Upper bound on the returned collision list (the total is still reported).
MAX_COLLISIONS = 200

_OVERFLOW_PENALTY = 12.0
_OVERFLOW_CAP = 45.0
_COLLISION_PENALTY = 5.0
_TEXT_COLLISION_SURCHARGE = 2.0
_COLLISION_CAP = 50.0
_MISSING_PENALTY = 6.0
_MISSING_CAP = 30.0
_INVALID_PENALTY = 2.0
_INVALID_CAP = 10.0


@dataclass(frozen=True, slots=True)
class _Item:
    """A validated, immutable layout item in page space."""

    id: str
    kind: str
    left: float
    top: float
    right: float
    bottom: float
    order: int
    parent_id: str | None
    text: bool

    @property
    def collidable(self) -> bool:
        return (
            self.kind not in BACKDROP_KINDS
            and self.right > self.left
            and self.bottom > self.top
        )


def _finite_number(value: object) -> float | None:
    """Return ``value`` as a finite float, or ``None`` for non-numbers."""

    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _read_bbox(raw: object) -> tuple[float, float, float, float] | None:
    """Normalise ``[x, y, width, height]`` to ``(left, top, right, bottom)``."""

    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    values = [_finite_number(value) for value in raw]
    if any(value is None for value in values):
        return None
    x, y, width, height = values
    if x is None or y is None or width is None or height is None:
        return None
    if width < 0.0 or height < 0.0:
        return None
    right = x + width
    bottom = y + height
    if not (math.isfinite(right) and math.isfinite(bottom)):
        return None
    return x, y, right, bottom


def _read_page(raw: object) -> tuple[float, float] | None:
    """Return a usable ``(width, height)`` page, or ``None`` if malformed."""

    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    width = _finite_number(raw[0])
    height = _finite_number(raw[1])
    if width is None or height is None or width <= 0.0 or height <= 0.0:
        return None
    return width, height


def _read_kind(raw: object) -> str:
    """Normalise a kind to the documented vocabulary."""

    if isinstance(raw, str):
        kind = raw.strip().lower()
        if kind in KINDS:
            return kind
    return "other"


def _read_missing_labels(value: object) -> int:
    """Coerce the caller's missing-label count to a non-negative integer."""

    if isinstance(value, bool):
        return 0
    if isinstance(value, numbers.Integral):
        return max(0, int(value))
    if isinstance(value, numbers.Real):
        try:
            number = float(value)
        except (OverflowError, ValueError):
            return 0
        if math.isfinite(number) and number > 0.0:
            return int(number)
    return 0


def _read_items(items: object) -> tuple[list[_Item], int]:
    """Return validated items and the number of malformed entries.

    ``None`` means "no items".  Any other non-iterable value, and a mapping or
    string (whose iteration would not yield layout items), is one malformed
    entry so the review does not silently look clean.
    """

    if items is None:
        return [], 0
    if isinstance(items, (str, bytes, bytearray, Mapping)):
        return [], 1
    try:
        iterator = iter(items)  # type: ignore[arg-type]
    except TypeError:
        return [], 1

    valid: list[_Item] = []
    seen: set[str] = set()
    invalid = 0
    for raw in iterator:
        if not isinstance(raw, Mapping):
            invalid += 1
            continue
        raw_id = raw.get("id")
        if (
            not isinstance(raw_id, str)
            or not raw_id.strip()
            or raw_id in seen
        ):
            invalid += 1
            continue
        bbox = _read_bbox(raw.get("bbox_mm"))
        if bbox is None:
            invalid += 1
            continue
        kind = _read_kind(raw.get("kind"))
        raw_parent = raw.get("parent_id")
        parent_id = (
            raw_parent
            if isinstance(raw_parent, str) and raw_parent and raw_parent != raw_id
            else None
        )
        item = _Item(
            id=raw_id,
            kind=kind,
            left=bbox[0],
            top=bbox[1],
            right=bbox[2],
            bottom=bbox[3],
            order=len(valid),
            parent_id=parent_id,
            text=kind in TEXT_KINDS,
        )
        seen.add(raw_id)
        valid.append(item)
    return valid, invalid


def _overflow(items: list[_Item], page: tuple[float, float] | None) -> list[str]:
    """List item ids that leave the page (or all items if the page is bad)."""

    if page is None:
        return [item.id for item in items]
    width, height = page
    tolerance = TOUCH_TOLERANCE_MM
    return [
        item.id
        for item in items
        if item.left < -tolerance
        or item.top < -tolerance
        or item.right > width + tolerance
        or item.bottom > height + tolerance
    ]


def _ancestor_sets(items: list[_Item]) -> dict[str, frozenset[str]]:
    """Map each item id to all of its ancestors, tolerating broken cycles."""

    by_id = {item.id: item for item in items}
    memo: dict[str, frozenset[str]] = {}
    for item in items:
        if item.parent_id is None or item.id in memo:
            continue
        chain: list[str] = []
        seen: set[str] = set()
        current = item.parent_id
        while current in by_id and current not in seen:
            chain.append(current)
            seen.add(current)
            cached = memo.get(current)
            if cached is not None:
                chain.extend(cached)
                break
            current = by_id[current].parent_id
        memo[item.id] = frozenset(chain)
    return memo


def _is_family(
    first: _Item, second: _Item, ancestors: dict[str, frozenset[str]]
) -> bool:
    """True when one item is an ancestor of the other (intentional overlap)."""

    first_ancestors = ancestors.get(first.id)
    if first_ancestors is not None and second.id in first_ancestors:
        return True
    second_ancestors = ancestors.get(second.id)
    return second_ancestors is not None and first.id in second_ancestors


def _collisions(
    items: list[_Item],
) -> tuple[list[list[str]], int, int]:
    """Return ``(pairs, total_count, text_count)`` for page collisions."""

    ancestors = _ancestor_sets(items)
    candidates = sorted(
        (item for item in items if item.collidable),
        key=lambda item: (item.left, item.top, item.order),
    )
    tolerance = TOUCH_TOLERANCE_MM
    active: list[_Item] = []
    total = 0
    text_total = 0
    # Max-heap of the smallest ``MAX_COLLISIONS`` pairs, keyed by input order.
    kept: list[tuple[int, int]] = []

    for item in candidates:
        if active:
            # Anything ending at or before item.left + tolerance cannot overlap
            # it horizontally, so it can leave the sweep window.
            active = [other for other in active if other.right > item.left + tolerance]
        for other in active:
            horizontal = min(other.right, item.right) - max(other.left, item.left)
            if horizontal <= tolerance:
                continue
            vertical = min(other.bottom, item.bottom) - max(other.top, item.top)
            if vertical <= tolerance:
                continue
            if _is_family(other, item, ancestors):
                continue
            total += 1
            if other.text or item.text:
                text_total += 1
            first, second = (
                (other.order, item.order)
                if other.order < item.order
                else (item.order, other.order)
            )
            entry = (-first, -second)
            if len(kept) < MAX_COLLISIONS:
                heapq.heappush(kept, entry)
            elif entry > kept[0]:
                heapq.heapreplace(kept, entry)
        active.append(item)

    kept.sort(key=lambda entry: (-entry[0], -entry[1]))
    pairs = [[items[-first].id, items[-second].id] for first, second in kept]
    return pairs, total, text_total


def _score(
    *,
    page_ok: bool,
    valid_count: int,
    invalid_count: int,
    overflow_count: int,
    collision_count: int,
    text_collision_count: int,
    missing_labels: int,
) -> float:
    """Apply the documented bounded penalties and clamp to ``0..100``."""

    if not page_ok:
        return 0.0
    if invalid_count and not valid_count:
        return 0.0
    penalty = min(_OVERFLOW_CAP, _OVERFLOW_PENALTY * overflow_count)
    penalty += min(
        _COLLISION_CAP,
        _COLLISION_PENALTY * collision_count
        + _TEXT_COLLISION_SURCHARGE * text_collision_count,
    )
    if missing_labels >= _MISSING_CAP / _MISSING_PENALTY:
        # Also avoids converting an absurdly large integer to a float.
        penalty += _MISSING_CAP
    else:
        penalty += _MISSING_PENALTY * missing_labels
    penalty += min(_INVALID_CAP, _INVALID_PENALTY * invalid_count)
    return round(max(0.0, 100.0 - penalty), 2)


def assess_layout(
    items: Any, page_mm: Any, *, missing_labels: Any = 0
) -> dict[str, Any]:
    """Review page-space layout geometry.

    Parameters
    ----------
    items:
        Iterable of mappings with ``id`` (unique string), ``kind`` (one of
        :data:`KINDS`), ``bbox_mm`` (``[x, y, width, height]``) and optional
        ``parent_id`` (string).  Malformed entries are skipped.
    page_mm:
        ``[width, height]`` in millimetres.  Both values must be finite and
        strictly positive; otherwise the page is unverifiable.
    missing_labels:
        Number of labels that were expected but not rendered.  Non-integers,
        booleans, negative values and non-finite values become ``0``.

    Returns
    -------
    dict
        Exactly ``score``, ``collisions``, ``overflow``, ``missing_labels`` and
        ``collision_count``.  Every value is JSON serialisable.
    """

    valid, invalid = _read_items(items)
    page = _read_page(page_mm)
    missing = _read_missing_labels(missing_labels)

    overflow = _overflow(valid, page)
    collisions, collision_count, text_collision_count = _collisions(valid)
    score = _score(
        page_ok=page is not None,
        valid_count=len(valid),
        invalid_count=invalid,
        overflow_count=len(overflow),
        collision_count=collision_count,
        text_collision_count=text_collision_count,
        missing_labels=missing,
    )
    return {
        "score": score,
        "collisions": collisions,
        "overflow": overflow,
        "missing_labels": missing,
        "collision_count": collision_count,
    }
