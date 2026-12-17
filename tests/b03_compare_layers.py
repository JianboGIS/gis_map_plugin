"""Independent full-layer checks for the two small B03 QGIS replay fixtures."""

import json
import math
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr


def compare_raster(before, after):
    ref, out = (gdal.Open(str(path)) for path in (before, after))
    assert ref.RasterCount == out.RasterCount == 1
    assert ref.GetSpatialRef().IsSame(out.GetSpatialRef())
    assert ref.GetGeoTransform() == out.GetGeoTransform()
    a, b = ref.GetRasterBand(1), out.GetRasterBand(1)
    assert a.DataType == b.DataType == gdal.GDT_Float32
    assert a.GetNoDataValue() == b.GetNoDataValue()
    valid = a.GetMaskBand().ReadAsArray() != 0
    assert valid.any() and np.array_equal(valid, b.GetMaskBand().ReadAsArray() != 0)
    left, right = a.ReadAsArray()[valid], b.ReadAsArray()[valid]
    assert np.isfinite(left).all() and np.isfinite(right).all()
    np.testing.assert_allclose(right, left, rtol=1e-5, atol=1e-5)
    return {
        "shape": list(valid.shape),
        "valid_cells": int(valid.sum()),
        "max_abs_error": float(np.abs(left - right).max()),
    }


def feature_index(layer):
    fields = {f.GetName(): f.GetTypeName() for f in layer.schema}
    key = "zone" if "zone" in fields else "name"
    rows = {}
    for feature in layer:
        value = feature[key]
        assert value is not None and value not in rows
        geom = feature.GetGeometryRef()
        assert geom and not geom.IsEmpty() and geom.IsValid()
        rows[value] = (feature.items(), geom.Clone())
    assert rows
    return fields, rows


def compare_polygons(before, after):
    ref, out = (ogr.Open(str(path), 0) for path in (before, after))
    assert ref.GetLayerCount() == out.GetLayerCount() == 1
    a, b = ref.GetLayer(0), out.GetLayer(0)
    assert a.GetSpatialRef().IsSame(b.GetSpatialRef())
    assert a.GetGeomType() == b.GetGeomType()
    fields, left = feature_index(a)
    other_fields, right = feature_index(b)
    assert fields == other_fields and left.keys() == right.keys()
    errors = []
    for key, (values, geometry) in left.items():
        attrs, actual = right[key]
        assert geometry.GetGeometryType() == actual.GetGeometryType()
        # Identical inputs, QGIS version and parameters must preserve the footprint.
        diff = geometry.SymDifference(actual)
        assert diff is not None and diff.IsEmpty(), (before.name, key)
        for field, value in values.items():
            if isinstance(value, float):
                assert math.isfinite(value) and math.isfinite(attrs[field])
                error = abs(attrs[field] - value)
                assert error <= 1e-8 + 1e-6 * abs(value)
                errors.append(error)
            else:
                assert attrs[field] == value
    if before.name == "03_zonal.gpkg":
        assert {"z_mean", "z_max"} <= fields.keys() and len(errors) >= 2 * len(left)
    return {
        "features": len(left),
        "fields": sorted(fields),
        "max_abs_error": max(errors, default=0),
        "empty_symmetric_differences": len(left),
    }


def main():
    gdal.UseExceptions()
    ogr.UseExceptions()
    ref, out = map(Path, sys.argv[1:])
    report = {}
    for path in sorted(ref.iterdir()):
        if path.suffix in {".tif", ".gpkg"}:
            compare = compare_raster if path.suffix == ".tif" else compare_polygons
            report[path.name] = compare(path, out / path.name)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
