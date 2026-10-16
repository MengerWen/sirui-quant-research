"""零成交即撤须同时满足类型、成交关联和首撤的数量/时刻合同。"""
import importlib.util
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location("cached_inputs", Path(__file__).parents[1] / "audit_sse_visibility_cached_inputs.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_zero_fill_requires_no_trade_and_same_time_full_first_cancel():
    timestamp = pd.Timestamp("2026-06-30 09:30:01")
    order = pd.DataFrame(dict(order_id=range(1, 8), ord_type=[b"M", b"U", b"M", b"M", b"L", b"M", b"M"],
                              qty=[100]*7, data_time=[timestamp]*7))
    trade = pd.DataFrame(dict(bid_id=[3], ask_id=[99]))
    cancel = pd.DataFrame(dict(seq=range(8), order_id=[1, 2, 3, 4, 5, 6, 6, 7],
                               qty=[100, 100, 100, 90, 100, 10, 100, 100],
                               data_time=[timestamp]*7+[timestamp+pd.Timedelta(milliseconds=1)]))
    assert set(audit.zero_fill_ids(order, trade, cancel)) == {1, 2}


def test_zero_fill_without_trade_rows_is_still_observable_on_szse():
    timestamp = pd.Timestamp("2026-06-30 09:30:01")
    order = pd.DataFrame(dict(order_id=[1], ord_type=["U"], qty=[100], data_time=[timestamp]))
    trade = pd.DataFrame(dict(bid_id=pd.Series(dtype="int64"), ask_id=pd.Series(dtype="int64")))
    cancel = pd.DataFrame(dict(seq=[2], order_id=[1], qty=[100], data_time=[timestamp]))
    assert list(audit.zero_fill_ids(order, trade, cancel)) == [1]
