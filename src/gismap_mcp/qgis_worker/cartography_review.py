"""Check layout items and actual exported label footprints in page coordinates."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import math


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
            change = {"action": "fit_text", "text": item.text(), "from_pt": original, "to_pt": fmt.size()}
            adjustments.append(change)
            item.setCustomProperty("gismap/original_pt", original)

    for frame in (item for item in items if isinstance(item, QgsLayoutItemMap)):
        for item in items:
            if isinstance(item, (QgsLayoutItemLegend, QgsLayoutItemPicture, QgsLayoutItemScaleBar,
                                 QgsLayoutItemLabel)) and frame.sceneBoundingRect().intersects(
                                     item.mapRectToScene(item.rect())):
                frame.addLabelBlockingItem(item)
    return adjustments


def _text_box(label):
    from qgis.PyQt.QtCore import Qt

    rect = label.rect()
    needed = label.sizeForText()
    width = min(needed.width(), rect.width())
    height = min(needed.height(), rect.height())
    if label.hAlign() == Qt.AlignHCenter:
        rect.setLeft((rect.width() - width) / 2)
    elif label.hAlign() == Qt.AlignRight:
        rect.setLeft(rect.right() - width)
    if label.vAlign() == Qt.AlignVCenter:
        rect.setTop((rect.height() - height) / 2)
    elif label.vAlign() == Qt.AlignBottom:
        rect.setTop(rect.bottom() - height)
    rect.setWidth(width)
    rect.setHeight(height)
    return label.mapRectToScene(rect)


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
        polygon = QPolygonF([frame.mapToScene(frame.mapToItemCoords(QPointF(p.x(), p.y())))
                             for p in label.cornerPoints])
        bounds = polygon.boundingRect()
        covered += label.width * label.height
        for name, rect in obstacles:
            if bounds.intersects(rect) and polygon.intersects(QPolygonF(rect)):
                collisions.add(("label_obstruction", label.labelText, name))
        # Index by page cells so dense maps only compare nearby glyphs.
        for x in range(math.floor(bounds.left() / 10), math.floor(bounds.right() / 10) + 1):
            for y in range(math.floor(bounds.top() / 10), math.floor(bounds.bottom() / 10) + 1):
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
            warn("rank_mismatch", map=frame.uuid(), expected=ranks, actual=sorted(printed))
    metrics["label_layers"] = [
        {"name": layer.name(), "id": layer.id(), "placed": len(layer_groups[layer.id()])}
        for layer in frame.layers() if getattr(layer, "labelsEnabled", lambda: False)()
    ]
    if fraction > .15:
        warn("dense_labels", map=frame.uuid(), fraction=round(fraction, 4))
    return metrics


def _palette_colors(layer):
    from qgis.core import QgsPalettedRasterRenderer, QgsSingleBandPseudoColorRenderer, QgsCategorizedSymbolRenderer

    if not hasattr(layer, "renderer"):
        return []
    renderer = layer.renderer()
    if isinstance(renderer, QgsPalettedRasterRenderer):
        return [entry.color for entry in renderer.classes()]
    if isinstance(renderer, QgsSingleBandPseudoColorRenderer):
        ramp = renderer.shader().rasterShaderFunction()
        # Continuous stops may repeat to clamp the ends of a stretched ramp.
        if hasattr(ramp, "colorRampTypeAsQString") and ramp.colorRampTypeAsQString().upper() == "INTERPOLATED":
            return []
        if hasattr(ramp, "colorRampItemList"):
            return [entry.color for entry in ramp.colorRampItemList()]
    if isinstance(renderer, QgsCategorizedSymbolRenderer):
        return [entry.symbol().color() for entry in renderer.categories() if entry.symbol()]
    return []


def review(layout, exporter):
    """Keep successful exports available even on unsupported QGIS builds."""
    try:
        return _review(layout, exporter)
    except Exception as exc:
        return {"maps": [], "warnings": [{"code": "review_unavailable", "reason": str(exc)}],
                "adjustments": [], "min_adjacent_rgb_distance": {}}


def _series_review(frames, results, warn):
    """Measure the saved series in page mm, only comparing shared labeled layers."""
    from qgis.PyQt.QtCore import QPointF

    panels = sorted((int(f.customProperty("gismap/seriesIndex", -1)), f) for f in frames
                    if int(f.customProperty("gismap/seriesIndex", -1)) >= 0)
    if len(panels) < 2:
        return {}
    ref = panels[0][1]
    cols = int(ref.customProperty("gismap/seriesColumns"))
    shared = set.intersection(*[{l.id() for l in f.layers() if getattr(l, "labelsEnabled", lambda: False)()}
                                 for _, f in panels])
    axes, positions = {}, []
    errors = []
    for index, frame in panels:
        row, col = divmod(index, cols)
        rect = frame.mapRectToScene(frame.rect())
        for axis, value in ((("x", col), rect.x()), (("y", row), rect.y()),
                            ("width", rect.width()), ("height", rect.height())):
            errors.append(abs(axes.setdefault(axis, value) - value))
        if frame.crs() != ref.crs() or not math.isclose(frame.scale(), ref.scale(), rel_tol=1e-7) or (
                frame.extent().center().distance(ref.extent().center()) > ref.extent().width() * 1e-7
                or frame.mapRotation() != ref.mapRotation()):
            warn("series_extent_mismatch", panel=index)
        for key in ("scale_bar", "north_arrow"):
            if frame.customProperty("gismap/noSpace/" + key, False):
                warn("series_no_common_space", panel=index, item=key)
        groups = defaultdict(list)
        labels = results.get(frame.uuid())
        if labels is not None:
            for label in labels.allLabels():
                if label.layerID not in shared or not label.cornerPoints or getattr(label, "isUnplaced", False):
                    continue
                pts = [frame.mapToItemCoords(QPointF(p.x(), p.y())) for p in label.cornerPoints]
                key = label.layerID, label.featureId, label.labelText
                groups[key].append((sum(p.x() for p in pts)/len(pts), sum(p.y() for p in pts)/len(pts)))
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
    return dict(panels=len(panels), columns=cols, frame_error_mm=round(max(errors), 3),
                shared_label_layers=len(shared), unmatched=unmatched, max_label_drift_mm=round(drift, 3))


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
            if (size.width() > item.rect().width() + .4 or size.height() > item.rect().height() + .4):
                warn("text_overflow", text=name)
            before = item.customProperty("gismap/original_pt", None)
            if before is not None:
                adjusted.append({"text": name, "from_pt": before, "to_pt": item.textFormat().size()})
        elif isinstance(item, (QgsLayoutItemLegend, QgsLayoutItemPicture, QgsLayoutItemScaleBar)):
            name = item.id() or type(item).__name__
            rect = item.mapRectToScene(item.rect())
            if isinstance(item, QgsLayoutItemLegend):
                content = _legend_content_size(item)
                if content and (content[0] > item.rect().width() + .5 or content[1] > item.rect().height() + .5):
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
                    warn("similar_adjacent_colors", layer=layer.name(), rgb_distance=palettes[layer.id()])
    series = _series_review([i for i in items if isinstance(i, QgsLayoutItemMap)], results, warn)
    return {"maps": maps, "warnings": warnings, "adjustments": adjusted, "series": series,
            "min_adjacent_rgb_distance": palettes}
