import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from algobench.c33_table_sink import C33TableSink, value_digest
from algobench.c33_analysis import analyze_day
from algobench.prescreen_runtime import sha256


def test_indexed_gap_lists_preserve_relation_identity_and_interval_counts():
    from algobench.c33_table_sink import pack_indexed_recurrence_gaps, pack_recurrence_gaps
    rng = np.random.default_rng(910)
    keys = np.column_stack((np.arange(21), rng.integers(0, 3, (21, 4))))
    entries = np.column_stack((rng.integers(0, 20, 200), np.arange(200), rng.integers(1, 10, 200)))
    def identifiers(rows):
        return {f'key_{i}': rows[:, i] for i in range(5)}
    expected = pack_recurrence_gaps(np.column_stack((keys[entries[:, 0]], entries[:, 1:])), identifiers, time_unit_ns=10_000_000)
    actual = pack_indexed_recurrence_gaps(keys, entries, identifiers, time_unit_ns=10_000_000)
    assert value_digest(actual.sort_by('key_0')) == value_digest(expected.sort_by('key_0'))
    empty = pack_indexed_recurrence_gaps(keys[:0], entries[:0], identifiers)
    assert len(empty) == 0 and empty.schema.field('gap_ns').type == pa.list_(pa.int64())


def test_stage_flush_persists_tail_and_allows_next_coordinate(tmp_path):
    sink = C33TableSink(tmp_path, publication_workers=2)
    frame = pd.DataFrame({'value': [1, 2, 3]})
    sink('support', frame)
    sink.flush_tables(('support',))
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / 'support.parquet'), frame)
    assert all(not shard.buffers and not shard.writers for shard in sink.shards.values())
    metrics = sink.timing_snapshot()['sink.durable_write']
    assert metrics['calls'] == 1 and metrics['bytes'] > 0 and metrics['pending_bytes'] == 0
    sink('support', frame)
    receipt = sink.close_and_verify()
    assert receipt['support']['rows'] == 6
    assert sink.timing_snapshot()['sink.durable_write']['calls'] == 2


def test_async_publication_releases_producer_and_waits_before_verification(tmp_path, monkeypatch):
    from threading import Event
    started, release = Event(), Event()
    original = type(tmp_path).write_bytes
    def delayed(path, payload):
        if path.suffix == '.parquet':
            started.set()
            assert release.wait(5)
        return original(path, payload)
    monkeypatch.setattr(type(tmp_path), 'write_bytes', delayed)
    sink = C33TableSink(tmp_path, row_group_size=1, part_bytes=1, publication_workers=2)
    try:
        sink('support', pd.DataFrame({'value': [1, 2]}))
        assert started.wait(2)
        assert not release.is_set()
        with pytest.raises(ValueError, match='verification'):
            _ = sink.verified_file_hashes
    finally:
        release.set()
        sink.close_and_verify()
    assert pd.read_parquet(tmp_path / 'support.parquet').value.tolist() == [1, 2]


def test_async_publication_failure_cannot_produce_verified_receipts(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError('storage unavailable')
    monkeypatch.setattr(type(tmp_path), 'write_bytes', fail)
    sink = C33TableSink(tmp_path, row_group_size=10, publication_workers=1)
    sink('support', pd.DataFrame({'value': [1, 2]}))
    with pytest.raises(OSError, match='storage unavailable'):
        sink.close_and_verify()
    with pytest.raises(ValueError, match='verification'):
        _ = sink.verified_file_hashes


def test_columnar_relation_display_matches_pandas_with_missing_profiles(tmp_path):
    frame = pd.DataFrame(dict(mechanism=['Q'] * 4, scale_definition=['qty'] * 4,
        scale_tolerance_bps=[0] * 4, time_tolerance_ms=[20] * 4, side_relation=['BB'] * 4,
        occurrence_count=[1, 2, 2, 3], pair_count=[1, 4, 5, 8],
        valid_anchor_amount_limit_count=[0, 1, 2, 3], valid_anchor_amount_mid_count=[0, 2, 2, 3],
        min_anchor_amount_limit_ratio=[np.nan, 1., 1., 1.], max_anchor_amount_limit_ratio=[np.nan, 1., 2., 1.],
        min_anchor_amount_mid_ratio=[np.nan, 1., 1., 1.], max_anchor_amount_mid_ratio=[np.nan, 1., 1., 2.]))
    a, b = C33TableSink(tmp_path / 'a'), C33TableSink(tmp_path / 'b')
    a('pair_recurrence', frame)
    b('pair_recurrence', pa.Table.from_pandas(frame, preserve_index=False))
    a.close_and_verify()
    b.close_and_verify()
    pd.testing.assert_frame_equal(a.display_tables()['T'], b.display_tables()['T'], check_dtype=False)
    display = b.display_tables()['T']
    assert display.relation_count.sum() == 4
    assert display.amount_limit_changed_relations.sum() == 1
    assert display.amount_mid_profiled_relations.sum() == 3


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


@pytest.mark.parametrize('publication_workers,local_spool', [(0, False), (2, False), (2, True)])
def test_streaming_six_modules_match_materialized_tables(tmp_path, publication_workers, local_spool):
    rows = []
    for t in (0, 20, 100, 101, 1000, 2000):
        for code, side, qty in [('000001', 'B', 100), ('000002', 'S', 100), ('000003', 'B', 200)]:
            rows.append(dict(date='2026-04-01', code=code, channel_no=1, order_id=len(rows), seq=len(rows),
                ts=pd.Timestamp('2026-04-01 09:30') + pd.Timedelta(t, unit='ms'), qty=qty, side=side,
                amount_limit=1000., amount_mid=1000., q_volume_1000ms=.1, q_depth_opponent_best_0ms=.2,
                spread_0ms=1., depth_0ms=10000., volume_1000ms=1000., rv_10s=np.nan, rv_60s=np.nan))
    frame = pd.DataFrame(rows)
    expected = analyze_day(frame)
    spool = tmp_path / 'local' if local_spool else None
    tmp_path = tmp_path / 'published'
    sink = C33TableSink(tmp_path, row_group_size=7, publication_workers=publication_workers, part_bytes=1, spool_root=spool)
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
    if spool is not None:
        assert not [p for p in spool.rglob('*') if p.is_file()]


def test_local_spool_is_preserved_when_publication_readback_fails(tmp_path, monkeypatch):
    import algobench.prescreen_runtime as runtime
    original = runtime.shutil.copyfile
    def corrupt(source, target):
        original(source, target)
        with target.open('ab') as stream:
            stream.write(b'corrupt')
    monkeypatch.setattr(runtime.shutil, 'copyfile', corrupt)
    spool = tmp_path / 'local'
    with C33TableSink(tmp_path / 'published', row_group_size=1, part_bytes=1,
                      publication_workers=2, spool_root=spool) as sink:
        sink('support', pd.DataFrame({'value': [1]}))
        with pytest.raises(ValueError, match='publication readback mismatch'):
            sink.close_and_verify()
    parts = [p for p in spool.rglob('*.parquet') if p.is_file()]
    assert len(parts) == 1
    assert pq.read_table(parts[0]).to_pydict() == {'value': [1]}


def test_local_spool_budget_rejects_an_oversized_part(tmp_path):
    with C33TableSink(tmp_path / 'published', row_group_size=1, part_bytes=1,
                      publication_workers=1, max_pending_bytes=1, spool_root=tmp_path / 'local') as sink:
        with pytest.raises(ValueError, match='spool byte budget'):
            sink('support', pd.DataFrame({'value': [1]}))
    assert not list((tmp_path / 'local').rglob('*.parquet'))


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


def test_publication_byte_budget_applies_backpressure_and_releases_memory(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    started, release, attempted = Event(), Event(), Event()
    original = type(tmp_path).write_bytes
    def delayed(path, payload):
        started.set()
        assert release.wait(5)
        return original(path, payload)
    monkeypatch.setattr(type(tmp_path), 'write_bytes', delayed)
    sink = C33TableSink(tmp_path, row_group_size=1, part_bytes=1, publication_workers=2, max_pending_bytes=1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            sink('support', pd.DataFrame({'value': [1]}))
            assert started.wait(2)
            def append():
                attempted.set()
                sink('support', pd.DataFrame({'value': [2]}))
            future = pool.submit(append)
            assert attempted.wait(2)
            with pytest.raises(TimeoutError):
                future.result(timeout=.1)
        finally:
            release.set()
        future.result()
    sink.close_and_verify()
    assert sink.publisher.pending_bytes == 0
    assert sink.publisher.peak_bytes == max(p.stat().st_size for p in sink.verified_file_hashes)


def test_slow_progress_does_not_block_native_producer(tmp_path):
    from threading import Event
    started, release = Event(), Event()
    def progress(rows):
        started.set()
        assert release.wait(5)
    sink = C33TableSink(tmp_path, on_progress=progress)
    sink.last_progress -= 11
    try:
        sink('support', pd.DataFrame({'value': [1]}))
        assert started.wait(2)
    finally:
        release.set()
        sink.close_and_verify()


def test_progress_storage_failure_is_reported(tmp_path):
    def progress(rows):
        raise OSError('progress storage unavailable')
    sink = C33TableSink(tmp_path, on_progress=progress)
    sink.last_progress -= 11
    sink('support', pd.DataFrame({'value': [1]}))
    with pytest.raises(OSError, match='progress storage unavailable'):
        sink.close_and_verify()
