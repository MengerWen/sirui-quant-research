"""相对误差保留零值、位差和缺失状态，防零尺度可复核。"""
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location("z_probe", Path(__file__).parents[1] / "run_sse_visibility_z_probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def test_relative_error_uses_original_day_median_scale_and_tracks_missing():
    summary = probe.error_summary([0., 2., 4., np.nan], [1., 3., np.nan, 0.])
    assert summary["scale"] == 2.
    assert summary["median"] == .5
    assert summary["missing_changes"] == 2
    assert summary["finite_to_missing"] == 1
    assert summary["original_missing_to_finite"] == 1


@pytest.mark.parametrize("original,expected,rule", [([0., 0., 2.], 2., "median_positive_abs_original"),
                                                   ([0., 0.], 1., "all_zero_scale_1")])
def test_zero_median_scale_has_explicit_fallback(original, expected, rule):
    summary = probe.error_summary(original, original)
    assert summary["scale"] == expected
    assert summary["scale_rule"] == rule
    assert summary["equal_fraction"] == 1
    assert summary["maximum"] == 0


def test_partial_comparison_retains_the_full_day_scale():
    summary = probe.error_summary([0., 2.], [1., 3.], scale_reference=[0., 2., 4., 6., 8.])
    assert summary["scale"] == 4.
    assert summary["maximum"] == .25
