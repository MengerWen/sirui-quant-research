import numpy as np
import pandas as pd
import pytest

from algobench.c33_contract import summarize_quantity_pairs
from algobench.c33_quantity_accel import summarize_quantity_pairs_compiled


def canonical(frame):
    frame = frame.astype({name: object for name in frame.select_dtypes('category')})
    if frame.empty:
        return frame.reset_index(drop=True)
    measures = {'pair_count', 'participating_orders', 'stock_count', 'composition_share', 'order_count',
                'occurrence_count', 'minute_count', 'max_occurrence_pairs', 'mean_gap_ns', 'gap_count',
                'changed_occurrence_count', 'comparable_occurrence_count'}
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
    frame['amount_limit'] = rng.choice([1000., 2000., np.nan], size)
    frame['amount_mid'] = rng.choice([1500., 2500., 3000.], size)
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


def test_integer_layout_keeps_large_quantities_and_absent_direction_groups():
    from algobench.c33_prepared import prepare_c33
    from algobench.c33_contract import quantity_count_reference
    q = 2**53 + 1
    frame = pd.DataFrame(dict(date='2026-04-01', code=['000001', '000002', '000001', '000002'],
        channel_no=1, seq=np.arange(4), order_id=np.arange(4),
        ts=pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta([0, 20, 100, 120], unit='ms'),
        qty=[137, 137, q, q], side=['?', '?', 'B', 'B']))
    prepared = prepare_c33(frame)
    assert prepared.time_unit_ns == 10_000_000
    assert prepared.times.dtype == np.int32
    assert prepared.qty.tolist() == [137, 137, q, q]
    quantities, counts = quantity_count_reference(frame, prepared=prepared)
    assert quantities.tolist() == [137, q]
    np.testing.assert_array_equal(counts['BB'], [[0, 0, 0], [1, 1, 1]])
    np.testing.assert_array_equal(counts['SS'], np.zeros((2, 3), dtype=np.int64))
    expected = summarize_quantity_pairs(frame)
    actual = summarize_quantity_pairs_compiled(frame, prepared=prepared, engine='windows', workers=2)
    for name in expected.keys() - {'quality'}:
        pd.testing.assert_frame_equal(canonical(actual[name]), canonical(expected[name]), check_dtype=False, check_exact=True)


def test_small_native_flushes_keep_all_recurrence_and_gap_rows(tmp_path):
    from algobench.c33_table_sink import C33TableSink
    rows = []
    for stock in range(6):
        for tick in range(0, 700, 10):
            rows.append(dict(date='2026-04-01', code=f'{stock:06}', side='B' if tick % 20 else 'S',
                qty=100, seq=len(rows), order_id=len(rows), channel_no=1,
                ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(tick, unit='ms')))
    frame = pd.DataFrame(rows)
    expected = summarize_quantity_pairs_compiled(frame, engine='windows', workers=1)
    sink = C33TableSink(tmp_path, row_group_size=17)
    actual = summarize_quantity_pairs_compiled(frame, engine='windows', workers=3, table_sink=sink, buffer_rows=1)
    sink.close_and_verify()
    for name in ('pair_recurrence', 'recurrence_gaps'):
        saved = pd.read_parquet(tmp_path / f'{name}.parquet')[expected[name].columns]
        if name == 'recurrence_gaps':
            saved = saved.explode(['gap_ns', 'gap_count'], ignore_index=True).astype({'gap_ns': 'int64', 'gap_count': 'int64'})
        pd.testing.assert_frame_equal(canonical(saved), canonical(expected[name]), check_dtype=False, check_exact=True)
    assert 'pair_recurrence' not in actual
