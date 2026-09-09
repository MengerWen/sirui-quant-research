import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from algobench.c33_table_sink import C33TableSink, value_digest
from algobench.c33_analysis import analyze_day
from algobench.prescreen_runtime import sha256


def test_verified_hashes_require_completed_physical_readback(tmp_path):
    sink = C33TableSink(tmp_path, row_group_size=1, part_bytes=1)
    sink('support', pd.DataFrame({'value': [1, 2]}))
    with pytest.raises(ValueError, match='verification'):
        _ = sink.verified_file_hashes
    sink.close_and_verify()
    assert sink.verified_file_hashes == {p: sha256(p) for p in tmp_path.rglob('*.parquet') if p.is_file()}


def test_physical_readback_rejects_changed_persisted_part(tmp_path):
    sink = C33TableSink(tmp_path, row_group_size=1, part_bytes=1)
    sink('support', pd.DataFrame({'value': [1, 2]}))
    part = next((tmp_path / 'support.parquet').glob('*.parquet'))
    part.write_bytes(part.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='physical file readback mismatch'):
        sink.close_and_verify()
    with pytest.raises(ValueError, match='verification'):
        _ = sink.verified_file_hashes


def test_bounded_append_readback_preserves_values_and_null_positions(tmp_path):
    frame = pd.DataFrame({'text': ['a', None, '', '长文本', 'b'], 'integer': pd.array([1, None, 0, -1, 2], dtype='Int64'),
                          'float': [np.nan, 0., -0., 1.25, np.inf], 'boolean': pd.array([True, None, False, True, False], dtype='boolean')})
    sink = C33TableSink(tmp_path, row_group_size=2)
    sink('support', frame.iloc[:0])
    sink('support', frame.iloc[:3])
    sink('support', frame.iloc[3:])
    receipt = sink.close_and_verify()
    assert receipt['support']['rows'] == 5
    assert len(receipt['support']['row_groups']) == 3
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / 'support.parquet'), frame)
    changed = frame.copy()
    changed.loc[0, 'float'] = 0.
    assert value_digest(pa.Table.from_pandas(frame, preserve_index=False)) != value_digest(pa.Table.from_pandas(changed, preserve_index=False))


def test_streaming_six_modules_match_materialized_tables(tmp_path):
    rows = []
    for t in (0, 20, 100, 101, 1000, 2000):
        for code, side, qty in [('000001', 'B', 100), ('000002', 'S', 100), ('000003', 'B', 200)]:
            rows.append(dict(date='2026-04-01', code=code, channel_no=1, order_id=len(rows), seq=len(rows),
                ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(t, unit='ms'), qty=qty, side=side,
                amount_limit=1000., amount_mid=1000., q_volume_1000ms=.1, q_depth_opponent_best_0ms=.2,
                spread_0ms=1., depth_0ms=10000., volume_1000ms=1000., rv_10s=np.nan, rv_60s=np.nan))
    frame = pd.DataFrame(rows)
    expected = analyze_day(frame)
    sink = C33TableSink(tmp_path, row_group_size=7)
    actual = analyze_day(frame, table_sink=sink, workers=3)
    receipt = sink.close_and_verify()
    assert actual['quality'] == expected.pop('quality')
    assert set(receipt) == set(expected)
    for name, table in expected.items():
        saved = pd.read_parquet(tmp_path / f'{name}.parquet')
        if name == 'recurrence_gaps':
            saved = saved.explode(['gap_ns', 'gap_count'], ignore_index=True).astype({'gap_ns': 'int64', 'gap_count': 'int64'})
        saved = saved.astype({name: object for name in saved.select_dtypes('category')})
        columns = list(table.columns)
        a, b = [v.sort_values(columns).reset_index(drop=True) for v in (saved, table)]
        pd.testing.assert_frame_equal(a, b, check_dtype=False, check_exact=True, obj=name)
    assert set(sink.display_tables()) == set('QTLAWR')


def test_finalized_reference_is_readable_while_other_tables_continue(tmp_path):
    sink = C33TableSink(tmp_path)
    reference = pd.DataFrame({'qty': [100, 137], 'pair_count': [12, 0]})
    sink('reference', reference)
    sink.finish_table('reference')
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / 'reference.parquet'), reference)
    with pytest.raises(ValueError, match='finalized'):
        sink('reference', reference)
    sink('remaining', reference)
    assert set(sink.close_and_verify()) == {'reference', 'remaining'}


def test_nested_interval_values_have_stable_readback_and_detect_changed_counts(tmp_path):
    frame = pa.table({'relation': ['a', 'b', 'c'], 'gap_ns': pa.array([[10, 20], [], None], type=pa.list_(pa.int64())),
                      'gap_count': pa.array([[1, None], [], None], type=pa.list_(pa.int64()))})
    sink = C33TableSink(tmp_path, row_group_size=2)
    sink('nested', frame)
    sink.close_and_verify()
    assert value_digest(pq.read_table(tmp_path / 'nested.parquet')) == value_digest(frame)
    changed = frame.set_column(2, 'gap_count', pa.array([[2, None], [], None], type=pa.list_(pa.int64())))
    assert value_digest(changed) != value_digest(frame)


def test_concurrent_shards_preserve_nested_nulls_and_one_typed_empty_dataset(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(4)
    sink = C33TableSink(tmp_path, row_group_size=2, workers=4)
    def producer(slot):
        barrier.wait()
        frame = pa.table({'id': [slot * 3, slot * 3 + 1, slot * 3 + 2],
            'gaps': pa.array([[slot, None], [], None], type=pa.list_(pa.int64()))})
        sink('nested', frame)
        sink('empty', frame.slice(0, 0))
        sink('nested', frame.slice(0, 0))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(producer, range(4)))
    receipts = sink.close_and_verify()
    assert receipts['nested']['rows'] == 12
    assert len(list((tmp_path / 'nested.parquet').glob('*.parquet'))) == 4
    assert len(list((tmp_path / 'empty.parquet').glob('*.parquet'))) == 1
    actual = pq.read_table(tmp_path / 'nested.parquet').sort_by('id').to_pydict()
    assert actual == {'id': list(range(12)), 'gaps': sum(([[slot, None], [], None] for slot in range(4)), [])}
    assert pq.read_table(tmp_path / 'empty.parquet').schema.field('gaps').type == pa.list_(pa.int64())


def test_rotated_parts_are_readable_before_the_producer_finishes(tmp_path):
    sink = C33TableSink(tmp_path, row_group_size=3, part_bytes=1)
    sink('support', pd.DataFrame({'value': [1, 2, 3]}))
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / 'support.parquet'), pd.DataFrame({'value': [1, 2, 3]}))
    sink('support', pd.DataFrame({'value': [4, 5, 6]}))
    receipts = sink.close_and_verify()
    assert len({row['part'] for row in receipts['support']['row_groups']}) == 2
    assert pd.read_parquet(tmp_path / 'support.parquet').value.tolist() == [1, 2, 3, 4, 5, 6]
