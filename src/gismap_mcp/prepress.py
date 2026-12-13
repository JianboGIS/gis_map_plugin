"""Print diagnostics for the generated PDF and class swatches."""

from math import hypot

# Machado et al. (2009), severity 1.0, applied to linear sRGB.
MATRICES = {
    "protanopia": [
        [0.152286, 1.052583, -0.204868],
        [0.114503, 0.786281, 0.099216],
        [-0.003882, -0.048116, 1.051998],
    ],
    "deuteranopia": [
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.01182, 0.04294, 0.968881],
    ],
    "tritanopia": [
        [1.255528, -0.076749, -0.178779],
        [-0.078411, 0.930809, 0.147602],
        [0.004733, 0.691367, 0.3039],
    ],
    "grayscale": [[0.2126, 0.7152, 0.0722]] * 3,
}


def proof_colors(path, palettes, ramps=None):
    import numpy as np
    from PIL import Image, ImageColor

    from .qgis_worker.styling import _rgb_to_lab

    with Image.open(path) as source:
        source.thumbnail((1050, 1050))
        # PDF proofs are printed on white paper. Transparent PNG pixels may have
        # arbitrary RGB, which must not become opaque black in a proof.
        rgba = source.convert("RGBA")
        paper = Image.new("RGB", source.size, "white")
        paper.paste(rgba, mask=rgba.getchannel("A"))
        image = np.asarray(paper)
    results = {}
    for name, matrix in MATRICES.items():

        def simulate(pixels, matrix=matrix):
            rgb = np.asarray(pixels, dtype=np.float32) / 255
            linear = np.where(
                rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4
            )
            mapped = np.clip(linear @ np.asarray(matrix, dtype=np.float32).T, 0, 1)
            return (
                np.where(
                    mapped <= 0.0031308,
                    12.92 * mapped,
                    1.055 * mapped ** (1 / 2.4) - 0.055,
                )
                * 255
            )

        target = path.with_suffix(f".{name}.png")
        Image.fromarray(np.rint(simulate(image)).astype("uint8")).save(target)
        collisions = []
        closest = {}
        threshold = 8.0
        total = 0
        for layer, items in palettes.items():
            if len(items) < 2:
                continue
            colors = simulate([ImageColor.getrgb(item[2])[:3] for item in items])
            lab = np.asarray([_rgb_to_lab(c) for c in colors])
            nearest = float("inf")
            for i in range(len(items) - 1):
                distances = np.linalg.norm(lab[i + 1 :] - lab[i], axis=1)
                offset = int(distances.argmin())
                if distances[offset] < nearest:
                    nearest = float(distances[offset])
                    closest[layer] = {
                        "values": [items[i][0], items[i + 1 + offset][0]],
                        "delta_e76": round(nearest, 3),
                    }
                near = np.flatnonzero(distances < threshold)
                total += len(near)
                for j in near[: 20 - len(collisions)]:
                    collisions.append([layer, items[i][0], items[i + 1 + j][0]])
        gradients = {}
        for layer, stops in (ramps or {}).items():
            if len(stops) < 2:
                continue
            colors = simulate([ImageColor.getrgb(stop[1])[:3] for stop in stops])
            lab = np.asarray([_rgb_to_lab(c) for c in colors])
            differences = np.linalg.norm(np.diff(lab, axis=0), axis=1)
            nearest = int(differences.argmin())
            gradients[layer] = {
                "sampled_stops": len(stops),
                "lightness_range": round(float(np.ptp(lab[:, 0])), 2),
                "minimum_adjacent_delta_e76": round(float(differences[nearest]), 3),
                "values": [stops[nearest][0], stops[nearest+1][0]],
            }
        results[name] = {
            "gradients": gradients,
            "image": target.name,
            "collisions": collisions,
            "collision_count": total,
            "nearest_pairs": closest,
            "threshold_delta_e76": threshold,
            "palette_status": "checked" if closest else "no_comparable_swatches",
        }
    return results


def _multiply_matrix(
    left: tuple[float, float, float, float, float, float],
    right: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = left
    a2, b2, c2, d2, e2, f2 = right
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_matrix(
    matrix: tuple[float, float, float, float, float, float], x: float, y: float
) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    return a * x + c * y + e, b * x + d * y + f


def _path_bbox_mm(
    points: list[tuple[float, float]],
    matrix: tuple[float, float, float, float, float, float],
    page_height_pt: float | None,
) -> list[float] | None:
    if not points:
        return None
    transformed = [_apply_matrix(matrix, px, py) for px, py in points]
    xs = [pt[0] for pt in transformed]
    ys = [pt[1] for pt in transformed]
    scale = 25.4 / 72.0
    x0, x1 = min(xs) * scale, max(xs) * scale
    if page_height_pt is not None:
        y0 = (page_height_pt - max(ys)) * scale
        y1 = (page_height_pt - min(ys)) * scale
    else:
        y0, y1 = min(ys) * scale, max(ys) * scale
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


class _PdfInspection:
    """Accumulate diagnostics across pages and nested form streams."""

    def __init__(self, thin_threshold_mm):
        self.thin_threshold_mm = thin_threshold_mm
        self.fonts, self.missing = set(), set()
        self.visible_strokes: list[float] = []
        self.invisible_strokes = 0
        self.zero_width_strokes = 0
        self.thin_strokes = 0
        self.diagnostics_map: dict[tuple[int, str, str, float, float], dict] = {}
        self.vectors = 0
        self.text_runs = 0
        self.image_draws = 0

    def _fonts(self, resources):
        for font in (
            resources.get("/Font", {}).get_object().values()
            if "/Font" in resources
            else ()
        ):
            obj = font.get_object()
            for descendant in obj.get("/DescendantFonts", [obj]):
                item = descendant.get_object()
                label = str(item.get("/BaseFont", "unknown"))
                self.fonts.add(label)
                if item.get("/Subtype") == "/Type3" and "/CharProcs" in item:
                    continue
                descriptor = item.get("/FontDescriptor")
                if not descriptor or not any(
                    key in descriptor.get_object()
                    and descriptor.get_object()[key].get_data()
                    for key in ("/FontFile", "/FontFile2", "/FontFile3")
                ):
                    self.missing.add(label)

    def _paint(
        self,
        op,
        has_path,
        path_points,
        matrix,
        width,
        stroke_alpha,
        fill_alpha,
        page_index,
        page_height_pt,
    ):
        stroke = op not in (b"f", b"f*", b"F")
        fill = op not in (b"S", b"s")
        if has_path and (
            (stroke and stroke_alpha > 0) or (fill and fill_alpha > 0)
        ):
            self.vectors += 1
        if stroke:
            if not has_path or stroke_alpha <= 0.0:
                self.invisible_strokes += 1
            else:
                a, b, c, d = matrix[:4]
                stroke_mm = width * min(hypot(a, b), hypot(c, d)) * 25.4 / 72.0
                self.visible_strokes.append(stroke_mm)
                if stroke_mm <= 0.0:
                    self.zero_width_strokes += 1
                    category = "zero_width"
                elif stroke_mm < self.thin_threshold_mm:
                    self.thin_strokes += 1
                    category = "thin"
                else:
                    category = None
                if category is not None:
                    rounded_mm = round(stroke_mm, 4)
                    key = (
                        page_index,
                        category,
                        op.decode("ascii"),
                        rounded_mm,
                        round(stroke_alpha, 3),
                    )
                    bbox = _path_bbox_mm(path_points, matrix, page_height_pt)
                    entry = self.diagnostics_map.get(key)
                    if entry is None:
                        self.diagnostics_map[key] = {
                            "page": page_index,
                            "category": category,
                            "operator": op.decode("ascii"),
                            "stroke_mm": rounded_mm,
                            "stroke_alpha": round(stroke_alpha, 3),
                            "count": 1,
                            "bbox_mm": bbox,
                        }
                    else:
                        entry["count"] += 1
                        if bbox is not None:
                            if entry["bbox_mm"] is None:
                                entry["bbox_mm"] = bbox
                            else:
                                cur = entry["bbox_mm"]
                                entry["bbox_mm"] = [
                                    round(min(cur[0], bbox[0]), 2),
                                    round(min(cur[1], bbox[1]), 2),
                                    round(max(cur[2], bbox[2]), 2),
                                    round(max(cur[3], bbox[3]), 2),
                                ]

    def _draw_object(
        self,
        resources,
        args,
        matrix,
        width,
        fill_alpha,
        stroke_alpha,
        page_index,
        page_height_pt,
        depth,
    ):
        from pypdf.generic import ContentStream

        xobjects = (
            resources.get("/XObject", {}).get_object()
            if "/XObject" in resources
            else {}
        )
        form_ref = xobjects.get(args[0])
        if form_ref is None:
            return
        form = form_ref.get_object()
        if form.get("/Subtype") == "/Image":
            self.image_draws += 1
        elif form.get("/Subtype") == "/Form":
            form_matrix = matrix
            if "/Matrix" in form:
                raw = form["/Matrix"]
                if len(raw) >= 6:
                    form_matrix = _multiply_matrix(
                        matrix, tuple(float(v) for v in raw[:6])
                    )
            self.walk(
                form["/Resources"].get_object()
                if "/Resources" in form
                else resources,
                ContentStream(form, self.pdf),
                form_matrix,
                width,
                fill_alpha,
                stroke_alpha,
                page_index,
                page_height_pt,
                depth + 1,
            )

    def walk(
        self,
        resources,
        stream,
        matrix=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        width=1.0,
        fill_alpha=1.0,
        stroke_alpha=1.0,
        page_index=1,
        page_height_pt=None,
        depth=0,
    ):
        if depth > 12:
            raise ValueError("Too many nested PDF forms")
        self._fonts(resources)
        ext_gstates = (
            resources.get("/ExtGState", {}).get_object()
            if "/ExtGState" in resources
            else {}
        )
        stack = []
        path_points: list[tuple[float, float]] = []
        has_path = False
        for args, op in stream.operations:
            if op == b"q":
                stack.append((matrix, width, stroke_alpha, fill_alpha))
            elif op == b"Q" and stack:
                matrix, width, stroke_alpha, fill_alpha = stack.pop()
            elif op == b"cm":
                matrix = _multiply_matrix(matrix, tuple(float(v) for v in args[:6]))
            elif op == b"w":
                width = float(args[0])
            elif op == b"gs":
                gs_ref = ext_gstates.get(args[0])
                if gs_ref is not None:
                    gs_obj = gs_ref.get_object()
                    if "/LW" in gs_obj:
                        width = float(gs_obj["/LW"])
                    if "/ca" in gs_obj:
                        fill_alpha = float(gs_obj["/ca"])
                    if "/CA" in gs_obj:
                        stroke_alpha = float(gs_obj["/CA"])
            elif op in (b"Tj", b"TJ", b"'", b'"'):
                strings = args[0] if op == b"TJ" else args[-1:]
                if any(isinstance(chunk, (str, bytes)) and chunk for chunk in strings):
                    self.text_runs += 1
            elif op == b"INLINE IMAGE":
                self.image_draws += 1
            elif op in (b"m", b"l"):
                if op == b"l":
                    has_path = True
                if len(args) >= 2:
                    path_points.append((float(args[0]), float(args[1])))
            elif op == b"re":
                has_path = True
                if len(args) >= 4:
                    rx, ry, rw, rh = (float(v) for v in args[:4])
                    path_points.extend([(rx, ry), (rx + rw, ry + rh)])
            elif op in (b"c", b"v", b"y"):
                has_path = True
                for idx in range(0, len(args) - 1, 2):
                    path_points.append((float(args[idx]), float(args[idx + 1])))
            elif op == b"n":
                has_path = False
                path_points = []
            elif op in (b"S", b"s", b"B", b"B*", b"b", b"b*", b"f", b"f*", b"F"):
                self._paint(
                    op, has_path, path_points, matrix, width, stroke_alpha, fill_alpha,
                    page_index, page_height_pt,
                )
                has_path = False
                path_points = []
            elif op == b"Do":
                self._draw_object(
                    resources, args, matrix, width, fill_alpha, stroke_alpha,
                    page_index, page_height_pt, depth,
                )

    def report(self, pages):
        diagnostics = sorted(
            self.diagnostics_map.values(),
            key=lambda item: (
                0 if item["category"] == "zero_width" else 1,
                item["stroke_mm"],
                item["page"],
                -item["count"],
            ),
        )
        return {
            "fonts": sorted(self.fonts),
            "missing_fonts": sorted(self.missing),
            "vector_paths": self.vectors,
            "pages": pages,
            "text_runs": self.text_runs,
            "image_draws": self.image_draws,
            "minimum_stroke_mm": round(min(self.visible_strokes), 4)
            if self.visible_strokes
            else None,
            "visible_strokes": len(self.visible_strokes),
            "invisible_strokes": self.invisible_strokes,
            "zero_width_strokes": self.zero_width_strokes,
            "thin_strokes": self.thin_strokes,
            "stroke_diagnostics": diagnostics,
        }


def inspect_pdf(path, *, thin_threshold_mm: float = 0.08):
    """Inspect actual font streams, stroked paths and the current PDF transform.

    Distinguishes genuinely invisible strokes (stroke alpha ``/CA <= 0`` or an
    empty path with no drawing segments) from real visible zero-width hairlines
    (``0 w``) and thin strokes (``0 < stroke_mm < thin_threshold_mm``). Never
    hides visible hairline or thin-line risk: ``minimum_stroke_mm`` is computed
    strictly over all visible stroked paths.
    """
    from pypdf import PdfReader

    inspection = _PdfInspection(thin_threshold_mm)
    pages = []
    try:
        with path.open("rb") as source:
            pdf = PdfReader(source)
            inspection.pdf = pdf
            for page_index, page in enumerate(pdf.pages, start=1):
                media = page.cropbox
                unit = float(page.get("/UserUnit", 1))
                left, bottom, right, top = (float(v) * unit for v in media)
                rotation = page.rotation % 360
                base = {
                    0: (unit, 0, 0, unit, -left, -bottom),
                    90: (0, -unit, unit, 0, -bottom, right),
                    180: (-unit, 0, 0, -unit, right, top),
                    270: (0, unit, -unit, 0, top, -left),
                }[rotation]
                page_width_pt, page_height_pt = right - left, top - bottom
                if rotation in (90, 270):
                    page_width_pt, page_height_pt = page_height_pt, page_width_pt
                pages.append(
                    {
                        "width_mm": round(page_width_pt * 25.4 / 72, 3),
                        "height_mm": round(page_height_pt * 25.4 / 72, 3),
                    }
                )
                contents = page.get_contents()
                if contents is not None:
                    inspection.walk(
                        page["/Resources"].get_object(),
                        contents,
                        matrix=base,
                        page_index=page_index,
                        page_height_pt=page_height_pt,
                    )
    except Exception as exc:  # noqa: BLE001 - parser failures require manual review
        return {"error": type(exc).__name__}
    return inspection.report(pages)
