"""Version metadata, runtime file inventory and archive input checks."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:  # pragma: no cover
        tomllib = None  # type: ignore[assignment]


MCP_TOOL_COUNT = 17
EXPECTED_TOOLS = frozenset(
    {
        "check_qgis_environment",
        "inspect_layer",
        "reproject_layer",
        "fix_geometries",
        "buffer_layer",
        "clip_layer",
        "overlay_layers",
        "spatial_join",
        "kernel_density",
        "zonal_statistics",
        "raster_calculator",
        "search_qgis_algorithms",
        "run_qgis_algorithm",
        "list_cartography_presets",
        "style_layer",
        "create_map_layout",
        "export_map",
    }
)

# Explicit package allowlist.  Includes every module (tracked and untracked
# phase 8.5-11 modules) and every runtime data file.  This is the single
# source of truth for the wheel/sdist contents.
PACKAGE_MODULES = [
    "gismap_mcp/__init__.py",
    "gismap_mcp/analysis_tools.py",
    "gismap_mcp/approved_maps.py",
    "gismap_mcp/backends/__init__.py",
    "gismap_mcp/backends/base.py",
    "gismap_mcp/backends/bridge_protocol.py",
    "gismap_mcp/backends/desktop.py",
    "gismap_mcp/backends/headless.py",
    "gismap_mcp/backends/publication.py",
    "gismap_mcp/batch.py",
    "gismap_mcp/cartography_tools.py",
    "gismap_mcp/fidelity.py",
    "gismap_mcp/gallery.py",
    "gismap_mcp/paper.py",
    "gismap_mcp/paper_index.py",
    "gismap_mcp/paths.py",
    "gismap_mcp/preferences.py",
    "gismap_mcp/prepress.py",
    "gismap_mcp/publication.py",
    "gismap_mcp/qgis_diagnostics.py",
    "gismap_mcp/qgis_env.py",
    "gismap_mcp/qgis_search.py",
    "gismap_mcp/qgis_worker/__init__.py",
    "gismap_mcp/qgis_worker/adaptive_layout.py",
    "gismap_mcp/qgis_worker/adaptive_legend.py",
    "gismap_mcp/qgis_worker/adaptive_metrics.py",
    "gismap_mcp/qgis_worker/analysis_checks.py",
    "gismap_mcp/qgis_worker/analysis_decisions.py",
    "gismap_mcp/qgis_worker/analysis_delivery.py",
    "gismap_mcp/qgis_worker/analysis_engine.py",
    "gismap_mcp/qgis_worker/analysis_intent.py",
    "gismap_mcp/qgis_worker/analysis_mermaid.py",
    "gismap_mcp/qgis_worker/analysis_methods.py",
    "gismap_mcp/qgis_worker/analysis_methods_render.py",
    "gismap_mcp/qgis_worker/analysis_next_steps.py",
    "gismap_mcp/qgis_worker/analysis_next_steps_context.py",
    "gismap_mcp/qgis_worker/analysis_parameters.py",
    "gismap_mcp/qgis_worker/analysis_planner.py",
    "gismap_mcp/qgis_worker/analysis_publication.py",
    "gismap_mcp/qgis_worker/analysis_qa.py",
    "gismap_mcp/qgis_worker/analysis_reconcile.py",
    "gismap_mcp/qgis_worker/analysis_report.py",
    "gismap_mcp/qgis_worker/analysis_reproducibility.py",
    "gismap_mcp/qgis_worker/analysis_roles.py",
    "gismap_mcp/qgis_worker/analysis_validation.py",
    "gismap_mcp/qgis_worker/auto_map.py",
    "gismap_mcp/qgis_worker/board.py",
    "gismap_mcp/qgis_worker/board_plots.py",
    "gismap_mcp/qgis_worker/cache_files.py",
    "gismap_mcp/qgis_worker/cartography_review.py",
    "gismap_mcp/qgis_worker/color_spaces.py",
    "gismap_mcp/qgis_worker/env_checks.py",
    "gismap_mcp/qgis_worker/generalization.py",
    "gismap_mcp/qgis_worker/field_semantics.py",
    "gismap_mcp/qgis_worker/style_contract.py",
    "gismap_mcp/qgis_worker/inspect.py",
    "gismap_mcp/qgis_worker/layout.py",
    "gismap_mcp/qgis_worker/layout_builder.py",
    "gismap_mcp/qgis_worker/layout_export.py",
    "gismap_mcp/qgis_worker/layout_furniture.py",
    "gismap_mcp/qgis_worker/layout_geometry.py",
    "gismap_mcp/qgis_worker/layout_items.py",
    "gismap_mcp/qgis_worker/layout_legend.py",
    "gismap_mcp/qgis_worker/layout_panels.py",
    "gismap_mcp/qgis_worker/layout_render.py",
    "gismap_mcp/qgis_worker/loader.py",
    "gismap_mcp/qgis_worker/map_charts.py",
    "gismap_mcp/qgis_worker/multiscale.py",
    "gismap_mcp/qgis_worker/plot_stats.py",
    "gismap_mcp/qgis_worker/print_quality.py",
    "gismap_mcp/qgis_worker/processing.py",
    "gismap_mcp/qgis_worker/processing_inputs.py",
    "gismap_mcp/qgis_worker/processing_raster.py",
    "gismap_mcp/qgis_worker/processing_registry.py",
    "gismap_mcp/qgis_worker/processing_vector.py",
    "gismap_mcp/qgis_worker/protocol.py",
    "gismap_mcp/qgis_worker/quality_assessment.py",
    "gismap_mcp/qgis_worker/quality_loop.py",
    "gismap_mcp/qgis_worker/quality_options.py",
    "gismap_mcp/qgis_worker/quality_report.py",
    "gismap_mcp/qgis_worker/ranked.py",
    "gismap_mcp/qgis_worker/raster_blocks.py",
    "gismap_mcp/qgis_worker/raster_expression.py",
    "gismap_mcp/qgis_worker/raster_ops.py",
    "gismap_mcp/qgis_worker/raster_stream.py",
    "gismap_mcp/qgis_worker/raster_warp.py",
    "gismap_mcp/qgis_worker/render_budget.py",
    "gismap_mcp/qgis_worker/render_plan.py",
    "gismap_mcp/qgis_worker/runner.py",
    "gismap_mcp/qgis_worker/series_style.py",
    "gismap_mcp/qgis_worker/styling.py",
    "gismap_mcp/qgis_worker/styling_breaks.py",
    "gismap_mcp/qgis_worker/styling_labels.py",
    "gismap_mcp/qgis_worker/styling_renderers.py",
    "gismap_mcp/qgis_worker/surface_ops.py",
    "gismap_mcp/qgis_worker/terrain_ops.py",
    "gismap_mcp/qgis_worker/turbo.py",
    "gismap_mcp/qgis_worker/turbo_runtime.py",
    "gismap_mcp/qgis_worker/vector_ops.py",
    "gismap_mcp/qgis_worker/visual_review.py",
    "gismap_mcp/qgis_worker/workflow.py",
    "gismap_mcp/qgis_worker/workflow_cache.py",
    "gismap_mcp/recipes.py",
    "gismap_mcp/reference_index.py",
    "gismap_mcp/reference_measure.py",
    "gismap_mcp/reference_style.py",
    "gismap_mcp/reproduce_analysis.py",
    "gismap_mcp/reproduce_paper.py",
    "gismap_mcp/reproducibility_bundle.py",
    "gismap_mcp/reproducibility_recipe.py",
    "gismap_mcp/reproducibility_runner.py",
    "gismap_mcp/review85.py",
    "gismap_mcp/response_budget.py",
    "gismap_mcp/server.py",
    "gismap_mcp/tool_inputs.py",
    "gismap_mcp/utils/__init__.py",
    "gismap_mcp/utils/crs.py",
    "gismap_mcp/utils/presets.py",
    "gismap_mcp/vision.py",
    "gismap_mcp/visual_index.py",
]

PACKAGE_DATA = [
    "gismap_mcp/templates/algorithm_aliases.json",
    "gismap_mcp/templates/crs_zones.json",
    "gismap_mcp/templates/layout_presets.json",
    "gismap_mcp/templates/next_steps_rules.json",
    "gismap_mcp/templates/palettes.json",
]

CLIENT_PLUGIN_FILES = [
    "plugin.json",
    "mcp_config.json",
    "assets/logo.svg",
    "rules/AGENTS.md",
    "skills/gis-spatial-analysis/SKILL.md",
    "skills/gis-spatial-analysis/references/procedure.md",
    "skills/gis-cartography-layout/SKILL.md",
    "skills/gis-cartography-layout/references/procedure.md",
    "skills/gis-cartography-layout/references/layout-guide.md",
    "skills/gis-cartography-layout/references/preferences.md",
    "skills/gis-cartography-layout/references/recipes.md",
    "skills/gis-cartography-layout/references/series-design.md",
    "skills/gis-china-standards/SKILL.md",
    "skills/gis-journal-elsevier-agu/SKILL.md",
    "skills/gis-journal-nature-science/SKILL.md",
    "skills/gis-multimodal-critique/SKILL.md",
]

# Files inside qgis_desktop_plugin/gismap_bridge/ (stored under ``gismap_bridge/``
# in the zip, which is the root QGIS expects when it installs a plugin zip).
BRIDGE_PLUGIN_FILES = [
    "__init__.py",
    "plugin.py",
    "actions.py",
    "bridge_server.py",
    "metadata.txt",
]

_PROJECT_KEYS = ("name", "version", "description", "readme", "requires_python")


class ReleaseError(RuntimeError):
    """Raised for any release gate failure (bad version, missing asset, ...)."""


# ---------------------------------------------------------------------------
# Small, dependency-free TOML/INI/version helpers
# ---------------------------------------------------------------------------


def _parse_pyproject(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if tomllib is not None:
        data = tomllib.loads(text)
        project = data.get("project", {}) or {}
        authors = []
        for author in project.get("authors") or []:
            if isinstance(author, dict) and author.get("name"):
                authors.append(str(author["name"]))
        license_text = "MIT"
        license_obj = project.get("license")
        if isinstance(license_obj, dict) and license_obj.get("text"):
            license_text = str(license_obj["text"])
        return {
            "name": project.get("name"),
            "version": project.get("version"),
            "description": project.get("description"),
            "readme": project.get("readme"),
            "requires_python": project.get("requires-python"),
            "dependencies": list(project.get("dependencies") or []),
            "extras": project.get("optional-dependencies", {}),
            "authors": authors,
            "license": license_text,
        }
    return _parse_pyproject_regex(text, path)


def _parse_pyproject_regex(text: str, path: Path) -> dict[str, Any]:
    """Fallback for Python 3.10 (no ``tomllib``). Handles this project's simple TOML."""

    result: dict[str, Any] = {
        "name": None,
        "version": None,
        "description": None,
        "readme": None,
        "requires_python": None,
        "dependencies": [],
        "extras": {},
        "authors": [],
        "license": "MIT",
    }
    section: str | None = None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        header = re.match(r"^\s*\[([^\]]+)\]\s*$", raw)
        if header:
            section = header.group(1).strip()
            i += 1
            continue
        if section == "project.optional-dependencies" and "=" in raw:
            extra, block = raw.split("=", 1)
            while "]" not in block and i + 1 < len(lines):
                i += 1
                block += lines[i]
            result["extras"][extra.strip()] = re.findall(r'"([^"]+)"', block)
        if section != "project":
            i += 1
            continue
        stripped = raw.strip()
        scalar = re.match(
            r'^(name|version|description|readme|requires-python)\s*=\s*"([^"]*)"',
            stripped,
        )
        if scalar:
            result[scalar.group(1).replace("-", "_")] = scalar.group(2)
            i += 1
            continue
        license_match = re.match(r'^license\s*=\s*\{\s*text\s*=\s*"([^"]+)"', stripped)
        if license_match:
            result["license"] = license_match.group(1)
            i += 1
            continue
        if stripped.startswith("dependencies"):
            block = stripped
            while "]" not in block and i + 1 < len(lines):
                i += 1
                block += lines[i]
            result["dependencies"] = re.findall(r'"([^"]+)"', block)
            i += 1
            continue
        if stripped.startswith("authors"):
            block = stripped
            while "]" not in block and i + 1 < len(lines):
                i += 1
                block += lines[i]
            result["authors"] = re.findall(r'name\s*=\s*"([^"]+)"', block)
            i += 1
            continue
        i += 1

    if not result["version"] or not result["name"]:
        raise ReleaseError(f"Could not parse [project] name/version from {path}")
    return result


def _extract_string_literal(path: Path, var_name: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(
        rf'^\s*{re.escape(var_name)}\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE
    )
    if match is None:
        raise ReleaseError(f"{var_name} not found in {path}")
    return match.group(1)


def _parse_ini(path: Path) -> dict[str, dict[str, str]]:
    """Parse a minimal INI file (e.g. QGIS ``metadata.txt``)."""

    data: dict[str, dict[str, str]] = {}
    section = "__root__"
    data[section] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            data.setdefault(section, {})
            continue
        key, sep, value = stripped.partition("=")
        if sep:
            data[section][key.strip()] = value.strip()
    return data


# ---------------------------------------------------------------------------
# Version / metadata consistency gate
# ---------------------------------------------------------------------------


def load_versions(root: Path) -> dict[str, Any]:
    """Read and cross-check every version/metadata source.  Raise on mismatch."""

    project = _parse_pyproject(root / "pyproject.toml")
    for key in _PROJECT_KEYS:
        if project.get(key) in (None, ""):
            raise ReleaseError(f"pyproject.toml [project] is missing '{key}'")

    pkg_version = _extract_string_literal(
        root / "src" / "gismap_mcp" / "__init__.py", "__version__"
    )
    if pkg_version != project["version"]:
        raise ReleaseError(
            f"Version mismatch: pyproject.toml={project['version']!r} "
            f"vs src/gismap_mcp/__init__.py={pkg_version!r}"
        )

    plugin_manifest = json.loads(
        (root / "plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    if plugin_manifest.get("version") != project["version"]:
        raise ReleaseError(
            f"Version mismatch: pyproject.toml={project['version']!r} "
            f"vs plugin/plugin.json={plugin_manifest.get('version')!r}"
        )
    if plugin_manifest.get("name") != "gismap":
        raise ReleaseError(
            f"plugin.json name must be 'gismap', got {plugin_manifest.get('name')!r}"
        )

    bridge_dir = root / "qgis_desktop_plugin" / "gismap_bridge"
    bridge_meta = _parse_ini(bridge_dir / "metadata.txt")
    bridge_version = (bridge_meta.get("general") or {}).get("version")
    bridge_init = _extract_string_literal(bridge_dir / "__init__.py", "PLUGIN_VERSION")
    if bridge_version != bridge_init:
        raise ReleaseError(
            f"Desktop bridge version mismatch: metadata.txt={bridge_version!r} "
            f"vs __init__.py PLUGIN_VERSION={bridge_init!r}"
        )
    if not bridge_version:
        raise ReleaseError("Desktop bridge metadata.txt is missing version=")

    return {
        "gismap_mcp": project["version"],
        "client_plugin": project["version"],
        "desktop_bridge": bridge_version,
        "project": project,
    }


# ---------------------------------------------------------------------------
# Allowlist + machine-artifact gating
# ---------------------------------------------------------------------------


def is_machine_artifact(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    parts = norm.split("/")
    name = parts[-1]
    if {"__pycache__", ".ruff_cache", ".pytest_cache"}.intersection(
        parts
    ) or ".egg-info" in norm:
        return True
    if name in {".DS_Store", "Thumbs.db", "desktop.ini", ".gitkeep"}:
        return True
    if name.endswith((".pyc", ".pyo", ".pyd", ".so", ".dll", ".dylib", ".exe", ".pdb")):
        return True
    return name.endswith(("~", ".bak"))


def _walk_relative(root: Path) -> list[str]:
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def check_allowlist(
    root: Path, allowlist: Iterable[str], label: str
) -> list[str]:
    """Fail if an allowlisted file is missing or an unlisted non-artifact exists."""

    on_disk = _walk_relative(root)
    allowed = list(allowlist)
    missing = sorted(set(allowed) - set(on_disk))
    if missing:
        raise ReleaseError(f"{label}: missing allowlisted files: {missing}")
    unexpected = [
        f for f in on_disk if f not in set(allowed) and not is_machine_artifact(f)
    ]
    if unexpected:
        raise ReleaseError(
            f"{label}: files not on the allowlist (add them or move them): {unexpected}"
        )
    return allowed
