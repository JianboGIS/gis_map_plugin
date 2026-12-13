"""Independent operation imports and compatibility with the worker facade."""

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from gismap_mcp.qgis_worker import (
    raster_expression,
    raster_ops,
    surface_ops,
    terrain_ops,
    turbo,
    turbo_runtime,
    vector_ops,
)


def test_operation_modules_have_no_eager_native_dependencies():
    # A clean interpreter ensures installed scientific packages cannot hide
    # accidental imports or import-order dependencies.
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from gismap_mcp.qgis_worker import (
    raster_expression, vector_ops, raster_ops, terrain_ops, surface_ops
)
assert "gismap_mcp.qgis_worker.turbo" not in sys.modules
from gismap_mcp.qgis_worker import turbo
heavy = {"qgis", "osgeo", "numpy", "pyogrio", "geopandas", "scipy"}
assert not heavy & sys.modules.keys()
"""
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            code,
            str(Path(__file__).resolve().parents[1] / "src"),
        ],
        check=True,
        timeout=20,
    )


def test_worker_facade_exports_single_runtime(monkeypatch):
    assert turbo.STORE is terrain_ops.STORE is turbo_runtime.STORE
    for module in (vector_ops, raster_ops, terrain_ops, surface_ops):
        assert module.GDAL_IO_LOCK is turbo.GDAL_IO_LOCK
        for name in vars(module):
            if name.startswith("fast_"):
                assert getattr(turbo, name) is getattr(module, name)
    monkeypatch.setenv("GISMAP_TURBO", "0")
    assert vector_ops.fast_invalid_geometry_count("unused.shp") is None
    assert raster_ops.fast_raster_calculator([], "", "mem://output") is None
    assert terrain_ops.fast_hillshade("mem://dem") is None


def test_raster_expression_boolean_and_reusable_plan():
    text = 'NOT ("a@1" = 0 OR a@1 > 2)'
    parsed, tokens = raster_expression.preprocess_qgis_raster_expr(text, ["a"])
    result = turbo.evaluate_raster_ast(
        text, {"a": np.arange(4)}, ["a"], preprocessed=parsed, token_map=tokens
    )
    np.testing.assert_array_equal(result, [0, 1, 1, 0])
    np.testing.assert_array_equal(
        raster_expression.evaluate_raster_ast(
            "where(a@1 = 0, 7, a@1 ^ 2)", {"a": np.arange(4)}, ["a"]
        ),
        [7, 1, 4, 9],
    )


@pytest.mark.parametrize(
    "expr", ["sqrt(a@1,b@1)", "min(a@1,2,b@1)", "round(a@1,0,b@1)", "where(a@1)"]
)
def test_expression_rejects_output_arguments(expr):
    env = {"a": np.arange(4, dtype=float), "b": np.full(4, 17.0)}
    with pytest.raises(ValueError, match="requires"):
        raster_expression.evaluate_raster_ast(expr, env, list(env))
    np.testing.assert_array_equal(env["b"], [17] * 4)


def test_subpixel_surface_coverage_does_not_depend_on_weight():
    values, missing = surface_ops._window_kde([0.5], [0.0], [0.0], 3, 1, 1.0, 0)
    np.testing.assert_array_equal(values, [[0, 0, 0]])
    np.testing.assert_array_equal(missing, [[False, False, True]])
