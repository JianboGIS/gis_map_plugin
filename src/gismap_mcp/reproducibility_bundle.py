"""Bundle I/O, SHA-256 checksums, input remapping and zero-write preflight (B03)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gismap_mcp import __version__ as GISMAP_VERSION
from gismap_mcp.reproducibility_recipe import (
    ACTION_ALLOWED_PARAMS,
    ACTION_INPUT_PATH_KEYS,
    ANALYSIS_ALLOWED_ACTIONS,
    CHECKSUMS_FILENAME,
    ENV_FILENAME,
    ENV_KIND,
    LAUNCHER_FILENAME,
    RECIPE_FILENAME,
    RECIPE_KIND,
    RECIPE_SCHEMA_VERSION,
    RECIPE_VERSION,
    REPLAY_ALLOWED_ACTIONS,
    RecipeError,
    compute_frozen_digest,
    has_uri_marker,
    is_within_dir,
    json_safe,
    sha256_file,
    step_refs_from_frozen_params,
    validate_empty_dir,
    validate_safe_rel_path,
)

_STEP_REF_RE = re.compile(
    r"^\$(?:\{([A-Za-z0-9_.-]+(?:\[\d+\])?)\}|([A-Za-z0-9_.-]+(?:\[\d+\])?))$"
)
_STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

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


def _installed_packages() -> dict[str, str]:
    found: dict[str, str] = {}
    for pkg in _KEY_PACKAGES:
        try:
            found[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue
    return found


def _version_nums(value: Any) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(value or ""))
    return tuple(int(n) for n in nums[:3])


def build_environment_manifest(
    worker_env: Mapping[str, Any] | None = None,
    *,
    required_providers: Sequence[str] = ("native", "gdal"),
    required_packages: Sequence[str] = ("gismap_mcp", "numpy"),
) -> dict[str, Any]:
    """Capture a portable environment lock manifest for preflight checks."""

    qgis_ver = (worker_env or {}).get("qgis_version")
    qgis_nums = _version_nums(qgis_ver) if qgis_ver else ()
    py_ver = sys.version.split()[0]
    manifest: dict[str, Any] = {
        "schema_version": RECIPE_SCHEMA_VERSION,
        "kind": ENV_KIND,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "gismap_mcp_version": GISMAP_VERSION,
        "python": {
            "version": py_ver,
            "major_minor": [sys.version_info.major, sys.version_info.minor],
            "implementation": platform.python_implementation(),
        },
        "platform": {
            "system": platform.system(),
            "machine": platform.machine(),
            "release": platform.release(),
        },
        "qgis": {
            "version": qgis_ver,
            "version_int": (worker_env or {}).get("qgis_version_int"),
            "release_name": (worker_env or {}).get("qgis_release_name"),
            "proj_version": (worker_env or {}).get("proj_version"),
            "gdal_version": (worker_env or {}).get("gdal_version"),
            "processing_providers": list(
                (worker_env or {}).get("processing_providers") or []
            ),
            "accelerators": dict((worker_env or {}).get("accelerators") or {}),
            "chinese_fonts_available": (worker_env or {}).get(
                "chinese_fonts_available"
            ),
        },
        "packages": _installed_packages(),
        "requirements": {
            "min_qgis_version": [3, 28],
            "captured_qgis_major_minor": list(qgis_nums[:2]) if qgis_nums else None,
            "min_python_version": [3, 10],
            "gismap_major_minor": list(_version_nums(GISMAP_VERSION)[:2]),
            "required_providers": list(required_providers),
            "required_packages": list(required_packages),
        },
    }
    return json_safe(manifest)


def validate_environment_compatibility(
    env_manifest: Any,
    *,
    runtime_worker_env: Mapping[str, Any] | None = None,
    require_worker: bool = True,
) -> dict[str, Any]:
    """Verify current Python/QGIS/providers/packages satisfy *env_manifest*."""

    if not isinstance(env_manifest, Mapping) or env_manifest.get("kind") != ENV_KIND:
        raise RecipeError(
            "Invalid or missing environment manifest",
            code="ENVIRONMENT_INCOMPATIBLE",
        )
    if env_manifest.get("schema_version") != RECIPE_SCHEMA_VERSION:
        raise RecipeError(
            "Incompatible environment manifest schema_version",
            code="ENVIRONMENT_INCOMPATIBLE",
            details={"schema_version": env_manifest.get("schema_version")},
        )
    reqs = env_manifest.get("requirements") or {}
    if not isinstance(reqs, Mapping):
        raise RecipeError(
            "environment.json missing requirements section",
            code="ENVIRONMENT_INCOMPATIBLE",
        )

    min_py = tuple(reqs.get("min_python_version") or (3, 10))
    if (sys.version_info.major, sys.version_info.minor) < tuple(min_py[:2]):
        raise RecipeError(
            f"Python {sys.version.split()[0]} is older than required {min_py}",
            code="ENVIRONMENT_INCOMPATIBLE",
        )

    cur_gismap = _version_nums(GISMAP_VERSION)
    req_gismap = tuple(reqs.get("gismap_major_minor") or ())
    if req_gismap and cur_gismap[:1] != req_gismap[:1]:
        raise RecipeError(
            f"Incompatible gismap_mcp major version: current {GISMAP_VERSION}, "
            f"recipe expects {req_gismap}",
            code="ENVIRONMENT_INCOMPATIBLE",
        )

    missing_pkgs = [
        str(pkg)
        for pkg in (reqs.get("required_packages") or [])
        if importlib.util.find_spec(str(pkg)) is None
    ]
    if missing_pkgs:
        raise RecipeError(
            f"Missing required Python package(s): {missing_pkgs}",
            code="MISSING_DEPENDENCY",
            details={"missing_packages": missing_pkgs},
        )

    warnings: list[str] = []
    if require_worker:
        _validate_worker_env(runtime_worker_env, reqs, warnings)
    return {"ok": True, "warnings": warnings}


def _validate_worker_env(
    runtime_worker_env: Mapping[str, Any] | None,
    reqs: Mapping[str, Any],
    warnings: list[str],
) -> None:
    if not isinstance(runtime_worker_env, Mapping) or not runtime_worker_env:
        raise RecipeError(
            "QGIS worker runtime environment is unavailable",
            code="MISSING_DEPENDENCY",
        )
    health = runtime_worker_env.get("health") or {}
    if isinstance(health, Mapping) and health.get("status") == "error":
        raise RecipeError(
            "QGIS worker runtime reported health=error",
            code="MISSING_DEPENDENCY",
            details={"health": health},
        )
    qgis_ver = runtime_worker_env.get("qgis_version")
    qgis_nums = _version_nums(qgis_ver)
    min_qgis = tuple(reqs.get("min_qgis_version") or (3, 28))
    if not qgis_nums or qgis_nums[:2] < tuple(min_qgis[:2]):
        raise RecipeError(
            f"QGIS version {qgis_ver!r} does not satisfy minimum {min_qgis}",
            code="ENVIRONMENT_INCOMPATIBLE",
            details={"qgis_version": qgis_ver, "min_qgis_version": list(min_qgis)},
        )
    cap_qgis = tuple(reqs.get("captured_qgis_major_minor") or ())
    if cap_qgis and qgis_nums[:2] != tuple(cap_qgis[:2]):
        warnings.append(
            f"QGIS minor version differs from capture ({qgis_ver} vs {cap_qgis})"
        )
    providers = set(runtime_worker_env.get("processing_providers") or [])
    missing_prov = [
        str(p)
        for p in (reqs.get("required_providers") or [])
        if str(p) not in providers
    ]
    if missing_prov:
        raise RecipeError(
            f"Missing required QGIS Processing provider(s): {missing_prov}",
            code="MISSING_DEPENDENCY",
            details={"missing_providers": missing_prov},
        )


def validate_recipe_document(recipe: Any) -> None:
    """Validate structure, version, allowlist, paths and DAG of a recipe dict."""

    if not isinstance(recipe, Mapping):
        raise RecipeError("Recipe must be a JSON object", code="INVALID_RECIPE")
    if recipe.get("kind") != RECIPE_KIND:
        raise RecipeError(
            f"Unsupported recipe kind: {recipe.get('kind')!r}",
            code="INVALID_RECIPE",
        )
    if recipe.get("schema_version") != RECIPE_SCHEMA_VERSION:
        raise RecipeError(
            f"Incompatible recipe schema_version: {recipe.get('schema_version')!r}",
            code="INCOMPATIBLE_RECIPE_VERSION",
            details={"expected": RECIPE_SCHEMA_VERSION},
        )
    rec_ver = str(recipe.get("recipe_version") or "")
    if rec_ver != RECIPE_VERSION:
        raise RecipeError(
            f"Incompatible recipe_version {rec_ver!r}; expected {RECIPE_VERSION!r}",
            code="INCOMPATIBLE_RECIPE_VERSION",
            details={"expected": RECIPE_VERSION, "actual": rec_ver},
        )
    source_kind = recipe.get("source_kind")
    if source_kind not in {"gismap:analysis", "gismap:workflow"}:
        raise RecipeError(
            f"Unsupported recipe source_kind: {source_kind!r}",
            code="INVALID_RECIPE",
        )
    inputs = recipe.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise RecipeError("Recipe must declare non-empty inputs", code="INVALID_RECIPE")
    _validate_recipe_inputs(inputs)
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RecipeError("Recipe must declare non-empty steps", code="INVALID_RECIPE")
    _validate_recipe_steps(steps, input_count=len(inputs), source_kind=source_kind)
    expected_digest = compute_frozen_digest(recipe)
    actual_digest = recipe.get("frozen_digest_sha256")
    if actual_digest != expected_digest:
        raise RecipeError(
            "Recipe frozen_digest_sha256 mismatch; frozen execution parameters "
            "were modified",
            code="RECIPE_DIGEST_MISMATCH",
            details={"expected": expected_digest, "actual": actual_digest},
        )


def _validate_recipe_inputs(inputs: Sequence[Any]) -> None:
    seen_slots: set[str] = set()
    for idx, item in enumerate(inputs):
        if not isinstance(item, Mapping):
            raise RecipeError(f"inputs[{idx}] must be an object", code="INVALID_RECIPE")
        if item.get("index") != idx:
            raise RecipeError(
                f"inputs[{idx}] has mismatched index {item.get('index')!r}",
                code="INVALID_RECIPE",
            )
        slot = str(item.get("slot") or "")
        if not slot or slot in seen_slots:
            raise RecipeError(
                f"inputs[{idx}] has invalid or duplicate slot {slot!r}",
                code="INVALID_RECIPE",
            )
        seen_slots.add(slot)
        validate_safe_rel_path(
            item.get("original_rel_path"), field=f"inputs[{idx}].original_rel_path"
        )
        if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256") or "")):
            raise RecipeError(
                f"inputs[{idx}] missing valid sha256 digest", code="INVALID_RECIPE"
            )
        for s_idx, sc in enumerate(item.get("sidecars") or []):
            if not isinstance(sc, Mapping):
                raise RecipeError("Invalid sidecar entry", code="INVALID_RECIPE")
            validate_safe_rel_path(
                sc.get("rel_path"),
                field=f"inputs[{idx}].sidecars[{s_idx}].rel_path",
            )
            if not re.fullmatch(r"[0-9a-f]{64}", str(sc.get("sha256") or "")):
                raise RecipeError("Invalid sidecar sha256", code="INVALID_RECIPE")


def _validate_param_refs(
    node: Any,
    *,
    key: str,
    step_id: str,
    input_count: int,
    known_steps: set[str],
    is_path_field: bool,
) -> None:
    if isinstance(node, Mapping):
        keys = set(node)
        if "$input_slot" in keys:
            idx = node["$input_slot"]
            valid_slot = type(idx) is int and 0 <= idx < input_count
            if keys != {"$input_slot"} or not valid_slot:
                raise RecipeError(
                    f"Step '{step_id}' has invalid $input_slot reference",
                    code="INVALID_RECIPE_STEP",
                )
            return
        if "$step_output" in keys:
            ref = node["$step_output"]
            valid_ref = isinstance(ref, str) and ref in known_steps
            if keys != {"$step_output"} or not valid_ref:
                raise RecipeError(
                    f"Step '{step_id}' has invalid $step_output reference",
                    code="UNKNOWN_STEP_REF",
                )
            return
        if "$output_rel" in keys:
            if keys != {"$output_rel"} or key != "output_path":
                raise RecipeError(
                    f"Step '{step_id}' has invalid $output_rel placement",
                    code="UNSAFE_RECIPE_PATH",
                )
            validate_safe_rel_path(node["$output_rel"], field=f"{step_id}.output_path")
            return
        for _k, v in node.items():
            _validate_param_refs(
                v, key=key, step_id=step_id, input_count=input_count,
                known_steps=known_steps, is_path_field=is_path_field,
            )
        return
    if isinstance(node, list):
        for item in node:
            _validate_param_refs(
                item, key=key, step_id=step_id, input_count=input_count,
                known_steps=known_steps, is_path_field=is_path_field,
            )
        return
    if isinstance(node, str):
        if has_uri_marker(node):
            raise RecipeError(
                f"Step '{step_id}' parameter {key!r} contains disallowed URI",
                code="UNSAFE_RECIPE_PARAM",
            )
        if is_path_field or key == "output_path":
            m = _STEP_REF_RE.match(node.strip())
            if not m:
                raise RecipeError(
                    f"Step '{step_id}' path parameter {key!r} must use a slot or "
                    "step reference, never a raw filesystem path",
                    code="UNSAFE_RECIPE_PATH",
                    details={"step_id": step_id, "parameter": key, "value": node},
                )
            expr = m.group(1) or m.group(2)
            target = expr.split(".", 1)[0]
            if target not in known_steps:
                raise RecipeError(
                    f"Step '{step_id}' references unknown step {target!r}",
                    code="UNKNOWN_STEP_REF",
                )


def _validate_recipe_steps(
    steps: Sequence[Any], *, input_count: int, source_kind: str
) -> None:
    allowed = (
        ANALYSIS_ALLOWED_ACTIONS
        if source_kind == "gismap:analysis"
        else REPLAY_ALLOWED_ACTIONS
    )
    known_steps: set[str] = set()
    for idx, step in enumerate(steps):
        if not isinstance(step, Mapping):
            raise RecipeError(f"steps[{idx}] must be an object", code="INVALID_RECIPE")
        sid = str(step.get("id") or "")
        if not _STEP_ID_RE.fullmatch(sid) or sid in known_steps:
            raise RecipeError(
                f"Duplicate or invalid step id {sid!r}", code="INVALID_RECIPE_STEP"
            )
        known_steps.add(sid)

    seen_outputs: set[str] = set()
    deps_map: dict[str, set[str]] = {}
    for step in steps:
        sid = str(step["id"])
        action = str(step.get("action") or "")
        if action not in allowed:
            raise RecipeError(
                f"Step '{sid}' action {action!r} is not allowed in replay",
                code="UNKNOWN_STEP_ACTION",
                details={"step_id": sid, "action": action},
            )
        params = step.get("params")
        if not isinstance(params, Mapping):
            raise RecipeError(
                f"Step '{sid}' params must be an object", code="INVALID_RECIPE_STEP"
            )
        unknown_keys = sorted(
            str(k) for k in params if str(k) not in ACTION_ALLOWED_PARAMS[action]
        )
        if unknown_keys:
            raise RecipeError(
                f"Step '{sid}' has disallowed parameter(s): {unknown_keys}",
                code="UNSAFE_RECIPE_PARAM",
                details={"step_id": sid, "unknown": unknown_keys},
            )
        out_val = params.get("output_path")
        if bool(step.get("persist", True)):
            if not isinstance(out_val, Mapping) or set(out_val) != {"$output_rel"}:
                raise RecipeError(
                    f"Persisted step '{sid}' must specify {{'$output_rel': ...}}",
                    code="UNSAFE_RECIPE_PATH",
                )
            rel = validate_safe_rel_path(out_val["$output_rel"], field="output_rel")
            norm_rel = os.path.normcase(rel)
            if norm_rel in seen_outputs:
                raise RecipeError(
                    f"Duplicate output path in recipe: {rel}",
                    code="DUPLICATE_STEP_OUTPUT",
                )
            seen_outputs.add(norm_rel)

        path_keys = ACTION_INPUT_PATH_KEYS[action]
        for k, v in params.items():
            _validate_param_refs(
                v, key=str(k), step_id=sid, input_count=input_count,
                known_steps=known_steps, is_path_field=str(k) in path_keys,
            )
        step_deps = {str(d) for d in (step.get("depends_on") or [])}
        step_deps.update(step_refs_from_frozen_params(params))
        if sid in step_deps:
            raise RecipeError(
                f"Step '{sid}' cannot depend on itself", code="INVALID_RECIPE_DAG"
            )
        unknown_deps = step_deps - known_steps
        if unknown_deps:
            raise RecipeError(
                f"Step '{sid}' depends on unknown step(s): {sorted(unknown_deps)}",
                code="UNKNOWN_STEP_REF",
            )
        deps_map[sid] = step_deps
    _assert_acyclic(deps_map)


def _assert_acyclic(deps_map: Mapping[str, set[str]]) -> None:
    indegree = {sid: len(parents) for sid, parents in deps_map.items()}
    dependents: dict[str, list[str]] = {sid: [] for sid in deps_map}
    for sid, parents in deps_map.items():
        for p in parents:
            dependents[p].append(sid)
    queue = [sid for sid, deg in indegree.items() if deg == 0]
    visited = 0
    while queue:
        node = queue.pop(0)
        visited += 1
        for child in dependents[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    if visited != len(deps_map):
        raise RecipeError(
            "Recipe step graph contains a dependency cycle",
            code="INVALID_RECIPE_DAG",
        )


def build_checksums_text(bundle_dir: Path, filenames: Sequence[str]) -> str:
    """Format standard ``<sha256>  <filename>`` lines for bundle files."""

    lines: list[str] = []
    for name in filenames:
        digest, _size = sha256_file(bundle_dir / name)
        lines.append(f"{digest}  {name}")
    return "\n".join(lines) + "\n"


def verify_bundle_checksums(bundle_dir: Path) -> dict[str, str]:
    """Verify every entry in ``checksums.sha256`` inside *bundle_dir*."""

    manifest_path = bundle_dir / CHECKSUMS_FILENAME
    if not manifest_path.is_file():
        raise RecipeError(
            f"Missing {CHECKSUMS_FILENAME} in {bundle_dir}",
            code="BUNDLE_CHECKSUM_MISSING",
        )
    recorded: dict[str, str] = {}
    for line_no, line in enumerate(
        manifest_path.read_text(encoding="utf-8").splitlines(), 1
    ):
        stripped = line.strip()
        if not stripped:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})\s{1,2}(.+)", stripped)
        if not match:
            raise RecipeError(
                f"Malformed line {line_no} in {CHECKSUMS_FILENAME}",
                code="INVALID_CHECKSUMS_FILE",
            )
        expected_hash, rel = match.group(1), match.group(2).strip()
        safe_rel = validate_safe_rel_path(rel, field=f"checksums[{line_no}]")
        target = (bundle_dir / safe_rel).resolve()
        if not is_within_dir(target, bundle_dir) or not target.is_file():
            raise RecipeError(
                f"Checksum target missing or outside bundle: {safe_rel}",
                code="BUNDLE_CHECKSUM_MISMATCH",
                details={"file": safe_rel},
            )
        actual_hash, _size = sha256_file(target)
        if actual_hash != expected_hash:
            raise RecipeError(
                f"Bundle file checksum mismatch for {safe_rel}",
                code="BUNDLE_CHECKSUM_MISMATCH",
                details={
                    "file": safe_rel,
                    "expected": expected_hash,
                    "actual": actual_hash,
                },
            )
        recorded[safe_rel] = actual_hash
    for required in (RECIPE_FILENAME, ENV_FILENAME, LAUNCHER_FILENAME):
        if required not in recorded:
            raise RecipeError(
                f"{CHECKSUMS_FILENAME} does not cover required file {required}",
                code="BUNDLE_CHECKSUM_MISMATCH",
                details={"missing": required},
            )
    return recorded


def _write_new_file(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def write_recipe_bundle(
    recipe_dir: str | Path,
    *,
    recipe: Mapping[str, Any],
    environment: Mapping[str, Any],
) -> dict[str, str]:
    """Validate and write a complete B03 bundle into an empty *recipe_dir*."""

    validate_recipe_document(recipe)
    validate_environment_compatibility(environment, require_worker=False)
    target_dir = validate_empty_dir(str(recipe_dir), field="recipe_dir")

    launcher_src = Path(__file__).with_name("reproduce_analysis.py")
    if not launcher_src.is_file():
        raise RecipeError(
            f"Fixed launcher template missing: {launcher_src}",
            code="LAUNCHER_TEMPLATE_MISSING",
        )

    recipe_text = json.dumps(json_safe(recipe), ensure_ascii=False, indent=2) + "\n"
    env_text = json.dumps(json_safe(environment), ensure_ascii=False, indent=2) + "\n"
    launcher_text = launcher_src.read_text(encoding="utf-8").replace("\r\n", "\n")

    _write_new_file(target_dir / RECIPE_FILENAME, recipe_text)
    _write_new_file(target_dir / ENV_FILENAME, env_text)
    _write_new_file(target_dir / LAUNCHER_FILENAME, launcher_text)
    checksums_text = build_checksums_text(
        target_dir, (ENV_FILENAME, RECIPE_FILENAME, LAUNCHER_FILENAME)
    )
    _write_new_file(target_dir / CHECKSUMS_FILENAME, checksums_text)

    return {
        "recipe_dir": str(target_dir),
        "recipe_path": str(target_dir / RECIPE_FILENAME),
        "environment_path": str(target_dir / ENV_FILENAME),
        "checksums_path": str(target_dir / CHECKSUMS_FILENAME),
        "reproduce_path": str(target_dir / LAUNCHER_FILENAME),
    }


def _resolve_input_root(input_root: str | Path | None) -> Path | None:
    if input_root is None:
        return None
    raw_root = str(input_root).strip()
    if has_uri_marker(raw_root):
        raise RecipeError(
            "input_root must be a local filesystem directory",
            code="UNSAFE_RECIPE_PATH",
        )
    root_path = Path(raw_root).expanduser()
    if not root_path.is_absolute():
        raise RecipeError(
            f"input_root must be absolute: {input_root}",
            code="INPUT_PATH_NOT_ABSOLUTE",
        )
    resolved = root_path.resolve()
    if not resolved.is_dir():
        raise RecipeError(
            f"input_root does not exist: {resolved}",
            code="INPUT_NOT_FOUND",
        )
    return resolved


def _resolve_slot_target(
    item: Mapping[str, Any],
    *,
    root_path: Path | None,
    explicit_map: Mapping[str, str],
    output_dir: Path | None,
) -> Path:
    idx = int(item["index"])
    slot = str(item["slot"])
    rel = validate_safe_rel_path(
        item["original_rel_path"], field=f"inputs[{idx}].original_rel_path"
    )
    chosen: Path | None = None
    for key in (slot, str(idx), item["original_path"], rel):
        if key not in explicit_map:
            continue
        raw_target = explicit_map[key]
        if has_uri_marker(raw_target):
            raise RecipeError(
                f"Remapped path for {slot} must be local, not a URI",
                code="UNSAFE_RECIPE_PATH",
            )
        cand = Path(raw_target).expanduser()
        if not cand.is_absolute():
            raise RecipeError(
                f"Remapped path for {slot} must be absolute: {raw_target}",
                code="INPUT_PATH_NOT_ABSOLUTE",
            )
        chosen = cand.resolve()
        break
    if chosen is None:
        chosen = (
            (root_path / rel).resolve()
            if root_path is not None
            else Path(str(item["original_path"])).resolve()
        )
    if root_path is not None and not is_within_dir(chosen, root_path):
        raise RecipeError(
            f"Remapped input {chosen} escapes input_root {root_path}",
            code="PATH_OUTSIDE_ROOT",
            details={"slot": slot, "path": str(chosen), "input_root": str(root_path)},
        )
    if output_dir is not None and is_within_dir(chosen, output_dir):
        raise RecipeError(
            f"Input {chosen} overlaps output_dir {output_dir}",
            code="OUTPUT_DIR_OVERLAPS_INPUT",
            details={"slot": slot, "path": str(chosen)},
        )
    if not chosen.is_file():
        raise RecipeError(
            f"Remapped input file not found for {slot}: {chosen}",
            code="INPUT_NOT_FOUND",
            details={"slot": slot, "path": str(chosen)},
        )
    return chosen


def _verify_input_hashes(
    chosen: Path, item: Mapping[str, Any], *, root_path: Path | None
) -> None:
    slot = str(item["slot"])
    actual_hash, actual_size = sha256_file(chosen)
    if actual_hash != item["sha256"] or actual_size != int(item["size_bytes"]):
        raise RecipeError(
            f"Input hash mismatch for {slot} ({chosen.name})",
            code="INPUT_HASH_MISMATCH",
            details={
                "slot": slot,
                "path": str(chosen),
                "expected_sha256": item["sha256"],
                "actual_sha256": actual_hash,
            },
        )
    for sc in item.get("sidecars") or []:
        sc_path = chosen.parent / str(sc["filename"])
        if root_path is not None and not is_within_dir(sc_path, root_path):
            raise RecipeError(
                f"Sidecar {sc_path} escapes input_root",
                code="PATH_OUTSIDE_ROOT",
            )
        if not sc_path.is_file():
            raise RecipeError(
                f"Missing input sidecar {sc_path.name} for {slot}",
                code="INPUT_HASH_MISMATCH",
                details={"slot": slot, "sidecar": sc["filename"]},
            )
        sc_hash, sc_size = sha256_file(sc_path)
        if sc_hash != sc["sha256"] or sc_size != int(sc["size_bytes"]):
            raise RecipeError(
                f"Input sidecar hash mismatch for {sc_path.name}",
                code="INPUT_HASH_MISMATCH",
                details={"slot": slot, "sidecar": sc["filename"]},
            )


def _remap_inputs(
    recipe: Mapping[str, Any],
    *,
    input_root: str | Path | None,
    input_map: Mapping[str, str] | None,
    output_dir: Path | None,
) -> list[str]:
    root_path = _resolve_input_root(input_root)
    explicit_map = {str(k): str(v) for k, v in (input_map or {}).items()}
    valid_map_keys: set[str] = set()
    for item in recipe["inputs"]:
        valid_map_keys.update(
            {
                str(item["slot"]),
                str(item["index"]),
                str(item["original_path"]),
                str(item["original_rel_path"]),
            }
        )
    unknown_map_keys = sorted(set(explicit_map) - valid_map_keys)
    if unknown_map_keys:
        raise RecipeError(
            f"Unknown input_map key(s): {unknown_map_keys}",
            code="INVALID_INPUT_REMAP",
            details={"unknown": unknown_map_keys},
        )

    remapped: list[str] = []
    for item in recipe["inputs"]:
        chosen = _resolve_slot_target(
            item,
            root_path=root_path,
            explicit_map=explicit_map,
            output_dir=output_dir,
        )
        _verify_input_hashes(chosen, item, root_path=root_path)
        remapped.append(str(chosen))
    return remapped


def _resolve_frozen_value(
    node: Any,
    *,
    remapped_inputs: Sequence[str],
    step_outputs: Mapping[str, str],
    output_dir: Path,
) -> Any:
    if isinstance(node, Mapping):
        if set(node) == {"$input_slot"}:
            return remapped_inputs[int(node["$input_slot"])]
        if set(node) == {"$step_output"}:
            return step_outputs[str(node["$step_output"])]
        if set(node) == {"$output_rel"}:
            rel = validate_safe_rel_path(node["$output_rel"], field="output_rel")
            target = (output_dir / rel).resolve()
            if not is_within_dir(target, output_dir):
                raise RecipeError(
                    f"Resolved output {target} escapes output_dir",
                    code="PATH_OUTSIDE_ROOT",
                )
            return str(target)
        return {
            str(k): _resolve_frozen_value(
                v,
                remapped_inputs=remapped_inputs,
                step_outputs=step_outputs,
                output_dir=output_dir,
            )
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [
            _resolve_frozen_value(
                item,
                remapped_inputs=remapped_inputs,
                step_outputs=step_outputs,
                output_dir=output_dir,
            )
            for item in node
        ]
    return node


def preflight_recipe_bundle(
    bundle_dir: str | Path,
    *,
    output_dir: str | Path | None,
    input_root: str | Path | None = None,
    input_map: Mapping[str, str] | None = None,
    runtime_worker_env: Mapping[str, Any] | None = None,
    verify_checksums: bool = True,
    require_worker_env: bool = True,
) -> dict[str, Any]:
    """Run all recipe, hash, environment, and path checks with ZERO disk writes."""

    bundle = Path(bundle_dir).expanduser().resolve()
    if not bundle.is_dir():
        raise RecipeError(
            f"Recipe bundle directory does not exist: {bundle}",
            code="BUNDLE_NOT_FOUND",
        )
    if verify_checksums:
        verify_bundle_checksums(bundle)

    recipe_path = bundle / RECIPE_FILENAME
    env_path = bundle / ENV_FILENAME
    try:
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        env_manifest = json.loads(env_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RecipeError(
            f"Could not read recipe or environment JSON: {exc}",
            code="INVALID_RECIPE",
        ) from exc

    validate_recipe_document(recipe)
    env_check = validate_environment_compatibility(
        env_manifest,
        runtime_worker_env=runtime_worker_env,
        require_worker=require_worker_env,
    )

    out_dir: Path | None = None
    if output_dir is not None:
        out_dir = validate_empty_dir(str(output_dir), field="output_dir")
        if is_within_dir(out_dir, bundle) and out_dir == bundle:
            raise RecipeError(
                "output_dir must be separate from recipe bundle directory",
                code="OUTPUT_DIR_NOT_EMPTY",
            )

    remapped_inputs = _remap_inputs(
        recipe,
        input_root=input_root,
        input_map=input_map,
        output_dir=out_dir,
    )

    resolved_steps: list[dict[str, Any]] = []
    if out_dir is not None:
        step_outputs: dict[str, str] = {}
        for step in recipe["steps"]:
            sid = str(step["id"])
            out_ref = (step.get("params") or {}).get("output_path")
            if isinstance(out_ref, Mapping) and "$output_rel" in out_ref:
                rel = validate_safe_rel_path(out_ref["$output_rel"], field="output_rel")
                step_outputs[sid] = str((out_dir / rel).resolve())
            resolved_params = _resolve_frozen_value(
                step["params"],
                remapped_inputs=remapped_inputs,
                step_outputs=step_outputs,
                output_dir=out_dir,
            )
            resolved_steps.append(
                {
                    "id": sid,
                    "action": str(step["action"]),
                    "depends_on": list(step.get("depends_on") or []),
                    "persist": bool(step.get("persist", True)),
                    "params": resolved_params,
                }
            )

    return {
        "ok": True,
        "bundle_dir": str(bundle),
        "output_dir": str(out_dir) if out_dir is not None else None,
        "source_kind": recipe["source_kind"],
        "recipe": recipe,
        "environment": env_manifest,
        "environment_warnings": env_check["warnings"],
        "remapped_inputs": remapped_inputs,
        "resolved_steps": resolved_steps,
    }
