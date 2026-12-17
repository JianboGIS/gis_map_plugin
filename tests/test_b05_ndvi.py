"""Small independent numeric cases. No satellite download is needed for unit tests."""
from pathlib import Path
import runpy

import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1] / "examples" / "090" / "ndvi"
EXAMPLE = runpy.run_path(str(ROOT / "run.py"))


def test_dn_offsets_quality_mask_and_zero_denominator():
    red = np.array([2000, 4000, 0, 500, 2000, 2000, 2000], dtype="uint16")
    nir = np.array([4000, 2000, 2000, 1500, 5000, 5000, 2000], dtype="uint16")
    scl = np.array([4, 5, 4, 4, 3, 9, 6])
    got = EXAMPLE["reference"](red, nir, scl)
    np.testing.assert_allclose(got, [0.5, -0.5, np.nan, np.nan, np.nan, np.nan, 0])


def test_tamper_rejected_before_qgis_or_output(tmp_path):
    (tmp_path / "jun_red.npy").write_bytes(b"different")
    with pytest.raises(ValueError, match="Unexpected input hash"):
        EXAMPLE["verify"](tmp_path)
