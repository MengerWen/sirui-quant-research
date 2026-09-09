from __future__ import annotations

from itertools import combinations

import numpy as np
import pandas as pd
import pytest

from algobench.c33_contract import (
    C33Config, anchored_occurrences, iter_scale_pairs, prior_ratio_observations,
    summarize_quantity_pairs, validate_orders, wave_membership,
)


def orders(times=(0, 20_000_000, 100_000_000, 1_000_000_000)):
    n = len(times)
    return pd.DataFrame({
        'date': ['2026-04-01'] * n,
        'code': [f'{i % 3 + 1:06d}' for i in range(n)],
        'channel_no': [1] * n, 'order_id': np.arange(n), 'seq': np.arange(n),
        'ts': pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(times, unit='ns'),
        'qty': [100] * n, 'side': (['B', 'S', 'B', 'S'] * n)[:n],
    })


def test_config_requires_complete_contract():
    assert C33Config().modules == ('Q', 'T', 'L', 'A', 'W', 'R')
    with pytest.raises(ValueError):
        C33Config(time_tolerances_ms=(20,))


@pytest.mark.parametrize('delta', [20, 100, 1000])
@pytest.mark.parametrize('block_size', [1, 2, 100])
def test_scale_pairs_match_independent_integer_enumeration(delta, block_size):
    ts = np.array([0, 20_000_000, 20_000_001, 100_000_000, 1_000_000_000])
    stocks = np.array([0, 1, 2, 0, 1])
    values = np.array([100., 101., 102.5, 105., 110.])
    expected = {(i, j) for i, j in combinations(range(len(ts)), 2)
                if stocks[i] != stocks[j] and abs(int(ts[i]) - int(ts[j])) <= delta * 1_000_000
                and max(values[i], values[j]) * 100 <= min(values[i], values[j]) * 110}
    actual = {(int(i), int(j)) for a, b in iter_scale_pairs(
        ts, stocks, values, time_tolerance_ms=delta, tolerance_bps=1000,
        block_size=block_size) for i, j in zip(a, b)}
    assert actual == expected


def test_scale_boundary_and_invalid_coordinates():
    values = np.array([100., 101., np.nextafter(101., np.inf), 0., np.nan])
    pairs = {(int(i), int(j)) for a, b in iter_scale_pairs(
        np.zeros(5, dtype=np.int64), np.arange(5), values,
        time_tolerance_ms=20, tolerance_bps=100) for i, j in zip(a, b)}
    assert (0, 1) in pairs
    assert (0, 2) not in pairs
    assert all(i < 3 and j < 3 for i, j in pairs)


def test_quantity_direction_endpoint_participation_and_zero_rows():
    frame = orders((0, 0, 0, 2_000_000_000))
    frame.loc[3, 'qty'] = 137
    result = summarize_quantity_pairs(frame)
    q = result['qty_pairs_exact']
    for delta in (20, 100, 1000):
        counts = q[q.time_tolerance_ms.eq(delta)]
        assert counts.pair_count.sum() == 3
        assert counts.loc[counts.qty.eq(137), 'pair_count'].sum() == 0
        endpoints = result['stock_pair_incidence']
        endpoints = endpoints[endpoints.time_tolerance_ms.eq(delta)]
        assert endpoints.pair_count.sum() == 6
        bb = counts[counts.side_relation.eq('BB') & counts.qty.eq(100)]
        assert bb.participating_orders.sum() == 2
        bs = counts[counts.side_relation.eq('BS') & counts.qty.eq(100)]
        assert bs.participating_orders.sum() == 3


def test_unknown_side_keeps_base_quantity_inventory():
    frame = orders((0, 0))
    frame.loc[1, 'side'] = '?'
    result = summarize_quantity_pairs(frame)
    assert result['qty_pairs_exact'].pair_count.sum() == 0
    assert result['quantity_inventory'].order_count.sum() == 2


def test_duplicate_identity_and_noninteger_qty():
    frame = orders((0, 0))
    frame.loc[1, ['code', 'order_id']] = frame.loc[0, ['code', 'order_id']]
    with pytest.raises(ValueError, match='duplicate'):
        validate_orders(frame)
    frame = orders((0, 0))
    frame['qty'] = [1.5, 100.]
    valid, quality = validate_orders(frame)
    assert len(valid) == 1
    assert quality['invalid_qty'] == 1


def test_anchored_occurrences_do_not_extend_anchor():
    assert anchored_occurrences(np.array([0, 15, 25, 30, 50]), 20).tolist() == [0, 0, 1, 1, 2]


def test_wave_edges_and_independent_offset_grids():
    ts = np.array([0, 9_999_999, 10_000_000, 20_000_000, 299_999_999_999])
    assert wave_membership(ts, 20, 0).tolist() == [0, 0, 0, 1, 14999]
    assert wave_membership(ts, 20, 10).tolist() == [-1, -1, 0, 0, 14999]


def test_ratio_reference_only_uses_earlier_occurrences():
    result = prior_ratio_observations(np.array([2., 4., 8.]))
    assert np.isnan(result[0])
    assert result[1] == 2.
    assert result[2] == 3.


def test_empty_day_has_stable_schema():
    result = summarize_quantity_pairs(orders(()))
    assert {'qty_pairs_exact', 'stock_pair_incidence', 'pair_lag_bins'} <= set(result)
    assert 'pair_count' in result['qty_pairs_exact']


def test_quantity_order_counts_and_composition_use_the_reported_direction():
    import pandas as pd
    from algobench.c33_contract import summarize_quantity_pairs
    frame = pd.DataFrame(dict(date='2026-04-01', code=['000001', '000002', '000001', '000002', '000003'],
        seq=range(5), order_id=range(5), channel_no=1, ts=pd.Timestamp('2026-04-01 09:30'),
        qty=[100, 100, 200, 200, 100], side=['B', 'B', 'S', 'S', '?']))
    rows = summarize_quantity_pairs(frame)['qty_pairs_exact'].query('time_tolerance_ms == 20')
    buy = rows.query("qty == 100 and side_relation == 'BB'").iloc[0]
    sell = rows.query("qty == 200 and side_relation == 'SS'").iloc[0]
    assert buy.order_count == sell.order_count == 2
    assert buy.composition_share == sell.composition_share == 1.
