import numpy as np
import pandas as pd

from inspect_sse_bbo_working_set import interval_geometry


def test_interval_counts_include_both_endpoints_and_ignore_missing_submission():
    events = np.array([0, 1, 2, 7], dtype=np.int64) * 10**9
    orders = pd.DataFrame({'submit_ts':pd.to_datetime([2*10**9, 7*10**9, None])})
    result = interval_geometry(orders, events)
    assert result['potential_cells'] == 6
    assert result['maximum_order_cells'] == 3
    assert result['orders_with_submission'] == 2
    assert result['outside_interval_candidates_still_required']


def test_nonmonotonic_event_time_does_not_publish_an_invalid_cell_count():
    result = interval_geometry(pd.DataFrame({'submit_ts':pd.to_datetime([2])}), np.array([2, 1]))
    assert result == dict(monotonic_event_time=False, potential_cells=None)


def test_missing_submissions_have_zero_grid_cells():
    result = interval_geometry(pd.DataFrame({'submit_ts':[pd.NaT]}), np.array([], dtype=np.int64))
    assert result['potential_cells'] == result['maximum_order_cells'] == 0
