"""Instrument only benchmark subprocesses."""

from pathlib import Path

from gismap_mcp.qgis_worker import runner

original = runner._dispatch


def dispatch(state, action, params):
    from qgis.core import Qgis

    if action.startswith("bench_"):
        import numpy as np
        from osgeo import gdal

        n = params["n"]
        path = params["path"]
        if action == "bench_make":
            ds = gdal.GetDriverByName("GTiff").Create(path, n, n, 1, gdal.GDT_Float32)
            ds.SetGeoTransform((110, 0.0001, 0, 31, 0, -0.0001))
            ds.SetProjection("EPSG:4326")
            for i in range(0, n, 128):
                ds.GetRasterBand(1).WriteArray(
                    np.arange(i * n, min(i + 128, n) * n, dtype=np.int64).reshape(-1, n)
                    % 997,
                    0,
                    i,
                )
            return {"qgis": Qgis.QGIS_VERSION}
        ds = gdal.Open(path)
        assert (ds.RasterYSize, ds.RasterXSize) == (n, n)
        errors = 0
        for i in range(0, n, 128):
            count = min(128, n - i)
            a = ds.ReadAsArray(0, i, n, count)
            errors += int(
                np.count_nonzero(
                    a
                    != (np.arange(i * n, (i + count) * n).reshape(-1, n) % 997) * 2 + 1
                )
            )
        return {"wrong_pixels": errors}
    if action == "raster_calculator":
        result = original(state, action, params)
        import ctypes

        counters = (ctypes.c_size_t * 10)()
        counters[0] = ctypes.sizeof(counters)
        if ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.c_void_p(-1), ctypes.byref(counters), ctypes.sizeof(counters)
        ):
            result["_peak"] = counters[1]
        return result
    if action != "create_map_layout":
        return original(state, action, params)
    from gismap_mcp.qgis_worker import layout_export

    calls = []
    export = layout_export._export_one

    def counted(*args, **kwargs):
        result = export(*args, **kwargs)
        p = Path(result["path"])
        calls.append([p.suffix, p.stat().st_size])
        return result

    layout_export._export_one = counted
    try:
        result = original(state, action, params)
    finally:
        layout_export._export_one = export
    result["_calls"] = calls
    return result


runner._dispatch = dispatch
raise SystemExit(runner.main())
