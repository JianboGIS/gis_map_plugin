"""Pure-Python reproducibility recipe, environment manifest, checksums and preflight.

This module runs in both the standard MCP virtualenv and the PyQGIS worker
without importing PyQGIS.  It builds frozen recipes from resolved
``gismap:analysis`` plans and allowlisted ``gismap:workflow`` DAGs, writes
verifiable bundles (``recipe.json``, ``environment.json``,
``checksums.sha256``, and the fixed ``reproduce.py`` launcher), and performs
strict zero-write preflight validation before any replay execution.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gismap_mcp import __version__ as GISMAP_VERSION

RECIPE_SCHEMA_VERSION = "0.9.0"
RECIPE_VERSION = "1.0.0"
RECIPE_KIND = "gismap_analysis_recipe"
ENV_KIND = "gismap_environment_manifest"

RECIPE_FILENAME = "recipe.json"
ENV_FILENAME = "environment.json"
CHECKSUMS_FILENAME = "checksums.sha256"
LAUNCHER_FILENAME = "reproduce.py"

ANALYSIS_ALLOWED_ACTIONS = frozenset(
    {
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
        "overlay_layers",
        "zonal_statistics",
        "spatial_join",
    }
)

REPLAY_ALLOWED_ACTIONS = ANALYSIS_ALLOWED_ACTIONS | frozenset(
    {
        "kernel_density",
        "raster_calculator",
    }
)

ACTION_ALLOWED_PARAMS: dict[str, frozenset[str]] = {
    "reproject_layer": frozenset({
        "input_path", "target_crs", "output_path",
        "zone_width", "easting_convention", "resampling",
    }),
    "fix_geometries": frozenset({"input_path", "output_path"}),
    "buffer_layer": frozenset({
        "input_path", "distance_m", "output_path", "segments", "dissolve",
        "auto_reproject", "end_cap_style", "join_style", "zone_width",
        "easting_convention",
    }),
    "clip_layer": frozenset({
        "input_path", "mask_path", "overlay_path",
        "output_path", "auto_fix_geometries",
    }),
    "overlay_layers": frozenset({
        "input_path", "operation", "overlay_path", "overlay_input",
        "output_path", "auto_fix_geometries", "dissolve_fields",
    }),
    "spatial_join": frozenset({
        "input_path", "join_path", "output_path", "predicate",
        "join_type", "fields_to_copy", "prefix", "discard_nonmatching",
    }),
    "kernel_density": frozenset({
        "input_path", "radius", "radius_m", "pixel_size", "output_path",
        "weight_field", "auto_reproject", "kernel", "output_value",
        "extent", "fill_nodata", "zone_width", "easting_convention",
    }),
    "zonal_statistics": frozenset({
        "polygon_path", "input_path", "raster_path",
        "output_path", "band", "statistics", "column_prefix",
    }),
    "raster_calculator": frozenset({
        "layers", "expression", "output_path", "extent", "cell_size", "crs",
    }),
}

ACTION_INPUT_PATH_KEYS: dict[str, frozenset[str]] = {
    "reproject_layer": frozenset({"input_path"}),
    "fix_geometries": frozenset({"input_path"}),
    "buffer_layer": frozenset({"input_path"}),
    "clip_layer": frozenset({"input_path", "mask_path", "overlay_path"}),
    "overlay_layers": frozenset({"input_path", "overlay_path", "overlay_input"}),
    "spatial_join": frozenset({"input_path", "join_path"}),
    "kernel_density": frozenset({"input_path"}),
    "zonal_statistics": frozenset({"polygon_path", "input_path", "raster_path"}),
    "raster_calculator": frozenset({"layers"}),
}

_SIDECAR_MAP: dict[str, tuple[str, ...]] = {
    ".shp": (".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx"),
    ".tif": (".tfw", ".wld", ".prj", ".aux.xml", ".msk"),
    ".tiff": (".tfw", ".wld", ".prj", ".aux.xml", ".msk"),
    ".asc": (".prj", ".aux.xml"),
    ".img": (".ige", ".aux.xml", ".msk"),
}

_STEP_REF_RE = re.compile(
    r"^\$(?:\{([A-Za-z0-9_.-]+(?:\[\d+\])?)\}|([A-Za-z0-9_.-]+(?:\[\d+\])?))$"
)
_STEP_INLINE_RE = re.compile(
    r"\$\{([A-Za-z0-9_.-]+(?:\[\d+\])?)\}|\$([A-Za-z0-9_.-]+\.[A-Za-z0-9_.\[\]-]+)"
)
_STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_URI_MARKERS = ("://", "|", "memory:", "mem:", "ogr:", "pg:")
_KEY_PACKAGES = (
    "mcp",
    "numpy",
    "pillow",
    "pypdf",
    "scipy",
    "geopandas",
    "shapely",
    "pyogrio",
    "rasterio",
)


class RecipeError(ValueError):
    """Structured error raised on recipe generation, validation or preflight."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "RECIPE_ERROR",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# Low-level JSON, hashing and path-containment helpers
# ---------------------------------------------------------------------------


def json_safe(value: Any) -> Any:
    """Convert Python/Path objects into strict JSON-compatible values."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return str(value)


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize *value* deterministically for cryptographic hashing."""

    text = json.dumps(
        json_safe(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return text.encode("utf-8")


def sha256_file(path: Path) -> tuple[str, int]:
    """Return ``(sha256_hex, size_bytes)`` for regular file *path*."""

    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _canonical_path(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def is_within_dir(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """Return True when realpath(*path*) equals or sits inside realpath(*root*)."""

    cand = _canonical_path(path)
    base = _canonical_path(root)
    return cand == base or cand.startswith(base + os.sep)


def has_uri_marker(text: str) -> bool:
    lowered = text.strip().lower()
    return "\x00" in text or any(marker in lowered for marker in _URI_MARKERS)


def validate_safe_rel_path(raw: Any, *, field: str) -> str:
    """Validate a clean POSIX-style relative path with no traversal or drive."""

    if not isinstance(raw, str) or not raw.strip():
        raise RecipeError(
            f"{field} must be a non-empty relative path",
            code="UNSAFE_RECIPE_PATH",
            details={"field": field, "value": raw},
        )
    text = raw.strip().replace("\\", "/")
    if has_uri_marker(text) or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise RecipeError(
            f"{field} must be a relative path inside its root, got {raw!r}",
            code="UNSAFE_RECIPE_PATH",
            details={"field": field, "value": raw},
        )
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise RecipeError(
            f"{field} contains forbidden path traversal: {raw!r}",
            code="PATH_OUTSIDE_ROOT",
            details={"field": field, "value": raw},
        )
    return "/".join(parts)


def validate_empty_dir(raw_dir: Any, *, field: str = "output_dir") -> Path:
    """Require *raw_dir* to be an existing, absolute, empty local directory."""

    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise RecipeError(
            f"{field} must be an existing absolute empty directory",
            code="INVALID_OUTPUT_DIR",
            details={"field": field},
        )
    text = raw_dir.strip()
    if has_uri_marker(text):
        raise RecipeError(
            f"{field} must be a local filesystem directory, not a URI",
            code="INVALID_OUTPUT_DIR",
            details={"field": field, field: text},
        )
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise RecipeError(
            f"{field} must be absolute: {text}",
            code="OUTPUT_DIR_NOT_ABSOLUTE",
            details={"field": field, field: text},
        )
    if not path.exists():
        raise RecipeError(
            f"{field} does not exist: {path}",
            code="OUTPUT_DIR_NOT_FOUND",
            details={"field": field, field: str(path)},
        )
    if not path.is_dir():
        raise RecipeError(
            f"{field} is not a directory: {path}",
            code="OUTPUT_DIR_NOT_DIRECTORY",
            details={"field": field, field: str(path)},
        )
    if next(iter(path.iterdir()), None) is not None:
        raise RecipeError(
            f"{field} must be empty; found existing files in {path}",
            code="OUTPUT_DIR_NOT_EMPTY",
            details={"field": field, field: str(path)},
        )
    return path.resolve()


def _sidecar_paths(primary: Path) -> list[Path]:
    found: list[Path] = []
    suffix = primary.suffix.lower()
    for ext in _SIDECAR_MAP.get(suffix, ()):
        candidate = primary.with_suffix(ext)
        if candidate.is_file():
            found.append(candidate)
    if suffix in {".tif", ".tiff", ".asc", ".img"}:
        for extra in (".aux.xml", ".msk"):
            candidate = Path(str(primary) + extra)
            if candidate.is_file() and candidate not in found:
                found.append(candidate)
    return found


def _common_input_root(paths: Sequence[Path]) -> Path | None:
    if not paths:
        return None
    if len(paths) == 1:
        return paths[0].parent
    try:
        common = Path(os.path.commonpath([str(p) for p in paths]))
    except ValueError:
        return None
    return common if common.is_dir() else common.parent


def _relative_under(path: Path, root: Path | None) -> str:
    if root is not None and is_within_dir(path, root):
        return path.resolve().relative_to(root.resolve()).as_posix()
    return path.name


def collect_input_record(
    path: Path,
    *,
    index: int,
    input_root: Path | None,
    layer_type: str | None = None,
) -> dict[str, Any]:
    """Hash one input dataset and its sidecars into a recipe input slot."""

    resolved = path.resolve()
    if not resolved.is_file():
        raise RecipeError(
            f"Input file does not exist for recipe slot {index}: {resolved}",
            code="INPUT_NOT_FOUND",
            details={"index": index, "path": str(resolved)},
        )
    digest, size = sha256_file(resolved)
    sidecars: list[dict[str, Any]] = []
    for sidecar in _sidecar_paths(resolved):
        sc_hash, sc_size = sha256_file(sidecar)
        sidecars.append(
            {
                "filename": sidecar.name,
                "rel_path": _relative_under(sidecar, input_root),
                "sha256": sc_hash,
                "size_bytes": sc_size,
            }
        )
    return {
        "slot": f"input_{index}",
        "index": index,
        "original_path": str(resolved),
        "original_rel_path": _relative_under(resolved, input_root),
        "filename": resolved.name,
        "layer_type": layer_type,
        "sha256": digest,
        "size_bytes": size,
        "sidecars": sidecars,
    }


# ---------------------------------------------------------------------------
# Strict recipe parameter freezing & validation
# ---------------------------------------------------------------------------


def _freeze_value(
    value: Any,
    *,
    key: str,
    action: str,
    step_id: str,
    input_map: Mapping[str, int],
    step_output_map: Mapping[str, str],
    output_dir: Path | None,
    known_steps: set[str],
    is_path_field: bool,
) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): _freeze_value(
                v,
                key=key,
                action=action,
                step_id=step_id,
                input_map=input_map,
                step_output_map=step_output_map,
                output_dir=output_dir,
                known_steps=known_steps,
                is_path_field=is_path_field,
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _freeze_value(
                item,
                key=key,
                action=action,
                step_id=step_id,
                input_map=input_map,
                step_output_map=step_output_map,
                output_dir=output_dir,
                known_steps=known_steps,
                is_path_field=is_path_field,
            )
            for item in value
        ]
    if not isinstance(value, str):
        return json_safe(value)
    return _freeze_string_value(
        value,
        key=key,
        action=action,
        step_id=step_id,
        input_map=input_map,
        step_output_map=step_output_map,
        output_dir=output_dir,
        known_steps=known_steps,
        is_path_field=is_path_field,
    )


def _freeze_string_value(
    text: str,
    *,
    key: str,
    action: str,
    step_id: str,
    input_map: Mapping[str, int],
    step_output_map: Mapping[str, str],
    output_dir: Path | None,
    known_steps: set[str],
    is_path_field: bool,
) -> Any:
    stripped = text.strip()
    if key == "output_path":
        if has_uri_marker(stripped):
            raise RecipeError(
                f"Step '{step_id}' has unsupported output URI: {text!r}",
                code="UNSAFE_RECIPE_PATH",
                details={"step_id": step_id, "output_path": text},
            )
        out_path = Path(stripped).expanduser().resolve()
        if output_dir is None or not is_within_dir(out_path, output_dir):
            raise RecipeError(
                f"Step '{step_id}' output_path {out_path} is outside output_dir",
                code="PATH_OUTSIDE_ROOT",
                details={"step_id": step_id, "output_path": str(out_path)},
            )
        rel = out_path.relative_to(output_dir.resolve()).as_posix()
        return {"$output_rel": validate_safe_rel_path(rel, field="output_rel")}

    if not is_path_field:
        if has_uri_marker(stripped):
            raise RecipeError(
                f"Step '{step_id}' parameter {key!r} contains disallowed URI",
                code="UNSAFE_RECIPE_PARAM",
                details={"step_id": step_id, "parameter": key},
            )
        return text

    full_ref = _STEP_REF_RE.match(stripped)
    if full_ref:
        ref_expr = full_ref.group(1) or full_ref.group(2)
        target_step = ref_expr.split(".", 1)[0]
        if target_step not in known_steps:
            raise RecipeError(
                f"Step '{step_id}' references unknown step {target_step!r}",
                code="UNKNOWN_STEP_REF",
                details={"step_id": step_id, "referenced": target_step},
            )
        return stripped

    if has_uri_marker(stripped):
        raise RecipeError(
            f"Step '{step_id}' path parameter {key!r} uses disallowed URI",
            code="UNSAFE_RECIPE_PATH",
            details={"step_id": step_id, "parameter": key, "value": text},
        )

    canon = _canonical_path(stripped)
    if canon in step_output_map:
        return {"$step_output": step_output_map[canon]}
    if canon in input_map:
        return {"$input_slot": input_map[canon]}

    raise RecipeError(
        f"Step '{step_id}' ({action}) path parameter {key!r} could not be bound "
        f"to a declared input or upstream step: {text}",
        code="UNMAPPED_PATH_IN_RECIPE",
        details={"step_id": step_id, "parameter": key, "path": text},
    )


def step_refs_from_frozen_params(params: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            if set(node) == {"$step_output"} and isinstance(node["$step_output"], str):
                refs.append(node["$step_output"])
                return
            for child in node.values():
                visit(child)
        elif isinstance(node, (list, tuple)):
            for child in node:
                visit(child)
        elif isinstance(node, str):
            for match in _STEP_INLINE_RE.finditer(node):
                expr = match.group(1) or match.group(2)
                refs.append(expr.split(".", 1)[0])

    visit(params)
    return list(dict.fromkeys(refs))


def compute_frozen_digest(recipe: Mapping[str, Any]) -> str:
    """Hash only the frozen execution spec (excluding descriptive request text)."""

    payload = {
        "schema_version": recipe.get("schema_version"),
        "recipe_version": recipe.get("recipe_version"),
        "kind": recipe.get("kind"),
        "source_kind": recipe.get("source_kind"),
        "crs": recipe.get("crs"),
        "inputs": [
            {
                "slot": item.get("slot"),
                "index": item.get("index"),
                "original_rel_path": item.get("original_rel_path"),
                "sha256": item.get("sha256"),
                "size_bytes": item.get("size_bytes"),
                "sidecars": item.get("sidecars") or [],
            }
            for item in (recipe.get("inputs") or [])
        ],
        "steps": recipe.get("steps") or [],
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _expected_outputs_from_results(
    results: Sequence[Mapping[str, Any]],
    output_dir: Path | None,
) -> list[dict[str, Any]]:
    expected: list[dict[str, Any]] = []
    for item in results:
        raw_path = item.get("path") or item.get("output_path")
        rel_path = None
        digest = None
        size = None
        if isinstance(raw_path, str) and raw_path and not raw_path.startswith("mem://"):
            resolved = Path(raw_path).resolve()
            if output_dir is not None and is_within_dir(resolved, output_dir):
                rel_path = resolved.relative_to(output_dir.resolve()).as_posix()
            else:
                rel_path = resolved.name
            if resolved.is_file():
                digest, size = sha256_file(resolved)
        expected.append(
            json_safe(
                {
                    "id": item.get("id"),
                    "action": item.get("action"),
                    "rel_path": rel_path,
                    "sha256": digest,
                    "size_bytes": size,
                    "metrics": item.get("metrics"),
                }
            )
        )
    return expected


def _collect_input_slots(
    input_paths: Sequence[Path],
    *,
    root_path: Path | None,
    summaries: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    input_records: list[dict[str, Any]] = []
    input_map: dict[str, int] = {}
    for idx, p in enumerate(input_paths):
        if root_path is not None and not is_within_dir(p, root_path):
            raise RecipeError(
                f"Input {p} is outside declared input_root {root_path}",
                code="PATH_OUTSIDE_ROOT",
                details={"input": str(p), "input_root": str(root_path)},
            )
        ltype = summaries[idx].get("layer_type") if idx < len(summaries) else None
        input_records.append(
            collect_input_record(p, index=idx, input_root=root_path, layer_type=ltype)
        )
        input_map[_canonical_path(p)] = idx
    return input_records, input_map


def build_recipe_from_analysis_plan(
    plan: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]] = (),
    *,
    output_dir: str | Path | None = None,
    input_root: str | Path | None = None,
    original_request: str | None = None,
    make_map: bool = False,
) -> dict[str, Any]:
    """Freeze a resolved ``gismap:analysis`` plan into a replayable recipe."""

    raw_inputs = list(plan.get("inputs") or [])
    out_raw = output_dir if output_dir is not None else plan.get("output_dir")
    if (
        not raw_inputs
        or not isinstance(out_raw, (str, Path))
        or not str(out_raw).strip()
    ):
        raise RecipeError(
            "Analysis plan requires inputs and output_dir",
            code="INVALID_RECIPE_SOURCE",
        )
    resolved_out_dir = Path(out_raw).resolve()
    input_paths = [Path(p).resolve() for p in raw_inputs]
    root_path = (
        Path(input_root).resolve()
        if input_root is not None
        else _common_input_root(input_paths)
    )
    input_records, input_map = _collect_input_slots(
        input_paths,
        root_path=root_path,
        summaries=list(plan.get("input_summary") or []),
    )

    raw_steps = list(plan.get("steps") or [])
    if not raw_steps:
        raise RecipeError("Analysis plan has no steps", code="INVALID_RECIPE_SOURCE")
    known_steps = {str(s.get("id") or "") for s in raw_steps}
    step_output_map: dict[str, str] = {}
    frozen_steps: list[dict[str, Any]] = []
    for raw_step in raw_steps:
        sid = str(raw_step.get("id") or "").strip()
        frozen_step = _freeze_one_step(
            raw_step,
            allowed_actions=ANALYSIS_ALLOWED_ACTIONS,
            input_map=input_map,
            step_output_map=step_output_map,
            output_dir=resolved_out_dir,
            known_steps=known_steps,
            default_persist=True,
        )
        raw_out = (raw_step.get("params") or {}).get("output_path")
        if isinstance(raw_out, str) and raw_out:
            step_output_map[_canonical_path(raw_out)] = sid
        frozen_steps.append(frozen_step)

    recipe: dict[str, Any] = {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "recipe_version": RECIPE_VERSION,
        "kind": RECIPE_KIND,
        "source_kind": "gismap:analysis",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "gismap_version": GISMAP_VERSION,
        "crs": plan.get("crs"),
        "input_root_hint": str(root_path) if root_path else None,
        "source": {
            "goal": plan.get("goal"),
            "goal_kind": plan.get("goal_kind"),
            "original_request": original_request,
            "original_output_dir": str(resolved_out_dir),
            "make_map": bool(make_map),
        },
        "analysis_metadata": json_safe(
            {
                "goal": plan.get("goal"),
                "goal_kind": plan.get("goal_kind"),
                "crs": plan.get("crs"),
                "crs_source": plan.get("crs_source"),
                "crs_reason": plan.get("crs_reason"),
                "crs_recommendation": plan.get("crs_recommendation"),
                "settings": plan.get("settings") or {},
                "setting_sources": _extract_setting_sources(plan),
                "units": plan.get("units") or {},
                "assumptions": plan.get("assumptions") or [],
                "warnings": plan.get("warnings") or [],
                "role_indices": _role_indices(plan, input_map),
            }
        ),
        "inputs": input_records,
        "steps": frozen_steps,
        "expected_outputs": _expected_outputs_from_results(results, resolved_out_dir),
    }
    recipe["frozen_digest_sha256"] = compute_frozen_digest(recipe)
    from gismap_mcp.reproducibility_bundle import validate_recipe_document

    validate_recipe_document(recipe)
    return recipe


def _role_indices(
    plan: Mapping[str, Any], input_map: Mapping[str, int]
) -> dict[str, int]:
    roles: dict[str, int] = {}
    for role, raw in (plan.get("role_inputs") or {}).items():
        if isinstance(raw, str) and raw:
            idx = input_map.get(_canonical_path(raw))
            if idx is not None:
                roles[str(role)] = idx
    return roles


def _extract_setting_sources(plan: Mapping[str, Any]) -> dict[str, str]:
    sources: dict[str, str] = {}
    raw_settings = plan.get("settings") or {}
    if isinstance(raw_settings, Mapping) and isinstance(
        raw_settings.get("_setting_sources"), Mapping
    ):
        for k, v in raw_settings["_setting_sources"].items():
            sources[str(k)] = str(v)
    records = (plan.get("decision_records") or {}).get("records") or []
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        src = rec.get("planned_source") or rec.get("source")
        if not isinstance(src, str) or not src:
            continue
        did = str(rec.get("decision_id") or "")
        param = str(rec.get("parameter") or "")
        if did == "dec_target_crs":
            sources.setdefault("crs", src)
        elif did == "dec_buffer_distance":
            sources.setdefault("distance_m", src)
        elif did.startswith("dec_resampling_") or param == "resampling":
            sources.setdefault("resampling", src)
        elif did.startswith("dec_repair_") or param == "fix_geometries":
            sources.setdefault("fix_geometries", src)
    return sources


def _freeze_one_step(
    raw_step: Mapping[str, Any],
    *,
    allowed_actions: frozenset[str],
    input_map: Mapping[str, int],
    step_output_map: Mapping[str, str],
    output_dir: Path | None,
    known_steps: set[str],
    default_persist: bool,
) -> dict[str, Any]:
    sid = str(raw_step.get("id") or "").strip()
    if not _STEP_ID_RE.fullmatch(sid):
        raise RecipeError(
            f"Invalid step id {sid!r} for recipe",
            code="INVALID_RECIPE_STEP",
            details={"step_id": sid},
        )
    action = str(raw_step.get("action") or "").strip()
    if action not in allowed_actions:
        raise RecipeError(
            f"Step '{sid}' action {action!r} is outside the replay allowlist",
            code="NON_REPLAYABLE_STEP",
            details={
                "step_id": sid,
                "action": action,
                "allowed_actions": sorted(allowed_actions),
            },
        )
    raw_params = raw_step.get("params") or {}
    if not isinstance(raw_params, Mapping):
        raise RecipeError(
            f"Step '{sid}' params must be an object",
            code="INVALID_RECIPE_STEP",
            details={"step_id": sid},
        )
    allowed_keys = ACTION_ALLOWED_PARAMS[action]
    unknown_keys = sorted(str(k) for k in raw_params if str(k) not in allowed_keys)
    if unknown_keys:
        raise RecipeError(
            f"Step '{sid}' ({action}) has unsupported parameter(s): {unknown_keys}",
            code="UNSAFE_RECIPE_PARAM",
            details={"step_id": sid, "action": action, "unknown": unknown_keys},
        )
    persist = bool(raw_step.get("persist", default_persist))
    if persist and not raw_params.get("output_path"):
        raise RecipeError(
            f"Persisted step '{sid}' ({action}) requires an explicit output_path "
            "inside output_dir to be replayable",
            code="RECIPE_OUTPUT_PATH_REQUIRED",
            details={"step_id": sid, "action": action},
        )
    path_keys = ACTION_INPUT_PATH_KEYS[action]
    frozen_params: dict[str, Any] = {}
    for raw_key, raw_val in raw_params.items():
        key = str(raw_key)
        frozen_params[key] = _freeze_value(
            raw_val,
            key=key,
            action=action,
            step_id=sid,
            input_map=input_map,
            step_output_map=step_output_map,
            output_dir=output_dir,
            known_steps=known_steps,
            is_path_field=key in path_keys,
        )
    explicit_deps = [str(d) for d in (raw_step.get("depends_on") or []) if str(d)]
    ref_deps = step_refs_from_frozen_params(frozen_params)
    depends_on = list(dict.fromkeys([*explicit_deps, *ref_deps]))
    return {
        "id": sid,
        "action": action,
        "depends_on": depends_on,
        "persist": persist,
        "params": frozen_params,
    }


def _collect_workflow_input_paths(steps: Sequence[Mapping[str, Any]]) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            for v in node.values():
                visit(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                visit(v)
        elif isinstance(node, str):
            text = node.strip()
            if not text or text.startswith("$") or has_uri_marker(text):
                return
            p = Path(text).expanduser()
            if not p.is_absolute():
                raise RecipeError(
                    f"Workflow input path must be absolute: {text}",
                    code="INPUT_PATH_NOT_ABSOLUTE",
                    details={"path": text},
                )
            resolved = p.resolve()
            if not resolved.is_file():
                raise RecipeError(
                    f"Workflow input file does not exist: {resolved}",
                    code="INPUT_NOT_FOUND",
                    details={"path": str(resolved)},
                )
            canon = _canonical_path(resolved)
            if canon not in seen:
                seen.add(canon)
                found.append(resolved)

    for step in steps:
        action = str(step.get("action") or "").strip()
        if action not in REPLAY_ALLOWED_ACTIONS:
            continue
        params = step.get("params") or {}
        for key in ACTION_INPUT_PATH_KEYS.get(action, ()):
            if key in params:
                visit(params[key])
    return found


def _collect_workflow_output_root(
    steps: Sequence[Mapping[str, Any]], output_dir: str | Path | None
) -> Path | None:
    persisted: list[Path] = []
    for s in steps:
        sid = str(s.get("id") or "").strip()
        action = str(s.get("action") or "").strip()
        if action not in REPLAY_ALLOWED_ACTIONS:
            raise RecipeError(
                f"Workflow step '{sid}' ({action}) is non-replayable; refusing to "
                "build a partial recipe claiming completeness",
                code="NON_REPLAYABLE_STEP",
                details={
                    "step_id": sid,
                    "action": action,
                    "allowed_actions": sorted(REPLAY_ALLOWED_ACTIONS),
                },
            )
        raw_out = (s.get("params") or {}).get("output_path")
        if isinstance(raw_out, str) and raw_out.strip() and not raw_out.startswith("$"):
            if has_uri_marker(raw_out):
                raise RecipeError(
                    f"Workflow step '{sid}' has unsafe output URI",
                    code="UNSAFE_RECIPE_PATH",
                )
            p = Path(raw_out).expanduser()
            if not p.is_absolute():
                raise RecipeError(
                    f"Workflow output_path must be absolute: {raw_out}",
                    code="INVALID_OUTPUT_DIR",
                )
            persisted.append(p.resolve())
    if output_dir is not None:
        return Path(output_dir).resolve()
    return _common_input_root(persisted) if persisted else None


def _workflow_result_rows(
    steps: Sequence[Mapping[str, Any]],
    step_results: Mapping[str, Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not step_results:
        return rows
    metric_keys = (
        "feature_count",
        "distance_m",
        "target_crs",
        "crs",
        "statistics",
        "width",
        "height",
    )
    for s in steps:
        sid = str(s["id"])
        res = step_results.get(sid) or {}
        out = res.get("output_path")
        if isinstance(out, str) and out and not out.startswith("mem://"):
            rows.append(
                {
                    "id": sid,
                    "action": s["action"],
                    "path": out,
                    "metrics": {k: res[k] for k in metric_keys if k in res},
                }
            )
    return rows


def build_recipe_from_workflow(
    steps: Sequence[Mapping[str, Any]],
    step_results: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    output_dir: str | Path | None = None,
    input_root: str | Path | None = None,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Freeze an allowlisted ``gismap:workflow`` DAG into a replayable recipe."""

    if not steps:
        raise RecipeError("Workflow has no steps", code="INVALID_RECIPE_SOURCE")
    known_steps = {str(s.get("id") or "").strip() for s in steps}
    out_root = _collect_workflow_output_root(steps, output_dir)
    input_paths = _collect_workflow_input_paths(steps)
    if not input_paths:
        raise RecipeError(
            "Workflow recipe requires at least one file input",
            code="INVALID_RECIPE_SOURCE",
        )
    root_path = (
        Path(input_root).resolve()
        if input_root is not None
        else _common_input_root(input_paths)
    )
    input_records, input_map = _collect_input_slots(input_paths, root_path=root_path)
    frozen_steps = [
        _freeze_one_step(
            s,
            allowed_actions=REPLAY_ALLOWED_ACTIONS,
            input_map=input_map,
            step_output_map={},
            output_dir=out_root,
            known_steps=known_steps,
            default_persist=True,
        )
        for s in steps
    ]
    result_list = _workflow_result_rows(steps, step_results)
    recipe: dict[str, Any] = {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "recipe_version": RECIPE_VERSION,
        "kind": RECIPE_KIND,
        "source_kind": "gismap:workflow",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "gismap_version": GISMAP_VERSION,
        "crs": None,
        "input_root_hint": str(root_path) if root_path else None,
        "source": {
            "goal": "Replay allowlisted gismap:workflow DAG",
            "goal_kind": "workflow",
            "original_request": None,
            "original_output_dir": str(out_root) if out_root else None,
            "max_workers": max_workers,
        },
        "inputs": input_records,
        "steps": frozen_steps,
        "expected_outputs": _expected_outputs_from_results(result_list, out_root),
    }
    recipe["frozen_digest_sha256"] = compute_frozen_digest(recipe)
    from gismap_mcp.reproducibility_bundle import validate_recipe_document

    validate_recipe_document(recipe)
    return recipe


def validate_recipe_document(recipe: Any) -> None:
    """Delegate recipe validation to :mod:`gismap_mcp.reproducibility_bundle`."""

    from gismap_mcp.reproducibility_bundle import (
        validate_recipe_document as _validate,
    )

    _validate(recipe)
