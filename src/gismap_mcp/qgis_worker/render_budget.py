"""Bounded, process-local reuse of verified print deliverables."""
from collections import OrderedDict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from gismap_mcp.utils.presets import PACKAGE_TEMPLATES_DIR, default_user_presets_dir

_recent = OrderedDict()


def _digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.digest()


def input_digest(path):
    st = path.stat()
    if st.st_size < 16 * 1024**2:
        return _digest(path)
    h = sha256(f"{st.st_size}:{st.st_mtime_ns}".encode())
    with path.open("rb") as stream:
        for offset in (0, st.st_size // 2, st.st_size - 65536):
            stream.seek(offset)
            h.update(stream.read(65536))
    return h.digest()


def sidecars(path):
    suffixes = {".dbf", ".prj", ".qpj", ".shx", ".qix", ".sbn", ".sbx", ".cpg",
                    ".qml", ".aux", ".xml", ".ovr", ".msk", ".tfw", ".tifw", ".wld",
                    ".tab", ".rrd", ".vat", ".clr", ".qmd"}
    return {f for f in path.parent.iterdir()
            if f.name.casefold().startswith(path.stem.casefold() + ".")
            and f.suffix.lower() in suffixes and f.is_file()}


def _inputs(params):
    from .layout import _layer_path

    files = set()
    for layer in params["layers"]:
        raw, spec = _layer_path(layer)
        path = Path(raw).expanduser().resolve()
        if (
            not path.is_file()
            or path.suffix.lower()
            not in {".gpkg", ".geojson", ".tif", ".tiff", ".shp", ".asc"}
            or spec.get("style_path")
            or isinstance(spec.get("style"), str)
        ):
            return None
        files.add(path)
        if path.suffix.lower() == ".gpkg":
            if any(
                Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")
            ):
                return None
        # Include world files, masks, overviews, QML and shapefile components.
        files.update(sidecars(path))
    for folder in (PACKAGE_TEMPLATES_DIR, default_user_presets_dir()):
        if folder:
            files.update(f.resolve() for f in folder.glob("*.json"))
    return {f: input_digest(f) for f in files}


def _outputs(result):
    paths = [
        result[k]
        for k in ("project_path", "qpt_path", "quality_path", "comparison_path")
    ]
    paths.extend(result.get("output_paths", []))
    paths.extend(item["path"] for item in result["export"]["exports"])
    for row in result["quality_loop"]["candidates"]:
        if row.get("preview"):
            paths.extend([row["preview"], row["project_path"]])
    return {Path(f): _digest(Path(f)) for f in set(paths)}


def _compact_layout_review(review):
    if not isinstance(review, dict):
        return None
    if not review.get("available"):
        return {k: review[k] for k in ("available", "reason") if k in review}
    return {
        k: review[k]
        for k in (
            "available",
            "score",
            "collision_count",
            "collisions",
            "overflow",
            "missing_labels",
        )
        if k in review
    }


def _compact_adaptive_layout(info):
    if not isinstance(info, dict):
        return None
    return {
        k: info[k]
        for k in (
            "applied",
            "mode",
            "map_occupancy",
            "frame_occupancy",
            "aspect_match_ratio",
            "adjustments",
        )
        if k in info
    }


def _brief(result):
    summary = {
        k: result[k]
        for k in (
            "ok",
            "project_path",
            "layout_name",
            "preset",
            "qpt_path",
            "quality_path",
            "comparison_path",
            "review_required",
            "compliance_notice",
            "output_paths",
            "preferences",
        )
        if k in result
    }
    loop = result["quality_loop"]
    summary["quality_loop"] = {
        k: loop[k]
        for k in (
            "plan",
            "mode",
            "preview_count",
            "selected",
            "skipped_candidates",
            "auto_review",
        )
        if k in loop
    }
    summary["quality_loop"]["final"] = {
        k: loop["final"][k]
        for k in (
            "labels",
            "lost_labels",
            "warnings",
            "unmet_preferences",
            "export_ok",
            "layout_problems",
        )
    }
    summary["quality_loop"]["final"]["design_flags"] = loop["final"]["print_quality"][
        "flags"
    ]
    final_review = _compact_layout_review(loop["final"].get("layout_review"))
    if final_review is not None:
        summary["quality_loop"]["final"]["layout_review"] = final_review
    final_adaptive = _compact_adaptive_layout(loop["final"].get("adaptive_layout"))
    if final_adaptive is not None:
        summary["quality_loop"]["final"]["adaptive_layout"] = final_adaptive
    summary["export"] = {k: result["export"][k] for k in (
        "ok", "layout_ok", "raster_checks_ok", "review_required", "dpi"
    )}
    export_review = _compact_layout_review(result["export"].get("layout_review"))
    if export_review is not None:
        summary["export"]["layout_review"] = export_review
    summary["export"]["exports"] = [
        {k: item[k] for k in ("path", "format")} for item in result["export"]["exports"]
    ]
    return summary


def execute(params, render):
    opts = params["quality_loop"]
    reuse = opts.get("reuse", False)
    compact = opts.get("compact", False)
    if not reuse and not compact:
        return render()
    state = "off"
    inputs = None
    if reuse:
        state = "bypass"
        # Component order determines stack order and colors in ranked layouts.
        ranked = (params.get("map_statistics") or {}).get("ranked") or {}
        key = (Path.cwd(), json.dumps(params, ensure_ascii=False, sort_keys=True),
               tuple(ranked.get("components", {})))
        try:
            inputs = _inputs(params)
            if inputs:
                state = "miss"
                cached = _recent.pop(key, None)
                if cached:
                    previous, files, saved = cached
                    if previous == inputs and all(
                        _digest(f) == digest for f, digest in files.items()
                    ):
                        _recent[key] = cached
                        return dict(deepcopy(saved), reuse_status="hit")
        except OSError:
            pass
    result = render()
    response = _brief(result) if compact and result["ok"] else result
    if inputs and result["ok"]:
        try:
            if _inputs(params) == inputs:
                _recent[key] = inputs, _outputs(result), deepcopy(response)
                while len(_recent) > 8:
                    _recent.popitem(last=False)
            else:
                state = "bypass"
        except OSError:
            state = "bypass"
    return dict(response, reuse_status=state)
