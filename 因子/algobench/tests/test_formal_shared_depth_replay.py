import gc
import weakref

import numpy as np
import pandas as pd
import pytest

from snapshot.scheduler import CodeDayInput
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.depth_match_panel import WINDOW, project_depth_match_events
from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY
from algobench.formal_shared_depth_replay import capture_depth_replay, consume_depth_replay
from test_depth_match_event_contract import book, event, DAY
from test_formal_calibration_active_groups import corrected_runtime


def source_events(case):
    if case == 'many_levels':
        rows = book()
        for level in range(4, 10):
            rows.append(event(level, f'09:29:58.{200+level:03d}', order_id=level,
                side='S', ord_type='L', price_tick=100+level, qty=100*level))
        rng = np.random.default_rng(17)
        ask, quantity, sequence = 2, 200, 10
        for index in range(24):
            oid = 100+2*index
            stamp = pd.Timestamp(f'{DAY} 09:30:00') + pd.Timedelta(milliseconds=500*index)
            rows.extend([event(sequence, str(stamp.time()), order_id=oid, side='B', ord_type='L',
                price_tick=101, qty=quantity), event(sequence+1, str((stamp+pd.Timedelta(milliseconds=1)).time()),
                'trade', bid_id=oid, ask_id=ask, price_tick=101, qty=quantity)])
            quantity = int(rng.choice([100, 199, 300, 10000]))
            rows.append(event(sequence+2, str((stamp+pd.Timedelta(milliseconds=2)).time()),
                order_id=oid+1, side='S', ord_type='L', price_tick=101, qty=quantity))
            ask, sequence = oid+1, sequence+3
        return pd.DataFrame(rows)
    if case == 'cutoff':
        return pd.DataFrame(book() + [event(4, '09:34:59.990', order_id=4,
            side='B', ord_type='L', price_tick=101, qty=200)])
    rows = book() + [event(4, '09:30:00', order_id=4, side='B',
        ord_type='M' if case == 'residual' else 'L', price_tick=0 if case == 'residual' else 101,
        qty=300 if case == 'residual' else 200),
        event(5, '09:30:00', 'trade', bid_id=4, ask_id=2, price_tick=101, qty=200),
        event(6, '09:30:00.010', order_id=6, side='B', ord_type='L', price_tick=99, qty=100)]
    return pd.DataFrame(rows)


def test_registered_depth_keeps_independent_failure_behavior():
    import time
    from snapshot.scheduler import DailyScheduler, SchedulerSettings, ResourceQuota, ConsumerOutput, _run_code_consumers
    from algobench.formal_shared_depth_replay import register_depth_after_main
    class Main:
        share_depth_replay = True
        def __call__(self, item):
            raise ValueError('main failure')
    scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota()))
    register_depth_after_main(scheduler, lambda item: ConsumerOutput(payload='independent depth'))
    scheduler.register('main', Main())
    scheduler.register('label', lambda item: ConsumerOutput(payload='label'), depends_on_success_of=('main',))
    item = CodeDayInput(DAY, '000001', pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
    outcome = _run_code_consumers(item, tuple(scheduler._consumers), time.time(), None, None)
    assert [(row.consumer, row.status) for row in outcome.records] == [
        ('main', 'failed'), ('depth24', 'done'), ('label', 'skipped_dependency_failed')]
    assert outcome.records[1].payload == 'independent depth'


def owner():
    return CodeDayInput(DAY, '000001', pd.DataFrame(), pd.DataFrame(), pd.DataFrame())


@pytest.mark.parametrize('case', ['filled', 'residual', 'cutoff', 'many_levels'])
@pytest.mark.parametrize('scalar_only', [False, True])
def test_main_native_scan_supplies_complete_depth_projection_without_second_replay(monkeypatch, case, scalar_only):
    import algobench.depth_match_panel as depth
    events = source_events(case)
    options = ReplayOptions(CUTOFF_REPLAY, True) if case == 'cutoff' else ReplayOptions.corrected()
    windows = split_event_windows(canonicalize_event_block(events, window_spec=WINDOW))
    kwargs = dict(top_n=5, replay_options=options)
    if scalar_only:
        kwargs['projected_columns'] = ('seq', 'event_pos', 'event_leg', 'action_order_id',
            'best_bid_tick_pre', 'best_ask_tick_pre')
    reference_main = build_event_prestate(windows, **kwargs)
    reference_depth = project_depth_match_events(events, canonical_ordered=True, replay_options=options)
    item = owner()
    with capture_depth_replay(item, options):
        shared_main = build_event_prestate(windows, **kwargs)
    pd.testing.assert_frame_equal(reference_main, shared_main, check_exact=True)
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.replay_options import temporal_quote_frame
    assert frame_exactness_identity(reference_main) == frame_exactness_identity(shared_main)
    pd.testing.assert_frame_equal(temporal_quote_frame(reference_main), temporal_quote_frame(shared_main), check_exact=True)
    shared = consume_depth_replay(item, options)
    assert shared is not None and consume_depth_replay(item, options) is None
    assert all(not array.flags.writeable for array in shared.axes)
    assert shared.retained_array_bytes > 0
    monkeypatch.setattr(depth, 'build_event_prestate_with_depth_accelerated',
        lambda *args, **kwargs: pytest.fail('the main native replay already supplies this stock'))
    actual = project_depth_match_events(events, canonical_ordered=True, replay_options=options, shared_replay=shared)
    assert shared.used
    assert actual.attrs['native_book_replays'] == 0 and actual.attrs['replay_plan_builds'] == 0
    pd.testing.assert_frame_equal(reference_depth, actual, check_exact=True)


def test_shared_replay_requires_same_owner_options_and_complete_event_arrays():
    import algobench.formal_shared_depth_replay as module
    events, item, options = source_events('filled'), owner(), ReplayOptions.corrected()
    windows = split_event_windows(canonicalize_event_block(events, window_spec=WINDOW))
    with capture_depth_replay(item, options):
        build_event_prestate(windows, top_n=5, replay_options=options)
    shared = consume_depth_replay(item, options)
    for column, value in [('qty', 201), ('price_tick', 100), ('order_id', 999), ('code', '000002')]:
        changed = events.copy()
        changed.loc[changed.index[-1], column] = value
        assert not shared.matches(changed, options)
    assert not shared.matches(events, ReplayOptions(CUTOFF_REPLAY, True))
    with capture_depth_replay(item, options):
        build_event_prestate(windows, top_n=5, replay_options=options)
    assert consume_depth_replay(owner(), options) is None
    with capture_depth_replay(item, options):
        build_event_prestate(windows, top_n=5, replay_options=options)
    reference = weakref.ref(item)
    del item
    gc.collect()
    assert reference() is None and module._saved is None


@pytest.mark.parametrize('scheduled', [False, True])
def test_complete_main_and_depth_consumers_share_the_same_native_stock_replay(corrected_runtime, tmp_path, monkeypatch, scheduled):
    import json
    from pathlib import Path
    from algobench.config import load_config
    from algobench.formal import panel
    from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_corrected344_manifest import OLD_REGISTRY, DEFAULT_SCOPE
    from algobench.formal_depth_source import DepthConsumer
    from snapshot.io import TABLE_COLUMNS
    from compare_production_pair_stock import frame_bit_comparison
    runtime, window = corrected_runtime
    path = tmp_path/'runtime.json'
    path.write_text(json.dumps(runtime), encoding='utf-8')
    catalog = PreregisterCatalog.from_path(OLD_REGISTRY, frozen_parameters_path=path,
        window_spec=window, feature_manifest_path=DEFAULT_SCOPE)
    config = EngineConfig(phase='score', window_spec=window, pair_scoring_mode='stream',
        train_artifact_mode='sufficient', event_replay_mode='fused', response_execution_mode='optimized',
        capture_exactness_evidence=True)
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(), config=config)
    monkeypatch.setattr(panel.FormalPanelConsumer, '_load_engine', lambda self: engine)
    rows = source_events('filled').rename(columns={'ts':'data_time'})
    rows['received_time'] = rows.data_time
    rows['price'] = rows.price_tick.astype(float)/100.
    inputs = []
    for table in ('order', 'trade', 'cancel'):
        frame = rows.loc[rows.etype.eq(table), list(TABLE_COLUMNS[table])].copy()
        inputs.append(frame)
    item = CodeDayInput(DAY, '000001', *inputs)
    cfg = load_config(Path(__file__).resolve().parents[3]/'因子/algobench/configs/formal_scoring_open5m_model328_v1.yaml')
    outputs = []
    for enabled in (False, True):
        consumer = panel.FormalPanelConsumer(cfg=cfg, output_root=tmp_path/str(enabled),
            phase='evaluation', train_artifact_mode='sufficient', pair_scoring_mode='stream',
            event_replay_mode='fused', response_execution_mode='optimized', share_depth_replay=enabled,
            capture_exactness_evidence=True, window_spec=window, replay_options=config.replay_options,
            derived_scratch_root=tmp_path/'derived', derived_run_id='shared' if enabled else 'reference')
        depth_consumer = DepthConsumer(replay_options=config.replay_options)
        if scheduled:
            import time
            from snapshot.scheduler import DailyScheduler, SchedulerSettings, ResourceQuota, _run_code_consumers
            from algobench.formal_shared_depth_replay import register_depth_after_main
            from algobench.formal_source_cpu import SourceCpuConsumer
            scheduler = DailyScheduler(SchedulerSettings(quota=ResourceQuota()))
            depth_consumer = SourceCpuConsumer(depth_consumer)
            if enabled:
                register_depth_after_main(scheduler, depth_consumer)
            else:
                scheduler.register('depth24', depth_consumer)
            scheduler.register('formal', SourceCpuConsumer(panel._DateFilteredConsumer(
                consumer, frozenset([DAY]))))
            outcome = _run_code_consumers(item, tuple(scheduler._consumers), time.time(), None, None)
            assert all(record.status == 'done' for record in outcome.records), outcome.records
            payloads = {record.consumer: record.payload for record in outcome.records}
            main, depth = payloads['formal'], payloads['depth24']
        else:
            main = consumer(item).payload
            depth = depth_consumer(item).payload
        outputs.append((main, depth))
    reference, shared = outputs
    assert frame_bit_comparison(reference[0]['row'], shared[0]['row'])['passed']
    assert reference[0]['factor_telemetry'] == shared[0]['factor_telemetry']
    assert reference[0]['exactness_evidence'] == shared[0]['exactness_evidence']
    assert frame_bit_comparison(pd.DataFrame([reference[1][0]]), pd.DataFrame([shared[1][0]]))['passed']
    assert reference[1][1] == shared[1][1]
    assert reference[1][2]['native_book_replays'] == 1
    assert shared[1][2]['shared_replay_reused']
    assert shared[1][2]['shared_replay_array_bytes'] > 0
    assert shared[1][2]['native_book_replays'] == shared[1][2]['replay_plan_builds'] == 0
