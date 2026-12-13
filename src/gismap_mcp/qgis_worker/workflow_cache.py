"""Versioned disk cache for outputs created by complete workflows."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Sequence
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from gismap_mcp import __version__

from .cache_files import PendingFiles, locked

_MUTEX = RLock()


def _save_metadata(meta, data):
    temp = meta.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        temp.replace(meta)
    finally:
        temp.unlink(missing_ok=True)


def prune(root, limit):
    if root.is_dir():
        with _MUTEX, locked(root):
            _prune(root, limit)


def _prune(root, limit):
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
            if any(
                f != folder / f"{i}_{Path(entries[i]['path']).name}" or f.is_symlink()
                for i, f in enumerate(files)
            ):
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


def _sidecars(path):
    from .render_budget import sidecars

    files = sidecars(path) - {path}
    if path.suffix.lower() in {".gpkg", ".sqlite"}:
        wal = Path(str(path) + "-wal")
        if wal.is_file():
            files.add(wal)
    return files


def _file_fingerprint(path: Path) -> str:
    files = [path, *sorted(_sidecars(path))]
    return json.dumps(
        [(os.path.normcase(str(f.resolve())), _checksum(f)) for f in files]
    )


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
        if (
            isinstance(obj, str)
            and obj
            and not obj.startswith("mem://")
            and not obj.startswith("$")
        ):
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
                if (
                    isinstance(out_dir, str)
                    and out_dir
                    and isinstance(prefix, str)
                    and prefix
                ):
                    stem = Path(prefix).stem or prefix
                    for fmt in formats:
                        if isinstance(fmt, str) and fmt:
                            generated.add(
                                _normalized_cache_path(
                                    str(Path(out_dir) / f"{stem}.{fmt.lower()}")
                                )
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
    """Hash a normalized workflow definition and input contents into a cache key."""
    digests = {}
    generated_paths = _collect_generated_paths(payload)

    def _collect(obj: Any, key: str = "") -> Any:
        if (
            isinstance(obj, str)
            and obj
            and not obj.startswith("mem://")
            and not obj.startswith("$")
        ):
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
                    if norm not in digests:
                        digests[norm] = _file_fingerprint(p)
                    return digests[norm]
            except OSError:
                pass
            return obj
        if isinstance(obj, dict):
            return {str(k): _collect(v, str(k)) for k, v in sorted(obj.items())}
        if isinstance(obj, list):
            return [_collect(v, key) for v in obj]
        return obj

    canonical = json.dumps(
        [__version__, _collect(payload)], sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _companions(target, outputs):
    return {
        f.name: _checksum(f) for f in _sidecars(target) if f.absolute() not in outputs
    }


def _safe_folder(root, key):
    folder = root / key
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]+", key)
        or folder.is_symlink()
        or folder.resolve().parent != root.resolve()
    ):
        raise ValueError("Invalid cache key")
    return folder


def try_load_cached_workflow(
    key: str, *, cache_dir: Path | None = None
) -> dict[str, Any] | None:
    root = cache_dir or default_cache_dir()
    meta = root / f"{key}.json"
    try:
        if not meta.is_file():
            return None
        with _MUTEX, locked(root), PendingFiles() as batch:
            folder = _safe_folder(root, key)
            if meta.is_symlink():
                return None
            data = json.loads(meta.read_text(encoding="utf8"))
            result = dict(data["result"], cache_hit=True)
            outputs = {
                Path(item["path"]).absolute() for item in data["_cached_outputs"]
            }
            changed = False
            for idx, entry in enumerate(data["_cached_outputs"]):
                target = Path(entry["path"])
                blob = root / entry["blob"]
                if (
                    blob != folder / f"{idx}_{target.name}"
                    or blob.is_symlink()
                    or target.is_symlink()
                    or root.resolve() in target.resolve().parents
                    or not blob.is_file()
                    or blob.stat().st_size != entry["size"]
                ):
                    return None
                companions = (
                    _companions(target, outputs) if target.parent.exists() else {}
                )
                if companions != entry.get("companions", {}):
                    return None
                intact = (
                    target.is_file()
                    and target.stat().st_size == entry["size"]
                    and _checksum(target) == entry["sha256"]
                )
                digest = _checksum(blob) if intact else batch.copy(blob, target)
                if digest != entry["sha256"]:
                    return None
                stamp = (target if intact else batch.pending[target]).stat().st_mtime_ns
                changed |= stamp != entry.get("target_mtime_ns")
                entry["target_mtime_ns"] = stamp
            if changed:
                batch.publish(lambda: _save_metadata(meta, data))
            else:
                batch.publish(lambda: os.utime(meta, None))
            return result
    except Exception:  # noqa: BLE001 - cache failures must permit workflow fallback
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
        with _MUTEX, locked(root), PendingFiles() as batch:
            folder = _safe_folder(root, key)
            meta = root / f"{key}.json"
            if meta.is_symlink():
                return
            previous = []
            if meta.is_file():
                previous = json.loads(meta.read_text(encoding="utf8"))[
                    "_cached_outputs"
                ]
            entries = []
            outputs = dict.fromkeys(src.absolute() for src in output_paths)
            for idx, src in enumerate(outputs):
                if (
                    not src.is_file()
                    or src.is_symlink()
                    or root.resolve() in src.resolve().parents
                ):
                    return
                dst = folder / f"{idx}_{src.name}"
                digest = batch.copy(src, dst)
                st = batch.pending[dst].stat()
                entries.append(
                    {
                        "path": str(src.absolute()),
                        "blob": f"{key}/{dst.name}",
                        "sha256": digest,
                        "size": st.st_size,
                        "target_mtime_ns": st.st_mtime_ns,
                        "companions": _companions(src, outputs),
                    }
                )
            payload = {"_cached_outputs": entries, "result": result}
            batch.publish(lambda: _save_metadata(meta, payload))
            for idx, old in enumerate(previous):
                blob = root / old["blob"]
                if (
                    blob == folder / f"{idx}_{Path(old['path']).name}"
                    and blob not in batch.pending
                ):
                    blob.unlink(missing_ok=True)
            _prune(root, int(os.environ.get("GISMAP_CACHE_BYTES", str(2 * 1024**3))))
    except Exception:  # noqa: BLE001 - cache failures must permit workflow fallback
        return
