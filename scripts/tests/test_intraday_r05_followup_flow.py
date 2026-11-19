import numpy as np
import pandas as pd

import _bootstrap
import run_intraday_r05_followup_flow as flow
from run_intraday_r05_followup_flow import normalized_flow, sample_dates


def test_sample_is_deterministic_and_covers_each_development_month():
    dates = pd.bdate_range('2024-07-01', '2025-09-30').strftime('%Y-%m-%d')
    activity = pd.Series(np.linspace(.5, 1.5, len(dates)), index=dates)
    sample = sample_dates(dates, activity)
    assert sample == sample_dates(dates, activity)
    assert len(sample) == 30
    for _, group in pd.DataFrame(sample).groupby('month'):
        assert sorted(group.stratum) == ['high', 'low']
        assert group.loc[group.stratum.eq('low'), 'activity'].item() < group.loc[
            group.stratum.eq('high'), 'activity'].item()


def test_flow_keeps_zero_prints_distinct_from_unknown_direction():
    zero = normalized_flow({}, (1,), 1)
    unknown = normalized_flow({1: {('sum', 'unknown'): np.int64(99)}}, (1,), 1)
    short = normalized_flow({1: {('sum', 'S'): np.int64(75), ('sum', 'B'): np.int64(25)}}, (1,), -1)
    assert zero['volume'] == 0 and zero['signed_known'] is None
    assert unknown['volume'] == 99 and unknown['signed_known'] is None and unknown['signed_all'] is None
    assert short['signed_known'] == .5


def test_wire_audit_measures_target_and_non_target_bytes_on_identical_rows(monkeypatch):
    frame = pd.DataFrame(dict(horizon='morning', code=[f'{i:06d}' for i in range(20)], score=np.arange(20)))

    def trades(day, codes, clocks, *, page_size=flow.PAGE_SIZE):
        metrics = dict(read_rows=2 if page_size == 1 else 4, retained_rows=2,
                       bytes_read=100 if page_size == 1 else 270)
        return ({code: {} for code in codes}, {}, metrics)

    monkeypatch.setattr(flow, 'trades', trades)
    result = flow.wire_audit('2024-07-01', frame)
    assert result['codes'] == 2
    assert result['exact_target_wire_bytes'] == 100
    assert result['exact_non_target_wire_bytes'] == 170
