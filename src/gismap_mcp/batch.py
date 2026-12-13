"""Deterministic multi-page series planning and whole-set audits (Phase 10.0).

This module is deliberately free of QGIS and of the worker boundary.  It only
computes:

* the page sizes of a series that is longer than one printable grid;
* the continuation letters for panel captions across pages;
* compatible comparison groups (indicator + region + unit) derived from the
  caller's explicit ``group``/``region``/``time`` metadata;
* a whole-set audit of comparable thematic semantics and completeness.

The renderer only ever receives the existing job keys ``layers``,
``panel_layers``, ``panel_labels`` and ``quality_loop`` with the already
supported ``reference_layout.grid``; every new key is consumed here and never
crosses the worker boundary.
"""

from __future__ import annotations

import json
import math
import re
from collections import OrderedDict
from pathlib import Path

# Page sizes that an existing series preset can render.  The renderer accepts
# 2/3/4/6 panels (``journal_series_{n}``) and the strict quality_loop schema
# accepts reference grids whose rows x columns equals the number of panels.
PAGE_SIZES = (6, 4, 3, 2)

# Per-layer metadata that stays on the planning side.  These keys are stripped
# from the job layer specs so the worker boundary keeps exactly its old keys.
SCENARIO_META = ("group", "time", "region")

# Style fields that must be identical inside one comparable group; differing
# values would silently merge incompatible indicators or unit systems.  The
# numeric bounds are validated separately because ``paper.ranges`` may fill
# them, but classes/palettes may never be inconsistent.
COMPARABLE_STYLE_KEYS = ("classes", "palette", "gamma", "discrete")


def panel_letter(index):
    """Return the journal panel letter for a zero-based global index.

    ``0 -> a``, ``25 -> z``, ``26 -> aa``: unlike ``chr(97 + index)`` this keeps
    working once a multi-page series runs past 26 panels.
    """

    if type(index) is not int or index < 0:
        raise ValueError("Panel index must be a non-negative integer")
    number = index + 1
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(97 + remainder) + letters
    return letters


def _can_compose(total, parts, sizes):
    """Return True when ``total`` is a sum of exactly ``parts`` values in ``sizes``."""

    if parts < 0 or total < 0:
        return False
    if parts == 0:
        return total == 0
    if total < parts * min(sizes) or total > parts * max(sizes):
        return False
    reachable = {0}
    for _ in range(parts):
        reachable = {current + size for current in reachable for size in sizes
                     if current + size <= total}
        if not reachable:
            return False
    return total in reachable


def _compose(total, parts, sizes):
    """Greedily build a descending composition once feasibility is known."""

    ordered = sorted(sizes, reverse=True)
    result = []
    for remaining in range(parts, 0, -1):
        for size in ordered:
            if remaining == 1:
                if size == total:
                    result.append(size)
                    total = 0
                    break
                continue
            if _can_compose(total - size, remaining - 1, sizes):
                result.append(size)
                total -= size
                break
        else:  # pragma: no cover - feasibility is checked by the caller
            return None
    return result if total == 0 else None


def paginate(count, sizes=PAGE_SIZES):
    """Split ``count`` comparable panels into printable, deterministic pages.

    The page count is the smallest one that can be composed from the supported
    panel counts; among those, the composition with the smallest spread between
    the longest and shortest page wins, and ties prefer longer leading pages.
    The result is stable for a given ``count`` and always ends with a supported
    tail (never an unprintable single panel).
    """

    if type(count) is not int or count < 2:
        raise ValueError("A comparable series needs at least two panels")
    sizes = tuple(sorted({int(size) for size in sizes}, reverse=True))
    if not sizes or min(sizes) < 2:
        raise ValueError("Supported page sizes start at two panels")
    parts = 1
    limit = count // min(sizes) + 1
    while parts <= limit:
        if _can_compose(count, parts, sizes):
            break
        parts += 1
    else:  # pragma: no cover - 2..6 page sizes always decompose
        raise ValueError("No supported page composition for this series")
    best = None
    for low in sizes:
        for high in sizes:
            if low > high:
                continue
            allowed = [size for size in sizes if low <= size <= high]
            if not allowed or not _can_compose(count, parts, allowed):
                continue
            candidate = _compose(count, parts, allowed)
            if candidate is None:
                continue
            signature = (high - low, -high, candidate)
            if best is None or signature < best[0]:
                best = (signature, candidate)
    if best is None:  # pragma: no cover - guarded by the feasibility search
        raise ValueError("No supported page composition for this series")
    return list(best[1])


def normalize_ranges(raw):
    """Parse ``paper.ranges`` into ``{indicator: (min, max)}``.

    Only explicit, ordered numeric ranges are accepted.  Nothing is inferred
    from unrelated indicators: an unknown key is a caller error.
    """

    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("paper.ranges must map each indicator to a min/max pair")
    parsed = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("paper.ranges keys must be non-empty indicator names")
        if isinstance(value, dict):
            if set(value) != {"min", "max"}:
                raise ValueError("paper.ranges entries need exactly min and max")
            low, high = value["min"], value["max"]
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            low, high = value
        else:
            raise ValueError("paper.ranges entries must be [min, max] or {min, max}")
        if (type(low) not in (int, float) or type(high) not in (int, float)
                or not math.isfinite(float(low)) or not math.isfinite(float(high))
                or not float(low) < float(high)):
            raise ValueError(f"paper.ranges.{name} needs finite min below max")
        parsed[name.strip()] = (float(low), float(high))
    return parsed


def _caption(spec, index):
    value = spec.get("caption")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Provide distinct scenario captions")
    cleaned = re.sub(r"^\s*[（(][a-zA-Z][）)]\s*", "", value).strip()
    if not cleaned:
        raise ValueError("Provide distinct scenario captions")
    return cleaned


def scenario_groups(layers, indices):
    """Group comparable scenarios by indicator, unit and region.

    A group is comparable only when every member declares the same indicator
    ``name`` (the existing convention for "indicator + units"), the same
    ``region`` and a distinct caption.  An explicit ``group`` label may fuse
    scenarios, but it may never hide a unit/region conflict.  Groups keep the
    order in which their first scenario appears so pagination and file names
    stay deterministic.
    """

    if not isinstance(layers, (list, tuple)):
        raise ValueError("layers must be a list")
    entries = []
    for index in indices:
        try:
            spec = layers[index]
        except (IndexError, TypeError):
            raise ValueError("Scenario index is outside the layer list") from None
        if not isinstance(spec, dict):
            raise ValueError("Each series scenario needs a layer object")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                "Use a shared indicator name including units and "
                "separate scenario captions"
            )
        metadata = {}
        for key in SCENARIO_META:
            value = spec.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"Scenario {key} must be a non-empty string")
            metadata[key] = value.strip() if isinstance(value, str) else None
        entries.append(dict(
            index=index,
            name=name.strip(),
            region=metadata["region"],
            group=metadata["group"],
            time=metadata["time"],
        ))
    if not entries:
        raise ValueError("A comparable series needs at least two scenarios")
    if len(entries) < 2:
        raise ValueError("A comparable series needs at least two scenarios")
    for key in SCENARIO_META:
        declared = [entry[key] is not None for entry in entries]
        if any(declared) and not all(declared):
            raise ValueError(f"Declare scenario {key} on every scenario or on none")
    if entries[0]["group"] is not None:
        buckets = OrderedDict()
        for entry in entries:
            buckets.setdefault(entry["group"], []).append(entry)
        ordered = list(buckets.items())
    else:
        buckets = OrderedDict()
        for entry in entries:
            buckets.setdefault((entry["name"], entry["region"] or ""), []).append(entry)
        ordered = list(buckets.items())
    groups = []
    for key, members in ordered:
        names = {entry["name"] for entry in members}
        if len(names) != 1:
            raise ValueError(
                "A comparable group must share one indicator name including units")
        regions = {entry["region"] for entry in members}
        if len(regions) != 1:
            raise ValueError(
                "A comparable group must share one region; use "
                "separate groups for distinct extents"
            )
        times = {entry["time"] for entry in members}
        if None not in times and len(times) != len(members):
            raise ValueError("Scenario times must be unique inside a comparable group")
        captions = [
            _caption(layers[entry["index"]], entry["index"]) for entry in members
        ]
        if len(set(captions)) != len(captions):
            raise ValueError("Provide distinct scenario captions")
        label = members[0]["group"] or members[0]["name"]
        if members[0]["group"] is None and members[0]["region"]:
            label = f"{members[0]['name']} · {members[0]['region']}"
        groups.append(dict(
            key=key,
            label=label,
            indicator=members[0]["name"],
            region=members[0]["region"],
            explicit=members[0]["group"] is not None,
            members=[entry["index"] for entry in members],
            captions=captions,
            times=[entry["time"] for entry in members],
        ))
    return groups


def group_scale(layers, group, ranges):
    """Validate one comparable group's explicit colour scale and return it.

    Comparable pages may only share a scale that the caller declared through
    ``paper.ranges`` or that every member states explicitly.  Missing values
    are never filled from an unrelated group or indicator.
    """

    styles = []
    for index in group["members"]:
        spec = layers[index]
        style = spec.get("style", {}) if isinstance(spec, dict) else {}
        if not isinstance(style, dict):
            raise ValueError("Scenario style must be an object")
        if style.get("renderer") not in ("pseudocolor", "singleband_pseudocolor"):
            raise ValueError(
                "Comparable scenarios need pseudocolor and explicit min_value/max_value"
            )
        styles.append(style)
    declared = ranges.get(group["indicator"])
    if declared is None:
        for style in styles:
            if style.get("min_value") is None or style.get("max_value") is None:
                raise ValueError(
                    "Comparable scenarios need pseudocolor and "
                    "explicit min_value/max_value"
                )
        target = (styles[0]["min_value"], styles[0]["max_value"])
    else:
        target = declared
    for style in styles:
        for key, value in (("min_value", target[0]), ("max_value", target[1])):
            if style.get(key) is not None and style[key] != value:
                raise ValueError(
                    f"Scenarios must agree on {key} ({group['indicator']})"
                )
    for key in COMPARABLE_STYLE_KEYS:
        if any(style.get(key) != styles[0].get(key) for style in styles):
            raise ValueError(f"Scenarios must agree on {key}")
    if not float(target[0]) < float(target[1]):
        raise ValueError(f"Scenario range for {group['indicator']} needs min below max")
    return dict(min=target[0], max=target[1],
                palette=styles[0].get("palette"), renderer=styles[0].get("renderer"))


def _serialised(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(value)


def _issue(index, field, detail=None):
    row = dict(index=index, project=None, field=field)
    if detail is not None:
        row["detail"] = detail
    return row


def _batch_entries(entries):
    return [(index, entry) for index, entry in enumerate(entries)
            if isinstance(entry.get("batch"), dict)]


def audit_batch(entries, out=None):
    """Audit comparable thematic semantics and completeness of a rendered set.

    Returns ``(thematic, completeness)``.  Both payloads contain ``issues``
    rows with ``index`` (entry position), ``project`` and ``field`` so the
    caller can mark the responsible figure for review.  Legacy single-figure
    sets without ``batch`` metadata produce an empty, passing audit.
    """

    batched = _batch_entries(entries)
    thematic = dict(groups=[], issues=[])
    completeness = dict(
        ok=True,
        expected_figures=len(entries),
        actual_figures=len(entries),
        missing_pages=[],
        duplicate_pages=[],
        duplicate_outputs=[],
        missing_outputs=[],
        issues=[],
    )
    if not batched:
        return thematic, completeness
    group_rows, group_items = _audit_groups(batched, thematic)
    _compare_indicators(group_rows, group_items, thematic)
    _audit_pages(batched, completeness)
    if out is not None:
        root = Path(out)
        for index, entry in batched:
            for key in ("project", "png", "pdf"):
                name = entry.get(key)
                if not name:
                    continue
                path = root / name
                if not path.is_file() or path.stat().st_size <= 0:
                    completeness["ok"] = False
                    completeness["missing_outputs"].append(
                        dict(
                            figure=entry["batch"].get("figure"),
                            page=entry["batch"].get("page"),
                            kind=key,
                            path=name,
                        )
                    )
                    issue = _issue(index, f"completeness/output:{key}")
                    issue["project"] = entry.get("project")
                    issue["detail"] = dict(path=name)
                    completeness["issues"].append(issue)
    if completeness["issues"]:
        completeness["ok"] = False
    return thematic, completeness


def batch_manifest(entries):
    """Ordered, de-duplicated output list and logical figure grouping."""

    rows = []
    figures = OrderedDict()
    for index, entry in enumerate(entries):
        row = dict(
            order=index + 1,
            title=entry.get("title"),
            project=entry.get("project"),
            png=entry.get("png"),
            pdf=entry.get("pdf"),
        )
        batch = entry.get("batch")
        if isinstance(batch, dict):
            row.update(figure=batch.get("figure"), page=batch.get("page"),
                       pages=batch.get("pages"), group=batch.get("group"),
                       indicator=batch.get("indicator"), region=batch.get("region"),
                       panels=[panel.get("label") for panel in batch.get("panels", [])],
                       range=batch.get("range"))
            figure = figures.setdefault(batch.get("figure"), dict(
                figure=batch.get("figure"), group=batch.get("group"),
                indicator=batch.get("indicator"), region=batch.get("region"),
                pages=batch.get("pages"), scenarios=batch.get("scenarios"), files=[]))
            figure["files"].append(row["project"])
        rows.append(row)
    outputs = [
        value
        for row in rows
        for value in (row["project"], row["png"], row["pdf"])
        if value
    ]
    return dict(pages=len(rows), outputs=outputs,
                unique=len(outputs) == len(set(outputs)),
                figures=list(figures.values()))


def _audit_groups(batched, thematic):
    groups = OrderedDict()
    for index, entry in batched:
        batch = entry["batch"]
        key = batch.get("group_key") or [batch.get("indicator"), batch.get("region")]
        groups.setdefault(_serialised(key), []).append((index, entry))
    group_rows = []
    group_items = []
    for _, items in groups.items():
        first = items[0][1]["batch"]
        pages = [entry["batch"].get("page") for _, entry in items]
        expected_pages = first.get("pages")
        indicators = {
            _serialised(entry["batch"].get("indicator")) for _, entry in items
        }
        ranges = {_serialised([entry["batch"].get("range", {}).get("min"),
                               entry["batch"].get("range", {}).get("max")])
                  for _, entry in items}
        palettes = {_serialised(entry["batch"].get("palette")) for _, entry in items}
        renderers = {_serialised(entry["batch"].get("renderer")) for _, entry in items}
        observed_palettes = {_serialised(entry.get("style", {}).get("palettes"))
                             for _, entry in items
                             if entry.get("style", {}).get("palettes")}
        observed_ramps = {_serialised(entry.get("style", {}).get("ramps"))
                          for _, entry in items if entry.get("style", {}).get("ramps")}
        row = dict(group=first.get("group"), indicator=first.get("indicator"),
                   region=first.get("region"), pages=len(items),
                   expected_pages=expected_pages,
                   range=first.get("range"), palette=first.get("palette"),
                   consistent=True, issues=[])
        checks = (
            ("thematic/indicator", indicators),
            ("thematic/range", ranges),
            ("thematic/palette", palettes),
            ("thematic/renderer", renderers),
            ("thematic/rendered_palette", observed_palettes),
            ("thematic/rendered_ramp", observed_ramps),
        )
        for field, values in checks:
            if len(values) <= 1:
                continue
            row["consistent"] = False
            for index, entry in items:
                issue = _issue(index, field)
                issue["project"] = entry.get("project")
                thematic["issues"].append(issue)
                row["issues"].append(field)
        if expected_pages is not None and sorted(
            p for p in pages if isinstance(p, int)
        ) != list(range(1, expected_pages + 1)):
            row["consistent"] = False
        group_rows.append(row)
        group_items.append(items)
    thematic["groups"] = group_rows
    return group_rows, group_items


def _compare_indicators(group_rows, group_items, thematic):
    # The same indicator+unit in two groups is semantically comparable even when
    # it is split into separate region jobs: a different range or palette must be
    # surfaced, never silently harmonised.
    by_indicator = OrderedDict()
    for position, row in enumerate(group_rows):
        if row.get("indicator"):
            by_indicator.setdefault(row["indicator"], []).append(position)
    for indicator, positions in by_indicator.items():
        if len(positions) < 2:
            continue
        for field, getter in (
            ("thematic/range", lambda row: _serialised(row.get("range"))),
            ("thematic/palette", lambda row: _serialised(row.get("palette"))),
        ):
            if len({getter(group_rows[position]) for position in positions}) <= 1:
                continue
            reference = getter(group_rows[positions[0]])
            for position in positions[1:]:
                if getter(group_rows[position]) == reference:
                    continue
                index, entry = group_items[position][0]
                issue = _issue(index, f"{field}:{indicator}")
                issue["project"] = entry.get("project")
                thematic["issues"].append(issue)
                group_rows[position]["issues"].append(f"{field}:{indicator}")
                group_rows[position]["consistent"] = False


def _audit_pages(batched, completeness):
    # Completeness: every logical figure keeps its expected page sequence,
    # unique deterministic names and the full ordered panel set.
    figures = OrderedDict()
    for index, entry in batched:
        figures.setdefault(entry["batch"].get("figure"), []).append((index, entry))
    projects = [entry["project"] for _, entry in batched]
    duplicates = {value for value in projects if projects.count(value) > 1}
    for value in sorted(duplicates):
        for index, entry in batched:
            if entry.get("project") != value:
                continue
            issue = _issue(index, "completeness/duplicate_output")
            issue["project"] = value
            completeness["issues"].append(issue)
        completeness["duplicate_outputs"].append(value)
    for figure, items in figures.items():
        first = items[0][1]["batch"]
        expected_pages = first.get("pages")
        actual_pages = sorted(entry["batch"].get("page") for _, entry in items
                              if isinstance(entry["batch"].get("page"), int))
        if expected_pages is not None:
            missing = sorted(set(range(1, expected_pages + 1)) - set(actual_pages))
            if missing:
                completeness["ok"] = False
                completeness["missing_pages"].append(dict(figure=figure, pages=missing))
                for page in missing:
                    issue = _issue(items[0][0], "completeness/missing_page")
                    issue["project"] = items[0][1].get("project")
                    issue["detail"] = dict(figure=figure, page=page)
                    completeness["issues"].append(issue)
            if len(actual_pages) != len(set(actual_pages)):
                completeness["ok"] = False
                completeness["duplicate_pages"].append(figure)
                issue = _issue(items[0][0], "completeness/duplicate_page")
                issue["project"] = items[0][1].get("project")
                issue["detail"] = dict(figure=figure)
                completeness["issues"].append(issue)
        expected_name = {entry["batch"].get("expected_project") for _, entry in items}
        names = {entry.get("project") for _, entry in items}
        if None not in expected_name and names != expected_name:
            completeness["ok"] = False
            for index, entry in items:
                if entry.get("project") not in expected_name:
                    issue = _issue(index, "completeness/output_name")
                    issue["project"] = entry.get("project")
                    issue["detail"] = dict(expected=sorted(expected_name))
                    completeness["issues"].append(issue)
        expected_scenarios = first.get("scenarios")
        seen = []
        for _, entry in items:
            seen.extend(
                item.get("scenario") for item in entry["batch"].get("panels", [])
            )
        if isinstance(expected_scenarios, list) and sorted(seen) != sorted(
            expected_scenarios
        ):
            completeness["ok"] = False
            issue = _issue(items[0][0], "completeness/scenarios")
            issue["project"] = items[0][1].get("project")
            issue["detail"] = dict(expected=expected_scenarios, seen=seen)
            completeness["issues"].append(issue)
        for index, entry in items:
            expected_labels = [
                panel.get("label") for panel in entry["batch"].get("panels", [])
            ]
            observed = entry.get("style", {}).get("panels")
            if expected_labels and (not observed or list(observed) != expected_labels):
                completeness["ok"] = False
                issue = _issue(index, "completeness/panels")
                issue["project"] = entry.get("project")
                issue["detail"] = dict(expected=expected_labels, observed=observed)
                completeness["issues"].append(issue)
