"""Pointwise raster algebra with bounded temporary arrays."""


def calculate_blocks(layers, shape, evaluate, nodata, *, pixels=524288):
    """Keep aligned sources intact, including when an expression returns a view."""
    import numpy as np

    height, width = shape
    result = np.empty(shape, dtype=np.float32)
    rows = max(1, pixels // width)
    for y in range(0, height, rows):
        for x in range(0, width, pixels):
            window = np.s_[y : y + rows, x : x + pixels]
            dest = result[window]
            invalid = np.zeros(dest.shape, dtype=bool)
            arrays = {}
            for alias, layer in layers:
                values = layer.array[window].astype(np.float32, copy=False)
                invalid |= ~np.isfinite(values)
                if layer.nodata is not None:
                    invalid |= values == np.float32(layer.nodata)
                arrays[alias] = values
            dest[:] = evaluate(arrays)
            invalid |= ~np.isfinite(dest)
            dest[invalid] = nodata
    return result
