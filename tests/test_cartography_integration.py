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
        located = shutil.which("gdal_rasterize", path=qgis_installation.build_env().get("PATH"))
        gdal_rasterize = Path(located) if located else None
    if gdal_rasterize is not None and gdal_rasterize.is_file():
        candidate = root / "population.tif"
        import subprocess

        result = subprocess.run(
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
    return {"root": root, "points": points, "east": east, "west": west, "raster": raster}


GRADUATED_STYLE = {
    "renderer": "graduated",
    "field": "pop",
    "mode": "jenks",
    "classes": 4,
    "palette": "brewer_ylgnbu",
    "labels": {"field": "name", "font_size": 8.0, "halo": True, "placement": "around_point"},
}


# --- presets ---------------------------------------------------------------
def test_list_cartography_presets_from_real_worker(backend):
    result = backend.execute("list_cartography_presets", {})
    names = {item["name"] for item in result["layout_presets"]}
    assert {"nature_single", "standard_a4_landscape", "compare_2x1", "compare_2x2"}.issubset(names)
    palette_names = {item["name"] for item in result["palettes"]}
    assert {"viridis", "cividis", "okabe_ito", "terrain_dem"}.issubset(palette_names)
    assert result["export_formats"] == ["png", "tiff", "pdf", "svg"]
    assert backend.stray_stdout() == []


# --- styling ---------------------------------------------------------------
@pytest.mark.parametrize(
    "style,expected_renderer",
    [
        ({"renderer": "single", "color": "#2c7fb8", "labels": {"field": "name"}}, "single"),
        ({"renderer": "categorized", "field": "region", "palette": "okabe_ito"}, "categorized"),
        (GRADUATED_STYLE, "graduated"),
        ({"renderer": "heatmap", "palette": "inferno", "radius": 30, "weight_field": "pop"}, "heatmap"),
    ],
)
def test_style_vector_layer_and_save_qml(backend, sample_data, tmp_path, style, expected_renderer):
    target = tmp_path / f"{expected_renderer}.qml"
    result = backend.execute(
        "style_layer",
        {"input_path": str(sample_data["points"]), "style": style, "style_path": str(target)},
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
            {"path": str(sample_data["east"]), "name": "\u4e1c\u90e8\u57ce\u5e02", "style": GRADUATED_STYLE},
            {
                "path": str(sample_data["west"]),
                "name": "\u897f\u90e8\u57ce\u5e02",
                "style": {"renderer": "categorized", "field": "region", "palette": "okabe_ito"},
            },
        ]
        if preset == "compare_2x1"
        else [{"path": str(sample_data["points"]), "name": "Cities", "style": GRADUATED_STYLE}]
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
    datasources = [value for value in re.findall(r"<datasource>(.*?)</datasource>", xml) if value]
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
        {"project_path": str(project), "layout_name": "nature_single", "formats": ["png"], "dpi": 150},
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


def test_custom_user_preset_override_is_used(backend, qgis_installation, sample_data, tmp_path):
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
                        "legend": {"visible": True, "position": "right", "width_mm": 40},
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
                "layers": [{"path": str(sample_data["points"]), "style": GRADUATED_STYLE}],
                "project_path": str(tmp_path / "custom" / "map.qgz"),
                "preset": "lab_poster",
                "title": TITLE,
            },
        )
        assert created["preset"] == "lab_poster"
        assert created["layout"]["page"]["width_mm"] == 140.0
        assert created["layout"]["page"]["height_mm"] == 100.0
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
        assert worker.stray_stdout() == []
    finally:
        worker.close()


def test_custom_qml_style_is_applied_when_building_project(backend, sample_data, tmp_path):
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
                    {"path": str(sample_data["east"]), "name": "East", "style": GRADUATED_STYLE},
                    {"path": str(sample_data["west"]), "name": "West", "style": GRADUATED_STYLE},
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


def _sample_panel_colors(png_path: Path, rect_mm: dict, dpi: int = 300) -> list[tuple[int, int, int]]:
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


def test_elsevier_compare_panels_render_different_layers(backend, sample_data, tmp_path):
    """Panel a must draw Batlow's layer and panel b Vik's layer (ISSUE-044).

    Both panels used to render the same top layer because QgsLayoutItemMap was
    never given a per-panel layer set.  This test exports the real map and
    compares the rendered pixels of the two panels.
    """

    batlow = _write_covering_grid(tmp_path / "compare_data" / "batlow.geojson", offset=0.0)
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
                    {"path": str(sample_data["east"]), "name": "East", "style": GRADUATED_STYLE},
                    {"path": str(sample_data["west"]), "name": "West", "style": GRADUATED_STYLE},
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
    worker = HeadlessWorkerBackend(qgis_installation, timeout=1200, startup_timeout=1200)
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
        {"project_path": str(project), "formats": ["png", "tiff", "pdf", "svg"], "dpi": 300},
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
                    "style": {"renderer": "single", "color": "#1b9e77", "labels": {"field": "name"}},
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


def test_layer_style_path_writes_qml_when_building_project(backend, sample_data, tmp_path):
    """`style_path` on a layer entry exports a reusable .qml next to the project."""

    qml = tmp_path / "saved" / "cities.qml"
    created = backend.execute(
        "create_map_layout",
        {
            "layers": [
                {
                    "path": str(sample_data["points"]),
                    "style": {"renderer": "categorized", "field": "region", "palette": "brewer_set2"},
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
                {"path": str(sample_data["east"]), "name": "East", "style": GRADUATED_STYLE},
                {
                    "path": str(sample_data["west"]),
                    "name": "West hidden",
                    "visible": False,
                    "style": {"renderer": "categorized", "field": "region", "palette": "okabe_ito"},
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
        "export_map", {"project_path": created["project_path"], "formats": ["png"], "dpi": 200}
    )
    assert exported["ok"] is True


def test_projected_cgcs2000_layout_uses_projected_extent_and_degree_grid(
    backend, tmp_path
):
    """Projected CGCS2000 layers must zoom to metres while keeping degree grids (ISSUE-057)."""

    poly = _write_geojson(
        tmp_path / "src" / "hunan_box.geojson",
        [
            {
                "type": "Feature",
                "properties": {"name": "\u957f\u682a\u6f6d"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[112.6, 27.6], [113.6, 27.6], [113.6, 28.5], [112.6, 28.5], [112.6, 27.6]]],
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
                    "style": {"renderer": "single", "color": "#2C7FB8", "stroke_color": "#0F172A"},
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
        # Sample inside the map frame center (not legend/title) to verify rendered polygons.
        non_white = 0
        for y in range(int(h * 0.18), int(h * 0.58), 6):
            for x in range(int(w * 0.15), int(w * 0.85), 6):
                r, g, b = rgb.getpixel((x, y))
                if r < 245 or g < 245 or b < 245:
                    non_white += 1
        assert non_white > 100
    assert backend.stray_stdout() == []


def test_raster_calculator_exp_and_paletted_portrait_layout(
    backend, sample_data, tmp_path
):
    """Bridge hardening: exp() in raster_calculator + paletted raster labels + portrait preset."""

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
                    "style": {"renderer": "single", "color": "transparent", "stroke_color": "#0F172A", "stroke_width": 0.4},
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
    assert [c["label"] for c in created["layers"][1]["style"]["classes"]] == ["Zone Low", "Zone High"]
    assert created["layout"]["all_items_within_page"] is True

    exported = backend.execute(
        "export_map",
        {"project_path": str(project), "formats": ["png"], "dpi": 150},
    )
    assert exported["ok"] is True
    assert exported["raster_checks_ok"] is True
    assert backend.stray_stdout() == []
