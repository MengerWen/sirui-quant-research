"""旧实验复用核对接受正式引擎的一行 DataFrame，并保留位与缺失差异。"""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("reuse_probe", Path(__file__).parents[1] / "probe_sse_visibility_reuse.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.mark.parametrize("as_frame", [False, True])
@pytest.mark.parametrize("columns", [["first", "second"], ("first", "second")])
def test_same_stock_row_and_missing_state(as_frame, columns):
    row = dict(first=1.118, second=np.nan)
    actual = pd.DataFrame([row]) if as_frame else row
    result = probe.compare_row(actual, pd.Series(row), columns)
    assert result["all_equal"]
    assert result["missing_changes"] == 0


def test_float_bit_and_missing_changes_are_reported_separately():
    result = probe.compare_row(pd.DataFrame([dict(first=1.118, second=0.)]),
                              pd.Series(dict(first=1.1179999999999999, second=np.nan)),
                              ["first", "second"])
    assert not result["all_equal"]
    assert result["mismatched_columns"] == ["first", "second"]
    assert result["missing_changes"] == 1
    assert result["max_absolute_error"] > 0


def test_single_stock_comparison_rejects_multiple_rows():
    with pytest.raises(ValueError, match="只有一行"):
        probe.compare_row(pd.DataFrame([dict(first=1.), dict(first=1.)]), pd.Series(dict(first=1.)), ["first"])
