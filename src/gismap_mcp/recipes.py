"""Expand short, declarative map requests before handing them to QGIS."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import re

from .utils.presets import default_user_presets_dir, USER_PRESETS_DIR

DEFAULTS = {"mode": "standard", "dpi": 600, "compact": True, "reuse": True}
CATALOG = {
    "auto": (
        "infer workflow from layers and optional request; "
        "plan_only=true returns the match without rendering"
    ),
    "surface": "continuous single-band raster; optional range [min,max], palette",
    "ranked": (
        "polygon + optional outline; name_field, components "
        "{field:label} (3), unit, optional top, breaks"
    ),
    "choropleth": "vector; field, optional count, palette, label_field",
    "zoning": "class raster; classes as [[code,label,optional color],...]",
    "terrain": "DEM; optional range [min,max], palette",
    "series": (
        "2/3/4/6 rasters; range [min,max], metric, panel_labels, "
        "optional palette"
    ),
    "detail": "class raster; classes, panel_extents [null,box1,...,box6], panel_labels",
    "statistics": (
        "class raster; classes, values, optional charts, line (second "
        "input DEM)"
    ),
}
COLORS = [
    "#00756a",
    "#e59227",
    "#9963aa",
    "#4086c5",
    "#c14c56",
    "#887438",
    "#71b5aa",
    "#52517e",
]
RAMP = ["#edf5f3", "#a9dcd5", "#65b7b5", "#27828c", "#124663"]
LAYOUT_KEYS = {
    "lang",
    "locator",
    "preset",
    "title",
    "subtitle",
    "footer",
    "legend_title",
    "panel_labels",
    "panel_layers",
    "panel_extents",
    "map_statistics",
    "scale_adaptive",
}
LAYER_KEYS = {
    "name",
    "style",
    "visible",
    "legend",
    "generalize",
    "opacity",
    "blend_mode",
    "context_layer",
    "panel",
    "panel_index",
    "map_index",
}
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def folder():
    return (default_user_presets_dir() or USER_PRESETS_DIR) / "recipes"


def catalog():
    return dict(
        builtins=CATALOG,
        saved=sorted(
            "@" + f.stem
            for f in folder().glob("*.json")
            if NAME.fullmatch(f.stem) and f.is_file()
        ),
    )


def _check_layer(layer):
    if set(layer) - LAYER_KEYS or (
        "style" in layer and not isinstance(layer["style"], dict)
    ):
        raise ValueError(
            "Saved recipes require inline styles and no file paths or "
            "extra layer options"
        )


def freeze(params):
    """Replace input paths with ordered, deduplicated slots. Never save destinations."""
    if "recipe" in params:
        params = dict(params)
        recipe = params.pop("recipe")
        params["layers"] = [
            {"path": x} if isinstance(x, str) else x for x in params["layers"]
        ]
        params = expand(params, recipe)
        if "auto_recipe" in params:
            raise ValueError(
                "Freeze an explicit recipe after reviewing the automatic selection"
            )
        params.pop("_preference_sources", None)
    unknown = (
        set(params)
        - LAYOUT_KEYS
        - {
            "layers",
            "project_path",
            "quality_loop",
            "layout_name",
            "_design",
            "_preference_scope",
            "_adaptive_furniture",
        }
    )
    if unknown:
        raise ValueError(f"Unsupported recipe settings: {sorted(unknown)}")
    result = {
        key: deepcopy(value) for key, value in params.items() if key in LAYOUT_KEYS
    }
    if params.get("_design"):
        result["_design"] = params["_design"]
    if params.get("_preference_scope"):
        result["_preference_scope"] = params["_preference_scope"]
    if params.get("_adaptive_furniture"):
        result["_adaptive_furniture"] = True
    loop = params.get("quality_loop") or {}
    if "paper" in loop:
        raise ValueError("Save individual maps rather than paper requests")
    if loop:
        result["quality_loop"] = {k: loop[k] for k in (
            "purpose", "column", "reference_layout", "visual_feedback"
        ) if k in loop}
    result["layers"] = []
    sources = []
    for item in params["layers"]:
        layer = {"path": item} if isinstance(item, str) else dict(item)
        path = layer.pop("path", None)
        if not isinstance(path, str) or not path:
            raise ValueError("Every layer needs a path")
        _check_layer(layer)
        if path not in sources:
            sources.append(path)
        result["layers"].append(dict(layer, source=sources.index(path)))
    if not sources:
        raise ValueError("Empty recipe")
    return result, sources


def _saved(name, layers):
    if not NAME.fullmatch(name):
        raise ValueError("Invalid saved recipe name")
    try:
        spec = json.loads((folder() / (name + ".json")).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"Cannot read recipe @{name}: {exc}") from exc
    if not isinstance(spec, dict) or set(spec) - LAYOUT_KEYS - {
        "layers",
        "quality_loop",
        "_design",
        "_preference_scope",
        "_adaptive_furniture",
    }:
        raise ValueError("Invalid saved layout keys")
    loop = spec.get("quality_loop", {})
    if not isinstance(loop, dict) or set(loop) - {
        "purpose",
        "column",
        "reference_layout",
        "visual_feedback",
    }:
        raise ValueError("Invalid saved layout options")
    items = spec.pop("layers", None)
    if (
        not isinstance(items, list)
        or not items
        or any(set(x) != {"path"} for x in layers)
    ):
        raise ValueError("Saved recipes take ordered input paths only")
    expanded, used = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Invalid saved layer")
        index = item.pop("source", None)
        if type(index) is not int or not 0 <= index < len(layers):
            raise ValueError("Missing recipe input")
        _check_layer(item)
        used.add(index)
        expanded.append(dict(item, path=layers[index]["path"]))
    if len(used) != len(layers):
        raise ValueError("Unexpected extra recipe input")
    return dict(spec, layers=expanded)


def _number(v):
    return type(v) in (int, float) and math.isfinite(v)


def _classes(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Provide classes as [[code,label,optional color],...]")
    values = set()
    result = []
    for i, row in enumerate(rows):
        if (
            not isinstance(row, list)
            or len(row) not in (2, 3)
            or not _number(row[0])
            or row[0] in values
            or not isinstance(row[1], str)
            or not row[1].strip()
        ):
            raise ValueError("Class codes must be unique numbers with nonempty labels")
        if len(row) == 2 and i >= len(COLORS):
            raise ValueError("Supply explicit colors for more than eight classes")
        color = row[2] if len(row) == 3 else COLORS[i]
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("Use #RRGGBB colors")
        result.append(dict(value=row[0], label=row[1], color=color))
        values.add(row[0])
    return result


def _builtin(name, opts, layers, labels, extents):
    if name not in CATALOG:
        raise ValueError(f"Unknown recipe. Choose from {', '.join(CATALOG)} or @name")
    result = {}
    if name == "ranked":
        return _ranked_recipe(layers, labels, extents, opts)
    metric = opts.pop("metric", None)
    if metric is not None and (not isinstance(metric, str) or not metric.strip()):
        raise ValueError("metric must be a nonempty legend title")
    n = 1
    if name == "series":
        if (not isinstance(labels, list) or len(labels) not in (2, 3, 4, 6)
                or not all(isinstance(s, str) and s.strip() for s in labels)
                or len(set(labels)) != len(labels) or not metric):
            raise ValueError("Provide metric and 2, 3, 4 or 6 distinct panel_labels")
        n = len(labels)
    style = _thematic_style(name, opts)

    profile = name == "statistics" and "line" in opts
    start = n + int(profile)
    if len(layers) < start:
        raise ValueError("Missing thematic layer or profile DEM")
    context, background = [], []
    for layer in layers[start:]:
        role = layer.pop("role", "boundary")
        if role == "background":
            layer["context_layer"] = True
            layer.setdefault("legend", False)
            layer.setdefault(
                "style",
                dict(
                    renderer="pseudocolor",
                    classes=8,
                    palette=["#fbfaf5", "#f5f5ed", "#e3ece6", "#d3e2dc"],
                ),
            )
            background.append(layer)
        elif role == "boundary":
            layer.setdefault("style", dict(renderer="single", color="transparent",
                                           stroke_color="#253f4b", stroke_width=.25))
            context.append(layer)
        else:
            raise ValueError("Use boundary or background for additional layers")
    for layer in layers[:n]:
        if "style" in layer or (metric and layer.get("name", metric) != metric):
            raise ValueError(
                "Use recipe style options and a shared metric for thematic layers"
            )
        layer["style"] = deepcopy(style)
        if metric:
            layer["name"] = metric
    result["layers"] = context + layers[:start] + background
    k = len(context)
    under = list(range(k + start, len(result["layers"])))
    if name == "series":
        result["panel_layers"] = [list(range(k)) + [k+i] + under for i in range(n)]
    elif name == "detail":
        if (
            not extents
            or not 2 <= len(extents) <= 7
            or extents[0] is not None
            or not all(extents[1:])
        ):
            raise ValueError("detail needs an overview and 1 to 6 extents")
        result["panel_layers"] = [list(range(k+1)) + under for _ in extents]
    elif name == "statistics":
        values = opts.pop("values", None)
        codes = {c["value"] for c in style["classes"]}
        if (
            not isinstance(values, list)
            or not values
            or not all(_number(v) and v in codes for v in values)
        ):
            raise ValueError("Specify values from the listed class codes")
        charts = opts.pop(
            "charts", ["bars", "profile"] if profile else ["bars", "marginals"]
        )
        if (
            not isinstance(charts, list)
            or not charts
            or ("profile" in charts) != profile
            or any(c not in ("bars", "profile", "marginals", "donut") for c in charts)
        ):
            raise ValueError("Profile needs both line and a second DEM input")
        stats = dict(
            layer=k, values=values, charts=charts, label=opts.pop("label", None)
        )
        if profile:
            result["layers"][k+1].update(visible=False, legend=False)
            stats["profile"] = dict(layer=k+1, line=opts.pop("line"))
        result["map_statistics"] = stats
    return result


def expand(params, recipe):
    """Use validated paths, keeping every existing export and review safeguard."""
    opts = {"name": recipe} if isinstance(recipe, str) else dict(recipe)
    name = opts.pop("name", None)
    if not isinstance(name, str) or not name:
        raise ValueError("recipe needs a name")
    if any(
        key in params for key in ("template_path", "panel_layers", "map_statistics")
    ):
        raise ValueError("Recipes manage panel_layers, map_statistics and layouts")
    if name == "auto":
        return dict(params, auto_recipe=opts)
    from . import preferences
    memory = opts.pop("memory", True)
    override = opts.pop("design", {})
    if type(memory) is not bool or not isinstance(override, dict):
        raise ValueError("memory must be boolean and design must be an object")
    layers = deepcopy(params["layers"])
    if name.startswith("@"):
        job = _saved(name[1:], layers)
        stats = job.get("map_statistics") or {}
        scope = job.pop("_preference_scope", None) or (
            job.get("quality_loop") or {}
        ).get("purpose")
        if "ranked" in stats:
            scope = "ranked"
        if scope not in preferences.SCOPES:
            scope = (
                "statistics"
                if stats
                else "detail"
                if job.get("panel_extents")
                else None
            )
        if override and not scope:
            raise ValueError(
                "Use an explicit recipe for design overrides on an untyped saved layout"
            )
        if "palette" in override:
            raise ValueError("Use an explicit recipe to change a saved palette")
        if scope:
            design = preferences.validate(scope, {**job.get("_design", {}), **override})
        else:
            design = {}
            job.pop("_design", None)
        sources = {k: "request" if k in override else "saved" for k in design}
    else:
        scope = name
        preferences.validate(scope, override)
        state = (
            preferences.show(scope)[scope]
            if memory
            else {"effective": {}, "pinned": {}}
        )
        design = {**state["effective"], **override}
        if "palette" in opts:
            design.pop("palette", None)
        if "palette" in design:
            opts["palette"] = design["palette"]
        sources = {k: "request" if k in override else "pinned" if k in state["pinned"]
                   else "learned" for k in design}
        job = _builtin(
            name, opts, layers, params.get("panel_labels"), params.get("panel_extents")
        )
        if name in ("zoning", "choropleth", "surface", "terrain", "statistics"):
            job["_adaptive_furniture"] = True
    if opts:
        raise ValueError(f"Unused recipe parameters: {sorted(opts)}")
    loop = {
        **DEFAULTS,
        **job.get("quality_loop", {}),
        **(params.get("quality_loop") or {}),
    }
    _apply_preferences(scope, job, loop, sources, design)
    if (job.get("map_statistics") or {}).get("ranked"):
        if any(
            params.get(k)
            for k in (
                "preset",
                "scale_adaptive",
                "subtitle",
                "panel_extents",
                "panel_labels",
            )
        ):
            raise ValueError("ranked controls page geometry, map extent and captions")
        loop["purpose"] = "statistics"
    if name in ("series", "terrain", "statistics", "detail"):
        loop.setdefault("purpose", name)
    overrides = {k: v for k, v in params.items() if k not in ("layers", "quality_loop")}
    return {**job, **overrides, "quality_loop": loop}


def prepare_layout(params):
    """Normalize recipe calls identically for server, workflow and desktop."""
    job = dict(params)
    recipe = job.pop("recipe")
    job["layers"] = [
        {"path": layer} if isinstance(layer, str) else dict(layer)
        for layer in job["layers"]
    ]
    job = expand(job, recipe)
    if "auto_recipe" not in job:
        job.setdefault("preset", "auto")
    return job


def main():
    """Save a reviewed, explicit map specification as a reusable local recipe."""
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("name")
    args = parser.parse_args()
    if not NAME.fullmatch(args.name):
        parser.error("Choose 1–64 letters, digits, underscores or hyphens")
    try:
        params = json.loads(args.request.read_text(encoding="utf-8-sig"))
        spec, sources = freeze(params)
        path = folder() / (args.name + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf8") as stream:
            json.dump(spec, stream, indent=2, ensure_ascii=False)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(recipe="@" + args.name, layers=sources), ensure_ascii=False))


if __name__ == "__main__":
    main()


def _ranked_recipe(layers, labels, extents, opts):
    if not 1 <= len(layers) <= 2 or labels or extents or any(
        set(layer) - {"path", "name"} for layer in layers
    ):
        raise ValueError("ranked needs one polygon layer and an optional outline")
    from .qgis_worker.ranked import settings
    config = settings(opts)
    opts.clear()
    for layer in layers:
        layer["style"] = dict(renderer="single", color="transparent",
                              stroke_color="#203f50", stroke_width=.28)
    return dict(layers=layers[::-1], map_statistics={"ranked": config})


def _thematic_style(name, opts):
    if name == "choropleth":
        field = opts.pop("field", None)
        count = opts.pop("count", 5)
        if (
            not isinstance(field, str)
            or not field.strip()
            or type(count) is not int
            or not 2 <= count <= 32
        ):
            raise ValueError("Specify field and 2–32 classes")
        style = dict(
            renderer="graduated",
            field=field,
            classes=count,
            mode=opts.pop("mode", "jenks"),
            palette=opts.pop("palette", RAMP),
            stroke_width=opts.pop("stroke_width", 0.12),
            stroke_color=opts.pop("stroke_color", "#617881"),
        )
        for key in ("semantics", "center", "number_format"):
            if key in opts:
                style[key] = opts.pop(key)
        if "label_field" in opts:
            style["labels"] = dict(
                field=opts.pop("label_field"),
                placement="horizontal",
                font_size=7.5,
                halo_size=0.48,
            )
    elif name in ("series", "terrain", "surface"):
        style = dict(renderer="pseudocolor", classes=10, palette=opts.pop(
            "palette", "journal_relief" if name == "terrain" else "crameri_batlow"))
        if name == "series" or "range" in opts:
            bounds = opts.pop("range", None)
            if (
                not isinstance(bounds, list)
                or len(bounds) != 2
                or not all(map(_number, bounds))
                or bounds[0] >= bounds[1]
            ):
                raise ValueError("Specify a shared increasing range [min,max]")
            style.update(min_value=bounds[0], max_value=bounds[1])
    else:
        style = dict(renderer="paletted", classes=_classes(opts.pop("classes", None)))
    return style


def _apply_preferences(scope, job, loop, sources, design):
    if scope:
        job["_preference_scope"] = scope
        placement = {k: design[k] for k in ("north_arrow", "legend") if k in design}
        if placement:
            explicit = loop.get("visual_feedback", {})
            if not isinstance(explicit, dict):
                raise ValueError("visual_feedback must be an object")
            for key in explicit:
                sources.pop(key, None)
                design.pop(key, None)
            loop["visual_feedback"] = {**placement, **explicit}
        if design:
            job["_design"] = design
            job["_preference_sources"] = sources
