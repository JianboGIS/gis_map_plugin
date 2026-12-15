"""Phase 12 productization regressions: case library, docs and client audit."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "phase12_examples.py"

SPEC = importlib.util.spec_from_file_location("phase12_examples", SCRIPT_PATH)
assert SPEC and SPEC.loader
phase12 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(phase12)


def read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Fixtures, client audit, CLI helpers (no QGIS)
# ---------------------------------------------------------------------------
def test_vector_fixtures_are_synthetic_and_valid(tmp_path):
    fixtures = phase12.write_vector_fixtures(tmp_path / "fixtures")
    points = json.loads(fixtures["points"].read_text(encoding="utf-8"))
    study = json.loads(fixtures["study_area"].read_text(encoding="utf-8"))
    assert len(points["features"]) == 5
    assert all(
        feature["properties"]["kind"] == "synthetic" for feature in points["features"]
    )
    assert study["features"][0]["geometry"]["type"] == "Polygon"
    notice = (fixtures["fixtures_dir"] / "SYNTHETIC_DATA.md").read_text(
        encoding="utf-8"
    )
    assert "synthetic" in notice.lower()
    assert "合成数据" in notice
    assert "must not be cited as measured data" in notice


def test_client_config_audit_reads_locations_without_leaking_values(tmp_path):
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    (home / ".dsh").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    command = str(repo / ".venv" / "Scripts" / "gismap-mcp.exe")
    (home / ".dsh" / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "gismap": {
                        "command": command,
                        "type": "stdio",
                        "env": {"PYTHONUTF8": "1", "GISMAP_BACKEND": "auto"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (home / ".codex" / "config.toml").write_text(
        "[mcp_servers.gismap]\n"
        f'command = "{command}"\n'
        'args = []\n'
        "\n[mcp_servers.gismap.env]\n"
        'PYTHONUTF8 = "1"\n'
        'GISMAP_BACKEND = "auto"\n',
        encoding="utf-8",
    )
    audit = phase12.audit_client_configs(home=home, repo=repo)
    assert {"DSH", "Codex CLI"} <= set(audit["configured"])
    entries = {entry["client"]: entry for entry in audit["entries"]}
    assert entries["DSH"]["command"] == "<repo>\\.venv\\Scripts\\gismap-mcp.exe"
    assert entries["Codex CLI"]["command"] == "<repo>\\.venv\\Scripts\\gismap-mcp.exe"
    assert entries["DSH"]["env_keys"] == ["GISMAP_BACKEND", "PYTHONUTF8"]
    dumped = json.dumps(audit, ensure_ascii=False)
    assert '"auto"' not in dumped
    assert str(home) not in dumped
    assert str(repo) not in dumped


def test_run_directory_and_case_selection_are_deterministic(tmp_path):
    first = phase12.fresh_run_dir(tmp_path / "out")
    second = phase12.fresh_run_dir(tmp_path / "out")
    assert first.name == "run_001" and second.name == "run_002"
    assert first.is_absolute() and second.is_absolute()
    assert phase12._select_cases("all") == phase12.CASES
    assert phase12._select_cases("plan, batch") == ("plan", "batch")
    with pytest.raises(SystemExit):
        phase12._select_cases("nonsense")


# ---------------------------------------------------------------------------
# Documentation and skill contracts
# ---------------------------------------------------------------------------
def test_readme_links_the_phase12_guide_and_case_library():
    text = read("README.md")
    for token in (
        "0.9.0",
        "0.8.2",
        "0.8.1",
        "17 MCP tools",
        "docs/phase12-guide.md",
        "scripts/phase12_examples.py",
        "docs/acceptance-0.9.0.md",
        "docs/acceptance-0.8.2.md",
        "docs/guides/field-semantics.md",
        "docs/guides/smart-inspect.md",
        "docs/guides/style-prediction.md",
        "field_profile",
        "style_suggestions",
        'recipe="auto"',
    ):
        assert token in text, token
    assert "Phase 8.5" in text and "Phase 11" in text
    assert "layout_review" in text


def test_client_setup_covers_install_upgrade_rollback_and_diagnosis():
    text = read("docs/client-setup.md")
    for token in (
        "Install, verify, upgrade, roll back",
        "pip install -e",
        "Upgrade",
        "Roll back",
        "Environment diagnosis",
        "check_qgis_environment",
        "GISMAP_QGIS_ROOT",
        "startup_timeout_sec",
        "phase12_examples.py",
        "17 tools",
    ):
        assert token in text, token


def test_chinese_phase12_guide_is_actionable():
    text = read("docs/phase12-guide.md")
    for token in (
        "安装",
        "升级",
        "回滚",
        "环境诊断",
        "客户端",
        "gismap:analysis",
        "execute=false",
        "output_dir",
        "分析报告",
        "审计",
        "layout_review",
        "review_required",
        "manifest.json",
        "consistency.json",
        "合成数据",
        "局限",
        "phase12_examples.py",
    ):
        assert token in text, token
    assert len([line for line in text.splitlines() if line.startswith("## ")]) >= 8


@pytest.mark.parametrize(
    "skill,tokens",
    [
        (
            "gis-spatial-analysis",
            (
                "gismap:analysis",
                "execute=false",
                "output_dir",
                "analysis_report.md",
                "quality_verdict",
                "review_required",
            ),
        ),
        (
            "gis-cartography-layout",
            (
                "layout_review",
                "review_required",
                "preset=\"auto\"",
                "multi-panel",
                "manifest.json",
                "consistency.json",
            ),
        ),
        (
            "gis-multimodal-critique",
            ("layout_review", "coverage", "review_required", "collision"),
        ),
        (
            "gis-china-standards",
            ("gismap:analysis", "analysis_report.md", "CHINA_MAP_COMPLIANCE"),
        ),
        (
            "gis-journal-nature-science",
            ("layout_review", "paper", "manifest.json"),
        ),
        (
            "gis-journal-elsevier-agu",
            ("layout_review", "paper", "manifest.json"),
        ),
    ],
)
def test_skills_teach_phase12_capabilities(skill, tokens):
    text = read(f"plugin/skills/{skill}/SKILL.md")
    for token in tokens:
        assert token in text, (skill, token)


def test_server_descriptions_cover_the_productized_pipeline():
    from gismap_mcp.server import create_server

    server = create_server()
    try:
        tools = {tool.name: tool for tool in server._tool_manager.list_tools()}
    finally:
        server._gismap_manager.close()
    assert len(tools) == 17
    descriptions = {name: tool.description or "" for name, tool in tools.items()}
    assert "layout_review" in descriptions["export_map"]
    assert "layout_review" in descriptions["create_map_layout"]
    assert "output_dir" in descriptions["run_qgis_algorithm"]
    assert "execute=false" in descriptions["run_qgis_algorithm"]
    assert "gismap:analysis" in descriptions["search_qgis_algorithms"]
    assert "paper" in descriptions["create_map_layout"]


# ---------------------------------------------------------------------------
# Real QGIS acceptance (skips when the local runtime is unavailable)
# ---------------------------------------------------------------------------
def _require_qgis():
    from gismap_mcp.qgis_env import QGISEnvironmentError, find_qgis

    try:
        return find_qgis()
    except QGISEnvironmentError as exc:  # pragma: no cover - host dependent
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def real_server():
    install = _require_qgis()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("GISMAP_BACKEND", "headless")
    monkeypatch.setenv("GISMAP_WORKER_POOL", "1")
    monkeypatch.setenv("GISMAP_WORKER_TIMEOUT", "240")
    monkeypatch.setenv("GISMAP_WORKER_STARTUP_TIMEOUT", "180")
    from gismap_mcp.server import create_server

    server = create_server()
    try:
        yield server, install
    finally:
        server._gismap_manager.close()
        monkeypatch.undo()


def _assert_clean_stdout(server):
    backend = server._gismap_manager.get()
    stray = getattr(backend, "stray_stdout", None)
    if callable(stray):
        assert stray() == [], "the worker must never pollute the MCP stdout protocol"


@pytest.mark.integration
def test_real_plan_and_analysis_cases(real_server, tmp_path):
    server, _install = real_server
    fixtures = phase12.write_vector_fixtures(tmp_path / "fixtures")
    plan = phase12.case_plan(server, fixtures, tmp_path / "plan_case")
    assert plan["mode"] == "plan"
    assert plan["goal_kind"] == "proximity_clip"
    assert plan["crs"].startswith("EPSG:")
    assert plan["steps"][-1] == "clip_layer"
    assert plan["files_created"] == 0

    analysis = phase12.case_analysis(
        server, fixtures, tmp_path / "analysis_case", make_map=False
    )
    assert analysis["feature_count"] >= 1
    assert analysis["crs"] == plan["crs"]
    assert analysis["inputs_unchanged"] is True
    assert analysis["report_bytes"] > 0
    assert analysis["quality_verdict"] in {
        "pass",
        "pass_with_warnings",
        "review_required",
    }
    assert Path(analysis["audit_path"]).is_file()
    _assert_clean_stdout(server)


@pytest.mark.integration
def test_real_five_scenario_batch_maps_two_pages(real_server, tmp_path):
    server, install = real_server
    fixtures = phase12.write_vector_fixtures(tmp_path / "fixtures")
    phase12.write_raster_fixtures(fixtures["fixtures_dir"], install)
    detail = phase12.case_batch(
        server, fixtures["fixtures_dir"], tmp_path / "batch_case", 100
    )
    assert detail["pages"] == 2
    assert detail["panel_labels"] == [
        "(a) 2020",
        "(b) 2021",
        "(c) 2022",
        "(d) 2023",
        "(e) 2024",
    ]
    assert detail["manifest_completeness_ok"] is True
    assert detail["thematic_consistent"] == [True]
    for path in detail["outputs"]:
        artifact = Path(path)
        assert artifact.is_file() and artifact.stat().st_size > 0
    assert sorted(detail["png_sizes"]) == [
        "fig01_series_p01.png",
        "fig01_series_p02.png",
    ]
    _assert_clean_stdout(server)


def test_docs_have_no_personal_checkout_paths():
    for relative in ("README.md", "docs/client-setup.md", "docs/phase12-guide.md"):
        text = read(relative)
        assert "geminiworkspace" not in text.casefold()
        assert "F:\\AI\\Projects" not in text
        assert "C:\\Users\\" not in text
        assert os.path.expanduser("~") not in text
