from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames
from test_open5m_replay_rejections import terminal_source
from snapshot.query_plan import QueryPlan, RawCodeFrames
from snapshot.scheduler import CodeDayInput
from snapshot.replay.inputs import iter_channel_closed_inputs, replay_plan_for_input
from algobench.replay_options import ReplayOptions, validate_replay_plan
from run_open5m_kernel_calibration_szse_history import build_calibration_event_block, input_frames_identity


def source_items():
    source = terminal_source()
    source[0].loc[source[0].order_id.eq(10), 'ord_type'] = 'M'
    source[0].loc[source[0].order_id.eq(10), 'price'] = 0.
    witness = frames([(4, 40, 'B', 100, 9.9, 'L', '09:34:59.950')])
    for frame in witness:
        frame['code'] = '000002'
    return [RawCodeFrames('2026-06-30', code, *tables) for code, tables in
        (('000001', source), ('000002', witness))]


@pytest.mark.parametrize('project', [False, True])
def test_projected_native_plan_preserves_order_records_classification_and_source_identity(monkeypatch, project):
    import snapshot.query_plan as gateway
    from algobench.replay_options import CUTOFF_REPLAY
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *args, **kwargs:iter(source_items()))
    query = QueryPlan.for_research('2026-06-30', ['000001', '000002'],
        tables=('order', 'trade', 'cancel'), data_time_upper_bound='2026-06-30 09:35:00')
    raw = list(iter_channel_closed_inputs(query))[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel,
        channel_closure_evidence=raw.channel_closure_evidence)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    options = ReplayOptions(CUTOFF_REPLAY, True)
    reference = replay_plan_for_input(block, item, replay_options=options)
    actual = replay_plan_for_input(block, item, replay_options=options, project_source_tables=project)
    assert set(actual.orders) == set(reference.orders)
    for name in ('classifications', 'orders'):
        observed = pd.DataFrame([row._asdict() for row in getattr(actual, name).values()])
        expected = pd.DataFrame([row._asdict() for row in getattr(reference, name).values()])
        pd.testing.assert_frame_equal(observed, expected.loc[:,observed.columns], check_exact=True)
    for name in ('diagnostics', 'market_prices', 'closure_proofs', 'closure_diagnostics',
            'source_identity', 'source_day', 'cutoff_exclusive', 'terminal_price_proofs'):
        assert getattr(actual, name) == getattr(reference, name)


def test_complete_day_loader_delivers_bounded_proof_to_real_calibration_plan(monkeypatch):
    import snapshot.query_plan as gateway
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: iter(source_items()))
    plan = QueryPlan.for_research('2026-06-30', ['000001', '000002'],
        tables=('order', 'trade', 'cancel'), data_time_upper_bound='2026-06-30 09:35:00')
    sources = list(iter_channel_closed_inputs(plan))
    item = CodeDayInput(sources[0].date, sources[0].code, sources[0].order, sources[0].trade, sources[0].cancel,
        channel_closure_evidence=sources[0].channel_closure_evidence)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    actual = replay_plan_for_input(block, item)
    validate_replay_plan(ReplayOptions.corrected(), actual, events=block.frame)
    assert actual.closure_diagnostics['terminal_closed'] == 1
    assert sum(len(rows) for rows in item.channel_closure_evidence.channels.values()) <= 2
    absent = CodeDayInput(item.date, item.code, item.order, item.trade, item.cancel)
    assert input_frames_identity(absent) != input_frames_identity(item)


def test_channel_loader_requires_exclusive_cutoff_before_reading(monkeypatch):
    import snapshot.query_plan as gateway
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: pytest.fail('不应取数'))
    plan = QueryPlan.for_research('2026-06-30', ['000001'], tables=('order', 'trade', 'cancel'))
    with pytest.raises(ValueError, match='cutoff|截止'):
        list(iter_channel_closed_inputs(plan))


def test_structural_loader_delivers_certified_medium_heavy_stock_before_date_end(monkeypatch):
    import numpy as np
    import snapshot.query_plan as gateway
    import run_open5m_real_data_calibration as runner
    from dataclasses import replace
    items = source_items()
    orders = items[0].order.iloc[np.zeros(500_001, dtype=np.int64)].reset_index(drop=True)
    orders['seq'] = np.arange(100, 500_101, dtype=np.int64)
    orders['order_id'] = orders['seq']
    heavy = replace(items[0], order=orders, trade=items[0].trade.iloc[:0], cancel=items[0].cancel.iloc[:0])
    read = []
    def source(*args, **kwargs):
        for item in [heavy, items[1]]:
            read.append(item.code)
            yield item
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', source)
    monkeypatch.delenv('SIRUI_STRUCTURAL_CPU_SLOT_ROOT', raising=False)
    plan = QueryPlan.for_research('2026-06-30', ['000001', '000002'],
        tables=('order', 'trade', 'cancel'), data_time_upper_bound='2026-06-30 09:35:00')
    stream = runner.structural_streaming_loader(plan)
    first = next(stream)
    assert first.code == heavy.code
    assert read == [heavy.code]
    assert first.channel_closure_evidence is not None
    list(stream)


@pytest.mark.skipif(__import__('os').name != 'posix', reason='Linux跨日期共享槽准入')
def test_structural_two_date_pipeline_shares_extraction_and_bounds_combined_memory(monkeypatch, tmp_path):
    import run_open5m_selected_date_calibration as selected
    resources = dict(compute_workers=12, parser_threads_per_stream=4,
        compute_workers_after_extraction=16, extract_workers=1, worker_internal_threads=1,
        compute_queue_depth=32, materialized_day_limit=2,
        streaming_memory_bytes_per_input_row=2048, streaming_memory_budget_bytes=64*1024**3)
    config = {'structural_calibration': {'feature_scope_identity': {'scope': 'test'}, 'resource': resources}}
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_ROOT', str(tmp_path))
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '16')
    with pytest.raises(ValueError, match='shared CPU'):
        selected.validate_collection_resources(config, 2)
    monkeypatch.setenv('SIRUI_STRUCTURAL_DAY_MEMORY_BUDGET_BYTES', str(32*1024**3))
    selected.validate_collection_resources(config, 2)
    resources['compute_workers_after_extraction'] = 17
    with pytest.raises(ValueError, match='shared CPU'):
        selected.validate_collection_resources(config, 2)


@pytest.mark.parametrize('change_after_delivery', [False, True])
def test_observed_native_witness_closes_stock_before_full_read_and_is_verified_at_end(monkeypatch, change_after_delivery):
    import snapshot.query_plan as gateway
    import snapshot.replay.inputs as inputs
    from dataclasses import replace
    items = source_items()
    items[1].order.loc[:, 'seq'] = 20
    last_tables = tuple(frame.copy() for frame in (items[1].order, items[1].trade, items[1].cancel))
    for frame in last_tables:
        frame.loc[:, 'code'] = '000003'
        frame.loc[:, 'seq'] = 10
    items.append(RawCodeFrames('2026-06-30', '000003', *last_tables))
    read = []

    def source(*args, **kwargs):
        for item in items:
            read.append(item.code)
            yield item

    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', source)
    monkeypatch.setattr(inputs, '_EARLY_CHANNEL_BATCH', 2)
    plan = QueryPlan.for_research('2026-06-30', [row.code for row in items], tables=('order', 'trade', 'cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    stream = iter_channel_closed_inputs(plan, overlap_preparation=True, early_row_limit=500_000,
        early_witness_policy='observed')
    assert next(stream).code == '000002'
    early = next(stream)
    assert early.code == '000001' and read == ['000001', '000002']
    block = build_calibration_event_block(early.order, early.trade, early.cancel,
        date=early.date, code=early.code, include_preopen_context=True)
    actual = replay_plan_for_input(block, early)
    validate_replay_plan(ReplayOptions.corrected(), actual, events=block.frame)
    if change_after_delivery:
        items[1].order.loc[:, 'seq'] = 21
        with pytest.raises(ValueError, match='witness differs'):
            list(stream)
    else:
        list(stream)
        complete = list(iter_channel_closed_inputs(plan))
        full = replay_plan_for_input(block, replace(early,
            channel_closure_evidence=complete[0].channel_closure_evidence))
        assert actual.classifications == full.classifications
        assert actual.closure_proofs[10] == 20 and full.closure_proofs[10] == 10
        assert actual.closure_diagnostics['terminal_closed'] == full.closure_diagnostics['terminal_closed']


@pytest.mark.parametrize('change_after_delivery', [False, True])
def test_fully_executed_terminal_order_is_delivered_with_complete_quantity_qualification(monkeypatch, change_after_delivery):
    import snapshot.query_plan as gateway
    from dataclasses import replace
    items = source_items()
    items[0].order.loc[items[0].order.order_id.eq(10), 'qty'] = 100
    read = []

    def source(*args, **kwargs):
        for item in items:
            read.append(item.code)
            yield item

    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', source)
    plan = QueryPlan.for_research('2026-06-30', [row.code for row in items], tables=('order', 'trade', 'cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    stream = iter_channel_closed_inputs(plan, overlap_preparation=True, early_row_limit=500_000,
        early_witness_policy='observed')
    early = next(stream)
    assert early.code == '000001' and read == ['000001']
    assert not early.channel_closure_evidence.channels
    block = build_calibration_event_block(early.order, early.trade, early.cancel,
        date=early.date, code=early.code, include_preopen_context=True)
    actual = replay_plan_for_input(block, early)
    validate_replay_plan(ReplayOptions.corrected(), actual, events=block.frame)
    if change_after_delivery:
        items[0].order.loc[items[0].order.order_id.eq(10), 'qty'] = 101
        with pytest.raises(ValueError, match='qualification differs'):
            list(stream)
    else:
        list(stream)
        complete = list(iter_channel_closed_inputs(plan))
        full = replay_plan_for_input(block, replace(early,
            channel_closure_evidence=complete[0].channel_closure_evidence))
        assert actual.classifications == full.classifications
        assert actual.closure_diagnostics['terminal_closed'] == full.closure_diagnostics['terminal_closed'] == 0


def test_channel_loader_keeps_unclosed_stock_and_rejects_future_source(monkeypatch):
    import snapshot.query_plan as gateway
    plan = QueryPlan.for_research('2026-06-30', ['000001', '000002'],
        tables=('order', 'trade', 'cancel'), data_time_upper_bound='2026-06-30 09:35:00')
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: iter(source_items()[:1]))
    raw = list(iter_channel_closed_inputs(plan))[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel,
        channel_closure_evidence=raw.channel_closure_evidence)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions.corrected(), replay_plan_for_input(block, item))
    items = source_items()
    items[1].order['data_time'] = pd.Timestamp('2026-06-30 09:35:00')
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: iter(items))
    with pytest.raises(ValueError, match='exclusive cutoff'):
        list(iter_channel_closed_inputs(plan))


def test_preopen_timestamp_cannot_certify_a_later_native_terminal_block(monkeypatch):
    import snapshot.query_plan as gateway
    items = source_items()
    items[1].order['data_time'] = pd.Timestamp('2026-06-30 09:29:59.999')
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: iter(items))
    plan = QueryPlan.for_research('2026-06-30', ['000001', '000002'], tables=('order','trade','cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    raw = list(iter_channel_closed_inputs(plan))[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel,
        channel_closure_evidence=raw.channel_closure_evidence)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    with pytest.raises(ValueError, match='closure'):
        validate_replay_plan(ReplayOptions.corrected(), replay_plan_for_input(block, item))


def test_input_evidence_cannot_extend_the_calibration_cutoff():
    from snapshot.replay.szse import ChannelClosureEvidence
    items = source_items()
    items[1].order['data_time'] = pd.Timestamp('2026-06-30 09:35:00')
    tables = [pd.concat([getattr(item, name) for item in items]) for name in ('order', 'trade', 'cancel')]
    later = ChannelClosureEvidence.from_tables(*tables, cutoff='2026-06-30 09:36:00')
    raw = items[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel, channel_closure_evidence=later)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    with pytest.raises(ValueError, match='cutoff'):
        replay_plan_for_input(block, item)


def test_calibration_input_requires_an_explicit_closure_start():
    from snapshot.replay.szse import ChannelClosureEvidence
    items = source_items()
    tables = [pd.concat([getattr(item, name) for item in items]) for name in ('order','trade','cancel')]
    evidence = ChannelClosureEvidence.from_tables(*tables)
    raw = items[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel, channel_closure_evidence=evidence)
    block = build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    with pytest.raises(ValueError, match='窗口起点'):
        replay_plan_for_input(block, item)


def test_scheduler_passes_channel_evidence_to_the_real_consumer(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from snapshot.scheduler import DailyScheduler, SchedulerSettings, ConsumerOutput
    import snapshot.query_plan as gateway
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', lambda *a, **kw: iter(source_items()))
    plan = QueryPlan.for_research('2026-06-30', ['000001', '000002'], tables=('order', 'trade', 'cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    scheduler = DailyScheduler(SchedulerSettings.from_env(extract_workers=1, compute_workers=1,
        compute_queue_depth=1, parser_threads_per_stream=1, materialized_day_limit=1),
        streaming_loader=iter_channel_closed_inputs, compute_executor_factory=ThreadPoolExecutor)
    seen = []
    def consume(item):
        block = build_calibration_event_block(item.order, item.trade, item.cancel,
            date=item.date, code=item.code, include_preopen_context=True)
        actual = replay_plan_for_input(block, item)
        validate_replay_plan(ReplayOptions.corrected(), actual, events=block.frame)
        seen.append(item.code)
        return ConsumerOutput()
    scheduler.register('closure_check', consume)
    result = scheduler.run([plan], manifest_path=tmp_path/'scheduler.jsonl')
    assert sorted(seen) == ['000001', '000002']
    assert all(row.status == 'done' for row in result.tasks)


def test_input_identity_binds_native_sequence_order_and_ignores_transport_index():
    from dataclasses import replace
    raw = source_items()[0]
    original = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel)
    reordered = original.order.iloc[::-1].copy()
    reordered.index = [100+i for i in range(len(reordered))]
    assert input_frames_identity(original) == input_frames_identity(replace(original, order=reordered))
    for column in ('qty', 'seq'):
        changed = original.order.copy()
        changed.loc[changed.index[0], column] += 1
        assert input_frames_identity(original) != input_frames_identity(replace(original, order=changed))


@pytest.mark.parametrize('after,memory,days,workers,accepted', [
    (None, 32, 1, 12, True), (16, 64, 1, 12, True),
    (None, 64, 1, 12, False), (16, 64, 2, 12, False),
    (16, 65, 1, 12, False), (16, 64, 1, 13, False),
    (12, 64, 1, 12, False)])
def test_calibration_memory_admission_requires_single_day_pure_phase(after, memory, days, workers, accepted):
    from types import SimpleNamespace
    from run_open5m_kernel_calibration_szse_history import validate_corrected_calibration_resources
    args = SimpleNamespace(candidate_retention='none', extract_workers=1, parser_threads=4,
        compute_workers=workers, materialized_day_limit=days, compute_memory_bytes_per_input_row=26000,
        compute_workers_after_extraction=after, compute_memory_budget_gib=memory, large_stock_shards=16)
    if accepted:
        validate_corrected_calibration_resources(args)
    else:
        with pytest.raises(ValueError):
            validate_corrected_calibration_resources(args)


@pytest.mark.parametrize('mode', ['regular', 'identical', 'quantity', 'cross_security',
    'mixed_kind', 'lower_bound', 'cutoff', 'other_day', 'invalid_time', 'wide_identity', 'empty_trade', 'mixed_dtype'])
def test_chunked_channel_evidence_matches_table_reference(mode):
    import numpy as np
    from snapshot.replay.szse import ChannelClosureEvidence
    from snapshot.replay.inputs import closure_evidence_identity
    items = source_items()
    tables = [pd.concat([getattr(item, name) for item in items], ignore_index=True)
              for name in ('order', 'trade', 'cancel')]
    start = '2026-06-30 09:30:00'
    if mode in ('identical', 'quantity', 'cross_security'):
        duplicate = tables[0].iloc[[0]].copy()
        if mode == 'quantity':duplicate['qty'] += 1
        if mode == 'cross_security':duplicate['code'] = '000002'
        tables[0] = pd.concat([tables[0], duplicate], ignore_index=True)
    elif mode == 'mixed_kind':
        row = tables[0].iloc[0]
        duplicate = {name: row[name] for name in tables[2].columns if name in row.index}
        duplicate['order_id'] = row.order_id
        tables[2] = pd.concat([tables[2], pd.DataFrame([duplicate])], ignore_index=True)
    elif mode == 'lower_bound':start = '2026-06-30 09:34:59.950'
    elif mode in ('cutoff', 'other_day', 'invalid_time'):
        tables[0].loc[0, 'data_time'] = ('2026-06-30 09:35:00' if mode == 'cutoff'
            else '2026-07-01 09:30:00' if mode == 'other_day' else pd.NaT)
    elif mode == 'wide_identity':
        for table in tables:
            for name in ('seq', 'bid_id', 'ask_id'):
                if name in table:table[name] += 2**53
    elif mode == 'empty_trade':tables[1] = tables[1].iloc[:0]
    groups = [[table.iloc[:1].copy(), table.iloc[1:].copy()] for table in tables]
    if mode == 'mixed_dtype':groups[0][0]['seq'] = groups[0][0]['seq'].astype(float)
    reference_tables = [pd.concat(group, ignore_index=True) for group in groups]
    options = dict(cutoff='2026-06-30 09:35:00', start=start)
    try:
        reference = ChannelClosureEvidence.from_tables(*reference_tables, **options)
    except (ValueError, TypeError) as error:
        with pytest.raises(type(error)) as caught:
            ChannelClosureEvidence.from_frame_groups(*groups, **options)
        assert str(caught.value) == str(error)
    else:
        actual = ChannelClosureEvidence.from_frame_groups(*groups, **options)
        assert list(actual.channels) == list(reference.channels)
        assert closure_evidence_identity(actual) == closure_evidence_identity(reference)
        assert actual.source_diagnostics == reference.source_diagnostics
        for channel, rows in reference.channels.items():
            np.testing.assert_array_equal(actual.channels[channel], rows)
            assert not actual.channels[channel].flags.writeable
            for end in rows[:, 0]:
                assert actual.successor(channel, end, 10) == reference.successor(channel, end, 10)


def test_unique_chunked_channel_evidence_uses_numeric_preparation(monkeypatch):
    from snapshot.replay.szse import ChannelClosureEvidence
    groups = [tuple(getattr(item, name) for item in source_items()) for name in ('order', 'trade', 'cancel')]
    monkeypatch.setattr(ChannelClosureEvidence, 'from_tables', lambda *args, **kwargs:
        pytest.fail('唯一身份应直接从原输入块生成数值证据'))
    result = ChannelClosureEvidence.from_frame_groups(*groups,
        cutoff='2026-06-30 09:35:00', start='2026-06-30 09:30:00')
    assert result.successor(1, 3, 10) == 4


@pytest.mark.parametrize('mixed_frames', [False, True])
def test_channel_partition_preserves_native_duplicates_boundaries_and_channel_order(mixed_frames):
    from snapshot.replay.szse import ChannelClosureEvidence
    from snapshot.replay.inputs import closure_evidence_identity
    items = source_items()
    tables = [pd.concat([getattr(item, name) for item in items], ignore_index=True)
        for name in ('order', 'trade', 'cancel')]
    for table in tables:
        table['channel_no'] = [7 if i % 2 else 9 for i in range(len(table))]
    groups = [[table.iloc[::2].copy(), table.iloc[1::2].copy()] for table in tables]
    if mixed_frames:
        groups = [[table.copy()] for table in tables]
    options = dict(cutoff='2026-06-30 09:35:00', start='2026-06-30 09:30:00')
    concatenated = [pd.concat(group, ignore_index=True) for group in groups]
    expected = ChannelClosureEvidence.from_tables(*concatenated, **options)
    actual = ChannelClosureEvidence.from_frame_groups(*groups, **options)
    assert list(actual.channels) == list(expected.channels)
    assert closure_evidence_identity(actual) == closure_evidence_identity(expected)
