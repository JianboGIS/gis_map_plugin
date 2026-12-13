"""Local, reversible cartography preferences from explicit user feedback."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .utils.presets import default_user_presets_dir, USER_PRESETS_DIR

SCOPES = (
    "ranked",
    "choropleth",
    "surface",
    "terrain",
    "statistics",
    "zoning",
    "detail",
    "series",
)
SIZES = {"title_pt": (9, 15), "legend_pt": (6, 10), "panel_pt": (7, 11)}
CHOICES = {
    "north_arrow": ("top-left", "top-right"),
    "legend": ("bottom-left", "bottom-right"),
    "captions": ("below",),
    "ticks": ("interior_ticks",),
}
COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def fields(scope):
    if scope not in SCOPES:
        raise ValueError("Unknown map workflow")
    if scope == "ranked":
        return {"title_pt", "panel_pt", "stack_colors", "ramp"}
    keys = {"title_pt", "legend_pt", "ticks"}
    if scope in ("series", "detail"):
        keys.update(("panel_pt", "captions"))
    else:
        keys.update(("north_arrow", "legend", "scale_fraction", "arrow_fraction"))
    if scope in ("surface", "terrain", "series", "choropleth"):
        keys.add("palette")
    return keys


def validate(scope, values):
    if not isinstance(values, dict) or set(values) - fields(scope):
        raise ValueError(f"Allowed {scope} preferences: {sorted(fields(scope))}")
    for key, val in values.items():
        if key == "arrow_fraction":
            valid = type(val) in (int, float) and .05 <= val <= .13
        elif key == "scale_fraction":
            valid = type(val) in (int, float) and .15 <= val <= .45
        elif key in SIZES:
            low, high = SIZES[key]
            valid = type(val) in (float, int) and low <= val <= high
        elif key in CHOICES:
            valid = val in CHOICES[key]
        elif key == "palette":
            valid = isinstance(val, str) and re.fullmatch("[a-zA-Z0-9_-]{1,64}", val)
            if isinstance(val, list):
                valid = 2 <= len(val) <= 32 and all(
                    isinstance(c, str) and COLOR.fullmatch(c) for c in val
                )
        else:
            n = 3 if key == "stack_colors" else 6
            valid = (isinstance(val, list) and len(val) == n and
                     all(isinstance(c, str) and COLOR.fullmatch(c) for c in val)
                     and len({c.lower() for c in val}) == n)
        if not valid:
            raise ValueError(f"Invalid {scope} preference: {key}")
    return values


def location():
    return (default_user_presets_dir() or USER_PRESETS_DIR) / "preferences.sqlite3"


@contextmanager
def _database(write=False):
    path = location()
    if not write and not path.exists():
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(
        path if write else path.resolve().as_uri() + "?mode=ro", uri=not write
    )
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, action TEXT,
                    settings TEXT, sample TEXT,
                    recorded TEXT DEFAULT CURRENT_TIMESTAMP)""")
            yield db
    finally:
        db.close()


def _events(db, scope):
    if db is None or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback'"
    ).fetchone():
        return []
    return [
        dict(
            id=i, action=a, values=validate(scope, json.loads(s)), sample=h, recorded=t
        )
        for i, a, s, h, t in db.execute(
            "SELECT id,action,settings,sample,recorded FROM feedback WHERE scope=? "
            "ORDER BY id",
            (scope,),
        )
    ]


def _resolve(events):
    pins = {}
    votes = defaultdict(dict)
    for event in events:
        for key, value in event["values"].items():
            action = event["action"]
            if action == "set":
                pins[key] = value
            elif action == "unset":
                pins.pop(key, None)
            else:
                votes[key][event["sample"]] = (
                    json.dumps(value),
                    1 if action == "approve" else -1,
                )
    learned = {}
    for key, samples in votes.items():
        scores = Counter()
        for item, weight in samples.values():
            scores[item] += weight
        best = scores.most_common(2)
        if best and best[0][1] >= 2 and (len(best) == 1 or best[0][1] > best[1][1]):
            learned[key] = json.loads(best[0][0])
    return dict(
        pinned=pins, learned=learned, effective={**learned, **pins}, events=len(events)
    )


def show(scope=None, history=False):
    scopes = [scope] if scope else SCOPES
    report = {}
    with _database() as db:
        for key in scopes:
            fields(key)
            entries = _events(db, key)
            if entries or scope:
                report[key] = _resolve(entries)
                if history:
                    report[key]["history"] = entries
    return report


def change(scope, action, values=None, sample=None):
    fields(scope)
    if action not in ("set", "unset", "approve", "reject", "undo", "forget"):
        raise ValueError("Unsupported preference action")
    if action not in ("undo", "forget", "unset"):
        validate(scope, values)
    with _database(True) as db:
        entries = _events(db, scope)
        if action == "forget":
            db.execute("DELETE FROM feedback WHERE scope=?", (scope,))
        elif action == "undo":
            if entries:
                db.execute("DELETE FROM feedback WHERE id=?", (entries[-1]["id"],))
        else:
            if action == "unset":
                values = {
                    k: v
                    for k, v in _resolve(entries)["pinned"].items()
                    if k in (values or [])
                }
            if not values:
                raise ValueError("Choose at least one setting")
            validate(scope, values)
            if action in ("approve", "reject"):
                if not isinstance(sample, str) or not re.fullmatch(
                    "[0-9a-f]{64}", sample
                ):
                    raise ValueError("Feedback needs a rendered image fingerprint")
            else:
                sample = None
            db.execute(
                "INSERT INTO feedback(scope,action,settings,sample) VALUES(?,?,?,?)",
                (scope, action, json.dumps(values, sort_keys=True), sample),
            )
        return _resolve(_events(db, scope))


def fingerprint(path):
    """Ignore volatile PNG timestamps and other export metadata."""
    h = sha256()
    with Path(path).open("rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Expected a PNG export")
        while True:
            header = f.read(8)
            if len(header) < 8:
                raise ValueError("Incomplete PNG export")
            length = int.from_bytes(header[:4], "big")
            kind = header[4:]
            if kind == b"IEND":
                break
            if kind in (b"IHDR", b"PLTE", b"IDAT", b"tRNS"):
                while length:
                    chunk = f.read(min(length, 1024*1024))
                    if not chunk:
                        raise ValueError("Incomplete PNG export")
                    h.update(chunk)
                    length -= len(chunk)
            else:
                f.seek(length, 1)
            f.seek(4, 1)
    return h.hexdigest()


def snapshot(params, final, exported, checked):
    """Only expose whitelisted visual choices. No layer values, paths or titles."""
    scope = params["_preference_scope"]
    layout = final["layout"]
    png = next(Path(e["path"]) for e in exported["exports"] if e["format"] == "png")
    values = dict(layout.get("observed", {}))
    if "arrow_fraction" in params.get("_design", {}):
        values["arrow_fraction"] = params["_design"]["arrow_fraction"]
    if "scale_fraction" in params.get("_design", {}):
        values["scale_fraction"] = params["_design"]["scale_fraction"]
    values.update(checked.get("visual", {}).get("positions", {}))
    if layout.get("panel_labels") and all(
            p.get("placement") == "below" for p in layout["panel_labels"]):
        values["captions"] = "below"
    if all(m.get("grid", {}).get("frame") == "interior_ticks" for m in layout["maps"]):
        values["ticks"] = "interior_ticks"
    if layout.get("panel_pt"):
        values["panel_pt"] = layout["panel_pt"]
    if layout["typography"].get("title_pt"):
        values["title_pt"] = layout["typography"]["title_pt"]
    if layout.get("legend", {}).get("visible"):
        values["legend_pt"] = layout["legend"].get("legend_pt")
    if "palette" in fields(scope):
        for layer in params["layers"]:
            if isinstance(layer, dict) and isinstance(layer.get("style"), dict):
                style = layer["style"]
                if style.get("palette") and layer.get("legend", True):
                    values["palette"] = style["palette"]
                    break
    observed = {}
    for key, value in values.items():
        try:
            observed.update(validate(scope, {key: value}))
        except ValueError:
            continue
    return dict(
        scope=scope,
        values=observed,
        sources=params.get("_preference_sources", {}),
        png=png.name,
        fingerprint=fingerprint(png),
    )


def feedback(action, scope, audit, keys):
    path = Path(audit)
    report = json.loads(path.read_text(encoding="utf8"))
    design = report["design"]
    if design["scope"] != scope:
        raise ValueError("Choose the matching workflow")
    png = path.parent / Path(design["png"]).name
    if fingerprint(png) != design["fingerprint"]:
        raise ValueError("Image changed since review")
    if not keys or set(keys) - design["values"].keys():
        raise ValueError(f"Choose observed settings from {sorted(design['values'])}")
    return change(
        scope, action, {k: design["values"][k] for k in keys}, design["fingerprint"]
    )


def apply_action(params):
    """Mutations require an explicit action and scope; review votes require an audit."""
    action, scope = params.get("action"), params.get("scope")
    if set(params) - {"scope", "action", "values", "audit", "keys"}:
        raise ValueError("Unknown preference option")
    if action == "show":
        return show(scope)
    fields(scope)
    if action in ("approve", "reject"):
        if not isinstance(params.get("keys"), list) or not params.get("audit"):
            raise ValueError("Review feedback requires audit and keys")
        return feedback(action, scope, params["audit"], params["keys"])
    if action == "unset":
        if not isinstance(params.get("keys"), list):
            raise ValueError("Use keys to unset preferences")
        return change(scope, action, params["keys"])
    return change(scope, action, params.get("values"))


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=["show", "set", "unset", "approve", "reject", "undo", "forget"],
    )
    parser.add_argument("scope", nargs="?", choices=SCOPES)
    parser.add_argument("items", nargs="*")
    args = parser.parse_args()
    try:
        if args.action == "show":
            result = show(args.scope, history=True)
        elif args.action in ("approve", "reject"):
            result = feedback(args.action, args.scope, args.items[0], args.items[1:])
        else:
            values = json.loads(args.items[0]) if args.action == "set" else args.items
            result = change(args.scope, args.action, values)
    except (ValueError, OSError, IndexError, KeyError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
