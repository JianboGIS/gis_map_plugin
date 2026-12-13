if __name__ == "__main__":
    from pathlib import Path
    from gismap_mcp.utils.presets import load_presets

    from osgeo import gdal
    from qgis.core import (QgsApplication, QgsMapSettings, QgsMapRendererParallelJob,
                           QgsRasterLayer, QgsVectorLayer)
    from qgis.PyQt.QtCore import QSize
    from gismap_mcp.qgis_worker.styling import apply_raster_style, apply_vector_style

    app = QgsApplication([], False)
    app.initQgis()
    lib = load_presets()

    def render(layer, name):
        settings = QgsMapSettings()
        settings.setLayers([layer])
        settings.setOutputSize(QSize(512, 256))
        settings.setExtent(layer.extent())
        job = QgsMapRendererParallelJob(settings)
        job.start()
        job.waitForFinished()
        img = job.renderedImage()
        assert img.save(name + ".png")
        return img

    ds = gdal.GetDriverByName("GTiff").Create("bands.tif", 256, 128, 4)
    ds.SetGeoTransform((0, 1, 0, 128, 0, -1))
    for i in range(1, 5):
        ds.GetRasterBand(i).WriteRaster(0, 0, 256, 128, bytes(
            (x, y, 255-x, 255-y)[i-1] for y in range(128) for x in range(256)))
    ds = None
    layer = QgsRasterLayer(str(Path("bands.tif").resolve()), "bands")
    for name, bands, expected in [("rgb", [1, 2, 3], (64, 32, 191)),
                                  ("falsecolor", [4, 1, 2], (223, 64, 32))]:
        apply_raster_style(
            layer, dict(renderer="rgb", bands=bands, stretch="none"), lib
        )
        assert render(layer, name).pixelColor(129, 65).getRgb()[:3] == expected
    apply_raster_style(
        layer,
        dict(
            renderer="pseudocolor",
            palette=["#ff0000", "#0000ff"],
            color_space="oklch",
            classes=16,
            min_value=0,
            max_value=255,
        ),
        lib,
    )
    img = render(layer, "oklch")
    actual = img.pixelColor(256, 128).getRgb()[:3]
    assert all(abs(a-b) <= 3 for a, b in zip(actual, (178, 0, 184))), actual
    apply_raster_style(
        layer,
        dict(
            renderer="pseudocolor",
            palette=["#ff0000", "#0000ff"],
            discrete=True,
            classes=2,
            min_value=0,
            max_value=254,
        ),
        lib,
    )
    img = render(layer, "discrete")
    assert img.pixelColor(255, 128).name() == "#ff0000"
    assert img.pixelColor(257, 128).name() == "#0000ff"
    assert img.pixelColor(509, 128).name() == "#0000ff"
    from qgis.core import QgsFeature, QgsGeometry, QgsRectangle
    area = QgsVectorLayer("Polygon?field=x:double&field=y:double", "area", "memory")
    for i, x in enumerate([.01, .05]):
        feature = QgsFeature(area.fields())
        feature.setAttributes([x, 1.5])
        feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(i, 0, i+1, 1)))
        area.dataProvider().addFeature(feature)
    area.updateExtents()
    for mode in ["bivariate", "significance"]:
        apply_vector_style(area, dict(renderer=mode, fields=["x", "y"], field="x",
                                      color="#80112233", colors=[["#80112233"]*3]*3,
                                      x_cuts=[1, 2], y_cuts=[1, 2]), lib)
        assert area.renderer().rootRule().children()[0].symbol().color().alpha() == 128
        img = render(area, mode)
        assert any(img.pixelColor(i, 128).name() != "#ffffff" for i in range(80, 120))
        if mode == "significance":
            assert all(
                img.pixelColor(i, 128).name() == "#ffffff" for i in range(300, 340)
            )
