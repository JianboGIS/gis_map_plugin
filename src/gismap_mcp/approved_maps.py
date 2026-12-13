"""Opt-in local bindings of reviewed templates to unchanged data, independent of
path."""

import json
from pathlib import Path

from .recipes import CATALOG, NAME, folder, _saved
from .qgis_worker.render_budget import _digest


def signature(raw):
    path = Path(raw)
    if path.suffix.lower() not in (".gpkg", ".tif", ".tiff", ".geojson") or any(
        Path(str(path) + suffix).exists()
        for suffix in ("-wal", "-journal", ".msk", ".ovr")
    ):
        return None
    if any(path.with_suffix(ext).exists() for ext in (".tfw", ".tifw", ".wld", ".qml")):
        return None
    aux = Path(str(path) + ".aux.xml")
    return _digest(path).hex() + (":" + _digest(aux).hex() if aux.is_file() else "")


def bind(name, kind, sources):
    if not NAME.fullmatch(name) or kind not in CATALOG or kind == "auto":
        raise ValueError("Specify a saved name and an explicit workflow")
    _saved(name, [{"path": p} for p in sources])
    hashes = [signature(p) for p in sources]
    if None in hashes or len(hashes) != len(set(hashes)):
        raise ValueError("Use distinct, stable local datasets")
    record = dict(
        kind=kind, hashes=hashes, template=_digest(folder() / (name + ".json")).hex()
    )
    with (folder() / (name + ".match.json")).open("x", encoding="utf8") as f:
        json.dump(record, f, indent=2)


def _records(kind):
    for path in sorted(folder().glob("*.match.json")):
        name = path.name[:-len(".match.json")]
        if not NAME.fullmatch(name):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf8"))
            if (
                isinstance(record, dict)
                and record.get("kind") in CATALOG
                and (not kind or record["kind"] == kind)
                and isinstance(record.get("hashes"), list)
                and all(isinstance(h, str) for h in record["hashes"])
                and record.get("template") == _digest(folder() / (name + ".json")).hex()
            ):
                yield name, record
        except (OSError, ValueError, TypeError):
            continue

def lookup(paths, kind):
    candidates = [
        (name, r) for name, r in _records(kind) if len(r["hashes"]) == len(paths)
    ]
    if not candidates:
        return None
    hashes = [signature(p) for p in paths]
    if None in hashes or len(set(hashes)) != len(hashes):
        return None
    matches = [(name, r["kind"], [hashes.index(h) for h in r["hashes"]])
               for name, r in candidates if all(h in hashes for h in r["hashes"])
               and len(set(r["hashes"])) == len(paths)]
    return matches[0] if len(matches) == 1 else None


def source_style(path, kind):
    """Only reuse field mappings or palettes, never project-specific captions or
    extents."""
    records = list(_records(kind))
    if not records:
        return None
    digest = signature(path)
    found = []
    for name, record in records:
        if digest not in record["hashes"]:
            continue
        spec = json.loads((folder() / (name + ".json")).read_text(encoding="utf-8-sig"))
        stats = spec.get("map_statistics", {})
        if kind == "ranked" and stats.get("ranked"):
            layer = spec["layers"][-1]
            style = stats["ranked"]
        elif kind == "statistics" and "layer" in stats:
            layer = spec["layers"][stats["layer"]]
            style = dict(classes=[[c["value"], c["label"], c["color"]]
                                  for c in layer["style"]["classes"]])
            if layer.get("name"):
                style["metric"] = layer["name"]
        else:
            continue
        if layer["source"] == record["hashes"].index(digest):
            found.append(style)
    return found[0] if found and all(s == found[0] for s in found) else None


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("kind")
    parser.add_argument("sources", nargs="+")
    args = parser.parse_args()
    bind(args.name, args.kind, args.sources)
