"""Actions executed on the QGIS application thread."""

from __future__ import annotations

import math
import os
import sys
from importlib import import_module
from pathlib import Path

from . import PLUGIN_VERSION
from .bridge_server import PROTOCOL_VERSION, BridgeError

WORKER_MODULE = "gismap_mcp.qgis_worker"
WORKER_ACTIONS = {
    "inspect_layer": "runner",
    "check_environment": "runner",
    "reproject_layer": "processing",
    "fix_geometries": "processing",
    "buffer_layer": "processing",
    "clip_layer": "processing",
    "overlay_layers": "processing",
    "spatial_join": "processing",
    "kernel_density": "processing",
    "zonal_statistics": "processing",
    "raster_calculator": "processing",
    "search_qgis_algorithms": "processing",
    "run_qgis_algorithm": "processing",
    "list_cartography_presets": "layout",
    "style_layer": "styling",
    "create_map_layout": "layout",
    "export_map": "layout",
}
ISOLATED_ACTIONS = {"create_map_layout", "export_map"}


def _invalid(message):
    return BridgeError("INVALID_PARAMS", message)


def _failed(message):
    return BridgeError("ACTION_ERROR", message)


def _text(params, key, *, required=False):
    if key not in params and not required:
        return None
    value = params.get(key)
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise _invalid(f"{key} must be a non-empty string")
    return value


def _flag(params, key, default=False):
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise _invalid(f"{key} must be a boolean")
    return value


def _local_path(params, key, suffixes=None):
    path = Path(_text(params, key, required=True)).expanduser().resolve()
    if suffixes and path.suffix.lower() not in suffixes:
        raise _invalid(
            f"{key} must use one of these extensions: {', '.join(sorted(suffixes))}"
        )
    if not path.is_file():
        raise _failed(f"File not found: {path}")
    return path


def _layer_source_key(source):
    try:
        if os.path.isfile(source):
            source = os.path.realpath(source)
    except (OSError, ValueError):
        # Provider URIs and missing files may not resolve to filesystem paths.
        pass
    return os.path.normcase(source)


def _bounds(extent):
    return [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()]


def _geometry(core, params):
    value = params["bbox"]
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or not all(
            type(number) in (int, float) and math.isfinite(number) for number in value
        )
        or value[0] >= value[2]
        or value[1] >= value[3]
    ):
        raise _invalid(
            "bbox must contain four finite coordinates in xmin, ymin, xmax, ymax order"
        )
    return core.QgsRectangle(*value)


def _qgis_version():
    try:
        from qgis.core import Qgis
    except ImportError:
        return "unknown"
    return Qgis.QGIS_VERSION


def _desktop_environment():
    report = {
        "qgis_version": _qgis_version(),
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "gdal_version": None,
        "proj_version": None,
        "processing_algorithm_count": 0,
        "processing_providers": [],
        "chinese_fonts": [],
        "chinese_fonts_available": False,
        "layout_font_family": "",
    }
    try:
        from qgis.core import QgsApplication, QgsProjUtils

        report["proj_version"] = (
            f"{QgsProjUtils.projVersionMajor()}.{QgsProjUtils.projVersionMinor()}"
        )
        registry = QgsApplication.processingRegistry()
        if registry is not None:
            report["processing_algorithm_count"] = len(registry.algorithms())
            report["processing_providers"] = sorted(
                provider.id() for provider in registry.providers()
            )
    except (ImportError, AttributeError):
        pass
    try:
        from osgeo import gdal

        report["gdal_version"] = gdal.VersionInfo("--version")
    except ImportError:
        pass
    try:
        from qgis.PyQt.QtGui import QFontDatabase

        try:
            families = QFontDatabase.families()
        except TypeError:  # Qt 5 exposes families as an instance method.
            families = QFontDatabase().families()
        fonts = set(families)
        report["chinese_fonts"] = sorted(fonts.intersection({
            "Microsoft YaHei", "SimHei", "SimSun",
            "PingFang SC", "Hiragino Sans GB", "Heiti SC",
            "Noto Sans CJK SC", "Source Han Sans SC",
            "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Droid Sans Fallback",
        }))
        report["chinese_fonts_available"] = bool(report["chinese_fonts"])
        report["layout_font_family"] = next(iter(report["chinese_fonts"]), "")
    except (ImportError, AttributeError):
        pass
    return report


class DesktopActionRouter:
    def __init__(self, iface=None, worker_actions=None, *, reuse_isolated_worker=False):
        self.iface = iface
        self.worker_actions = {} if worker_actions is None else worker_actions
        self._reuse_isolated_worker = bool(reuse_isolated_worker)
        self._isolated_worker = None
        self._desktop_actions = {
            "ping": self._ping,
            "check_environment": self._check_environment,
            "desktop_get_state": self._get_state,
            "desktop_sync_layer": self._sync_layer,
            "desktop_zoom_to": self._zoom_to,
            "desktop_refresh_canvas": self._refresh_canvas,
            "desktop_load_project": self._load_project,
        }

    def dispatch(self, action, params):
        try:
            if action in self._desktop_actions:
                return self._desktop_actions[action](params)
            if action in WORKER_ACTIONS:
                return self._delegate(action, params)
        except BridgeError:
            raise
        except (ValueError, OverflowError) as exc:
            raise _invalid(str(exc)) from exc
        except Exception as exc:
            details = getattr(exc, "details", None)
            details = dict(details) if isinstance(details, dict) else {}
            if worker_code := getattr(exc, "code", None):
                details.setdefault("code", worker_code)
            invalid_codes = {"INVALID_PARAMETER", "INVALID_PARAMS", "MISSING_PARAMETER"}
            code = "INVALID_PARAMS" if worker_code in invalid_codes else "ACTION_ERROR"
            raise BridgeError(code, str(exc) or type(exc).__name__, details) from exc
        raise BridgeError("UNKNOWN_ACTION", f"Unknown action: {action}")

    def _canvas(self):
        canvas = self.iface.mapCanvas() if self.iface is not None else None
        if canvas is None:
            raise _failed("QGIS map canvas is unavailable")
        return canvas

    def _desktop(self):
        from qgis import core

        return core, core.QgsProject.instance(), self._canvas()

    def _ping(self, params):
        return {
            "pong": True,
            "mode": "desktop",
            "protocol_version": PROTOCOL_VERSION,
            "plugin_version": PLUGIN_VERSION,
            "qgis_version": _qgis_version(),
        }

    def _check_environment(self, params):
        injected = self.worker_actions.get("check_environment")
        if injected is not None:
            report = injected(params)
        else:
            try:
                from gismap_mcp.qgis_worker.runner import check_environment

                report = check_environment()
            except (ImportError, AttributeError):
                report = _desktop_environment()
        project_path = ""
        canvas_layer_count = 0
        if self.iface is not None:
            try:
                _, project, canvas = self._desktop()
                project_path = project.fileName()
                canvas_layer_count = len(canvas.layers())
            except (ImportError, BridgeError):
                pass
        return {
            **report,
            "backend_mode": "desktop",
            "active_project_path": project_path,
            "canvas_layer_count": canvas_layer_count,
        }

    @staticmethod
    def _layer_metadata(core, layer):
        return {
            "id": layer.id(),
            "name": layer.name(),
            "source": layer.source(),
            "type": (
                "vector" if isinstance(layer, core.QgsVectorLayer)
                else "raster" if isinstance(layer, core.QgsRasterLayer)
                else "other"
            ),
        }

    def _get_state(self, params):
        core, project, canvas = self._desktop()
        root = project.layerTreeRoot()
        layers = []
        for layer in project.mapLayers().values():
            node = root.findLayer(layer.id())
            layers.append({
                **self._layer_metadata(core, layer),
                "visible": node.isVisible() if node is not None else False,
                "crs": layer.crs().authid(),
            })
        extent = canvas.extent()
        return {
            "project_path": project.fileName(),
            "project_crs": project.crs().authid(),
            "extent": _bounds(extent) if extent is not None else None,
            "scale": canvas.scale(),
            "layers": layers,
        }

    def _sync_layer(self, params):
        path_key = (
            "path"
            if "path" in params
            else "layer_path"
            if "layer_path" in params
            else "path"
        )
        path = _local_path(params, path_key)
        name_key = (
            "name"
            if "name" in params
            else "layer_name"
            if "layer_name" in params
            else "name"
        )
        name = _text(params, name_key) or path.stem
        style = (
            _local_path(params, "style_path", {".qml"})
            if "style_path" in params
            else None
        )
        zoom = _flag(params, "zoom_to", True)
        replace = _flag(params, "replace_existing", True)
        core, project, canvas = self._desktop()
        layer = core.QgsVectorLayer(str(path), name, "ogr")
        if not layer.isValid():
            layer = core.QgsRasterLayer(str(path), name, "gdal")
        if not layer.isValid():
            raise _failed(f"Could not load a vector or raster layer from {path}")
        if style is not None:
            message, success = layer.loadNamedStyle(str(style))
            if not success:
                raise _failed(f"Could not apply style {style}: {message}")
        extent = self._layer_extent(core, project, canvas, layer) if zoom else None
        duplicates = []
        if replace:
            source = _layer_source_key(str(path))
            duplicates = [
                existing.id() for existing in project.mapLayers().values()
                if _layer_source_key(existing.source()) == source
            ]
        if project.addMapLayer(layer) is None:
            raise _failed(f"Could not add layer {name} to the project")
        for layer_id in duplicates:
            project.removeMapLayer(layer_id)
        if extent is not None:
            self._set_extent(canvas, extent)
        canvas.refresh()
        return {**self._layer_metadata(core, layer), "zoomed": zoom}

    @staticmethod
    def _set_extent(canvas, extent):
        if (
            extent.xMinimum() == extent.xMaximum()
            or extent.yMinimum() == extent.yMaximum()
        ):
            canvas.zoomToFeatureExtent(extent)
        else:
            canvas.setExtent(extent)

    @staticmethod
    def _transform_extent(core, project, canvas, extent, source_crs):
        destination_crs = canvas.mapSettings().destinationCrs()
        if (
            source_crs.isValid()
            and destination_crs.isValid()
            and source_crs != destination_crs
        ):
            transform = core.QgsCoordinateTransform(
                source_crs, destination_crs, project
            )
            return transform.transformBoundingBox(extent)
        return extent

    def _layer_extent(self, core, project, canvas, layer):
        return self._transform_extent(
            core, project, canvas, layer.extent(), layer.crs()
        )

    def _zoom_to(self, params):
        full_extent = _flag(params, "full_extent")
        layer_id = _text(params, "layer_id")
        layer_name = _text(params, "layer_name")
        crs = _text(params, "crs")
        has_bbox = "bbox" in params
        if sum((has_bbox, full_extent, bool(layer_id or layer_name))) != 1 or (
            crs and not has_bbox
        ):
            raise _invalid(
                "Specify a bbox, a layer, or full_extent (crs applies only to bbox)"
            )
        core, project, canvas = self._desktop()
        if full_extent:
            canvas.zoomToFullExtent()
        elif has_bbox:
            extent = _geometry(core, params)
            if crs:
                source_crs = core.QgsCoordinateReferenceSystem(crs)
                if not source_crs.isValid():
                    raise _invalid(f"Unknown CRS: {crs}")
                extent = self._transform_extent(
                    core, project, canvas, extent, source_crs
                )
            self._set_extent(canvas, extent)
        else:
            layer = project.mapLayer(layer_id) if layer_id else next(
                iter(project.mapLayersByName(layer_name)), None
            )
            if layer is None:
                raise _failed(f"Layer not found: {layer_id or layer_name}")
            self._set_extent(canvas, self._layer_extent(core, project, canvas, layer))
        canvas.refresh()
        return {
            "zoomed": True,
            "extent": _bounds(canvas.extent()),
            "scale": canvas.scale(),
        }

    def _refresh_canvas(self, params):
        layout_name = _text(params, "layout_name")
        _, project, canvas = self._desktop()
        opened = False
        if layout_name:
            layout = project.layoutManager().layoutByName(layout_name)
            if layout is not None:
                self.iface.openLayoutDesigner(layout)
                opened = True
        canvas.refresh()
        return {"refreshed": True, "layout_opened": opened}

    def _load_project(self, params):
        path_key = (
            "path"
            if "path" in params
            else "project_path"
            if "project_path" in params
            else "path"
        )
        path = _local_path(params, path_key, {".qgs", ".qgz"})
        _, project, canvas = self._desktop()
        if not project.read(str(path)):
            raise _failed(f"QGIS could not read project {path}")
        canvas.refresh()
        return {"loaded": True, "project_path": project.fileName()}

    def close(self):
        worker, self._isolated_worker = self._isolated_worker, None
        if worker is not None:
            try:
                worker.close()
            except Exception:
                pass

    @staticmethod
    def _is_isolated_workflow(action, params):
        if action != "run_qgis_algorithm":
            return False
        if params.get("algorithm_id") != "gismap:workflow":
            return False
        steps = (params.get("parameters") or {}).get("steps") or []
        return any(
            isinstance(st, dict) and st.get("action") in ISOLATED_ACTIONS
            for st in steps
        )

    def _delegate(self, action, params):
        sync = _flag(params, "sync_to_canvas")
        worker_params = {
            key: value for key, value in params.items() if key != "sync_to_canvas"
        }
        handler = self.worker_actions.get(action)
        if handler is not None:
            result = handler(worker_params)
        else:
            try:
                if action in ISOLATED_ACTIONS or self._is_isolated_workflow(
                    action, worker_params
                ):
                    result = self._run_isolated_action(action, worker_params)
                else:
                    result = self._run_worker_action(action, worker_params)
            except ImportError as exc:
                raise _failed(f"GISMap worker modules are unavailable: {exc}") from exc
        if not sync:
            return result
        paths = {}
        if path := result.get("output_path"):
            paths[path] = None
        for path in (
            result.get("output_paths", {}).values()
            if isinstance(result.get("output_paths"), dict)
            else []
        ):
            paths[path] = None
        if action == "style_layer" and (style_path := result.get("qml_path")):
            paths[result["input_path"]] = style_path
        layers = []
        for path, style in paths.items():
            layer_params = {"path": path}
            if style:
                layer_params["style_path"] = style
            layers.append(self._sync_layer(layer_params))
        return {**result, "synced_layers": layers}

    def _run_isolated_action(self, action, params):
        if not self._reuse_isolated_worker:
            return self._run_worker_action(action, params)
        from gismap_mcp.backends.headless import HeadlessWorkerBackend

        if self._isolated_worker is None:
            self._isolated_worker = HeadlessWorkerBackend(autostart=False)
        return self._isolated_worker.execute(action, params)

    @staticmethod
    def _run_worker_action(action, params):
        if action in ISOLATED_ACTIONS:
            # These legacy layout handlers clear the project singleton. Keep that
            # singleton in the existing worker process, away from QGIS Desktop.
            from gismap_mcp.backends.headless import HeadlessWorkerBackend

            worker = HeadlessWorkerBackend(autostart=False)
            try:
                return worker.execute(action, params)
            finally:
                worker.close()
        module = import_module(f"{WORKER_MODULE}.{WORKER_ACTIONS[action]}")
        if action == "inspect_layer":
            _text(params, "path", required=True)
            return module._dispatch(None, action, params)
        return getattr(module, action)(params)
