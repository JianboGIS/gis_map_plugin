"""QGIS file export and post-export inspection."""
from __future__ import annotations
import re
import zipfile
from pathlib import Path
from typing import Mapping, Any
from . import cartography_review, turbo
from .layout_geometry import (
    LayoutError, DEFAULT_DPI, IMAGE_FORMATS, safe_filename, format_suffix,
    normalize_formats, expected_pixel_size, MIN_IMAGE_UNIQUE_COLORS, MIN_INK_FRACTION,
)


def _exact_pdf_size(path, layout):
    """Qt rounds page boxes to integral points. Preserve vectors and map scale."""
    try:
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject
    except ImportError:
        return "unavailable"
    import io
    import tempfile

    reader = PdfReader(io.BytesIO(path.read_bytes()))
    if len(reader.pages) != 1:
        return "multi_page"
    width, height = (mm * 72 / 25.4 for mm in _project_page_size(layout))
    page = reader.pages[0]
    dw = abs(float(page.mediabox.width) - width)
    dh = abs(float(page.mediabox.height) - height)
    if max(dw, dh) < .01 or max(dw, dh) > .51:
        return "unchanged"
    writer = PdfWriter(clone_from=reader)
    page = writer.pages[0]
    page.mediabox = RectangleObject([0, 0, width, height])
    if "/CropBox" in page:
        page.cropbox = page.mediabox
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        writer.write(str(temp))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return "adjusted"


def _export_one(
    layout, fmt: str, path: Path, dpi: int, *, pdf_vector_text: bool = True
) -> dict[str, Any]:
    from qgis.core import QgsLayoutExporter

    exporter = QgsLayoutExporter(layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            path.unlink()
        except OSError as exc:
            raise LayoutError(
                f"Could not replace existing export: {path}",
                code="EXPORT_WRITE_ERROR",
                details={"path": str(path), "error": str(exc)},
            ) from exc
    if fmt == "png":
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToImage(str(path), settings)
    elif fmt == "tiff":
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToImage(str(path), settings)
    elif fmt == "pdf":
        settings = QgsLayoutExporter.PdfExportSettings()
        settings.dpi = int(dpi)
        settings.rasterizeWholeImage = False
        # ISSUE-033: QGIS 3.44 defaults PDF text to
        # QgsRenderContext.TextFormatAlwaysOutlines, which converts every label
        # to vector paths.  That hides fonts from PDF inspection/extraction and
        # breaks copy/paste and journal text search.  AlwaysText embeds the CJK
        # font subset (verified: /BaseFont /MicrosoftYaHei + /FontFile2) while
        # 3.44 still vectorises map geometry.
        try:
            from qgis.core import QgsRenderContext

            settings.textRenderFormat = (
                QgsRenderContext.TextFormatAlwaysText
                if pdf_vector_text
                else QgsRenderContext.TextFormatAlwaysOutlines
            )
            settings.forceVectorOutput = bool(pdf_vector_text)
        except Exception:
            pass
        result = exporter.exportToPdf(str(path), settings)
    elif fmt == "svg":
        settings = QgsLayoutExporter.SvgExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToSvg(str(path), settings)
    else:  # normalized earlier
        raise LayoutError(
            f"Unsupported format: {fmt}", code="UNSUPPORTED_EXPORT_FORMAT"
        )
    if result != QgsLayoutExporter.Success:
        raise LayoutError(
            f"QGIS layout export failed for {fmt} (status {result})",
            code="EXPORT_FAILED",
            details={"path": str(path), "format": fmt, "status": int(result)},
        )
    if not path.exists() or path.stat().st_size == 0:
        raise LayoutError(
            f"QGIS reported success but produced no {fmt} file: {path}",
            code="EXPORT_EMPTY_FILE",
            details={"path": str(path), "format": fmt},
        )
    correction = _exact_pdf_size(path, layout) if fmt == "pdf" else None
    return {
        **({"page_box": correction} if correction else {}),
        "format": fmt,
        "path": str(path.resolve()),
        "size_bytes": path.stat().st_size,
        "dpi": int(dpi),
        "review": cartography_review.review(layout, exporter),
    }


def _project_page_size(layout) -> tuple[float, float]:
    page = layout.pageCollection().page(0)
    size = page.pageSize()
    return float(size.width()), float(size.height())


def _read_layout_metadata(project_path: Path) -> dict[str, Any] | None:
    """Read a ``.qgz`` ZIP to confirm layouts/layers were really persisted."""

    if not project_path.is_file() or project_path.suffix.lower() != ".qgz":
        return None
    try:
        with zipfile.ZipFile(project_path) as archive:
            names = archive.namelist()
            qgs = [name for name in names if name.lower().endswith(".qgs")]
            if not qgs:
                return {"members": names, "has_project_xml": False}
            raw = archive.read(qgs[0]).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile):
        return None
    datasources = re.findall(r"<datasource>(.*?)</datasource>", raw)
    return {
        "members": names,
        "has_project_xml": True,
        "has_layout": "<Layout" in raw,
        "datasources": [item for item in datasources if item],
        "uses_relative_paths": all(
            not re.match(r"^[A-Za-z]:[\\/]", item) and not item.startswith("/")
            for item in datasources
            if item
        ),
    }


def _open_export_layout(params, project_file, layout_name):
    from .layout import _resolve_layout, load_qpt_layout
    from qgis.core import QgsProject

    project = QgsProject.instance()
    if params.get("template_path") or not (
        turbo.is_loaded_project_fresh(project_file)
        and project.layoutManager().printLayouts()
    ):
        turbo.set_loaded_project_sig(None)
        project.clear()
        project.setFileName(str(project_file))
        if not project.read(str(project_file)):
            raise LayoutError(
                f"Could not open QGIS project: {project_file}",
                code="PROJECT_READ_ERROR",
                details={"path": str(project_file)},
            )
        turbo.set_loaded_project_sig(project_file)
    if not project.layoutManager().printLayouts():
        # A .qgz can carry a layout saved through a template only; try to add
        # the sibling .qpt when callers pass one explicitly.
        template = params.get("template_path")
        if template:
            path = Path(str(template))
            layout, _ = load_qpt_layout(
                project, str(path), layout_name=str(layout_name or path.stem)
            )
            project.layoutManager().addLayout(layout)
        else:
            raise LayoutError(
                "The project contains no print layouts and no template_path was given",
                code="LAYOUT_NOT_FOUND",
                details={"path": str(project_file)},
            )

    return _resolve_layout(layout_name)


def _export_report(
    params, project_file, layout, dpi, page_size, expected_pixels, exports, diagnostics
):
    from .layout import _layout_item_bounds

    page_width_mm, page_height_mm = page_size
    expected_width, expected_height = expected_pixels
    items = _layout_item_bounds(
        layout,
        _PresetProxy(page_width_mm, page_height_mm),
    )
    layout_problems = [
        f"{item['type']} '{item['id']}' extends outside the page"
        for item in items
        if not item.get("within_page", True)
    ]
    raster_ok = all(entry.get("ok") for entry in diagnostics)
    primary_layout_review = None
    for fmt_pref in ("png", None):
        for entry in exports:
            if fmt_pref is not None and entry.get("format") != fmt_pref:
                continue
            lr = (entry.get("review") or {}).get("layout_review")
            if isinstance(lr, dict):
                primary_layout_review = lr
                break
        if primary_layout_review is not None:
            break
    layout_review_issues = bool(
        primary_layout_review
        and primary_layout_review.get("available")
        and (
            int(primary_layout_review.get("collision_count", 0)) > 0
            or bool(primary_layout_review.get("overflow"))
            or int(primary_layout_review.get("missing_labels", 0)) > 0
        )
    )
    report = {
        "project_path": str(project_file),
        "layout_name": layout.name(),
        "dpi": dpi,
        "page_mm": {"width": page_width_mm, "height": page_height_mm},
        "expected_pixels": {"width": expected_width, "height": expected_height},
        "exports": exports,
        "diagnostics": diagnostics,
        "layout_items": items,
        "layout_problems": layout_problems,
        "layout_review": primary_layout_review,
        "layout_ok": not layout_problems,
        "raster_checks_ok": raster_ok,
        "review_required": bool(layout_problems)
        or not raster_ok
        or layout_review_issues
        or any(entry["review"]["warnings"] for entry in exports),
        "ok": bool(exports) and raster_ok and not layout_problems,
        "project_metadata": _read_layout_metadata(project_file),
        "pdf_vector_text": bool(params.get("pdf_vector_text", True)),
    }
    if params.get("include_png_base64"):
        # Reserved for future preview support; deliberately not implemented to
        # keep worker frames small.
        report["png_base64_supported"] = False
    return report


def export_map(
    params: Mapping[str, Any], *, _retry_blank: bool = True
) -> dict[str, Any]:
    """Worker action ``export_map``: export a named layout with diagnostics."""

    from .layout import _canonical

    project_path = params.get("project_path")
    if not project_path:
        raise LayoutError("export_map requires project_path", code="MISSING_PARAMETER")
    project_file = Path(str(project_path)).expanduser().resolve()
    if not project_file.is_file():
        raise LayoutError(
            f"Project not found: {project_file}",
            code="PROJECT_NOT_FOUND",
            details={"path": str(project_file)},
        )
    formats = normalize_formats(params.get("formats") or params.get("format"))
    dpi = int(params.get("dpi") or 0) or DEFAULT_DPI
    if dpi < 30 or dpi > 2400:
        raise LayoutError(
            f"DPI {dpi} is outside the supported range 30-2400",
            code="INVALID_DPI",
            details={"dpi": dpi},
        )
    output_dir = params.get("output_dir")
    layout_name = params.get("layout_name")

    layout = _open_export_layout(params, project_file, layout_name)
    page_width_mm, page_height_mm = _project_page_size(layout)
    expected_width, expected_height = expected_pixel_size(
        page_width_mm, page_height_mm, dpi
    )

    target_dir = (
        Path(str(output_dir)).expanduser()
        if output_dir
        else project_file.parent / "exports"
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_filename(params.get("filename") or layout.name())
    exports: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for fmt in formats:
        target = target_dir / f"{stem}{format_suffix(fmt)}"
        if _canonical(target) == _canonical(project_file):
            raise LayoutError(
                "Export path must not overwrite the project",
                code="OUTPUT_OVERLAPS_INPUT",
                details={"path": str(target)},
            )
        entry = _export_one(
            layout,
            fmt,
            target,
            dpi,
            pdf_vector_text=bool(params.get("pdf_vector_text", True)),
        )
        exports.append(entry)
        if fmt in IMAGE_FORMATS:
            image_diagnostics = inspect_png(
                target,
                expected_width=expected_width,
                expected_height=expected_height,
            )
            image_diagnostics["format"] = fmt
            if "non_white_fraction" in image_diagnostics:
                white = round(1 - image_diagnostics["non_white_fraction"], 5)
                entry["review"]["white_fraction"] = white
                if white > .9:
                    entry["review"]["warnings"].append(
                        {"code": "high_whitespace", "fraction": white}
                    )
            if _retry_blank and image_diagnostics.get("blank"):
                turbo.set_loaded_project_sig(None)
                retry = export_map(params, _retry_blank=False)
                retry["blank_retry"] = image_diagnostics
                return retry
            diagnostics.append(image_diagnostics)
        else:
            diagnostics.append(
                {
                    "format": fmt,
                    "path": str(target.resolve()),
                    "size_bytes": target.stat().st_size,
                    "ok": target.stat().st_size > 0,
                }
            )

    return _export_report(
        params, project_file, layout, dpi,
        (page_width_mm, page_height_mm), (expected_width, expected_height),
        exports, diagnostics,
    )


class _PresetProxy:
    """Minimal stand-in so shared geometry helpers can measure a loaded layout."""

    def __init__(self, width_mm: float, height_mm: float) -> None:
        self.width_mm = width_mm
        self.height_mm = height_mm




def inspect_png(path: Path, *, expected_width: int | None = None,
                expected_height: int | None = None,
                tolerance_px: int = 3) -> dict[str, Any]:
    """Decode an exported raster and verify it is non-blank (PIT-008)."""

    fast = turbo.fast_inspect_png(
        path,
        expected_width=expected_width,
        expected_height=expected_height,
        tolerance_px=tolerance_px,
        min_unique_colors=MIN_IMAGE_UNIQUE_COLORS,
        min_ink_fraction=MIN_INK_FRACTION,
    )
    if fast is not None:
        return fast

    from qgis.PyQt.QtGui import QImage

    image = QImage(str(path))
    diagnostics: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }
    if image.isNull():
        diagnostics.update(
            {
                "readable": False,
                "blank": True,
                "problems": ["image could not be decoded"],
                "ok": False,
            }
        )
        return diagnostics
    width, height = image.width(), image.height()
    sampling = max(1, min(width, height) // 180)
    colors: dict[str, int] = {}
    samples = 0
    dark = 0
    non_white = 0
    for y in range(0, height, sampling):
        for x in range(0, width, sampling):
            color = image.pixelColor(x, y)
            key = f"#{color.red():02x}{color.green():02x}{color.blue():02x}"
            colors[key] = colors.get(key, 0) + 1
            samples += 1
            if color.red() < 245 or color.green() < 245 or color.blue() < 245:
                non_white += 1
            if color.red() < 128 and color.green() < 128 and color.blue() < 128:
                dark += 1
    dominant = max(colors.values()) if colors else 0
    unique = len(colors)
    ink_fraction = (samples - dominant) / samples if samples else 0.0
    problems: list[str] = []
    if unique < MIN_IMAGE_UNIQUE_COLORS:
        problems.append(f"image has only {unique} unique sampled colors")
    if ink_fraction < MIN_INK_FRACTION:
        problems.append(f"image appears blank (ink fraction {ink_fraction:.5f})")
    if dark == 0:
        problems.append("image contains no dark pixels (labels/grid missing?)")
    if expected_width is not None and abs(width - expected_width) > tolerance_px:
        problems.append(f"width {width}px != expected {expected_width}px")
    if expected_height is not None and abs(height - expected_height) > tolerance_px:
        problems.append(f"height {height}px != expected {expected_height}px")
    blank = (
        bool(problems)
        and unique < MIN_IMAGE_UNIQUE_COLORS
        or ink_fraction < MIN_INK_FRACTION
    )
    diagnostics.update(
        {
            "readable": True,
            "width_px": width,
            "height_px": height,
            "expected_width_px": expected_width,
            "expected_height_px": expected_height,
            "unique_sampled_colors": unique,
            "dominant_color": max(colors, key=colors.get) if colors else None,
            "dominant_fraction": round(dominant / samples, 5) if samples else 0.0,
            "non_white_fraction": round(non_white / samples, 5) if samples else 0.0,
            "dark_fraction": round(dark / samples, 5) if samples else 0.0,
            "blank": blank,
            "problems": problems,
            "ok": not problems,
        }
    )
    return diagnostics
