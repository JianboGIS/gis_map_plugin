"""Versioned disk cache for outputs created by complete workflows."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Sequence
from uuid import uuid4

from gismap_mcp import __version__


def _save_metadata(meta, data):
    temp = meta.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        temp.replace(meta)
    finally:
        temp.unlink(missing_ok=True)


def prune(root, limit):
    """Remove only owned cache blobs, never an original output or unrelated file."""
    candidates = []
    for meta in root.glob("*.json"):
        if not re.fullmatch("[0-9a-f]{32}", meta.stem) or meta.is_symlink():
            continue
        try:
            folder = root / meta.stem
            if folder.resolve().parent != root.resolve() or folder.is_symlink():
                continue
            entries = json.loads(meta.read_text(encoding="utf8"))["_cached_outputs"]
            files = [root / entry["blob"] for entry in entries]
            if any(f.parent != folder or f.is_symlink() for f in files):
                continue
            st = meta.stat()
            size = st.st_size + sum(f.stat().st_size for f in files if f.is_file())
            candidates.append((st.st_mtime_ns, meta, files, size))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    total = sum(row[-1] for row in candidates)
    for modified, meta, files, size in sorted(candidates):
        if total <= limit:
            break
        if not meta.exists() or meta.stat().st_mtime_ns != modified:
            continue
        meta.unlink()
        for blob in files:
            blob.unlink(missing_ok=True)
        try:
            (root / meta.stem).rmdir()
        except OSError:
            pass
        total -= size


def default_cache_dir() -> Path:
    raw = os.environ.get("GISMAP_CACHE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gismap" / "cache"


def _file_fingerprint(path: Path) -> str:
    from .render_budget import sidecars, input_digest
    files = [path, *sorted(sidecars(path))]
    return json.dumps([(os.path.normcase(str(f.resolve())), input_digest(f).hex()) for f in files])


_CACHE_DEST_KEYS = frozenset(
    {"output_path", "project_path", "qpt_path", "style_path", "output_dir", "OUTPUT"}
)
_CACHE_DEST_FILE_KEYS = _CACHE_DEST_KEYS - {"output_dir"}


def _normalized_cache_path(path_str: str) -> str:
    try:
        return os.path.normcase(str(Path(path_str).expanduser().resolve()))
    except OSError:
        return os.path.normcase(path_str)


def _collect_generated_paths(payload: Any) -> set[str]:
    generated: set[str] = set()

    def _scan(obj: Any, key: str = "") -> None:
        if isinstance(obj, str) and obj and not obj.startswith("mem://") and not obj.startswith("$"):
            if key in _CACHE_DEST_FILE_KEYS or key.upper().endswith("_OUTPUT"):
                generated.add(_normalized_cache_path(obj))
            return
        if isinstance(obj, dict):
            if key == "export":
                out_dir = obj.get("output_dir")
                prefix = (
                    obj.get("filename_prefix")
                    or obj.get("filename")
                    or obj.get("prefix")
                    or obj.get("name")
                )
                formats = obj.get("formats") or ["png"]
                if isinstance(out_dir, str) and out_dir and isinstance(prefix, str) and prefix:
                    stem = Path(prefix).stem or prefix
                    for fmt in formats:
                        if isinstance(fmt, str) and fmt:
                            generated.add(
                                _normalized_cache_path(str(Path(out_dir) / f"{stem}.{fmt.lower()}"))
                            )
            for k, v in obj.items():
                _scan(v, str(k))
        elif isinstance(obj, list):
            for item in obj:
                _scan(item, key)

    if isinstance(payload, dict) and "steps" in payload:
        _scan(payload.get("steps"))
    else:
        _scan(payload)
    return generated


def workflow_fingerprint(payload: Any) -> str:
    """Hash a normalized workflow definition and input file stats into a cache key."""
    generated_paths = _collect_generated_paths(payload)

    def _collect(obj: Any, key: str = "") -> Any:
        if isinstance(obj, str) and obj and not obj.startswith("mem://") and not obj.startswith("$"):
            norm = _normalized_cache_path(obj)
            if (
                key in _CACHE_DEST_KEYS
                or key.upper().endswith("_OUTPUT")
                or norm in generated_paths
            ):
                return norm
            try:
                p = Path(obj)
                if p.exists() and p.is_file():
                    return _file_fingerprint(p)
            except OSError:
                pass
            return obj
        if isinstance(obj, dict):
            return {str(k): _collect(v, str(k)) for k, v in sorted(obj.items())}
        if isinstance(obj, list):
            return [_collect(v, key) for v in obj]
        return obj

    canonical = json.dumps([__version__, _collect(payload)], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def try_load_cached_workflow(key: str, *, cache_dir: Path | None = None) -> dict[str, Any] | None:
    root = cache_dir or default_cache_dir()
    meta_file = root / f"{key}.json"
    if not meta_file.is_file():
        return None
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        # Validate all blobs before restoring any target.
        for entry in data.get("_cached_outputs", []):
            cached_copy = root / entry["blob"]
            if not cached_copy.is_file() or cached_copy.stat().st_size != entry["size"]:
                return None
            if _checksum(cached_copy) != entry.get("sha256"):
                return None
        for entry in data["_cached_outputs"]:
            target = Path(entry["path"])
            cached_copy = root / entry["blob"]
            if (
                not target.is_file()
                or target.stat().st_size != entry["size"]
                or target.stat().st_mtime_ns != entry.get("target_mtime_ns")
                or _checksum(target) != entry["sha256"]
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cached_copy, target)
                entry["target_mtime_ns"] = target.stat().st_mtime_ns
        _save_metadata(meta_file, data)
        result = dict(data["result"])
        result["cache_hit"] = True
        return result
    except Exception:
        return None


def save_cached_workflow(
    key: str,
    result: dict[str, Any],
    output_paths: Sequence[Path],
    *,
    cache_dir: Path | None = None,
) -> None:
    root = cache_dir or default_cache_dir()
    try:
        root.mkdir(parents=True, exist_ok=True)
        entries = []
        blobs_dir = root / key
        blobs_dir.mkdir(parents=True, exist_ok=True)
        for idx, src in enumerate(output_paths):
            if not src.is_file():
                return
            blob_rel = f"{key}/{idx}_{src.name}"
            dst = root / blob_rel
            shutil.copy2(src, dst)
            st = src.stat()
            entries.append(
                {
                    "path": str(src),
                    "blob": blob_rel,
                    "sha256": _checksum(dst),
                    "size": st.st_size,
                    "target_mtime_ns": st.st_mtime_ns,
                }
            )
        payload = {"_cached_outputs": entries, "result": result}
        _save_metadata(root / f"{key}.json", payload)
        prune(root, int(os.environ.get("GISMAP_CACHE_BYTES", 2 * 1024**3)))
    except Exception:
        pass
