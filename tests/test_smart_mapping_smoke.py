"""Unit tests for scripts/smart_mapping_smoke.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import smart_mapping_smoke as smoke  # noqa: E402


def test_synthesize_geojson_and_clean_env(tmp_path):
    target = tmp_path / "poly.geojson"
    meta = smoke._synthesize_geojson(target)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert meta["feature_count"] == 12
    assert len(data["features"]) == 12
    props0 = data["features"][0]["properties"]
    for key in ("OBJECTID", "adcode", "const_val", "num_txt", "pop_density"):
        assert key in props0
    assert props0["num_txt"].startswith("0")

    env = smoke._clean_env(Path("D:/Program Files/QGIS"), tmp_path / "gismap-mcp.exe")
    assert env["GISMAP_BACKEND"] == "headless"
    assert env["PYTHONUTF8"] == "1"
    assert "PYTHONPATH" not in env
    assert "VIRTUAL_ENV" not in env


def test_verify_inspect_payload_and_outputs(tmp_path):
    inspect_ok = {
        "sample_rows": [],
        "field_profile": {
            "scan": "full",
            "rows_scanned": 12,
            "fields": [
                {"name": "OBJECTID", "role": "identifier", "eligible": False},
                {"name": "adcode", "role": "code", "eligible": False},
                {"name": "const_val", "role": "constant", "eligible": False},
                {"name": "num_txt", "role": "numeric_text", "eligible": False},
                {"name": "pop_density", "role": "density", "eligible": True},
            ],
        },
        "style_suggestions": {
            "recommended_fields": [{"field": "pop_density", "role": "density"}],
            "ignored_fields": [{"field": "OBJECTID", "reason": "id"}],
            "styles": [
                {
                    "style": {
                        "renderer": "graduated",
                        "field": "pop_density",
                        "classes": 5,
                    },
                    "confidence": 0.9,
                }
            ],
        },
    }
    summary = smoke._verify_inspect_payload(inspect_ok)
    assert summary["chosen_style"]["field"] == "pop_density"

    with pytest.raises(RuntimeError):
        smoke._verify_inspect_payload({**inspect_ok, "sample_rows": [{"fid": 1}]})

    qml = tmp_path / "s.qml"
    qml.write_text("<qgis version='3.44.15'/>", encoding="utf-8")
    qgz = tmp_path / "p.qgz"
    qgz.write_bytes(b"PK\x03\x04qgz")
    png = tmp_path / "m.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    pdf = tmp_path / "m.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    export_payload = {
        "exports": [
            {"format": "png", "path": str(png)},
            {"format": "pdf", "path": str(pdf)},
        ]
    }
    out = smoke._verify_outputs(qml, qgz, export_payload)
    assert out["qml_bytes"] > 0 and out["qgz_bytes"] > 0
    assert set(out["exports"]) == {"png", "pdf"}


def test_run_smoke_drives_fake_stdio_exe(monkeypatch, tmp_path):
    fake_exe = tmp_path / "bin" / "gismap-mcp.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"exe")
    fake_qgis = tmp_path / "qgis"
    fake_qgis.mkdir()
    out_dir = tmp_path / "out"
    seen: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, exe, cwd, env, stderr_path):
            seen["exe"] = exe
            seen["cwd"] = cwd
            seen["env"] = env
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_text("", encoding="utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def request(self, method, params, timeout=180.0):
            if method == "initialize":
                return {
                    "result": {
                        "protocolVersion": smoke.rpc.MCP_PROTOCOL_VERSION,
                        "serverInfo": {"name": "gismap-mcp", "version": "0.9.0"},
                    }
                }
            if method == "tools/list":
                tools = [{"name": n} for n in sorted(smoke.rpc.EXPECTED_TOOLS)]
                return {"result": {"tools": tools}}
            raise AssertionError(method)

        def notify(self, method, params=None):
            seen["notified"] = method

        def call_tool(self, name, arguments, timeout=240.0):
            if name == "check_qgis_environment":
                return {
                    "ok": True,
                    "qgis_version": "3.44.15",
                    "processing_algorithm_count": 440,
                    "processing_providers": ["native", "gdal"],
                }
            if name == "search_qgis_algorithms":
                return {
                    "ok": True,
                    "algorithms": [{"id": "native:slope"}, {"id": "gdal:slope"}],
                    "search_guidance": {"status": "direct"},
                }
            if name == "inspect_layer":
                assert arguments["sample_limit"] == 0
                return {
                    "ok": True,
                    "sample_rows": [],
                    "field_profile": {
                        "scan": "full",
                        "rows_scanned": 12,
                        "fields": [
                            {
                                "name": "OBJECTID",
                                "role": "identifier",
                                "eligible": False,
                            },
                            {"name": "adcode", "role": "code", "eligible": False},
                            {
                                "name": "const_val",
                                "role": "constant",
                                "eligible": False,
                            },
                            {
                                "name": "num_txt",
                                "role": "numeric_text",
                                "eligible": False,
                            },
                            {
                                "name": "pop_density",
                                "role": "density",
                                "eligible": True,
                            },
                        ],
                    },
                    "style_suggestions": {
                        "recommended_fields": [
                            {"field": "pop_density", "role": "density"}
                        ],
                        "styles": [
                            {"style": {"renderer": "graduated", "field": "pop_density"}}
                        ],
                    },
                }
            if name == "style_layer":
                qml_target = Path(arguments["style_path"])
                qml_target.parent.mkdir(parents=True, exist_ok=True)
                qml_target.write_text("<qgis/>", encoding="utf-8")
                return {"ok": True, "style_path": arguments["style_path"]}
            if name == "create_map_layout":
                qgz_target = Path(arguments["project_path"])
                qgz_target.parent.mkdir(parents=True, exist_ok=True)
                qgz_target.write_bytes(b"qgz")
                return {
                    "ok": True,
                    "project_path": arguments["project_path"],
                    "match": {
                        "workflow": "choropleth",
                        "recipe": {"field": "pop_density"},
                    },
                }
            if name == "export_map":
                exp = Path(arguments["output_dir"])
                exp.mkdir(parents=True, exist_ok=True)
                png, pdf = exp / "map.png", exp / "map.pdf"
                png.write_bytes(b"png")
                pdf.write_bytes(b"pdf")
                return {
                    "ok": True,
                    "exports": [
                        {"format": "png", "path": str(png)},
                        {"format": "pdf", "path": str(pdf)},
                    ],
                }
            raise AssertionError(name)

    monkeypatch.setattr(smoke, "_McpStdioClient", _FakeClient)
    report = smoke.run_smoke(fake_exe, out_dir, fake_qgis)
    assert report["ok"] is True
    assert report["tool_count"] == 17
    assert report["environment"]["processing_algorithm_count"] == 440
    assert report["server_info"]["version"] == "0.9.0"
    assert "framework" in report["server_info_note"]
    assert report["input_integrity"]["unchanged"] is True
    assert not Path(seen["cwd"]).is_relative_to(REPO_ROOT)
    assert (out_dir / "smart_mapping_smoke_report.json").is_file()


def test_smoke_rejects_nonempty_out_and_weak_slope_match(monkeypatch, tmp_path):
    fake_exe = tmp_path / "bin" / "gismap-mcp.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"exe")
    fake_qgis = tmp_path / "qgis"
    fake_qgis.mkdir()

    nonempty = tmp_path / "nonempty_out"
    nonempty.mkdir()
    (nonempty / "existing.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="empty or non-existent"):
        smoke.run_smoke(fake_exe, nonempty, fake_qgis)

    empty_dir = tmp_path / "empty_out"
    empty_dir.mkdir()

    class _WeakSlopeClient:
        def __init__(self, exe, cwd, env, stderr_path):
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_text("", encoding="utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def request(self, method, params, timeout=180.0):
            if method == "initialize":
                return {
                    "result": {
                        "protocolVersion": smoke.rpc.MCP_PROTOCOL_VERSION,
                        "serverInfo": {"name": "gismap-mcp", "version": "1.30.0"},
                    }
                }
            if method == "tools/list":
                return {
                    "result": {
                        "tools": [{"name": n} for n in sorted(smoke.rpc.EXPECTED_TOOLS)]
                    }
                }
            raise AssertionError(method)

        def notify(self, method, params=None):
            return None

        def call_tool(self, name, arguments, timeout=240.0):
            if name == "check_qgis_environment":
                return {"ok": True, "processing_algorithm_count": 440}
            if name == "search_qgis_algorithms":
                return {
                    "ok": True,
                    "algorithms": [{"id": "native:dtmslopebasedfilter"}],
                }
            raise AssertionError(name)

    monkeypatch.setattr(smoke, "_McpStdioClient", _WeakSlopeClient)
    with pytest.raises(RuntimeError, match="native:slope or gdal:slope"):
        smoke.run_smoke(fake_exe, empty_dir, fake_qgis)
