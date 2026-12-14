# Raster acceleration and parity checks

Run the following command from the repository root in the development environment with QGIS installed.

```sh
python -m pytest -q tests/test_turbo_parity.py tests/test_turbo_surface_parity.py tests/test_turbo_clip_kde.py tests/test_hillshade_science.py
```

The paired tests set `GISMAP_TURBO=1` and `GISMAP_TURBO=0` separately and check which algorithm ran. The vector comparisons need GeoPandas, Pyogrio, Shapely and PyProj installed in QGIS Python. The FFT tests also need SciPy. The GDAL hillshade and clip comparisons exercise the QGIS GDAL provider and require its command-line utilities.

## Hillshade

The accelerated `gdal:hillshade` path uses GDAL DEMProcessing with an in-memory output. It reports `gismap:gdal_hillshade`. The tests compare every output cell, including the outer ring and cells around a NoData gap, with the GDAL provider. The default excludes incomplete neighborhoods. Set `COMPUTE_EDGES=true` for edge estimation. The optional `MULTIDIRECTIONAL` mode uses GDAL's blend.

The accelerated `native:hillshade` path retains `gismap:numpy_hillshade` and its optional Mark-style four-direction blend. This extension weights each illumination by the squared sine of the difference between slope aspect and light azimuth. It can produce different brightness from GDAL. Reproject a geographic DEM before either operation.

## Clip and density

A Byte or UInt16 clip with a negative NoData sentinel uses a wider signed output type. To request the same representation explicitly in QGIS, set `DATA_TYPE=5` (Int32) for `gdal:cliprasterbymasklayer`. The test preserves a valid value of 255 and remaps source NoData to -9999.

Raw point density uses an FFT when observations coincide with cell centers. For subpixel positions it evaluates the kernel within the radius of each point. The implicit grid includes QGIS's trailing row and column. When the default extent contains a partial row, QGIS performs the calculation to preserve its sampling origin.

In worker workflows, a raw KDE step can request `extent=[xmin, ymin, xmax, ymax]` in projected units. The grid starts at the upper left, with enough whole cells to cover the extent. Points outside the rectangle contribute wherever their radius intersects a cell center. The QGIS heatmap algorithm has no explicit target grid, so the fallback evaluates raw kernels on this grid as well. Grids above 25 million cells require a coarser resolution. Scaled KDE uses the provider's default extent.

Uncovered cells remain NoData unless `fill_nodata=true`. A cell covered by a zero-weight point is valid. The paired tests compare complete masks and densities for centered and corner observations against QGIS and compare the explicit-grid FFT results against direct evaluation.
