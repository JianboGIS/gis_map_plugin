"""Check layout items and actual exported label footprints in page coordinates."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import math
from typing import Any, Mapping, Sequence


def _items(layout):
    from qgis.core import QgsLayoutItem

    return [item for item in layout.items() if isinstance(item, QgsLayoutItem)
            and item.isVisible() and not item.excludeFromExports()]


def prepare_layout(layout):
    """Fit newly generated text and persist label exclusions in the project."""
    from qgis.core import (QgsLayoutItemLabel, QgsLayoutItemLegend, QgsLayoutItemMap,
                           QgsLayoutItemPicture, QgsLayoutItemScaleBar)

    items = _items(layout)
    adjustments = []
    for item in items:
        if not isinstance(item, QgsLayoutItemLabel):
            continue
        fmt = item.textFormat()
        original = fmt.size()
        while fmt.size() > 6:
            size = item.sizeForText()
            ratio = max(size.width() / max(.1, item.rect().width()),
                        size.height() / max(.1, item.rect().height()))
            if ratio <= 1.02:
                break
            fmt.setSize(max(6, math.floor(fmt.size() / ratio * 10) / 10))
            item.setTextFormat(fmt)
        if fmt.size() < original:
            change = {
                "action": "fit_text",
                "text": item.text(),
                "from_pt": original,
                "to_pt": fmt.size(),
            }
            adjustments.append(change)
            item.setCustomProperty("gismap/original_pt", original)

    for frame in (item for item in items if isinstance(item, QgsLayoutItemMap)):
        for item in items:
            if isinstance(
                item,
                (
                    QgsLayoutItemLegend,
                    QgsLayoutItemPicture,
                    QgsLayoutItemScaleBar,
                    QgsLayoutItemLabel,
                ),
            ) and frame.sceneBoundingRect().intersects(
                item.mapRectToScene(item.rect())
            ):
                frame.addLabelBlockingItem(item)
    return adjustments


def _text_box(label):
    from qgis.PyQt.QtCore import Qt

    rect = label.rect()
    needed = label.sizeForText()
    width = min(needed.width(), rect.width())
    height = min(needed.height(), rect.height())
    h_align = int(label.hAlign())
    v_align = int(label.vAlign())
    if h_align & int(Qt.AlignHCenter):
        rect.setLeft((rect.width() - width) / 2)
    elif h_align & int(Qt.AlignRight):
        rect.setLeft(rect.right() - width)
    if v_align & int(Qt.AlignVCenter):
        rect.setTop((rect.height() - height) / 2)
    elif v_align & int(Qt.AlignBottom):
        rect.setTop(rect.bottom() - height)
    rect.setWidth(width)
    rect.setHeight(height)
    return label.mapRectToScene(rect)


def _text_box_for_review(label):
    """Return actual text footprint in page coords, expanding on genuine overflow."""
    from qgis.PyQt.QtCore import Qt

    rect = label.rect()
    needed = label.sizeForText()
    width = (
        needed.width()
        if needed.width() > rect.width() + 0.4
        else min(needed.width(), rect.width())
    )
    height = (
        needed.height()
        if needed.height() > rect.height() + 0.4
        else min(needed.height(), rect.height())
    )
    h_align = int(label.hAlign())
    v_align = int(label.vAlign())
    if h_align & int(Qt.AlignHCenter):
        left = (rect.width() - width) / 2.0
    elif h_align & int(Qt.AlignRight):
        left = rect.right() - width
    else:
        left = rect.left()
    if v_align & int(Qt.AlignVCenter):
        top = (rect.height() - height) / 2.0
    elif v_align & int(Qt.AlignBottom):
        top = rect.bottom() - height
    else:
        top = rect.top()
    rect.setLeft(left)
    rect.setTop(top)
    rect.setWidth(max(0.0, width))
    rect.setHeight(max(0.0, height))
    return label.mapRectToScene(rect)


def _rect_to_bbox_mm(rect) -> list[float] | None:
    try:
        x = float(rect.x())
        y = float(rect.y())
        w = float(rect.width())
        h = float(rect.height())
    except Exception:
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        return None
    if w < 0.0:
        x += w
        w = -w
    if h < 0.0:
        y += h
        h = -h
    return [round(x, 3), round(y, 3), round(w, 3), round(h, 3)]


def _page_size_mm(layout) -> list[float] | None:
    try:
        collection = layout.pageCollection()
        if collection is None or collection.pageCount() <= 0:
            return None
        page = collection.page(0)
        size = page.pageSize()
        factor = 1.0
        try:
            from qgis.core import QgsUnitTypes

            units = size.units()
            if units == QgsUnitTypes.LayoutInches:
                factor = 25.4
            elif units == QgsUnitTypes.LayoutCentimeters:
                factor = 10.0
            elif units == QgsUnitTypes.LayoutPoints:
                factor = 25.4 / 72.0
            elif units == QgsUnitTypes.LayoutPixels:
                dpi = float(layout.renderContext().dpi() or 96.0)
                factor = 25.4 / dpi
        except Exception:
            pass
        width = float(size.width()) * factor
        height = float(size.height()) * factor
        if math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0:
            return [round(width, 3), round(height, 3)]
    except Exception:
        return None
    return None


def _unique_id(base: str, seen: set[str]) -> str:
    candidate = base.strip() or "item"
    if candidate not in seen:
        seen.add(candidate)
        return candidate
    suffix = 2
    while f"{candidate}_{suffix}" in seen:
        suffix += 1
    unique = f"{candidate}_{suffix}"
    seen.add(unique)
    return unique


def _custom_role(item) -> str:
    try:
        return str(item.customProperty("gismap/role", "") or "").strip().lower()
    except Exception:
        return ""


def _classify_label_kind(role: str, item_id: str) -> str:
    if role == "title":
        return "title"
    lowered = item_id.lower()
    if "title" in lowered and "subtitle" not in lowered:
        return "title"
    return "text"


def _classify_map_kind(role: str, item_id: str) -> str:
    if role == "inset":
        return "inset"
    lowered = item_id.lower()
    if "locator" in lowered or "inset" in lowered:
        return "inset"
    return "map"


def _classify_picture_kind(role: str, item_id: str, picture_path: str) -> str:
    if role == "north":
        return "north"
    lowered_id = item_id.lower()
    lowered_path = picture_path.lower()
    if (
        "north" in lowered_id
        or "arrow" in lowered_id
        or "north" in lowered_path
        or "arrow" in lowered_path
        or lowered_path.startswith("base64:")
    ):
        return "north"
    return "other"


def assess_collected_layout(
    items: Sequence[Mapping[str, Any]],
    page_mm: Sequence[float] | None,
    *,
    missing_labels: int = 0,
    coverage: Mapping[str, Any] | None = None,
    item_meta: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run ``review85.assess_layout`` and package compact, JSON-safe diagnostics."""
    from gismap_mcp.review85 import TOUCH_TOLERANCE_MM, assess_layout

    verdict = assess_layout(items, page_mm, missing_labels=missing_labels)
    kind_counts = Counter()
    by_id: dict[str, Mapping[str, Any]] = {}
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        item_id = entry.get("id")
        kind = str(entry.get("kind") or "other").strip().lower()
        kind_counts[kind] += 1
        if isinstance(item_id, str) and item_id not in by_id:
            by_id[item_id] = entry

    flagged_ids: set[str] = set(verdict.get("overflow") or [])
    for pair in verdict.get("collisions") or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            flagged_ids.add(str(pair[0]))
            flagged_ids.add(str(pair[1]))

    meta_map = item_meta or {}
    flagged_items: dict[str, dict[str, Any]] = {}
    for item_id in sorted(flagged_ids):
        source = by_id.get(item_id)
        extra = meta_map.get(item_id, {})
        info: dict[str, Any] = {}
        if source is not None:
            info["kind"] = str(source.get("kind") or "other")
            info["bbox_mm"] = list(source.get("bbox_mm") or [])
            if source.get("parent_id"):
                info["parent_id"] = str(source["parent_id"])
        for key in ("role", "text"):
            if extra.get(key):
                info[key] = str(extra[key])
        if info:
            flagged_items[item_id] = info

    page_out = (
        [round(float(page_mm[0]), 3), round(float(page_mm[1]), 3)]
        if isinstance(page_mm, (list, tuple)) and len(page_mm) == 2
        else None
    )
    return {
        "available": True,
        **verdict,
        "collisions_truncated": bool(
            int(verdict.get("collision_count", 0))
            > len(verdict.get("collisions") or [])
        ),
        "tolerance_mm": TOUCH_TOLERANCE_MM,
        "page_mm": page_out,
        "item_count": len(items),
        "item_kinds": dict(sorted(kind_counts.items())),
        "flagged_items": flagged_items,
        "coverage": dict(coverage or {}),
    }


def _review_foreground(items, seen_ids, collected, item_meta, legend_content_fn):
    from qgis.core import (
        QgsLayoutItemLabel,
        QgsLayoutItemLegend,
        QgsLayoutItemMap,
        QgsLayoutItemPage,
        QgsLayoutItemPicture,
        QgsLayoutItemScaleBar,
    )

    excluded_primitives = 0
    # Pass 2: foreground layout items (labels/titles, legends, scale bars, north
    # arrows/pictures).
    kind_counters = Counter()
    for item in items:
        if isinstance(item, (QgsLayoutItemPage, QgsLayoutItemMap)):
            continue
        role = _custom_role(item)
        raw_id = str(item.id() or "").strip()
        if isinstance(item, QgsLayoutItemLabel):
            text = str(item.currentText() or "").strip()
            if not text:
                continue
            kind = _classify_label_kind(role, raw_id)
            bbox = _rect_to_bbox_mm(_text_box_for_review(item))
            if bbox is None:
                continue
            idx = kind_counters[kind]
            kind_counters[kind] += 1
            base_id = f"{kind}:{raw_id or role or idx}"
            item_id = _unique_id(base_id, seen_ids)
            collected.append({"id": item_id, "kind": kind, "bbox_mm": bbox})
            item_meta[item_id] = {"role": role or kind, "text": text[:80]}
        elif isinstance(item, QgsLayoutItemLegend):
            kind = "legend"
            bbox = _rect_to_bbox_mm(item.mapRectToScene(item.rect()))
            if bbox is None:
                continue
            if legend_content_fn is not None:
                content = legend_content_fn(item)
                if content:
                    if content[0] > bbox[2] + 0.5:
                        bbox[2] = round(float(content[0]), 3)
                    if content[1] > bbox[3] + 0.5:
                        bbox[3] = round(float(content[1]), 3)
            idx = kind_counters[kind]
            kind_counters[kind] += 1
            item_id = _unique_id(f"legend:{raw_id or idx}", seen_ids)
            entry = {"id": item_id, "kind": kind, "bbox_mm": bbox}
            collected.append(entry)
            item_meta[item_id] = {"role": role or "legend"}
        elif isinstance(item, QgsLayoutItemScaleBar):
            kind = "scale"
            bbox = _rect_to_bbox_mm(item.mapRectToScene(item.rect()))
            if bbox is None:
                continue
            idx = kind_counters[kind]
            kind_counters[kind] += 1
            item_id = _unique_id(f"scale:{raw_id or idx}", seen_ids)
            collected.append({"id": item_id, "kind": kind, "bbox_mm": bbox})
            item_meta[item_id] = {"role": role or "scale"}
        elif isinstance(item, QgsLayoutItemPicture):
            pic_path = str(getattr(item, "picturePath", lambda: "")() or "")
            kind = _classify_picture_kind(role, raw_id, pic_path)
            bbox = _rect_to_bbox_mm(item.mapRectToScene(item.rect()))
            if bbox is None:
                continue
            idx = kind_counters[kind]
            kind_counters[kind] += 1
            item_id = _unique_id(f"{kind}:{raw_id or idx}", seen_ids)
            collected.append({"id": item_id, "kind": kind, "bbox_mm": bbox})
            item_meta[item_id] = {"role": role or kind}
        else:
            # Shapes, polygons and polylines (chart tracks/bars, donut wedges,
            # panel badge backdrops, diagonal leader lines) overlap in AABB by
            # design; their page bounds remain checked in export_map.layout_items.
            excluded_primitives += 1
    return excluded_primitives


def _review_feature_labels(
    map_entries, results, seen_ids, collected, item_meta, excluded_primitives
):
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    # Pass 3: placed & unplaced map feature labels from exporter.labelingResults().
    labeled_map_count = 0
    placed_label_count = 0
    unplaced_label_count = 0
    rank_missing_count = 0
    any_labeling_results = False

    for frame, map_id, _, _ in map_entries:
        frame_results = results.get(frame.uuid()) if isinstance(results, dict) else None
        if frame_results is None or not hasattr(frame_results, "allLabels"):
            continue
        any_labeling_results = True
        labeled_map_count += 1
        grouped_bounds: dict[tuple[Any, Any], list[float]] = {}
        grouped_texts: dict[tuple[Any, Any], str] = {}
        unplaced_groups: set[tuple[Any, Any]] = set()
        ranks = int(frame.customProperty("gismap/ranks", 0) or 0)
        printed_ranks: set[str] = set()

        for index, label in enumerate(frame_results.allLabels()):
            layer_id = getattr(label, "layerID", "")
            grouped_id = getattr(label, "groupedLabelId", 0) or -(index + 1)
            group_key = (layer_id, grouped_id)
            if getattr(label, "isUnplaced", False):
                unplaced_groups.add(group_key)
                continue
            corners = getattr(label, "cornerPoints", None)
            if not corners:
                continue
            if ranks:
                printed_ranks.add(str(getattr(label, "labelText", "") or ""))
            polygon = QPolygonF(
                [
                    frame.mapToScene(frame.mapToItemCoords(QPointF(p.x(), p.y())))
                    for p in corners
                ]
            )
            rect = polygon.boundingRect()
            bbox = _rect_to_bbox_mm(rect)
            if bbox is None:
                continue
            if group_key not in grouped_bounds:
                grouped_bounds[group_key] = bbox
                grouped_texts[group_key] = str(getattr(label, "labelText", "") or "")
            else:
                prev = grouped_bounds[group_key]
                left = min(prev[0], bbox[0])
                top = min(prev[1], bbox[1])
                right = max(prev[0] + prev[2], bbox[0] + bbox[2])
                bottom = max(prev[1] + prev[3], bbox[1] + bbox[3])
                grouped_bounds[group_key] = [
                    round(left, 3),
                    round(top, 3),
                    round(right - left, 3),
                    round(bottom - top, 3),
                ]

        unplaced_label_count += len(unplaced_groups)
        if ranks > 0:
            expected_ranks = {f"{i:02d}" for i in range(1, ranks + 1)}
            rank_missing_count += len(expected_ranks - printed_ranks)

        for lbl_idx, (group_key, bbox) in enumerate(grouped_bounds.items()):
            item_id = _unique_id(f"label:{map_id}:{lbl_idx}", seen_ids)
            collected.append(
                {
                    "id": item_id,
                    "kind": "label",
                    "bbox_mm": bbox,
                    "parent_id": map_id,
                }
            )
            text = grouped_texts.get(group_key, "").strip()
            item_meta[item_id] = {
                "role": "map_label",
                **({"text": text[:80]} if text else {}),
            }
            placed_label_count += 1

    missing_labels = unplaced_label_count + rank_missing_count
    coverage = {
        "layout_items": True,
        "text_bounds": True,
        "map_labels": any_labeling_results,
        "labeled_map_count": labeled_map_count,
        "placed_labels": placed_label_count,
        "unplaced_labels": unplaced_label_count,
        "rank_missing_labels": rank_missing_count,
        "grid_annotations": False,
        "excluded_primitives": excluded_primitives,
    }
    return missing_labels, coverage


def _collect_review85_inputs(layout, items, results, *, legend_content_fn=None):
    """Collect page-space layout element and label bounds for ``review85``."""
    from qgis.core import QgsLayoutItemMap, QgsLayoutItemPage

    page_mm = _page_size_mm(layout)
    seen_ids: set[str] = set()
    collected: list[dict[str, Any]] = []
    item_meta: dict[str, dict[str, Any]] = {}
    map_entries: list[tuple[Any, str, list[float], str]] = []
    map_uuid_to_id: dict[str, str] = {}

    # Pass 1: maps and insets first so parent_id links resolve deterministically.
    for index, item in enumerate(items):
        if isinstance(item, QgsLayoutItemPage) or not isinstance(
            item, QgsLayoutItemMap
        ):
            continue
        bbox = _rect_to_bbox_mm(item.mapRectToScene(item.rect()))
        if bbox is None:
            continue
        role = _custom_role(item)
        raw_id = str(item.id() or "").strip()
        kind = _classify_map_kind(role, raw_id)
        item_id = _unique_id(f"{kind}:{raw_id or len(map_entries)}", seen_ids)
        entry: dict[str, Any] = {"id": item_id, "kind": kind, "bbox_mm": bbox}
        map_entries.append((item, item_id, bbox, kind))
        map_uuid_to_id[item.uuid()] = item_id
        collected.append(entry)
        item_meta[item_id] = {"role": role or kind}

    # Link insets contained inside a backdrop map frame via parent_id.
    backdrop_maps = [
        (mid, mbbox) for _, mid, mbbox, mkind in map_entries if mkind == "map"
    ]
    for entry in collected:
        if entry["kind"] != "inset":
            continue
        ix, iy, iw, ih = entry["bbox_mm"]
        for mid, (mx, my, mw, mh) in backdrop_maps:
            if (
                ix >= mx - 0.5
                and iy >= my - 0.5
                and ix + iw <= mx + mw + 0.5
                and iy + ih <= my + mh + 0.5
            ):
                entry["parent_id"] = mid
                break

    excluded_primitives = _review_foreground(
        items, seen_ids, collected, item_meta, legend_content_fn
    )
    missing_labels, coverage = _review_feature_labels(
        map_entries, results, seen_ids, collected, item_meta, excluded_primitives
    )
    return collected, page_mm, missing_labels, coverage, item_meta


def _check_labels(frame, results, obstacles, warn):
    from qgis.PyQt.QtCore import QPointF
    from qgis.PyQt.QtGui import QPolygonF

    metrics = {"map": frame.uuid(), "label_count": None}
    if results is None or not hasattr(results, "allLabels"):
        return metrics
    groups = set()
    ranks = int(frame.customProperty("gismap/ranks", 0))
    printed = []
    layer_groups = defaultdict(set)
    cells = defaultdict(list)
    covered = 0.0
    collisions = set()
    for index, label in enumerate(results.allLabels()):
        if getattr(label, "isUnplaced", False) or not label.cornerPoints:
            continue
        layer_id = label.layerID
        group = (layer_id, getattr(label, "groupedLabelId", 0) or -(index + 1))
        groups.add(group)
        if ranks:
            printed.append(label.labelText)
        layer_groups[layer_id].add(group)
        polygon = QPolygonF(
            [
                frame.mapToScene(frame.mapToItemCoords(QPointF(p.x(), p.y())))
                for p in label.cornerPoints
            ]
        )
        bounds = polygon.boundingRect()
        covered += label.width * label.height
        for name, rect in obstacles:
            if bounds.intersects(rect) and polygon.intersects(QPolygonF(rect)):
                collisions.add(("label_obstruction", label.labelText, name))
        # Index by page cells so dense maps only compare nearby glyphs.
        for x in range(
            math.floor(bounds.left() / 10), math.floor(bounds.right() / 10) + 1
        ):
            for y in range(
                math.floor(bounds.top() / 10), math.floor(bounds.bottom() / 10) + 1
            ):
                nearby = cells[x, y]
                for previous, text, shape in nearby:
                    if group != previous and polygon.intersects(shape):
                        collisions.add(("label_overlap", label.labelText, text))
                nearby.append((group, label.labelText, polygon))
    for code, first, second in sorted(collisions):
        warn(code, first=first, second=second, map=frame.uuid())
    extent = frame.extent()
    fraction = covered / max(1e-12, extent.width() * extent.height())
    metrics.update(label_count=len(groups), label_area_fraction=round(fraction, 5))
    if ranks:
        metrics["printed_ranks"] = sorted(printed)
        if sorted(printed) != [f"{i:02d}" for i in range(1, ranks + 1)]:
            warn(
                "rank_mismatch",
                map=frame.uuid(),
                expected=ranks,
                actual=sorted(printed),
            )
    metrics["label_layers"] = [
        {
            "name": layer.name(),
            "id": layer.id(),
            "placed": len(layer_groups[layer.id()]),
        }
        for layer in frame.layers()
        if getattr(layer, "labelsEnabled", lambda: False)()
    ]
    if fraction > .15:
        warn("dense_labels", map=frame.uuid(), fraction=round(fraction, 4))
    return metrics


def _palette_colors(layer):
    from qgis.core import (
        QgsPalettedRasterRenderer,
        QgsSingleBandPseudoColorRenderer,
        QgsCategorizedSymbolRenderer,
    )

    if not hasattr(layer, "renderer"):
        return []
    renderer = layer.renderer()
    if isinstance(renderer, QgsPalettedRasterRenderer):
        return [entry.color for entry in renderer.classes()]
    if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
        ramp = renderer.shader().rasterShaderFunction()
        # Continuous stops may repeat to clamp the ends of a stretched ramp.
        if (
            hasattr(ramp, "colorRampTypeAsQString")
            and ramp.colorRampTypeAsQString().upper() == "INTERPOLATED"
        ):
            return []
        if hasattr(ramp, "colorRampItemList"):
            return [entry.color for entry in ramp.colorRampItemList()]
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return [
            entry.symbol().color() for entry in renderer.categories() if entry.symbol()
        ]
    return []


def review(layout, exporter):
    """Keep successful exports available even on unsupported QGIS builds."""
    try:
        return _review(layout, exporter)
    except Exception as exc:
        return {
            "maps": [],
            "warnings": [{"code": "review_unavailable", "reason": str(exc)}],
            "adjustments": [],
            "min_adjacent_rgb_distance": {},
            "layout_review": {"available": False, "reason": str(exc)},
        }


def _series_review(frames, results, warn):
    """Measure the saved series in page mm, only comparing shared labeled layers."""
    from qgis.PyQt.QtCore import QPointF

    panels = sorted((int(f.customProperty("gismap/seriesIndex", -1)), f) for f in frames
                    if int(f.customProperty("gismap/seriesIndex", -1)) >= 0)
    if len(panels) < 2:
        return {}
    ref = panels[0][1]
    cols = int(ref.customProperty("gismap/seriesColumns"))
    shared = set.intersection(
        *[
            {
                layer.id()
                for layer in f.layers()
                if getattr(layer, "labelsEnabled", lambda: False)()
            }
            for _, f in panels
        ]
    )
    axes, positions = {}, []
    errors = []
    for index, frame in panels:
        row, col = divmod(index, cols)
        rect = frame.mapRectToScene(frame.rect())
        for axis, value in ((("x", col), rect.x()), (("y", row), rect.y()),
                            ("width", rect.width()), ("height", rect.height())):
            errors.append(abs(axes.setdefault(axis, value) - value))
        if (
            frame.crs() != ref.crs()
            or not math.isclose(frame.scale(), ref.scale(), rel_tol=1e-7)
            or (
                frame.extent().center().distance(ref.extent().center())
                > ref.extent().width() * 1e-7
                or frame.mapRotation() != ref.mapRotation()
            )
        ):
            warn("series_extent_mismatch", panel=index)
        for key in ("scale_bar", "north_arrow"):
            if frame.customProperty("gismap/noSpace/" + key, False):
                warn("series_no_common_space", panel=index, item=key)
        groups = defaultdict(list)
        labels = results.get(frame.uuid())
        if labels is not None:
            for label in labels.allLabels():
                if (
                    label.layerID not in shared
                    or not label.cornerPoints
                    or getattr(label, "isUnplaced", False)
                ):
                    continue
                pts = [
                    frame.mapToItemCoords(QPointF(p.x(), p.y()))
                    for p in label.cornerPoints
                ]
                key = label.layerID, label.featureId, label.labelText
                groups[key].append(
                    (
                        sum(p.x() for p in pts) / len(pts),
                        sum(p.y() for p in pts) / len(pts),
                    )
                )
        positions.append(groups)
    drift = 0.
    unmatched = 0
    for key in set().union(*positions):
        groups = [sorted(p.get(key, ())) for p in positions]
        if len({len(group) for group in groups}) > 1:
            unmatched += 1
            continue
        for centers in zip(*groups):
            drift = max(drift, max(math.dist(centers[0], pt) for pt in centers))
    if max(errors) > .05:
        warn("series_frame_mismatch", mm=round(max(errors), 3))
    if unmatched or drift > .5:
        warn("series_label_mismatch", unmatched=unmatched, mm=round(drift, 3))
    return dict(
        panels=len(panels),
        columns=cols,
        frame_error_mm=round(max(errors), 3),
        shared_label_layers=len(shared),
        unmatched=unmatched,
        max_label_drift_mm=round(drift, 3),
    )


def _review(layout, exporter):
    from .layout import _legend_content_size
    from qgis.core import (QgsLayoutItemLabel, QgsLayoutItemLegend, QgsLayoutItemMap,
                           QgsLayoutItemPicture, QgsLayoutItemScaleBar)

    warnings = []

    def warn(code, **details):
        if len(warnings) < 100:
            warnings.append({"code": code, **details})

    items = _items(layout)
    obstacles = []
    adjusted = []
    for item in items:
        if isinstance(item, QgsLayoutItemLabel):
            name = item.currentText()
            if not name.strip():
                continue
            rect = _text_box(item)
            size = item.sizeForText()
            if (
                size.width() > item.rect().width() + 0.4
                or size.height() > item.rect().height() + 0.4
            ):
                warn("text_overflow", text=name)
            before = item.customProperty("gismap/original_pt", None)
            if before is not None:
                adjusted.append(
                    {"text": name, "from_pt": before, "to_pt": item.textFormat().size()}
                )
        elif isinstance(
            item, (QgsLayoutItemLegend, QgsLayoutItemPicture, QgsLayoutItemScaleBar)
        ):
            name = item.id() or type(item).__name__
            rect = item.mapRectToScene(item.rect())
            if isinstance(item, QgsLayoutItemLegend):
                content = _legend_content_size(item)
                if content and (
                    content[0] > item.rect().width() + 0.5
                    or content[1] > item.rect().height() + 0.5
                ):
                    warn("legend_overflow", required_mm=content)
        else:
            continue
        obstacles.append((name, rect))
    for (first, left), (second, right) in combinations(obstacles, 2):
        overlap = left.intersected(right)
        if min(overlap.width(), overlap.height()) > .5:
            warn("layout_overlap", first=first, second=second)

    maps = []
    palettes = {}
    results = exporter.labelingResults() if hasattr(exporter, "labelingResults") else {}
    if not isinstance(results, dict):
        results = {}
    for frame in (item for item in items if isinstance(item, QgsLayoutItemMap)):
        maps.append(_check_labels(frame, results.get(frame.uuid()), obstacles, warn))
        if maps[-1]["label_count"] is None and any(
            getattr(layer, "labelsEnabled", lambda: False)() for layer in frame.layers()
        ):
            warn("label_review_unavailable", map=frame.uuid())
        for layer in frame.layers():
            if layer.id() in palettes:
                continue
            colors = _palette_colors(layer)
            if len(colors) < 2:
                continue
            distances = [math.dist(a.getRgb()[:3], b.getRgb()[:3])
                         for a, b in zip(colors, colors[1:]) if a.alpha() and b.alpha()]
            if distances:
                palettes[layer.id()] = round(min(distances), 2)
                if min(distances) < 12:
                    warn(
                        "similar_adjacent_colors",
                        layer=layer.name(),
                        rgb_distance=palettes[layer.id()],
                    )
    series = _series_review(
        [i for i in items if isinstance(i, QgsLayoutItemMap)], results, warn
    )
    try:
        collected_items, page_mm, missing_labels, coverage, item_meta = (
            _collect_review85_inputs(
                layout, items, results, legend_content_fn=_legend_content_size
            )
        )
        layout_review = assess_collected_layout(
            collected_items,
            page_mm,
            missing_labels=missing_labels,
            coverage=coverage,
            item_meta=item_meta,
        )
    except Exception as exc:
        layout_review = {"available": False, "reason": str(exc)}
    return {
        "maps": maps,
        "warnings": warnings,
        "adjustments": adjusted,
        "series": series,
        "min_adjacent_rgb_distance": palettes,
        "layout_review": layout_review,
    }
