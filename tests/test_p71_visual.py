"""Unit tests for P7.1 publication visual polish and PDF stroke diagnostics."""

from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
)

from gismap_mcp.prepress import inspect_pdf
from gismap_mcp.qgis_worker.board import bars_label_width
from gismap_mcp.qgis_worker.board_plots import prepare_plot, render_plot
from gismap_mcp.qgis_worker.layout_furniture import (
    scale_segment_candidates,
    scale_segment_limit,
)
from gismap_mcp.qgis_worker.layout_geometry import (
    legend_rect,
    map_cell_rects,
    rect_within_page,
)
from gismap_mcp.qgis_worker.multiscale import _leader_segment, detail_grid
from gismap_mcp.utils.presets import LayoutPreset


def _write_pdf(
    path: Path,
    content: bytes,
    *,
    ext_gstates: dict[str, dict[str, float]] | None = None,
    form_xobjects: dict[str, tuple[bytes, list[float] | None]] | None = None,
    width_pt: float = 283.465,
    height_pt: float = 283.465,
) -> Path:
    writer = PdfWriter()
    page = writer.add_blank_page(width=width_pt, height=height_pt)
    resources = DictionaryObject()
    if ext_gstates:
        gs_dict = DictionaryObject()
        for name, props in ext_gstates.items():
            obj = DictionaryObject(
                {NameObject(k): FloatObject(v) for k, v in props.items()}
            )
            gs_dict[NameObject(name)] = writer._add_object(obj)
        resources[NameObject("/ExtGState")] = gs_dict
    if form_xobjects:
        xo_dict = DictionaryObject()
        for name, (stream_bytes, matrix) in form_xobjects.items():
            form = DecodedStreamObject()
            form.set_data(stream_bytes)
            form[NameObject("/Type")] = NameObject("/XObject")
            form[NameObject("/Subtype")] = NameObject("/Form")
            form[NameObject("/BBox")] = ArrayObject(
                [NumberObject(0), NumberObject(0), NumberObject(100), NumberObject(100)]
            )
            if matrix is not None:
                form[NameObject("/Matrix")] = ArrayObject(
                    [FloatObject(v) for v in matrix]
                )
            xo_dict[NameObject(name)] = writer._add_object(form)
        resources[NameObject("/XObject")] = xo_dict
    page[NameObject("/Resources")] = resources
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_inspect_pdf_distinguishes_invisible_zero_alpha_from_real_strokes(tmp_path):
    pdf_path = _write_pdf(
        tmp_path / "invisible_vs_visible.pdf",
        b"q /GS0 gs 0 w 10 10 m 50 50 l S Q "
        b"q /GS1 gs 0.7087 w 10 20 m 60 20 l S Q",
        ext_gstates={
            "/GS0": {"/CA": 0.0, "/ca": 1.0},
            "/GS1": {"/CA": 1.0, "/ca": 1.0},
        },
    )
    evidence = inspect_pdf(pdf_path)
    assert evidence["invisible_strokes"] == 1
    assert evidence["visible_strokes"] == 1
    assert evidence["zero_width_strokes"] == 0
    assert evidence["thin_strokes"] == 0
    assert evidence["stroke_diagnostics"] == []
    assert evidence["minimum_stroke_mm"] == pytest.approx(0.25, abs=0.002)


def test_inspect_pdf_reports_real_zero_width_hairline_without_hiding_risk(tmp_path):
    pdf_path = _write_pdf(
        tmp_path / "real_zero_width.pdf",
        b"q /GS1 gs 0 w 28.346 28.346 14.173 14.173 re B* Q "
        b"q /GS1 gs 0.5669 w 10 10 m 80 10 l S Q",
        ext_gstates={"/GS1": {"/CA": 1.0, "/ca": 1.0}},
    )
    evidence = inspect_pdf(pdf_path)
    assert evidence["visible_strokes"] == 2
    assert evidence["invisible_strokes"] == 0
    assert evidence["zero_width_strokes"] == 1
    assert evidence["thin_strokes"] == 0
    assert evidence["minimum_stroke_mm"] == 0.0
    assert len(evidence["stroke_diagnostics"]) == 1
    diag = evidence["stroke_diagnostics"][0]
    assert diag["category"] == "zero_width"
    assert diag["operator"] == "B*"
    assert diag["stroke_mm"] == 0.0
    assert diag["stroke_alpha"] == 1.0
    assert diag["count"] == 1
    assert diag["bbox_mm"] is not None
    assert diag["bbox_mm"][0] == pytest.approx(10.0, abs=0.1)


def test_inspect_pdf_locates_thin_strokes_and_tracks_form_matrix(tmp_path):
    pdf_path = _write_pdf(
        tmp_path / "thin_form.pdf",
        b"q /Fm0 Do Q",
        form_xobjects={
            "/Fm0": (
                b"1 w 0 0 m 50 50 l S",
                [0.1, 0.0, 0.0, 0.1, 28.346, 28.346],
            )
        },
    )
    evidence = inspect_pdf(pdf_path)
    assert evidence["visible_strokes"] == 1
    assert evidence["zero_width_strokes"] == 0
    assert evidence["thin_strokes"] == 1
    assert evidence["minimum_stroke_mm"] == pytest.approx(0.0353, abs=0.001)
    assert evidence["stroke_diagnostics"][0]["category"] == "thin"


def test_inspect_pdf_ignores_empty_path_stroke(tmp_path):
    pdf_path = _write_pdf(
        tmp_path / "empty_stroke.pdf",
        b"q 0 w S Q q 0.5669 w 10 10 m 30 30 l S Q",
    )
    evidence = inspect_pdf(pdf_path)
    assert evidence["invisible_strokes"] == 1
    assert evidence["visible_strokes"] == 1
    assert evidence["zero_width_strokes"] == 0
    assert evidence["minimum_stroke_mm"] == pytest.approx(0.2, abs=0.002)


def _preset(
    width_mm: float, height_mm: float, *, legend_pos: str = "right"
) -> LayoutPreset:
    return LayoutPreset(
        name="test_preset",
        label="Test preset",
        category="test",
        page={"width_mm": width_mm, "height_mm": height_mm, "orientation": "portrait"},
        margins_mm={"top": 4.0, "right": 4.0, "bottom": 4.0, "left": 4.0},
        dpi=300,
        columns=1,
        rows=1,
        map_gap_mm=3.0,
        map_cells=({"name": "map_1", "row": 0, "col": 0},),
        title={"visible": True, "height_mm": 8.0},
        subtitle={"visible": False},
        footer={"visible": False},
        legend={
            "visible": True,
            "position": legend_pos,
            "width_mm": 30.0,
            "min_height_mm": 16.0,
        },
        grid={"visible": True, "annotations": True},
        scale_bar={"visible": True},
        north_arrow={"visible": True},
        fonts={"title_pt": 11.0, "legend_pt": 7.0},
        map={},
    )


def test_narrow_page_map_cell_rects_gives_extra_body_room():
    narrow = _preset(89.0, 120.0, legend_pos="bottom")
    wide = _preset(180.0, 140.0, legend_pos="bottom")
    narrow_rect = map_cell_rects(narrow)[0]
    wide_rect = map_cell_rects(wide)[0]
    # 89 - 8 (margins) - 7.2 (2 * 3.6mm default narrow allowance) = 73.8 mm
    assert narrow_rect["width_mm"] == pytest.approx(73.8, abs=0.01)
    # 180 - 8 (margins) - 8.0 (2 * 4.0mm standard allowance) = 164.0 mm
    assert wide_rect["width_mm"] == pytest.approx(164.0, abs=0.01)
    assert rect_within_page(narrow_rect, narrow)
    assert rect_within_page(wide_rect, wide)


def test_right_legend_rect_stays_clear_of_map_and_within_page():
    preset = _preset(180.0, 140.0, legend_pos="right")
    mrect = map_cell_rects(preset)[0]
    lrect = legend_rect(preset)
    assert lrect["x_mm"] >= mrect["x_mm"] + mrect["width_mm"] + 3.0
    assert rect_within_page(lrect, preset)


def test_scale_segment_helpers_produce_standard_steps():
    assert scale_segment_limit(36.8) == 25.0
    assert scale_segment_limit(24.0) == 20.0
    cands = scale_segment_candidates(50.0, narrow=False)
    assert cands[0] == 50.0
    assert 25.0 in cands


def test_bars_label_width_adapts_to_cjk_and_separate_modes():
    zh_classes = [{"label": "永久水域"}, {"label": "保育限建"}, {"label": "极高适宜"}]
    en_classes = [{"label": "Very high suitability"}]
    assert bars_label_width(zh_classes, 77.0, False) == 15.0
    assert bars_label_width(en_classes, 77.0, False) == 24.0
    # P7.5 starts the numeric column 31.5 mm from the right edge.
    # Keep a full millimetre between its box and the label, including CJK.
    assert bars_label_width(zh_classes, 52.0, True) == 52.0 - 31.5 - 1.0


def test_render_plot_centers_xlabel_adds_midpoint_tick_and_safe_strokes():
    spec = {
        "title": "Index distribution",
        "xlabel": "Suitability index",
        "ylabel": "Cells",
        "edges": [0, 25, 50, 75, 100],
        "counts": [10, 40, 35, 15],
    }
    plot = prepare_plot("histogram", spec)
    section = {
        "module": "histogram",
        "plot": plot,
        "x_mm": 122.0,
        "y_mm": 80.0,
        "width_mm": 52.0,
        "height_mm": 60.0,
    }
    texts = []
    line_widths = []

    def capture_text(value, dx, dy, wide, pt=7, bold=False, align="left", color=""):
        texts.append((value, dx, dy, wide, align))

    def capture_rule(name, dx, dy, w, h, color):
        assert w > 0 and h > 0

    def capture_line(layout, name, coords, color, width=0.3):
        line_widths.append(width)

    render_plot(
        None, section, capture_text, capture_rule, capture_line, lambda *a: None
    )
    labels = [t[0] for t in texts]
    assert "0" in labels and "50" in labels and "100" in labels
    xlabel_entry = next(t for t in texts if t[0] == "Suitability index")
    # Centered over [left=10.5, right=48.0] => dx=10.5, width=37.5
    assert xlabel_entry[1] == pytest.approx(10.5, abs=0.01)
    assert xlabel_entry[3] == pytest.approx(37.5, abs=0.01)
    assert xlabel_entry[4] == "center"
    assert all(w >= 0.15 for w in line_widths)


def test_leader_segment_avoids_obstacles_and_previous_leaders():
    source = (20.0, 30.0, 40.0, 50.0)
    target = {"x_mm": 90.0, "y_mm": 25.0, "width_mm": 40.0, "height_mm": 30.0}
    obstacle = (55.0, 36.0, 70.0, 44.0)
    seg = _leader_segment(source, target, [obstacle], [])
    assert seg is not None
    assert seg[0][0] == 40.0 and seg[1][0] == 90.0
    # Verify a second leader avoids crossing the first
    seg2 = _leader_segment(
        (20.0, 55.0, 40.0, 70.0),
        {"x_mm": 90.0, "y_mm": 55.0, "width_mm": 40.0, "height_mm": 25.0},
        [],
        [seg],
    )
    assert seg2 is not None


def test_detail_grid_builds_valid_panel_labels_and_cells():
    base = _preset(180.0, 140.0)
    for count in (1, 3, 4, 5, 6):
        updated = detail_grid(base, count)
        assert len(updated.map_cells) == count + 1
        assert len(updated.panel_labels) == count + 1
        assert len(updated.map["detail_colors"]) == count
