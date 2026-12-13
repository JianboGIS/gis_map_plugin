"""Phase 12 productization case library.

Run three reproducible, synthetic-data examples through the **public** MCP tool
surface (never by importing worker internals):

1. ``env``      - environment diagnosis plus a read-only audit of the MCP client
                  configuration files found on this machine.
2. ``plan``     - Chinese-intent analysis planning with ``gismap:analysis``
                  (``execute=false``, zero writes).
3. ``analysis`` - real execution, delivery QA, Chinese report and audit JSON.
4. ``batch``    - five-panel paper series split into two ordered pages, rendered
                  as real QGIS layouts with PNG/PDF/``.qgz``/``.qpt`` outputs.

All fixtures are **synthetic** and generated locally; no external data is
downloaded, uploaded or redistributed. See ``fixtures/SYNTHETIC_DATA.md``.

Usage (from the repository root, with the project venv)::

    .venv/Scripts/python.exe scripts/phase12_examples.py --cases all
    python scripts/phase12_examples.py --cases plan --out-dir D:/work/p12
    .venv/Scripts/python.exe scripts/phase12_examples.py --fixtures-only

Exit code 0 means every selected case passed; 1 means at least one failed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES = ("env", "plan", "analysis", "batch")
DEFAULT_OUT_DIR = REPO_ROOT / "output_demo" / "phase12_examples"

SYNTHETIC_NOTICE = """# Synthetic fixture data (Phase 12 example library)

All files in this directory are **synthetic** and generated locally by
`scripts/phase12_examples.py`. They contain no real observations, no personal
data and no third-party datasets. They may be redistributed with this repository
under the project MIT licence, but must not be cited as measured data.

- `points.geojson`     - 5 synthetic points near Changsha (EPSG:4326)
- `study_area.geojson` - synthetic study polygon (EPSG:4326)
- `values.tif`         - 40 x 30 synthetic Float32 raster, value = 10 + col + row
- `ndvi/ndvi_YYYY.tif` - 64 x 48 synthetic NDVI-like Float32 rasters (0..1)

本目录全部为本地生成的合成数据，不含真实观测、个人信息或第三方数据，
仅用于复现 GISMap 的公共工具调用，不得作为实测数据引用。
"""

# The synthetic rasters are generated in QGIS' own Python so GDAL/PROJ and the
# repository venv stay isolated, matching the product's dual-process rule.
_RASTER_SCRIPT = r'''
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal, osr

fixtures = Path(sys.argv[1])
ndvi_dir = fixtures / "ndvi"
ndvi_dir.mkdir(parents=True, exist_ok=True)


def write_tif(path, width, height, transform, values, *, nodata=-9999.0):
    dataset = gdal.GetDriverByName("GTiff").Create(
        str(path), width, height, 1, gdal.GDT_Float32
    )
    if dataset is None:
        raise RuntimeError(f"cannot create {path}")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    dataset.SetGeoTransform(transform)
    band = dataset.GetRasterBand(1)
    band.SetNoDataValue(nodata)
    band.WriteArray(values.astype("float32"))
    band.FlushCache()
    dataset = None


rows, cols = np.indices((30, 40))
values = (10.0 + cols + rows).astype("float32")
write_tif(
    fixtures / "values.tif",
    40,
    30,
    (112.8, 0.01, 0.0, 28.3, 0.0, -0.01),
    values,
)

rows, cols = np.indices((48, 64))
for scenario, year in enumerate(range(2020, 2025)):
    phase = scenario * 0.55
    ndvi = (
        0.45
        + 0.26 * np.sin(cols / 7.0 + phase)
        + 0.17 * np.cos(rows / 5.0 - phase / 2.0)
    )
    ndvi = np.clip(ndvi, 0.0, 1.0)
    write_tif(
        ndvi_dir / f"ndvi_{year}.tif",
        64,
        48,
        (112.8, 0.01, 0.0, 28.3, 0.0, -0.01),
        ndvi,
    )
'''


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def import_gismap() -> None:
    """Make ``gismap_mcp`` importable when the script runs from a checkout."""

    source = str(REPO_ROOT / "src")
    if source not in sys.path:
        sys.path.insert(0, source)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def fresh_run_dir(base: Path) -> Path:
    base = base.expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    for index in range(1, 1000):
        candidate = base / f"run_{index:03d}"
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"no free run directory under {base}")


def redact_paths(text: str | None, home: Path, repo: Path) -> str | None:
    if not text:
        return text
    for root, token in ((str(repo), "<repo>"), (str(home), "~")):
        for variant in (root, root.replace("\\", "/")):
            text = text.replace(variant, token)
    return text


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def write_vector_fixtures(fixtures_dir: Path) -> dict[str, Path]:
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    points = fixtures_dir / "points.geojson"
    points.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": f"p{index}", "kind": "synthetic"},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [
                                112.95 + 0.02 * index,
                                28.10 + 0.01 * index,
                            ],
                        },
                    }
                    for index in range(5)
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    study = fixtures_dir / "study_area.geojson"
    study.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "synthetic_study_area"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [112.85, 28.0],
                                    [113.15, 28.0],
                                    [113.15, 28.3],
                                    [112.85, 28.3],
                                    [112.85, 28.0],
                                ]
                            ],
                        },
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (fixtures_dir / "SYNTHETIC_DATA.md").write_text(
        SYNTHETIC_NOTICE, encoding="utf-8"
    )
    return {"points": points, "study_area": study, "fixtures_dir": fixtures_dir}


def write_raster_fixtures(fixtures_dir: Path, install: Any) -> dict[str, Any]:
    """Generate synthetic GeoTIFFs with QGIS' Python (GDAL)."""

    fixtures_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(install.python_executable), "-c", _RASTER_SCRIPT, str(fixtures_dir)],
        env=install.build_env(),
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ndvi_dir = fixtures_dir / "ndvi"
    series = sorted(ndvi_dir.glob("ndvi_*.tif"))
    if not series:
        raise RuntimeError("synthetic NDVI fixtures were not generated")
    for path in [fixtures_dir / "values.tif", *series]:
        if not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"synthetic raster is empty: {path}")
    metadata = {
        "synthetic": True,
        "values_tif": str(fixtures_dir / "values.tif"),
        "values_rule": "value = 10 + column + row on a 40 x 30 grid, EPSG:4326",
        "ndvi": [str(path) for path in series],
        "ndvi_rule": (
            "0.45 + 0.26*sin(col/7 + phase) + 0.17*cos(row/5 - phase/2), phase = "
            "0.55*scenario"
        ),
        "ndvi_range": [0.0, 1.0],
    }
    write_json(fixtures_dir / "rasters.json", metadata)
    return metadata


# ---------------------------------------------------------------------------
# Client configuration audit (read-only, never prints env values)
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _toml_gismap_entry(path: Path) -> dict[str, Any] | None:
    try:
        import tomllib  # Python 3.11+
    except ImportError:  # pragma: no cover - Python 3.10
        tomllib = None
    text = path.read_text(encoding="utf-8", errors="replace")
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            return data.get("mcp_servers", {}).get("gismap")
    match = re.search(
        r"^\[mcp_servers\.gismap\]\s*$(.*?)(?=^\[|\Z)", text, re.MULTILINE | re.DOTALL
    )
    if not match:
        return None
    section = match.group(1)
    entry: dict[str, Any] = {}
    command = re.search(r'^command\s*=\s*"([^"]*)"', section, re.MULTILINE)
    if command:
        entry["command"] = command.group(1)
    env_keys = re.findall(
        r'^\[mcp_servers\.gismap\.env\]\s*$(.*?)(?=^\[|\Z)',
        text,
        re.MULTILINE | re.DOTALL,
    )
    if env_keys:
        entry["env"] = {
            key: ""
            for key in re.findall(
                r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", env_keys[0], re.MULTILINE
            )
        }
    return entry


def _client_entry(
    label: str,
    path: Path,
    entry: dict[str, Any] | None,
    *,
    home: Path,
    repo: Path,
) -> dict[str, Any]:
    return {
        "client": label,
        "path": redact_paths(str(path), home, repo),
        "present": path.is_file(),
        "configured": entry is not None,
        "command": (
            redact_paths(str(entry.get("command") or ""), home, repo) or None
            if entry
            else None
        ),
        "type": entry.get("type") if entry else None,
        "env_keys": sorted((entry.get("env") or {}).keys()) if entry else [],
    }


def audit_client_configs(
    home: Path | None = None, repo: Path | None = None
) -> dict[str, Any]:
    """Audit known MCP client config locations without leaking secrets."""

    home = home or Path.home()
    repo = repo or REPO_ROOT
    entries: list[dict[str, Any]] = []

    dsh = home / ".dsh" / "mcp.json"
    entry = None
    if dsh.is_file():
        try:
            entry = (_read_json(dsh).get("mcpServers") or {}).get("gismap")
        except (OSError, ValueError):
            entry = None
    entries.append(_client_entry("DSH", dsh, entry, home=home, repo=repo))

    codex = home / ".codex" / "config.toml"
    entry = _toml_gismap_entry(codex) if codex.is_file() else None
    entries.append(_client_entry("Codex CLI", codex, entry, home=home, repo=repo))

    cursor = home / ".cursor" / "mcp.json"
    project_cursor = repo / ".cursor" / "mcp.json"
    for label, path in (
        ("Cursor (user)", cursor),
        ("Cursor (project)", project_cursor),
    ):
        entry = None
        if path.is_file():
            try:
                entry = (_read_json(path).get("mcpServers") or {}).get("gismap")
            except (OSError, ValueError):
                entry = None
        entries.append(_client_entry(label, path, entry, home=home, repo=repo))

    claude_desktop = {
        "win32": home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json",
        "darwin": home
        / "Library"
        / "Application Support"
        / "Claude"
        / "claude_desktop_config.json",
    }.get(sys.platform, home / ".config" / "Claude" / "claude_desktop_config.json")
    entry = None
    if claude_desktop.is_file():
        try:
            entry = (_read_json(claude_desktop).get("mcpServers") or {}).get("gismap")
        except (OSError, ValueError):
            entry = None
    entries.append(
        _client_entry("Claude Desktop", claude_desktop, entry, home=home, repo=repo)
    )

    claude_code = repo / ".mcp.json"
    entry = None
    if claude_code.is_file():
        try:
            entry = (_read_json(claude_code).get("mcpServers") or {}).get("gismap")
        except (OSError, ValueError):
            entry = None
    entries.append(
        _client_entry("Claude Code (project)", claude_code, entry, home=home, repo=repo)
    )

    antigravity = home / ".antigravity" / "plugins" / "gismap" / "plugin.json"
    manifest: dict[str, Any] | None = None
    if antigravity.is_file():
        try:
            manifest = _read_json(antigravity)
        except (OSError, ValueError):
            manifest = None
    entries.append(
        {
            "client": "Antigravity plugin",
            "path": redact_paths(str(antigravity), home, repo),
            "present": antigravity.is_file(),
            "configured": manifest is not None,
            "version": (manifest or {}).get("version"),
            "skills": len((manifest or {}).get("skills") or []),
        }
    )

    return {
        "home": redact_paths(str(home), home, repo),
        "configured": [entry["client"] for entry in entries if entry.get("configured")],
        "entries": entries,
        "note": "Read-only audit; environment values are intentionally never reported.",
    }


# ---------------------------------------------------------------------------
# Public MCP calls
# ---------------------------------------------------------------------------
def call(server: Any, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    _content, result = asyncio.run(server.call_tool(tool, arguments))
    if not isinstance(result, dict):
        raise TypeError(f"{tool} returned a non-object result: {type(result)!r}")
    return result


def create_source_server() -> Any:
    import_gismap()
    os.environ["GISMAP_BACKEND"] = "headless"
    os.environ.setdefault("GISMAP_WORKER_POOL", "1")
    os.environ.setdefault("GISMAP_WORKER_TIMEOUT", "240")
    os.environ.setdefault("GISMAP_WORKER_STARTUP_TIMEOUT", "180")
    from gismap_mcp.server import create_server

    return create_server()


def _analysis(server: Any, **parameters: Any) -> dict[str, Any]:
    return call(
        server,
        "run_qgis_algorithm",
        {"algorithm_id": "gismap:analysis", "parameters": parameters},
    )


def _require_ok(result: dict[str, Any], label: str) -> dict[str, Any]:
    if result.get("ok") is not True:
        raise RuntimeError(
            f"{label} failed: {json.dumps(result.get('error'), ensure_ascii=False)}"
        )
    return result


def _inside(path: Path, directory: Path) -> bool:
    resolved = path.resolve()
    root = directory.resolve()
    return resolved == root or root in resolved.parents


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------
def case_environment(server: Any) -> dict[str, Any]:
    env = _require_ok(
        call(server, "check_qgis_environment", {}), "check_qgis_environment"
    )
    presets = call(server, "list_cartography_presets", {})
    preset_keys = sorted(presets) if presets.get("ok") else []
    return {
        "qgis_version": env.get("qgis_version"),
        "gdal_version": env.get("gdal_version"),
        "proj_version": env.get("proj_version"),
        "processing_algorithm_count": env.get("processing_algorithm_count"),
        "processing_providers": env.get("processing_providers"),
        "chinese_fonts_available": env.get("chinese_fonts_available"),
        "layout_font_family": env.get("layout_font_family"),
        "preset_result_keys": preset_keys,
        "clients": audit_client_configs(),
    }


def case_plan(server: Any, fixtures: dict[str, Path], case_dir: Path) -> dict[str, Any]:
    output_dir = case_dir / "output_dir"
    output_dir.mkdir(parents=True, exist_ok=False)
    result = _require_ok(
        _analysis(
            server,
            request="对点做1000米缓冲区并裁剪到研究区多边形内",
            inputs=[str(fixtures["points"]), str(fixtures["study_area"])],
            output_dir=str(output_dir),
            execute=False,
        ),
        "gismap:analysis plan",
    )
    if result.get("mode") != "plan":
        raise RuntimeError(f"expected plan mode, got {result.get('mode')!r}")
    if result.get("results") or result.get("output_paths"):
        raise RuntimeError("plan-only mode wrote result outputs")
    leftovers = list(output_dir.iterdir())
    if leftovers:
        raise RuntimeError(f"plan-only mode created files: {leftovers}")
    plan = result.get("plan") or {}
    return {
        "mode": result["mode"],
        "goal_kind": plan.get("goal_kind"),
        "crs": plan.get("crs"),
        "crs_source": plan.get("crs_source"),
        "steps": [step.get("action") for step in plan.get("steps", [])],
        "warnings": plan.get("warnings", []),
        "output_dir": str(output_dir),
        "files_created": len(leftovers),
    }


def case_analysis(
    server: Any, fixtures: dict[str, Path], case_dir: Path, *, make_map: bool
) -> dict[str, Any]:
    output_dir = case_dir / "output_dir"
    output_dir.mkdir(parents=True, exist_ok=False)
    inputs = [fixtures["points"], fixtures["study_area"]]
    before = {path: sha256(path) for path in inputs}
    result = _require_ok(
        _analysis(
            server,
            request="对点做1000米缓冲区并裁剪到研究区多边形内，并输出质量检查",
            inputs=[str(path) for path in inputs],
            output_dir=str(output_dir),
            make_map=make_map,
        ),
        "gismap:analysis execute",
    )
    results = result.get("results") or []
    if not results:
        raise RuntimeError("analysis execution returned no results")
    paths = [Path(item["path"]) for item in results]
    canonical = {str(path.resolve()) for path in paths}
    if len(canonical) != len(paths):
        raise RuntimeError("analysis output paths are not unique")
    for path in paths:
        if not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"analysis output missing or empty: {path}")
        if not _inside(path, output_dir):
            raise RuntimeError(f"analysis output escaped output_dir: {path}")
    for source, digest in before.items():
        if sha256(source) != digest:
            raise RuntimeError(f"analysis modified an input: {source}")

    delivery = result.get("delivery") or {}
    quality = delivery.get("quality") or {}
    primary = Path(result["primary_result"]["path"])
    inspect = _require_ok(
        call(server, "inspect_layer", {"path": str(primary)}), "inspect_layer"
    )
    report = Path(delivery["report_path"])
    audit = output_dir / "analysis_audit.json"
    if not report.is_file() or not _inside(report, output_dir):
        raise RuntimeError(f"Chinese report missing: {report}")
    if not audit.is_file():
        raise RuntimeError(f"audit JSON missing: {audit}")

    map_report = delivery.get("map")
    map_ok = bool(map_report.get("ok")) if isinstance(map_report, dict) else None
    return {
        "primary_result": str(primary),
        "feature_count": inspect.get("feature_count"),
        "crs": (inspect.get("crs") or {}).get("authid"),
        "output_paths": [str(path) for path in paths],
        "quality_verdict": quality.get("verdict"),
        "quality_counts": quality.get("counts"),
        "review_required": bool(result.get("review_required")),
        "report_path": str(report),
        "audit_path": str(audit),
        "report_bytes": report.stat().st_size,
        "inputs_unchanged": True,
        "map_requested": make_map,
        "map_ok": map_ok,
        "map_project": (map_report or {}).get("project_path")
        if isinstance(map_report, dict)
        else None,
    }


def case_batch(
    server: Any, fixtures_dir: Path, case_dir: Path, dpi: int
) -> dict[str, Any]:
    series = sorted((fixtures_dir / "ndvi").glob("ndvi_*.tif"))
    if not series:
        raise RuntimeError(
            "run with --cases batch or --fixtures-only to generate NDVI rasters"
        )
    layers = [
        {
            "path": str(path),
            "role": "scenario",
            "caption": path.stem.replace("ndvi_", ""),
            "name": "NDVI (unitless)",
            "style": {
                "renderer": "pseudocolor",
                "palette": "crameri_batlow",
                "min_value": 0.0,
                "max_value": 1.0,
            },
        }
        for path in series
    ]
    project = case_dir / "ndvi_series.qgz"
    result = _require_ok(
        call(
            server,
            "create_map_layout",
            {
                "layers": layers,
                "project_path": str(project),
                "lang": "zh",
                "quality_loop": {
                    "mode": "fast",
                    "dpi": int(dpi),
                    "paper": {
                        "request": "NDVI 多情景对比（合成数据）",
                        "region": "合成研究区",
                        "metric": "NDVI",
                        "figures": ["series"],
                        "memory": False,
                        "ranges": {"NDVI (unitless)": [0.0, 1.0]},
                    },
                },
            },
        ),
        "create_map_layout batch",
    )
    batch = result.get("batch") or {}
    folder = Path(result["folder"])
    pages = int(batch.get("pages") or 0)
    if pages != 2:
        raise RuntimeError(f"expected 2 ordered pages for 5 scenarios, got {pages}")
    if batch.get("unique") is not True:
        raise RuntimeError("batch output paths are not unique")
    outputs = [Path(path) for path in batch.get("outputs") or []]
    outputs = [path if path.is_absolute() else folder / path for path in outputs]
    if len(outputs) != 6:
        raise RuntimeError(f"expected 6 page artifacts, got {len(outputs)}")
    for path in outputs:
        if not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"page artifact missing or empty: {path}")

    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    consistency = json.loads((folder / "consistency.json").read_text(encoding="utf-8"))
    if manifest.get("batch", {}).get("unique") is not True:
        raise RuntimeError("manifest reports non-unique batch outputs")
    completeness = (consistency.get("completeness") or {}).get("ok")
    if completeness is not True:
        raise RuntimeError("batch consistency completeness is not ok")

    figures = batch.get("figures") or []
    files = list((figures[0].get("files") if figures else []) or [])
    if not any("_p01" in name for name in files) or not any(
        "_p02" in name for name in files
    ):
        raise RuntimeError(f"page naming is not stable: {files}")

    png_sizes: dict[str, list[int]] = {}
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - pillow is a runtime dependency
        Image = None
    for path in outputs:
        if path.suffix.lower() != ".png" or Image is None:
            continue
        with Image.open(path) as image:
            png_sizes[path.name] = [image.width, image.height]
            if image.width < 200 or image.height < 200:
                raise RuntimeError(f"suspiciously small page PNG: {path} {image.size}")

    panel_labels = [
        panel.get("label")
        for entry in (manifest.get("figures") or [])
        for panel in ((entry.get("batch") or {}).get("panels") or [])
    ]
    archive = result.get("archive")
    return {
        "folder": str(folder),
        "archive": str(archive) if archive else None,
        "pages": pages,
        "outputs": [str(path) for path in outputs],
        "figures": figures,
        "panel_labels": panel_labels,
        "manifest_completeness_ok": completeness,
        "thematic_consistent": [
            group.get("consistent")
            for group in ((consistency.get("thematic") or {}).get("groups") or [])
        ],
        "png_sizes": png_sizes,
        "dpi": dpi,
    }


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def _select_cases(raw: str) -> tuple[str, ...]:
    if raw == "all":
        return CASES
    selected = tuple(item.strip() for item in raw.split(",") if item.strip())
    unknown = [item for item in selected if item not in CASES]
    if unknown:
        raise SystemExit(f"unknown case(s): {', '.join(unknown)}; choose from {CASES}")
    return selected


def run(
    out_dir: Path,
    cases: tuple[str, ...],
    *,
    dpi: int = 150,
    make_map: bool = False,
    fixtures_only: bool = False,
) -> dict[str, Any]:
    run_dir = fresh_run_dir(out_dir)
    fixtures = write_vector_fixtures(run_dir / "fixtures")
    needs_rasters = fixtures_only or "batch" in cases
    install = None
    raster_error = None
    if needs_rasters:
        try:
            import_gismap()
            from gismap_mcp.qgis_env import find_qgis

            install = find_qgis()
        except Exception as exc:  # noqa: BLE001 - surfaced in the report
            raster_error = f"{type(exc).__name__}: {exc}"
    raster_meta = None
    if install is not None:
        raster_meta = write_raster_fixtures(run_dir / "fixtures", install)

    report: dict[str, Any] = {
        "phase": "12",
        "synthetic": True,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "run_dir": str(run_dir),
        "cases_requested": list(cases),
        "fixtures": {
            "points": str(fixtures["points"]),
            "study_area": str(fixtures["study_area"]),
            "rasters": raster_meta,
            "raster_error": raster_error,
        },
        "results": {},
        "limitations": [
            "All data is synthetic; values and patterns are not real observations.",
            "Rendering uses the locally installed QGIS; the exact versions are "
            "recorded below.",
            "The multi-panel case uses 5 scenarios to demonstrate ordered 3+2 "
            "pagination.",
        ],
    }

    if fixtures_only:
        report["status"] = "fixtures_only"
        report["ok"] = install is not None
        write_json(run_dir / "phase12_report.json", report)
        return report

    server = None
    try:
        server = create_source_server()
        for name in cases:
            started = time.time()
            case_dir = run_dir / name
            case_dir.mkdir(parents=True, exist_ok=True)
            try:
                if name == "env":
                    detail = case_environment(server)
                elif name == "plan":
                    detail = case_plan(server, fixtures, case_dir)
                elif name == "analysis":
                    detail = case_analysis(
                        server, fixtures, case_dir, make_map=make_map
                    )
                elif name == "batch":
                    detail = case_batch(server, fixtures["fixtures_dir"], case_dir, dpi)
                else:  # pragma: no cover - _select_cases validates
                    raise RuntimeError(f"unknown case: {name}")
                status = "passed"
            except Exception as exc:  # noqa: BLE001 - reported and continues
                detail = {"error": f"{type(exc).__name__}: {exc}"}
                status = "failed"
            seconds = round(time.time() - started, 2)
            report["results"][name] = {
                "status": status,
                "seconds": seconds,
                "detail": detail,
            }
            print(f"[phase12] {name}: {status} ({seconds}s)")
    finally:
        if server is not None:
            try:
                server._gismap_manager.close()
            except (OSError, RuntimeError) as exc:  # pragma: no cover
                print(f"[phase12] warning: worker close failed: {exc}", file=sys.stderr)

    failed = [
        name for name, item in report["results"].items() if item["status"] != "passed"
    ]
    report["ok"] = not failed
    report["status"] = "passed" if not failed else "failed"
    report["failed_cases"] = failed
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    write_json(run_dir / "phase12_report.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        default=str(DEFAULT_OUT_DIR),
        help="parent output directory; a fresh run_NNN subdirectory is created",
    )
    parser.add_argument(
        "--cases",
        default="all",
        help="all, a comma-separated subset of env,plan,analysis,batch",
    )
    parser.add_argument("--dpi", type=int, default=150, help="batch rendering DPI")
    parser.add_argument(
        "--make-map",
        action="store_true",
        help="also ask gismap:analysis delivery to build the publication map",
    )
    parser.add_argument(
        "--fixtures-only",
        action="store_true",
        help="only generate the synthetic fixtures (requires QGIS for rasters)",
    )
    args = parser.parse_args(argv)
    cases = _select_cases(args.cases)
    try:
        report = run(
            Path(args.out_dir).expanduser(),
            cases,
            dpi=args.dpi,
            make_map=args.make_map,
            fixtures_only=args.fixtures_only,
        )
    except PermissionError as exc:
        print(f"[phase12] cannot write under {args.out_dir}: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - final guard for a CLI
        print(f"[phase12] fatal: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"[phase12] report: {Path(report['run_dir']) / 'phase12_report.json'}")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
