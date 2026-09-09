import numpy as np
import pytest
from algobench.cancel_phase_prescreen import (
    Orders, compact_blocks, draw_weights, measure_orders, explicit_sample_bank,
    anchor_statistics, anchor_geometry, shape_statistics, block_layout,
)


def sample_orders():
    return Orders(np.array([0, 1000, 12000, 145000, 160000, 290000, 299000]),
        np.array([0, 1, 0, 1, 0, 1, 0]),
        np.array([1000, 1500, 1510, 2990, 3500, 4010, 1200, 5100, 1010]),
        np.array([0, 0, 1, 1, 2, 2, 3, 4, 5]))


@pytest.mark.parametrize('seconds', [5, 10, 20])
def test_compact_bootstrap_matches_explicit_order_copies(seconds):
    orders = sample_orders()
    result = measure_orders(orders, code='000001', repeats=8)
    weights, _ = draw_weights('000001', seconds, repeats=8)
    for direction in ('total', 'buy', 'sell'):
        for rep, w in enumerate(weights):
            expected = explicit_sample_bank(orders, seconds, w, direction)
            np.testing.assert_allclose(result['samples'][seconds, direction][rep, :24], expected,
                                       atol=1e-12, rtol=1e-12, equal_nan=True)


def test_three_directions_counts_and_histograms_conserve():
    orders = sample_orders()
    result = measure_orders(orders, code='x', repeats=4)
    np.testing.assert_array_equal(result['histograms']['total'],
        result['histograms']['buy'] + result['histograms']['sell'])
    for block in result['blocks'].values():
        assert block['count'].sum() == 7
        assert block['hist'].sum() == 9
    assert result['time_comparison']['total', 'last10s']['eligible_orders'] == 2
    assert not np.allclose(result['point']['total'][:24],
        (result['point']['buy'][:24] + result['point']['sell'][:24]) / 2, equal_nan=True)


def test_sampling_preserves_exposure_and_is_independent_of_completion_order():
    for seconds in (5, 10, 20):
        layout = block_layout(seconds)
        a, singles = draw_weights('000002', seconds)
        draw_weights('000001', seconds)
        b, _ = draw_weights('000002', seconds)
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(a @ layout[:, 3], np.full(128, 300000))
        assert np.all(a[:, singles] == 1)
        for lo, hi, _, _ in layout:
            assert not (lo < 145000 < hi or lo < 290000 < hi)


def test_boundary_and_flat_background_use_observed_widths():
    values, meta = anchor_statistics(np.ones(900, dtype=np.int64))
    np.testing.assert_allclose(values['excess_area'], 0)
    assert meta[0]['center_width_ms'] == 20
    assert meta[0]['background_width_ms'] == 50
    cm, bm, _ = anchor_geometry()
    assert not np.any(cm * bm)
    hist = np.zeros(900, dtype=np.int64); hist[0] = 10
    values, _ = anchor_statistics(hist)
    assert values['excess_area'][0, 0] == 1
    assert shape_statistics(hist)[0]['shape_status'] == 'partially_observed'


def test_fixed_anchor_does_not_follow_shifted_peak_and_retains_negative_area():
    hist = np.zeros(900, dtype=np.int64); hist[101] = 20
    centered, _ = anchor_statistics(hist)
    hist[:] = 0; hist[108] = 20
    moved, _ = anchor_statistics(hist)
    assert centered['excess_area'][0, 4] > 0
    assert moved['excess_area'][0, 4] < 0
    shape = next(r for r in shape_statistics(hist) if r['anchor_ms'] == 2000)
    assert shape['peak_offset_ms'] == 80


def test_empty_and_single_event_support_remain_explicit():
    empty = Orders(*(np.array([], dtype=np.int64) for _ in range(4)))
    result = measure_orders(empty, code='empty', repeats=4)
    assert np.isnan(result['point']['total']).all()
    assert not result['support'][10, 'total']['estimable']
    one = Orders(np.array([0]), np.array([0]), np.array([1000]), np.array([0]))
    assert np.isnan(measure_orders(one, code='one', repeats=4)['point']['total'][:24]).all()


def test_cutoff_rejects_unobservable_cancellation():
    with pytest.raises(ValueError, match='cutoff'):
        Orders(np.array([299000]), np.array([0]), np.array([1000]), np.array([0]))


def test_lifecycle_projection_matches_all_formal_directions():
    from test_cancel_phase_panel import events, DAY
    from algobench.cancel_phase_panel import canonicalize_phase_events, compute_phase_from_lifecycle
    from algobench.event_windows import split_event_windows
    from algobench.formal_lifecycle import build_cancel_phase_lifecycle
    from algobench.cancel_phase_prescreen import orders_from_lifecycle
    raw=events(); raw.loc[1,'side']='S'
    block=canonicalize_phase_events(raw,day=DAY)
    lifecycle=build_cancel_phase_lifecycle(split_event_windows(block))
    orders=orders_from_lifecycle(lifecycle,block.frame,day=DAY)
    result=measure_orders(orders,code='000001',repeats=4)
    for direction in ('total','buy','sell'):
        values,diag,_=compute_phase_from_lifecycle(lifecycle,block.frame,direction=direction)
        np.testing.assert_allclose(result['point'][direction][:24],list(values.values()),atol=1e-12,rtol=1e-12,equal_nan=True)
        assert result['histograms'][direction].sum()==diag['cancel_events']


def test_quote_grid_expiry_boundary_and_future_invariance():
    from algobench.cancel_phase_prescreen_market import quote_statistics
    ts=np.arange(300,dtype=np.int64)*10**9
    v=np.tile([10000,100,9990,10020,200,10030],(300,1))
    row,mid,mask=quote_statistics(ts,np.arange(300),v,start_ns=0)
    assert row['rv']==0 and row['quote_valid_seconds']==300 and mask.all()
    assert row['depth_imbalance']==pytest.approx(-1/3)
    shifted=v.copy(); shifted[:,[0,3]]+=np.arange(300)[:,None]
    row,mid,_=quote_statistics(ts,np.arange(300),shifted,start_ns=0)
    assert row['rv_squared']==pytest.approx(np.sum(np.diff(np.log(mid))**2))
    actual=quote_statistics(np.r_[ts,300*10**9],np.arange(301),np.vstack([shifted,[1,1,1,100000,1,1]]),start_ns=0)[0]
    assert actual==row
    expired=quote_statistics(np.array([0]),np.array([1]),v[:1],start_ns=0)[0]
    assert expired['quote_valid_seconds']==1 and np.isnan(expired['rv'])


def test_quote_same_timestamp_last_sequence_and_invalid_intervals():
    from algobench.cancel_phase_prescreen_market import quote_statistics
    ts=np.array([0,0,500_000_000,1_000_000_000])
    v=np.array([[100,2,90,102,2,110],[100,2,90,104,6,110],
                [106,2,90,104,6,110],[100,2,90,104,6,110]])
    row,mid,valid=quote_statistics(ts,np.array([1,2,3,4]),v,start_ns=0)
    assert mid[0]==102 and row['quote_valid_seconds']==1.5
    assert valid.sum()==2
