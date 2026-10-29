from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench.formal_sse_pair_dispatch import sse_pair_workload


def value(submit,cancel):
    return SimpleNamespace(lifecycle=pd.DataFrame({'submit_ts':pd.to_datetime(submit)}),
        event_prestate=pd.DataFrame({'event_leg':['cancel']*len(cancel),'ts':pd.to_datetime(cancel)}))


def test_workload_reuses_inclusive_symmetric_time_window_and_retains_repeated_cancels():
    day=pd.Timestamp('2026-06-30 09:30:00')
    submitted=[day,day+pd.Timedelta(seconds=3.11),day+pd.Timedelta(seconds=6.22,nanoseconds=1)]
    cancels=[day+pd.Timedelta(seconds=3.11)]*2
    assert sse_pair_workload(value(submitted,cancels))==4
    assert sse_pair_workload(value(list(reversed(submitted)),cancels))==4


def test_workload_preserves_empty_axis_and_rejects_missing_clocks():
    assert sse_pair_workload(value([],[]))==0
    with pytest.raises(ValueError,match='complete'):
        sse_pair_workload(value([pd.NaT],[]))
