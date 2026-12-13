"""OKLCH in D65 sRGB. Hue is measured in radians."""
import math


def to_oklch(rgb):
    def linear(x):
        x /= 255
        return x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4

    r, g, b = map(linear, rgb)
    lms_l = (.4122214708*r + .5363325363*g + .0514459929*b)**(1/3)
    m = (.2119034982*r + .6806995451*g + .1073969566*b)**(1/3)
    s = (.0883024619*r + .2817188376*g + .6299787005*b)**(1/3)
    light = .2104542553*lms_l + .793617785*m - .0040720468*s
    a = 1.9779984951*lms_l - 2.428592205*m + .4505937099*s
    b = .0259040371*lms_l + .7827717662*m - .808675766*s
    return light, math.hypot(a, b), math.atan2(b, a)


def mix_oklch(left, right, t):
    light, chroma, hue = left
    end, saturation, angle = right
    if chroma < 1e-7:
        hue = angle
    if saturation < 1e-7:
        angle = hue
    hue += t * math.remainder(angle - hue, math.tau)
    light += t * (end - light)
    chroma += t * (saturation - chroma)

    def channels(c):
        a, b = c * math.cos(hue), c * math.sin(hue)
        lms_l = (light + .3963377774*a + .2158037573*b)**3
        m = (light - .1055613458*a - .0638541728*b)**3
        s = (light - .0894841775*a - 1.291485548*b)**3
        return (4.0767416621*lms_l - 3.3077115913*m + .2309699292*s,
                -1.2684380046*lms_l + 2.6097574011*m - .3413193965*s,
                -.0041960863*lms_l - .7034186147*m + 1.707614701*s)

    # Preserve lightness and hue while reducing chroma to the gamut boundary.
    lo, hi = 0., chroma
    for _ in range(22):
        rgb = channels(chroma)
        if min(rgb) >= -1e-8 and max(rgb) <= 1 + 1e-8:
            lo = chroma
            if hi == lo:
                break
        else:
            hi = chroma
        chroma = (lo + hi) / 2
    return [255 * (12.92*x if x <= .0031308 else 1.055*x**(1/2.4) - .055)
            for x in channels(lo)]
