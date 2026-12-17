"""Validate the Antigravity plugin bundle and selectable GISMap skills."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin"
SKILL_NAMES = [
    "gis-spatial-analysis",
    "gis-cartography-layout",
    "gis-journal-nature-science",
    "gis-journal-elsevier-agu",
    "gis-china-standards",
    "gis-multimodal-critique",
]
TOOL_NAMES = {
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


def _frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    end = text.find("\n---", 4)
    assert end > 0, "SKILL.md frontmatter is not closed"
    block = text[4:end]
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        assert sep, f"invalid frontmatter line: {line!r}"
        fields[key.strip()] = value.strip()
    return fields


def test_plugin_manifest_matches_antigravity_contract():
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "gismap"
    assert manifest["displayName"] == "GISMap"
    assert manifest["version"] == "0.9.0"
    assert manifest["description"].strip()
    assert manifest["logo"] == "assets/logo.svg"
    assert isinstance(manifest.get("suggestedPrompts"), list)
    assert len(manifest["suggestedPrompts"]) == 3
    assert all(
        isinstance(prompt, str) and len(prompt) > 20
        for prompt in manifest["suggestedPrompts"]
    )
    assert manifest["skills"] == [f"skills/{name}" for name in SKILL_NAMES]


def test_mcp_config_launches_gismap_mcp_over_stdio():
    config = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert set(config) >= {"mcpServers"}
    servers = config["mcpServers"]
    assert "gismap" in servers
    entry = servers["gismap"]
    # The bare executable name also rules out drive letters and an .exe suffix.
    assert entry["command"] == "gismap-mcp"
    assert isinstance(entry.get("args", []), list)
    assert entry.get("env", {}).get("PYTHONUTF8") == "1"


@pytest.mark.parametrize("filename", ["README.md", "docs/client-setup.md"])
def test_setup_docs_have_no_personal_checkout_path(filename):
    doc = (REPO_ROOT / filename).read_text(encoding="utf-8")
    assert "geminiworkspace" not in doc.casefold()


def test_ci_workflow_includes_all_desktop_platforms():
    workflow = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert workflow.is_file()
    content = workflow.read_text(encoding="utf-8")
    assert content.strip()
    for runner in ("ubuntu-latest", "macos-latest", "windows-latest"):
        assert runner in content


def test_logo_is_clean_vector_svg():
    logo = (PLUGIN_DIR / "assets" / "logo.svg").read_text(encoding="utf-8")
    assert logo.lstrip().startswith("<?xml") or logo.lstrip().startswith("<svg")
    assert "<svg" in logo
    assert "viewBox=" in logo
    assert "xmlns=" in logo
    assert "<script" not in logo.lower()
    assert "base64" not in logo.lower()


def test_agent_rules_cover_the_non_negotiables():
    rules = (PLUGIN_DIR / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    lowered = rules.lower()
    for phrase in (
        "inspect before processing",
        "crs guard",
        "never overwrite raw data",
        "visually inspect exported pngs",
        "17 documented mcp tools",
    ):
        assert phrase in lowered, phrase
    assert "auto_reproject" in rules
    assert "GISMAP_PRESETS_DIR" in rules


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_skill_frontmatter_and_sections(name):
    path = PLUGIN_DIR / "skills" / name / "SKILL.md"
    assert path.is_file(), path
    text = path.read_text(encoding="utf-8")
    fields = _frontmatter(text)
    assert set(fields) >= {"name", "description"}
    assert fields["name"] == name
    assert len(fields["description"]) >= 80
    assert text.count("\n## ") >= 4, "skills need at least four concrete sections"
    referenced = {tool for tool in TOOL_NAMES if tool in text}
    assert len(referenced) >= 3, (name, sorted(referenced))


def test_plugin_directory_has_exactly_six_skills():
    directories = sorted(
        path.name for path in (PLUGIN_DIR / "skills").iterdir() if path.is_dir()
    )
    assert directories == sorted(SKILL_NAMES)


def test_spatial_skill_has_the_sop_sequence():
    text = (PLUGIN_DIR / "skills" / "gis-spatial-analysis" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    ordered = [
        "## 1. Inspect",
        "## 2. CRS guard",
        "## 3. Auto-fix geometries",
        "## 4. Process",
        "## 5. Verify",
    ]
    indexes = [text.find(token) for token in ordered]
    assert all(index >= 0 for index in indexes), indexes
    assert indexes == sorted(indexes)
    assert "auto_reproject" in text
    assert "fix_geometries" in text
    assert "run_qgis_algorithm" in text


def test_cartography_skill_covers_user_presets_qpt_and_export():
    text = (PLUGIN_DIR / "skills" / "gis-cartography-layout" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "~/.gismap/presets/",
        "GISMAP_PRESETS_DIR",
        ".qpt",
        "create_map_layout",
        "export_map",
        "style_layer",
    ):
        assert token in text, token


def test_nature_science_skill_has_exact_column_widths():
    text = (
        PLUGIN_DIR / "skills" / "gis-journal-nature-science" / "SKILL.md"
    ).read_text(encoding="utf-8")
    for token in ("89", "120", "183", "57", "121", "184", "5-7 pt", "CVD"):
        assert token in text, token
    assert "lowercase" in text.lower()
    assert "uppercase" in text.lower()
    assert "vector PDF" in text


def test_elsevier_agu_skill_has_exact_widths_and_crameri_maps():
    text = (
        PLUGIN_DIR / "skills" / "gis-journal-elsevier-agu" / "SKILL.md"
    ).read_text(encoding="utf-8")
    for token in (
        "90 mm",
        "140 mm",
        "190 mm",
        "95 mm",
        "crameri_batlow",
        "crameri_roma",
        "crameri_vik",
        "crameri_lajolla",
        "crameri_oslo",
        "crameri_bamako",
        "elsevier_compare_2x1",
        "agu_compare_2x2",
    ):
        assert token in text, token


def test_china_skill_covers_cgcs2000_cjk_and_map_review():
    text = (PLUGIN_DIR / "skills" / "gis-china-standards" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "CGCS2000",
        "EPSG:4490",
        "EPSG:4513",
        "80 mm",
        "165 mm",
        "GB18030",
        "Microsoft YaHei",
        "cn_journal",
        "CHINA_MAP_COMPLIANCE",
        "South China Sea",
    ):
        assert token.lower() in text.lower(), token


def test_multimodal_skill_lists_all_seven_criteria_and_loop():
    text = (PLUGIN_DIR / "skills" / "gis-multimodal-critique" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    criteria = (
        "Map area balance",
        "Title / panel hierarchy",
        "Label legibility & collision",
        "Legend overflow / cleanliness",
        "Graticule / scalebar / north-arrow harmony",
        "CVD-safe contrast",
        "Print legibility at target column width",
    )
    for criterion in criteria:
        assert criterion in text, criterion
    assert "pass / fail" in text.lower()
    assert "re-export" in text.lower()
    assert "seven" in text.lower()
