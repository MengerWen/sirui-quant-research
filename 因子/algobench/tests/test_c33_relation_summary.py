from fractions import Fraction
from itertools import combinations
import numpy as np
import pytest


def test_market_kernel_preparation_uses_only_fixed_fixture():
    from algobench.c33_analysis import prepare_market_kernels
    from algobench.c33_contract import C33SummaryConfig
    result = prepare_market_kernels(C33SummaryConfig())
    assert result['scope'] == 'compilation_fixture' and result['fixture_orders'] == 4
    assert result['business_data_preloaded'] is False


@pytest.mark.parametrize('exact', [True, False])
@pytest.mark.parametrize('block_size', [1, 3, 100])
@pytest.mark.parametrize('sparse_limit', [-1., 24., np.inf])
def test_recurrence_blocks_match_full_enumeration(exact, block_size, sparse_limit):
    from algobench.c33_prepared import RelationUniverse
    from algobench.c33_recurrence import relation_count_layout, recurrence_relation_block
    rng = np.random.default_rng(8871)
    t = rng.choice([0, 90, 100, 101, 180, 60000, 60090, 120000], 60).astype(np.int64)
    stocks, sides = rng.integers(0, 4, 60), rng.integers(-1, 2, 60)
    x = rng.choice([100, 105, 110], 60).astype(np.int64 if exact else float)
    layout = relation_count_layout(t, stocks, sides, x, 5)
    for _, _, aa, bb in RelationUniverse(tuple('ABCDE')).blocks(block_size):
        integers, floating, eligible = recurrence_relation_block(t, sides, x, *layout, aa, bb, 100, 60000, exact, sparse_limit)
        for p, (a, b) in enumerate(zip(aa, bb)):
            hits = [[], [], []]
            for i in np.flatnonzero(stocks == a):
                for j in np.flatnonzero(stocks == b):
                    if not sides[i] or not sides[j] or abs(t[i] - t[j]) > 100:
                        continue
                    match = x[i] == x[j] if exact else Fraction(float(max(x[i], x[j]))) * 10000 <= Fraction(float(min(x[i], x[j]))) * 10500
                    if match:
                        d = int(sides[i] == -1) if sides[i] == sides[j] else 2
                        hits[d].append(max(t[i], t[j]))
            for d in range(3):
                anchors, masses = [], []
                for value in sorted(hits[d]):
                    if not anchors or value - anchors[-1] > 100:
                        anchors.append(value)
                        masses.append(0)
                    masses[-1] += 1
                minutes = len({v // 60000 for v in anchors})
                assert integers[p, d].tolist() == [len(hits[d]), len(anchors), minutes, max(masses, default=0), int(len(anchors) >= 2 and minutes >= 2)]
                if len(anchors) >= 2:
                    gaps = np.diff(anchors)
                    np.testing.assert_allclose(floating[p, d], [gaps.mean(), gaps.std(), gaps.std() / gaps.mean()], rtol=1e-12, atol=1e-9)
                else:
                    assert np.isnan(floating[p, d]).all()


def test_wave_missing_amount_and_gapped_online_statistics():
    from algobench.c33_wave_accel import full_market_wave_layout, wave_relation_block
    t = np.array([0, 100, 0, 1000, 1000, 5000, 5000])
    stock = np.array([0, 0, 1, 0, 1, 0, 1])
    side = np.ones(7, dtype=np.int64)
    qty = np.array([50, 50, 100, 200, 100, 400, 100])
    amounts = np.column_stack((qty * 1., qty * 2.))
    amounts[1, 0] = np.nan
    counts, quantities, scales = full_market_wave_layout(t, stock, side, qty, amounts, 3, 1000)
    assert np.isnan(scales[0, 0, 0, 1])
    assert scales[0, 0, 0, 0] == 100
    result, stats, eligible = wave_relation_block(scales, np.array([0, 0]), np.array([1, 2]))
    assert result[0, 0, 0].tolist() == [3, 1]
    values = np.log([1., 2., 4.])
    np.testing.assert_allclose(stats[0, 0, 0], [values.mean(), values.std(), np.abs(np.diff(values)).mean(), 2.5], atol=1e-12)
    assert result[0, 0, 1, 0] == 2
    assert not eligible[1].any()
    assert not result[1].any()
    cached = wave_relation_block(np.log(scales), np.array([0, 0]), np.array([1, 2]), True)
    for actual, expected in zip(cached, (result, stats, eligible)):
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def test_wave_logarithms_include_unit_and_fractional_scales():
    from algobench.c33_wave_accel import wave_relation_block
    scales = np.full((2, 2, 300, 3), np.nan)
    scales[0, :, :4, :] = np.array([.01, 1., .1, 100.])[None, :, None]
    scales[1, :, :4, :] = np.array([1., .5, 1., 10.])[None, :, None]
    aa, bb = np.array([0]), np.array([1])
    for actual, expected in zip(wave_relation_block(np.log(scales), aa, bb, True),
                                wave_relation_block(scales, aa, bb)):
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize('sparse_limit', [-1., 24., np.inf])
def test_fused_five_coordinate_recurrence_matches_separate_exact_reducers(sparse_limit):
    from algobench.c33_prepared import RelationUniverse
    from algobench.c33_recurrence import (fused_recurrence_layout, fused_recurrence_block,
                                         relation_count_layout, recurrence_relation_block)
    rng = np.random.default_rng(814)
    n, ns = 300, 6
    times = rng.choice([0, 100, 101, 60000, 120000, 299999], n).astype(np.int64)
    stocks, sides = rng.integers(0, ns - 1, n), rng.choice([-1, 0, 1], n)
    qty = rng.choice(np.array([100, 200, 2**53 + 1, 2**53 + 2]), n)
    coordinates = rng.choice([0., np.nan, .001, 100., 105., np.nextafter(105., np.inf)], (n, 4))
    coordinates[stocks == 0, 2] = np.nan
    layout = fused_recurrence_layout(times, stocks, sides, qty, coordinates, ns, 100, sparse_limit)
    for _, _, aa, bb in RelationUniverse(tuple('ABCDEF')).blocks(4):
        result = fused_recurrence_block(times, sides, qty, coordinates, layout, aa, bb, 100, 60000, sparse_limit)
        for k in range(5):
            values = qty if k == 0 else coordinates[:, k - 1]
            separate = recurrence_relation_block(times, sides, values, *relation_count_layout(times, stocks, sides, values, ns),
                                                  aa, bb, 100, 60000, k == 0, -1.)
            for actual, expected in zip(result, separate):
                np.testing.assert_allclose(actual[:, k], expected, rtol=1e-12, atol=1e-9)


def test_six_module_market_summary_preserves_zero_members_and_block_independence():
    import pandas as pd
    from algobench.c33_contract import C33SummaryConfig
    from algobench.c33_analysis import analyze_market_day
    t = [0, 10, 20, 60000, 60090, 120000]
    frame = pd.DataFrame(dict(date=['2026-04-01'] * 6, code=['A', 'B', 'A', 'A', 'B', 'B'],
        ts=pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(t, unit='ms'),
        channel_no=[1] * 6, order_id=np.arange(6), seq=np.arange(6), qty=[100, 100, 100, 200, 200, 300], side=['B'] * 6,
        q_volume_10s=[1.] * 6, q_opposite_depth5=[1.] * 6, amount_limit=[1000.] * 6, amount_mid=[1000.] * 6,
        spread_bps=[5.] * 6, volume_10000ms=[100.] * 6, history_10000ms=[10.] * 6))
    first = analyze_market_day(frame, C33SummaryConfig(), codes=['A', 'B', 'C'], block_size=1)
    second = analyze_market_day(frame, C33SummaryConfig(), codes=['C', 'B', 'A'], block_size=7, workers=2)
    assert set(first) == set(second)
    for key in first:
        pd.testing.assert_frame_equal(first[key], second[key])
    assert first['relation_coverage'].covered_pair_count.tolist() == [3] * 6
    coverage = first['stock_coverage']
    assert set(coverage.code) == {'A', 'B', 'C'}
    assert coverage.loc[coverage.code.eq('C'), 'participation_rate'].isna().all()
    q = first['quantity_summary']
    row = q.loc[q.qty.eq(100) & q.time_tolerance_ms.eq(20) & q.side_relation.eq('BB')].iloc[0]
    assert row.pair_count == 2 and row.participating_orders == 3
    assert sum(row[f'lag_bin_{i}_pairs'] for i in range(4)) == 2
