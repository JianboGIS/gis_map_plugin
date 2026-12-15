"""Post-install MCP stdio smoke verification for GISMap 0.9.0 smart mapping.

Drives an installed ``gismap-mcp.exe`` strictly as an external subprocess via
JSON-RPC over stdio from a clean working directory (never importing ``gismap_mcp``
in-process).  Synthesizes a 12-polygon offline GeoJSON and verifies:
  1. ``initialize`` & ``tools/list`` (17 tools, exact expected names)
  2. ``check_qgis_environment``
  3. ``search_qgis_algorithms`` with Chinese slope query (``坡度``)
  4. ``inspect_layer`` with ``sample_limit=0`` (``field_profile`` / suggestions)
  5. ``style_layer`` using the predicted style -> valid ``.qml``
  6. ``create_map_layout`` with ``recipe="auto"`` targeting ``pop_density``
  7. ``export_map`` -> non-empty PNG + PDF
  8. Input GeoJSON SHA-256 immutability & full JSON evidence report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

if __package__:
    from . import phase12_release as rpc
else:
    import phase12_release as rpc

REPO_ROOT = Path(__file__).resolve().parents[1]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _synthesize_geojson(target: Path) -> dict[str, Any]:
    """Create a 12-polygon EPSG:4526 GeoJSON covering edge-case field roles."""
    features: list[dict[str, Any]] = []
    densities = [
        120.5, 185.0, 240.3, 310.8, 395.2, 460.0,
        520.4, 610.9, 705.1, 790.6, 880.2, 965.4,
    ]
    base_x, base_y, cell = 38500000.0, 3120000.0, 1000.0
    for idx in range(12):
        col, row = idx % 4, idx // 4
        x0, y0 = base_x + col * cell, base_y + row * cell
        x1, y1 = x0 + cell * 0.9, y0 + cell * 0.9
        ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "OBJECTID": idx + 1,
                    "adcode": 430101 + idx,
                    "const_val": 100,
                    "num_txt": f"{(idx + 1) * 10:04d}",
                    "pop_density": densities[idx],
                    "name": f"样本单元{idx + 1:02d}",
                },
                "geometry": {"type": "Polygon", "coordinates": [ring]},
            }
        )
    payload = {
        "type": "FeatureCollection",
        "name": "smart_smoke_polygons",
        "crs": {
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:EPSG::4526"},
        },
        "features": features,
    }
    _write_json(target, payload)
    return {
        "path": str(target),
        "feature_count": len(features),
        "crs": "EPSG:4526",
        "sha256_before": _sha256(target),
    }


def _clean_env(qgis_root: Path, exe_path: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTHON", "GISMAP_", "PIP_", "VIRTUAL_ENV"))
    }
    repo_resolved = REPO_ROOT.resolve()
    exe_dir = str(exe_path.resolve().parent)
    kept_path = [
        p
        for p in env.get("PATH", "").split(os.pathsep)
        if p and not Path(p).resolve().is_relative_to(repo_resolved)
    ]
    if exe_dir not in kept_path:
        kept_path.insert(0, exe_dir)
    env["PATH"] = os.pathsep.join(kept_path)
    env.update(
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        GISMAP_BACKEND="headless",
        GISMAP_QGIS_ROOT=str(qgis_root.resolve()),
        QT_QPA_PLATFORM="offscreen",
    )
    return env


class _McpStdioClient:
    """Thin JSON-RPC stdio client driving an external gismap-mcp executable."""

    def __init__(
        self, exe: Path, cwd: Path, env: dict[str, str], stderr_path: Path
    ) -> None:
        self._exe = exe
        self._cwd = cwd
        self._env = env
        self._stderr_path = stderr_path
        self._stderr_handle: Any = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: rpc._LineReader | None = None
        self._req_id = 0

    def __enter__(self) -> _McpStdioClient:
        self._stderr_path.parent.mkdir(parents=True, exist_ok=True)
        self._stderr_handle = self._stderr_path.open("wb")
        self._proc = subprocess.Popen(
            [str(self._exe)],
            cwd=str(self._cwd),
            env=self._env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_handle,
        )
        self._reader = rpc._LineReader(self._proc.stdout)
        return self

    def __exit__(self, *_exc: Any) -> None:
        try:
            if self._proc is not None and self._proc.poll() is None:
                if self._proc.stdin is not None:
                    self._proc.stdin.close()
                try:
                    self._proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
        finally:
            if self._stderr_handle is not None:
                self._stderr_handle.close()

    def request(
        self, method: str, params: dict[str, Any], timeout: float = 180.0
    ) -> dict[str, Any]:
        assert self._proc is not None and self._reader is not None
        self._req_id += 1
        return rpc._send_rpc(
            self._proc, self._reader, self._req_id, method, params, timeout
        )

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        raw = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(raw)
        self._proc.stdin.flush()

    def call_tool(
        self, name: str, arguments: dict[str, Any], timeout: float = 240.0
    ) -> dict[str, Any]:
        raw = self.request(
            "tools/call", {"name": name, "arguments": arguments}, timeout=timeout
        )
        result = raw.get("result") or {}
        text = rpc._tool_call_text(raw)
        payload = json.loads(text) if text else {}
        if result.get("isError") or not payload.get("ok"):
            err = json.dumps(payload, ensure_ascii=False)
            raise RuntimeError(f"Tool {name} failed: {err}")
        return payload


def _verify_inspect_payload(inspect_res: dict[str, Any]) -> dict[str, Any]:
    samples = inspect_res.get("sample_rows")
    _require(samples == [], f"Expected empty sample_rows: {samples}")
    prof = inspect_res.get("field_profile") or {}
    fields = {
        f["name"]: f for f in prof.get("fields") or [] if isinstance(f, dict)
    }
    expected = {
        "OBJECTID": ("identifier", False),
        "adcode": ("code", False),
        "const_val": ("constant", False),
        "num_txt": ("numeric_text", False),
        "pop_density": ("density", True),
    }
    for fname, (role, eligible) in expected.items():
        _require(fname in fields, f"Missing field {fname} in field_profile")
        got_role = fields[fname].get("role")
        _require(got_role == role, f"{fname} role={got_role} != {role}")
        _require(
            bool(fields[fname].get("eligible")) is eligible,
            f"{fname} eligible mismatch",
        )

    sugg = inspect_res.get("style_suggestions") or {}
    rec_names = [r.get("field") for r in sugg.get("recommended_fields") or []]
    _require(
        "pop_density" in rec_names,
        f"pop_density missing from recommended_fields: {rec_names}",
    )
    styles = sugg.get("styles") or []
    _require(bool(styles), "style_suggestions.styles is empty")
    chosen = next(
        (s for s in styles if (s.get("style") or {}).get("field") == "pop_density"),
        styles[0],
    )
    _require(
        (chosen.get("style") or {}).get("field") == "pop_density",
        f"Top predicted style does not target pop_density: {chosen}",
    )
    return {
        "scan": prof.get("scan"),
        "rows_scanned": prof.get("rows_scanned"),
        "roles": {k: fields[k]["role"] for k in expected},
        "recommended_fields": rec_names,
        "ignored_fields": [
            x.get("field") for x in sugg.get("ignored_fields") or []
        ],
        "chosen_style": chosen["style"],
    }


def _verify_outputs(
    qml_path: Path, qgz_path: Path, export_res: dict[str, Any]
) -> dict[str, Any]:
    _require(
        qml_path.is_file() and qml_path.stat().st_size > 0,
        f"Missing QML: {qml_path}",
    )
    ET.fromstring(qml_path.read_text(encoding="utf-8"))
    _require(
        qgz_path.is_file() and qgz_path.stat().st_size > 0,
        f"Missing QGZ: {qgz_path}",
    )
    exports = export_res.get("exports") or []
    by_fmt = {
        str(e.get("format", "")).lower(): Path(e["path"])
        for e in exports
        if e.get("path")
    }
    for fmt in ("png", "pdf"):
        _require(fmt in by_fmt, f"Missing {fmt} export in {exports}")
        p = by_fmt[fmt]
        _require(p.is_file() and p.stat().st_size > 0, f"Empty {fmt}: {p}")
    return {
        "qml_path": str(qml_path),
        "qml_bytes": qml_path.stat().st_size,
        "qgz_path": str(qgz_path),
        "qgz_bytes": qgz_path.stat().st_size,
        "exports": {
            fmt: {"path": str(p), "bytes": p.stat().st_size}
            for fmt, p in by_fmt.items()
        },
    }


def _handshake_and_tools(client: _McpStdioClient) -> tuple[dict[str, Any], list[str]]:
    init = client.request(
        "initialize",
        {
            "protocolVersion": rpc.MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "smart-mapping-smoke", "version": "0.9.0"},
        },
    )
    init_res = init.get("result") or {}
    _require(
        init_res.get("protocolVersion") == rpc.MCP_PROTOCOL_VERSION,
        f"Unexpected protocolVersion: {init_res}",
    )
    client.notify("notifications/initialized")
    tools_res = client.request("tools/list", {}).get("result") or {}
    tools = tools_res.get("tools") or []
    names = sorted(t.get("name") for t in tools if isinstance(t, dict))
    _require(
        len(tools) == rpc.MCP_TOOL_COUNT and set(names) == rpc.EXPECTED_TOOLS,
        f"Expected {rpc.MCP_TOOL_COUNT} tools, got {len(tools)}: {names}",
    )
    return init_res, names


def _execute_mcp_session(
    exe_abs: Path,
    cwd_path: Path,
    env: dict[str, str],
    stderr_path: Path,
    geojson_path: Path,
    qml_path: Path,
    qgz_path: Path,
    exports_dir: Path,
) -> dict[str, Any]:
    with _McpStdioClient(exe_abs, cwd_path, env, stderr_path) as client:
        init_res, names = _handshake_and_tools(client)
        env_res = client.call_tool("check_qgis_environment", {})
        alg_count = env_res.get("processing_algorithm_count")
        _require(
            type(alg_count) is int and alg_count > 0,
            f"Expected positive processing_algorithm_count, got {alg_count!r}",
        )
        slope_res = client.call_tool(
            "search_qgis_algorithms", {"keyword": "坡度", "limit": 10}
        )
        algs = slope_res.get("algorithms") or []
        top3_ids = [
            str(a.get("id", "")).lower() for a in algs[:3] if isinstance(a, dict)
        ]
        _require(
            "native:slope" in top3_ids or "gdal:slope" in top3_ids,
            f"Expected native:slope or gdal:slope in top 3 slope results: {top3_ids}",
        )
        req_text = "按 pop_density 制作人口密度分级设色专题图"
        inspect_res = client.call_tool(
            "inspect_layer",
            {"path": str(geojson_path), "sample_limit": 0, "request": req_text},
        )
        inspect_summary = _verify_inspect_payload(inspect_res)
        style_res = client.call_tool(
            "style_layer",
            {
                "input_path": str(geojson_path),
                "style": inspect_summary["chosen_style"],
                "style_path": str(qml_path),
            },
        )
        layout_res = client.call_tool(
            "create_map_layout",
            {
                "layers": [str(geojson_path)],
                "project_path": str(qgz_path),
                "recipe": {"name": "auto", "request": req_text},
                "title": "人口密度专题图",
            },
        )
        match = layout_res.get("match") or {}
        _require(
            (match.get("recipe") or {}).get("field") == "pop_density"
            or (match.get("style") or {}).get("field") == "pop_density",
            f"create_map_layout match did not target pop_density: {match}",
        )
        export_res = client.call_tool(
            "export_map",
            {
                "project_path": str(qgz_path),
                "formats": ["png", "pdf"],
                "dpi": 300,
                "output_dir": str(exports_dir),
            },
        )
    return {
        "init_res": init_res,
        "names": names,
        "env_res": env_res,
        "slope_res": slope_res,
        "algs": algs,
        "inspect_summary": inspect_summary,
        "style_res": style_res,
        "layout_res": layout_res,
        "match": match,
        "export_res": export_res,
    }


def run_smoke(exe: Path, out: Path, qgis_root: Path) -> dict[str, Any]:
    """Run full post-install MCP stdio smoke verification and write report JSON."""
    t0 = time.monotonic()
    exe_abs = exe.expanduser().resolve()
    out_abs = out.expanduser().resolve()
    qgis_abs = qgis_root.expanduser().resolve()
    _require(exe_abs.is_file(), f"--exe does not exist: {exe_abs}")
    _require(qgis_abs.is_dir(), f"--qgis does not exist: {qgis_abs}")
    if out_abs.exists():
        _require(out_abs.is_dir(), f"--out exists and is not a directory: {out_abs}")
        _require(
            not any(out_abs.iterdir()),
            f"--out must be empty or non-existent to avoid overwriting evidence: "
            f"{out_abs}",
        )
    out_abs.mkdir(parents=True, exist_ok=True)

    geojson_path = out_abs / "input" / "smart_smoke_polygons.geojson"
    input_meta = _synthesize_geojson(geojson_path)
    qml_path = out_abs / "artifacts" / "pop_density.qml"
    qgz_path = out_abs / "artifacts" / "pop_density.qgz"
    exports_dir = out_abs / "exports"
    stderr_path = out_abs / "mcp_stderr.log"

    env = _clean_env(qgis_abs, exe_abs)
    with tempfile.TemporaryDirectory(prefix="gismap-smart-smoke-") as clean_cwd:
        cwd_path = Path(clean_cwd).resolve()
        _require(
            not cwd_path.is_relative_to(REPO_ROOT.resolve()),
            f"Unsafe cwd: {cwd_path}",
        )
        sess = _execute_mcp_session(
            exe_abs,
            cwd_path,
            env,
            stderr_path,
            geojson_path,
            qml_path,
            qgz_path,
            exports_dir,
        )

    sha_after = _sha256(geojson_path)
    _require(sha_after == input_meta["sha256_before"], "Input GeoJSON was modified!")
    artifact_summary = _verify_outputs(qml_path, qgz_path, sess["export_res"])
    style_res = sess["style_res"]
    server_info = sess["init_res"].get("serverInfo") or {}
    report = {
        "ok": True,
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "exe": str(exe_abs),
        "qgis_root": str(qgis_abs),
        "out_dir": str(out_abs),
        "protocol_version": sess["init_res"].get("protocolVersion"),
        "server_info": server_info,
        "server_info_note": (
            "server_info.version reflects the MCP framework/SDK version "
            "(not the gismap-mcp release package version)."
        ),
        "tool_count": len(sess["names"]),
        "tool_names": sess["names"],
        "environment": {
            "qgis_version": sess["env_res"].get("qgis_version"),
            "processing_algorithm_count": sess["env_res"].get(
                "processing_algorithm_count"
            ),
            "processing_providers": sess["env_res"].get("processing_providers"),
        },
        "slope_search": {
            "count": len(sess["algs"]),
            "top_ids": [a.get("id") for a in sess["algs"][:5]],
            "guidance": sess["slope_res"].get("search_guidance"),
        },
        "inspect": sess["inspect_summary"],
        "style_layer": {
            "style_path": style_res.get("qml_path")
            or style_res.get("style_path")
            or str(qml_path),
        },
        "create_map_layout": {
            "project_path": sess["layout_res"].get("project_path"),
            "match": sess["match"],
        },
        "artifacts": artifact_summary,
        "input_integrity": {
            "path": str(geojson_path),
            "sha256_before": input_meta["sha256_before"],
            "sha256_after": sha_after,
            "unchanged": True,
        },
        "stderr_log": str(stderr_path),
    }
    _write_json(out_abs / "smart_mapping_smoke_report.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post-install MCP smoke check")
    parser.add_argument("--exe", type=Path, required=True, help="gismap-mcp.exe path")
    parser.add_argument("--out", type=Path, required=True, help="Output evidence dir")
    parser.add_argument("--qgis", type=Path, required=True, help="Local QGIS root dir")
    args = parser.parse_args(argv)
    report = run_smoke(args.exe, args.out, args.qgis)
    report_path = str(args.out.resolve() / "smart_mapping_smoke_report.json")
    print(json.dumps({"ok": report["ok"], "report": report_path}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
