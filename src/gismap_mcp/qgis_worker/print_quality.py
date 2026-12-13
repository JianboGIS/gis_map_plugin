"""Whole-page visual measures. Score ink distribution separately from map extent."""
from statistics import median


def typography(layout, title):
    from qgis.core import QgsLayoutItemLabel

    sizes, heading = [], None
    for item in layout.items():
        if (
            not isinstance(item, QgsLayoutItemLabel)
            or not item.isVisible()
            or not item.text().strip()
        ):
            continue
        size = item.textFormat().size()
        if item.text() == title:
            heading = size
        elif size > 0:
            sizes.append(size)
    return dict(
        min_pt=min(sizes, default=None),
        body_pt=median(sizes) if sizes else None,
        title_pt=heading,
        text_count=len(sizes),
    )


def balance(tiles):
    """Square-root weighting limits the influence of solid raster cores."""
    h, w = len(tiles), len(tiles[0])
    total = x = y = 0.0
    lr = tb = 0
    for i, row in enumerate(tiles):
        for j, value in enumerate(row):
            mass = float(value)**.5
            total += mass
            x += mass * (j + .5)
            y += mass * (i + .5)
            if value < .015:
                lr += 1 if j < w//2 else -1
                tb += 1 if i < h//2 else -1
    if not total:
        return {}
    x, y = x / (total*w), y / (total*h)
    lr, tb = 2*lr/(w*h), 2*tb/(w*h)
    return dict(
        center=[round(x, 4), round(y, 4)], blank_delta=[round(lr, 4), round(tb, 4)]
    )


def composition(metrics, layout):
    """Soft costs only. Asymmetric geography is legitimate."""
    ratios, excess, clearance = [], [], []
    for frame in layout["maps"]:
        box = frame["rect_mm"]
        arrow = frame.get("north_arrow", {})
        if arrow.get("visible") and arrow.get("size_mm"):
            ratio = arrow["size_mm"] / min(box["width_mm"], box["height_mm"])
            ratios.append(round(ratio, 4))
            excess.append(max(0, .07-ratio, ratio-.12)*60)
        scale = frame.get("scale_bar", {})
        if scale.get("visible") and scale.get("width_mm"):
            ratio = scale["width_mm"] / box["width_mm"]
            excess.append(max(0, .12-ratio, ratio-.42)*18)
        legend = frame.get("legend", {})
        if legend.get("clearance_mm") is not None:
            clearance.append(legend["clearance_mm"])
    costs = dict(proportions=round(min(5, max(excess, default=0)), 2),
                 breathing_room=round(max(0, 7-min(clearance, default=7))*.65, 2))
    if "center" in metrics:
        x, y = metrics["center"]
        costs.update(balance=round(min(6, 32*((x-.5)**2+(y-.5)**2)**.5), 2),
                     blank_asymmetry=round(sum(map(abs, metrics["blank_delta"]))*4, 2))
    return dict(
        arrow_ratios=ratios,
        clearance_mm=min(clearance, default=None),
        **{
            k: metrics[k]
            for k in ("center", "blank_delta", "title_body_ratio")
            if k in metrics
        },
    ), costs


def distribution(path):
    """12 x 16 tile coverage avoids treating white space between bars as empty
    panels."""
    import numpy as np
    from qgis.PyQt.QtCore import QSize
    from qgis.PyQt.QtGui import QImage, QImageReader

    reader = QImageReader(path)
    reader.setScaledSize(QSize(640, 480))
    img = reader.read().convertToFormat(QImage.Format_RGBA8888)
    if img.isNull():
        return {}
    pixels = np.frombuffer(img.constBits().asstring(img.sizeInBytes()), dtype=np.uint8)
    pixels = pixels.reshape(480, 640, 4)
    ink = (pixels[:, :, :3].min(axis=2) < 239) & (pixels[:, :, 3] > 32)
    tiles = ink.reshape(12, 40, 16, 40).mean(axis=(1, 3))
    return dict(
        **balance(tiles),
        blank_tile_fraction=round(float((tiles < 0.015).mean()), 4),
        ink_fraction=round(float(ink.mean()), 4),
    )


def evaluate(metrics):
    """Heuristics for paper figures, not fixed publication requirements."""
    minimum = metrics.get("min_pt")
    heading = metrics.get("title_pt")
    body = metrics.get("body_pt")
    contrast = heading / body if body and heading else None
    blank = metrics.get("blank_tile_fraction", 0)
    ink = metrics.get("ink_fraction", .5)
    penalties = dict(
        whitespace=round(max(0, blank - .38) * 36, 2),
        density=round(max(0, .08 - ink, ink - .96) * 120, 2),
        small_text=round(max(0, 6 - minimum) * 6, 2) if minimum is not None else 0,
        hierarchy=round(max(0, 1.22 - contrast) * 15, 2) if contrast is not None else 0,
    )
    return dict(**metrics, title_body_ratio=round(contrast, 2) if contrast else None,
                flags=[key for key, value in penalties.items() if value > 0]), penalties
