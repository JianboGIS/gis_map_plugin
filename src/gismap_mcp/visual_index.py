"""Optional local SqueezeNet spatial descriptors. Images never leave the machine."""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3

from PIL import Image

from .preferences import location

DIGEST = "1eeff551a67ae8d565ca33b572fc4b66e3ef357b0eb2863bb9ff47a918cc4088"
NAME = "squeezenet1.1-7.onnx"


def model_file():
    default = Path(location()).parent/NAME
    return Path(os.environ.get("GISMAP_VISUAL_MODEL", default))


def compare(query, files, *, cache=True):
    import cv2
    import numpy as np

    model = model_file()
    if sha256(model.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Unexpected SqueezeNet model digest")
    dbfile = location()
    if cache:
        dbfile.parent.mkdir(parents=True, exist_ok=True)
    net = None
    hits = 0

    def vector(file):
        nonlocal net, hits
        path = Path(file)
        key = "v1:"+sha256(path.read_bytes()).hexdigest()
        row = db.execute(
            "SELECT descriptor FROM vectors WHERE key=?", (key,)
        ).fetchone()
        if row:
            hits += 1
            return np.frombuffer(row[0], dtype="<f4")
        if net is None:
            net = cv2.dnn.readNetFromONNX(str(model))
        with Image.open(path, formats=["PNG","JPEG","WEBP"]) as im:
            if min(im.size) < 64 or im.width*im.height > 50_000_000:
                raise ValueError("Visual query outside image size limits")
            im.thumbnail((224,224), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB",(224,224),"white")
            rgba = im.convert("RGBA")
            canvas.paste(
                rgba,
                ((224 - im.width) // 2, (224 - im.height) // 2),
                rgba.getchannel("A"),
            )
        pixels = (np.asarray(canvas)/255.-[.485,.456,.406])/[.229,.224,.225]
        net.setInput(pixels.transpose(2,0,1)[None].astype(np.float32))
        layer = next(
            n for n in net.getLayerNames() if n.endswith("squeezenet0_concat7")
        )
        features = net.forward(layer)[0]
        # Preserve layout information alongside pooled semantic activations.
        spatial = np.stack([b.mean((1,2)) for a in np.array_split(features,3,axis=1)
                            for b in np.array_split(a,3,axis=2)])
        desc = np.concatenate((features.mean((1,2))*3, spatial.ravel()))
        desc = (desc/max(float(np.linalg.norm(desc)),1e-10)).astype("<f4")
        db.execute("INSERT OR REPLACE INTO vectors VALUES (?,?)",(key,desc.tobytes()))
        return desc

    with closing(sqlite3.connect(dbfile if cache else ":memory:",timeout=30)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, descriptor BLOB)"
        )
        ref = vector(query)
        scores = [round(float(ref @ vector(f)),5) for f in files]
        db.execute(
            "DELETE FROM vectors WHERE rowid NOT IN (SELECT rowid FROM vectors ORDER "
            "BY rowid DESC LIMIT 512)"
        )
    return scores, dict(model=NAME, compared=len(files), cache_hits=hits)
