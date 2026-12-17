"""Analysis vocabulary, path checks and parameter primitives."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

ANALYSIS_ALGO_ID = "gismap:analysis"
ANALYSIS_DISPLAY_NAME = "GISMap Goal-based Spatial Analysis"

MAX_INPUTS = 8
MAX_STEPS = 10
DEFAULT_MAX_STEPS = MAX_STEPS
MAX_BUFFER_METERS = 1_000_000.0

SUPPORTED_GOALS = (
    "buffer",
    "clip",
    "overlay",
    "proximity_clip",
    "proximity_overlay",
    "spatial_join",
    "zonal_statistics",
    "reproject",
)

_ROLE_HINTS = {
    "buffer": {"features": "feature_index"},
    "clip": {"features": "feature_index", "mask": "mask_index"},
    "proximity_clip": {"features": "feature_index", "mask": "mask_index"},
    "proximity_overlay": {"features": "feature_index", "mask": "overlay_index"},
    "overlay": {"features": "feature_index", "overlay": "overlay_index"},
    "spatial_join": {"target": "target_index", "join": "join_index"},
    "zonal_statistics": {"polygons": "polygon_index", "raster": "raster_index"},
    "reproject": {"input": "feature_index"},
}

_PUBLIC_KEYS = {
    "request",
    "goal",
    "inputs",
    "output_dir",
    "recipe_dir",
    "recipe_input_root",
    "execute",
    "plan_only",
    "make_map",
    "crs",
    "options",
    "max_steps",
    "zone_width",
    "easting_convention",
    "output_path",
}

_SETTING_KEYS = {
    "crs",
    "zone_width",
    "easting_convention",
    "distance_m",
    "distance_km",
    "segments",
    "dissolve",
    "operation",
    "statistics",
    "band",
    "column_prefix",
    "fix_geometries",
    "auto_fix_geometries",
    "feature_index",
    "mask_index",
    "raster_index",
    "polygon_index",
    "overlay_index",
    "target_index",
    "join_index",
    "predicate",
    "join_type",
    "fields_to_copy",
    "prefix",
    "discard_nonmatching",
    "end_cap_style",
    "join_style",
    "resampling",
    "dissolve_fields",
    "style",
    "upstream",
}

_STAT_ALIASES = {
    "count": "count",
    "计数": "count",
    "sum": "sum",
    "总和": "sum",
    "合计": "sum",
    "mean": "mean",
    "average": "mean",
    "avg": "mean",
    "均值": "mean",
    "平均值": "mean",
    "平均": "mean",
    "median": "median",
    "中位数": "median",
    "stdev": "stdev",
    "std": "stdev",
    "stddev": "stdev",
    "标准差": "stdev",
    "min": "min",
    "minimum": "min",
    "最小": "min",
    "最小值": "min",
    "max": "max",
    "maximum": "max",
    "最大": "max",
    "最大值": "max",
    "range": "range",
    "极差": "range",
    "minority": "minority",
    "majority": "majority",
}
_STAT_ORDER = (
    "count",
    "sum",
    "mean",
    "median",
    "stdev",
    "min",
    "max",
    "range",
    "minority",
    "majority",
)

_PREDICATES = {
    "intersects": "intersects",
    "intersect": "intersects",
    "contains": "contains",
    "within": "within",
    "touches": "touches",
    "overlaps": "overlaps",
    "crosses": "crosses",
}
_JOIN_TYPES = {
    "one_to_many": "one_to_many",
    "one-to-many": "one_to_many",
    "many": "one_to_many",
    "one_to_one": "one_to_one",
    "one-to-one": "one_to_one",
    "first": "one_to_one",
    "largest_overlap": "largest_overlap",
    "largest-overlap": "largest_overlap",
}
_RESAMPLING = {
    "nearest",
    "bilinear",
    "cubic",
    "cubicspline",
    "cubic_spline",
    "lanczos",
    "average",
    "mode",
    "max",
    "min",
    "median",
}
_OPERATIONS = {"intersection", "union", "difference", "dissolve"}
_END_CAPS = {"round", "flat", "square"}
_JOIN_STYLES = {"round", "miter", "bevel"}

_DISTANCE_RE = re.compile(
    r"(?<![0-9A-Za-z_.])(\d+(?:\.\d+)?)\s*"
    r"(公里|千米|km|kilomet(?:er|re)s?|meters?|metres?|米|m|公尺)(?![A-Za-z])",
    re.IGNORECASE,
)
_BARE_NUMBER_RE = re.compile(
    r"(?<![0-9A-Za-z_.])(\d+(?:\.\d+)?)(?![0-9A-Za-z_.])"
)
_UNSUPPORTED_DISTANCE_RE = re.compile(
    r"(?<![0-9A-Za-z_.])(\d+(?:\.\d+)?)\s*"
    r"(度|degrees?|deg|英里|miles?|英尺|feet|foot)(?![A-Za-z])",
    re.IGNORECASE,
)
_BAND_RE = re.compile(
    r"第\s*(\d+)\s*(?:波|波段|band)|band\s*(\d+)|第\s*(\d+)\s*波段",
    re.IGNORECASE,
)

_GOAL_LABELS = {
    "buffer": "Buffer vector features",
    "clip": "Clip a layer to a polygon mask",
    "overlay": "Vector overlay",
    "proximity_clip": "Buffer features and clip to a polygon mask",
    "proximity_overlay": "Buffer features and overlay with another layer",
    "spatial_join": "Spatial join",
    "zonal_statistics": "Zonal statistics",
    "reproject": "Reproject a dataset",
}


class AnalysisPlanError(ValueError):
    """Structured planner refusal with a stable machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_ANALYSIS_REQUEST",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------


def _is_uri(text: str) -> bool:
    lowered = text.strip().lower()
    return (
        "://" in text
        or "|" in text
        or lowered.startswith("memory:")
        or lowered.startswith("mem:")
        or lowered.startswith("ogr:")
    )


def validate_input_paths(raw_inputs: Any) -> list[str]:
    """Validate and resolve an explicit list of absolute local input paths."""

    if not isinstance(raw_inputs, (list, tuple)) or not raw_inputs:
        raise AnalysisPlanError(
            "inputs must be a non-empty list of absolute local dataset paths",
            code="MISSING_PARAMETER",
            details={"field": "inputs"},
        )
    if len(raw_inputs) > MAX_INPUTS:
        raise AnalysisPlanError(
            f"At most {MAX_INPUTS} inputs are supported; got {len(raw_inputs)}",
            code="TOO_MANY_INPUTS",
            details={"max_inputs": MAX_INPUTS, "count": len(raw_inputs)},
        )

    resolved: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_inputs):
        if not isinstance(raw, str) or not raw.strip():
            raise AnalysisPlanError(
                f"inputs[{index}] must be a non-empty path string",
                code="INVALID_INPUT_PATH",
                details={"index": index, "value": raw},
            )
        text = raw.strip()
        if "\x00" in text or _is_uri(text):
            raise AnalysisPlanError(
                f"inputs[{index}] must be a plain local filesystem path, not a URI",
                code="INVALID_INPUT_PATH",
                details={"index": index, "value": text},
            )
        path = Path(text).expanduser()
        if not path.is_absolute():
            raise AnalysisPlanError(
                f"inputs[{index}] must be an absolute path: {text}",
                code="INPUT_PATH_NOT_ABSOLUTE",
                details={"index": index, "value": text},
            )
        try:
            exists = path.exists()
        except OSError as exc:
            raise AnalysisPlanError(
                f"inputs[{index}] cannot be accessed: {exc}",
                code="INVALID_INPUT_PATH",
                details={"index": index, "value": text},
            ) from exc
        if not exists:
            raise AnalysisPlanError(
                f"inputs[{index}] does not exist: {path}",
                code="INPUT_NOT_FOUND",
                details={"index": index, "value": str(path)},
            )
        if not path.is_file() and not (path.is_dir() and path.suffix.lower() == ".gdb"):
            raise AnalysisPlanError(
                f"inputs[{index}] must be a file (or a .gdb directory): {path}",
                code="INVALID_INPUT_PATH",
                details={"index": index, "value": str(path)},
            )
        try:
            canonical = os.path.normcase(os.path.realpath(str(path)))
        except OSError as exc:
            raise AnalysisPlanError(
                f"inputs[{index}] cannot be resolved: {exc}",
                code="INVALID_INPUT_PATH",
                details={"index": index, "value": str(path)},
            ) from exc
        if canonical in seen:
            raise AnalysisPlanError(
                f"inputs[{index}] duplicates another input path: {path}",
                code="DUPLICATE_INPUTS",
                details={"index": index, "value": str(path)},
            )
        seen.add(canonical)
        resolved.append(str(path.resolve()))
    return resolved


def validate_output_dir(raw_output_dir: Any, *, input_paths: Sequence[str] = ()) -> str:
    """Validate the single fresh, existing, absolute output directory."""

    if not isinstance(raw_output_dir, str) or not raw_output_dir.strip():
        raise AnalysisPlanError(
            "output_dir must be a fresh existing absolute directory",
            code="MISSING_PARAMETER",
            details={"field": "output_dir"},
        )
    text = raw_output_dir.strip()
    if "\x00" in text or _is_uri(text):
        raise AnalysisPlanError(
            "output_dir must be a plain local filesystem path, not a URI",
            code="INVALID_OUTPUT_DIR",
            details={"output_dir": text},
        )
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise AnalysisPlanError(
            f"output_dir must be absolute: {text}",
            code="OUTPUT_DIR_NOT_ABSOLUTE",
            details={"output_dir": text},
        )
    if not path.exists():
        raise AnalysisPlanError(
            f"output_dir does not exist: {path}",
            code="OUTPUT_DIR_NOT_FOUND",
            details={"output_dir": str(path)},
        )
    if not path.is_dir():
        raise AnalysisPlanError(
            f"output_dir is not a directory: {path}",
            code="OUTPUT_DIR_NOT_DIRECTORY",
            details={"output_dir": str(path)},
        )
    try:
        first = next(iter(path.iterdir()), None)
    except OSError as exc:
        raise AnalysisPlanError(
            f"output_dir cannot be listed: {exc}",
            code="INVALID_OUTPUT_DIR",
            details={"output_dir": str(path)},
        ) from exc
    if first is not None:
        raise AnalysisPlanError(
            f"output_dir must be empty (fresh); found {first.name!r}",
            code="OUTPUT_DIR_NOT_EMPTY",
            details={"output_dir": str(path), "first_entry": first.name},
        )
    resolved = str(path.resolve())
    root = os.path.normcase(resolved) + os.sep
    for index, raw in enumerate(input_paths):
        canonical = os.path.normcase(os.path.realpath(raw))
        if canonical == os.path.normcase(resolved) or canonical.startswith(root):
            raise AnalysisPlanError(
                f"input {raw!r} must not live inside output_dir",
                code="OUTPUT_DIR_OVERLAPS_INPUT",
                details={"index": index, "input": raw, "output_dir": resolved},
            )
    return resolved


def validate_analysis_paths(
    raw_inputs: Any, raw_output_dir: Any
) -> tuple[list[str], str]:
    """Validate the public ``inputs``/``output_dir`` pair."""

    inputs = validate_input_paths(raw_inputs)
    output_dir = validate_output_dir(raw_output_dir, input_paths=inputs)
    return inputs, output_dir


def validate_public_paths(
    public: Mapping[str, Any],
) -> tuple[list[str], str, str | None, str | None]:
    """Apply the same read-only path checks before dispatch and inside the worker."""
    inputs, output = validate_analysis_paths(
        public["inputs_raw"], public["output_dir_raw"]
    )
    raw_recipe = public.get("recipe_dir")
    raw_root = public.get("recipe_input_root")
    if raw_recipe is None:
        if raw_root is not None:
            raise AnalysisPlanError(
                "recipe_input_root requires recipe_dir",
                code="MISSING_PARAMETER", details={"field": "recipe_dir"},
            )
        return inputs, output, None, None

    from gismap_mcp.reproducibility_recipe import RecipeError, validate_empty_dir

    try:
        recipe = validate_empty_dir(raw_recipe, field="recipe_dir")
    except RecipeError as exc:
        raise AnalysisPlanError(str(exc), code=exc.code, details=exc.details) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise AnalysisPlanError(
            f"Cannot resolve recipe_dir: {exc}",
            code="INVALID_OUTPUT_DIR", details={"field": "recipe_dir"},
        ) from exc
    if recipe == Path(output):
        raise AnalysisPlanError(
            "recipe_dir must be separate from output_dir",
            code="OUTPUT_DIR_OVERLAPS_RECIPE", details={"field": "recipe_dir"},
        )
    if raw_root is None:
        return inputs, output, str(recipe), None

    root = _recipe_input_root(raw_root)
    for index, source in enumerate(inputs):
        if not Path(source).is_relative_to(root):
            raise AnalysisPlanError(
                f"inputs[{index}] is outside recipe_input_root",
                code="PATH_OUTSIDE_ROOT",
                details={"field": "recipe_input_root", "index": index},
            )
    for field, directory in (("output_dir", Path(output)), ("recipe_dir", recipe)):
        if directory.is_relative_to(root):
            raise AnalysisPlanError(
                f"{field} must be outside recipe_input_root",
                code="OUTPUT_DIR_OVERLAPS_INPUT", details={"field": field},
            )
    return inputs, output, str(recipe), str(root)


def _recipe_input_root(raw: Any) -> Path:
    text = raw.strip() if isinstance(raw, str) else ""
    try:
        if text and "\x00" not in text and not _is_uri(text):
            root = Path(text).expanduser()
            if root.is_absolute() and root.is_dir():
                return root.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        pass
    raise AnalysisPlanError(
        "recipe_input_root must be an existing absolute local directory",
        code="INVALID_INPUT_PATH", details={"field": "recipe_input_root"},
    )


# ---------------------------------------------------------------------------
# Public parameter normalisation
# ---------------------------------------------------------------------------


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _as_bool(value: Any, field: str) -> bool:
    if not _is_bool(value):
        raise AnalysisPlanError(
            f"{field} must be a boolean",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value},
        )
    return value


def _as_int(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AnalysisPlanError(
            f"{field} must be an integer",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value},
        )
    if value < minimum or value > maximum:
        raise AnalysisPlanError(
            f"{field} must be between {minimum} and {maximum}; got {value}",
            code="INVALID_PARAMETER",
            details={"field": field, "value": value, "min": minimum, "max": maximum},
        )
    return value


def _same_value(left: Any, right: Any) -> bool:
    try:
        return bool(left == right)
    except Exception:  # pragma: no cover - exotic values are rare in JSON
        return False


def _merge_settings(
    base: Mapping[str, Any],
    extra: Mapping[str, Any],
    *,
    source: str,
    unknown_code: str = "UNKNOWN_OPTION",
) -> dict[str, Any]:
    merged = dict(base)
    for raw_key, value in extra.items():
        key = str(raw_key)
        if key not in _SETTING_KEYS:
            raise AnalysisPlanError(
                f"Unknown analysis option {key!r}",
                code=unknown_code,
                details={"option": key, "supported": sorted(_SETTING_KEYS)},
            )
        if key in merged and not _same_value(merged[key], value):
            raise AnalysisPlanError(
                f"Conflicting values for {key!r}",
                code="CONFLICTING_SETTINGS",
                details={
                    "option": key,
                    "first": merged[key],
                    "second": value,
                    "source": source,
                },
            )
        merged[key] = value
    return merged


def _geometry_category(geometry: str) -> str:
    if "polygon" in geometry:
        return "polygon"
    if "point" in geometry:
        return "point"
    if "line" in geometry or "curve" in geometry:
        return "line"
    return "unknown"


def _execution_flags(params):
    execute = True
    if "execute" in params:
        execute = _as_bool(params["execute"], "execute")
    if "plan_only" in params:
        plan_only = _as_bool(params["plan_only"], "plan_only")
        if "execute" in params and plan_only == execute:
            raise AnalysisPlanError(
                "execute and plan_only conflict; pass only one of them",
                code="CONFLICTING_SETTINGS",
                details={"execute": execute, "plan_only": plan_only},
            )
        execute = not plan_only

    make_map = False
    if "make_map" in params:
        make_map = _as_bool(params["make_map"], "make_map")
        if make_map and not execute:
            raise AnalysisPlanError(
                "make_map is only valid when execute is true",
                code="INVALID_PARAMETER",
                details={"field": "make_map"},
            )
    return execute, make_map


def _public_options(params: Mapping[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    raw_options = params.get("options")
    if raw_options is not None:
        if not isinstance(raw_options, Mapping):
            raise AnalysisPlanError(
                "options must be a JSON object",
                code="INVALID_PARAMETER",
                details={"field": "options"},
            )
        options = _merge_settings({}, raw_options, source="options")

    for key in ("crs", "zone_width", "easting_convention"):
        if key not in params:
            continue
        if key in options and not _same_value(options[key], params[key]):
            raise AnalysisPlanError(
                f"Conflicting values for {key!r}",
                code="CONFLICTING_SETTINGS",
                details={"option": key, "first": options[key], "second": params[key]},
            )
        options[key] = params[key]

    if "max_steps" in options:
        raise AnalysisPlanError(
            "max_steps must be a top-level parameter, not an option",
            code="INVALID_PARAMETER",
            details={"option": "max_steps"},
        )
    return options
