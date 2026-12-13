"""Print diagnostics for the generated PDF and class swatches."""

from math import hypot
from itertools import combinations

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


def proof_colors(path, palettes):
    import numpy as np
    from PIL import Image, ImageColor

    with Image.open(path) as source:
        source.thumbnail((1050, 1050))
        image = np.asarray(source.convert("RGB"))
    results = {}
    for name, matrix in MATRICES.items():

        def simulate(pixels):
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
        for layer, items in palettes.items():
            if len(items) < 2:
                continue
            colors = simulate([ImageColor.getrgb(item[2])[:3] for item in items])
            for i, j in combinations(range(len(items)), 2):
                # RMS channel distance is a screening heuristic, not a JND.
                if np.linalg.norm(colors[i] - colors[j]) < 12 * 3**0.5:
                    collisions.append([layer, items[i][0], items[j][0]])
                    if len(collisions) >= 20:
                        break
            if len(collisions) >= 20:
                break
        results[name] = dict(image=target.name, collisions=collisions)
    return results


def inspect_pdf(path):
    """Inspect actual font streams, stroked paths and the current PDF transform."""
    from pypdf import PdfReader
    from pypdf.generic import ContentStream

    fonts, missing = set(), set()
    strokes = []
    vectors = 0

    def walk(resources, stream, transform=(1, 0, 0, 1), width=1, depth=0):
        nonlocal vectors
        if depth > 12:
            raise ValueError("Too many nested PDF forms")
        for font in (
            resources.get("/Font", {}).get_object().values()
            if "/Font" in resources
            else ()
        ):
            obj = font.get_object()
            for descendant in obj.get("/DescendantFonts", [obj]):
                item = descendant.get_object()
                label = str(item.get("/BaseFont", "unknown"))
                fonts.add(label)
                if item.get("/Subtype") == "/Type3" and "/CharProcs" in item:
                    continue
                descriptor = item.get("/FontDescriptor")
                if not descriptor or not any(
                    key in descriptor.get_object()
                    and descriptor.get_object()[key].get_data()
                    for key in ("/FontFile", "/FontFile2", "/FontFile3")
                ):
                    missing.add(label)
        stack = []
        for args, op in stream.operations:
            if op == b"q":
                stack.append((transform, width))
            elif op == b"Q" and stack:
                transform, width = stack.pop()
            elif op == b"cm":
                a, b, c, d = transform
                x, y, z, w = map(float, args[:4])
                transform = a * x + c * y, b * x + d * y, a * z + c * w, b * z + d * w
            elif op == b"w":
                width = float(args[0])
            elif op in (b"S", b"s", b"B", b"B*", b"b", b"b*", b"f", b"f*", b"F"):
                vectors += 1
                if op not in (b"f", b"f*", b"F"):
                    a, b, c, d = transform
                    strokes.append(width * min(hypot(a, b), hypot(c, d)) * 25.4 / 72)
            elif op == b"Do":
                form = resources["/XObject"][args[0]]
                if form.get("/Subtype") == "/Form":
                    walk(
                        form["/Resources"] if "/Resources" in form else resources,
                        ContentStream(form, pdf),
                        transform,
                        width,
                        depth + 1,
                    )

    try:
        with path.open("rb") as source:
            pdf = PdfReader(source)
            for page in pdf.pages:
                walk(page["/Resources"], page.get_contents())
    except Exception as exc:
        return {"error": type(exc).__name__}
    return dict(
        fonts=sorted(fonts),
        missing_fonts=sorted(missing),
        vector_paths=vectors,
        minimum_stroke_mm=round(min(strokes), 4) if strokes else None,
    )
