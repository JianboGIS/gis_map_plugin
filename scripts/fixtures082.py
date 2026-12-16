"""Generate deterministic A01 data in a new directory with QGIS Python."""

from pathlib import Path
import sys


def vectors(folder, srs):
    from osgeo import ogr

    for filename, driver in [
        ("grid.gpkg", "GPKG"),
        ("grid.shp", "ESRI Shapefile"),
        ("points.gpkg", "GPKG"),
        ("wide.gpkg", "GPKG"),
    ]:
        wide = filename.startswith("wide")
        point = wide or filename.startswith("points")
        db = ogr.GetDriverByName(driver).CreateDataSource(str(folder / filename))
        layer = db.CreateLayer(
            filename.split(".")[0], srs, ogr.wkbPoint if point else ogr.wkbPolygon
        )
        cols = (
            ["v%02d" % j for j in range(100)]
            if wide
            else [
                "adcode",
                "income",
                "risk",
                "density",
                "year",
                "num_txt",
                "label",
                "pop_total",
            ]
        )
        for name in cols:
            typ = ogr.OFTString if name in {"label", "num_txt"} else ogr.OFTInteger
            layer.CreateField(ogr.FieldDefn(name, typ))
        layer.StartTransaction()
        for i in range(100000 if wide else 9):
            x = 500000 + (i % 3) * 1000
            y = 3100000 + (i // 3) * 1000
            feat = ogr.Feature(layer.GetLayerDefn())
            if point:
                geom = ogr.CreateGeometryFromWkt(f"POINT ({x + 500} {y + 500})")
            else:
                geom = ogr.CreateGeometryFromWkt(
                    f"POLYGON (({x} {y},{x + 1000} {y},{x + 1000} {y + 1000},"
                    f"{x} {y + 1000},{x} {y}))"
                )
            feat.SetGeometry(geom)
            vals = (
                [i + j for j in range(99)] + [int(i == 99999)]
                if wide
                else [
                    430100 + i,
                    i % 3 + 1,
                    i // 3 + 1,
                    i * i,
                    2026,
                    str(i + 10),
                    f"Zone {i}",
                    100 + i * i,
                ]
            )
            for idx, val in enumerate(vals):
                feat.SetField(idx, val)
            if layer.CreateFeature(feat):
                raise RuntimeError(filename)
        layer.CommitTransaction()
        feat = layer = db = None


def generate(folder):
    import numpy as np
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    ogr.UseExceptions()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32650)
    folder.mkdir(parents=True)
    vectors(folder, srs)
    for name, mod in [("classes", 4), ("values", 900)]:
        ds = gdal.GetDriverByName("GTiff").Create(
            str(folder / (name + ".tif")), 30, 30, 1, gdal.GDT_Float32
        )
        ds.SetProjection(srs.ExportToWkt())
        ds.SetGeoTransform((500000, 100, 0, 3103000, 0, -100))
        band = ds.GetRasterBand(1)
        band.SetNoDataValue(-9999)
        a = np.arange(900, dtype="float32").reshape(30, 30) % mod
        a[0, 0] = -9999
        band.WriteArray(a)
        band = ds = None


if __name__ == "__main__":
    generate(Path(sys.argv[1]).resolve())
