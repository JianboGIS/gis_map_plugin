"""Register map styles, layouts and export tools."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .backends.base import BackendError
from .qgis_worker.styling_breaks import StylingError
from .qgis_worker.styling_validation import validate_style_spec
from .tool_inputs import (
    _error_payload,
    _output_overlaps_input,
    _require_layer,
)
from .utils.presets import load_presets


def _validate_inline_style(
    style: dict[str, Any],
    *,
    library=None,
    allow_auto_palette: bool = False,
    allow_empty: bool = False,
    layer_index: int | None = None,
) -> None:
    try:
        validate_style_spec(
            style,
            library=library or load_presets(),
            allow_auto_palette=allow_auto_palette,
            allow_empty=allow_empty,
        )
    except StylingError as exc:
        details = dict(exc.details or {})
        if layer_index is not None:
            details["layer_index"] = layer_index
        raise BackendError(str(exc), code=exc.code, details=details) from exc


def _resolve_layout_inputs(layers, project_path, recipe):
    if not isinstance(layers, list) or not layers:
        raise BackendError("layers must be a non-empty list", code="INVALID_PARAMETER")
    resolved_layers: list[dict[str, Any]] = []
    input_paths: list[str] = []
    library = None
    for index, entry in enumerate(layers):
        if isinstance(entry, str):
            path = _require_layer(entry, field=f"layers[{index}]")
            resolved_layers.append({"path": path})
            input_paths.append(path)
        elif isinstance(entry, dict):
            raw_path = entry.get("path") or entry.get("input_path")
            if not raw_path:
                raise BackendError(
                    f"layers[{index}] is missing 'path'",
                    code="INVALID_PARAMETER",
                )
            path = _require_layer(str(raw_path), field=f"layers[{index}].path")
            resolved = {
                k: v for k, v in entry.items() if k not in {"path", "input_path"}
            }
            resolved["path"] = path
            style = resolved.get("style")
            if isinstance(style, str) and style.lower().endswith(".qml"):
                qml = Path(style).expanduser()
                if not qml.is_file():
                    raise BackendError(
                        f"QML style not found: {qml}",
                        code="QML_NOT_FOUND",
                        details={"path": str(qml)},
                    )
                resolved["style"] = str(qml.resolve())
            elif isinstance(style, dict):
                if style:
                    library = library or load_presets()
                    _validate_inline_style(
                        style,
                        library=library,
                        allow_auto_palette=True,
                        allow_empty=True,
                        layer_index=index,
                    )
            elif style is not None:
                raise BackendError(
                    f"layers[{index}].style must be an object or .qml path",
                    code="INVALID_PARAMETER",
                )
            resolved_layers.append(resolved)
            input_paths.append(path)
        else:
            raise BackendError(
                f"layers[{index}] must be a path or object",
                code="INVALID_PARAMETER",
            )
    target = Path(project_path).expanduser()
    if target.suffix.lower() != ".qgz":
        target = target.with_suffix(".qgz")
    conflict = _output_overlaps_input(str(target), input_paths)
    if conflict is not None:
        raise BackendError(
            "project_path must not overwrite an input dataset",
            code="OUTPUT_OVERLAPS_INPUT",
            details=conflict,
        )
    if not (
        isinstance(recipe, dict)
        and recipe.get("name") == "auto"
        and recipe.get("plan_only")
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
    return resolved_layers, target


def register_styles(server, _execute):
    @server.tool(
        name="list_cartography_presets",
        description=(
            "List publication palettes, layout presets (A4 / comparison grids / "
            "Nature / Science / IEEE column widths) and .qpt templates. "
            "Use category='recipes' for the short workflow catalog, 'journal' for "
            "journal layouts. "
            "User overrides are merged from GISMAP_PRESETS_DIR or "
            "~/.gismap/presets; same-name user entries win."
        ),
    )
    def list_cartography_presets(category: str | None = None) -> dict[str, Any]:
        if category == "preferences":
            from .preferences import show
            return {"ok": True, "preferences": show()}
        if category == "recipes":
            from .recipes import catalog
            return {"ok": True, **catalog()}
        params: dict[str, Any] = {}
        if category:
            params["category"] = str(category)
        return _execute("list_cartography_presets", params)

    @server.tool(
        name="style_layer",
        description=(
            "Style a vector layer (single, categorized, graduated with "
            "jenks/equal_interval/quantile/pretty/custom breaks, heatmap; "
            "supports transparent fills and stroke_width) or a raster layer "
            "(singleband_pseudocolor, paletted, multiband_rgb). Supports significance "
            "patterns, bivariate and CIELAB. Optional "
            "Chinese labels with a runtime CJK font fallback, white halo and "
            "collision avoidance. Writes a reusable .qml style; the input "
            "dataset is never modified."
        ),
    )
    def style_layer(
        input_path: str,
        style: dict[str, Any],
        style_path: str | None = None,
        output_dir: str | None = None,
        layer_name: str | None = None,
    ) -> dict[str, Any]:
        try:
            source = _require_layer(input_path, field="input_path")
            if not isinstance(style, dict) or not style:
                raise BackendError(
                    "style must be a non-empty object", code="INVALID_PARAMETER"
                )
            _validate_inline_style(style, allow_auto_palette=False)
            if style_path:
                target = Path(style_path).expanduser()
                if target.suffix.lower() != ".qml":
                    raise BackendError(
                        "style_path must end with .qml",
                        code="UNSUPPORTED_OUTPUT_FORMAT",
                        details={"path": str(target)},
                    )
                conflict = _output_overlaps_input(str(target), [source])
                if conflict is not None:
                    raise BackendError(
                        "style_path must not overwrite an input dataset",
                        code="OUTPUT_OVERLAPS_INPUT",
                        details=conflict,
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                style_path = str(target.resolve())
            if output_dir:
                Path(output_dir).expanduser().mkdir(parents=True, exist_ok=True)
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {"input_path": source, "style": style}
        if style_path:
            params["style_path"] = style_path
        if output_dir:
            params["output_dir"] = str(Path(output_dir).expanduser().resolve())
        if layer_name:
            params["layer_name"] = str(layer_name)
        return _execute("style_layer", params)


LAYOUT_DESCRIPTION = (
    "Build editable QGZ + QPT with optional PNG/PDF. Layers are top first. "
    "Choose preset, template_path or recipe='auto' (plan_only in recipe for "
    "inspection). "
    "preset='auto' plans adaptive page geometry, legend placement and title wrapping "
    "from the real data aspect; explicit design/reference_layout/template locks win. "
    "Multi-panel presets render 2/3/4/6 panels; quality_loop.paper turns any longer "
    "series into ordered, deterministic pages with continuous letters, shared scales "
    "per comparable group and a batch manifest.json/consistency.json. "
    "Use list_cartography_presets(category='recipes' or 'preferences') for details. "
    "quality_loop supports fast/standard/curated/publication, vision='host' or "
    "'sampling'. "
    "Every render returns layout_review (page-space collisions, overflow, missing "
    "labels) "
    "and review_required; check them together with compliance_notice. "
    "Deliver project_path/archive with exports."
)


def register_layout(server, _execute):
    @server.tool(
        name="create_map_layout",
        description=LAYOUT_DESCRIPTION,
    )
    def create_map_layout(
        layers: list[Any],
        project_path: str,
        preset: str | None = None,
        template_path: str | None = None,
        layout_name: str | None = None,
        title: str | None = None,
        subtitle: str | None = None,
        footer: str | None = None,
        legend_title: str | None = None,
        panel_labels: list[str] | str | None = None,
        panel_layers: list[Any] | None = None,
        panel_extents: list[list[float] | None] | None = None,
        map_statistics: dict[str, Any] | None = None,
        scale_adaptive: bool = False,
        quality_loop: dict[str, Any] | None = None,
        recipe: str | dict[str, Any] | None = None,
        lang: str | None = None,
        locator: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            resolved_layers, target = _resolve_layout_inputs(
                layers, project_path, recipe
            )
            params: dict[str, Any] = {
                "layers": resolved_layers,
                "project_path": str(target.resolve()),
                "preset": preset
                or (
                    "auto"
                    if quality_loop is not None or recipe is not None
                    else "standard_a4_landscape"
                ),
            }
            if lang is not None:
                if lang not in ("en", "zh"):
                    raise BackendError(
                        "lang must be zh or en", code="INVALID_PARAMETER"
                    )
                params["lang"] = lang
            if locator is not None:
                params["locator"] = locator
            if quality_loop is not None:
                params["quality_loop"] = quality_loop
            if template_path:
                params["template_path"] = str(Path(template_path).expanduser())
            if layout_name:
                params["layout_name"] = str(layout_name)
            if title:
                params["title"] = str(title)
            if subtitle:
                params["subtitle"] = str(subtitle)
            if footer:
                params["footer"] = str(footer)
            if legend_title:
                params["legend_title"] = str(legend_title)
            if panel_labels is not None:
                if isinstance(panel_labels, str):
                    normalised = [
                        item.strip()
                        for item in panel_labels.replace(";", ",").split(",")
                        if item.strip()
                    ]
                elif isinstance(panel_labels, (list, tuple)):
                    normalised = [str(item) for item in panel_labels]
                else:
                    raise BackendError(
                        "panel_labels must be a list or comma-separated string",
                        code="INVALID_PARAMETER",
                    )
                params["panel_labels"] = normalised
            if scale_adaptive:
                params["scale_adaptive"] = True
            if map_statistics is not None:
                params["map_statistics"] = map_statistics
            if panel_extents is not None:
                params["panel_extents"] = panel_extents
            if panel_layers is not None:
                if not isinstance(panel_layers, (list, tuple)):
                    raise BackendError(
                        "panel_layers must be a list of per-panel layer lists",
                        code="INVALID_PARAMETER",
                    )
                params["panel_layers"] = [list(entry) for entry in panel_layers]
            if recipe is not None:
                from .recipes import prepare_layout
                if not preset:
                    params.pop("preset")
                try:
                    params = prepare_layout(dict(params, recipe=recipe))
                except (ValueError, TypeError) as exc:
                    raise BackendError(str(exc), code="INVALID_PARAMETER") from exc
        except BackendError as exc:
            return _error_payload(exc)
        return _execute("create_map_layout", params)

    return create_map_layout


def register_export(server, _execute):
    @server.tool(
        name="export_map",
        description=(
            "Export a named layout from a .qgz project to png/tiff/pdf/svg at a "
            "requested DPI (300/600). PDF text stays selectable with embedded fonts "
            "by default. Runs automated checks (non-empty file, "
            "pixel size matches mm x DPI, image is not blank, items stay within "
            "the page) and returns structured diagnostics plus file paths. "
            "exports[].review.layout_review reports page-space collisions, overflow "
            "and "
            "missing labels; review_required is true when any remain. "
            "Check review_required and exports[].review.warnings for visual issues "
            "even when ok is true. "
            "Link the editable project_path alongside its exports by default."
        ),
    )
    def export_map(
        project_path: str,
        layout_name: str | None = None,
        formats: list[str] | str | None = None,
        dpi: int = 300,
        output_dir: str | None = None,
        filename: str | None = None,
        pdf_vector_text: bool = True,
        include_items: bool = False,
    ) -> dict[str, Any]:
        try:
            project = Path(project_path).expanduser()
            if project.suffix.lower() != ".qgz":
                project = project.with_suffix(".qgz")
            if not project.is_file():
                raise BackendError(
                    f"Project not found: {project}",
                    code="PROJECT_NOT_FOUND",
                    details={"path": str(project)},
                )
            if int(dpi) < 30 or int(dpi) > 2400:
                raise BackendError(
                    "dpi must be between 30 and 2400",
                    code="INVALID_PARAMETER",
                    details={"dpi": int(dpi)},
                )
            normalised: list[str] = []
            raw_formats = formats if formats is not None else ["png", "pdf"]
            if isinstance(raw_formats, str):
                raw_values = [
                    item
                    for item in raw_formats.replace(";", ",").split(",")
                    if item.strip()
                ]
            else:
                raw_values = [str(item) for item in raw_formats]
            for item in raw_values:
                value = item.strip().lower().lstrip(".")
                if value == "tif":
                    value = "tiff"
                if value not in {"png", "tiff", "pdf", "svg"}:
                    raise BackendError(
                        f"Unsupported export format: {item}",
                        code="UNSUPPORTED_OUTPUT_FORMAT",
                        details={"supported": ["png", "tiff", "pdf", "svg"]},
                    )
                if value not in normalised:
                    normalised.append(value)
            if not normalised:
                raise BackendError(
                    "formats must not be empty", code="INVALID_PARAMETER"
                )
            if output_dir:
                out = Path(output_dir).expanduser()
                out.mkdir(parents=True, exist_ok=True)
                output_dir = str(out.resolve())
        except BackendError as exc:
            return _error_payload(exc)
        params: dict[str, Any] = {
            "project_path": str(project.resolve()),
            "formats": normalised,
            "dpi": int(dpi),
            "pdf_vector_text": bool(pdf_vector_text),
        }
        if layout_name:
            params["layout_name"] = str(layout_name)
        if output_dir:
            params["output_dir"] = output_dir
        if filename:
            params["filename"] = str(filename)
        result = _execute("export_map", params)
        if not include_items and "layout_items" in result:
            result = dict(result)
            result["layout_item_count"] = len(result.pop("layout_items"))
        return result
