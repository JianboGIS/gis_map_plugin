"""Real QGIS 3.44 integration tests for M3 cartography.

Covers styling (vector + raster + Chinese labels), `.qgz`/`.qpt` layout
generation (single-map, A4 and 2x1 comparison), 300 DPI PNG + PDF + SVG export
with automated blank-image diagnostics, project reopen, user preset overrides
and strict stdout cleanliness.

All artefacts are written to pytest's ``tmp_path`` so the repository stays clean.
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from xml.etree import ElementTree
from pathlib import Path

import pytest

from gismap_mcp.backends.headless import HeadlessWorkerBackend
from gismap_mcp.qgis_env import QGISEnvironmentError, QGISInstallation, find_qgis
from gismap_mcp.server import create_server
from gismap_mcp.utils.presets import load_presets

pytestmark = pytest.mark.integration

CHINESE_TEXT = "\u5317\u4eac\u5e02\u4e13\u9898\u5730\u56fe"
TITLE = "\u4e2d\u56fd\u4e3b\u8981\u57ce\u5e02\u4eba\u53e3\u4e13\u9898\u56fe"
LEGEND = "\u56fe\u4f8b"
SUBTITLE = "\u6570\u636e\u6765\u6e90\uff1a\u793a\u4f8b\u6570\u636e"


def _install_or_skip() -> QGISInstallation:
    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    if installation.python_executable is None and installation.python_wrapper is None:
        pytest.skip("QGIS Python runtime is not available")
    return installation


@pytest.fixture(scope="module")
def qgis_installation() -> QGISInstallation:
    return _install_or_skip()


@pytest.fixture(scope="module")
def backend(qgis_installation):
    worker = HeadlessWorkerBackend(
        qgis_installation, timeout=1200, startup_timeout=1200
    )
    yield worker
    worker.close()


@pytest.fixture(scope="module")
def tools(qgis_installation, backend):
    server = create_server(backend_factory=lambda: backend)
    return {tool.name: tool for tool in server._tool_manager.list_tools()}


def _write_geojson(path: Path, features: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": features},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


CITIES = [
    ("\u5317\u4eac", 116.4074, 39.9042, 21.9, "A"),
    ("\u4e0a\u6d77", 121.4737, 31.2304, 24.9, "B"),
    ("\u5e7f\u5dde", 113.2644, 23.1291, 18.7, "A"),
    ("\u6210\u90fd", 104.0665, 30.5723, 21.2, "C"),
    ("\u897f\u5b89", 108.9398, 34.3416, 13.0, "B"),
    ("\u54c8\u5c14\u6ee8", 126.6425, 45.7567, 10.0, "C"),
    ("\u4e4c\u9c81\u6728\u9f50", 87.6168, 43.8256, 4.1, "D"),
    ("\u62c9\u8428", 91.1322, 29.6604, 0.9, "D"),
]


@pytest.fixture(scope="module")
def sample_data(qgis_installation, tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("gismap-m3")
    points = _write_geojson(
        root / "cities.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": name, "pop": pop, "region": region},
                "geometry": {"type": "Point", "coordinates": [x, y]},
            }
            for name, x, y, pop, region in CITIES
        ],
    )
    east = _write_geojson(
        root / "east.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": name, "pop": pop, "region": region},
                "geometry": {"type": "Point", "coordinates": [x, y]},
            }
            for name, x, y, pop, region in CITIES
            if x >= 110
        ],
    )
    west = _write_geojson(
        root / "west.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": name, "pop": pop, "region": region},
                "geometry": {"type": "Point", "coordinates": [x, y]},
            }
            for name, x, y, pop, region in CITIES
            if x < 110
        ],
    )

    raster = None
    gdal_rasterize = None
    for directory in (qgis_installation.root / "bin", qgis_installation.prefix / "bin"):
        for filename in ("gdal_rasterize.exe", "gdal_rasterize"):
            candidate = directory / filename
            if candidate.is_file():
                gdal_rasterize = candidate
                break
        if gdal_rasterize is not None:
            break
    if gdal_rasterize is None:
        located = shutil.which(
            "gdal_rasterize", path=qgis_installation.build_env().get("PATH")
        )
        gdal_rasterize = Path(located) if located else None
    if gdal_rasterize is not None and gdal_rasterize.is_file():
        candidate = root / "population.tif"
        import subprocess

        subprocess.run(
            [
                str(gdal_rasterize),
                "-a",
                "pop",
                "-tr",
                "0.1",
                "0.1",
                "-a_srs",
                "EPSG:4326",
                "-te",
                "73",
                "18",
                "135",
                "54",
                str(points),
                str(candidate),
            ],
            env=qgis_installation.build_env(),
            capture_output=True,
            text=True,
            timeout=300,
        )
        if candidate.is_file():
            raster = candidate
    return {
        "root": root,
        "points": points,
        "east": east,
        "west": west,
        "raster": raster,
    }


GRADUATED_STYLE = {
    "renderer": "graduated",
    "field": "pop",
    "mode": "jenks",
    "classes": 4,
    "palette": "brewer_ylgnbu",
    "labels": {
        "field": "name",
        "font_size": 8.0,
        "halo": True,
        "placement": "around_point",
    },
}


# --- presets ---------------------------------------------------------------
def test_list_cartography_presets_from_real_worker(backend):
    result = backend.execute("list_cartography_presets", {})
    names = {item["name"] for item in result["layout_presets"]}
    assert {
        "nature_single",
        "standard_a4_landscape",
        "compare_2x1",
        "compare_2x2",
    }.issubset(names)
    palette_names = {item["name"] for item in result["palettes"]}
    assert {"viridis", "cividis", "okabe_ito", "terrain_dem"}.issubset(palette_names)
    assert result["export_formats"] == ["png", "tiff", "pdf", "svg"]
    assert backend.stray_stdout() == []


# --- styling ---------------------------------------------------------------
@pytest.mark.parametrize(
    "style,expected_renderer",
    [
        (
            {"renderer": "single", "color": "#2c7fb8", "labels": {"field": "name"}},
            "single",
        ),
        (
            {"renderer": "categorized", "field": "region", "palette": "okabe_ito"},
            "categorized",
        ),
        (GRADUATED_STYLE, "graduated"),
        (
            {
                "renderer": "heatmap",
                "palette": "inferno",
                "radius": 30,
                "weight_field": "pop",
            },
            "heatmap",
        ),
    ],
)
def test_style_vector_layer_and_save_qml(
    backend, sample_data, tmp_path, style, expected_renderer
):
    target = tmp_path / f"{expected_renderer}.qml"
    result = backend.execute(
        "style_layer",
        {
            "input_path": str(sample_data["points"]),
            "style": style,
            "style_path": str(target),
        },
    )
    assert result["style"]["renderer"] == expected_renderer
    assert Path(result["qml_path"]) == target.resolve()
    content = target.read_text(encoding="utf-8")
    assert "<qgis" in content
    assert "<renderer-v2" in content
    if style.get("labels"):
        assert "labeling" in content
    assert result["font"]["available"] is True
    assert result["font"]["family"]


def test_graduated_modes_all_style_cleanly(backend, sample_data, tmp_path):
    for mode, extra in (
        ("jenks", {}),
        ("equal_interval", {}),
        ("quantile", {}),
        ("pretty", {}),
        ("custom", {"breaks": [0, 5, 15, 30]}),
    ):
        result = backend.execute(
            "style_layer",
            {
                "input_path": str(sample_data["points"]),
                "style": {
                    "renderer": "graduated",
                    "field": "pop",
                    "mode": mode,
                    "classes": 4,
                    "palette": "viridis",
                    **extra,
                },
                "style_path": str(tmp_path / f"grad_{mode}.qml"),
            },
        )
        assert result["style"]["mode"] == mode
        assert len(result["style"]["breaks"]) >= 2
        assert result["style"]["classes"] == len(result["style"]["breaks"]) - 1


def test_chinese_labels_use_cjk_font_fallback(backend, sample_data):
    result = backend.execute(
        "style_layer",
        {
            "input_path": str(sample_data["points"]),
            "style": {
                "renderer": "single",
                "labels": {
                    "field": "name",
                    "font_size": 9,
                    "halo": True,
                    "halo_size": 0.9,
                    "placement": "around_point",
                },
            },
        },
    )
    labeling = result["style"]["labeling"]
    assert labeling["enabled"] is True
    assert labeling["halo"] is True
    assert labeling["font_family"] in {
        # Windows
        "Microsoft YaHei",
        "Microsoft JhengHei",
        "SimHei",
        "SimSun",
        # macOS
        "PingFang SC",
        "Hiragino Sans GB",
        "Heiti SC",
        "Songti SC",
        "STHeiti",
        "Arial Unicode MS",
        # Linux
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "WenQuanYi Zen Hei",
        "Droid Sans Fallback",
        "Sarasa Gothic SC",
        "LXGW WenKai",
    }
    assert backend.stray_stdout() == []


def test_unknown_field_returns_structured_error(backend, sample_data):
    with pytest.raises(Exception):
        backend.execute(
            "style_layer",
            {
                "input_path": str(sample_data["points"]),
                "style": {"renderer": "graduated", "field": "no_such_field"},
            },
        )


def test_raster_pseudocolor_styles_and_saves_qml(backend, sample_data, tmp_path):
    raster = sample_data["raster"]
    if raster is None:
        pytest.skip("gdal_rasterize.exe not available")
    for stretch, extra in (("minmax", {}), ("quantile", {})):
        target = tmp_path / f"raster_{stretch}.qml"
        result = backend.execute(
            "style_layer",
            {
                "input_path": str(raster),
                "style": {
                    "renderer": "singleband_pseudocolor",
                    "palette": "terrain_dem",
                    "stretch": stretch,
                    "classes": 8,
                    **extra,
                },
                "style_path": str(target),
            },
        )
        assert result["style"]["renderer"] == "singleband_pseudocolor"
        assert result["style"]["minimum"] < result["style"]["maximum"]
        assert target.is_file() and target.stat().st_size > 0
    assert backend.stray_stdout() == []


# --- layouts ---------------------------------------------------------------
@pytest.mark.parametrize(
    "preset,expected_maps,expected_px",
    [
        ("nature_single", 1, (1051, 1417)),
        ("standard_a4_landscape", 1, (3507, 2480)),
        ("compare_2x1", 2, (3507, 2480)),
    ],
)
def test_create_map_layout_and_export_300dpi(
    backend, sample_data, tmp_path, preset, expected_maps, expected_px
):
    root = tmp_path / preset
    layers = (
        [
            {
                "path": str(sample_data["east"]),
                "name": "\u4e1c\u90e8\u57ce\u5e02",
                "style": GRADUATED_STYLE,
            },
            {
                "path": str(sample_data["west"]),
                "name": "\u897f\u90e8\u57ce\u5e02",
                "style": {
                    "renderer": "categorized",
                    "field": "region",
                    "palette": "okabe_ito",
                },
            },
        ]
        if preset == "compare_2x1"
        else [
            {
                "path": str(sample_data["points"]),
                "name": "Cities",
                "style": GRADUATED_STYLE,
            }
        ]
    )
    created = backend.execute(
        "create_map_layout",
        {
            "layers": layers,
            "project_path": str(root / "map.qgz"),
            "preset": preset,
            "title": TITLE,
            "subtitle": SUBTITLE,
            "legend_title": LEGEND,
        },
    )
    project = Path(created["project_path"])
    qpt = Path(created["qpt_path"])
    assert project.is_file() and project.suffix == ".qgz"
    assert qpt.is_file() and qpt.suffix == ".qpt"
    assert len(created["layout"]["maps"]) == expected_maps
    assert created["layout"]["all_items_within_page"] is True
    assert created["layout"]["legend"]["visible"] is True
    assert created["layout"]["maps"][0]["north_arrow"]["visible"] is True
    assert created["layout"]["maps"][0]["grid"]["enabled"] is True
    assert created["layout"]["maps"][0]["scale_bar"]["visible"] is True
    assert created["compliance_notice"]["code"] == "CHINA_MAP_COMPLIANCE"

    # .qpt is a real QGIS layout template.  QGIS 3.44 serialises items with
    # numeric type codes: 65639 map, 65641 label, 65642 legend, 65646 scale bar,
    # 65640 picture, 65638 page.
    qpt_text = qpt.read_text(encoding="utf-8")
    assert "<Layout" in qpt_text
    for code in ("65639", "65641", "65642", "65646", "65640"):
        assert f'type="{code}"' in qpt_text, code

    # .qgz stores relative datasources.
    with zipfile.ZipFile(project) as archive:
        names = archive.namelist()
        qgs_name = next(name for name in names if name.endswith(".qgs"))
        xml = archive.read(qgs_name).decode("utf-8", errors="replace")
    datasources = [
        value for value in re.findall(r"<datasource>(.*?)</datasource>", xml) if value
    ]
    assert datasources
    assert all(not re.match(r"^[A-Za-z]:[\\\\/]", value) for value in datasources)
    assert "<Layouts" in xml

    exported = backend.execute(
        "export_map",
        {
            "project_path": str(project),
            "formats": ["png", "pdf", "svg"],
            "dpi": 300,
        },
    )
    assert exported["ok"] is True, exported["layout_problems"]
    assert exported["page_mm"]["width"] == pytest.approx(
        load_presets().layout(preset).width_mm, abs=0.5
    )
    formats = {item["format"]: item for item in exported["exports"]}
    assert set(formats) == {"png", "pdf", "svg"}
    for entry in formats.values():
        assert Path(entry["path"]).is_file()
        assert Path(entry["path"]).stat().st_size > 2000
    png_diag = next(d for d in exported["diagnostics"] if d.get("format") == "png")
    assert png_diag["readable"] is True
    assert png_diag["blank"] is False
    assert png_diag["problems"] == []
    assert png_diag["unique_sampled_colors"] >= 4
    assert png_diag["dark_fraction"] > 0
    assert (png_diag["width_px"], png_diag["height_px"]) == expected_px
    assert exported["layout_ok"] is True
    assert backend.stray_stdout() == []


@pytest.mark.parametrize(
    "preset", ["atlas_detail_2", "atlas_compare_2x2", "journal_detail_pair"]
)
def test_atlas_saved_layout_links_and_shared_legend(
    backend, sample_data, tmp_path, preset
):
    project = tmp_path / f"{preset}.qgz"
    first, second = [115, 39, 118, 41], [112, 22, 114, 24]
    detail = preset in ("atlas_detail_2", "journal_detail_pair")
    boxes = [None, first, second] if detail else [first, first, second, second]
    result = backend.execute("create_map_layout", {
        "layers": [str(sample_data["points"])], "preset": preset,
        "project_path": str(project), "panel_extents": boxes,
        "export": {"formats": ["png"], "dpi": 120},
    })
    assert result["export"]["ok"]
    maps = result["layout"]["maps"]
    assert all(panel["panel_label"]["placement"] == "below" for panel in maps)
    with zipfile.ZipFile(project) as archive:
        root = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    assert len(root.findall(".//LayoutItem[@type='65642']")) == 1
    links = root.findall(".//ComposerMapOverview")
    if detail:
        if preset == "journal_detail_pair":
            assert all(m["leader"]["visible"] for m in maps[1:])
            assert {
                item.get("id") for item in root.findall(".//LayoutItem[@type='65645']")
            } == {"Leader detail_a", "Leader detail_b"}
        targets = {link.get("frameMap") for link in links}
        assert len(targets) == 2
        assert targets <= {
            item.get("uuid") for item in root.findall(".//LayoutItem[@type='65639']")
        }
    else:
        assert not links
        assert maps[0]["extent"] == maps[1]["extent"]
        assert maps[2]["extent"] == maps[3]["extent"]


def test_relief_gamma_preserves_endpoints(backend, sample_data, tmp_path):
    if sample_data["raster"] is None:
        pytest.skip("Requires sample raster")
    target = tmp_path / "gamma.qml"
    backend.execute("style_layer", {
        "input_path": str(sample_data["raster"]), "style_path": str(target),
        "style": {"renderer": "pseudocolor", "gamma": .5, "classes": 4,
                  "min_value": 0, "max_value": 100, "palette": "journal_relief"},
    })
    items = ElementTree.parse(target).findall(".//colorrampshader/item")
    assert [float(i.get("value")) for i in items] == pytest.approx(
        [0, 6.25, 25, 56.25, 100]
    )


def test_series_multiline_review_after_reopening(tools, sample_data, tmp_path):
    create = tools["create_map_layout"].fn
    params = dict(layers=[str(sample_data["points"])], panel_layers=[[0]] * 6,
                  quality_loop={"purpose": "series", "dpi": 150})
    result = create(project_path=str(tmp_path / "six.qgz"), **params)
    assert result["ok"], result
    assert result["quality_loop"]["plan"]["preset"] == "journal_series_6"
    for fmt in ("png", "pdf"):
        review = result["quality_loop"]["final"]["series"][fmt]
        assert review["panels"] == 6 and review["columns"] == 3
        assert review["frame_error_mm"] == 0
    for key in ("north_arrow", "scale_bar"):
        offsets = {(round(m[key]["x_mm"] - m["rect_mm"]["x_mm"], 3),
                    round(m[key]["y_mm"] - m["rect_mm"]["y_mm"], 3))
                   for m in result["layout"]["maps"] if m[key]["visible"]}
        assert len(offsets) <= 1
    params["panel_layers"][-1] = []
    assert not create(project_path=str(tmp_path / "empty.qgz"), **params)["ok"]


def test_journal_series_checks_thematic_breaks(tools, sample_data, tmp_path):
    if sample_data["raster"] is None:
        pytest.skip("Requires sample raster")
    layers = [{"path": str(sample_data["raster"]), "name": f"Date {i}",
               "style": {"renderer": "pseudocolor", "min_value": 0, "max_value": 100}}
              for i in range(3)]
    create = tools["create_map_layout"].fn
    opts = dict(layers=layers, panel_layers=[[0], [1], [2]], preset="journal_series_3")
    result = create(project_path=str(tmp_path / "valid.qgz"), **opts)
    assert result["ok"], result
    assert len(result["layout"]["legend"]["layers"]) == 1
    layers[2]["style"]["max_value"] = 80
    invalid = create(project_path=str(tmp_path / "bad.qgz"), **opts)
    assert not invalid["ok"] and "matching raster" in str(invalid)


def test_projected_comparison_gutter_ticks_share_pixel_rows(backend, tmp_path):
    from PIL import Image

    data = tmp_path / "utm.geojson"
    data.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32649"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [430000, 2980000]},
                    }
                ],
            }
        ),
        encoding="utf8",
    )
    box = [285000, 2870000, 532000, 3180000]
    created = backend.execute("create_map_layout", {
        "layers": [str(data)], "preset": "auto", "panel_extents": [box, box],
        "project_path": str(tmp_path / "paired.qgz"),
    })
    maps = created["layout"]["maps"]
    assert len(maps[0]["grid"]["shared_latitudes"]) >= 2
    result = backend.execute("export_map", {"project_path": created["project_path"],
                                             "formats": ["png"], "dpi": 300})
    im = Image.open(result["exports"][0]["path"]).convert("RGB")
    rows = []
    for i, panel in enumerate(maps):
        r = panel["rect_mm"]
        x = round((r["x_mm"] + (.9 if i else r["width_mm"] - .9)) * 300 / 25.4)
        ys = range(round(r["y_mm"] * 300 / 25.4) + 5,
                   round((r["y_mm"] + r["height_mm"]) * 300 / 25.4) - 5)
        rows.append([y for y in ys if max(im.getpixel((x, y))) < 50])
    assert len(rows[0]) >= 4 and rows[0] == rows[1]


def test_project_reopens_with_layers_and_layout(backend, sample_data, tmp_path):
    project = tmp_path / "reopen" / "map.qgz"
    backend.execute(
        "create_map_layout",
        {
            "layers": [{"path": str(sample_data["points"]), "style": GRADUATED_STYLE}],
            "project_path": str(project),
            "preset": "nature_single",
            "title": TITLE,
        },
    )
    reopened = backend.execute(
        "export_map",
        {
            "project_path": str(project),
            "layout_name": "nature_single",
            "formats": ["png"],
            "dpi": 150,
        },
    )
    assert reopened["ok"] is True
    assert reopened["project_metadata"]["has_layout"] is True
    assert reopened["project_metadata"]["uses_relative_paths"] is True
    assert reopened["project_metadata"]["datasources"]
    assert reopened["layout_name"] == "nature_single"


def test_export_at_600_dpi_for_nature_single(backend, sample_data, tmp_path):
    project = tmp_path / "dpi600" / "map.qgz"
    backend.execute(
        "create_map_layout",
        {
            "layers": [{"path": str(sample_data["points"]), "style": GRADUATED_STYLE}],
            "project_path": str(project),
            "preset": "nature_single",
            "title": TITLE,
        },
    )
    exported = backend.execute(
        "export_map", {"project_path": str(project), "formats": ["png"], "dpi": 600}
    )
    assert exported["ok"] is True
    diag = exported["diagnostics"][0]
    # QGIS rounds page pixels to the nearest integer; 120 mm @600 dpi is
    # 2834.6 px, which the exporter rounds down to 2834.
    assert diag["width_px"] == 2102
    assert abs(diag["height_px"] - 2835) <= 1
    assert diag["blank"] is False


def test_custom_user_preset_override_is_used(
    backend, qgis_installation, sample_data, tmp_path
):
    preset_dir = tmp_path / "presets"
    preset_dir.mkdir()
    (preset_dir / "layout_presets.json").write_text(
        json.dumps(
            {
                "presets": {
                    "lab_poster": {
                        "label": "Lab poster",
                        "category": "custom",
                        "page": {"width_mm": 140, "height_mm": 100},
                        "margins_mm": {"top": 4, "right": 4, "bottom": 4, "left": 4},
                        "dpi": 300,
                        "fonts": {
                            "title_pt": 12,
                            "legend_pt": 7,
                            "label_pt": 7,
                            "grid_pt": 5,
                        },
                        "columns": 1,
                        "rows": 1,
                        "title": {"visible": True, "height_mm": 10},
                        "north_arrow": {
                            "visible": True,
                            "anchor": "bottom-right",
                            "size_mm": 10,
                        },
                        "scale_bar": {"visible": True, "anchor": "bottom-right"},
                        "legend": {
                            "visible": True,
                            "position": "right",
                            "width_mm": 40,
                        },
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # The worker environment is captured when the subprocess is spawned, so a
    # fresh backend is created with GISMAP_PRESETS_DIR set (the shared
    # module-scoped backend already started without it).
    import os

    worker = HeadlessWorkerBackend(
        installation=backend.installation,
        timeout=1200,
        startup_timeout=1200,
        env={**os.environ, "GISMAP_PRESETS_DIR": str(preset_dir)},
    )
    try:
        created = worker.execute(
            "create_map_layout",
            {
                "layers": [
                    {"path": str(sample_data["points"]), "style": GRADUATED_STYLE}
                ],
                "project_path": str(tmp_path / "custom" / "map.qgz"),
                "preset": "lab_poster",
                "title": (
                    "Regional distribution of the sample population and spatial "
                    "variation"
                ),
            },
        )
        assert created["preset"] == "lab_poster"
        assert created["layout"]["page"]["width_mm"] == 140.0
        assert created["layout"]["page"]["height_mm"] == 100.0
        actions = {change["action"] for change in created["layout"]["adjustments"]}
        assert {"move_north_arrow", "fit_text"} <= actions
        exported = worker.execute(
            "export_map",
            {
                "project_path": created["project_path"],
                "formats": ["png"],
                "dpi": 300,
            },
        )
        assert exported["ok"] is True
        diag = exported["diagnostics"][0]
        assert abs(diag["width_px"] - 1654) <= 1
        assert abs(diag["height_px"] - 1181) <= 1
        audit = exported["exports"][0]["review"]
        assert audit["adjustments"][0]["to_pt"] < 12
        assert not any(
            issue["code"] in ("layout_overlap", "text_overflow")
            for issue in audit["warnings"]
        )
        assert worker.stray_stdout() == []
    finally:
        worker.close()


def test_custom_qml_style_is_applied_when_building_project(
    backend, sample_data, tmp_path
):
    qml = tmp_path / "published.qml"
    backend.execute(
        "style_layer",
        {
            "input_path": str(sample_data["points"]),
            "style": {
                "renderer": "categorized",
                "field": "region",
                "palette": "brewer_set2",
                "labels": {"field": "name", "font_size": 8},
            },
            "style_path": str(qml),
        },
    )
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [{"path": str(sample_data["points"]), "style": str(qml)}],
            "project_path": str(tmp_path / "qml" / "map.qgz"),
            "preset": "compare_2x1",
            "title": TITLE,
        },
    )
    assert created["layers"][0]["style"]["renderer"] == "qml"
    exported = backend.execute(
        "export_map",
        {"project_path": created["project_path"], "formats": ["png"], "dpi": 200},
    )
    assert exported["ok"] is True
    assert exported["diagnostics"][0]["blank"] is False


@pytest.mark.parametrize("shape", ["west", "east", "full"])
def test_smart_legend_tracks_available_space(backend, tmp_path, shape):
    corners = {
        "west": [[0, 1], [0, .6], [.45, .6], [.45, 0], [1, 0], [1, 1], [0, 1]],
        "east": [[0, 1], [0, 0], [.55, 0], [.55, .6], [1, .6], [1, 1], [0, 1]],
        "full": [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]],
    }
    source = _write_geojson(tmp_path / "mask.geojson", [{
        "type": "Feature", "properties": {"name": shape},
        "geometry": {"type": "Polygon", "coordinates": [corners[shape]]},
    }])
    result = backend.execute("create_map_layout", {
        "layers": [{"path": str(source), "name": "Zone",
                    "style": {"renderer": "single", "color": "#217c95"}}],
        "project_path": str(tmp_path / "smart.qgz"),
        "preset": "cn_journal_double_portrait",
        "export": {"formats": ["png"], "dpi": 120},
    })
    assert result["export"]["ok"]
    panel = result["layout"]["maps"][0]
    if shape == "full":
        assert "legend" not in panel
        assert result["layout"]["legend"]["visible"]
    else:
        assert panel["legend"]["placement"] == "inside"
        rect = panel["rect_mm"]
        legend = panel["legend"]
        assert legend["y_mm"] > rect["y_mm"] + rect["height_mm"] * .4
        if shape == "west":
            assert (
                legend["x_mm"] + legend["width_mm"]
                < rect["x_mm"] + rect["width_mm"] * 0.45
            )
        else:
            assert legend["x_mm"] > rect["x_mm"] + rect["width_mm"] * .55


def test_non_china_extent_has_no_compliance_notice(backend, tmp_path):
    abroad = _write_geojson(
        tmp_path / "abroad.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": "Paris", "pop": 2.1},
                "geometry": {"type": "Point", "coordinates": [2.35, 48.85]},
            },
            {
                "type": "Feature",
                "properties": {"name": "Berlin", "pop": 3.6},
                "geometry": {"type": "Point", "coordinates": [13.4, 52.5]},
            },
        ],
    )
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [str(abroad)],
            "project_path": str(tmp_path / "eu" / "map.qgz"),
            "preset": "standard_a4_landscape",
            "title": "Europe",
        },
    )
    assert created["compliance_notice"] is None


def test_m4_journal_presets_export_with_panel_labels(backend, sample_data, tmp_path):
    """Elsevier, AGU and Chinese journal presets render with real QGIS."""

    cases = (
        ("elsevier_double", ["a"]),
        ("elsevier_compare_2x1", ["a", "b"]),
        ("agu_compare_2x2", ["a", "b", "c", "d"]),
        ("cn_journal_compare_2x1", ["(a)", "(b)"]),
    )
    for preset, labels in cases:
        root = tmp_path / "m4" / preset
        created = backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {
                        "path": str(sample_data["east"]),
                        "name": "East",
                        "style": GRADUATED_STYLE,
                    },
                    {
                        "path": str(sample_data["west"]),
                        "name": "West",
                        "style": GRADUATED_STYLE,
                    },
                ],
                "project_path": str(root / "map.qgz"),
                "preset": preset,
                "title": TITLE,
                "subtitle": SUBTITLE,
                "panel_labels": labels,
            },
        )
        assert created["layout"]["all_items_within_page"] is True, preset
        assert [item["text"] for item in created["layout"]["panel_labels"]] == labels
        assert all(item["bold"] is True for item in created["layout"]["panel_labels"])
        if preset == "cn_journal_compare_2x1":
            for panel in created["layout"]["maps"]:
                rect = panel["rect_mm"]
                assert (
                    panel["panel_label"]["rect_mm"]["y_mm"]
                    > rect["y_mm"] + rect["height_mm"]
                )
                assert panel["grid"]["frame"] == "interior_ticks"
        exported = backend.execute(
            "export_map",
            {
                "project_path": created["project_path"],
                "formats": ["png", "pdf"],
                "dpi": 300,
            },
        )
        assert exported["ok"] is True, (preset, exported["layout_problems"])
        png = next(item for item in exported["exports"] if item["format"] == "png")
        diag = next(d for d in exported["diagnostics"] if d.get("format") == "png")
        assert diag["blank"] is False
        assert diag["problems"] == []
        assert Path(png["path"]).stat().st_size > 5000
    assert backend.stray_stdout() == []


def _sample_panel_colors(
    png_path: Path, rect_mm: dict, dpi: int = 300
) -> list[tuple[int, int, int]]:
    """Return a coarse color sample of the interior of one map panel."""

    from PIL import Image

    image = Image.open(png_path).convert("RGB")
    scale = dpi / 25.4
    # Inset 12% so the frame, ticks, badge, scale bar and north arrow are
    # excluded and only map data remains.
    inset_x = rect_mm["width_mm"] * 0.12
    inset_y = rect_mm["height_mm"] * 0.12
    x0 = int((rect_mm["x_mm"] + inset_x) * scale)
    y0 = int((rect_mm["y_mm"] + inset_y) * scale)
    x1 = int((rect_mm["x_mm"] + rect_mm["width_mm"] - inset_x) * scale)
    y1 = int((rect_mm["y_mm"] + rect_mm["height_mm"] - inset_y) * scale)
    crop = image.crop((x0, y0, x1, y1))
    # Downsample to a coarse grid so individual graticule ticks do not
    # dominate the comparison.
    crop = crop.resize((40, 24), Image.BILINEAR)
    # Pillow 13+ deprecates getdata(); iterate the raw RGB buffer instead and
    # return a list of (r, g, b) tuples.
    raw = crop.convert("RGB").tobytes("raw", "RGB")
    return [tuple(raw[index : index + 3]) for index in range(0, len(raw), 3)]


def _write_covering_grid(path: Path, *, offset: float) -> Path:
    """Write a coarse polygon grid covering the whole 75-135 E / 20-53 N box."""

    features = []
    index = 0
    for lon in range(75, 135, 5):
        for lat in range(20, 53, 5):
            index += 1
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "cell_id": index,
                        "value": float(index + offset),
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [lon, lat],
                                [lon + 5, lat],
                                [lon + 5, lat + 5],
                                [lon, lat + 5],
                                [lon, lat],
                            ]
                        ],
                    },
                }
            )
    return _write_geojson(path, features)


def test_elsevier_compare_panels_render_different_layers(
    backend, sample_data, tmp_path
):
    """Panel a must draw Batlow's layer and panel b Vik's layer (ISSUE-044).

    Both panels used to render the same top layer because QgsLayoutItemMap was
    never given a per-panel layer set.  This test exports the real map and
    compares the rendered pixels of the two panels.
    """

    batlow = _write_covering_grid(
        tmp_path / "compare_data" / "batlow.geojson", offset=0.0
    )
    vik = _write_covering_grid(tmp_path / "compare_data" / "vik.geojson", offset=3.0)
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(batlow),
                    "name": "Batlow",
                    "style": {
                        "renderer": "graduated",
                        "field": "value",
                        "mode": "equal_interval",
                        "classes": 6,
                        "palette": "crameri_batlow",
                    },
                    "panel": 0,
                },
                {
                    "path": str(vik),
                    "name": "Vik",
                    "style": {
                        "renderer": "graduated",
                        "field": "value",
                        "mode": "equal_interval",
                        "classes": 6,
                        "palette": "crameri_vik",
                    },
                    "panel": 1,
                },
            ],
            "project_path": str(tmp_path / "compare" / "map.qgz"),
            "preset": "elsevier_compare_2x1",
            "title": TITLE,
            "panel_labels": ["a", "b"],
        },
    )
    maps = created["layout"]["maps"]
    assert len(maps) == 2
    assert maps[0]["layer_names"] == ["Batlow"]
    assert maps[1]["layer_names"] == ["Vik"]
    assert maps[0]["rect_mm"]["width_mm"] == pytest.approx(
        maps[1]["rect_mm"]["width_mm"], abs=0.01
    )

    exported = backend.execute(
        "export_map",
        {"project_path": created["project_path"], "formats": ["png"], "dpi": 300},
    )
    assert exported["ok"] is True, exported["layout_problems"]
    png = next(item["path"] for item in exported["exports"] if item["format"] == "png")
    panel_a = _sample_panel_colors(Path(png), maps[0]["rect_mm"])
    panel_b = _sample_panel_colors(Path(png), maps[1]["rect_mm"])
    assert panel_a and panel_b
    # Identical layers produced pixel-identical panels; require a large
    # difference in both the mean colour and the per-pixel mismatch count.
    differing = sum(
        1
        for left, right in zip(panel_a, panel_b)
        if max(abs(a - b) for a, b in zip(left, right)) > 12
    )
    assert differing > len(panel_a) * 0.25, differing
    mean_a = tuple(sum(channel) / len(panel_a) for channel in zip(*panel_a))
    mean_b = tuple(sum(channel) / len(panel_b) for channel in zip(*panel_b))
    assert max(abs(a - b) for a, b in zip(mean_a, mean_b)) > 10
    # Each panel must be a real multi-class ramp, and their dominant colours
    # must differ: identical layers would give the same dominant colour.
    dominant_a = max(set(panel_a), key=panel_a.count)
    dominant_b = max(set(panel_b), key=panel_b.count)
    assert dominant_a != dominant_b
    assert len(set(panel_a)) > 3 and len(set(panel_b)) > 3


def test_m4_bottom_legends_are_not_clipped(backend, sample_data, tmp_path):
    """Every legend entry stays inside the page and the legend frame (ISSUE-044)."""

    for preset in ("elsevier_double", "elsevier_compare_2x1", "cn_journal_double"):
        created = backend.execute(
            "create_map_layout",
            {
                "layers": [
                    {
                        "path": str(sample_data["east"]),
                        "name": "East",
                        "style": GRADUATED_STYLE,
                    },
                    {
                        "path": str(sample_data["west"]),
                        "name": "West",
                        "style": GRADUATED_STYLE,
                    },
                ],
                "project_path": str(tmp_path / "legend" / preset / "map.qgz"),
                "preset": preset,
                "title": TITLE,
            },
        )
        legend = created["layout"]["legend"]
        assert legend["visible"] is True, preset
        assert legend["split_layer"] is False, preset
        assert legend["height_mm"] >= (legend["content_height_mm"] or 0.0) - 0.5, preset
        assert created["layout"]["all_items_within_page"] is True, preset
        exported = backend.execute(
            "export_map",
            {"project_path": created["project_path"], "formats": ["png"], "dpi": 200},
        )
        assert exported["ok"] is True, (preset, exported["layout_problems"])
        assert exported["layout_ok"] is True, preset
    assert backend.stray_stdout() == []


def test_panel_labels_can_be_overridden_at_layout_build(backend, sample_data, tmp_path):
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [str(sample_data["points"])],
            "project_path": str(tmp_path / "override" / "map.qgz"),
            "preset": "elsevier_compare_2x1",
            "title": TITLE,
            "panel_labels": ["A", "B"],
        },
    )
    assert [item["text"] for item in created["layout"]["panel_labels"]] == ["A", "B"]
    assert created["layout"]["panel_labels"][0]["rect_mm"]["x_mm"] > 0
    assert created["layout"]["panel_labels"][0]["rect_mm"]["y_mm"] > 0
    assert backend.stray_stdout() == []


def test_crameri_palette_is_honoured_by_style_layer(backend, sample_data):
    result = backend.execute(
        "style_layer",
        {
            "input_path": str(sample_data["points"]),
            "style": {
                "renderer": "graduated",
                "field": "pop",
                "mode": "equal_interval",
                "classes": 5,
                "palette": "crameri_batlow",
            },
        },
    )
    assert result["style"]["palette"] == "crameri_batlow"
    assert len(result["style"]["colors"]) >= 5
    assert backend.stray_stdout() == []


def test_mcp_server_end_to_end_cartography(qgis_installation, sample_data, tmp_path):
    worker = HeadlessWorkerBackend(
        qgis_installation, timeout=1200, startup_timeout=1200
    )
    try:
        server = create_server(backend_factory=lambda: worker)
        tools = {tool.name: tool for tool in server._tool_manager.list_tools()}
        assert len(tools) == 17

        styled = tools["style_layer"].fn(
            input_path=str(sample_data["points"]),
            style=GRADUATED_STYLE,
            style_path=str(tmp_path / "e2e.qml"),
        )
        assert styled["ok"] is True, styled
        assert Path(styled["qml_path"]).is_file()

        created = tools["create_map_layout"].fn(
            layers=[{"path": str(sample_data["points"]), "style": GRADUATED_STYLE}],
            project_path=str(tmp_path / "e2e" / "map.qgz"),
            preset="nature_single",
            title=TITLE,
        )
        assert created["ok"] is True, created
        assert created["compliance_notice"]["code"] == "CHINA_MAP_COMPLIANCE"

        exported = tools["export_map"].fn(
            project_path=created["project_path"], formats=["png", "pdf"], dpi=300
        )
        assert exported["ok"] is True
        assert Path(exported["exports"][0]["path"]).is_file()
        assert worker.stray_stdout() == []
    finally:
        worker.close()


def test_all_exports_are_non_empty_and_png_is_not_blank(backend, sample_data, tmp_path):
    """The exported PNG must contain real ink, not an all-white page."""

    project = tmp_path / "variance" / "map.qgz"
    backend.execute(
        "create_map_layout",
        {
            "layers": [{"path": str(sample_data["points"]), "style": GRADUATED_STYLE}],
            "project_path": str(project),
            "preset": "standard_a4_landscape",
            "title": TITLE,
            "subtitle": SUBTITLE,
        },
    )
    exported = backend.execute(
        "export_map",
        {
            "project_path": str(project),
            "formats": ["png", "tiff", "pdf", "svg"],
            "dpi": 300,
        },
    )
    assert exported["ok"] is True
    by_format = {entry["format"]: entry for entry in exported["exports"]}
    assert by_format["png"]["size_bytes"] > 20_000
    assert by_format["tiff"]["size_bytes"] > 20_000
    assert by_format["pdf"]["size_bytes"] > 5_000
    assert by_format["svg"]["size_bytes"] > 5_000

    raster_diagnostics = [
        item for item in exported["diagnostics"] if item.get("width_px") is not None
    ]
    assert len(raster_diagnostics) == 2
    for diag in raster_diagnostics:
        assert diag["blank"] is False, diag
        assert diag["unique_sampled_colors"] >= 4
        assert diag["dominant_fraction"] < 0.999

    svg = Path(by_format["svg"]["path"]).read_text(encoding="utf-8", errors="replace")
    assert "<svg" in svg
    assert "QgsLayoutItemMap" not in svg

    # PDF text must be real, searchable text with embedded CJK font subsets
    # (ISSUE-033): QGIS defaults to outlines, which hides fonts entirely.
    import re
    import zlib

    raw = Path(by_format["pdf"]["path"]).read_bytes()
    blob = raw
    for match in re.finditer(rb"stream\r?\n", raw):
        start = match.end()
        end = raw.find(b"endstream", start)
        if end < 0:
            continue
        try:
            blob += zlib.decompress(raw[start:end].rstrip(b"\r\n"))
        except Exception:
            continue
    fonts = set(re.findall(rb"/BaseFont\s*/([^\s/>]+)", blob))
    assert fonts, "PDF has no fonts: text was flattened to outlines"
    assert b"/FontFile" in blob, "PDF fonts are not embedded"
    assert blob.count(b"BT") > 0, "PDF has no text objects"


def test_custom_qpt_template_layout_round_trip(backend, sample_data, tmp_path):
    """A generated .qpt must be usable as a user template for a new project."""

    seed = backend.execute(
        "create_map_layout",
        {
            "layers": [str(sample_data["points"])],
            "project_path": str(tmp_path / "seed" / "seed.qgz"),
            "preset": "science_double",
        },
    )
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(sample_data["points"]),
                    "name": "Cities",
                    "style": {
                        "renderer": "single",
                        "color": "#1b9e77",
                        "labels": {"field": "name"},
                    },
                }
            ],
            "project_path": str(tmp_path / "custom" / "map.qgz"),
            "template_path": seed["qpt_path"],
            "layout_name": "custom_from_qpt",
            "title": TITLE,
            "subtitle": SUBTITLE,
        },
    )
    assert created["preset"] is None
    assert created["template_path"] == seed["qpt_path"]
    assert created["layout"]["items"] >= 5
    exported = backend.execute(
        "export_map",
        {"project_path": created["project_path"], "formats": ["png"], "dpi": 200},
    )
    assert exported["ok"] is True
    assert exported["diagnostics"][0]["blank"] is False
    assert exported["page_mm"]["width"] == pytest.approx(120.0)
    assert backend.stray_stdout() == []


def test_layer_style_path_writes_qml_when_building_project(
    backend, sample_data, tmp_path
):
    """`style_path` on a layer entry exports a reusable .qml next to the project."""

    qml = tmp_path / "saved" / "cities.qml"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(sample_data["points"]),
                    "style": {
                        "renderer": "categorized",
                        "field": "region",
                        "palette": "brewer_set2",
                    },
                    "style_path": str(qml),
                }
            ],
            "project_path": str(tmp_path / "proj" / "map.qgz"),
            "preset": "ieee_double",
            "title": TITLE,
        },
    )
    assert created["layers"][0]["qml_path"] == str(qml.resolve())
    assert qml.is_file() and qml.stat().st_size > 0
    assert "<renderer-v2" in qml.read_text(encoding="utf-8")
    assert backend.stray_stdout() == []


def test_hidden_layer_is_excluded_from_legend(backend, sample_data, tmp_path):
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(sample_data["east"]),
                    "name": "East",
                    "style": GRADUATED_STYLE,
                },
                {
                    "path": str(sample_data["west"]),
                    "name": "West hidden",
                    "visible": False,
                    "style": {
                        "renderer": "categorized",
                        "field": "region",
                        "palette": "okabe_ito",
                    },
                },
            ],
            "project_path": str(tmp_path / "legend" / "map.qgz"),
            "preset": "standard_a4_landscape",
            "title": TITLE,
        },
    )
    legend = created["layout"]["legend"]
    assert legend["layers"] == ["East"]
    assert created["visible_layers"] == ["East"]
    exported = backend.execute(
        "export_map",
        {"project_path": created["project_path"], "formats": ["png"], "dpi": 200},
    )
    assert exported["ok"] is True


def test_projected_cgcs2000_layout_uses_projected_extent_and_degree_grid(
    backend, tmp_path
):
    """Projected CGCS2000 layers must zoom to metres while keeping degree grids
    (ISSUE-057)."""

    poly = _write_geojson(
        tmp_path / "src" / "hunan_box.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": "\u957f\u682a\u6f6d"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [112.6, 27.6],
                            [113.6, 27.6],
                            [113.6, 28.5],
                            [112.6, 28.5],
                            [112.6, 27.6],
                        ]
                    ],
                },
            }
        ],
    )
    projected = tmp_path / "proj" / "regions_4526.gpkg"
    backend.execute(
        "reproject_layer",
        {
            "input_path": str(poly),
            "target_crs": "EPSG:4526",
            "output_path": str(projected),
        },
    )
    project = tmp_path / "proj_layout" / "map.qgz"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(projected),
                    "name": "Regions",
                    "style": {
                        "renderer": "single",
                        "color": "#2C7FB8",
                        "stroke_color": "#0F172A",
                    },
                }
            ],
            "project_path": str(project),
            "preset": "cn_journal_double",
            "title": TITLE,
        },
    )
    assert created["compliance_notice"]["code"] == "CHINA_MAP_COMPLIANCE"
    map_report = created["layout"]["maps"][0]
    assert map_report["extent"][0] > 1_000_000.0
    assert map_report["grid"]["interval_deg"] <= 5.0
    assert map_report["scale_bar"]["units"] == "km"

    exported = backend.execute(
        "export_map", {"project_path": str(project), "formats": ["png"], "dpi": 150}
    )
    assert exported["ok"] is True
    png_path = Path(exported["exports"][0]["path"])

    from PIL import Image

    with Image.open(png_path) as image:
        rgb = image.convert("RGB")
        w, h = rgb.size
        # Sample inside the map frame center (not legend/title) to verify rendered
        # polygons.
        non_white = 0
        for y in range(int(h * 0.18), int(h * 0.58), 6):
            for x in range(int(w * 0.15), int(w * 0.85), 6):
                r, g, b = rgb.getpixel((x, y))
                if r < 245 or g < 245 or b < 245:
                    non_white += 1
        assert non_white > 100
    assert backend.stray_stdout() == []


def test_ranked_peak_labels_deduplicate_names_before_limiting(tools, tmp_path):
    peaks = _write_geojson(
        tmp_path / "peaks.geojson",
        [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [111 + index, 28]},
                "properties": {"name": name, "elevation": height},
            }
            for index, (name, height) in enumerate(
                [("Hill", 120), ("Peak", 800), ("Peak", 650), ("Ridge", 500)]
            )
        ],
    )
    result = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "peaks.qgz"),
        layers=[
            {
                "path": str(peaks),
                "labels": {"role": "peak", "rank_field": "elevation", "limit": 2},
            }
        ],
    )
    assert result["ok"], result
    labels = result["layers"][0]["style"]["labeling"]
    assert labels["field"] == "name"
    assert labels["role"] == "peak"
    assert labels["filter"] == "$id IN (1,3)"


def test_geographic_groups_and_waterway_styles(tools, tmp_path):
    points = _write_geojson(
        tmp_path / "cities.geojson",
        [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [111 + i, 28.3]},
                "properties": {"name": name, "parent": parent, "score": score},
            }
            for i, (name, parent, score) in enumerate(
                [("A", 1, 9), ("B", 1, 8), ("A", 2, 2)]
            )
        ],
    )
    line = _write_geojson(
        tmp_path / "water.geojson",
        [
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[111, 27], [113, 27.5]],
                },
                "properties": {"name": "River"},
            }
        ],
    )
    layers = [
        {
            "path": str(points),
            "name": "Cities",
            "style": {
                "renderer": "single",
                "labels": {
                    "role": "city",
                    "group_field": "parent",
                    "limit": 2,
                    "spread_points": True,
                    "rank_field": "score",
                },
            },
        },
        {
            "path": str(line),
            "name": "Water",
            "style": {
                "renderer": "single",
                "color": "#20698a",
                "casing_mm": 0.1,
                "labels": {"role": "tributary", "repeat_mm": 200},
            },
        },
    ]
    result = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "geo.qgz"),
        preset="journal_study_area",
        layers=layers,
    )
    assert result["ok"], result
    cities, water = [item["style"] for item in result["layers"]]
    assert cities["labeling"]["filter"] == "$id IN (0,2)"
    assert cities["labeling"]["placement"] == "ordered_points"
    assert water["casing_mm"] == .1
    assert water["labeling"]["line_side"] == "either"
    assert water["labeling"]["repeat_mm"] == 200
    exported = tools["export_map"].fn(
        project_path=result["project_path"], formats=["png"], dpi=150
    )
    reviewed = exported["exports"][0]["review"]["maps"][0]
    assert {item["name"]: item["placed"] for item in reviewed["label_layers"]} == {
        "Cities": 2,
        "Water": 1,
    }
    layers[1]["style"]["labels"]["line_side"] = "invalid"
    error = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "bad.qgz"), layers=layers
    )
    assert not error["ok"] and "line_side" in str(error)


def test_ranked_recipe_links_real_print_labels(tools, tmp_path):
    source = tmp_path / "units.geojson"
    features = []
    for i in range(4):
        y = 2900000 + i * 3000
        ring = [
            [600000, y],
            [602000, y],
            [602000, y + 2900],
            [600000, y + 2900],
            [600000, y],
        ]
        features.append(
            dict(
                type="Feature",
                properties=dict(name=f"V{i}", a=i, b=2, c=3),
                geometry=dict(type="Polygon", coordinates=[ring]),
            )
        )
    source.write_text(
        json.dumps(
            dict(
                type="FeatureCollection",
                features=features,
                crs=dict(type="name", properties=dict(name="EPSG:32649")),
            )
        )
    )
    original = source.read_bytes()
    planned = tools["create_map_layout"].fn(
        layers=[str(source)],
        project_path=str(tmp_path / "dry" / "map.qgz"),
        recipe=dict(
            name="auto",
            request="排名",
            plan_only=True,
            components=dict(a="A", b="B", c="C"),
            unit="ha",
        ),
    )
    assert planned["ok"] and planned["match"]["workflow"] == "ranked", planned
    assert not (tmp_path / "dry").exists()
    ambiguous = tools["create_map_layout"].fn(
        layers=[str(source)],
        project_path=str(tmp_path / "ambiguous.qgz"),
        recipe="auto",
    )
    assert ambiguous["error"]["code"] == "MAP_INPUT_REQUIRED", ambiguous
    assert not (tmp_path / "ambiguous.qgz").exists()
    summed = tmp_path / "sums.geojson"
    content = json.loads(original)
    for f in content["features"]:
        a, b, c = [f["properties"][k] for k in ("a", "b", "c")]
        f["properties"] = dict(
            name=f["properties"]["name"], a_ha=a, b_ha=b, c_ha=c, total_ha=a + b + c
        )
    summed.write_text(json.dumps(content))
    def plan_sums():
        return tools["create_map_layout"].fn(
            layers=[str(summed)], project_path=str(tmp_path / "sum.qgz"),
            recipe=dict(name="auto", plan_only=True))
    good = plan_sums()
    assert good["ok"] and good["match"]["workflow"] == "ranked", good
    content["features"][2]["properties"]["total_ha"] += 10
    bad = tmp_path / "bad.geojson"
    bad.write_text(json.dumps(content))
    summed = bad
    assert plan_sums()["error"]["code"] == "MAP_INPUT_REQUIRED"
    r = tools["create_map_layout"].fn(
        layers=[str(source)],
        project_path=str(tmp_path / "ranked.qgz"),
        recipe=dict(
            name="ranked",
            name_field="name",
            components=dict(a="A", b="B", c="C"),
            unit="ha",
            top=3,
        ),
        title="Sample",
        quality_loop=dict(dpi=150, compact=False),
    )
    assert r["ok"], r
    assert source.read_bytes() == original
    assert r["layout"]["ranked"]["rows"][0][0] == "V3"
    assert r["layout"]["ranked"]["totals"] == [6, 8, 12, 26]
    for item in r["export"]["exports"]:
        assert item["review"]["maps"][0]["printed_ranks"] == ["01", "02", "03"]
    assert r["quality_loop"]["final"]["penalties"]["unused_page"] == 0


def test_choropleth_recipe_reopens_and_exports(tools, sample_data, tmp_path):
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])], project_path=str(tmp_path / "recipe.qgz"),
        recipe={"name": "choropleth", "field": "pop", "metric": "Population"},
        quality_loop={"mode": "fast", "dpi": 110})
    assert result["ok"], result
    assert result["quality_loop"]["preview_count"] == 0
    assert result["export"]["dpi"] == 110
    assert Path(result["qpt_path"]).is_file() and Path(result["project_path"]).is_file()
    assert {x["format"] for x in result["export"]["exports"]} == {"png", "pdf"}


@pytest.mark.parametrize("side", ["left", "right"])
def test_adaptive_legend_uses_wider_side(tools, tmp_path, side):
    # A broad upper section and a stem in one lower corner.
    features = []
    for i, (left, bottom, right, top) in enumerate(
        [(0, 80, 100, 130), (0, 0, 55, 80) if side == "right" else (45, 0, 100, 80)]
    ):
        ring = [[600000 + x*100, 2900000 + y*100] for x, y in (
            (left, bottom), (right, bottom), (right, top), (left, top), (left, bottom))]
        features.append(dict(type="Feature", properties={"area": i+1},
                             geometry=dict(type="Polygon", coordinates=[ring])))
    source = tmp_path / "units.geojson"
    source.write_text(json.dumps(dict(type="FeatureCollection", features=features,
        crs=dict(type="name", properties=dict(name="EPSG:32649")))))
    r = tools["create_map_layout"].fn(
        layers=[str(source)], project_path=str(tmp_path / "auto.qgz"),
        recipe=dict(name="choropleth", field="area", count=2, memory=False),
        quality_loop=dict(mode="fast", dpi=120, compact=False))
    assert r["ok"], r
    legend = r["layout"]["legend"]
    assert legend["anchor"] == "bottom-" + side and legend["clearance_mm"] >= 1.5
    assert (
        r["quality_loop"]["final"]["visual"]["positions"]["legend"] == legend["anchor"]
    )


def test_fast_compact_map_reuse(tools, sample_data, tmp_path):
    def render():
        return tools["create_map_layout"].fn(
            layers=[str(sample_data["points"])],
            project_path=str(tmp_path / "fast.qgz"),
            quality_loop={"mode": "fast", "compact": True, "reuse": True, "dpi": 150},
        )

    first = render()
    assert first["ok"] and first["reuse_status"] == "miss", first
    assert first["quality_loop"]["preview_count"] == 0
    assert "layout" not in first and "candidates" not in first["quality_loop"]
    assert Path(first["qpt_path"]).is_file() and Path(first["project_path"]).is_file()
    assert render()["reuse_status"] == "hit"
    Path(first["map_deliverables"][0]["export_paths"][0]).unlink()
    assert render()["reuse_status"] == "miss"


def test_quality_loop_compares_candidates_and_reopens(tools, sample_data, tmp_path):
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / "loop.qgz"),
        title=(
            "Regional comparison of terrain and urban water distributions across "
            "sample districts"
        ),
        quality_loop={
            "column": "single",
            "dpi": 150,
            "visual_feedback": {"north_arrow": "top-left", "legend": "bottom-left"},
        },
    )
    assert result["ok"], result
    quality = result["quality_loop"]
    assert 1 <= len(quality["candidates"]) <= 4
    assert quality["plan"]["preset"] == "journal_compact"
    assert quality["selected"] == "visual" and "\n" in result["layout"]["title"]["text"]
    assert len(quality["rejected_because"]) == len(quality["candidates"]) - 1
    assert not quality["final"]["unmet_preferences"]
    assert quality["final"]["visual"]["positions"]["north_arrow"] == "top-left"
    assert quality["final"]["visual"]["positions"]["legend"] == "bottom-left"
    assert (
        json.loads(Path(result["quality_path"]).read_text(encoding="utf8")) == quality
    )
    assert "已选用" in Path(result["comparison_path"]).read_text(encoding="utf8")
    for candidate in quality["candidates"]:
        assert (
            Path(candidate["preview"]).is_file()
            and Path(candidate["project_path"]).is_file()
        )
    assert {e["format"] for e in result["export"]["exports"]} == {"png", "pdf"}
    assert result["export"]["project_metadata"]["has_layout"]
    assert len(result["map_deliverables"][0]["export_paths"]) == 2


def test_print_scale_shared_coverage_and_label_density(tools, tmp_path):
    source = tmp_path / "areas.geojson"
    join = [[501000, 3000000], [501001, 3000500], [501000, 3001000]]
    rings = [[[500000, 3000000], *join, [500000, 3001000], [500000, 3000000]],
             [*join, [502000, 3001000], [502000, 3000000], join[0]]]
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:32649"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": str(i)},
                        "geometry": {"type": "Polygon", "coordinates": [ring]},
                    }
                    for i, ring in enumerate(rings)
                ],
            }
        ),
        encoding="utf8",
    )
    before = source.read_bytes()
    results = []
    for preset in ("journal_compact", "journal_study_area"):
        result = tools["create_map_layout"].fn(
            project_path=str(tmp_path / f"{preset}.qgz"),
            preset=preset,
            scale_adaptive=True,
            layers=[
                {
                    "path": str(source),
                    "generalize": {"tolerance_mm": 1.5},
                    "style": {
                        "renderer": "single",
                        "labels": {"role": "district", "font_size": 8},
                    },
                }
            ],
        )
        assert result["ok"], result
        frame = result["layout"]["maps"][0]
        scale = result["layout"]["print_scale"]
        assert scale["metres_per_mm"] == pytest.approx(
            (frame["extent"][2] - frame["extent"][0]) / frame["rect_mm"]["width_mm"])
        g = result["layers"][0]["generalization"]
        assert g["max_area_change_pct"] <= 1 and g["features"] == 2
        assert Path(g["output_path"]).is_file()
        results.append(result["layers"][0])
    assert (
        results[0]["generalization"]["tolerance_m"]
        > results[1]["generalization"]["tolerance_m"]
    )
    assert (
        results[0]["style"]["labeling"]["font_size_pt"]
        < results[1]["style"]["labeling"]["font_size_pt"]
    )
    assert source.read_bytes() == before


def test_map_statistics_preserve_zero_and_exclude_nodata(tools, tmp_path):
    raster = tmp_path / "classes.asc"
    raster.write_text(
        "ncols 3\nnrows 2\nxllcorner 500000\nyllcorner 3000000\n"
        "cellsize 200\nNODATA_value 255\n0 1 255\n1 0 1\n",
        encoding="ascii",
    )
    raster.with_suffix(".prj").write_text(
        'PROJCS["WGS_1984_UTM_Zone_49N",GEOGCS["GCS_WGS_1984",'
        'DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],'
        'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
        'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000],'
        'PARAMETER["False_Northing",0],PARAMETER["Central_Meridian",111],'
        'PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0],UNIT["Meter",1]]',
        encoding="ascii",
    )
    result = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "charts.qgz"), preset="cn_journal_double_portrait",
        layers=[{"path": str(raster), "style": {"renderer": "paletted", "classes": [
            {"value": 0, "label": "Water", "color": "#2987cf"},
            {"value": 1, "label": "Land", "color": "#76b378"},
        ]}}],
        map_statistics={"layer": 0, "values": [1], "label": "Land"},
    )
    assert result["ok"], result
    stats = result["layout"]["map_statistics"]
    assert stats["valid_cells"] == 5
    assert stats["area_method"] == "projected_cell_area"
    assert "equal-area" in stats["area_warning"]
    assert stats["area_km2"] == pytest.approx(.2)
    assert stats["selected_percent"] == 60
    assert [v for v in stats["west_to_east_km2"] if v] == pytest.approx([.04, .04, .04])
    assert [v for v in stats["north_to_south_km2"] if v] == pytest.approx([.04, .08])
    assert result["layout"]["all_items_within_page"]

    for width, placement in [(89, "bottom"), (180, "right")]:
        board = dict(placement=placement, modules=["workflow", "bars", "summary"],
                     steps=["Count cells", "Group classes"])
        mixed = tools["create_map_layout"].fn(
            project_path=str(tmp_path / f"board_{width}.qgz"),
            title="Land",
            quality_loop=dict(
                mode="fast", print_width_mm=width, dpi=150, paper_style=True
            ),
            layers=[
                {
                    "path": str(raster),
                    "style": {
                        "renderer": "paletted",
                        "classes": [
                            {"value": 0, "label": "Water", "color": "#2987cf"},
                            {"value": 1, "label": "Land", "color": "#76b378"},
                        ],
                    },
                }
            ],
            map_statistics=dict(
                layer=0, values=[1], label="Land", charts=["board"], board=board
            ),
        )
        assert mixed["ok"], mixed
        analysis = mixed["layout"]["map_statistics"]
        assert analysis["selected_percent"] == 60
        assert mixed["layout"]["panel_labels"][0]["text"] == "(a)"
        assert [section["panel"] for section in analysis["sections"]] == [
            "(b)",
            "(c)",
            "(d)",
        ]
        assert [entry["module"] for entry in analysis["sections"]] == board["modules"]
        assert mixed["layout"]["page"]["width_mm"] == width
        assert mixed["layout"]["all_items_within_page"]

    plots = dict(
        histogram=dict(edges=[0, 1, 2], counts=[2, 3]),
        time=dict(x=[2001, 2003], y=[1, 2], low=[0, 1], high=[2, 3], interval="SD"),
        box=dict(groups={"A": [1, 2, 4], "B": [0, 1, 1]}),
        error=dict(x=[1, 2], y=[1, 3], low=[0, 1], high=[2, 4], interval="95% CI"),
        scatter=dict(x=[1, 2], y=[2, 1]),
    )
    for key, spec in plots.items():
        spec.update(title=key.title(), xlabel="Sample", ylabel="Value")
    detailed = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "plots.qgz"),
        preset="auto",
        layers=[
            {
                "path": str(raster),
                "style": {
                    "renderer": "paletted",
                    "classes": [
                        {"value": 0, "label": "Water", "color": "#2987cf"},
                        {"value": 1, "label": "Land", "color": "#76b378"},
                    ],
                },
            }
        ],
        map_statistics=dict(
            layer=0,
            values=[1],
            label="Land",
            lang="en",
            charts=["board"],
            board=dict(placement="right", modules=list(plots), plots=plots),
        ),
    )
    assert detailed["ok"], detailed
    assert detailed["layout"]["all_items_within_page"]
    assert (
        detailed["layout"]["map_statistics"]["sections"][2]["plot"]["boxes"]["A"][2]
        == 2
    )
    combined = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "mixed.qgz"),
        preset="journal_statistics",
        layers=[
            {
                "path": str(raster),
                "style": {
                    "renderer": "paletted",
                    "classes": [
                        {"value": 0, "label": "Water", "color": "#2987cf"},
                        {"value": 1, "label": "Land", "color": "#76b378"},
                    ],
                },
            }
        ],
        map_statistics={
            "layer": 0,
            "values": [1],
            "charts": ["bars", "profile", "marginals"],
            "profile": {
                "layer": 0,
                "samples": 11,
                "line": [[500050, 3000300], [500550, 3000300]],
            },
        },
    )
    assert combined["ok"], combined
    profile = combined["layout"]["map_statistics"]["profile"]
    assert profile["distance_km"] == .5
    assert profile["elevations_m"][0] == 0 and profile["elevations_m"][-1] is None
    assert profile["missing"] > 0

    checked = tools["export_map"].fn(
        project_path=result["project_path"], formats=["png"], dpi=150
    )
    assert checked["ok"], checked
    issues = checked["exports"][0]["review"]["warnings"]
    assert not any(issue["code"] == "layout_overlap" and
                   issue["first"] == issue["second"] == "0" for issue in issues)

    display_source = tmp_path / "patches.asc"
    shutil.copyfile(raster.with_suffix(".prj"), display_source.with_suffix(".prj"))
    display_source.write_text(
        "ncols 4\nnrows 3\nxllcorner 500000\nyllcorner 3000000\n"
        "cellsize 200\nNODATA_value 255\n0 1 1 1\n1 1 2 1\n1 1 1 255\n",
        encoding="ascii",
    )
    original = display_source.read_bytes()
    display = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "display.qgz"),
        preset="auto",
        layers=[
            {
                "path": str(display_source),
                "generalize": {"min_pixels": 3, "protected_values": [0]},
                "style": {
                    "renderer": "paletted",
                    "classes": [
                        {"value": 0, "label": "Water", "color": "#2987cf"},
                        {"value": 1, "label": "Land", "color": "#76b378"},
                        {"value": 2, "label": "Patch", "color": "#332244"},
                    ],
                },
            }
        ],
        map_statistics={"layer": 0, "values": [2], "label": "Patch"},
    )
    assert display["ok"], display
    assert display["automatic_layout"]
    assert display["layout"]["map_statistics"]["charts"] == ["donut"]
    assert display_source.read_bytes() == original
    assert display["layers"][0]["generalization"]["changed_pixels"] == 1
    assert display["layout"]["map_statistics"]["selected_km2"] == pytest.approx(.04)
    assert Path(display["output_paths"][0]).is_file()
    capped = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "capped.qgz"),
        preset="journal_compact",
        scale_adaptive=True,
        layers=[
            {
                "path": str(display_source),
                "generalize": {
                    "min_area_mm2": 700,
                    "max_changed_fraction": 0,
                    "protected_values": [0],
                },
                "style": {
                    "renderer": "paletted",
                    "classes": [
                        {"value": i, "color": color}
                        for i, color in enumerate(["#eeeeee", "#556677", "#001122"])
                    ],
                },
            }
        ],
    )
    assert capped["ok"], capped
    audit = capped["layers"][0]["generalization"]
    assert (
        audit["requested_pixels"] >= 2
        and audit["min_pixels"] == 1
        and audit["changed_pixels"] == 0
    )

    difficult = tools["create_map_layout"].fn(
        project_path=str(tmp_path / "audit.qgz"), preset="cn_journal_double_portrait",
        title="Unusually long title " * 25,
        layers=[{"path": str(raster), "style": {"renderer": "paletted", "classes": [
            {"value": 0, "label": "Water", "color": "#2987cf"},
            {"value": 1, "label": "Land", "color": "#2987ce"},
        ]}}],
    )
    assert difficult["ok"], difficult
    exported = tools["export_map"].fn(
        project_path=difficult["project_path"], formats=["png"], dpi=150
    )
    assert exported["ok"] and exported["review_required"], exported
    codes = {issue["code"] for issue in exported["exports"][0]["review"]["warnings"]}
    assert {"text_overflow", "similar_adjacent_colors"} <= codes


def test_raster_calculator_exp_and_paletted_portrait_layout(
    backend, sample_data, tmp_path
):
    """Bridge hardening: exp() in raster_calculator + paletted raster labels +
    portrait preset."""

    if sample_data["raster"] is None:
        pytest.skip("gdal_rasterize unavailable to build test raster")

    decay = tmp_path / "rasters" / "decay.tif"
    calc = backend.execute(
        "raster_calculator",
        {
            "layers": {"dem": str(sample_data["raster"])},
            "expression": "100 * exp(-dem@1 / 20)",
            "output_path": str(decay),
        },
    )
    assert Path(calc["output_path"]).is_file()

    # Reclassify decay into discrete integer classes 0 and 1 via raster_calculator
    classes_tif = tmp_path / "rasters" / "classes.tif"
    backend.execute(
        "raster_calculator",
        {
            "layers": {"d": str(decay)},
            "expression": "(d@1 >= 50) * 1",
            "output_path": str(classes_tif),
        },
    )

    project = tmp_path / "paletted" / "map.qgz"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(sample_data["points"]),
                    "name": "Cities",
                    "style": {
                        "renderer": "single",
                        "color": "transparent",
                        "stroke_color": "#0F172A",
                        "stroke_width": 0.4,
                    },
                },
                {
                    "path": str(classes_tif),
                    "name": "Classified Zone",
                    "style": {
                        "renderer": "paletted",
                        "classes": [
                            {"value": 0, "color": "#CBD5E1", "label": "Zone Low"},
                            {"value": 1, "color": "#1E3A8A", "label": "Zone High"},
                        ],
                    },
                },
            ],
            "project_path": str(project),
            "preset": "cn_journal_double_portrait",
            "title": TITLE,
        },
    )
    assert created["preset"] == "cn_journal_double_portrait"
    assert created["layers"][1]["style"]["renderer"] == "paletted"
    assert [c["label"] for c in created["layers"][1]["style"]["classes"]] == [
        "Zone Low",
        "Zone High",
    ]
    assert created["layout"]["all_items_within_page"] is True

    exported = backend.execute(
        "export_map",
        {"project_path": str(project), "formats": ["png"], "dpi": 150},
    )
    assert exported["ok"] is True
    assert exported["raster_checks_ok"] is True
    assert backend.stray_stdout() == []

def test_curated_paper_render(tools, sample_data, tmp_path):
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / "curated.qgz"),
        title="Composition",
        quality_loop={
            "mode": "curated",
            "dpi": 160,
            "paper_style": True,
            "visual_feedback": {"north_arrow": "top-left"},
        },
    )
    assert result["ok"], result
    report = result["quality_loop"]
    assert 1 <= report["preview_count"] <= 3 and report["preview_dpi"] == 150
    assert all("center" in row["composition"] for row in report["candidates"])
    assert result["layout"]["paper_style"]["title_pt"] == 11.5
    assert report["final"]["visual"]["positions"]["north_arrow"] == "top-left"
    assert len(result["export"]["exports"]) == 2


def test_curated_series_labels_and_scale(tools, sample_data, tmp_path):
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / "series_style.qgz"),
        panel_labels=["(a) First", "(b) Second"],
        panel_layers=[[0], [0]],
        title="Comparison",
        quality_loop={
            "mode": "curated",
            "purpose": "series",
            "dpi": 150,
            "paper_style": True,
        },
    )
    assert result["ok"], result
    observed = result["layout"]["paper_style"]
    assert observed["panels"] == ["(a) First", "(b) Second"]
    assert observed["panel_pt"] == 8.5
    assert len(observed["scale_styles"]) == 1
    assert len({x["step"] for x in observed["scale_distances"]}) == 1

@pytest.mark.parametrize("count", [1, 3, 4, 5, 6])
def test_dynamic_detail_panels(tools, sample_data, tmp_path, count):
    boxes = [
        [x - 1, y - 1, x + 1, y + 1]
        for x, y in [(95, 39), (102, 34), (110, 28), (117, 35), (103, 40), (114, 30)]
    ]
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / f"detail{count}.qgz"),
        preset="journal_detail_pair",
        panel_extents=[None, *boxes[:count]],
        lang="en",
    )
    assert result["ok"], result
    layout = result["layout"]
    assert len(layout["maps"]) == count + 1
    assert len(layout["panel_labels"]) == count + 1
    assert layout["all_items_within_page"]
    assert len({m["grid"]["overview_color"] for m in layout["maps"][1:]}) == count


def test_locator_and_scoped_typography(tools, sample_data, tmp_path):
    result = tools["create_map_layout"].fn(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / "locator.qgz"),
        title="Cities",
        lang="en",
        locator={"layers": [0], "size_mm": 22, "extent": [65, 12, 145, 55]},
        quality_loop={
            "mode": "fast",
            "dpi": 100,
            "paper_style": True,
            "design": {"title_pt": 13, "legend_columns": 2},
        },
    )
    assert result["ok"], result
    layout = result["layout"]
    assert layout["maps"][0]["locator"]["visible"]
    assert layout["paper_style"]["title_pt"] == 13
    assert layout["font_family"] == "Arial"

def test_workflow_recipe_and_manual_review(backend, sample_data, tmp_path):
    params = dict(
        layers=[str(sample_data["points"])],
        project_path=str(tmp_path / "manual.qgz"),
        title="Locations",
        quality_loop={"vision": "host", "mode": "fast", "dpi": 80},
    )
    result = backend.execute("run_qgis_algorithm", {"algorithm_id":"gismap:workflow",
        "parameters":{"steps":[dict(id="map",action="create_map_layout",params=params)]}})
    first = result["steps"]["map"]["result"]
    assert first["vision_review"]["rounds"][0]["allowed_changes"]["title_pt"]
    original = Path(first["project_path"]).read_bytes()
    params["quality_loop"]["patch"] = {"title_pt":13, "legend_columns":2}
    revised = backend.execute("create_map_layout",params)
    assert revised["project_path"] != first["project_path"]
    assert revised["layout"]["typography"]["title_pt"] == 13
    assert Path(first["project_path"]).read_bytes() == original
