from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.replay_options import ReplayOptions
from algobench.formal_event_replay import build_formal_event_replay
from algobench.formal_panel import (FORMAL_L2_COLUMNS_BY_TABLE, prepare_formal_input,
                                   assert_formal_codes, _validate_l2_query_audit)
from algobench.exchange_observability import require_original_submissions, OriginalSubmissionUnavailable
from algobench.sse_clock import channel_rates, calibrate_clock_profiles, save_clock_profiles, load_clock_profiles, fetch_clock_profiles
from algobench.sse_order_flow import CONVENTION, ClockProfile, sse_to_szse_tables
from algobench.sse_reconstruction import is_sse_frame
from snapshot.events import build_event_stream
from snapshot.order_semantics import SEMANTICS_KEY, SSE_ADAPTED, is_adapted_frame
from snapshot.scheduler import CodeDayInput
from test_sse_order_flow import DAY, tables, book


def source():
    return tables(book() + [(6, '09:30:00', 10, 'B', 400, 10.)],
                  [(5, '09:30:00', 10, 2, 'B', 600, 10.)],
                  [(7, '09:30:02', 10, 'B', 100)])


def profile():
    return ClockProfile('09:30:00', 1., tuple(range(301)), tuple(range(301)), 1.)

def equity_index():
    from algobench.sse_channel_sequence import build_channel_index,EQUITY_CLOCK
    o,t,c=source()
    return build_channel_index(t,o,c,day=DAY,channel_no=5,clock=EQUITY_CLOCK)


def test_formal_schema_and_marker_survive_normalization_windows_and_serialization(tmp_path):
    out = sse_to_szse_tables(*source(), window_spec=WINDOW)
    for name in ('order', 'trade', 'cancel'):
        f = getattr(out, name)
        assert tuple(f.columns) == FORMAL_L2_COLUMNS_BY_TABLE[name]
        assert is_adapted_frame(f)
        for c in ('seq', 'channel_no', 'qty'):
            assert f[c].dtype == np.dtype('int64')
        assert f.code.dtype == pd.StringDtype()
        path = tmp_path/f'{name}.parquet'
        f.to_parquet(path)
        assert is_adapted_frame(pd.read_parquet(path))
    events = build_event_stream(out.order, out.trade, out.cancel)
    assert events.loc[events.evtype.eq('trade'), 'side'].eq('').all()
    block = canonicalize_event_block(events, window_spec=WINDOW)
    windows = split_event_windows(block)
    assert is_adapted_frame(block.frame) and is_adapted_frame(windows.context_events)
    assert is_adapted_frame(windows.evidence_events) and not is_sse_frame(block.frame)
    require_original_submissions(windows.context_events, windows.evidence_events)
    import pickle
    assert is_adapted_frame(pickle.loads(pickle.dumps(block)).frame)


@pytest.mark.parametrize('mode', ['legacy', 'fused'])
def test_adapted_replay_matches_szse_semantics_including_accelerated_paths(mode):
    out = sse_to_szse_tables(*source(), window_spec=WINDOW)
    events = build_event_stream(out.order, out.trade, out.cancel)
    reference = events.drop(columns=SEMANTICS_KEY).assign(code='000001')
    reference.attrs = {}
    actual = build_formal_event_replay(split_event_windows(canonicalize_event_block(events, window_spec=WINDOW)), mode=mode, replay_options=ReplayOptions())
    expected = build_formal_event_replay(split_event_windows(canonicalize_event_block(reference, window_spec=WINDOW)), mode=mode, replay_options=ReplayOptions())
    for key in ('event_prestate', 'lifecycle'):
        a, b = getattr(actual, key), getattr(expected, key)
        assert is_adapted_frame(a)
        pd.testing.assert_frame_equal(a.drop(columns='code'), b.drop(columns='code'), check_exact=True)


@pytest.mark.parametrize('mode', ['legacy', 'fused'])
def test_adapted_source_cannot_certify_the_default_native_contract(mode):
    out = sse_to_szse_tables(*source(), window_spec=WINDOW)
    windows = split_event_windows(canonicalize_event_block(
        build_event_stream(out.order, out.trade, out.cancel), window_spec=WINDOW))
    with pytest.raises(ValueError, match='cannot certify a native replay contract'):
        build_formal_event_replay(windows, mode=mode)


def test_native_sse_keeps_resting_semantics_and_adapter_requires_complete_markers():
    events = build_event_stream(*source())
    assert is_sse_frame(events)
    windows = split_event_windows(canonicalize_event_block(events, window_spec=WINDOW))
    pre = build_event_prestate(windows)
    assert pre.attrs['order_event_semantics'] == 'native_resting_add'
    with pytest.raises(OriginalSubmissionUnavailable):
        require_original_submissions(windows.context_events, windows.evidence_events)
    out = sse_to_szse_tables(*source(), window_spec=WINDOW)
    trade = out.trade.copy()
    trade.attrs = {}
    with pytest.raises(ValueError, match='all three'):
        build_event_stream(out.order, trade, out.cancel)


def test_formal_boundary_preserves_native_sse_and_szse_tables_exactly():
    item = CodeDayInput(DAY, '600000', *source())
    adapted, diagnostic = prepare_formal_input(item, window_spec=WINDOW, profiles={5:equity_index()})
    assert diagnostic['contract'] == 'sse-native-v2-public-v5' and adapted is item
    with pytest.raises(ValueError, match='SZSE'):
        prepare_formal_input(item, window_spec=WINDOW, profiles={})
    with pytest.raises(ValueError, match='Q_equity'):
        prepare_formal_input(item, window_spec=WINDOW, profiles={4:equity_index()})
    frames = [f.assign(code='000001') for f in source()]
    szse = CodeDayInput(DAY, '000001', *frames)
    unchanged, diagnostic = prepare_formal_input(szse, window_spec=WINDOW, profiles={5:equity_index()})
    assert unchanged is szse and diagnostic is None
    assert unchanged.order is szse.order and unchanged.trade is szse.trade and unchanged.cancel is szse.cancel
    assert assert_formal_codes(['600000'], label='formal', allow_sse=True) == ('600000',)


@pytest.mark.parametrize('mutation', ['mixed_source', 'wrong_day', 'clock_name_only', 'after_cutoff'])
def test_formal_adapted_input_requires_one_bound_channel_identity(mutation):
    from copy import deepcopy
    item = CodeDayInput(DAY, '600000', *source())
    out = sse_to_szse_tables(*source(), window_spec=WINDOW,
        clock='sse-reconstructed-seq-equity-v1', channel_index=equity_index())
    adapted = replace(item, order=out.order, trade=out.trade, cancel=out.cancel)
    frames = [getattr(adapted, name).copy() for name in ('order', 'trade', 'cancel')]
    for frame in frames:
        frame.attrs = deepcopy(frame.attrs)
    if mutation == 'mixed_source':
        frames[1].attrs['sse_clock_identity']['input_sha256'] = 'another-source'
    elif mutation == 'wrong_day':
        frames = [frame.assign(data_time=frame.data_time + pd.Timedelta(days=1)) for frame in frames]
    elif mutation == 'clock_name_only':
        for frame in frames:
            frame.attrs['sse_clock_identity'] = {'clock': 'sse-reconstructed-seq-equity-v1'}
    else:
        frames[1].loc[:, 'data_time'] = pd.Timestamp(DAY + ' 09:35:00')
    with pytest.raises(ValueError, match='legacy|identity|date|cutoff'):
        prepare_formal_input(replace(adapted, order=frames[0], trade=frames[1], cancel=frames[2]),
                             window_spec=WINDOW, profiles={})


def curve(channels):
    rows = []
    for channel, slopes in channels.items():
        seq = 1000
        rows.append((channel, pd.Timestamp(f'{DAY} 09:30:00'), seq))
        for i, slope in enumerate(slopes, 1):
            seq += slope
            rows.append((channel, pd.Timestamp(f'{DAY} 09:30:00')+pd.Timedelta(seconds=i), seq))
    return pd.DataFrame(rows, columns=['channel_no', 'data_time', 'seq'])


def test_clock_uses_sequence_gaps_and_separate_channel_and_time_scales(tmp_path):
    szse = curve({1:[100, 200, 100], 2:[100, 200, 100]})
    sse = curve({4:[10, 40, 20], 5:[50, 100, 100]})
    profiles, evidence = calibrate_clock_profiles(szse, sse, day=DAY)
    assert profiles[4].scales[:3] == (10., 5., 5.)
    assert profiles[5].scales[:3] == (2., 2., 1.)
    assert profiles[4].bucket_seconds == 1. and profiles[4].default != profiles[5].default
    assert evidence['target_channels'][4]['fallback_buckets'] == list(range(3,300))
    path = tmp_path/'clock.json'
    save_clock_profiles(path, profiles, evidence)
    assert load_clock_profiles(path, day=DAY) == profiles
    with pytest.raises(ValueError, match='schema/date'):
        load_clock_profiles(path, day='2026-06-29')


def test_clock_and_adapter_ignore_all_post_cutoff_payloads():
    before = curve({4:[10,20,30]})
    future = pd.DataFrame([dict(channel_no='invalid', seq='invalid', data_time=f'{DAY} 09:35:00')])
    a = channel_rates(before, day=DAY)
    b = channel_rates(pd.concat([before,future]), day=DAY)
    np.testing.assert_array_equal(a[4]['rates'], b[4]['rates'])
    auction = pd.DataFrame([dict(channel_no=4, seq=999999, data_time=f'{DAY} 09:29:58'),
                            dict(channel_no=4, seq=999998, data_time=f'{DAY} 09:29:59')])
    c = channel_rates(pd.concat([auction, before]), day=DAY)
    np.testing.assert_array_equal(a[4]['rates'], c[4]['rates'])
    order, trade, cancel = source()
    appended = pd.concat([order, order.iloc[:1].assign(seq='invalid', data_time=pd.Timestamp(f'{DAY} 09:35:00'), qty='invalid')])
    baseline = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    actual = sse_to_szse_tables(appended, trade, cancel, window_spec=WINDOW)
    for name in ('order','trade','cancel'):
        pd.testing.assert_frame_equal(getattr(baseline,name), getattr(actual,name), check_exact=True)


def test_reference_reader_uses_single_day_research_pages_and_minimal_fields(monkeypatch):
    plans = []
    def read(plan, **kwargs):
        plans.append(plan)
        assert kwargs['arrow_threads'] == 4
        assert plan.code_range_page_size == 80 and plan.table_parallelism == 1
        assert plan.data_time_upper_bound == f'{DAY} 09:35:00'
        assert all(c == ('seq','channel_no','code','data_time') for c in plan.columns_by_table.values())
        f = curve({4 if plan.codes[0].startswith('6') else 1:[10,20,30]})
        yield SimpleNamespace(order=f, trade=f.iloc[:0], cancel=f.iloc[:0])
    monkeypatch.setattr('snapshot.query_plan.iter_raw_day_by_code', read)
    profiles,_ = fetch_clock_profiles(DAY, reference_codes=['000001'], sse_codes=['600000'])
    assert profiles[4].scales[:3] == (1.,1.,1.) and len(plans) == 2


def test_structural_binding_rejects_szse_metadata_and_global_fallback_for_sse():
    from test_formal_structural_binding import _bundle
    from algobench.formal_structural_binding import resolve_stock_structural_scales, SSEStructuralCalibrationRequired
    binding = dict(bundle=_bundle())
    assert resolve_stock_structural_scales(binding,'000001')['depth_scale'] == 200.
    with pytest.raises(SSEStructuralCalibrationRequired, match='XSHG stock_metadata'):
        resolve_stock_structural_scales(binding,'600000')
    binding['bundle']['parameter_groups']['f85_depth_scale']['values']['stock_metadata']['600000'] = dict(exchange='XSHG',board='Main',liquidity='global')
    with pytest.raises(SSEStructuralCalibrationRequired, match='lambda_RV'):
        resolve_stock_structural_scales(binding,'600000')


def test_formal_universe_includes_sse_only_when_selected(tmp_path):
    from test_formal_reference import _write_reference_cache, _instrument, DAY1
    from algobench.formal_reference import load_formal_universe
    _write_reference_cache(tmp_path, instruments=[_instrument('000001'), _instrument('600000',exchange='XSHG')],
                           st_status=[dict(code='000001',date=DAY1,is_st=False),dict(code='600000',date=DAY1,is_st=True)])
    cfg = SimpleNamespace(output_root=tmp_path)
    assert load_formal_universe(cfg,[DAY1]).code.tolist() == ['000001']
    from algobench.anchors.sse_reference import build_reference, reference_root
    import json
    instrument = pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY1,name='浦发银行',exchange='XSHG',
        status='Active',board_type='MainBoard',special_type='',listed_date='1999-11-10',de_listed_date='')])
    sources={'instrument_daily':instrument,'daily_bar':pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY1,volume=1)]),
        'st_status':pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY1,is_st=1)]),
        'share_structure':pd.DataFrame([dict(order_book_id='600000.XSHG',date=DAY1,circulation_a=100)])}
    root=reference_root(cfg)
    build_reference(root,[DAY1],revision='test',reader=lambda table,**kwargs:sources[table])
    manifest=root/'manifest.json'
    document=json.loads(manifest.read_text());document['status']='accepted';manifest.write_text(json.dumps(document))
    both = load_formal_universe(cfg,[DAY1],exchanges=('XSHE','XSHG'))
    assert both.code.tolist() == ['000001','600000'] and both.iloc[1].is_st
    from algobench.formal_reference import load_formal_tradability,load_formal_turnover
    tradability=load_formal_tradability(cfg,start_date=DAY1,end_date=DAY1,exchanges=('XSHG',))
    assert tradability.code.tolist()==['600000'] and not tradability.iloc[0].is_suspended
    turnover=load_formal_turnover(cfg,start_date=DAY1,end_date=DAY1,exchanges=('XSHG',))
    assert turnover.code.tolist()==['600000'] and turnover.iloc[0].turnover_rate==.01


def test_paged_formal_query_audit_reports_actual_query_count():
    records = [SimpleNamespace(date=DAY,table=t,rows=3,code_count=1,query_count=4,
        data_time_upper_bound=f'{DAY} 09:35:00',table_parallelism=1) for t in ('order','trade','cancel')]
    audit = _validate_l2_query_audit(day=DAY,query_records=records,expected_codes=['000001'],
        available_codes=['000001'],no_evidence_codes=[],table_rows={t:3 for t in ('order','trade','cancel')},
        table_codes={t:{'000001'} for t in ('order','trade','cancel')},query_data_time_upper_bound=f'{DAY} 09:35:00')
    assert audit['l2_query_count'] == 12 and audit['l2_table_parallelism'] == 1


def test_empty_native_stock_day_keeps_source_tables():
    empty = [f.iloc[:0] for f in source()]
    item = CodeDayInput(DAY, '600000', *empty)
    actual, diagnostic = prepare_formal_input(item, window_spec=WINDOW, profiles={5:equity_index()})
    assert diagnostic == dict(contract='sse-native-v2-public-v5', source_rows=0)
    assert actual is item
    for name in ('order', 'trade', 'cancel'):
        assert getattr(actual, name).empty and not is_adapted_frame(getattr(actual, name))
        assert getattr(actual, name) is getattr(item, name)


def test_cached_quote_validation_checks_hash_and_subset_without_query(tmp_path):
    import hashlib
    import json
    from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations, _payload_hash
    from algobench.paths import formal_panel_telemetry_path, formal_panel_shard_path
    token = 'win_0930_0935'
    manifest = formal_panel_telemetry_path(tmp_path, DAY, window_token=token)
    manifest.parent.mkdir(parents=True)
    source = dict(status='passed', target_date=DAY, expected_stock_count=2, failures=[],
        schema_version='formal_quote_tick_daily_validation_v1', price_unit_semantics='normalized_quote_tick_v1')
    source['validation_hash'] = _payload_hash(source)
    pd.DataFrame(dict(date=[DAY,DAY],code=['000001','300750'])).to_parquet(
        formal_panel_shard_path(tmp_path, DAY, window_token=token))
    document = dict(quote_tick_daily_validation=source, expected_codes=['000001','300750'],
        panel_parquet_sha256=hashlib.sha256(formal_panel_shard_path(tmp_path, DAY, window_token=token).read_bytes()).hexdigest())
    manifest.write_text(json.dumps(document), encoding='utf-8')
    universe = pd.DataFrame(dict(date=[DAY],code=['000001']))
    payload = load_cached_quote_tick_validations(universe,[DAY],root=tmp_path,window_token=token)[DAY]
    assert payload['expected_stock_count'] == 1 and payload['validation_hash'] == _payload_hash(payload)
    assert payload['source_evidence']['source_expected_stock_count'] == 2
    with pytest.raises(ValueError, match='does not cover'):
        load_cached_quote_tick_validations(universe.assign(code='600000'),[DAY],root=tmp_path,window_token=token)
    source['status'] = 'failed'
    manifest.write_text(json.dumps(document), encoding='utf-8')
    with pytest.raises(ValueError, match='hash/date/status'):
        load_cached_quote_tick_validations(universe,[DAY],root=tmp_path,window_token=token)


@pytest.mark.skipif(__import__('importlib.util').util.find_spec('numba') is None, reason='accelerated replay requires numba')
def test_adapted_marker_enables_accelerated_prestate_and_native_sse_keeps_fallback():
    from algobench.event_prestate_accel import build_event_prestate_accelerated
    from algobench.event_prestate import EVENT_PRESTATE_COLUMNS
    out = sse_to_szse_tables(*source(), window_spec=WINDOW)
    events = canonicalize_event_block(build_event_stream(out.order,out.trade,out.cancel),window_spec=WINDOW).frame
    windows = split_event_windows(canonicalize_event_block(events,window_spec=WINDOW))
    result = build_event_prestate_accelerated(windows, events, top_n=5, trade_lookback_ms=250,
        event_prestate_columns=tuple(EVENT_PRESTATE_COLUMNS), replay_options=ReplayOptions())
    assert result is not None and is_adapted_frame(result)
    native = canonicalize_event_block(build_event_stream(*source()),window_spec=WINDOW)
    assert build_event_prestate_accelerated(split_event_windows(native),native.frame, top_n=5,
        trade_lookback_ms=250,event_prestate_columns=tuple(EVENT_PRESTATE_COLUMNS)) is None


@pytest.mark.skipif(__import__('importlib.util').util.find_spec('numba') is None, reason='full raw bank requires numba')
def test_adapted_sse_reaches_full_raw_bank_with_exchange_scoped_synthetic_parameters():
    from copy import deepcopy
    from pathlib import Path
    import yaml
    from test_formal_engine import _synthetic_events
    from test_formal_structural_binding import _bundle
    from algobench.formal_engine import FormalFactorEngine, EngineConfig, PreregisterCatalog
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_structural_binding import validate_structural_binding, overlay_structural_scales
    root = Path(__file__).resolve().parents[3]
    path = root / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'
    doc = yaml.safe_load(path.read_text(encoding='utf-8'))
    for values in doc['parameter_sets'].values():
        for key, value in list(values.items()):
            if value == 'pending_calibration':
                values[key] = 1.
        values.update(theta_wall_seconds=2., theta_events=100., theta_qty=1., theta_price=1.,
            theta_bbo_ticks=1., theta_marketability_ticks=1., c_depth_consumption=1.,
            c_quantity_reduction=1., c_level_span=1., c_queue_improvement=1.,
            theta_incident_strength=1., theta_chain_length=1., c_marketability_gain=1.,
            c_state_response_ratio=1., c_z=1.)
    bundle = deepcopy(_bundle())
    for group in bundle['parameter_groups'].values():
        group['calibrated_exchanges'] = ['XSHG']
    bundle['parameter_groups']['f85_depth_scale']['values']['stock_metadata']['600000'] = dict(
        exchange='XSHG', board='Main', liquidity='global')
    doc = overlay_structural_scales(doc, validate_structural_binding(bundle, benchmark_only=True))
    registry = load_count_proxy_registry(path)
    window = load_formal_evaluation_specs(root / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    engine = FormalFactorEngine(catalog=PreregisterCatalog.from_document(doc, count_proxy_registry=registry),
        scorer_registry=build_formal_scorer_registry(), config=EngineConfig(phase='score', window_spec=window,
        pair_scoring_mode='stream', event_replay_mode='fused', response_execution_mode='optimized',
        pair_candidate_window_seconds=3.11, response_lookback_seconds=3.11, replay_options=ReplayOptions()))
    events = _synthetic_events().assign(code='600000')
    events = events.loc[events.ts.lt(events.ts.iloc[0].normalize()+pd.Timedelta(hours=9, minutes=35))].copy()
    events[SEMANTICS_KEY] = SSE_ADAPTED
    events.attrs[SEMANTICS_KEY] = SSE_ADAPTED
    result = engine.run_stock_day(events, historical_baselines={})
    assert set(engine.formal_columns).issubset(result.row)
    assert len(engine.formal_columns) == 288
    unsupported = [c for c in result.row if c.startswith(('dm03_', 'dm04_', 'f91_'))]
    assert unsupported and result.row[unsupported].isna().all().all()
