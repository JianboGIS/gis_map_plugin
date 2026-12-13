"""Bounded reference image measurements for editable cartographic designs."""
import colorsys
import math
from collections import Counter
from pathlib import Path
from statistics import median

from PIL import Image


def _bands(values, threshold):
    runs = []
    for i, value in enumerate(values):
        if value >= threshold:
            if runs and i == runs[-1][1]+1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
    return runs


def ring_count(image):
    """Look for repeated colored annuli with pale centres and clear surrounds."""
    small = image.copy()
    small.thumbnail((480, 480))
    w,h = small.size
    px = small.load()
    centers = []
    for r in range(6, min(35, min(w,h)//4)+1, 2):
        offsets = [[(round(scale*r*math.cos(i*math.pi/8)), round(scale*r*math.sin(i*math.pi/8)))
                    for i in range(16)] for scale in (1, .42, 1.55)]
        margin = math.ceil(r*1.56)
        for y in range(margin,h-margin, max(2,r//4)):
            for x in range(margin,w-margin,max(2,r//4)):
                if min(px[x,y]) < 206:
                    continue
                for dx,dy in offsets[0][::4]:
                    rgb = px[x+dx,y+dy]
                    if max(rgb)-min(rgb) < 28:
                        break
                else:
                    if (all(min(px[x+dx,y+dy]) > 200 for dx,dy in offsets[1])
                            and sum(min(px[x+dx,y+dy]) > 198 for dx,dy in offsets[2]) >= 9
                            and sum(max(px[x+dx,y+dy])-min(px[x+dx,y+dy]) >= 28
                                    for dx,dy in offsets[0]) >= 14
                            and all(math.dist((x,y),p)>r for p in centers)):
                        centers.append((x,y))
    return len(centers)


def measure(path):
    path = Path(path).expanduser()
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as src:
        if min(src.size) < 64 or src.width*src.height > 50_000_000:
            raise ValueError("Reference size outside 64 px minimum or 50 MP maximum")
        src.thumbnail((900, 900))
        bg = Image.new("RGB", src.size, "white")
        rgba = src.convert("RGBA")
        bg.paste(rgba, mask=rgba.getchannel("A"))
    w, h = bg.size
    hues = Counter()
    cols, rows = [0]*w, [0]*h
    edge = [0]*w
    white = 0
    for i, (r, g, b) in enumerate(bg.get_flattened_data() if hasattr(bg, "get_flattened_data") else bg.getdata()):
        x, y = i%w, i//w
        hi, lo = max(r,g,b), min(r,g,b)
        if hi-lo < 35 and hi < 156:
            cols[x] += 1
            rows[y] += 1
        elif lo > 237:
            white += 1
        elif hi-lo > 38 and hi > 70:
            hue = colorsys.rgb_to_hsv(r/255,g/255,b/255)[0]*360
            hues[round(hue/15)%24] += 1
            if x >= w*.9:
                edge[x] += 1
    vertical = _bands(cols, .43*h)
    horizontal = _bands(rows, .43*w)
    thickness = [b-a+1 for a,b in vertical+horizontal if b-a < 6]
    return dict(source=path.name, aspect=round(w/h,3), whitespace=round(white/(w*h),3),
                vertical_rules=len(vertical), horizontal_rules=len(horizontal), rings=ring_count(bg),
                pen_mm=round(max(.14,min(.26,median(thickness)*180/w)),2) if thickness else .2,
                right_colorbar=any(b-a >= 2 for a,b in _bands(edge,.53*h)),
                hue_degrees=hues.most_common(1)[0][0]*15 if sum(hues.values()) > .005*w*h else None)


def ramp(hue, count):
    """Use a monotone lightness scale instead of reproducing a categorical key."""
    colors = []
    for i in range(count):
        t = i/max(1,count-1)
        rgb = colorsys.hls_to_rgb(((hue+48*t)%360)/360, .91-.73*t, .28+.21*t)
        colors.append("#%02x%02x%02x" % tuple(round(v*255) for v in rgb))
    return colors


def learn(paths):
    if not isinstance(paths,list) or not 1 <= len(paths) <= 8 or not all(isinstance(p,str) for p in paths):
        raise ValueError("Supply 1–8 local reference images")
    images = [measure(p) for p in paths]
    if all(i["whitespace"] > .995 for i in images):
        raise ValueError("Blank reference images")
    hues = [i["hue_degrees"] for i in images if i["hue_degrees"] is not None]
    hue = Counter(hues).most_common(1)[0][0] if hues else None
    dense = any(i["vertical_rules"] >= 3 and i["horizontal_rules"] >= 2 for i in images)
    return dict(images=images, hue=hue, ramp=ramp(hue,7) if hue is not None else None,
                composition=any(i["rings"]>=2 for i in images),
                frame_mm=median(i["pen_mm"] for i in images), gap_mm=2 if dense else 3.5,
                legend_mm=25 if any(i["right_colorbar"] for i in images) else 28)


def transfer(layer, profile):
    if not profile or profile["hue"] is None or layer.get("role") not in ("scenario","classes"):
        return layer
    style = layer.get("style", {})
    if style.get("palette") not in (None,"auto"):
        return layer
    if layer["role"] == "scenario":
        return {**layer,"style":{**style,"palette":profile["ramp"]}}
    entries = style.get("classes")
    if not isinstance(entries,list) or not all(isinstance(e,dict) for e in entries):
        raise ValueError("Ordinal classes require a list of labeled class objects")
    # Explicit colors (including water) remain fixed. List order defines rank.
    colors = iter(ramp(profile["hue"],sum(not e.get("color") for e in entries)))
    entries = [e if e.get("color") else dict(e,color=next(colors)) for e in entries]
    return {**layer,"style":{**style,"classes":entries}}
