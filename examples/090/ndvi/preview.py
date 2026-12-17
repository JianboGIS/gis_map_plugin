"""Native-resolution, north-up previews of the three GISMap output grids."""

import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFont


def ramp(values, change):
    palette = (
        ["#9a391d", "#e39758", "#faf6e9", "#61b6b1", "#004c56"]
        if change
        else ["#794022", "#cca063", "#f1e4a6", "#9fc365", "#44845c", "#063e3e"]
    )
    rgb = np.array([ImageColor.getrgb(c) for c in palette])
    stops = np.linspace(-0.6, 0.6, 5) if change else np.linspace(-0.2, 1, 6)
    colors = np.stack([np.interp(values, stops, channel) for channel in rgb.T], -1)
    colors[~np.isfinite(values)] = [82, 83, 109]
    return Image.fromarray(colors.astype("uint8"))


def font(size, bold=False):
    names = (
        ("arialbd.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("arial.ttf", "DejaVuSans.ttf")
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(out):
    canvas = Image.new("RGB", (1672, 852), "#faf9f3")
    draw = ImageDraw.Draw(canvas)
    ink = "#18383a"
    draw.text((48, 22), "Vegetation change near Vercelli, Italy", ink, font(36, True))
    draw.text(
        (48, 74),
        "Sentinel-2B   /   10 m pixels   /   UTM zone 32N   /   North up",
        ink,
        font(19),
    )
    for i, (name, title) in enumerate(
        (
            ("jun", "27 June 2024    /    NDVI"),
            ("sep", "15 September 2024    /    NDVI"),
            ("change", "September minus June    /    NDVI"),
        )
    ):
        x = 48 + 532 * i
        draw.text((x, 124), title, ink, font(22, True))
        canvas.paste(ramp(np.load(out / f"{name}.npy"), i == 2), (x, 163))
        limits = (-0.6, 0.6) if i == 2 else (-0.2, 1)
        legend = ramp(np.linspace(*limits, 512)[None, :], i == 2)
        canvas.paste(legend.resize((512, 14)), (x, 695))
        for j, val in enumerate(np.linspace(*limits, 5)):
            draw.text(
                (x + 128 * j, 719),
                f"{val:.1f}",
                ink,
                font(17),
                anchor=("lt" if not j else "rt" if j == 4 else "mt"),
            )
    draw.rectangle((48, 776, 147, 781), fill=ink)
    draw.text((160, 767), "1 km", ink, font(18))
    draw.rectangle((292, 769, 311, 788), fill="#52536d")
    draw.text((323, 767), "Masked pixels", ink, font(18))
    draw.text(
        (48, 809), "Contains modified Copernicus Sentinel data 2024", ink, font(17)
    )
    canvas.save(out / "R05.png")
