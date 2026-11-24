from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.sse_reconstruction import reconstruct_sse_orders
from algobench.sse_public_adapter import FACT_COLUMNS, public_order_facts, build_public_input
from test_sse_reconstruction import residual, partial_level, event


def test_public_integer_axis_positions_preserve_large_ids_duplicates_empty_and_missing():
    from algobench.sse_public_adapter import _sequence_positions
    axis=np.array([2**53+1,2**53+3,2**53+9],dtype=np.int64)
    keys=axis[[2,0,2,1]]
    expected=pd.Series(np.arange(len(axis)),index=axis).reindex(keys).to_numpy(np.int64)
    np.testing.assert_array_equal(_sequence_positions(axis,keys),expected)
    assert _sequence_positions(axis,np.array([],dtype=np.int64)).dtype==np.dtype('int64')
    for missing in (axis[0]-1,axis[1]+1,axis[-1]+1):
        with pytest.raises(ValueError,match='absent'):
            _sequence_positions(axis,np.array([missing],dtype=np.int64))


@pytest.mark.parametrize('source',[residual,partial_level])
def test_certified_source_block_matches_generic_types_order_views_and_vendor_columns(source):
    from algobench.sse_public_adapter import _certified_source_block
    from algobench.event_windows import canonicalize_event_block
    replay=reconstruct_sse_orders(source(),window_spec=WINDOW)
    before=replay.events.copy(deep=True)
    block=_certified_source_block(replay,WINDOW)
    assert block is not None
    expected=canonicalize_event_block(replay.events,window_spec=WINDOW)
    pd.testing.assert_frame_equal(block.frame,expected.frame,check_exact=True)
    pd.testing.assert_frame_equal(before,replay.events,check_exact=True)
    for name in ('context_positions','evidence_positions','future_positions'):
        np.testing.assert_array_equal(getattr(block,name),getattr(expected,name))
    replay.events['ord_type']=replay.events.ord_type.astype('string')
    assert _certified_source_block(replay,WINDOW) is None


@pytest.mark.parametrize('projection',[{},dict(kernel_projection=True),dict(calibration_projection=True)])
def test_certified_source_reuse_keeps_public_input_and_post_state_exact(projection):
    from test_sse_order_flow import tables,book
    raw=tables(book()+[(6,'09:30:00',10,'B',400,10.)],[(5,'09:30:00',10,2,'B',600,10.)],[])
    reference,_=adapt_tables(raw,reuse_certified_source=False,**projection)
    actual,diagnostic=adapt_tables(raw,**projection)
    assert diagnostic['phases']['prestate']['certified_source_reused']
    for field in ('events','lifecycle','event_prestate'):
        a,b=(getattr(value,field).copy() for value in (reference,actual))
        a.attrs={};b.attrs={}
        pd.testing.assert_frame_equal(a,b,check_exact=True)
    if not projection.get('kernel_projection'):
        pd.testing.assert_frame_equal(reference.event_prestate.attrs['szse_post_state_frame'].frame,
            actual.event_prestate.attrs['szse_post_state_frame'].frame,check_exact=True)


@pytest.mark.parametrize('projection', ['kernel_projection', 'calibration_projection'])
def test_projected_prestate_reuses_only_native_add_order_slots(projection, monkeypatch):
    pytest.importorskip('numba')
    from algobench import event_prestate_accel
    from algobench.sse_phase import PhaseStatus
    from test_sse_order_flow import tables, book

    # Order 10 is born in the trade without a native add.
    raw = tables(book(), [(5, '09:30:00', 10, 2, 'B', 600, 10.)], [])
    options = {projection: True, 'phase': PhaseStatus(present=True)}
    actual, diagnostics = adapt_tables(raw, **options)
    assert diagnostics['phases']['prestate']['certified_order_slots_reused']
    scan = event_prestate_accel.scan_sse_order_ledger

    def discard_order_slots(events, *, capture_prestate_order_slots, **kwargs):
        assert capture_prestate_order_slots
        return scan(events, **kwargs)

    monkeypatch.setattr(event_prestate_accel, 'scan_sse_order_ledger', discard_order_slots)
    expected, _ = adapt_tables(raw, **options)
    for name in ('events', 'lifecycle', 'event_prestate'):
        pd.testing.assert_frame_equal(getattr(actual, name), getattr(expected, name), check_exact=True)
    if projection == 'calibration_projection':
        actual_post, expected_post = (value.event_prestate.attrs['szse_post_state_frame'].frame
                                      for value in (actual, expected))
        pd.testing.assert_frame_equal(actual_post, expected_post, check_exact=True)


@pytest.mark.parametrize('values',[[1,2],[pd.NA,1],[pd.NA,pd.NA],
    [2**53+17,2**63-1],[2**63-1,pd.NA]])
def test_projected_integer_arrays_keep_the_original_list_inference(values):
    from algobench.formal_lifecycle_accel import inferred_optional_int64
    integers=pd.array(values,dtype='Int64')
    actual=inferred_optional_int64(integers.to_numpy(dtype=np.int64,na_value=0),integers.isna())
    pd.testing.assert_series_equal(pd.Series(actual),pd.Series(list(integers)),check_exact=True)


@pytest.mark.parametrize('accelerated',[False,True])
def test_stock_post_quote_projection_keeps_residual_lifecycle_and_factor_inputs_exact(accelerated):
    from test_sse_order_flow import tables,book
    raw=tables(book()+[(6,'09:30:00',10,'B',400,10.)],[(5,'09:30:00',10,2,'B',600,10.)],[])
    expected,_=adapt_tables(raw,accelerated=accelerated)
    actual,_=adapt_tables(raw,accelerated=accelerated,post_quote_projection=True)
    for name in ('events','lifecycle','event_prestate'):
        left,right=(getattr(value,name).copy() for value in (expected,actual))
        left.attrs={};right.attrs={}
        pd.testing.assert_frame_equal(left,right,check_exact=True)
    left,right=(value.event_prestate.attrs['szse_post_state_frame'].frame for value in (expected,actual))
    pd.testing.assert_frame_equal(left.loc[:,right.columns],right,check_exact=True)
    assert len(right.columns)==12


@pytest.mark.parametrize('source', [residual, partial_level])
def test_public_facts_follow_certified_logical_orders(source):
    replay = reconstruct_sse_orders(source(), window_spec=WINDOW)
    facts = public_order_facts(replay)
    assert tuple(facts.columns) == FACT_COLUMNS
    for oid, order in replay.orders.items():
        fact = facts.loc[oid]
        assert fact.quantity == order.observed_qty
        assert fact.has_add == (order.native_add_seq is not None)
        assert fact.initial_quantity == sum(t[2] for t in order.initial_trades)
        assert fact.first_time == order.first_ts
        assert fact.initial_end_seq == order.episode_closed_seq
        assert fact.complete == (order.episode_closed_seq is not None)
        assert fact.removed_cancel_seq is None
    assert facts.loc[10, 'execution_price'] == 100000.


def test_pure_execution_and_cutoff_have_visible_price_quantity_and_time():
    source = residual().loc[lambda f: f.seq.le(5)]
    replay = reconstruct_sse_orders(source, window_spec=WINDOW)
    fact = public_order_facts(replay).loc[10]
    assert fact.quantity == fact.initial_quantity == 600
    assert not fact.has_add and np.isnan(fact.display_price)
    assert fact.execution_price == 100000.
    assert fact.first_time == pd.Timestamp('2026-06-30 09:30:00')
    assert fact.complete and fact.initial_end_seq == 5


def test_preopen_executions_do_not_supply_public_execution_price_or_time():
    source = pd.DataFrame([
        event(1, 'order', '09:20:00', order_id=1, side='B', ord_type='L', qty=100, price_tick=100000),
        event(2, 'order', '09:21:00', order_id=2, side='S', ord_type='L', qty=100, price_tick=100000),
        event(3, 'trade', '09:25:00', bid_id=1, ask_id=2, side='N', qty=100, price_tick=100000),
    ])
    facts = public_order_facts(reconstruct_sse_orders(source, window_spec=WINDOW))
    assert facts.execution_price.isna().all()
    assert facts.first_time.tolist() == [pd.Timestamp('2026-06-30 09:20:00'), pd.Timestamp('2026-06-30 09:21:00')]
    assert facts.quantity.tolist() == [100, 100]


def test_rolling_window_keeps_context_order_execution_price():
    from dataclasses import replace
    from datetime import time

    source = residual().loc[lambda f: f.seq.le(5)]
    window = replace(WINDOW, evidence_start=time(9, 31), evidence_end_exclusive=time(9, 36))
    replay = reconstruct_sse_orders(source, window_spec=window, capture_book_state=True)
    fact = public_order_facts(replay).loc[10]
    assert fact.execution_price == 100000.
    assert fact.first_time == pd.Timestamp('2026-06-30 09:30:00')
    assert 10 not in {order.order_id for order in replay.evidence_orders()}


def test_public_facts_require_v2():
    from algobench.replay_options import ReplayOptions, NATIVE_SSE_REPLAY
    replay = reconstruct_sse_orders(residual(), window_spec=WINDOW,
        replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
    with pytest.raises(ValueError, match='requires'):
        public_order_facts(replay)


def adapt_tables(raw, **kwargs):
    from snapshot.events import build_event_stream
    from algobench.sse_channel_sequence import build_channel_index, EQUITY_CLOCK
    index = build_channel_index(raw[1], raw[0], raw[2], day='2026-06-30', channel_no=5, clock=EQUITY_CLOCK)
    return build_public_input(build_event_stream(*raw), window_spec=WINDOW, channel_index=index, **kwargs)


@pytest.mark.parametrize('kind', ['pure', 'residual', 'resting'])
def test_public_factor_input_has_v5_entry_and_native_prestate(kind, monkeypatch):
    from test_sse_order_flow import tables, book
    from algobench.szse_replay import SZSEReplayBook
    def forbidden(*args, **kwargs):
        raise AssertionError('沪市公开适配器不能进行深市盘口回放')
    monkeypatch.setattr(SZSEReplayBook, '__init__', forbidden)
    orders = book() + ([(6, '09:30:00', 10, 'B', 400 if kind == 'residual' else 1000, 10. if kind == 'residual' else 9.98)]
                       if kind != 'pure' else [])
    trades = [(5, '09:30:00', 10, 2, 'B', 600, 10.)] if kind != 'resting' else []
    value, diagnostics = adapt_tables(tables(orders, trades))
    entry = value.events.loc[value.events.etype.eq('order') & value.events.order_id.eq(10)].iloc[0]
    life = value.lifecycle.set_index('order_id').loc[10]
    state = value.event_prestate.loc[value.event_prestate.event_leg.eq('order')
        & value.event_prestate.action_order_id.eq(10)].iloc[0]
    assert entry.ord_type == life.ord_type == 'L'
    assert entry.qty == life.submit_qty == (600 if kind == 'pure' else 1000)
    assert entry.price_tick == life.submit_price_tick == (99800. if kind == 'resting' else 100000.)
    assert (state.best_bid_tick_pre, state.best_ask_tick_pre) == (99900, 100000)
    assert life.conservation_ok and life.ref_complete
    assert life.live_qty == (0 if kind == 'pure' else 400 if kind == 'residual' else 1000)
    assert value.options.public_definition == 'v5'
    assert diagnostics['synthetic_births'] == int(kind != 'resting')
    post = value.event_prestate.attrs['szse_post_state_frame'].frame
    if kind != 'resting':
        assert entry.seq == value.events.loc[value.events.etype.eq('trade'), 'seq'].iloc[0]-1
        birth_post = post.loc[post.event_leg.eq('order') & post.action_order_id.eq(10)].iloc[0]
        assert birth_post.best_bid_tick_pre == 99900
    if kind == 'residual':
        last = post.loc[post.event_leg.eq('trade_bid')].iloc[-1]
        assert last.best_bid_tick_pre == 100000 and last.best_bid_qty_pre == 400


def test_public_factor_input_keeps_preopen_orders_in_context():
    from test_sse_order_flow import tables, book
    value, _ = adapt_tables(tables(book()+[(4, '09:30:00', 10, 'B', 100, 9.98)]))
    assert value.events.loc[value.events.order_id.eq(1), 'ts'].iloc[0] < pd.Timestamp('2026-06-30 09:30:00')
    assert set(value.lifecycle.order_id) == {10}


def test_compact_native_ledger_keeps_full_public_input_exact():
    from algobench.formal_sse_order_ledger_native import order_ledger_build
    from algobench.sse_channel_sequence import build_channel_index, EQUITY_CLOCK
    from snapshot.events import build_event_stream
    from test_sse_order_flow import tables, book

    if order_ledger_build() is None:
        pytest.skip('requires the native SSE order ledger build')
    raw = tables(book() + [(6, '09:30:00', 10, 'B', 400, 10.)], [(5, '09:30:00', 10, 2, 'B', 600, 10.)])
    index = build_channel_index(raw[1], raw[0], raw[2], day='2026-06-30', channel_no=5, clock=EQUITY_CLOCK)
    events = build_event_stream(*raw)
    frozen = reconstruct_sse_orders(events, window_spec=WINDOW)
    compact = reconstruct_sse_orders(events, window_spec=WINDOW, compact_public_depth=True)
    assert compact.orders is None
    expected, expected_audit = build_public_input(events, window_spec=WINDOW, channel_index=index,
        reconstruction=frozen, post_quote_projection=True)
    actual, audit = build_public_input(events, window_spec=WINDOW, channel_index=index,
        reconstruction=compact, post_quote_projection=True)
    for name in ('events', 'lifecycle', 'event_prestate'):
        pd.testing.assert_frame_equal(getattr(actual, name), getattr(expected, name), check_exact=True)
    pd.testing.assert_frame_equal(actual.event_prestate.attrs['szse_post_state_frame'].frame,
        expected.event_prestate.attrs['szse_post_state_frame'].frame, check_exact=True)
    assert audit['input_handoff'] == expected_audit['input_handoff']


@pytest.mark.parametrize('projection', [None, 'post_quote_projection', 'calibration_projection'])
def test_certified_fifo_preserves_ahead_quantity_and_missing_references(monkeypatch, projection):
    from algobench import formal_sse_order_ledger_native as native
    from algobench.sse_phase import PhaseStatus
    from test_sse_order_flow import book, tables

    if native.order_ledger_build() is None:
        pytest.skip('requires the native SSE order ledger build')
    raw = tables(book() + [
        (6, '09:30:00', 10, 'B', 400, 10.00),
        (7, '09:30:01', 77, 'B', 800, 10.00),
        (8, '09:30:01', 88, 'B', 200, 9.99),
        (9, '09:30:01', 99, 'S', 300, 10.01),
    ], [(5, '09:30:00', 10, 2, 'B', 600, 10.00)], [
        (10, '09:30:02', 10, 'B', 150),
        (11, '09:30:02', 77, 'B', 800),
        (12, '09:30:02', 88, 'B', 100),
        (13, '09:30:02', 3, 'S', 100),
        (14, '09:30:02', 99, 'S', 300),
    ])
    options = dict(phase=PhaseStatus(present=True))
    if projection is not None:
        options[projection] = True
    implementation = native.fifo_prestate
    observations = []

    def observe(*args):
        result = implementation(*args)
        observations.append(len(result))
        return result

    monkeypatch.setattr(native, 'fifo_prestate', observe)
    actual, info = adapt_tables(raw, **options)
    assert info['numeric_prestate']
    assert len(observations) == 1 and observations[0] > 0
    monkeypatch.setattr(native, 'order_ledger_build', lambda: None)
    expected, _ = adapt_tables(raw, **options)
    for field in ('events', 'lifecycle', 'event_prestate'):
        pd.testing.assert_frame_equal(getattr(actual, field), getattr(expected, field), check_exact=True)
    state = actual.event_prestate
    cancel = state.loc[state.event_leg.eq('cancel')].set_index('action_order_id')
    assert cancel.qty_ahead_pre.loc[[10, 77, 88, 3, 99]].tolist() == [0, 250, 750, 0, 1900]
    assert state.loc[state.event_leg.eq('trade_bid'), 'qty_ahead_pre'].isna().all()
    pd.testing.assert_frame_equal(state.attrs['szse_post_state_frame'].frame,
        expected.event_prestate.attrs['szse_post_state_frame'].frame, check_exact=True)


def test_response_variant_changes_only_factor_input_options():
    from test_sse_order_flow import tables, book
    from algobench.formal_exactness import frame_exactness_identity
    raw = tables(book(), [(5,'09:30:00',10,2,'B',600,10.)])
    px, _ = adapt_tables(raw, variant='px')
    act, _ = adapt_tables(raw, variant='act')
    assert px.options.response_variant == 'px' and act.options.response_variant == 'act'
    for name in ('events','lifecycle','event_prestate'):
        a,b = getattr(px,name),getattr(act,name)
        assert frame_exactness_identity(a) == frame_exactness_identity(b)
        assert a.attrs == b.attrs
    a = px.event_prestate.attrs['szse_post_state_frame'].frame
    b = act.event_prestate.attrs['szse_post_state_frame'].frame
    assert frame_exactness_identity(a) == frame_exactness_identity(b)


@pytest.mark.parametrize('kind', ['pure', 'residual', 'resting'])
@pytest.mark.parametrize('offset', [0, 2**53+17])
def test_certified_numeric_public_input_matches_native_frames(kind, offset, monkeypatch):
    from pandas.testing import assert_frame_equal
    from test_sse_order_flow import tables, book
    from algobench import event_prestate_accel as accel
    orders = book() + ([(6, '09:30:00', 10, 'B', 400 if kind == 'residual' else 1000,
                        10. if kind == 'residual' else 9.98)] if kind != 'pure' else [])
    trades = [(5, '09:30:00', 10, 2, 'B', 600, 10.)] if kind != 'resting' else []
    raw = tables(orders, trades)
    for frame in raw:
        frame['seq'] = frame.seq.astype(np.int64)+offset
        for name in ('order_id', 'bid_id', 'ask_id'):
            if name in frame:
                frame[name] = frame[name].where(frame[name].eq(0), frame[name]+offset)
    monkeypatch.setattr(accel, 'NUMBA_EVENT_PRESTATE_AVAILABLE', True)
    reference, _ = adapt_tables(raw, accelerated=False)
    numeric, diagnostic = adapt_tables(raw)
    assert diagnostic['numeric_prestate']
    for name in ('events', 'lifecycle', 'event_prestate'):
        assert_frame_equal(getattr(reference, name), getattr(numeric, name))
    assert_frame_equal(reference.event_prestate.attrs['szse_post_state_frame'].frame,
                       numeric.event_prestate.attrs['szse_post_state_frame'].frame)
    projected, _ = adapt_tables(raw, kernel_projection=True)
    assert projected.event_prestate.attrs['sse_calibration_projection'] == 'pair_kernel_v1'
    assert 'bid_prices_topn_pre' not in projected.event_prestate
    assert_frame_equal(reference.events, projected.events)
    child_columns = ['trade_events', 'cancel_events']
    assert_frame_equal(reference.lifecycle.drop(columns=child_columns), projected.lifecycle.drop(columns=child_columns))
    expected = reference.event_prestate.loc[reference.event_prestate.event_leg.isin(('order', 'cancel')),
        projected.event_prestate.columns].reset_index(drop=True)
    actual = projected.event_prestate.copy()
    expected['price_tick'] = expected.price_tick.astype(float)
    expected.attrs, actual.attrs = {}, {}
    assert_frame_equal(expected, actual)


@pytest.mark.parametrize('buffer_view',[False,True])
def test_public_input_memory_handoff_preserves_frames_and_rejects_changed_bytes(buffer_view):
    from pandas.testing import assert_frame_equal
    from test_sse_order_flow import tables, book
    from algobench.formal_sse_calibration import pack_public_input, unpack_public_input
    value, _ = adapt_tables(tables(book()+[(6, '09:30:00', 10, 'B', 400, 10.)],
        [(5, '09:30:00', 10, 2, 'B', 600, 10.)]))
    packed = pack_public_input(value)
    if buffer_view:
        packed['payload']=memoryview(packed['payload'])
    restored = unpack_public_input(packed)
    assert restored.options == value.options
    for name in ('events', 'lifecycle', 'event_prestate'):
        assert_frame_equal(getattr(value, name), getattr(restored, name))
    assert_frame_equal(value.event_prestate.attrs['szse_post_state_frame'].frame,
                       restored.event_prestate.attrs['szse_post_state_frame'].frame)
    with pytest.raises(ValueError, match='in-memory public input changed'):
        unpack_public_input({**packed, 'payload':bytes(packed['payload'])+b'x'})


@pytest.mark.parametrize('numeric',[False,True])
@pytest.mark.parametrize('kind',['pure','residual','resting'])
@pytest.mark.parametrize('side',['B','S'])
@pytest.mark.parametrize('offset',[0,2**53+17])
def test_structural_projection_preserves_consumed_public_states(kind,numeric,side,offset,monkeypatch):
    from pandas.testing import assert_frame_equal
    from test_sse_order_flow import tables,book
    from algobench import event_prestate_accel as accel
    monkeypatch.setattr(accel,'NUMBA_EVENT_PRESTATE_AVAILABLE',True)
    price=10. if side=='B' else 9.99
    orders=book()+([(6,'09:30:00',10,side,400 if kind=='residual' else 1000,
        price if kind=='residual' else 9.98 if side=='B' else 10.02)] if kind!='pure' else [])
    trades=[(5,'09:30:00',10 if side=='B' else 1,2 if side=='B' else 10,side,
        600 if side=='B' else 500,price)] if kind!='resting' else []
    raw=tables(orders,trades)
    for frame in raw:
        frame['seq']=frame.seq.astype(np.int64)+offset
        for name in ('order_id','bid_id','ask_id'):
            if name in frame:
                frame[name]=frame[name].where(frame[name].eq(0),frame[name]+offset)
    reference,_=adapt_tables(raw,accelerated=False)
    value,diagnostic=adapt_tables(raw,accelerated=numeric,calibration_projection=True)
    assert 'price_level_qty_pre' not in value.event_prestate
    assert not any(name.endswith('_topn_pre') and name.split('_')[1] in ('prices','qty')
        for name in value.event_prestate)
    assert value.event_prestate.attrs['sse_calibration_projection']=='structural_v1'
    assert not value.event_prestate.event_leg.eq('trade_ask').any()
    assert_frame_equal(reference.events,value.events)
    children=['trade_events','cancel_events']
    assert_frame_equal(reference.lifecycle.drop(columns=children),value.lifecycle.drop(columns=children))
    if diagnostic['lifecycle_child_mode']=='canonical_event_arrays':
        assert all(not row for name in children for row in value.lifecycle[name])
    else:
        assert_frame_equal(reference.lifecycle,value.lifecycle)
    for full,actual in ((reference.event_prestate,value.event_prestate),
            (reference.event_prestate.attrs['szse_post_state_frame'].frame,
             value.event_prestate.attrs['szse_post_state_frame'].frame)):
        expected=full.loc[~full.event_leg.eq('trade_ask')].reset_index(drop=True).copy()
        for side in ('bid','ask'):
            books=expected[side+'_prices_topn_pre']
            expected[side+'_topn_count_pre']=np.asarray([len(x) for x in books],dtype=np.int64)
            expected[side+'_topn_boundary_pre']=np.asarray([x[-1] if len(x) else np.nan for x in books],dtype=float)
        expected=expected.loc[:,actual.columns].copy()
        expected.attrs={};actual=actual.copy();actual.attrs={}
        assert_frame_equal(expected,actual,check_exact=True)
