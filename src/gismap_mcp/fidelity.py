"""Compare exports of the same data with an approved print reference."""
import json
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

# Fractional page boxes, independent of export DPI.
REGIONS = {
    "ranked": {"map": (.025, .14, .435, .92), "ranking": (.46, .09, .98, .69),
               "composition": (.46, .70, .98, .92)},
    "detail": {"overview": (0, .07, .65, .94), "detail_a": (.65, .07, 1, .51),
               "detail_b": (.65, .51, 1, .94)},
}


def compare(reference, candidate, profile):
    def read(path):
        with Image.open(path) as image:
            return image.size, image.convert("RGB").resize(
                (960, 768), Image.Resampling.LANCZOS
            )

    size, old = read(reference)
    current, new = read(candidate)
    delta = ImageChops.difference(old, new)
    regions = {}
    for name, box in {"page": (0, 0, 1, 1), **REGIONS[profile]}.items():
        part = delta.crop(
            tuple(
                round(value * scale) for value, scale in zip(box, (960, 768, 960, 768))
            )
        )
        mean = sum(ImageStat.Stat(part).mean) / 3
        r, g, b = part.split()
        histogram = ImageChops.lighter(ImageChops.lighter(r, g), b).histogram()
        changed = sum(histogram[33:]) / sum(histogram)
        regions[name] = dict(
            mean_absolute_error=round(mean, 3),
            changed_fraction=round(changed, 5),
            passed=mean <= 4 and changed <= 0.04,
        )
    aspect_error = abs((current[0] / current[1]) / (size[0] / size[1]) - 1)
    return dict(
        profile=profile,
        reference_size=size,
        actual_size=current,
        aspect_error=round(aspect_error, 5),
        regions=regions,
        passed=aspect_error <= 0.005
        and all(region["passed"] for region in regions.values()),
    )


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=REGIONS)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    result = compare(args.reference, args.candidate, args.profile)
    print(json.dumps(result, indent=2))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
