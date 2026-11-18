from collections import Counter
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from probe_intraday_r05_flow import sum_bin, trade_bins


def test_event_clock_and_unknown_are_preserved():
    clocks = pd.to_datetime(['2026-07-13 09:34', '2026-07-13 09:35', '2026-07-13 09:36'])
    raw = pd.DataFrame(dict(data_time=pd.to_datetime(
        ['2026-07-13 09:34:59', '2026-07-13 09:35:00', '2026-07-13 09:35:01']),
        side=['B', 'S', None], qty=[200, 300, 100], channel_no=[1]*3,
        seq=[1, 2, 3], bid_id=[100, 100, 100], ask_id=[30, 30, 31]))
    raw['received_time'] = raw.data_time + pd.Timedelta(minutes=5)
    audit = Counter(side_values=Counter())
    bins = trade_bins(raw, clocks, audit).to_dict(orient='index')
    assert bins[0]['sum', 'B'] == 200
    assert bins[1]['sum', 'S'] == 300
    assert audit['received_later_60s'] == 3
    result = sum_bin({'000001': -1}, {'000001': bins}, {'000001': [10., 10., 9.]}, 1)
    assert result['same_shares'] == 300 and result['unknown_shares'] == 100
    assert result['signed_share_all'] == .75 and result['signed_share_known'] == 1.
