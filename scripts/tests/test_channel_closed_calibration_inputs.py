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
