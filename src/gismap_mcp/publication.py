"""User-selected print targets. No publisher compliance is inferred."""
import math

from PIL import Image

from .qgis_worker.board import validate


def target(raw):
    limits = dict(
        width_mm=(85, 220), max_height_mm=(80, 400), min_pt=(5, 12), dpi=(150, 1200)
    )
    if not isinstance(raw, dict) or set(raw)-set(limits):
        raise ValueError("Invalid paper print settings")
    for key, value in raw.items():
        low, high = limits[key]
        if (type(value) not in (float,int) or not low <= value <= high or
                (key == "dpi" and type(value) is not int)):
            raise ValueError(f"Invalid print setting {key}")
    return dict(width_mm=180, max_height_mm=250, min_pt=6.5, dpi=600) | raw


def compose(brief, design, votes, advice):
    spec = brief.get("board")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ValueError("paper.board must be an object")
    if brief.get("line") is not None:
        raise ValueError("Use the profile layout without a board for transects")
    steps = spec.get("steps")
    defaults = ["summary", "bars"] + (["workflow"] if steps else [])
    structure = (design or {}).get("structure", {})
    # Only transfer charts backed by supplied observations. Preserve explicit order.
    plots = spec.get("plots", {})
    if isinstance(plots,dict) and "modules" not in spec:
        candidates = (["bars", *plots] if plots else defaults)
        order = [key for key in structure.get("charts", []) if key in candidates]
        defaults = list(
            dict.fromkeys(order + candidates + (["workflow"] if steps else []))
        )
    if advice.get("order") == "workflow-first" and steps and not plots:
        defaults = ["workflow", "summary", "bars"]
    images = (design or {}).get("images", [])
    side = "bottom" if images and images[0]["aspect"] > 1.3 else "right"
    placement = advice.get("placement", structure.get("placement", side))
    source = (
        "model" if advice.get("placement") else ("reference" if images else "default")
    )
    for vote in votes:
        layout = vote["layout"]
        if not layout:
            continue
        if vote["vote"] == 1:
            placement = layout["placement"]
            if set(defaults) == set(layout["modules"]):
                defaults = layout["modules"]
            source = "approved"
        elif layout["placement"] == placement:
            placement = "bottom" if placement == "right" else "right"
            source = "avoided"
        break
    if "placement" in spec:
        source = "request"
    elif brief.get("print", {}).get("width_mm",180) < 144:
        source, placement = "narrow_page", "bottom"
    if design is not None:
        design["placement_source"] = source
    board = validate({"placement":placement, "modules":defaults, **spec})
    if steps and "workflow" not in board["modules"]:
        raise ValueError("Include workflow in modules to show the supplied steps")
    return board


def preflight(out, entry, result, spec):
    issues = []
    page = entry["page_mm"]
    w,h = page["width_mm"], page["height_mm"]
    if abs(w-spec["width_mm"]) > .15:
        issues.append("page_width")
    if h > spec["max_height_mm"]+.15:
        issues.append("page_height")
    with Image.open(out/entry["png"]) as im:
        pixels = list(im.size)
        dpi = im.info.get("dpi", (0,0))
        if (
            any(abs(n - mm * spec["dpi"] / 25.4) > 2 for n, mm in zip(pixels, (w, h)))
            or min(dpi) + 0.1 < spec["dpi"]
        ):
            issues.append("resolution")
    pdf = out/entry["pdf"]
    with pdf.open("rb") as file:
        if file.read(5) != b"%PDF-":
            issues.append("pdf_header")
    if not (out/entry["project"]).is_file():
        issues.append("project")
    layout = result["layout"]
    typography = layout.get("typography", {})
    style = entry["style"]
    sizes = [
        typography.get("min_pt"),
        typography.get("title_pt"),
        *style.get("legend_pt", []),
        *(s[2] for s in style.get("scale_styles", [])),
        style.get("grid_pt"),
    ]
    minimum = min((s for s in sizes if s), default=0)
    if minimum+.01 < spec["min_pt"]:
        issues.append("small_text")
    if result.get("review_required") or not layout.get("all_items_within_page", True):
        issues.append("layout_review")
    if entry.get("statistics"):
        stats = layout["map_statistics"]
        if not math.isclose(
            sum(c["percent"] for c in stats["classes"]), 100, abs_tol=0.01
        ):
            issues.append("class_total")
    from .prepress import inspect_pdf, proof_colors
    evidence = inspect_pdf(pdf) if "pdf_header" not in issues else {}
    if evidence.get("missing_fonts"):
        issues.append("unembedded_fonts")
    if evidence.get("error"):
        issues.append("pdf_unverified")
    if evidence.get("vector_paths") == 0:
        issues.append("no_vector_paths")
    if evidence.get("text_runs") == 0:
        issues.append("no_pdf_text")
    if "pages" in evidence:
        pages = evidence["pages"]
        if len(pages) != 1:
            issues.append("pdf_page_count")
        # QGIS rounds PDF dimensions to whole points. Allow half a point.
        elif abs(pages[0]["width_mm"] - w) > .2 or abs(pages[0]["height_mm"] - h) > .2:
            issues.append("pdf_page_size")
    if evidence.get("thin_strokes") or evidence.get("zero_width_strokes"):
        issues.append("thin_stroke")
    colors = proof_colors(
        out / entry["png"], style.get("palettes", {}), style.get("ramps")
    )
    if any(item["collisions"] for item in colors.values()):
        issues.append("palette_contrast")
    return dict(pdf_evidence=evidence, color_proofs=colors,
                project=entry["project"], pixels=pixels, dpi=round(min(dpi),2),
                minimum_measured_pt=minimum, page_mm=page, issues=issues)
