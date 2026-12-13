import math
import subprocess
from pathlib import Path

import pytest

from gismap_mcp.qgis_worker.color_spaces import mix_oklch, to_oklch
from gismap_mcp.qgis_worker.styling import (
    StylingError, _ordered_colors, interpolate_palette, normalize_opacity,
)
from gismap_mcp.utils.presets import load_presets


def test_oklch():
    assert to_oklch((255, 0, 0)) == pytest.approx((.627955, .257683, .510228), abs=1e-6)
    assert interpolate_palette(["#f00", "#00f"], 3, space="oklch") == [
        "#FF0000", "#B200B8", "#0000FF"]
    assert mix_oklch((.6, .1, math.radians(350)), (.6, .1, math.radians(10)), .5) == (
        pytest.approx(mix_oklch((.6, .1, 0), (.6, .1, 0), .5)))
    assert interpolate_palette(["#000", "#fff"], 3, space="oklch")[1] == "#636363"
    assert mix_oklch((.5, 0, 2), (.7, .2, 0), .5) == pytest.approx(
        mix_oklch((.6, .1, 0), (.6, .1, 0), .5))


@pytest.mark.parametrize("space", ["rgb", "cielab", "oklch"])
def test_semantics(space):
    library = load_presets()
    cycle = library.palette("phase_cycle")
    ramp = _ordered_colors(cycle, 7, space)
    assert ramp[0] == ramp[-1]
    assert len(set(_ordered_colors(cycle, 6, space, discrete=True))) == 6
    div = library.palette("brewer_rdbu")
    assert _ordered_colors(div, 5, space)[2] == div.colors[len(div.colors)//2].upper()
    with pytest.raises(StylingError):
        _ordered_colors(library.palette("okabe_ito"), 4, space)
    assert interpolate_palette(["#00FF0000", "#FFFF0000"], 3, space=space) == [
        "#00FF0000", "#80FF0000", "#FFFF0000"]


@pytest.mark.parametrize("value", [True, -1, 101, math.nan, math.inf])
def test_invalid(value):
    with pytest.raises(StylingError):
        normalize_opacity(value)
    with pytest.raises(StylingError):
        interpolate_palette(["#FFFFFFGG"], 2)


@pytest.mark.integration
def test_render(tmp_path):
    from gismap_mcp.qgis_env import find_qgis, QGISEnvironmentError

    try:
        installation = find_qgis()
    except QGISEnvironmentError as exc:
        pytest.skip(str(exc))
    src = Path(__file__).resolve().parents[1] / "src"
    env = installation.build_env(extra_pythonpath=[src])
    subprocess.run(
        [
            str(installation.python_executable),
            str(Path(__file__).with_name("test_p72_color_render.py").resolve()),
        ],
        cwd=tmp_path,
        env=env,
        check=True,
        timeout=90,
    )
