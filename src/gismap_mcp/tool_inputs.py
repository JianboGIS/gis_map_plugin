"""Shared MCP input validation, path conflict checks and error payloads."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .backends.base import BackendError

SUPPORTED_INSPECT_EXTENSIONS = (
    ".shp",
    ".gpkg",
    ".geojson",
    ".json",
    ".kml",
    ".csv",
    ".gdb",
    ".gml",
    ".fgb",
    ".tab",
    ".sqlite",
    ".db",
    ".tif",
    ".tiff",
    ".img",
    ".vrt",
    ".jp2",
    ".asc",
    ".nc",
)

VECTOR_OUTPUT_EXTENSIONS = (
    ".gpkg",
    ".shp",
    ".geojson",
    ".json",
    ".kml",
    ".gml",
    ".fgb",
    ".sqlite",
)
RASTER_OUTPUT_EXTENSIONS = (".tif", ".tiff", ".img", ".vrt", ".jp2", ".asc", ".nc")
SHAPEFILE_SIDECARS = (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx")


def _canonical_path(raw: str | os.PathLike[str]) -> str:
    """Resolve symlinks/case so overwrite checks compare real filesystem paths."""

    return os.path.normcase(os.path.realpath(os.path.expanduser(os.fspath(raw))))


def _path_variants(raw: str | os.PathLike[str]) -> list[str]:
    path = Path(os.path.expanduser(str(raw)))
    variants = [str(path)]
    if path.suffix.lower() == ".shp":
        variants.extend(str(path.with_suffix(suffix)) for suffix in SHAPEFILE_SIDECARS)
    return variants


def _output_overlaps_input(
    output_path: str, input_paths: list[str]
) -> dict[str, str] | None:
    output_key = _canonical_path(output_path)
    for raw in input_paths:
        if not raw:
            continue
        for candidate in _path_variants(raw):
            if _canonical_path(candidate) == output_key:
                return {
                    "output_path": str(output_path),
                    "input_path": str(raw),
                    "matched_path": candidate,
                }
    return None


def _validate_output_path(
    raw: str | None,
    *,
    input_paths: list[str],
    kind: str,
    default_suffix: str,
) -> str | None:
    """Reject destructive output paths before any worker call is made."""

    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise BackendError(
            "output_path must be a non-empty string", code="INVALID_PATH"
        )
    path = Path(raw).expanduser()
    if path.suffix == "":
        path = path.with_suffix(default_suffix)
    allowed = (
        VECTOR_OUTPUT_EXTENSIONS if kind == "vector" else RASTER_OUTPUT_EXTENSIONS
    )
    if path.suffix.lower() not in allowed:
        raise BackendError(
            f"Unsupported {kind} output extension '{path.suffix}'",
            code="UNSUPPORTED_OUTPUT_FORMAT",
            details={"path": str(path), "supported": list(allowed)},
        )
    conflict = _output_overlaps_input(str(path), input_paths)
    if conflict is not None:
        raise BackendError(
            "output_path must not overwrite an input dataset",
            code="OUTPUT_OVERLAPS_INPUT",
            details=conflict,
        )
    if path.exists() and path.is_dir():
        raise BackendError(
            f"output_path points at a directory: {path}",
            code="INVALID_OUTPUT_PATH",
            details={"path": str(path)},
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackendError(
            f"Could not create output directory {path.parent}: {exc}",
            code="OUTPUT_DIRECTORY_ERROR",
            details={"path": str(path.parent)},
        ) from exc
    return str(path.resolve())


def _require_layer(raw: str, *, field: str = "path") -> str:
    try:
        return _validate_layer_path(raw)
    except BackendError as exc:
        if exc.code in {"LAYER_NOT_FOUND", "INVALID_PATH"}:
            exc.details.setdefault("field", field)
        raise


def _validate_layer_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise BackendError("path must be a non-empty string", code="INVALID_PATH")
    path = Path(raw).expanduser()
    if not path.exists():
        raise BackendError(
            f"Layer path does not exist: {path}",
            code="LAYER_NOT_FOUND",
            details={"path": str(path)},
        )
    if not path.is_file() and path.suffix.lower() not in {".gdb"}:
        raise BackendError(
            f"Layer path must be a file: {path}",
            code="INVALID_PATH",
            details={"path": str(path)},
        )
    if path.suffix.lower() not in SUPPORTED_INSPECT_EXTENSIONS and not path.is_dir():
        raise BackendError(
            f"Unsupported layer extension '{path.suffix}'",
            code="UNSUPPORTED_LAYER_FORMAT",
            details={
                "path": str(path),
                "supported": list(SUPPORTED_INSPECT_EXTENSIONS),
            },
        )
    return str(path.resolve())


def _is_destination_key(key: str) -> bool:
    """Heuristic used only to avoid treating previous outputs as inputs."""

    upper = key.upper()
    return (
        upper == "OUTPUT"
        or upper.endswith("_OUTPUT")
        or "DESTINATION" in upper
        or upper in {"NON_MATCHING"}
    )


def _walk_existing_paths(value: Any, *, key: str = "") -> list[str]:
    """Collect existing filesystem paths from nested algorithm parameters."""

    found: list[str] = []
    if isinstance(value, str):
        if value and not value.startswith("memory:") and not _is_destination_key(key):
            try:
                if Path(value).expanduser().exists():
                    found.append(str(Path(value).expanduser()))
            except OSError:
                pass
    elif isinstance(value, dict):
        for item_key, item in value.items():
            found.extend(_walk_existing_paths(item, key=str(item_key)))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            found.extend(_walk_existing_paths(item, key=key))
    return found


def _error_payload(exc: BackendError) -> dict[str, Any]:
    return {"ok": False, "error": exc.to_dict()}
