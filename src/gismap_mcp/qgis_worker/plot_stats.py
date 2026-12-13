"""Numerical statistics, KDE, and validation helpers for scientific board plots."""

from __future__ import annotations

import math
import re

import numpy as np

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_hex_color(value: object) -> str:
    """Validate and normalize a CSS-style hex color (#RGB or #RRGGBB) to #rrggbb."""
    if not isinstance(value, str) or not _HEX_COLOR_RE.match(value.strip()):
        raise ValueError(
            f"Invalid hex color {value!r}; expected #RGB or #RRGGBB"
        )
    text = value.strip().lower()
    if len(text) == 4:
        return "#" + "".join(ch * 2 for ch in text[1:])
    return text


def hex_relative_luminance(hex_color: str) -> float:
    """Return WCAG relative luminance in [0, 1] for a normalized #rrggbb color."""
    color = normalize_hex_color(hex_color)
    channels = []
    for offset in (1, 3, 5):
        c = int(color[offset : offset + 2], 16) / 255.0
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def linear_regression(x_values: list[float], y_values: list[float]) -> dict[str, object]:
    """Compute ordinary least-squares linear regression y = slope * x + intercept.

    Raises ValueError if fewer than 2 points are supplied or x has zero variance.
    """
    if len(x_values) != len(y_values) or len(x_values) < 2:
        raise ValueError("Linear regression requires at least 2 paired (x, y) points")
    x = np.asarray(x_values, dtype=np.float64)
    y = np.asarray(y_values, dtype=np.float64)
    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        raise ValueError("Linear regression requires finite x and y values")

    x_mean = float(np.mean(x))
    y_mean = float(np.mean(y))
    dx = x - x_mean
    dy = y - y_mean
    sxx = float(np.dot(dx, dx))
    if sxx <= 0.0 or not math.isfinite(sxx):
        raise ValueError(
            "Linear regression requires at least two distinct x values (non-zero x variance)"
        )

    sxy = float(np.dot(dx, dy))
    slope = sxy / sxx
    intercept = y_mean - slope * x_mean
    fitted = slope * x + intercept
    ss_res = float(np.sum((y - fitted) ** 2))
    ss_tot = float(np.dot(dy, dy))
    if ss_tot <= 0.0:
        r_squared = 1.0 if ss_res <= 1e-18 else 0.0
    else:
        r_squared = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))

    xmin = float(np.min(x))
    xmax = float(np.max(x))
    return {
        "slope": float(slope),
        "intercept": float(intercept),
        "r_squared": float(r_squared),
        "n": int(len(x)),
        "line": [
            [xmin, float(slope * xmin + intercept)],
            [xmax, float(slope * xmax + intercept)],
        ],
    }


def _silverman_bandwidth(values: np.ndarray, q25: float, q75: float) -> tuple[float, str]:
    """Compute Silverman's rule-of-thumb bandwidth with robust fallbacks."""
    n = int(values.size)
    std = float(np.std(values, ddof=1)) if n > 1 else 0.0
    iqr = float(q75 - q25)
    if iqr > 0.0 and std > 0.0:
        scale = min(std, iqr / 1.34)
        method = "silverman"
    elif std > 0.0:
        scale = std
        method = "silverman_std_fallback"
    else:
        return 0.0, "degenerate"
    bw = 0.9 * scale * (n ** (-0.2))
    span = float(np.max(values) - np.min(values))
    bw = max(bw, max(1e-9, span * 1e-4))
    return float(bw), method


def _scott_bandwidth(values: np.ndarray) -> tuple[float, str]:
    """Compute Scott's rule-of-thumb bandwidth."""
    n = int(values.size)
    std = float(np.std(values, ddof=1)) if n > 1 else 0.0
    if std <= 0.0:
        return 0.0, "degenerate"
    bw = 1.06 * std * (n ** (-0.2))
    span = float(np.max(values) - np.min(values))
    bw = max(bw, max(1e-9, span * 1e-4))
    return float(bw), "scott"


def _evaluate_gaussian_kde(
    values: np.ndarray, grid: np.ndarray, bandwidth: float
) -> np.ndarray:
    """Evaluate a 1-D Gaussian KDE at ``grid`` with explicit ``bandwidth``."""
    n = values.size
    inv_norm = 1.0 / (bandwidth * math.sqrt(2.0 * math.pi))
    if n <= 4096:
        diff = (grid[:, None] - values[None, :]) / bandwidth
        return np.mean(np.exp(-0.5 * diff * diff), axis=1) * inv_norm
    # For large samples (up to 100,000), bin onto a fine 512-bin grid before Gaussian summation
    vmin, vmax = float(np.min(values)), float(np.max(values))
    hist_counts, hist_edges = np.histogram(values, bins=512, range=(vmin, vmax))
    centers = 0.5 * (hist_edges[:-1] + hist_edges[1:])
    weights = hist_counts.astype(np.float64) / float(n)
    diff = (grid[:, None] - centers[None, :]) / bandwidth
    return (np.exp(-0.5 * diff * diff) @ weights) * inv_norm


def gaussian_kde_profile(
    raw_values: list[object],
    *,
    bandwidth: str | float = "silverman",
    grid_points: int = 49,
    limit: int = 100000,
) -> dict[str, object]:
    """Build a violin KDE profile with explicit bandwidth and degenerate handling.

    - Non-finite values (NaN, +/-inf) are filtered out and counted in
      ``dropped_nonfinite``. Non-numeric items or empty finite results raise
      ``ValueError``.
    - Single-sample (n == 1) and constant (min == max) inputs return a clean
      degenerate descriptor with ``bandwidth == 0.0`` rather than dividing by zero.
    - Zero-IQR non-constant distributions fall back to standard deviation in
      Silverman's rule (``bandwidth_method == "silverman_std_fallback"``).
    """
    if not isinstance(raw_values, list) or not 1 <= len(raw_values) <= limit:
        raise ValueError(f"Provide a list of 1–{limit} numeric values per group")
    if not all(type(v) in (int, float) for v in raw_values):
        raise ValueError("Group values must be numbers (int or float)")

    finite = [float(v) for v in raw_values if math.isfinite(v)]
    dropped = len(raw_values) - len(finite)
    if not finite:
        raise ValueError("Each violin group needs at least 1 finite number")

    arr = np.asarray(finite, dtype=np.float64)
    n = int(arr.size)
    quartiles = np.percentile(arr, [0, 25, 50, 75, 100]).tolist()
    vmin, q25, median, q75, vmax = quartiles
    mean_val = float(np.mean(arr))

    # Validate bandwidth argument even for degenerate samples so bad configs always fail
    explicit_bw: float | None = None
    if isinstance(bandwidth, str):
        if bandwidth not in ("silverman", "scott"):
            raise ValueError("bandwidth must be 'silverman', 'scott', or a positive number")
    elif type(bandwidth) in (int, float) and math.isfinite(bandwidth) and bandwidth > 0:
        explicit_bw = float(bandwidth)
    else:
        raise ValueError("bandwidth must be 'silverman', 'scott', or a positive finite number")

    if n < 2:
        return {
            "n": n,
            "dropped_nonfinite": dropped,
            "quartiles": quartiles,
            "mean": mean_val,
            "bandwidth": 0.0,
            "bandwidth_method": "degenerate",
            "degenerate": True,
            "degenerate_reason": "insufficient_samples",
            "low_sample": True,
            "grid": [vmin],
            "density": [1.0],
            "max_density": 0.0,
        }

    if math.isclose(vmin, vmax, rel_tol=0.0, abs_tol=1e-12):
        return {
            "n": n,
            "dropped_nonfinite": dropped,
            "quartiles": quartiles,
            "mean": mean_val,
            "bandwidth": 0.0,
            "bandwidth_method": "degenerate",
            "degenerate": True,
            "degenerate_reason": "constant",
            "low_sample": n < 5,
            "grid": [vmin],
            "density": [1.0],
            "max_density": 0.0,
        }

    if explicit_bw is not None:
        bw = explicit_bw
        bw_method = "fixed"
    elif bandwidth == "scott":
        bw, bw_method = _scott_bandwidth(arr)
    else:
        bw, bw_method = _silverman_bandwidth(arr, q25, q75)

    grid = np.linspace(vmin, vmax, max(17, int(grid_points)), dtype=np.float64)
    pdf = _evaluate_gaussian_kde(arr, grid, bw)
    max_pdf = float(np.max(pdf))
    if not math.isfinite(max_pdf) or max_pdf <= 0.0:
        return {
            "n": n,
            "dropped_nonfinite": dropped,
            "quartiles": quartiles,
            "mean": mean_val,
            "bandwidth": bw,
            "bandwidth_method": bw_method,
            "degenerate": True,
            "degenerate_reason": "zero_density",
            "low_sample": n < 5,
            "grid": [median],
            "density": [1.0],
            "max_density": 0.0,
        }

    norm_density = (pdf / max_pdf).tolist()
    return {
        "n": n,
        "dropped_nonfinite": dropped,
        "quartiles": quartiles,
        "mean": mean_val,
        "bandwidth": float(bw),
        "bandwidth_method": bw_method,
        "degenerate": False,
        "degenerate_reason": None,
        "low_sample": n < 5,
        "grid": grid.tolist(),
        "density": norm_density,
        "max_density": max_pdf,
    }


def format_tick(value: float) -> str:
    """Format an axis tick value concisely without negative zero or noisy exponents."""
    v = 0.0 if abs(value) < 1e-12 else float(value)
    av = abs(v)
    if av >= 1e6:
        return f"{v / 1e6:.3g}M"
    if av >= 1e4:
        return f"{v / 1e3:.3g}k"
    return f"{v:.3g}"


def format_x_tick(value: float) -> str:
    """Format an x-axis tick value preserving 4-digit years and concise decimals."""
    v = 0.0 if abs(value) < 1e-12 else float(value)
    av = abs(v)
    if av >= 1e6:
        return f"{v / 1e6:.3g}M"
    if av >= 1e5:
        return f"{v / 1e3:.3g}k"
    return f"{v:.5g}"


def estimate_text_mm(text: str, pt: float = 6.8) -> float:
    """Estimate printed text width in millimetres for layout collision prevention."""
    scale = pt / 6.8
    total = 0.0
    for ch in str(text):
        if ord(ch) > 127:
            total += 2.35 * scale
        elif ch in "ilI.,:;|! ":
            total += 0.72 * scale
        else:
            total += 1.28 * scale
    return total
