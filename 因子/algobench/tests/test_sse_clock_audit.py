import numpy as np
import pandas as pd
import pytest
from algobench.sse_clock_audit import reference_integral, audit_event_distances, quote_grid_counts

DAY = '2026-06-30'


def test_reference_integral_crosses_segments_and_checks_window():
    np.testing.assert_array_equal(reference_integral([0, .5, 1, 1.5, 2], [10, 20]), [0, 5, 10, 20, 30])
    with pytest.raises(ValueError):
        reference_integral([2.1], [10, 20])


def test_distance_audit_preserves_message_units_and_causal_cutoff():
    t = pd.date_range(f'{DAY} 09:30:00', periods=3000, freq='100ms')
    raw = pd.DataFrame(dict(code='600000', channel_no=1, data_time=t, seq=np.arange(len(t))*2))
    ref = raw.assign(code='000001', seq=np.arange(len(t))*10)
    future = raw.iloc[-1:].assign(data_time=pd.Timestamp(f'{DAY} 09:35:00'), seq=-1)
    audit = audit_event_distances(pd.concat([raw, future]), ref, day=DAY, sample_per_channel=100)
    channel = audit['channels']['1']['groups']['full_window']
    assert channel['sequence_map']['ratio_quantiles']['p50'] == pytest.approx(1)
    assert channel['sequence_map']['weighted_ratio'] == pytest.approx(1)
    assert channel['old_right_endpoint']['weighted_ratio'] == pytest.approx(1)
    assert audit['acceptance']['passed']


def test_quote_grid_records_sentinels_and_alignment_failures():
    result = quote_grid_counts(pd.DataFrame({'price':[0, 100, 201, -1, np.nan]}))
    assert result == dict(rows=5, positive_prices=2, zero_prices=1, negative_prices=1,
                          missing_prices=1, alignment_failure_count=1)


def test_decimal_yuan_grid_uses_exact_decimal_conversion():
    result = quote_grid_counts(pd.DataFrame({'price':[12.33, 12.3301, 0]}), source_unit='yuan')
    assert result['alignment_failure_count'] == 1 and result['positive_prices'] == 2
