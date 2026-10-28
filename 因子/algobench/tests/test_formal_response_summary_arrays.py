import json

import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_consensus_audit import value_summary
from algobench.formal_response_audit import _response_factor_side_summary


def reference(frame, columns):
    numeric = frame[["factor_id", "side_code", *columns]]
    return [dict(factor_id=factor, side_code=int(side), order_count=len(rows),
        **{name: value_summary(rows[name]) for name in columns})
        for (factor, side), rows in numeric.groupby(["factor_id", "side_code"], sort=True, observed=True)
        if len(rows)]


@pytest.mark.parametrize("group_dtype", ["object", "string[python]", "string[pyarrow]", "category"])
@pytest.mark.parametrize("numeric_dtype", ["float64", "float32", "int64", "bool", "Float64", "int64[pyarrow]"])
@pytest.mark.parametrize("count", [0, 1, 250])
def test_grouped_summary_preserves_order_finite_population_and_float_bits(group_dtype, numeric_dtype, count):
    rng = np.random.default_rng(417)
    if numeric_dtype in ("int64", "int64[pyarrow]"):
        values = rng.integers(-15, 16, (count, 3))
        if count:
            values[0] = [np.iinfo(np.int64).min, np.iinfo(np.int64).max, 2**54+1]
    else:
        values = rng.normal(size=(count, 3))
        if count and numeric_dtype != "bool":
            values[0] = [-0., np.nan, np.inf]
            values[-1] = [0., -np.inf, np.nan]
    columns = ["score", "wall_seconds", "event_distance"]
    frame = pd.DataFrame(values, columns=columns).astype(numeric_dtype)
    frame["factor_id"] = pd.Series([None if row % 19 == 0 else "f"+str(row % 7)
        for row in range(count)], dtype=group_dtype)
    if group_dtype == "category":
        frame["factor_id"] = frame.factor_id.cat.set_categories(["f6", "f2", "f0", "f5", "f4", "f1", "f3", "unused"])
    frame["side_code"] = np.where(np.arange(count) % 2, -1, 1)
    frame.index = np.zeros(count, dtype=np.int64)
    expected = reference(frame, columns)
    actual = _response_factor_side_summary(frame, columns)
    assert json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def test_native_summary_reads_columns_without_copying_source_attributes():
    class Metadata:
        def __deepcopy__(self, memo):
            raise AssertionError("column summary copied unrelated source attributes")

    frame = pd.DataFrame(dict(factor_id=["f1", "f1", "f2"], side_code=[1, -1, 1],
        score=[-0., .5, 1.]))
    scores = frame.score.to_numpy()
    expected = reference(frame, ["score"])
    marker = Metadata()
    frame.attrs["metadata"] = marker
    assert json.dumps(_response_factor_side_summary(frame, ["score"]), sort_keys=True) == json.dumps(expected, sort_keys=True)
    assert frame.attrs["metadata"] is marker
    assert scores.view(np.uint64)[0] == np.float64(-0.).view(np.uint64)
