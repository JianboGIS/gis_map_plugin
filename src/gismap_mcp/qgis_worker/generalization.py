"""Display-only geometry, raster and style generalization in print units."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def positive_mm(value, name):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(value)


def pixel_threshold(area_mm2, metres_per_mm, cell_area):
    area = positive_mm(area_mm2, "min_area_mm2") * metres_per_mm ** 2
    return max(1, math.ceil(area / positive_mm(cell_area, "pixel area") - 1e-9))


def print_style(spec, width_mm):
    """Use print-size floors for strokes and type, and thin secondary label
    candidates."""
    if not spec or "qml_path" in spec:
        return spec
    ratio = min(1., max(.35, width_mm / 160.))
    if ratio == 1:
        return spec
    result = dict(spec)
    for key, floor in (("stroke_width", .11), ("casing_mm", .05), ("size", 1.15)):
        if type(spec.get(key)) in (int, float) and spec[key] > 0:
            result[key] = round(min(spec[key], max(floor, spec[key] * ratio ** .38)), 3)
    labels = spec.get("labels")
    if not isinstance(labels, dict) or not labels.get("role"):
        return result
    from .styling import _GEOGRAPHIC_LABELS

    role = labels["role"]
    defaults = _GEOGRAPHIC_LABELS.get(role)
    if not defaults:
        return result
    labels = dict(labels)
    size = float(labels.get("font_size", defaults["font_size"]))
    labels["font_size"] = round(min(size, max(6, size * ratio ** .22)), 1)
    if (
        role in ("district", "tributary", "peak")
        and type(labels.get("limit")) is int
        and labels["limit"] > 0
    ):
        labels["limit"] = max(1, round(labels["limit"] * ratio ** 1.3))
    if role in ("river", "tributary") and labels.get("repeat_mm"):
        labels["repeat_mm"] = round(float(labels["repeat_mm"]) / ratio ** .35, 2)
    result["labels"] = labels
    return result


def _shared_faces(geometries, tolerance):
    """Node once across all selected levels, retaining the original face memberships."""
    import numpy as np
    import shapely as s

    if not hasattr(s, "coverage_simplify"):
        raise ValueError(
            "Shared polygon simplification requires Shapely 2.1 with GEOS 3.12+"
        )
    edges = s.union_all(s.boundary(geometries))
    faces = s.get_parts(s.polygonize(s.get_parts(edges)))
    if not len(faces) or not s.coverage_is_valid(faces):
        raise ValueError("Cannot construct a valid polygon coverage")
    face_ids, owners = s.STRtree(geometries).query(
        s.point_on_surface(faces), predicate="within"
    )
    memberships = [[] for _ in geometries]
    for face, owner in zip(face_ids, owners):
        memberships[owner].append(face)
    if not all(memberships):
        raise ValueError("One or more areas have no recoverable polygon faces")
    original = s.area(geometries)
    for _ in range(6):
        simple = s.coverage_simplify(faces, tolerance)
        if s.coverage_is_valid(simple):
            merged = np.array(
                [s.coverage_union_all(simple[ids]) for ids in memberships]
            )
            drift = np.abs(s.area(merged) / original - 1)
            if s.is_valid(merged).all() and drift.max() <= .01:
                return merged, tolerance
        tolerance /= 2
    raise ValueError(
        "Could not preserve valid polygons within 1% per-feature area drift"
    )


def vector_copies(entries, target):
    """Write display GeoPackages with native field definitions and original
    attributes."""
    import numpy as np
    import shapely as s
    from qgis.core import QgsVectorFileWriter, QgsWkbTypes, QgsProject, QgsGeometry

    reports = {}
    polygons = [e for e in entries if int(e[1].geometryType()) == 2]
    lines = [e for e in entries if int(e[1].geometryType()) == 1]
    if len(lines) + len(polygons) != len(entries):
        raise ValueError("tolerance_mm requires a line or polygon layer")
    if len({e[2] for e in polygons}) > 1:
        raise ValueError("Shared polygon layers require the same tolerance_mm")
    for batch in ([polygons] if polygons else []) + [[line] for line in lines]:
        features = [list(layer.getFeatures()) for _, layer, _ in batch]
        if not all(features):
            raise ValueError("Cannot simplify empty vector layers")
        original = s.from_wkb(
            [bytes(f.geometry().asWkb()) for group in features for f in group]
        )
        if (
            not s.is_valid(original).all()
            or s.is_empty(original).any()
            or s.has_z(original).any()
        ):
            raise ValueError("Simplification requires valid nonempty 2D geometries")
        tolerance = batch[0][2]
        polygon = int(batch[0][1].geometryType()) == 2
        if polygon:
            result, tolerance = _shared_faces(original, tolerance)
        else:
            result = s.simplify(original, tolerance, preserve_topology=True)
        first = 0
        for (idx, layer, requested), group in zip(batch, features):
            path = target.with_name(
                f"{target.stem}_display_{idx}_{uuid4().hex[:10]}.gpkg"
            )
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName = "GPKG"
            options.layerName = "display"
            writer = QgsVectorFileWriter.create(
                str(path),
                layer.fields(),
                QgsWkbTypes.multiType(layer.wkbType()),
                layer.crs(),
                QgsProject.instance().transformContext(),
                options,
            )
            if writer.hasError():
                raise ValueError(writer.errorMessage())
            subset = slice(first, first + len(group))
            try:
                for feature, geom in zip(group, result[subset]):
                    g = QgsGeometry()
                    g.fromWkb(bytes(s.to_wkb(geom)))
                    g.convertToMultiType()
                    feature.setGeometry(g)
                    if not writer.addFeature(feature):
                        raise ValueError(writer.lastError())
                if not writer.flushBuffer():
                    raise ValueError(writer.lastError())
            finally:
                del writer
            report = dict(output_path=str(path.resolve()), features=len(group),
                          algorithm="shared_faces" if polygon else "douglas_peucker",
                          requested_m=requested, tolerance_m=tolerance,
                          vertices_before=int(s.get_num_coordinates(original[subset]).sum()),
                          vertices_after=int(s.get_num_coordinates(result[subset]).sum()))
            if polygon:
                report["max_area_change_pct"] = float(
                    np.abs(s.area(result[subset]) / s.area(original[subset]) - 1).max()
                    * 100
                )
            reports[idx] = report
            first += len(group)
    return reports


def sieve_classes(source_path, project_path, options):
    import numpy as np
    from osgeo import gdal

    if not isinstance(options, dict):
        raise ValueError("generalize requires min_pixels and optional protected_values")
    threshold = options.get("min_pixels")
    protected = options.get("protected_values", [])
    budget = options.get("max_changed_fraction", 1)
    if type(budget) not in (int, float) or not 0 <= budget <= 1:
        raise ValueError("max_changed_fraction must be between 0 and 1")
    minimum = 1 if "min_area_mm2" in options else 2
    if type(threshold) is not int or not minimum <= threshold <= 2147483647:
        raise ValueError("min_pixels must be an integer >= 2")
    if not isinstance(protected, list) or any(type(v) is not int for v in protected):
        raise ValueError("protected_values must be a list of integer class codes")
    source = gdal.Open(str(source_path))
    if source is None or source.RasterCount != 1:
        raise ValueError("Generalization requires a single-band classified raster")
    band = source.GetRasterBand(1)
    width, height = source.RasterXSize, source.RasterYSize
    mask = gdal.GetDriverByName("MEM").Create("", width, height, 1, gdal.GDT_Byte)
    valid_band = mask.GetRasterBand(1)
    block = max(1, 1048576 // width)
    total = 0
    for row in range(0, height, block):
        window = (0, row, width, min(block, height - row))
        values = band.ReadAsArray(*window)
        valid = band.GetMaskBand().ReadAsArray(*window) != 0
        codes = values[valid]
        total += int(codes.size)
        if (not np.isfinite(codes).all() or (codes < -2147483648).any()
                or (codes > 2147483647).any() or (codes != np.trunc(codes)).any()):
            raise ValueError("The display sieve accepts integer class codes only")
        valid_band.WriteArray(
            (valid & ~np.isin(values, protected)).astype("uint8"), 0, row
        )

    project = Path(project_path)
    project.parent.mkdir(parents=True, exist_ok=True)
    target = project.with_name(f"{project.stem}_display_{uuid4().hex[:12]}.tif")
    requested = threshold
    with TemporaryDirectory(dir=project.parent) as staging:
        temp = Path(staging) / "display.tif"
        output = gdal.GetDriverByName("GTiff").CreateCopy(
            str(temp), source, options=["COMPRESS=LZW", "TILED=YES"])
        if output is None:
            raise ValueError("Could not create display raster")
        try:
            dest = output.GetRasterBand(1)
            while True:
                changed = 0
                if (
                    threshold > 1
                    and gdal.SieveFilter(band, valid_band, dest, threshold, 4) != 0
                ):
                    raise ValueError("Raster sieve failed")
                for row in range(0, height, block):
                    window = (0, row, width, min(block, height - row))
                    original = band.ReadAsArray(*window)
                    if threshold == 1:
                        dest.WriteArray(original, 0, row)
                        continue
                    result = dest.ReadAsArray(*window)
                    valid = valid_band.ReadAsArray(*window) != 0
                    result[~valid] = original[~valid]
                    changed += int(np.count_nonzero(valid & (original != result)))
                    dest.WriteArray(result, 0, row)
                if changed <= total * budget:
                    break
                # Always retry against the original, never an already sieved copy.
                threshold = max(1, threshold // 2)
            output.FlushCache()
        finally:
            dest = output = None
        for file in sorted(Path(staging).iterdir(), key=lambda path: path == temp):
            file.replace(target.with_name(target.name + file.name[len(temp.name):]))
    return {"output_path": str(target.resolve()), "min_pixels": threshold,
            "requested_pixels": requested, "valid_pixels": total,
            "changed_fraction": changed / max(1, total), "max_changed_fraction": budget,
            "protected_values": protected, "changed_pixels": changed}
