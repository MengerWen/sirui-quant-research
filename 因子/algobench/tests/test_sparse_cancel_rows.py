from dataclasses import fields

import numpy as np
import pandas as pd
import pytest

from algobench.formal_cancel_primitives import build_cancel_primitives, score_cancel_primitives


@pytest.mark.parametrize("count", [0, 1, 127, 128, 500])
@pytest.mark.parametrize("step", [1, 7, 1000])
@pytest.mark.parametrize("quantity_dtype", ["float64", "int64", "Float64"])
def test_sparse_cancel_rows_preserve_all_primitive_arrays_and_scores(count, step, quantity_dtype):
    day = pd.Timestamp("2024-01-02 09:30:00")
    frame = pd.DataFrame(dict(submit_qty=np.full(count, 1000.), cancelled_qty=np.zeros(count),
        submit_seq=np.arange(count)*4+1, submit_ts=day+pd.to_timedelta(np.arange(count), unit="s"),
        trade_events=[[] for _ in range(count)], cancel_events=[[] for _ in range(count)]))
    for row in range(step-1, count, step):
        frame.at[row, "cancel_events"] = [dict(seq=row*4+3, ts=day+pd.Timedelta(seconds=row+.2),
            qty=100., remaining_before=900.)]
        frame.at[row, "trade_events"] = [dict(seq=row*4+2, ts=day+pd.Timedelta(seconds=row+.1),
            qty=100., remaining_after=900.)]
        frame.at[row, "cancelled_qty"] = 100.
    if count > 20:
        for row, cancels, trades in ((0, [], None), (2, None, []), (3, (), ()), (4, [], []),
                (5, [], [None]), (6, "missing", [])):
            frame.at[row, "cancel_events"], frame.at[row, "trade_events"] = cancels, trades
        frame.at[4, "cancelled_qty"] = 10.
        frame.at[8, "submit_qty"] = np.nan
    frame["cancelled_qty"] = frame.cancelled_qty.astype(quantity_dtype)
    frame.index = np.zeros(count, dtype=np.int64)
    reference = frame.copy()
    reference["cancelled_qty"] = reference.cancelled_qty.astype(object)
    expected = build_cancel_primitives(reference)
    actual = build_cancel_primitives(frame)
    for field in fields(expected):
        a, b = getattr(actual, field.name), getattr(expected, field.name)
        if isinstance(a, np.ndarray):
            assert a.dtype == b.dtype
            np.testing.assert_array_equal(a, b)
            if a.dtype.kind == "f":
                np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))
        else:
            assert a == b
    for kind in ("urgency", "fast", "fleeting", "post_fill"):
        kwargs = dict(theta_wall=2., theta_events=10., p=1.3, kind=kind)
        np.testing.assert_array_equal(score_cancel_primitives(actual, **kwargs).view(np.uint64),
            score_cancel_primitives(expected, **kwargs).view(np.uint64))
