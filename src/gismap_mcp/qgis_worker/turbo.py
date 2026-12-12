"""High-speed in-memory and C-vectorized GIS execution helpers.

Design rules:
* Pure-Python module imports only: scientific/GDAL/PyQGIS dependencies are
  imported lazily inside helper functions so the server virtualenv (unit tests)
  never fails when optional native GIS wheels are absent.
* Every fast path falls back cleanly to standard PyQGIS Processing whenever
  optional engines are unavailable or an edge case requires native behavior.
* Set ``GISMAP_TURBO=0`` to disable fast paths globally (useful for strict A/B
  benchmarks and differential testing).
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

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
                gdal.SetConfigOption("GDAL_NUM_THREADS", os.environ.get("GDAL_NUM_THREADS", "4"))
                gdal.SetConfigOption(
                    "OGR_SQLITE_SYNCHRONOUS",
                    os.environ.get("OGR_SQLITE_SYNCHRONOUS", "OFF"),
                )
                gdal.SetConfigOption("OGR_SQLITE_CACHE", os.environ.get("OGR_SQLITE_CACHE", "128"))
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
        corners_x = [x0, x0 + px * width, x0 + rx * height, x0 + px * width + rx * height]
        corners_y = [y0, y0 + ry * width, y0 + py * height, y0 + ry * width + py * height]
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
        self._read_cache: dict[str, tuple[tuple[int, int], MemRaster | MemVector]] = {}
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

    def get_cached_file(self, path: Path) -> MemRaster | MemVector | None:
        try:
            st = path.stat()
        except OSError:
            return None
        sig = (st.st_mtime_ns, st.st_size)
        key = self._norm_key(path)
        with self._lock:
            entry = self._read_cache.get(key)
            if entry is not None and entry[0] == sig:
                return entry[1]
        return None

    def put_cached_file(self, path: Path, obj: MemRaster | MemVector) -> None:
        try:
            st = path.stat()
        except OSError:
            return
        sig = (st.st_mtime_ns, st.st_size)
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
            raise FileNotFoundError(f"Virtual raster not found in memory: {path_or_uri}")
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
                nodata=float(nd) if nd is not None and math.isfinite(float(nd)) else None,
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


def _crs_meta_dict(authid: str | None, wkt: str | None = None, *, is_geo: bool | None = None) -> dict[str, Any]:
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
            raise FileNotFoundError(f"Virtual vector not found in memory: {path_or_uri}")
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
    geom_name = next(iter(sorted(gtypes))) if len(gtypes) == 1 else (
        "Mixed" if gtypes else "Unknown"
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
    # GeoPackage preserves mixed single/multi geometry cleanly; FlatGeobuf wants uniform or Unknown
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
        return {"authid": authid, "description": authid, "is_geographic": None, "valid": False, "map_units": None}
    is_geo = bool(crs.is_geographic)
    name = getattr(crs, "name", None)
    return {
        "authid": authid,
        "description": name or authid,
        "is_geographic": is_geo,
        "valid": True,
        "map_units": "degrees" if is_geo else "meters",
    }


def materialize_to_disk(uri_or_path: str | Path, workdir: Path, stem: str, *, kind: str) -> Path:
    """Materialize a ``mem://`` dataset into *workdir* when QGIS needs a real file."""

    if not is_mem_uri(uri_or_path):
        return Path(uri_or_path)
    if kind == "raster":
        target = workdir / f"{stem}_{uuid.uuid4().hex[:8]}.tif"
        write_raster_mem_or_disk(load_mem_raster(uri_or_uri_str(uri_or_path)), target)
        return target
    target = workdir / f"{stem}_{uuid.uuid4().hex[:8]}.gpkg"
    write_vector_mem_or_disk(load_mem_vector(uri_or_uri_str(uri_or_path)), target)
    return target


def uri_or_uri_str(val: str | Path) -> str:
    return str(val)


# ---------------------------------------------------------------------------
# Safe AST raster expression compiler -> vectorized NumPy
# ---------------------------------------------------------------------------


_SAFE_CALLS = {
    "ln": "log",
    "log": "log",
    "log10": "log10",
    "log2": "log2",
    "exp": "exp",
    "sqrt": "sqrt",
    "abs": "abs",
    "sin": "sin",
    "cos": "cos",
    "tan": "tan",
    "asin": "arcsin",
    "acos": "arccos",
    "atan": "arctan",
    "floor": "floor",
    "ceil": "ceil",
    "round": "round",
    "min": "minimum",
    "max": "maximum",
    "minimum": "minimum",
    "maximum": "maximum",
    "where": "where",
    "if": "where",
}


def preprocess_qgis_raster_expr(
    expression: str, aliases: Sequence[str]
) -> tuple[str, dict[str, tuple[str, int]]]:
    """Translate QGIS rastercalc syntax into a safe Python expression for AST parsing."""

    text = str(expression).strip()
    token_map: dict[str, tuple[str, int]] = {}
    rev_map: dict[tuple[str, int], str] = {}

    def _placeholder(alias: str, band: int) -> str:
        key = (alias, band)
        if key not in rev_map:
            ident = f"__rband_{len(rev_map)}__"
            rev_map[key] = ident
            token_map[ident] = key
        return rev_map[key]

    # Replace quoted "alias@1" and unquoted alias@1 tokens longest-first
    sorted_aliases = sorted({str(a) for a in aliases if a}, key=len, reverse=True)
    for alias in sorted_aliases:
        escaped = re.escape(alias)
        pattern = re.compile(rf'"{escaped}@(\d+)"|(?<![\w@]){escaped}@(\d+)')

        def _sub(match: re.Match[str], _alias: str = alias) -> str:
            band = int(match.group(1) or match.group(2))
            return _placeholder(_alias, band)

        text = pattern.sub(_sub, text)

    # Reject any remaining unmapped @ references
    if "@" in text:
        raise ValueError(f"Unmapped layer reference in expression: {text}")

    # Rewrite operators cleanly
    text = text.replace("<>", "!=")
    text = text.replace("^", "**")
    # Standalone '=' -> '==' (preserve <=, >=, !=, ==)
    text = re.sub(r"(?<![<>!=])=(?!=)", "==", text)
    # Logical keywords (case-insensitive word boundaries)
    text = re.sub(r"\bAND\b", " and ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bOR\b", " or ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bNOT\b", " not ", text, flags=re.IGNORECASE)
    return text, token_map


def evaluate_raster_ast(
    expression: str,
    env_arrays: Mapping[str, Any],
    aliases: Sequence[str],
    *,
    token_map: dict[str, tuple[str, int]] | None = None,
    preprocessed: str | None = None,
) -> Any:
    """Safely evaluate a QGIS rastercalc expression over NumPy arrays."""

    import numpy as np

    if preprocessed is None or token_map is None:
        preprocessed, token_map = preprocess_qgis_raster_expr(expression, aliases)

    tree = ast.parse(preprocessed, mode="eval")
    resolved_vars = {}
    for ident, (alias, band) in token_map.items():
        if band != 1:
            raise ValueError("Fast AST raster evaluator currently supports band 1 only")
        resolved_vars[ident] = env_arrays[alias]

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return float(node.value) if not isinstance(node.value, bool) else bool(node.value)
            raise ValueError(f"Unsupported constant: {node.value!r}")
        if isinstance(node, ast.Name):
            if node.id in resolved_vars:
                return resolved_vars[node.id]
            lower = node.id.lower()
            if lower == "pi":
                return math.pi
            if lower == "e":
                return math.e
            raise ValueError(f"Unknown variable: {node.id}")
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return operand
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.Not):
                return np.logical_not(operand)
            raise ValueError(f"Unsupported unary op: {type(node.op).__name__}")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                with np.errstate(divide="ignore", invalid="ignore"):
                    return left / right
            if isinstance(node.op, ast.Pow):
                with np.errstate(over="ignore", invalid="ignore"):
                    return np.power(left, right)
            if isinstance(node.op, ast.Mod):
                return np.mod(left, right)
            raise ValueError(f"Unsupported binary op: {type(node.op).__name__}")
        if isinstance(node, ast.BoolOp):
            vals = [_eval(v) for v in node.values]
            acc = vals[0]
            if isinstance(node.op, ast.And):
                for nxt in vals[1:]:
                    acc = np.logical_and(acc, nxt)
                return acc
            if isinstance(node.op, ast.Or):
                for nxt in vals[1:]:
                    acc = np.logical_or(acc, nxt)
                return acc
            raise ValueError(f"Unsupported bool op: {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            acc = None
            cur_left = left
            for op, comp in zip(node.ops, node.comparators):
                right = _eval(comp)
                if isinstance(op, ast.Eq):
                    cond = cur_left == right
                elif isinstance(op, ast.NotEq):
                    cond = cur_left != right
                elif isinstance(op, ast.Lt):
                    cond = cur_left < right
                elif isinstance(op, ast.LtE):
                    cond = cur_left <= right
                elif isinstance(op, ast.Gt):
                    cond = cur_left > right
                elif isinstance(op, ast.GtE):
                    cond = cur_left >= right
                else:
                    raise ValueError(f"Unsupported comparison: {type(op).__name__}")
                acc = cond if acc is None else np.logical_and(acc, cond)
                cur_left = right
            return acc
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ValueError("Unsupported function call syntax")
            fname = node.func.id.lower()
            np_attr = _SAFE_CALLS.get(fname)
            if np_attr is None:
                raise ValueError(f"Unsupported function: {fname}")
            args = [_eval(arg) for arg in node.args]
            fn = getattr(np, np_attr)
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                return fn(*args)
        raise ValueError(f"Unsupported AST syntax: {type(node).__name__}")

    result = _eval(tree)
    return np.asarray(result, dtype=np.float32)


def _grids_match(
    base: MemRaster,
    other: MemRaster,
    *,
    extent: Sequence[float] | None,
    cell_size: float | None,
    crs_authid: str | None,
) -> bool:
    if crs_authid and other.authid and crs_authid.upper() != other.authid.upper():
        return False
    if crs_authid and not other.authid:
        return False
    if cell_size is not None:
        if abs(abs(other.geotransform[1]) - cell_size) > 1e-6 or abs(abs(other.geotransform[5]) - cell_size) > 1e-6:
            return False
    if extent is not None:
        obb = other.bbox
        if any(abs(float(obb[i]) - float(extent[i])) > 1e-4 for i in range(4)):
            return False
    return (
        base.shape == other.shape
        and all(abs(base.geotransform[i] - other.geotransform[i]) <= 1e-6 for i in range(6))
    )


def _warp_mem_raster_to_target(
    src: MemRaster,
    width: int,
    height: int,
    geotransform: tuple[float, float, float, float, float, float],
    dst_wkt: str,
) -> MemRaster:
    import numpy as np
    from osgeo import gdal

    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        drv = gdal.GetDriverByName("GTiff")
        s_ds = drv.Create(src_vsi, src.shape[1], src.shape[0], 1, gtype)
        try:
            s_ds.SetGeoTransform(src.geotransform)
            if src.wkt:
                s_ds.SetProjection(src.wkt)
            b = s_ds.GetRasterBand(1)
            if nd is not None:
                b.SetNoDataValue(float(nd))
            b.WriteArray(src.array)
            s_ds.FlushCache()
            xmin = geotransform[0]
            ymax = geotransform[3]
            xmax = xmin + geotransform[1] * width
            ymin = ymax + geotransform[5] * height
            d_ds = gdal.Warp(
                dst_vsi,
                s_ds,
                options=gdal.WarpOptions(
                    format="GTiff",
                    dstSRS=dst_wkt or None,
                    outputBounds=[xmin, ymin, xmax, ymax],
                    width=width,
                    height=height,
                    resampleAlg=gdal.GRA_NearestNeighbour,
                    multithread=True,
                ),
            )
            if d_ds is None:
                raise RuntimeError("GDAL memory warp failed")
            try:
                arr = d_ds.GetRasterBand(1).ReadAsArray()
                return MemRaster(
                    array=np.ascontiguousarray(arr),
                    geotransform=geotransform,
                    wkt=dst_wkt or src.wkt,
                    authid=_crs_authid_from_wkt(dst_wkt) or src.authid,
                    nodata=nd,
                    dtype_name=src.dtype_name,
                )
            finally:
                d_ds = None
        finally:
            s_ds = None
            for p in (src_vsi, dst_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass


def fast_raster_calculator(
    ordered: list[tuple[str, str | Path]],
    expression: str,
    output_path: str | Path,
    *,
    extent: Sequence[float] | None = None,
    cell_size: float | None = None,
    crs_authid: str | None = None,
) -> dict[str, Any] | None:
    """Attempt vectorized NumPy raster calculation; return ``None`` if fallback is needed."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        loaded: list[tuple[str, MemRaster]] = [
            (alias, load_mem_raster(path)) for alias, path in ordered
        ]
        ref = loaded[0][1]
        if extent is not None or cell_size is not None or crs_authid is not None:
            cs = float(cell_size or abs(ref.geotransform[1]))
            ext = list(extent) if extent is not None else ref.bbox
            width = max(1, int(round((ext[2] - ext[0]) / cs)))
            height = max(1, int(round((ext[3] - ext[1]) / cs)))
            target_gt = (float(ext[0]), cs, 0.0, float(ext[3]), 0.0, -cs)
            if crs_authid:
                target_wkt, target_auth = _wkt_from_crs(crs_authid)
            else:
                target_wkt, target_auth = ref.wkt, ref.authid
        else:
            height, width = ref.shape
            target_gt = ref.geotransform
            target_wkt = ref.wkt
            target_auth = ref.authid
            cs = abs(float(target_gt[1]))
            ext = ref.bbox

        aligned: dict[str, Any] = {}
        invalid_mask = np.zeros((height, width), dtype=bool)
        for alias, mr in loaded:
            if not (
                mr.shape == (height, width)
                and all(abs(mr.geotransform[i] - target_gt[i]) <= 1e-6 for i in range(6))
                and (not target_auth or not mr.authid or target_auth.upper() == mr.authid.upper())
            ):
                mr = _warp_mem_raster_to_target(mr, width, height, target_gt, target_wkt)
            arr_f = mr.array.astype(np.float32, copy=False)
            invalid_mask |= ~np.isfinite(arr_f)
            if mr.nodata is not None:
                invalid_mask |= (arr_f == np.float32(mr.nodata))
            aligned[alias] = arr_f

        out_arr = evaluate_raster_ast(
            expression,
            aligned,
            [alias for alias, _ in ordered],
        )
        out_arr = np.where(invalid_mask | ~np.isfinite(out_arr), np.float32(DEFAULT_RASTER_NODATA), out_arr).astype(np.float32, copy=False)
        out_mem = MemRaster(
            array=out_arr,
            geotransform=target_gt,
            wkt=target_wkt,
            authid=target_auth,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None

    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "expression": expression,
        "input_layers": [{"name": alias, "path": str(path)} for alias, path in ordered],
        "cell_size": cell_size,
        "extent": list(extent) if extent is not None else None,
        "algorithm": {
            "id": "gismap:numpy_rastercalc",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
        "algorithm_used": "gismap:numpy_rastercalc",
    }


# ---------------------------------------------------------------------------
# Fast vector operations (C pyogrio + pyproj + shapely 2.x GEOS)
# ---------------------------------------------------------------------------


def fast_invalid_geometry_count(path: str | os.PathLike[str]) -> int | None:
    """Count invalid or null geometries in C using Shapely/Pyogrio (~15-25x faster)."""

    if not turbo_enabled() or not has_vector_turbo():
        return None
    try:
        import pyogrio
        import shapely

        if is_mem_uri(path):
            gdf = load_mem_vector(str(path)).gdf
        else:
            # Read only geometry column (zero attribute decoding)
            with GDAL_IO_LOCK:
                gdf = pyogrio.read_dataframe(str(path), columns=[])
        if len(gdf) == 0:
            return 0
        geoms = gdf.geometry.values
        is_null = shapely.is_missing(geoms) | shapely.is_empty(geoms)
        valid = shapely.is_valid(geoms)
        return int((is_null | (~valid)).sum())
    except Exception:
        return None


def _clip_gdf_with_mask(gdf: Any, mask_gdf: Any) -> Any:
    import geopandas as gpd
    import shapely

    if len(gdf) == 0 or len(mask_gdf) == 0:
        return gdf.iloc[0:0].copy()

    mask_geoms = mask_gdf.geometry.values
    mask_geom = shapely.union_all(mask_geoms) if len(mask_geoms) > 1 else shapely.from_wkb(shapely.to_wkb(mask_geoms[0]))
    if not shapely.is_valid(mask_geom):
        mask_geom = shapely.make_valid(mask_geom)
    shapely.prepare(mask_geom)

    geoms = gdf.geometry.values
    # Spatial bbox/intersects reject completely disjoint features quickly,
    # contains_properly fast-accepts interior features without vertex clipping.
    intersects = shapely.intersects(mask_geom, geoms)
    if not intersects.any():
        return gdf.iloc[0:0].copy()

    sub = gdf.loc[intersects].copy()
    sub_geoms = sub.geometry.values
    inside = shapely.contains_properly(mask_geom, sub_geoms)
    need_clip = ~inside
    if need_clip.any():
        clipped = sub_geoms.copy()
        clipped[need_clip] = shapely.intersection(sub_geoms[need_clip], mask_geom)
        sub["geometry"] = gpd.GeoSeries(clipped, index=sub.index, crs=gdf.crs)
        sub = sub[~sub.geometry.is_empty & ~sub.geometry.isna()]
    return sub


def fast_reproject_vector(
    input_path: str | Path,
    target_crs_spec: str,
    output_path: str | Path,
    *,
    auto_selected: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None:
            return None
        source_crs = _crs_meta_from_gdf(gdf, mem.authid)
        if str(target_crs_spec).upper() == (mem.authid or "").upper():
            out_gdf = gdf.copy()
        else:
            out_gdf = gdf.to_crs(target_crs_spec)
        out_authid = target_crs_spec
        try:
            epsg = out_gdf.crs.to_epsg()
            if epsg:
                out_authid = f"EPSG:{epsg}"
        except Exception:
            pass
        out_mem = MemVector(gdf=out_gdf, authid=out_authid, geometry_type=mem.geometry_type)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "source_crs": source_crs,
        "target_crs": out_authid,
        "auto_selected": auto_selected,
        "algorithm": {
            "id": "gismap:pyogrio_reproject",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_clip_vector(
    input_path: str | Path,
    mask_path: str | Path,
    output_path: str | Path,
    *,
    auto_fix: bool = True,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    import shapely

    started = time.perf_counter()
    try:
        src_mem = load_mem_vector(input_path)
        mask_mem = load_mem_vector(mask_path)
        if src_mem.gdf.crs is None or mask_mem.gdf.crs is None:
            return None

        alignment_changed = False
        mask_gdf = mask_mem.gdf
        if mask_gdf.crs != src_mem.gdf.crs:
            mask_gdf = mask_gdf.to_crs(src_mem.gdf.crs)
            alignment_changed = True
        alignment = {
            "changed": alignment_changed,
            "crs": _crs_meta_from_gdf(src_mem.gdf, src_mem.authid),
        }

        # Validate mask and input geometries in C
        def _validate_and_fix(gdf_in: Any, label: str) -> tuple[Any, dict[str, Any]]:
            geoms = gdf_in.geometry.values
            inv = int((shapely.is_missing(geoms) | (~shapely.is_valid(geoms))).sum()) if len(geoms) else 0
            rep = {
                "label": label,
                "checked": True,
                "invalid_before": inv,
                "invalid_after": inv,
                "repaired": False,
            }
            if inv == 0:
                return gdf_in, rep
            if not auto_fix:
                from gismap_mcp.qgis_worker.processing import ProcessingError

                raise ProcessingError(
                    f"{label} contains {inv} invalid geometries; "
                    "re-run with auto_fix_geometries=True to repair them",
                    code="INVALID_GEOMETRY",
                    details=rep,
                )
            fixed_gdf = gdf_in.copy()
            valid_mask = ~shapely.is_missing(geoms)
            new_geoms = geoms.copy()
            if valid_mask.any():
                new_geoms[valid_mask] = shapely.make_valid(geoms[valid_mask])
            fixed_gdf["geometry"] = new_geoms
            fixed_gdf = fixed_gdf[~fixed_gdf.geometry.is_empty & ~fixed_gdf.geometry.isna()]
            after_geoms = fixed_gdf.geometry.values
            inv_after = int((shapely.is_missing(after_geoms) | (~shapely.is_valid(after_geoms))).sum()) if len(after_geoms) else 0
            rep.update({"invalid_after": inv_after, "repaired": True, "fix_algorithm": "shapely:make_valid"})
            return fixed_gdf, rep

        mask_gdf, mask_report = _validate_and_fix(mask_gdf, "clip_mask")
        src_gdf, input_report = _validate_and_fix(src_mem.gdf, "clip_input")
        clipped = _clip_gdf_with_mask(src_gdf, mask_gdf)
        gtypes = set(clipped.geometry.geom_type.dropna().unique()) if len(clipped) else set()
        gtype = next(iter(sorted(gtypes))) if len(gtypes) == 1 else (src_mem.geometry_type or "Unknown")
        out_mem = MemVector(gdf=clipped, authid=src_mem.authid, geometry_type=gtype)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception as exc:
        if getattr(exc, "code", None) == "INVALID_GEOMETRY":
            raise
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "mask_path": str(mask_path),
        "input_type": "vector",
        "mask_alignment": alignment,
        "mask_geometry_report": mask_report,
        "input_geometry_report": input_report,
        "geometries_repaired": bool(mask_report.get("repaired") or input_report.get("repaired")),
        "algorithm": {
            "id": "gismap:shapely_clip",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_buffer_vector(
    input_path: str | Path,
    distance_m: float,
    output_path: str | Path,
    *,
    segments: int = 5,
    dissolve: bool = False,
    auto_reproject: bool = True,
    zone_width: int = 3,
    easting_convention: str = "zone",
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    from gismap_mcp.qgis_worker.processing import ProcessingError, geographic_guard_plan
    import shapely

    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None:
            return None
        is_geo = bool(gdf.crs.is_geographic)
        bbox_ll = mem.bbox
        if is_geo and bbox_ll is None:
            return None
        if not is_geo and mem.bbox is not None:
            bbox_ll = None
        orig_crs = _crs_meta_from_gdf(gdf, mem.authid)
        plan = geographic_guard_plan(
            is_geo,
            bbox_ll,
            auto_reproject=auto_reproject,
            zone_width=zone_width,
            easting_convention=easting_convention,
        )
        guard = {
            "action": "buffer",
            "was_geographic": plan.get("was_geographic"),
            "auto_reprojected": False,
            "original_crs": orig_crs,
            "recommendation": plan.get("recommended"),
        }
        if plan["action"] == "error":
            raise ProcessingError(
                plan["message"],
                code=plan.get("code", "GEOGRAPHIC_CRS_REQUIRES_PROJECTION"),
                details={
                    **guard,
                    "recommended_authid": (plan.get("recommended") or {}).get("authid"),
                    "suggestion": "Use reproject_layer with target_crs='auto_cgcs2000' or set auto_reproject=True.",
                },
            )
        work_gdf = gdf
        work_auth = mem.authid
        if plan["action"] == "reproject":
            target_auth = plan["recommended"]["authid"]
            work_gdf = gdf.to_crs(target_auth)
            work_auth = target_auth
            guard["auto_reprojected"] = True
            guard["applied_crs"] = _crs_meta_from_gdf(work_gdf, work_auth)
        else:
            guard["applied_crs"] = orig_crs

        buf_geoms = shapely.buffer(work_gdf.geometry.values, float(distance_m), quad_segs=int(segments))
        if dissolve:
            import geopandas as gpd

            unioned = shapely.union_all(buf_geoms)
            out_gdf = gpd.GeoDataFrame(geometry=[unioned], crs=work_gdf.crs)
            gtype = str(unioned.geom_type) if unioned is not None else "Polygon"
        else:
            out_gdf = work_gdf.copy()
            out_gdf["geometry"] = buf_geoms
            gtype = "MultiPolygon" if out_gdf.geometry.geom_type.nunique() > 1 else "Polygon"
        total_area = float(out_gdf.geometry.area.sum()) if len(out_gdf) else 0.0
        out_mem = MemVector(gdf=out_gdf, authid=work_auth, geometry_type=gtype)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception as exc:
        if isinstance(exc, ProcessingError):
            raise
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "distance_m": float(distance_m),
        "segments": int(segments),
        "dissolve": bool(dissolve),
        "distance_unit": (info.get("crs") or {}).get("map_units"),
        "total_area": total_area,
        "crs_guard": guard,
        "algorithm": {
            "id": "gismap:shapely_buffer",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_count_points_in_polygon(
    polygons_path: str | Path,
    points_path: str | Path,
    output_path: str | Path,
    *,
    field_name: str = "NUMPOINTS",
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo():
        return None
    import numpy as np
    import shapely

    started = time.perf_counter()
    try:
        poly_mem = load_mem_vector(polygons_path)
        pt_mem = load_mem_vector(points_path)
        polys = poly_mem.gdf.copy()
        pts = pt_mem.gdf
        if polys.crs is None or pts.crs is None:
            return None
        if pts.crs != polys.crs:
            pts = pts.to_crs(polys.crs)
        counts = np.zeros(len(polys), dtype=np.int64)
        if len(polys) and len(pts):
            tree = shapely.STRtree(pts.geometry.values)
            idx_poly, _idx_pt = tree.query(polys.geometry.values, predicate="intersects")
            if len(idx_poly):
                counts = np.bincount(idx_poly, minlength=len(polys))
        polys[field_name] = counts.astype(float)
        out_mem = MemVector(gdf=polys, authid=poly_mem.authid, geometry_type=poly_mem.geometry_type)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:strtree_countpoints",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:strtree_countpoints",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


# ---------------------------------------------------------------------------
# Fast raster analytics (proximity EDT, FFT KDE, rasterize+bincount zonal)
# ---------------------------------------------------------------------------


def fast_proximity(
    input_path: str | Path,
    output_path: str | Path,
    *,
    values: str = "1",
    units: int = 0,
    max_distance: float = 0.0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not (has_numpy_gdal() and has_scipy()):
        return None
    import numpy as np
    from scipy.ndimage import distance_transform_edt

    started = time.perf_counter()
    try:
        src = load_mem_raster(input_path)
        targets = [float(v.strip()) for v in str(values).split(",") if v.strip()]
        if not targets:
            targets = [1.0]
        is_target = np.zeros(src.shape, dtype=bool)
        for t in targets:
            is_target |= (src.array == t)
        if not is_target.any():
            return None
        sampling = (abs(float(src.geotransform[5])), abs(float(src.geotransform[1]))) if int(units) == 0 else (1.0, 1.0)
        dist = distance_transform_edt(~is_target, sampling=sampling).astype(np.float32)
        if max_distance and float(max_distance) > 0:
            dist = np.where(dist <= float(max_distance), dist, np.float32(DEFAULT_RASTER_NODATA))
        out_mem = MemRaster(
            array=dist,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:scipy_edt",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:scipy_edt",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_fillnodata(
    input_path: str | Path,
    output_path: str | Path,
    *,
    fill_value: float = 0.0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        src = load_mem_raster(input_path)
        arr = src.array.astype(np.float32, copy=True)
        mask = ~np.isfinite(arr)
        if src.nodata is not None:
            mask |= (arr == np.float32(src.nodata))
        arr[mask] = np.float32(fill_value)
        out_mem = MemRaster(
            array=arr,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:numpy_fillnodata",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:numpy_fillnodata",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_rasterize_vector(
    input_path: str | Path,
    output_path: str | Path,
    *,
    extent: Sequence[float],
    pixel_size: float,
    burn: float = 1.0,
    init: float = 0.0,
    nodata: float = 255.0,
    data_type: int = 0,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    tmp_vsi = f"/vsimem/turbo_rz_{uuid.uuid4().hex}.fgb"
    try:
        vec = load_mem_vector(input_path)
        gdf = vec.gdf
        xmin, ymin, xmax, ymax = (float(v) for v in extent)
        width = max(1, int(round((xmax - xmin) / pixel_size)))
        height = max(1, int(round((ymax - ymin) / pixel_size)))
        gt = (xmin, float(pixel_size), 0.0, ymax, 0.0, -float(pixel_size))
        wkt = gdf.crs.to_wkt() if gdf.crs is not None else ""

        np_dtype = np.uint8 if int(data_type) == 0 else np.float32
        gdal_dtype = gdal.GDT_Byte if int(data_type) == 0 else gdal.GDT_Float32
        dname = "Byte" if int(data_type) == 0 else "Float32"

        if len(gdf) == 0:
            arr = np.full((height, width), init, dtype=np_dtype)
        elif (gdf.geometry.geom_type == "Point").all():
            # Pure-NumPy point rasterization: zero GDAL/FlatGeobuf overhead & zero lock
            arr = np.full((height, width), init, dtype=np_dtype)
            xs = gdf.geometry.x.to_numpy(dtype=np.float64)
            ys = gdf.geometry.y.to_numpy(dtype=np.float64)
            cols = np.floor((xs - xmin) / float(pixel_size)).astype(np.int64)
            rows = np.floor((ymax - ys) / float(pixel_size)).astype(np.int64)
            valid = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
            if valid.any():
                arr[rows[valid], cols[valid]] = np_dtype(burn)
        else:
            import pyogrio

            out_vsi = f"/vsimem/turbo_rzo_{uuid.uuid4().hex}.tif"
            with GDAL_IO_LOCK:
                pyogrio.write_dataframe(gdf[["geometry"]], tmp_vsi, driver="FlatGeobuf")
                ds = gdal.GetDriverByName("GTiff").Create(out_vsi, width, height, 1, gdal_dtype)
                try:
                    ds.SetGeoTransform(gt)
                    if wkt:
                        ds.SetProjection(wkt)
                    b = ds.GetRasterBand(1)
                    b.Fill(float(init))
                    gdal.Rasterize(ds, tmp_vsi, burnValues=[float(burn)])
                    arr = np.ascontiguousarray(b.ReadAsArray(), dtype=np_dtype)
                finally:
                    ds = None
                    try:
                        gdal.Unlink(out_vsi)
                    except Exception:
                        pass
        out_mem = MemRaster(
            array=arr,
            geotransform=gt,
            wkt=wkt,
            authid=vec.authid,
            nodata=float(nodata),
            dtype_name=dname,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            try:
                gdal.Unlink(tmp_vsi)
            except Exception:
                pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:vsimem_rasterize",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:vsimem_rasterize",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_clip_raster(
    input_path: str | Path,
    mask_path: str | Path,
    output_path: str | Path,
    *,
    nodata: float = DEFAULT_RASTER_NODATA,
    crop_to_cutline: bool = False,
) -> dict[str, Any] | None:
    if not turbo_enabled() or not has_vector_turbo() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    if crop_to_cutline:
        # Defer cropped cutline clipping to gdal:cliprasterbymasklayer
        return None
    tmp_vsi = f"/vsimem/turbo_cmask_{uuid.uuid4().hex}.fgb"
    out_vsi = f"/vsimem/turbo_cmask_{uuid.uuid4().hex}.tif"
    try:
        ras = load_mem_raster(input_path)
        vec = load_mem_vector(mask_path)
        gdf = vec.gdf
        if gdf.crs is not None and ras.authid and vec.authid and gdf.crs.to_string() != ras.authid:
            gdf = gdf.to_crs(ras.wkt or ras.authid)
        import pyogrio

        height, width = ras.shape
        with GDAL_IO_LOCK:
            pyogrio.write_dataframe(gdf[["geometry"]], tmp_vsi, driver="FlatGeobuf")
            ds = gdal.GetDriverByName("GTiff").Create(out_vsi, width, height, 1, gdal.GDT_Byte)
            try:
                ds.SetGeoTransform(ras.geotransform)
                if ras.wkt:
                    ds.SetProjection(ras.wkt)
                ds.GetRasterBand(1).Fill(0)
                gdal.Rasterize(ds, tmp_vsi, burnValues=[1])
                inside = ds.GetRasterBand(1).ReadAsArray() > 0
            finally:
                ds = None
        arr = ras.array.copy()
        arr[~inside] = np.asarray(nodata, dtype=arr.dtype)
        out_mem = MemRaster(
            array=arr,
            geotransform=ras.geotransform,
            wkt=ras.wkt,
            authid=ras.authid,
            nodata=float(nodata),
            dtype_name=ras.dtype_name,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (tmp_vsi, out_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:fast_clipraster",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:fast_clipraster",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_kernel_density(
    input_path: str | Path,
    output_path: str | Path,
    *,
    radius: float,
    pixel_size: float,
    kernel_index: int = 0,
    output_value_index: int = 0,
    weight_field: str | None = None,
    extent: Sequence[float] | None = None,
    fill_nodata: bool = False,
) -> dict[str, Any] | None:
    """Fast FFT kernel density (supports optional aligned *extent* & *fill_nodata*)."""

    if not turbo_enabled() or not (has_vector_turbo() and has_scipy()):
        return None
    if int(output_value_index) != 0:
        return None
    import numpy as np
    from scipy.fft import irfft2, next_fast_len, rfft2

    started = time.perf_counter()
    try:
        mem = load_mem_vector(input_path)
        gdf = mem.gdf
        if gdf.crs is None or gdf.crs.is_geographic or len(gdf) == 0:
            return None
        if weight_field and weight_field not in gdf.columns:
            return None
        # Point coordinates only
        pts = gdf.geometry
        if not (pts.geom_type == "Point").all():
            return None

        if extent is not None:
            xmin, ymin, xmax, ymax = (float(v) for v in extent)
        else:
            b = mem.bbox
            if b is None:
                return None
            xmin = b[0] - radius
            ymin = b[1] - radius
            xmax = b[2] + radius
            ymax = b[3] + radius

        cs = float(pixel_size)
        width = max(1, int(math.ceil((xmax - xmin) / cs)))
        height = max(1, int(math.ceil((ymax - ymin) / cs)))
        if width * height > 25_000_000:
            return None

        xs = pts.x.to_numpy(dtype=np.float64)
        ys = pts.y.to_numpy(dtype=np.float64)
        cols = np.floor((xs - xmin) / cs).astype(np.int64)
        rows = np.floor((ymax - ys) / cs).astype(np.int64)
        valid = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)

        weights = np.ones(len(xs), dtype=np.float32)
        if weight_field:
            weights = np.nan_to_num(gdf[weight_field].to_numpy(dtype=np.float32), nan=0.0)

        grid = np.zeros((height, width), dtype=np.float32)
        if valid.any():
            np.add.at(grid, (rows[valid], cols[valid]), weights[valid])

        rad_px = max(1, int(math.ceil(radius / cs)))
        ky, kx = np.mgrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
        u = np.hypot(kx * cs, ky * cs) / float(radius)
        inside = u < 1.0
        if kernel_index == 0:  # quartic
            stamp = np.where(inside, (1.0 - u * u) ** 2, 0.0)
        elif kernel_index == 1:  # triangular
            stamp = np.where(inside, 1.0 - u, 0.0)
        elif kernel_index == 2:  # uniform
            stamp = np.where(inside, 1.0, 0.0)
        elif kernel_index == 3:  # triweight
            stamp = np.where(inside, (1.0 - u * u) ** 3, 0.0)
        else:  # epanechnikov (4)
            stamp = np.where(inside, 1.0 - u * u, 0.0)
        stamp_f32 = stamp.astype(np.float32, copy=False)

        fh = next_fast_len(height + stamp_f32.shape[0] - 1)
        fw = next_fast_len(width + stamp_f32.shape[1] - 1)
        conv = irfft2(
            rfft2(grid, s=(fh, fw)) * rfft2(stamp_f32, s=(fh, fw)),
            s=(fh, fw),
        )
        density = conv[rad_px : rad_px + height, rad_px : rad_px + width].astype(np.float32, copy=False)
        density[density < 1e-6] = 0.0
        if not fill_nodata:
            density = np.where(density > 0.0, density, np.float32(0.0))

        gt = (xmin, cs, 0.0, ymax, 0.0, -cs)
        wkt = gdf.crs.to_wkt()
        out_mem = MemRaster(
            array=density,
            geotransform=gt,
            wkt=wkt,
            authid=mem.authid,
            nodata=DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "source_path": str(input_path),
        "radius": float(radius),
        "pixel_size": float(pixel_size),
        "algorithm": {
            "id": "gismap:fft_kde",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_zonal_statistics(
    polygon_path: str | Path,
    raster_path: str | Path,
    output_path: str | Path,
    *,
    statistics: Sequence[str],
    prefix: str = "z_",
) -> dict[str, Any] | None:
    """Fast vectorized zonal stats via /vsimem/ GDAL rasterize + NumPy aggregation."""

    if not turbo_enabled() or not (has_vector_turbo() and has_numpy_gdal()):
        return None
    import numpy as np
    import pyogrio
    from osgeo import gdal

    supported = {"count", "sum", "mean", "median", "stdev", "min", "max"}
    if not set(statistics).issubset(supported):
        return None

    started = time.perf_counter()
    mem_vec_vsi = f"/vsimem/turbo_zvec_{uuid.uuid4().hex}.fgb"
    mem_ras_vsi = f"/vsimem/turbo_zras_{uuid.uuid4().hex}.tif"
    try:
        poly_mem = load_mem_vector(polygon_path)
        ras_mem = load_mem_raster(raster_path)
        polys = poly_mem.gdf.copy()
        if polys.crs is None:
            return None
        alignment_changed = False
        work_ras = ras_mem
        if ras_mem.authid and poly_mem.authid and ras_mem.authid.upper() != poly_mem.authid.upper():
            # Align raster to polygon CRS if mismatched -> keep standard fallback or warp
            return None

        work_polys = polys.copy()
        work_polys["_gismap_zid"] = np.arange(1, len(work_polys) + 1, dtype=np.int32)
        height, width = work_ras.shape
        with GDAL_IO_LOCK:
            pyogrio.write_dataframe(work_polys[["_gismap_zid", "geometry"]], mem_vec_vsi, driver="FlatGeobuf")
            ds = gdal.GetDriverByName("GTiff").Create(mem_ras_vsi, width, height, 1, gdal.GDT_Int32)
            try:
                ds.SetGeoTransform(work_ras.geotransform)
                if work_ras.wkt:
                    ds.SetProjection(work_ras.wkt)
                ds.GetRasterBand(1).Fill(0)
                gdal.Rasterize(ds, mem_vec_vsi, attribute="_gismap_zid", allTouched=False)
                zones = ds.GetRasterBand(1).ReadAsArray()
            finally:
                ds = None

        arr = work_ras.array.astype(np.float64, copy=False)
        valid = (zones > 0) & np.isfinite(arr)
        if work_ras.nodata is not None:
            valid &= (arr != float(work_ras.nodata))

        z_ids = zones[valid]
        vals = arr[valid]
        n_polys = len(polys)
        # If any polygon captured zero pixels (tiny sliver), fall back to native:zonalstatisticsfb
        counts = np.bincount(z_ids, minlength=n_polys + 1)[1:]
        if (counts == 0).any():
            return None

        order = np.argsort(z_ids, kind="mergesort")
        sorted_ids = z_ids[order]
        sorted_vals = vals[order]
        splits = np.searchsorted(sorted_ids, np.arange(1, n_polys + 2))

        stat_cols: dict[str, list[float]] = {s: [] for s in statistics}
        for i in range(n_polys):
            slice_vals = sorted_vals[splits[i] : splits[i + 1]]
            if "count" in stat_cols:
                stat_cols["count"].append(float(len(slice_vals)))
            if "sum" in stat_cols:
                stat_cols["sum"].append(float(slice_vals.sum()))
            if "mean" in stat_cols:
                stat_cols["mean"].append(float(slice_vals.mean()))
            if "median" in stat_cols:
                stat_cols["median"].append(float(np.median(slice_vals)))
            if "stdev" in stat_cols:
                stat_cols["stdev"].append(float(slice_vals.std(ddof=0)))
            if "min" in stat_cols:
                stat_cols["min"].append(float(slice_vals.min()))
            if "max" in stat_cols:
                stat_cols["max"].append(float(slice_vals.max()))

        for s in statistics:
            polys[f"{prefix}{s}"] = stat_cols[s]

        out_mem = MemVector(gdf=polys, authid=poly_mem.authid, geometry_type=poly_mem.geometry_type)
        info = write_vector_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (mem_vec_vsi, mem_ras_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass

    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "polygon_path": str(polygon_path),
        "raster_path": str(raster_path),
        "band": 1,
        "statistics": list(statistics),
        "column_prefix": prefix,
        "statistics_columns": [f"{prefix}{s}" for s in statistics],
        "raster_alignment": {
            "changed": alignment_changed,
            "crs": _crs_meta_from_gdf(polys, poly_mem.authid),
        },
        "algorithm": {
            "id": "gismap:numpy_zonal",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_warp_raster(
    input_path: str | Path,
    output_path: str | Path,
    *,
    source_crs: str | None = None,
    target_crs: str | None = None,
    resampling: int = 0,
    nodata: float | None = None,
    target_resolution: float | None = None,
    target_extent: Sequence[float] | None = None,
    data_type: int = 0,
) -> dict[str, Any] | None:
    """In-process GDAL C++ Warp without spawning external ``gdalwarp`` subprocess."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    resamp_map = {
        0: gdal.GRA_NearestNeighbour,
        1: gdal.GRA_Bilinear,
        2: gdal.GRA_Cubic,
        3: gdal.GRA_CubicSpline,
        4: gdal.GRA_Lanczos,
        5: gdal.GRA_Average,
        6: gdal.GRA_Mode,
    }
    dtype_map = {
        0: (None, None),
        1: (gdal.GDT_Byte, "Byte"),
        2: (gdal.GDT_Int16, "Int16"),
        3: (gdal.GDT_UInt16, "UInt16"),
        4: (gdal.GDT_UInt32, "UInt32"),
        5: (gdal.GDT_Int32, "Int32"),
        6: (gdal.GDT_Float32, "Float32"),
        7: (gdal.GDT_Float64, "Float64"),
    }
    dst_vsi = f"/vsimem/turbo_warp_{uuid.uuid4().hex}.tif"
    src_vsi: str | None = None
    try:
        with GDAL_IO_LOCK:
            gdal.UseExceptions()
            if is_mem_uri(input_path):
                src = load_mem_raster(input_path)
                src_vsi = f"/vsimem/turbo_warpsrc_{uuid.uuid4().hex}.tif"
                gtype, _, nd = _gdal_dtype_and_nodata(src.array, src.nodata)
                sds = gdal.GetDriverByName("GTiff").Create(src_vsi, src.shape[1], src.shape[0], 1, gtype)
                sds.SetGeoTransform(src.geotransform)
                if src.wkt:
                    sds.SetProjection(src.wkt)
                if nd is not None:
                    sds.GetRasterBand(1).SetNoDataValue(float(nd))
                sds.GetRasterBand(1).WriteArray(src.array)
                sds.FlushCache()
                src_arg = sds
            else:
                src_arg = str(Path(input_path).expanduser().resolve())
                sds = None

            kwargs: dict[str, Any] = {
                "format": "GTiff",
                "resampleAlg": resamp_map.get(int(resampling), gdal.GRA_NearestNeighbour),
                "multithread": True,
            }
            if source_crs:
                kwargs["srcSRS"] = str(source_crs)
            if target_crs:
                kwargs["dstSRS"] = str(target_crs)
            if nodata is not None:
                kwargs["dstNodata"] = float(nodata)
            if target_extent is not None:
                kwargs["outputBounds"] = [float(v) for v in target_extent]
            if target_resolution is not None and float(target_resolution) > 0:
                res = float(target_resolution)
                kwargs["xRes"] = res
                kwargs["yRes"] = res
            g_dtype, dname_override = dtype_map.get(int(data_type), (None, None))
            if g_dtype is not None:
                kwargs["outputType"] = g_dtype

            out_ds = gdal.Warp(dst_vsi, src_arg, options=gdal.WarpOptions(**kwargs))
            sds = None
            if out_ds is None:
                return None
            try:
                band = out_ds.GetRasterBand(1)
                arr = np.ascontiguousarray(band.ReadAsArray())
                nd_out = band.GetNoDataValue()
                gt = tuple(float(v) for v in out_ds.GetGeoTransform())
                wkt = out_ds.GetProjection() or ""
                dname = dname_override or gdal.GetDataTypeName(band.DataType)
            finally:
                out_ds = None

        out_mem = MemRaster(
            array=arr,
            geotransform=gt,  # type: ignore[arg-type]
            wkt=wkt,
            authid=_crs_authid_from_wkt(wkt) or target_crs,
            nodata=float(nd_out) if nd_out is not None and math.isfinite(float(nd_out)) else None,
            dtype_name=dname,
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (src_vsi, dst_vsi):
                if p:
                    try:
                        gdal.Unlink(p)
                    except Exception:
                        pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gdal:warpreproject",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gdal:warpreproject",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def fast_slope(
    input_path: str | Path,
    output_path: str | Path,
    *,
    z_factor: float = 1.0,
) -> dict[str, Any] | None:
    """In-process GDAL Horn slope calculation without temp file overhead."""

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np
    from osgeo import gdal

    started = time.perf_counter()
    src_vsi = f"/vsimem/turbo_slp_in_{uuid.uuid4().hex}.tif"
    dst_vsi = f"/vsimem/turbo_slp_out_{uuid.uuid4().hex}.tif"
    try:
        src = load_mem_raster(input_path)
        gtype, _, nd = _gdal_dtype_and_nodata(src.array, src.nodata)
        with GDAL_IO_LOCK:
            gdal.UseExceptions()
            sds = gdal.GetDriverByName("GTiff").Create(src_vsi, src.shape[1], src.shape[0], 1, gtype)
            try:
                sds.SetGeoTransform(src.geotransform)
                if src.wkt:
                    sds.SetProjection(src.wkt)
                if nd is not None:
                    sds.GetRasterBand(1).SetNoDataValue(float(nd))
                sds.GetRasterBand(1).WriteArray(src.array)
                sds.FlushCache()
                ods = gdal.DEMProcessing(
                    dst_vsi,
                    sds,
                    "slope",
                    options=gdal.DEMProcessingOptions(format="GTiff", scale=1.0 / float(z_factor) if z_factor else 1.0, alg="Horn"),
                )
            finally:
                sds = None
            if ods is None:
                return None
            try:
                arr = np.ascontiguousarray(ods.GetRasterBand(1).ReadAsArray(), dtype=np.float32)
                nd_out = ods.GetRasterBand(1).GetNoDataValue()
            finally:
                ods = None

        out_mem = MemRaster(
            array=arr,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=float(nd_out) if nd_out is not None and math.isfinite(float(nd_out)) else DEFAULT_RASTER_NODATA,
            dtype_name="Float32",
        )
        info = write_raster_mem_or_disk(out_mem, output_path)
    except Exception:
        return None
    finally:
        with GDAL_IO_LOCK:
            for p in (src_vsi, dst_vsi):
                try:
                    gdal.Unlink(p)
                except Exception:
                    pass
    elapsed = round(time.perf_counter() - started, 4)
    return {
        **info,
        "algorithm_id": "gismap:gdal_slope",
        "outputs": {"OUTPUT": info},
        "output_paths": [str(output_path)],
        "algorithm": {
            "id": "gismap:gdal_slope",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


def _hillshade_illumination(
    elevation: Any,
    valid: Any,
    *,
    azimuth: float,
    altitude: float,
    z_factor: float,
    scale: float,
    multidirectional: bool,
    x_resolution: float = 1.0,
    y_resolution: float = 1.0,
) -> Any:
    """Return a float32 ``0..1`` hillshade illumination grid.

    Gradients come from 3x3 Horn weighted finite differences over an
    edge-replicated copy of the elevation grid (``np.pad(..., mode="edge")``),
    so the outermost rows/columns keep real relief instead of a hard border.
    The per-pixel Horn difference is divided by the cell size and scaled by
    ``z_factor / scale``, matching ``gdaldem hillshade`` (``-z``/``-s``).
    """

    import numpy as np

    safe_scale = float(scale)
    if not math.isfinite(safe_scale) or abs(safe_scale) <= 1e-12:
        safe_scale = 1.0
    safe_x = float(x_resolution)
    safe_y = float(y_resolution)
    if not math.isfinite(safe_x) or abs(safe_x) <= 1e-12:
        safe_x = 1.0
    if not math.isfinite(safe_y) or abs(safe_y) <= 1e-12:
        safe_y = 1.0
    exaggeration = float(z_factor) / safe_scale

    # Nodata holes have no gradient: fill them with the mean of the valid cells
    # so the Horn window never propagates NaN/inf; the mask is re-applied later.
    if bool(valid.any()):
        fill_value = float(np.mean(elevation[valid]))
        filled = np.where(valid, elevation, fill_value).astype(np.float32, copy=False)
    else:
        filled = np.zeros(elevation.shape, dtype=np.float32)
    padded = np.pad(filled, 1, mode="edge")
    a = padded[:-2, :-2]
    b = padded[:-2, 1:-1]
    c = padded[:-2, 2:]
    d = padded[1:-1, :-2]
    f = padded[1:-1, 2:]
    g = padded[2:, :-2]
    h = padded[2:, 1:-1]
    i = padded[2:, 2:]
    # Horn: weighted 3x3 finite differences (rows run north -> south).
    dz_east = (
        (((c + 2.0 * f + i) - (a + 2.0 * d + g)) / 8.0)
        / safe_x
        * exaggeration
    )
    dz_north = (
        (((a + 2.0 * b + c) - (g + 2.0 * h + i)) / 8.0)
        / safe_y
        * exaggeration
    )
    normal_norm = np.sqrt(1.0 + dz_east * dz_east + dz_north * dz_north)
    slope = np.arctan(np.hypot(dz_east, dz_north))
    alt_rad = math.radians(min(max(float(altitude), 0.0), 90.0))
    cos_alt = math.cos(alt_rad)
    sin_alt = math.sin(alt_rad)

    def _illumination(azimuth_deg: float) -> Any:
        az_rad = math.radians(float(azimuth_deg) % 360.0)
        return (
            -dz_east * math.sin(az_rad) * cos_alt
            - dz_north * math.cos(az_rad) * cos_alt
            + sin_alt
        ) / normal_norm

    if not multidirectional:
        return np.clip(_illumination(azimuth), 0.0, 1.0)

    # Zehner et al. (2009) style multi-azimuth blend: each light direction is
    # weighted by how much it actually illuminates the local relief, which
    # removes the harsh NW-lit / SE-flat contrast of a single-azimuth shade.
    # The downhill compass aspect is atan2(-dz_east, -dz_north).
    aspect = np.arctan2(-dz_east, -dz_north)
    sin_slope = np.sin(slope)
    cos_slope = np.cos(slope)
    total = np.zeros(elevation.shape, dtype=np.float32)
    total_weight = np.zeros(elevation.shape, dtype=np.float32)
    shades: list[Any] = []
    for direction in (225.0, 270.0, 315.0, 360.0):
        shade = _illumination(direction)
        shades.append(shade)
        az_rad = math.radians(direction % 360.0)
        weight = sin_alt * cos_slope + cos_alt * sin_slope * np.cos(az_rad - aspect)
        weight = np.clip(weight, 0.0, None).astype(np.float32, copy=False)
        total += weight * shade.astype(np.float32, copy=False)
        total_weight += weight
    fallback = np.mean(np.stack(shades), axis=0)
    blended = np.where(total_weight > 1e-8, total / np.maximum(total_weight, 1e-8), fallback)
    return np.clip(blended, 0.0, 1.0)


def _write_uint8_hillshade(mem: MemRaster, output: str | Path) -> dict[str, Any]:
    """Persist a Byte hillshade to the in-worker store or a LZW GeoTIFF."""

    if is_mem_uri(output):
        STORE.put_mem(str(output), mem)
        height, width = mem.shape
        return {
            "path": str(output),
            "output_path": str(output),
            "layer_type": "raster",
            "memory_layer": True,
            "band_count": 1,
            "dimensions": {"width": width, "height": height},
            "crs": _crs_meta_dict(mem.authid, mem.wkt, is_geo=None),
            "bbox": mem.bbox,
            "pixel_size": {
                "x": abs(float(mem.geotransform[1])),
                "y": abs(float(mem.geotransform[5])),
            },
        }

    import numpy as np
    from osgeo import gdal

    configure_gdal_speed_options()
    out_path = Path(output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    STORE.invalidate_path(out_path)
    height, width = mem.shape
    with GDAL_IO_LOCK:
        gdal.UseExceptions()
        drv = gdal.GetDriverByName("GTiff")
        ds = drv.Create(
            str(out_path),
            width,
            height,
            1,
            gdal.GDT_Byte,
            options=["COMPRESS=LZW", "TILED=YES"],
        )
        if ds is None:
            raise RuntimeError(f"Could not create hillshade GeoTIFF: {out_path}")
        try:
            ds.SetGeoTransform(mem.geotransform)
            if mem.wkt:
                ds.SetProjection(mem.wkt)
            band = ds.GetRasterBand(1)
            band.SetNoDataValue(0.0)
            band.WriteArray(np.ascontiguousarray(mem.array, dtype=np.uint8))
            band.FlushCache()
        finally:
            ds = None

    if mem.array.nbytes <= 64 * 1024 * 1024:
        STORE.put_cached_file(out_path, mem)
    return {
        "path": str(out_path),
        "output_path": str(out_path),
        "layer_type": "raster",
        "band_count": 1,
        "dimensions": {"width": width, "height": height},
        "crs": _crs_meta_dict(mem.authid, mem.wkt, is_geo=None),
        "bbox": mem.bbox,
        "pixel_size": {
            "x": abs(float(mem.geotransform[1])),
            "y": abs(float(mem.geotransform[5])),
        },
    }


def fast_hillshade(
    dem_path: str,
    *,
    azimuth: float = 315.0,
    altitude: float = 45.0,
    z_factor: float = 1.0,
    scale: float = 1.0,
    multidirectional: bool = False,
    output_path: str | None = None,
) -> dict[str, Any] | None:
    """Vectorized NumPy Horn/multidirectional hillshade (``gdal:hillshade``).

    Returns ``None`` when turbo NumPy/GDAL support is unavailable so the caller
    can fall back to the native Processing algorithm.  Valid cells are written
    as ``uint8`` values in ``1..255`` via ``int(round(254 * shade)) + 1`` and
    nodata cells become ``0`` (the output band's nodata value), i.e. the same
    transparent mask ``gdaldem hillshade`` expects downstream.
    """

    if not turbo_enabled() or not has_numpy_gdal():
        return None
    import numpy as np

    started = time.perf_counter()
    try:
        if not all(
            math.isfinite(float(value))
            for value in (azimuth, altitude, z_factor, scale)
        ):
            return None
        if abs(float(scale)) <= 1e-12:
            return None
        src = load_mem_raster(dem_path)
        elevation = np.asarray(src.array, dtype=np.float64)
        valid = np.isfinite(elevation)
        if src.nodata is not None:
            valid &= elevation != float(src.nodata)
        if not bool(valid.any()):
            return None

        shade = _hillshade_illumination(
            elevation,
            valid,
            azimuth=float(azimuth),
            altitude=float(altitude),
            z_factor=float(z_factor),
            scale=float(scale),
            multidirectional=bool(multidirectional),
            x_resolution=abs(float(src.geotransform[1])),
            y_resolution=abs(float(src.geotransform[5])),
        )
        out_array = np.zeros(elevation.shape, dtype=np.uint8)
        scaled = np.rint(254.0 * np.clip(shade[valid], 0.0, 1.0)).astype(np.int32) + 1
        out_array[valid] = np.clip(scaled, 1, 255).astype(np.uint8)

        out_mem = MemRaster(
            array=out_array,
            geotransform=src.geotransform,
            wkt=src.wkt,
            authid=src.authid,
            nodata=0.0,
            dtype_name="Byte",
        )
        target = str(output_path) if output_path else f"{MEM_PREFIX}hillshade_{uuid.uuid4().hex}"
        info = _write_uint8_hillshade(out_mem, target)
    except Exception:
        return None

    height, width = out_mem.shape
    elapsed = round(time.perf_counter() - started, 4)
    metadata = {
        **info,
        "output_path": info["output_path"],
        "algorithm_used": "gismap:numpy_hillshade",
        "azimuth": float(azimuth),
        "altitude": float(altitude),
        "z_factor": float(z_factor),
        "scale": float(scale),
        "multidirectional": bool(multidirectional),
        "crs": info["crs"],
        "width": width,
        "height": height,
        "nodata": 0.0,
        "data_type": "Byte",
    }
    return {
        **metadata,
        "outputs": {"OUTPUT": metadata},
        "output_paths": [str(info["output_path"])],
        "algorithm": {
            "id": "gismap:numpy_hillshade",
            "elapsed_seconds": elapsed,
            "messages": [],
            "warnings": [],
            "errors": [],
        },
    }


# ---------------------------------------------------------------------------
# Fast PNG diagnostics (replaces pure-Python 32,400 pixelColor calls)
# ---------------------------------------------------------------------------


def fast_inspect_png(
    path: Path,
    *,
    expected_width: int | None = None,
    expected_height: int | None = None,
    tolerance_px: int = 3,
    min_unique_colors: int,
    min_ink_fraction: float,
) -> dict[str, Any] | None:
    """Inspect an exported PNG using vectorized PIL + NumPy (~1-3ms)."""

    if not turbo_enabled():
        return None
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None

    diagnostics: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }
    try:
        with Image.open(path) as img:
            if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(bg, rgba).convert("RGB")
            else:
                rgb = img.convert("RGB")
            width, height = rgb.size
            arr = np.asarray(rgb, dtype=np.uint8)
    except Exception:
        return None

    sampling = max(1, min(width, height) // 180)
    sampled = arr[::sampling, ::sampling]
    flat = sampled.reshape(-1, 3)
    samples = int(flat.shape[0])
    if samples == 0:
        return None

    packed = (
        (flat[:, 0].astype(np.uint32) << 16)
        | (flat[:, 1].astype(np.uint32) << 8)
        | flat[:, 2].astype(np.uint32)
    )
    vals, counts = np.unique(packed, return_counts=True)
    unique = int(len(vals))
    dom_idx = int(np.argmax(counts))
    dominant = int(counts[dom_idx])
    dom_val = int(vals[dom_idx])
    dominant_hex = f"#{(dom_val >> 16) & 0xFF:02x}{(dom_val >> 8) & 0xFF:02x}{dom_val & 0xFF:02x}"

    non_white = int(((flat[:, 0] < 245) | (flat[:, 1] < 245) | (flat[:, 2] < 245)).sum())
    dark = int(((flat[:, 0] < 128) & (flat[:, 1] < 128) & (flat[:, 2] < 128)).sum())
    ink_fraction = (samples - dominant) / samples

    problems: list[str] = []
    if unique < min_unique_colors:
        problems.append(f"image has only {unique} unique sampled colors")
    if ink_fraction < min_ink_fraction:
        problems.append(f"image appears blank (ink fraction {ink_fraction:.5f})")
    if dark == 0:
        problems.append("image contains no dark pixels (labels/grid missing?)")
    if expected_width is not None and abs(width - expected_width) > tolerance_px:
        problems.append(f"width {width}px != expected {expected_width}px")
    if expected_height is not None and abs(height - expected_height) > tolerance_px:
        problems.append(f"height {height}px != expected {expected_height}px")
    blank = bool(problems) and unique < min_unique_colors or ink_fraction < min_ink_fraction
    diagnostics.update(
        {
            "readable": True,
            "width_px": width,
            "height_px": height,
            "expected_width_px": expected_width,
            "expected_height_px": expected_height,
            "unique_sampled_colors": unique,
            "dominant_color": dominant_hex,
            "dominant_fraction": round(dominant / samples, 5),
            "non_white_fraction": round(non_white / samples, 5),
            "dark_fraction": round(dark / samples, 5),
            "blank": blank,
            "problems": problems,
            "ok": not problems,
        }
    )
    return diagnostics


# ---------------------------------------------------------------------------
# Content-addressed deterministic workflow cache (~/.gismap/cache)
# ---------------------------------------------------------------------------


def default_cache_dir() -> Path:
    raw = os.environ.get("GISMAP_CACHE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gismap" / "cache"


def _file_fingerprint(path: Path) -> str:
    try:
        st = path.stat()
        return f"{os.path.normcase(str(path.resolve()))}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return str(path)


_CACHE_DEST_KEYS = frozenset(
    {"output_path", "project_path", "qpt_path", "style_path", "output_dir", "OUTPUT"}
)
_CACHE_DEST_FILE_KEYS = _CACHE_DEST_KEYS - {"output_dir"}


def _normalized_cache_path(path_str: str) -> str:
    try:
        return os.path.normcase(str(Path(path_str).expanduser().resolve()))
    except OSError:
        return os.path.normcase(path_str)


def _collect_generated_paths(payload: Any) -> set[str]:
    generated: set[str] = set()

    def _scan(obj: Any, key: str = "") -> None:
        if isinstance(obj, str) and obj and not is_mem_uri(obj) and not obj.startswith("$"):
            if key in _CACHE_DEST_FILE_KEYS or key.upper().endswith("_OUTPUT"):
                generated.add(_normalized_cache_path(obj))
            return
        if isinstance(obj, dict):
            if key == "export":
                out_dir = obj.get("output_dir")
                prefix = (
                    obj.get("filename_prefix")
                    or obj.get("filename")
                    or obj.get("prefix")
                    or obj.get("name")
                )
                formats = obj.get("formats") or ["png"]
                if isinstance(out_dir, str) and out_dir and isinstance(prefix, str) and prefix:
                    stem = Path(prefix).stem or prefix
                    for fmt in formats:
                        if isinstance(fmt, str) and fmt:
                            generated.add(
                                _normalized_cache_path(str(Path(out_dir) / f"{stem}.{fmt.lower()}"))
                            )
            for k, v in obj.items():
                _scan(v, str(k))
        elif isinstance(obj, list):
            for item in obj:
                _scan(item, key)

    if isinstance(payload, dict) and "steps" in payload:
        _scan(payload.get("steps"))
    else:
        _scan(payload)
    return generated


def workflow_fingerprint(payload: Any) -> str:
    """Hash a normalized workflow definition and input file stats into a cache key."""
    generated_paths = _collect_generated_paths(payload)

    def _collect(obj: Any, key: str = "") -> Any:
        if isinstance(obj, str) and obj and not is_mem_uri(obj) and not obj.startswith("$"):
            norm = _normalized_cache_path(obj)
            if (
                key in _CACHE_DEST_KEYS
                or key.upper().endswith("_OUTPUT")
                or norm in generated_paths
            ):
                return norm
            try:
                p = Path(obj)
                if p.exists() and p.is_file():
                    return _file_fingerprint(p)
            except OSError:
                pass
            return obj
        if isinstance(obj, dict):
            return {str(k): _collect(v, str(k)) for k, v in sorted(obj.items())}
        if isinstance(obj, list):
            return [_collect(v, key) for v in obj]
        return obj

    canonical = json.dumps(_collect(payload), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def try_load_cached_workflow(key: str, *, cache_dir: Path | None = None) -> dict[str, Any] | None:
    root = cache_dir or default_cache_dir()
    meta_file = root / f"{key}.json"
    if not meta_file.is_file():
        return None
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        # Verify every declared persisted output still exists and matches size
        for entry in data.get("_cached_outputs", []):
            target = Path(entry["path"])
            cached_copy = root / entry["blob"]
            if not cached_copy.is_file():
                return None
            if (
                not target.is_file()
                or target.stat().st_size != entry["size"]
                or target.stat().st_mtime_ns != entry.get("target_mtime_ns")
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cached_copy, target)
                entry["target_mtime_ns"] = target.stat().st_mtime_ns
        result = dict(data["result"])
        result["cache_hit"] = True
        return result
    except Exception:
        return None


def save_cached_workflow(
    key: str,
    result: dict[str, Any],
    output_paths: Sequence[Path],
    *,
    cache_dir: Path | None = None,
) -> None:
    root = cache_dir or default_cache_dir()
    try:
        root.mkdir(parents=True, exist_ok=True)
        entries = []
        blobs_dir = root / key
        blobs_dir.mkdir(parents=True, exist_ok=True)
        for idx, src in enumerate(output_paths):
            if not src.is_file():
                continue
            blob_rel = f"{key}/{idx}_{src.name}"
            dst = root / blob_rel
            shutil.copy2(src, dst)
            st = src.stat()
            entries.append(
                {
                    "path": str(src),
                    "blob": blob_rel,
                    "size": st.st_size,
                    "target_mtime_ns": st.st_mtime_ns,
                }
            )
        payload = {"_cached_outputs": entries, "result": result}
        (root / f"{key}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
