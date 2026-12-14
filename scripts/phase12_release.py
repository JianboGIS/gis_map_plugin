"""Phase 12 reproducible release tooling (quality first).

Builds the four distributable artifacts into ``output_demo/phase12`` without
touching the source tree, a network, ``git``, or any third-party build tool:

* ``gismap_mcp-<version>-py3-none-any.whl``  -- pure-Python wheel
* ``gismap-mcp-<version>.tar.gz``            -- source distribution
* ``gismap-client-plugin-<version>.zip``     -- Antigravity/MCP client plugin
* ``gismap-desktop-bridge-<bridge-version>.zip`` -- QGIS desktop bridge plugin

The builder is intentionally **stdlib-only** and **allowlist-driven**: every
file that may enter an archive is listed in release_inputs.py, machine artifacts
(``__pycache__``, ``*.pyc``, ``*.egg-info``, ``.DS_Store`` ...) are rejected,
and the build fails loudly on

* inconsistent version/metadata across ``pyproject.toml``, the package
  ``__init__``, ``plugin/plugin.json`` and the desktop bridge files,
* a missing allowlisted asset, or
* a file present on disk that is not on the allowlist (so a new untracked
  phase module can never be silently dropped, and stray files can never be
  silently bundled).

Re-running ``build`` on the same checkout produces byte-identical archives
(fixed timestamps and sorted entries), so the recorded SHA256 checksums are
stable.  ``verify`` installs the wheel into a disposable venv outside the
repository and drives a real MCP stdio session (``initialize`` ->
``tools/list`` -> ``check_qgis_environment``).

This is a developer tool, so it is allowed to write to stdout.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

if __package__:
    from . import release_inputs as inputs
else:
    import release_inputs as inputs

BRIDGE_PLUGIN_FILES = inputs.BRIDGE_PLUGIN_FILES
CLIENT_PLUGIN_FILES = inputs.CLIENT_PLUGIN_FILES
EXPECTED_TOOLS = inputs.EXPECTED_TOOLS
MCP_TOOL_COUNT = inputs.MCP_TOOL_COUNT
PACKAGE_DATA = inputs.PACKAGE_DATA
PACKAGE_MODULES = inputs.PACKAGE_MODULES
ReleaseError = inputs.ReleaseError
_extract_string_literal = inputs._extract_string_literal
_parse_pyproject = inputs._parse_pyproject
_parse_pyproject_regex = inputs._parse_pyproject_regex
check_allowlist = inputs.check_allowlist
is_machine_artifact = inputs.is_machine_artifact
load_versions = inputs.load_versions

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "output_demo" / "phase12" / "release"

FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FIXED_MTIME = 315532800  # 1980-01-01T00:00:00Z, for the sdist tar entries.

def _render_metadata(project: dict[str, Any], readme_text: str) -> str:
    author = (project.get("authors") or ["GISMap contributors"])[0]
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {project['name']}",
        f"Version: {project['version']}",
        f"Summary: {project.get('description') or ''}",
        f"Requires-Python: {project.get('requires_python') or '>=3.10'}",
        f"License: {project.get('license') or 'MIT'}",
        f"Author: {author}",
        "Description-Content-Type: text/markdown",
    ]
    for dep in project.get("dependencies") or []:
        lines.append(f"Requires-Dist: {dep}")
    for extra, requirements in project.get("extras", {}).items():
        lines.append(f"Provides-Extra: {extra}")
        for requirement in requirements:
            lines.append(f'Requires-Dist: {requirement}; extra == "{extra}"')
    lines.append("")
    lines.append(readme_text.rstrip("\n"))
    return "\n".join(lines) + "\n"


def _dist_info_name(project: dict[str, Any]) -> str:
    # PEP 503 normalisation of the distribution name.
    normalised = re.sub(r"[-_.]+", "_", project["name"]).lower()
    return f"{normalised}-{project['version']}.dist-info"


def _wheel_filename(project: dict[str, Any]) -> str:
    normalised = re.sub(r"[-_.]+", "_", project["name"]).lower()
    return f"{normalised}-{project['version']}-py3-none-any.whl"


def _sdist_filename(project: dict[str, Any]) -> str:
    return f"{project['name']}-{project['version']}.tar.gz"


# ---------------------------------------------------------------------------
# Archive writers (fixed timestamps -> byte-identical output)
# ---------------------------------------------------------------------------


def _write_zip(out_path: Path, entries: list[tuple[str, bytes]]) -> None:
    for arcname, _data in entries:
        if is_machine_artifact(arcname):
            raise ReleaseError(f"Refusing to bundle machine artifact: {arcname}")
    with zipfile.ZipFile(
        out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for arcname, data in sorted(entries, key=lambda item: item[0]):
            info = zipfile.ZipInfo(arcname, date_time=FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            info.flag_bits = 0
            zf.writestr(info, data)


def _record_entry(arcname: str, data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    url = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"{arcname},sha256={url},{len(data)}"


def _build_wheel(
    project: dict[str, Any], src_root: Path, readme_text: str, out_path: Path
) -> None:
    dist_info = _dist_info_name(project)
    metadata = _render_metadata(project, readme_text).encode("utf-8")
    wheel_meta = (
        b"Wheel-Version: 1.0\n"
        b"Generator: gismap-phase12-release\n"
        b"Root-Is-Purelib: true\n"
        b"Tag: py3-none-any\n"
    )
    entry_points = b"[console_scripts]\ngismap-mcp = gismap_mcp.server:main\n"
    top_level = b"gismap_mcp\n"

    files: list[tuple[str, bytes]] = []
    for rel in PACKAGE_MODULES + PACKAGE_DATA:
        files.append((rel, (src_root / rel).read_bytes()))
    files.append((f"{dist_info}/METADATA", metadata))
    files.append((f"{dist_info}/WHEEL", wheel_meta))
    files.append((f"{dist_info}/entry_points.txt", entry_points))
    files.append((f"{dist_info}/top_level.txt", top_level))

    record_lines = [
        _record_entry(arcname, data)
        for arcname, data in sorted(files, key=lambda i: i[0])
    ]
    record_lines.append(f"{dist_info}/RECORD,,")
    record = ("\n".join(record_lines) + "\n").encode("utf-8")
    files.append((f"{dist_info}/RECORD", record))

    _write_zip(out_path, files)


def _build_sdist(
    project: dict[str, Any],
    root: Path,
    src_root: Path,
    readme_path: Path,
    readme_text: str,
    out_path: Path,
) -> None:
    prefix = f"{project['name']}-{project['version']}/"
    pyproject_bytes = (root / "pyproject.toml").read_bytes()
    metadata = _render_metadata(project, readme_text).encode("utf-8")

    entries: list[tuple[str, bytes]] = [
        (prefix + "PKG-INFO", metadata),
        (prefix + "pyproject.toml", pyproject_bytes),
        (prefix + project["readme"], readme_path.read_bytes()),
    ]
    for rel in PACKAGE_MODULES + PACKAGE_DATA:
        entries.append((prefix + "src/" + rel, (src_root / rel).read_bytes()))

    raw_tar = io.BytesIO()
    with tarfile.open(fileobj=raw_tar, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for arcname, data in sorted(entries, key=lambda i: i[0]):
            info = tarfile.TarInfo(arcname)
            info.size = len(data)
            info.mtime = FIXED_MTIME
            info.mode = 0o644
            info.type = tarfile.REGTYPE
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))

    out_path.write_bytes(gzip.compress(raw_tar.getvalue(), compresslevel=9, mtime=0))


def _build_client_plugin(plugin_dir: Path, out_path: Path) -> None:
    entries = [(rel, (plugin_dir / rel).read_bytes()) for rel in CLIENT_PLUGIN_FILES]
    _write_zip(out_path, entries)


def _build_bridge_plugin(bridge_dir: Path, out_path: Path) -> None:
    entries = [
        (f"gismap_bridge/{rel}", (bridge_dir / rel).read_bytes())
        for rel in BRIDGE_PLUGIN_FILES
    ]
    _write_zip(out_path, entries)


# ---------------------------------------------------------------------------
# Checksums + manifest
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _archive_entries(artifact_path: Path) -> list[str]:
    if artifact_path.suffix == ".whl" or artifact_path.suffix == ".zip":
        with zipfile.ZipFile(artifact_path) as archive:
            return archive.namelist()
    if artifact_path.name.endswith(".tar.gz"):
        with tarfile.open(artifact_path, "r:gz") as archive:
            return [member.name for member in archive.getmembers() if member.isfile()]
    raise ReleaseError(f"Unknown archive type: {artifact_path.name}")


def write_manifest_and_checksums(
    out_dir: Path, versions: dict[str, Any], artifacts: dict[str, Path]
) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schema": "gismap-phase12-manifest/1",
        "generated_by": "scripts/phase12_release.py",
        "versions": {
            "gismap_mcp": versions["gismap_mcp"],
            "client_plugin": versions["client_plugin"],
            "desktop_bridge": versions["desktop_bridge"],
        },
        "mcp_tool_count": MCP_TOOL_COUNT,
        "allowlist": {
            "package_modules": len(PACKAGE_MODULES),
            "package_data": len(PACKAGE_DATA),
            "client_plugin_files": len(CLIENT_PLUGIN_FILES),
            "desktop_bridge_files": len(BRIDGE_PLUGIN_FILES),
        },
        "artifacts": {},
    }
    checksum_lines: list[str] = []
    for kind, path in sorted(artifacts.items()):
        sha = _sha256_file(path)
        entries = _archive_entries(path)
        manifest["artifacts"][kind] = {
            "file": path.name,
            "sha256": sha,
            "size": path.stat().st_size,
            "entries": len(entries),
        }
        checksum_lines.append(f"{sha}  {path.name}")

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "SHA256SUMS").write_text(
        "\n".join(checksum_lines) + "\n", encoding="utf-8"
    )
    return manifest


# ---------------------------------------------------------------------------
# Build + validate orchestration
# ---------------------------------------------------------------------------


def build_release(root: Path, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)

    # Never clear output automatically: this folder can contain user data.
    # Rebuild only when it is empty or contains artifacts from this builder.
    existing = {p.name for p in out_dir.iterdir()}
    if existing:
        versions_for_names = load_versions(root)
        project_for_names = versions_for_names["project"]
        allowed_output_names = {
            "SHA256SUMS", "manifest.json",
            _wheel_filename(project_for_names), _sdist_filename(project_for_names),
            f"gismap-client-plugin-{versions_for_names['client_plugin']}.zip",
            f"gismap-desktop-bridge-{versions_for_names['desktop_bridge']}.zip",
        }
        unexpected = sorted(existing - allowed_output_names)
        if unexpected:
            raise ReleaseError(
                f"Refusing to overwrite non-release output files in {out_dir}: "
                f"{unexpected}"
            )

    versions = load_versions(root)
    project = versions["project"]
    src_root = root / "src"
    plugin_dir = root / "plugin"
    bridge_dir = root / "qgis_desktop_plugin" / "gismap_bridge"
    readme_path = root / project["readme"]

    # Allowlist gates (missing assets / unknown files fail here).
    check_allowlist(src_root, PACKAGE_MODULES + PACKAGE_DATA, "package")
    check_allowlist(plugin_dir, CLIENT_PLUGIN_FILES, "client plugin")
    check_allowlist(bridge_dir, BRIDGE_PLUGIN_FILES, "desktop bridge")
    if not readme_path.is_file():
        raise ReleaseError(f"Missing readme asset: {readme_path}")
    if not (root / "pyproject.toml").is_file():
        raise ReleaseError("Missing pyproject.toml")
    readme_text = readme_path.read_text(encoding="utf-8")

    wheel = out_dir / _wheel_filename(project)
    sdist = out_dir / _sdist_filename(project)
    client_zip = out_dir / f"gismap-client-plugin-{versions['client_plugin']}.zip"
    bridge_zip = out_dir / f"gismap-desktop-bridge-{versions['desktop_bridge']}.zip"

    _build_wheel(project, src_root, readme_text, wheel)
    _build_sdist(project, root, src_root, readme_path, readme_text, sdist)
    _build_client_plugin(plugin_dir, client_zip)
    _build_bridge_plugin(bridge_dir, bridge_zip)

    artifacts = {
        "wheel": wheel,
        "sdist": sdist,
        "client_plugin": client_zip,
        "desktop_bridge": bridge_zip,
    }
    manifest = write_manifest_and_checksums(out_dir, versions, artifacts)
    validate_archives(
        root, out_dir
    )  # fail the build if the output is not self-consistent
    return manifest


def _assert_no_artifacts(names: list[str], label: str) -> None:
    bad = sorted({n for n in names if is_machine_artifact(n)})
    if bad:
        raise ReleaseError(f"{label}: archive contains machine artifacts: {bad}")


def validate_archives(root: Path, out_dir: Path) -> dict[str, Any]:
    versions = load_versions(root)
    project = versions["project"]
    wheel_name = _wheel_filename(project)
    sdist_name = _sdist_filename(project)
    wheel = out_dir / wheel_name
    sdist = out_dir / sdist_name
    client_zip = out_dir / f"gismap-client-plugin-{versions['client_plugin']}.zip"
    bridge_zip = out_dir / f"gismap-desktop-bridge-{versions['desktop_bridge']}.zip"

    for artifact in (wheel, sdist, client_zip, bridge_zip):
        if not artifact.is_file():
            raise ReleaseError(f"Missing artifact: {artifact.name}")

    dist_info = _dist_info_name(project)
    report: dict[str, Any] = {}

    # -- wheel ------------------------------------------------------------
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        _assert_no_artifacts(names, "wheel")
        required = set(PACKAGE_MODULES) | set(PACKAGE_DATA)
        missing = sorted(required - set(names))
        if missing:
            raise ReleaseError(f"Wheel missing files: {missing}")
        expected_wheel = required | {
            f"{dist_info}/METADATA", f"{dist_info}/WHEEL",
            f"{dist_info}/RECORD", f"{dist_info}/entry_points.txt",
            f"{dist_info}/top_level.txt",
        }
        extra = sorted(set(names) - expected_wheel)
        if extra:
            raise ReleaseError(f"Wheel contains files outside the allowlist: {extra}")
        for needed in (
            f"{dist_info}/METADATA",
            f"{dist_info}/WHEEL",
            f"{dist_info}/RECORD",
            f"{dist_info}/entry_points.txt",
            f"{dist_info}/top_level.txt",
        ):
            if needed not in names:
                raise ReleaseError(f"Wheel missing {needed}")
        metadata = archive.read(f"{dist_info}/METADATA").decode("utf-8")
        if f"Version: {project['version']}" not in metadata:
            raise ReleaseError("Wheel METADATA version does not match pyproject.toml")
        # Verify RECORD hashes/sizes exactly.
        record_lines = archive.read(f"{dist_info}/RECORD").decode("utf-8").splitlines()
        record_map = {}
        for line in record_lines:
            if not line.strip():
                continue
            path, _, rest = line.rpartition(",")
            if not rest:
                continue
            record_map[path] = line
        for entry in record_lines:
            if not entry or entry.endswith("RECORD,,"):
                continue
            path, _hash_part, size_part = entry.split(",")
            data = archive.read(path)
            if _record_entry(path, data) != entry:
                raise ReleaseError(f"Wheel RECORD hash mismatch for {path}")
            if int(size_part) != len(data):
                raise ReleaseError(f"Wheel RECORD size mismatch for {path}")
        report["wheel"] = {"files": len(names), "ok": True}

    # -- sdist ------------------------------------------------------------
    with tarfile.open(sdist, "r:gz") as archive:
        names = [m.name for m in archive.getmembers() if m.isfile()]
        _assert_no_artifacts(names, "sdist")
        prefix = f"{project['name']}-{project['version']}/"
        expected_sdist = {
            f"{prefix}PKG-INFO", f"{prefix}pyproject.toml",
            f"{prefix}{project['readme']}",
            *(f"{prefix}src/{rel}" for rel in PACKAGE_MODULES + PACKAGE_DATA),
        }
        if set(names) != expected_sdist:
            raise ReleaseError(
                "sdist file set differs from allowlist; "
                f"missing={sorted(expected_sdist - set(names))}, "
                f"extra={sorted(set(names) - expected_sdist)}"
            )
        for required_suffix in ("pyproject.toml", "PKG-INFO", project["readme"]):
            if f"{prefix}{required_suffix}" not in names:
                raise ReleaseError(f"sdist missing {required_suffix}")
        for rel in PACKAGE_MODULES + PACKAGE_DATA:
            if f"{prefix}src/{rel}" not in names:
                raise ReleaseError(f"sdist missing src/{rel}")
        report["sdist"] = {"files": len(names), "ok": True}

    # -- client plugin ----------------------------------------------------
    with zipfile.ZipFile(client_zip) as archive:
        names = archive.namelist()
        _assert_no_artifacts(names, "client plugin")
        if "plugin.json" not in names or "mcp_config.json" not in names:
            raise ReleaseError(
                "client plugin zip must have plugin.json + mcp_config.json at root"
            )
        missing = sorted(set(CLIENT_PLUGIN_FILES) - set(names))
        if missing:
            raise ReleaseError(f"client plugin zip missing: {missing}")
        if set(names) != set(CLIENT_PLUGIN_FILES):
            raise ReleaseError(
                f"client plugin contains files outside the allowlist: "
                f"{sorted(set(names) - set(CLIENT_PLUGIN_FILES))}"
            )
        report["client_plugin"] = {"files": len(names), "ok": True}

    # -- desktop bridge ---------------------------------------------------
    with zipfile.ZipFile(bridge_zip) as archive:
        names = archive.namelist()
        _assert_no_artifacts(names, "desktop bridge")
        if any(not n.startswith("gismap_bridge/") for n in names):
            raise ReleaseError(
                "desktop bridge zip must contain a single gismap_bridge/ root"
            )
        expected = {f"gismap_bridge/{rel}" for rel in BRIDGE_PLUGIN_FILES}
        missing = sorted(expected - set(names))
        if missing:
            raise ReleaseError(f"desktop bridge zip missing: {missing}")
        if set(names) != expected:
            raise ReleaseError(
                f"desktop bridge contains files outside the allowlist: "
                f"{sorted(set(names) - expected)}"
            )
        if "gismap_bridge/metadata.txt" not in names:
            raise ReleaseError("desktop bridge zip missing metadata.txt")
        report["desktop_bridge"] = {"files": len(names), "ok": True}

    # -- checksums + manifest --------------------------------------------
    sums = (out_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    sum_map = {}
    for line in sums:
        sha, _, name = line.partition("  ")
        if name:
            sum_map[name] = sha
    for artifact in (wheel, sdist, client_zip, bridge_zip):
        if sum_map.get(artifact.name) != _sha256_file(artifact):
            raise ReleaseError(f"SHA256SUMS mismatch for {artifact.name}")
    if set(sum_map) != {p.name for p in (wheel, sdist, client_zip, bridge_zip)}:
        raise ReleaseError("SHA256SUMS must contain exactly the four release archives")

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest["versions"]["gismap_mcp"] != project["version"]:
        raise ReleaseError("manifest version does not match pyproject.toml")
    if manifest["versions"] != {
        "gismap_mcp": versions["gismap_mcp"],
        "client_plugin": versions["client_plugin"],
        "desktop_bridge": versions["desktop_bridge"],
    }:
        raise ReleaseError("manifest package versions do not match source metadata")
    if manifest["mcp_tool_count"] != MCP_TOOL_COUNT:
        raise ReleaseError(f"manifest mcp_tool_count must be {MCP_TOOL_COUNT}")
    if set(manifest["artifacts"]) != {
        "wheel", "sdist", "client_plugin", "desktop_bridge"
    }:
        raise ReleaseError("manifest must describe exactly four release archives")
    report["checksums"] = {"ok": True, "count": len(sum_map)}
    report["manifest"] = {"ok": True, "artifacts": len(manifest["artifacts"])}
    return report


# ---------------------------------------------------------------------------
# MCP stdio probe (real initialize / tools/list / check_qgis_environment)
# ---------------------------------------------------------------------------

MCP_PROTOCOL_VERSION = "2025-03-26"


class _LineReader:
    def __init__(self, stream: Any) -> None:
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self._thread.start()

    def _drain(self, stream: Any) -> None:
        for line in iter(stream.readline, b""):
            self._queue.put(line)
        self._queue.put(None)

    def read(self, timeout: float) -> bytes:
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("timed out waiting for MCP server output") from exc
        if item is None:
            raise EOFError("MCP server closed stdout")
        return item


def _send_rpc(
    proc: Any,
    reader: _LineReader,
    request_id: int,
    method: str,
    params: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"timed out waiting for MCP response to {method}")
        raw = reader.read(remaining)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if payload.get("id") == request_id:
            if payload.get("error"):
                raise ReleaseError(f"MCP {method} returned error: {payload['error']}")
            return payload
        if payload.get("id") is None and payload.get("error"):
            raise ReleaseError(
                f"MCP returned an un-requested error: {payload['error']}"
            )


def _tool_call_text(result: dict[str, Any]) -> str:
    content = (result.get("result") or {}).get("content") or []
    parts = []
    for block in content:
        if block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def probe_mcp_stdio(
    argv: list[str],
    *,
    init_timeout: float = 60.0,
    tools_timeout: float = 60.0,
    call_timeout: float = 240.0,
) -> dict[str, Any]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    stderr_fd, stderr_path = tempfile.mkstemp(
        prefix="gismap-mcp-stderr-", suffix=".log"
    )
    stderr_file = os.fdopen(stderr_fd, "wb")
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            env=env,
        )
        reader = _LineReader(proc.stdout)
        init = _send_rpc(
            proc,
            reader,
            1,
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "gismap-phase12-verify", "version": "0.0.0"},
            },
            init_timeout,
        )
        server_info = (init.get("result") or {}).get("serverInfo") or {}
        protocol = (init.get("result") or {}).get("protocolVersion")

        # notifications/initialized (no id, no response).
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n')
        proc.stdin.flush()

        tools_result = _send_rpc(proc, reader, 2, "tools/list", {}, tools_timeout)
        tools = (tools_result.get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools}
        if len(tools) != MCP_TOOL_COUNT or names != EXPECTED_TOOLS:
            raise ReleaseError(
                f"Installed wheel exposes {len(tools)} tools, expected exactly "
                f"{MCP_TOOL_COUNT} named {sorted(EXPECTED_TOOLS)}; got {sorted(names)}"
            )

        call_result = _send_rpc(
            proc, reader, 3, "tools/call",
            {"name": "check_qgis_environment", "arguments": {}},
            call_timeout,
        )
        call_text = _tool_call_text(call_result)
        try:
            env_payload = json.loads(call_text)
        except json.JSONDecodeError:
            env_payload = {"raw": call_text}
        is_error = bool((call_result.get("result") or {}).get("isError"))

        return {
            "serverInfo": server_info,
            "protocolVersion": protocol,
            "tool_count": len(tools),
            "check_qgis_environment": env_payload,
            "is_error": is_error,
            "stderr_path": stderr_path,
        }
    finally:
        stderr_file.close()
        try:
            if "proc" in locals() and proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Clean-venv install verification (no source path leakage)
# ---------------------------------------------------------------------------

_IMPORT_PROBE = r"""
import json, sys
from importlib.metadata import version
from pathlib import Path
import gismap_mcp
import gismap_mcp.paths as p

if version("gismap-mcp") != gismap_mcp.__version__:
    raise RuntimeError("Installed distribution and module versions disagree")

def under(prefix, path):
    try:
        return Path(path).resolve().is_relative_to(Path(prefix).resolve())
    except AttributeError:
        return str(Path(prefix).resolve()) in str(Path(path).resolve())

assert under(sys.prefix, gismap_mcp.__file__), (sys.prefix, gismap_mcp.__file__)
assert under(sys.prefix, p.PACKAGE_ROOT), (sys.prefix, p.PACKAGE_ROOT)
assert (p.PACKAGE_ROOT / "templates" / "palettes.json").is_file(), p.PACKAGE_ROOT
assert (p.PACKAGE_ROOT / "templates" / "layout_presets.json").is_file()
assert (p.PACKAGE_ROOT / "templates" / "crs_zones.json").is_file()
assert (p.PACKAGE_ROOT / "qgis_worker" / "runner.py").is_file()
from gismap_mcp.server import create_server
tools = create_server()._tool_manager.list_tools()
assert len(tools) == 17, len(tools)
print(json.dumps({
    "module": str(gismap_mcp.__file__),
    "package_root": str(p.PACKAGE_ROOT),
    "tools": len(tools),
    "version": gismap_mcp.__version__,
}))
"""


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _venv_bin_dir(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts"
    return venv_dir / "bin"


def verify_install(
    root: Path, out_dir: Path, venv_dir: Path | None = None, *, keep_venv: bool = False
) -> dict[str, Any]:
    versions = load_versions(root)
    wheel = out_dir / _wheel_filename(versions["project"])
    sdist = out_dir / _sdist_filename(versions["project"])
    if not wheel.is_file():
        raise ReleaseError(f"Build the wheel first: {wheel} not found")
    if not sdist.is_file():
        raise ReleaseError(f"Build the source distribution first: {sdist} not found")

    cleanup = venv_dir is None
    if venv_dir is None:
        venv_dir = Path(tempfile.mkdtemp(prefix="gismap-phase12-venv-"))
    venv_dir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(c) for c in cmd],
            check=False,
            env=env,
            text=True,
            capture_output=True,
            **kwargs,
        )
        if result.returncode != 0:
            raise ReleaseError(
                f"Command failed ({' '.join(map(str, cmd))}):\n{result.stdout}"
                f"\n{result.stderr}"
            )
        return result

    python = _venv_python(venv_dir)
    if not python.is_file():
        run([sys.executable, "-m", "venv", str(venv_dir)])

    run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--quiet",
            str(wheel),
        ]
    )

    import_probe = run([str(python), "-c", _IMPORT_PROBE], timeout=180)
    import_info = json.loads(import_probe.stdout.strip().splitlines()[-1])
    if import_info["version"] != versions["gismap_mcp"]:
        raise ReleaseError(
            f"Installed wheel version {import_info['version']!r} does not match "
            f"expected {versions['gismap_mcp']!r}"
        )

    entrypoint = shutil.which("gismap-mcp", path=str(_venv_bin_dir(venv_dir)))
    if entrypoint:
        probe = probe_mcp_stdio([entrypoint])
    else:
        # Fall back to launching the module through the venv interpreter.
        entrypoint = f"{python} -m gismap_mcp.server"
        probe = probe_mcp_stdio([str(python), "-m", "gismap_mcp.server"])

    # Exercise the sdist through pip's normal PEP 517 build path in its own
    # disposable environment. This catches missing source files and metadata
    # issues that cannot be detected by merely listing tar members.
    sdist_venv = Path(tempfile.mkdtemp(prefix="gismap-phase12-sdist-venv-"))
    sdist_python = _venv_python(sdist_venv)
    run([sys.executable, "-m", "venv", str(sdist_venv)])
    run([
        str(sdist_python), "-m", "pip", "install", "--disable-pip-version-check",
        "--quiet", str(sdist),
    ], timeout=600)
    sdist_import_probe = run([str(sdist_python), "-c", _IMPORT_PROBE], timeout=180)
    sdist_import_info = json.loads(sdist_import_probe.stdout.strip().splitlines()[-1])
    if sdist_import_info["version"] != versions["gismap_mcp"]:
        raise ReleaseError(
            f"Installed sdist version {sdist_import_info['version']!r} does not match "
            f"expected {versions['gismap_mcp']!r}"
        )
    sdist_probe = probe_mcp_stdio([str(sdist_python), "-m", "gismap_mcp.server"])
    if keep_venv:
        sdist_venv_report = str(sdist_venv)
    else:
        shutil.rmtree(sdist_venv, ignore_errors=True)
        sdist_venv_report = "(temporary; removed)"

    report = {
        "venv_dir": str(venv_dir),
        "import": import_info,
        "sdist_venv_dir": sdist_venv_report,
        "sdist_import": sdist_import_info,
        "sdist_mcp": sdist_probe,
        "entrypoint": entrypoint,
        "mcp": probe,
    }
    if cleanup and not keep_venv:
        shutil.rmtree(venv_dir, ignore_errors=True)
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GISMap Phase 12 release tooling")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", type=Path, default=ROOT, help="repository root")
    common.add_argument(
        "--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="output directory"
    )
    common.add_argument(
        "--venv-dir", type=Path, default=None, help="reuse this venv for verify"
    )
    common.add_argument("--keep-venv", action="store_true", help="keep the verify venv")

    sub = parser.add_subparsers(dest="command")
    for name in ("build", "validate", "verify", "clean"):
        sub.add_parser(name, parents=[common], help=f"{name} the release artifacts")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    command = args.command or "build"
    out_dir = args.out_dir

    if command == "clean":
        if out_dir.exists():
            shutil.rmtree(out_dir)
        print(f"Removed {out_dir}")
        return 0

    if command == "build":
        manifest = build_release(args.root, out_dir)
        print(f"Built {len(manifest['artifacts'])} artifacts into {out_dir}:")
        for kind, info in sorted(manifest["artifacts"].items()):
            print(
                f"  {kind:14s} {info['file']}  ({info['size']} bytes, sha256 "
                f"{info['sha256'][:16]}...)"
            )
        print(f"Versions: {manifest['versions']}")
        print(f"Manifest: {out_dir / 'manifest.json'}")
        print(f"Checksums: {out_dir / 'SHA256SUMS'}")
        return 0

    if command == "validate":
        report = validate_archives(args.root, out_dir)
        print(
            f"Validated artifacts in {out_dir}: "
            f"{json.dumps(report, ensure_ascii=False, indent=2)}"
        )
        return 0

    if command == "verify":
        report = verify_install(
            args.root, out_dir, args.venv_dir, keep_venv=args.keep_venv
        )
        env_payload = report["mcp"]["check_qgis_environment"]
        print("Clean-venv install + MCP stdio handshake:")
        print(f"  venv: {report['venv_dir']}")
        print(f"  module: {report['import']['module']}")
        print(f"  sdist module: {report['sdist_import']['module']}")
        print(f"  sdist stdio tools: {report['sdist_mcp']['tool_count']}")
        sdist_env = report["sdist_mcp"]["check_qgis_environment"]
        print(f"  sdist environment: {json.dumps(sdist_env, ensure_ascii=False)}")
        print(f"  package_root: {report['import']['package_root']}")
        print(f"  sdist package_root: {report['sdist_import']['package_root']}")
        print(
            f"  tools: {report['import']['tools']} in-process / "
            f"{report['mcp']['tool_count']} over stdio"
        )
        print(f"  serverInfo: {report['mcp']['serverInfo']}")
        print(f"  protocolVersion: {report['mcp']['protocolVersion']}")
        print(
            f"  check_qgis_environment: {json.dumps(env_payload, ensure_ascii=False)}"
        )
        return 0

    raise ReleaseError(f"Unknown command: {command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReleaseError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
