"""Worker-local capability probes, dataset storage, locks and GDAL/OGR I/O."""

from __future__ import annotations

import math
import os
import threading
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

MEM_PREFIX = "mem://"
DEFAULT_RASTER_NODATA = -9999.0

# ---------------------------------------------------------------------------
# Environment toggles & capability probes
# ---------------------------------------------------------------------------


def turbo_enabled() -> bool:
    """Return ``True`` unless explicitly disabled via ``GISMAP_TURBO=0``."""

    return os.environ.get("GISMAP_TURBO", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def is_mem_uri(value: Any) -> bool:
    """Return ``True`` when *value* addresses an in-worker virtual dataset."""

    return isinstance(value, str) and value.startswith(MEM_PREFIX)


GDAL_IO_LOCK = threading.RLock()
_GDAL_CONFIG_LOCK = threading.Lock()
_GDAL_CONFIGURED = False


def configure_gdal_speed_options() -> None:
    """Enable multi-threaded GDAL processing and non-blocking SQLite GPKG I/O once."""

    global _GDAL_CONFIGURED
    if _GDAL_CONFIGURED:
        return
    with _GDAL_CONFIG_LOCK:
        if _GDAL_CONFIGURED:
            return
        try:
            from osgeo import gdal

            with GDAL_IO_LOCK:
                gdal.SetConfigOption(
                    "GDAL_NUM_THREADS", os.environ.get("GDAL_NUM_THREADS", "4")
                )
                gdal.SetConfigOption(
                    "OGR_SQLITE_SYNCHRONOUS",
                    os.environ.get("OGR_SQLITE_SYNCHRONOUS", "OFF"),
                )
                gdal.SetConfigOption(
                    "OGR_SQLITE_CACHE", os.environ.get("OGR_SQLITE_CACHE", "128")
                )
            _GDAL_CONFIGURED = True
        except Exception:
            pass


@lru_cache(maxsize=1)
def has_numpy_gdal() -> bool:
    try:
        import numpy  # noqa: F401
        from osgeo import gdal  # noqa: F401

        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def has_scipy() -> bool:
    try:
        import scipy.ndimage  # noqa: F401
        import scipy.signal  # noqa: F401

        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def has_vector_turbo() -> bool:
    try:
        import geopandas  # noqa: F401
        import pyogrio  # noqa: F401
        import pyproj  # noqa: F401
        import shapely  # noqa: F401

        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Thread-safe in-memory dataset registry & file read cache
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MemRaster:
    array: Any  # numpy.ndarray (2D float32/float64/uint8/...)
    geotransform: tuple[float, float, float, float, float, float]
    wkt: str
    authid: str | None
    nodata: float | None = DEFAULT_RASTER_NODATA
    dtype_name: str = "Float32"

    @property
    def shape(self) -> tuple[int, int]:
        height, width = int(self.array.shape[0]), int(self.array.shape[1])
        return height, width

    @property
    def bbox(self) -> list[float]:
        height, width = self.shape
        x0, px, rx, y0, ry, py = self.geotransform
        if rx == 0.0 and ry == 0.0:
            xs = [x0, x0 + px * width]
            ys = [y0, y0 + py * height]
            return [min(xs), min(ys), max(xs), max(ys)]
        corners_x = [
            x0,
            x0 + px * width,
            x0 + rx * height,
            x0 + px * width + rx * height,
        ]
        corners_y = [
            y0,
            y0 + ry * width,
            y0 + py * height,
            y0 + ry * width + py * height,
        ]
        return [min(corners_x), min(corners_y), max(corners_x), max(corners_y)]


@dataclass(frozen=True)
class MemVector:
    gdf: Any  # geopandas.GeoDataFrame
    authid: str | None
    geometry_type: str

    @property
    def feature_count(self) -> int:
        return int(len(self.gdf))

    @property
    def fields(self) -> list[str]:
        geom_col = getattr(getattr(self.gdf, "geometry", None), "name", "geometry")
        return [str(col) for col in self.gdf.columns if col != geom_col]

    @property
    def bbox(self) -> list[float] | None:
        if len(self.gdf) == 0:
            return None
        bounds = self.gdf.total_bounds
        if not all(math.isfinite(float(v)) for v in bounds):
            return None
        return [float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])]


class MemoryDatasetStore:
    """Thread-safe RAM dataset store + stat-validated read cache."""

    def __init__(self, max_cached_files: int = 32) -> None:
        self._lock = threading.RLock()
        self._mem: dict[str, MemRaster | MemVector] = {}
        self._read_cache: dict[str, tuple[tuple[int, ...], MemRaster | MemVector]] = {}
        self._read_order: list[str] = []
        self._max_cached_files = max_cached_files

    @staticmethod
    def _norm_key(path: str | os.PathLike[str]) -> str:
        raw = os.fspath(path)
        try:
            resolved = os.path.realpath(raw)
        except (OSError, ValueError):
            resolved = os.path.abspath(raw)
        return os.path.normcase(resolved)

    def put_mem(self, uri: str, obj: MemRaster | MemVector) -> str:
        with self._lock:
            self._mem[uri] = obj
        return uri

    def get_mem(self, uri: str) -> MemRaster | MemVector | None:
        with self._lock:
            return self._mem.get(uri)

    def delete_mem(self, uri: str) -> None:
        with self._lock:
            self._mem.pop(uri, None)

    def clear_prefix(self, prefix: str) -> None:
        with self._lock:
            stale = [k for k in self._mem if k.startswith(prefix)]
            for key in stale:
                self._mem.pop(key, None)

    def invalidate_path(self, path: str | os.PathLike[str]) -> None:
        if is_mem_uri(path):
            self.delete_mem(str(path))
            return
        key = self._norm_key(path)
        with self._lock:
            self._read_cache.pop(key, None)
            if key in self._read_order:
                self._read_order.remove(key)

    @staticmethod
    def _file_signature(path: Path) -> tuple[int, ...]:
        """Track companion files without scanning the containing directory."""
        suffix = path.suffix.lower()
        companions = []
        if suffix == ".shp":
            companions = [
                path.with_suffix(ext)
                for ext in (".dbf", ".prj", ".qpj", ".shx", ".cpg")
            ]
        elif suffix in (".gpkg", ".sqlite"):
            companions = [Path(str(path) + "-wal")]
        elif suffix in (".tif", ".tiff"):
            companions = [Path(str(path) + ext) for ext in (".aux.xml", ".msk")]
            companions.extend(
                path.with_suffix(ext) for ext in (".tfw", ".tifw", ".wld")
            )
        st = path.stat()
        signature = [st.st_mtime_ns, st.st_size, st.st_ino]
        for companion in companions:
            try:
                st = companion.stat()
            except FileNotFoundError:
                signature.extend((-1, -1, -1))
            else:
                signature.extend((st.st_mtime_ns, st.st_size, st.st_ino))
        return tuple(signature)

    def get_cached_file(self, path: Path) -> MemRaster | MemVector | None:
        try:
            sig = self._file_signature(path)
        except OSError:
            return None
        key = self._norm_key(path)
        with self._lock:
            entry = self._read_cache.get(key)
            if entry is not None and entry[0] == sig:
                return entry[1]
        return None

    def put_cached_file(self, path: Path, obj: MemRaster | MemVector) -> None:
        try:
            sig = self._file_signature(path)
        except OSError:
            return
        key = self._norm_key(path)
        with self._lock:
            self._read_cache[key] = (sig, obj)
            if key in self._read_order:
                self._read_order.remove(key)
            self._read_order.append(key)
            while len(self._read_order) > self._max_cached_files:
                oldest = self._read_order.pop(0)
                self._read_cache.pop(oldest, None)

    def reset(self) -> None:
        with self._lock:
            self._mem.clear()
            self._read_cache.clear()
            self._read_order.clear()


STORE = MemoryDatasetStore()

QT_SINGLETON_LOCK = threading.RLock()
_PROJECT_CACHE_LOCK = threading.RLock()
_LOADED_PROJECT_SIG: tuple[str, int, int] | None = None


def set_loaded_project_sig(path: str | Path | None) -> None:
    """Record the stat signature of the `.qgz` currently open in QgsProject."""

    global _LOADED_PROJECT_SIG
    with _PROJECT_CACHE_LOCK:
        if path is None:
            _LOADED_PROJECT_SIG = None
            return
        try:
            p = Path(path).expanduser().resolve()
            st = p.stat()
            _LOADED_PROJECT_SIG = (os.path.normcase(str(p)), st.st_mtime_ns, st.st_size)
        except OSError:
            _LOADED_PROJECT_SIG = None


def is_loaded_project_fresh(path: str | Path) -> bool:
    """Return ``True`` when *path* matches the already-open QgsProject on disk."""

    with _PROJECT_CACHE_LOCK:
        if _LOADED_PROJECT_SIG is None:
            return False
        try:
            p = Path(path).expanduser().resolve()
            st = p.stat()
            sig = (os.path.normcase(str(p)), st.st_mtime_ns, st.st_size)
            return sig == _LOADED_PROJECT_SIG
        except OSError:
            return False


# ---------------------------------------------------------------------------
# Serialization & loading helpers for raster & vector datasets
# ---------------------------------------------------------------------------


def _gdal_dtype_and_nodata(array: Any, nodata: float | None):
    import numpy as np
    from osgeo import gdal

    dtype = array.dtype
    if dtype == np.uint8:
        gtype = gdal.GDT_Byte
        dname = "Byte"
    elif dtype == np.int16:
        gtype = gdal.GDT_Int16
        dname = "Int16"
    elif dtype == np.uint16:
        gtype = gdal.GDT_UInt16
        dname = "UInt16"
    elif dtype == np.uint32:
        gtype = gdal.GDT_UInt32
        dname = "UInt32"
    elif dtype == np.int32:
        gtype = gdal.GDT_Int32
        dname = "Int32"
    elif dtype == np.float64:
        gtype = gdal.GDT_Float64
        dname = "Float64"
    else:
        gtype = gdal.GDT_Float32
        dname = "Float32"
    return gtype, dname, nodata


def _crs_authid_from_wkt(wkt: str | None) -> str | None:
    if not wkt:
        return None
    try:
        from osgeo import osr

        srs = osr.SpatialReference()
        srs.ImportFromWkt(wkt)
        srs.AutoIdentifyEPSG()
        code = srs.GetAuthorityCode(None)
        auth = srs.GetAuthorityName(None)
        if auth and code:
            return f"{auth}:{code}"
    except Exception:
        pass
    return None


def _wkt_from_crs(crs_text: str) -> tuple[str, str | None]:
    from osgeo import osr

    srs = osr.SpatialReference()
    if srs.SetFromUserInput(str(crs_text)) != 0:
        raise ValueError(f"Invalid CRS: {crs_text}")
    wkt = srs.ExportToWkt()
    return wkt, _crs_authid_from_wkt(wkt) or str(crs_text)


def load_mem_raster(path_or_uri: str | Path, *, cache_file: bool = True) -> MemRaster:
    import numpy as np
    from osgeo import gdal

    if is_mem_uri(path_or_uri):
        obj = STORE.get_mem(str(path_or_uri))
        if not isinstance(obj, MemRaster):
            raise FileNotFoundError(
                f"Virtual raster not found in memory: {path_or_uri}"
            )
        return obj

    path = Path(path_or_uri).expanduser().resolve()
    if cache_file:
        cached = STORE.get_cached_file(path)
        if isinstance(cached, MemRaster):
            return cached

    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        ds = gdal.Open(str(path), gdal.GA_ReadOnly)
        if ds is None:
            raise RuntimeError(f"Could not open raster: {path}")
        try:
            band = ds.GetRasterBand(1)
            arr = band.ReadAsArray()
            if arr is None:
                raise RuntimeError(f"Empty raster band: {path}")
            nd = band.GetNoDataValue()
            dname = gdal.GetDataTypeName(band.DataType)
            wkt = ds.GetProjection() or ""
            gt = tuple(float(v) for v in ds.GetGeoTransform())
            authid = _crs_authid_from_wkt(wkt)
            mem = MemRaster(
                array=np.ascontiguousarray(arr),
                geotransform=gt,  # type: ignore[arg-type]
                wkt=wkt,
                authid=authid,
                nodata=float(nd)
                if nd is not None and math.isfinite(float(nd))
                else None,
                dtype_name=dname,
            )
        finally:
            ds = None
    if cache_file and mem.array.nbytes <= 64 * 1024 * 1024:
        STORE.put_cached_file(path, mem)
    return mem


def write_raster_mem_or_disk(mem: MemRaster, output: str | Path) -> dict[str, Any]:
    import numpy as np
    from osgeo import gdal

    configure_gdal_speed_options()
    _, dname, nd = _gdal_dtype_and_nodata(mem.array, mem.nodata)
    stored = MemRaster(
        array=np.ascontiguousarray(mem.array),
        geotransform=mem.geotransform,
        wkt=mem.wkt,
        authid=mem.authid,
        nodata=nd,
        dtype_name=dname,
    )
    if is_mem_uri(output):
        STORE.put_mem(str(output), stored)
        height, width = stored.shape
        return {
            "path": str(output),
            "output_path": str(output),
            "layer_type": "raster",
            "memory_layer": True,
            "band_count": 1,
            "dimensions": {"width": width, "height": height},
            "crs": _crs_meta_dict(stored.authid, stored.wkt, is_geo=None),
            "bbox": stored.bbox,
            "pixel_size": {
                "x": abs(float(stored.geotransform[1])),
                "y": abs(float(stored.geotransform[5])),
            },
        }

    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    STORE.invalidate_path(out_path)
    gtype, dname, nd = _gdal_dtype_and_nodata(stored.array, stored.nodata)
    height, width = stored.shape
    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        drv = gdal.GetDriverByName("GTiff")
        ds = drv.Create(str(out_path), width, height, 1, gtype)
        if ds is None:
            raise RuntimeError(f"Could not create GeoTIFF: {out_path}")
        try:
            ds.SetGeoTransform(stored.geotransform)
            if stored.wkt:
                ds.SetProjection(stored.wkt)
            band = ds.GetRasterBand(1)
            if nd is not None:
                band.SetNoDataValue(float(nd))
            band.WriteArray(stored.array)
            band.FlushCache()
        finally:
            ds = None

    if stored.array.nbytes <= 64 * 1024 * 1024:
        STORE.put_cached_file(out_path, stored)

    return {
        "path": str(out_path),
        "output_path": str(out_path),
        "layer_type": "raster",
        "band_count": 1,
        "dimensions": {"width": width, "height": height},
        "crs": _crs_meta_dict(stored.authid, stored.wkt, is_geo=None),
        "bbox": stored.bbox,
        "pixel_size": {
            "x": abs(float(stored.geotransform[1])),
            "y": abs(float(stored.geotransform[5])),
        },
    }


def _crs_meta_dict(
    authid: str | None, wkt: str | None = None, *, is_geo: bool | None = None
) -> dict[str, Any]:
    if is_geo is None and wkt:
        try:
            from osgeo import osr

            srs = osr.SpatialReference()
            srs.ImportFromWkt(wkt)
            is_geo = bool(srs.IsGeographic())
        except Exception:
            is_geo = None
    return {
        "authid": authid,
        "description": authid,
        "is_geographic": is_geo,
        "valid": bool(authid or wkt),
        "map_units": "degrees" if is_geo else ("meters" if is_geo is False else None),
    }


def load_mem_vector(
    path_or_uri: str | Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    cache_file: bool = True,
) -> MemVector:
    import geopandas as gpd
    import pyogrio

    if is_mem_uri(path_or_uri):
        obj = STORE.get_mem(str(path_or_uri))
        if not isinstance(obj, MemVector):
            raise FileNotFoundError(
                f"Virtual vector not found in memory: {path_or_uri}"
            )
        return obj

    path = Path(path_or_uri).expanduser().resolve()
    if cache_file and bbox is None:
        cached = STORE.get_cached_file(path)
        if isinstance(cached, MemVector):
            return cached

    read_kwargs: dict[str, Any] = {}
    if bbox is not None:
        read_kwargs["bbox"] = bbox
    with GDAL_IO_LOCK:
        gdf = pyogrio.read_dataframe(str(path), **read_kwargs)
    if not isinstance(gdf, gpd.GeoDataFrame):
        gdf = gpd.GeoDataFrame(gdf)
    authid = None
    if gdf.crs is not None:
        try:
            epsg = gdf.crs.to_epsg()
            authid = f"EPSG:{epsg}" if epsg else gdf.crs.to_string()
        except Exception:
            authid = None
    gtypes = set(gdf.geometry.geom_type.dropna().unique()) if len(gdf) else set()
    geom_name = (
        next(iter(sorted(gtypes)))
        if len(gtypes) == 1
        else ("Mixed" if gtypes else "Unknown")
    )
    mem = MemVector(gdf=gdf, authid=authid, geometry_type=geom_name)
    if cache_file and bbox is None and len(gdf) <= 100000:
        STORE.put_cached_file(path, mem)
    return mem


def write_vector_mem_or_disk(mem: MemVector, output: str | Path) -> dict[str, Any]:
    import pyogrio

    configure_gdal_speed_options()
    if is_mem_uri(output):
        STORE.put_mem(str(output), mem)
        return {
            "path": str(output),
            "output_path": str(output),
            "layer_type": "vector",
            "memory_layer": True,
            "feature_count": mem.feature_count,
            "fields": mem.fields,
            "geometry_type": mem.geometry_type,
            "bbox": mem.bbox,
            "crs": _crs_meta_from_gdf(mem.gdf, mem.authid),
        }

    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    STORE.invalidate_path(out_path)
    suffix = out_path.suffix.lower()
    driver = {
        ".gpkg": "GPKG",
        ".fgb": "FlatGeobuf",
        ".shp": "ESRI Shapefile",
        ".geojson": "GeoJSON",
        ".json": "GeoJSON",
    }.get(suffix)
    if driver is None:
        raise ValueError(f"Unsupported fast vector format: {suffix}")
    gdf = mem.gdf
    # GeoPackage preserves mixed single/multi geometry cleanly; FlatGeobuf wants
    # uniform or Unknown
    with GDAL_IO_LOCK:
        pyogrio.write_dataframe(gdf, str(out_path), driver=driver)
    if len(gdf) <= 100000:
        STORE.put_cached_file(out_path, mem)
    return {
        "path": str(out_path),
        "output_path": str(out_path),
        "layer_type": "vector",
        "feature_count": mem.feature_count,
        "fields": mem.fields,
        "geometry_type": mem.geometry_type,
        "bbox": mem.bbox,
        "crs": _crs_meta_from_gdf(gdf, mem.authid),
    }


def _crs_meta_from_gdf(gdf: Any, authid: str | None) -> dict[str, Any]:
    crs = getattr(gdf, "crs", None)
    if crs is None:
        return {
            "authid": authid,
            "description": authid,
            "is_geographic": None,
            "valid": False,
            "map_units": None,
        }
    is_geo = bool(crs.is_geographic)
    name = getattr(crs, "name", None)
    return {
        "authid": authid,
        "description": name or authid,
        "is_geographic": is_geo,
        "valid": True,
        "map_units": "degrees" if is_geo else "meters",
    }


def materialize_to_disk(
    uri_or_path: str | Path, workdir: Path, stem: str, *, kind: str
) -> Path:
    """Materialize a ``mem://`` dataset into *workdir* when QGIS needs a real file."""

    if not is_mem_uri(uri_or_path):
        return Path(uri_or_path)
    if kind == "raster":
        target = workdir / f"{stem}_{uuid.uuid4().hex[:8]}.tif"
        write_raster_mem_or_disk(load_mem_raster(str(uri_or_path)), target)
        return target
    target = workdir / f"{stem}_{uuid.uuid4().hex[:8]}.gpkg"
    write_vector_mem_or_disk(load_mem_vector(str(uri_or_path)), target)
    return target
