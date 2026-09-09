import numpy as np
import pandas as pd
import pytest

from algobench.c33_contract import summarize_quantity_pairs
from algobench.c33_quantity_accel import summarize_quantity_pairs_compiled


def canonical(frame):
    if frame.empty:
        return frame.reset_index(drop=True)
    measures = {'pair_count', 'participating_orders', 'stock_count', 'composition_share', 'order_count',
                'occurrence_count', 'minute_count', 'max_occurrence_pairs', 'mean_gap_ns', 'gap_count'}
    keys = [name for name in frame if name not in measures]
    result = frame.groupby(keys, dropna=False, sort=True, as_index=False).sum(numeric_only=True)
    return result.loc[:, frame.columns].reset_index(drop=True)


@pytest.mark.parametrize('workers', [1, 3])
@pytest.mark.parametrize('engine', ['pairs', 'windows'])
def test_native_partition_reduction_matches_all_reference_tables(workers, engine):
    rng = np.random.default_rng(74)
    size = 35
    offsets = rng.choice([0, 20_000_000, 20_000_001, 100_000_000, 1_000_000_000, 1_020_000_000, 2_000_000_000], size)
    frame = pd.DataFrame({'date': ['2026-04-01'] * size, 'code': rng.choice(['000001', '000002', '000003', '000004'], size),
        'channel_no': 1, 'order_id': np.arange(size), 'seq': np.arange(size),
        'ts': pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(offsets, unit='ns'),
        'qty': rng.choice([100, 137, 200], size), 'side': rng.choice(['B', 'S', '?'], size),
        'spread_0ms': rng.choice([1., 10., np.nan], size), 'depth_0ms': rng.choice([100., 10000.], size),
        'volume_1000ms': rng.choice([0., 200.], size), 'rv_10s': np.nan, 'rv_60s': 0.})
    expected = summarize_quantity_pairs(frame)
    actual = summarize_quantity_pairs_compiled(frame, workers=workers, engine=engine)
    assert actual['quality'] == expected['quality']
    for name in expected.keys() - {'quality'}:
        pd.testing.assert_frame_equal(canonical(actual[name]), canonical(expected[name]), check_dtype=False,
                                      check_exact=True, obj=name)


def test_window_prefilter_preserves_nanosecond_and_bitset_word_boundaries():
    offsets = [0, 20_000_000, 1_000_000_000, 63_990_000_000, 64_000_000_000,
               64_000_000_001, 127_000_000_000, 128_000_000_000, 299_999_999_999]
    rows = []
    for offset in offsets:
        for code, side in [('000001', 'B'), ('000002', 'S'), ('000003', 'B')]:
            rows.append(dict(date='2026-04-01', code=code, side=side, qty=100, channel_no=1,
                order_id=len(rows), seq=len(rows), ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(offset, unit='ns')))
    frame = pd.DataFrame(rows)
    expected = summarize_quantity_pairs(frame)
    actual = summarize_quantity_pairs_compiled(frame, engine='windows', workers=3)
    for name in expected.keys() - {'quality'}:
        pd.testing.assert_frame_equal(canonical(actual[name]), canonical(expected[name]), check_dtype=False, check_exact=True, obj=name)
