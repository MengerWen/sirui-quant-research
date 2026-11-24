from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW, compute_cancel_phase_directions_stock_day
from algobench.depth_match_panel import project_depth_match_events
from algobench.event_prestate_accel import acceleration_available
from algobench.depth_match_factors import score_depth_match, aggregate_depth_match
from algobench.sse_reconstruction import (
    SubmissionEvidence, SSEInputUnavailable, reconstruct_sse_orders, phase_lifecycle,
)


def event(seq, kind, time="09:30:00", **fields):
    return dict(code="600000",channel_no=5,seq=seq,etype=kind,
                ts=pd.Timestamp("2026-06-30 "+time),
                **(dict(order_id=0,bid_id=0,ask_id=0,side="",ord_type="",qty=0,price_tick=0)|fields))


def test_native_dictionary_projection_matches_scalar_normalization(monkeypatch):
    from lowlat import events as lowlat_events
    from dataclasses import asdict
    frame=pd.DataFrame([event(i+1,'order',order_id=2**53+i+1,side='b' if i%2 else 'B',
        ord_type='l' if i%3 else 'L',qty=100,price_tick=99900) for i in range(1101)])
    frame['code']=['600000.XSHG' if i%2 else '600000' for i in range(len(frame))]
    frame['received_ts']=frame.ts.iloc[::-1].to_numpy()
    with monkeypatch.context() as patch:
        patch.setattr(lowlat_events,'_normalize_string_dictionary',lambda values,normalize:normalize(values))
        expected=reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False)
    actual=reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False)
    pd.testing.assert_frame_equal(actual.events,expected.events,check_exact=True)
    assert {key:asdict(value) for key,value in actual.orders.items()}=={
        key:asdict(value) for key,value in expected.orders.items()}


def residual():
    return pd.DataFrame([
        event(1,"order","09:29:58",order_id=1,side="B",ord_type="L",qty=500,price_tick=99900),
        event(2,"order","09:29:58",order_id=2,side="S",ord_type="L",qty=600,price_tick=100000),
        event(3,"order","09:29:58",order_id=3,side="S",ord_type="L",qty=2000,price_tick=100100),
        event(5,"trade",bid_id=10,ask_id=2,side="B",qty=600,price_tick=100000),
        event(6,"order",order_id=10,side="B",ord_type="L",qty=400,price_tick=100000),
        event(7,"cancel","09:30:02",order_id=10,side="B",qty=100),
    ])


@pytest.mark.parametrize('backend',['python','numba','cpp'])
@pytest.mark.parametrize('side',['B','S'])
@pytest.mark.parametrize('offset',[0,2**53+17])
@pytest.mark.parametrize('shape',['residual','pure','partial','multi','beyond','delayed','auction'])
def test_numeric_native_ledger_preserves_every_logical_field_and_public_fact(backend,side,offset,shape,monkeypatch):
    from dataclasses import asdict
    from algobench import event_prestate_accel as accel
    from algobench import formal_sse_order_ledger_native as native
    from algobench.sse_public_adapter import public_order_facts
    if backend == 'numba' and accel.njit is None:
        pytest.skip('Numba is optional on developer machines')
    if backend != 'cpp':
        monkeypatch.setattr(native, 'order_ledger_build', lambda: None)
    elif native.order_ledger_build() is None:
        pytest.skip('requires the native SSE order ledger build')
    else:
        monkeypatch.setattr(accel, 'njit', None)
    if backend == 'python':
        monkeypatch.setattr(accel,'njit',True)
        monkeypatch.setattr(accel,'_compiled_sse_order_ledger',accel._sse_order_ledger)
    frame=residual()
    if shape in ('pure','partial'):
        frame=frame.loc[frame.seq.le(5)]
        if shape=='partial':
            frame=frame.copy();frame.loc[frame.seq.eq(5),'qty']=100
    elif shape=='beyond':
        frame.loc[frame.seq.eq(6),'price_tick']=100100
    elif shape=='delayed':
        frame.loc[frame.seq.eq(6),'ts']+=pd.Timedelta(milliseconds=1)
    elif shape=='multi':
        frame=pd.concat([frame.loc[frame.seq.le(5)],pd.DataFrame([
            event(6,'trade',bid_id=10,ask_id=3,side='B',qty=2000,price_tick=100100),
            event(7,'order',order_id=10,side='B',ord_type='L',qty=400,price_tick=100100),
            event(8,'cancel','09:30:02',order_id=10,side='B',qty=100)])],ignore_index=True)
    elif shape=='auction':
        frame=frame.loc[frame.seq.le(3)].copy()
        frame.loc[frame.order_id.eq(1),'price_tick']=100000
        frame=pd.concat([frame,pd.DataFrame([event(5,'trade',bid_id=1,ask_id=2,side='N',qty=100,price_tick=100000)])],ignore_index=True)
    if side=='S':
        frame['side']=frame.side.map({'B':'S','S':'B','N':'N','':''})
        frame[['bid_id','ask_id']]=frame[['ask_id','bid_id']].to_numpy()
        positive=frame.price_tick.gt(0)
        frame.loc[positive,'price_tick']=200000-frame.loc[positive,'price_tick']
    frame['seq']=frame.seq+offset
    for name in ('order_id','bid_id','ask_id'):
        frame[name]=frame[name].where(frame[name].eq(0),frame[name]+offset)
    expected=reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False,accelerated=False)
    actual=reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False)
    assert actual._numeric_order_projection is not None
    assert list(actual.orders)==list(expected.orders)
    assert {key:asdict(value) for key,value in actual.orders.items()}=={
        key:asdict(value) for key,value in expected.orders.items()}
    assert actual.diagnostics()==expected.diagnostics()
    compact=reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False,materialize_orders=False)
    assert compact.orders is None
    assert compact.diagnostics()==expected.diagnostics()
    with pytest.raises(ValueError,match='logical order objects were not materialized'):
        compact.evidence_orders()
    for endpoints in (False,True):
        pd.testing.assert_frame_equal(public_order_facts(actual,include_source_endpoints=endpoints),
            public_order_facts(expected,include_source_endpoints=endpoints),check_exact=True)
        pd.testing.assert_frame_equal(public_order_facts(compact,include_source_endpoints=endpoints),
            public_order_facts(expected,include_source_endpoints=endpoints),check_exact=True)
    if backend == 'cpp':
        from snapshot.sse_orderbook import SSEOrderBook
        frozen = reconstruct_sse_orders(frame, window_spec=WINDOW, accelerated=False)
        with monkeypatch.context() as patch:
            def unexpected_source_replay(*args):
                pytest.fail('the certified fixture must capture checkpoints in the native ledger')
            patch.setattr(SSEOrderBook, 'apply_source_event', unexpected_source_replay)
            captured = reconstruct_sse_orders(frame, window_spec=WINDOW, materialize_orders=False)
        np.testing.assert_array_equal(captured.checkpoints, frozen.checkpoints)
        assert captured.diagnostics() == frozen.diagnostics()
        assert list(captured.orders) == list(frozen.orders)
        assert {key: asdict(value) for key, value in captured.orders.items()} == {
            key: asdict(value) for key, value in frozen.orders.items()}
        from algobench.formal_sse_depth import score_public_depth

        compact_depth = reconstruct_sse_orders(frame, window_spec=WINDOW, compact_public_depth=True)
        if frame.seq.max() <= 2**53:
            assert compact_depth.orders is None
        else:
            assert compact_depth.orders is not None
        np.testing.assert_array_equal(compact_depth.checkpoints, frozen.checkpoints)
        assert compact_depth.diagnostics() == frozen.diagnostics()
        for endpoints in (False, True):
            pd.testing.assert_frame_equal(public_order_facts(compact_depth, include_source_endpoints=endpoints),
                public_order_facts(frozen, include_source_endpoints=endpoints), check_exact=True)
        expected_values, expected_audit = score_public_depth(frozen)
        actual_values, actual_audit = score_public_depth(compact_depth)
        pd.testing.assert_series_equal(pd.Series(actual_values), pd.Series(expected_values), check_exact=True)
        pd.testing.assert_series_equal(pd.Series(actual_audit), pd.Series(expected_audit), check_exact=True)


@pytest.mark.parametrize('delay, expected', [(100, 1), (101, 0)])
def test_native_public_depth_counts_residual_cancels_through_the_certified_timeout(delay, expected):
    from algobench.formal_sse_depth import public_depth_projection, score_public_depth
    from algobench.formal_sse_order_ledger_native import order_ledger_build
    from algobench.sse_public_adapter import public_order_facts
    from algobench.sse_reconstruction import depth_projection

    if order_ledger_build() is None:
        pytest.skip('requires the native SSE order ledger build')
    frame = residual()
    frame.loc[frame.seq.eq(7), 'ts'] = pd.Timestamp('2026-06-30 09:30:00.050')
    last = event(8, 'cancel', order_id=10, side='B', qty=300)
    last['ts'] += pd.Timedelta(milliseconds=delay)
    frame = pd.concat([frame, pd.DataFrame([last])], ignore_index=True)
    replay = reconstruct_sse_orders(frame, window_spec=WINDOW)
    assert replay.public_excess_cancel.loc[10] == expected
    projection = depth_projection(replay)
    facts = public_order_facts(replay)
    reference, ref_audit = public_depth_projection(projection, replay.events, facts)
    values, audit = public_depth_projection(projection, replay.events, facts,
        public_excess_cancel=replay.public_excess_cancel)
    pd.testing.assert_series_equal(pd.Series(values), pd.Series(reference), check_exact=True)
    assert audit == ref_audit
    compact = reconstruct_sse_orders(frame, window_spec=WINDOW, compact_public_depth=True)
    assert compact.orders is None
    direct_values, direct_audit = score_public_depth(compact)
    pd.testing.assert_series_equal(pd.Series(direct_values), pd.Series(reference), check_exact=True)
    pd.testing.assert_series_equal(pd.Series(direct_audit), pd.Series(ref_audit), check_exact=True)


@pytest.mark.parametrize('fault',['quantity','price','fifo','side','duplicate','direction','cancel','residual'])
def test_numeric_native_ledger_retains_source_rejections(fault,monkeypatch):
    from algobench import event_prestate_accel as accel
    if accel.njit is None:
        monkeypatch.setattr(accel,'njit',True)
        monkeypatch.setattr(accel,'_compiled_sse_order_ledger',accel._sse_order_ledger)
    frame=residual()
    if fault=='quantity':frame.loc[frame.seq.eq(5),'qty']=601
    if fault=='price':frame.loc[frame.seq.eq(5),'price_tick']=100100
    if fault=='fifo':
        frame.loc[frame.seq.eq(3),'price_tick']=100000
        frame.loc[frame.seq.eq(5),'ask_id']=3
    if fault=='side':frame.loc[frame.seq.eq(2),'side']='B'
    if fault=='duplicate':frame.loc[frame.seq.eq(3),'order_id']=2
    if fault=='direction':frame.loc[frame.seq.eq(5),'side']=''
    if fault=='cancel':frame.loc[frame.seq.eq(7),'qty']=401
    if fault=='residual':frame.loc[frame.seq.eq(5),'qty']=100
    with pytest.raises(ValueError) as reference:
        reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False,accelerated=False)
    with pytest.raises(type(reference.value),match=__import__('re').escape(str(reference.value))):
        reconstruct_sse_orders(frame,window_spec=WINDOW,capture_book_state=False)


def test_adjacent_quotes_equal_previous_checkpoints_and_remain_immutable():
    replay = reconstruct_sse_orders(residual(), window_spec=WINDOW)
    for order in replay.orders.values():
        if order.first_pos == 0:
            assert order.pre_bid == order.pre_ask == ((), ())
            continue
        previous = replay.checkpoints[order.first_pos-1]
        for quote, offset in ((order.pre_bid, 0), (order.pre_ask, 4)):
            expected = [(int(previous[i]),int(previous[i+1]))
                        for i in range(offset,offset+4,2) if previous[i]]
            assert quote == (tuple(p for p,q in expected),tuple(q for p,q in expected))


def test_checkpoint_callback_preserves_next_event_quote_observation():
    def callback(row, book):
        if row.seq == 1:
            book._add_level('B',99900,7)
    replay = reconstruct_sse_orders(residual(),window_spec=WINDOW,source_checkpoint=callback)
    assert replay.checkpoints[0,1] == 500
    assert replay.orders[2].pre_bid == ((99900,),(507,))


def test_native_order_fact_projection_preserves_validation_and_public_facts():
    from algobench.sse_public_adapter import public_order_facts
    from algobench.sse_reconstruction import depth_projection
    from pandas.testing import assert_frame_equal
    full = reconstruct_sse_orders(residual(), window_spec=WINDOW)
    facts_only = reconstruct_sse_orders(residual(), window_spec=WINDOW, capture_book_state=False)
    assert not facts_only.book_state_captured and facts_only.checkpoints.shape == (0, 8)
    assert_frame_equal(full.events, facts_only.events)
    assert_frame_equal(public_order_facts(full), public_order_facts(facts_only))
    for oid in full.orders:
        assert {k:v for k,v in vars(full.orders[oid]).items() if k not in ('pre_bid','pre_ask')} == {
            k:v for k,v in vars(facts_only.orders[oid]).items() if k not in ('pre_bid','pre_ask')}
    with pytest.raises(ValueError, match='captured native book'):
        depth_projection(facts_only)
    invalid = residual()
    invalid.loc[invalid.etype.eq('trade'), 'qty'] = 100
    for capture in (True, False):
        with pytest.raises(ValueError, match='non-exhausting'):
            reconstruct_sse_orders(invalid, window_spec=WINDOW, capture_book_state=capture)


def test_event_phase_fallback_requires_native_book_capture():
    from algobench.sse_phase import reconstruct_eligible
    replay = reconstruct_eligible(residual(), window_spec=WINDOW, capture_book_state=False)
    assert replay.book_state_captured and len(replay.checkpoints) == len(replay.events)


def facts(**overrides):
    return SubmissionEvidence(**(dict(evidence_id="synthetic_original_submission",known_at=pd.Timestamp("2026-06-30 09:30:00"),
                                      submit_ts=pd.Timestamp("2026-06-30 09:30:00"),qty=1000,
                                      price_tick=100000,ord_type="L")|overrides))


def gold(frame):
    source = frame.copy()
    source = source.loc[~source.seq.eq(6)]
    original = event(4,"order",order_id=10,side="B",ord_type="L",qty=1000,price_tick=100000)
    source = pd.concat([source,pd.DataFrame([original])],ignore_index=True).sort_values("seq")
    source["code"] = "000001"
    return source


def test_logical_identity_prestate_conservation_and_native_sequence():
    replay = reconstruct_sse_orders(residual(),window_spec=WINDOW)
    order = replay.orders[10]
    assert len(replay.orders) == 4
    assert (order.original_qty,order.observed_qty,order.live_qty) == (1000,1000,300)
    assert order.pre_ask == ((100000,100100),(600,2000))
    assert (order.first_seq,order.native_add_seq) == (5,6)
    assert order.submit_ts == pd.Timestamp("2026-06-30 09:30:00")
    assert order.original_price is None and order.original_type is None
    assert replay.events.seq.tolist() == [1,2,3,5,6,7]
    assert replay.checkpoints[3].tolist() == [99900,500,0,0,100100,2000,0,0]
    assert replay.checkpoints[-1].tolist() == [100000,300,99900,500,100100,2000,0,0]


def test_execution_only_order_is_retained_with_unknown_total():
    frame = residual().loc[lambda f: f.seq.le(5)]
    replay = reconstruct_sse_orders(frame,window_spec=WINDOW)
    order = replay.orders[10]
    # Exhausting the level admits an unpublished IOC remainder.
    assert order.execution_exhausted_level is True
    assert order.observed_qty == 600 and order.original_qty is None
    assert order.submit_ts == order.first_ts
    assert order.episode_closed_seq == 5 and order.live_qty == 0
    projection = project_depth_match_events(frame)
    assert len(projection) == 1 and projection.A.iloc[0] == 1
    assert not projection.Q_observable.iloc[0]
    scores,reasons = score_depth_match(projection)
    assert np.isnan(scores).all()
    assert "original_quantity_unknown" in reasons


def test_phase_accepts_time_evidence_without_price_type_or_original_quantity():
    origin_only = facts(qty=None,price_tick=None,ord_type=None)
    replay = reconstruct_sse_orders(residual(),window_spec=WINDOW,submissions={10:origin_only})
    assert len(phase_lifecycle(replay)) == 1
    expected = compute_cancel_phase_directions_stock_day(gold(residual()),day="2026-06-30",code="000001")
    actual = compute_cancel_phase_directions_stock_day(residual(),day="2026-06-30",code="600000",
                                                     submission_evidence={10:origin_only})
    for side in ("buy","sell"):
        assert actual[side][1]["all_columns_identified"]
        for column,value in expected[side][0].items():
            if column not in ("code","date"):
                np.testing.assert_equal(actual[side][0][column],value)


@pytest.mark.skipif(not acceleration_available(), reason="深市参考深度投影需要 Numba")
def test_depth_projection_and_scores_equal_full_submission_reference():
    expected = project_depth_match_events(gold(residual()))
    actual = project_depth_match_events(residual(),submission_evidence={10:facts()})
    for column in ("Q","D1","D2","p1","p2","A","R2","B1","E","excess_cancel","active_qty","submit_ns"):
        np.testing.assert_array_equal(actual[column],expected[column])
    np.testing.assert_array_equal(score_depth_match(actual)[0],score_depth_match(expected)[0])
    for column,value in aggregate_depth_match(expected)[0].items():
        np.testing.assert_equal(aggregate_depth_match(actual)[0][column],value)


def test_unknown_cancel_origin_does_not_publish_phase_values_for_that_side():
    frame = residual()
    frame.loc[frame.seq.eq(6),"ts"] += pd.Timedelta(milliseconds=10)
    result = compute_cancel_phase_directions_stock_day(frame,day="2026-06-30",code="600000")
    assert not result["buy"][1]["all_columns_identified"]
    assert all(np.isnan(value) for key,value in result["buy"][0].items() if key not in ("date","code"))
    with pytest.raises(SSEInputUnavailable) as caught:
        phase_lifecycle(reconstruct_sse_orders(frame,window_spec=WINDOW))
    assert caught.value.missing == {"submit_ts":[10]}


def test_execution_only_first_execution_identifies_phase_population():
    frame = residual().loc[lambda f:f.seq.le(5)]
    extra = [event(8,"order","09:30:01",order_id=20,side="B",ord_type="L",qty=100,price_tick=99800),
             event(9,"cancel","09:30:03",order_id=20,side="B",qty=100)]
    frame = pd.concat([frame,pd.DataFrame(extra)],ignore_index=True)
    reference = pd.concat([frame,pd.DataFrame([
        event(4,"order",order_id=10,side="B",ord_type="L",qty=600,price_tick=100000)])],ignore_index=True)
    reference = reference.sort_values("seq").assign(code="000001")
    expected = compute_cancel_phase_directions_stock_day(reference,day="2026-06-30",code="000001")
    actual = compute_cancel_phase_directions_stock_day(frame,day="2026-06-30",code="600000")
    for side in ("buy","sell"):
        assert actual[side][1]["all_columns_identified"]
        assert actual[side][1]["eligible_orders"] == expected[side][1]["eligible_orders"]
        for column,value in expected[side][0].items():
            if column not in ("code","date"):
                np.testing.assert_equal(actual[side][0][column],value)


def partial_level():
    return pd.DataFrame([
        event(1,"order","09:29:58",order_id=1,side="B",ord_type="L",qty=500,price_tick=99900),
        event(2,"order","09:29:58",order_id=2,side="S",ord_type="L",qty=600,price_tick=100000),
        event(3,"order","09:29:58",order_id=3,side="S",ord_type="L",qty=2000,price_tick=100100),
        event(5,"trade",bid_id=10,ask_id=2,side="B",qty=400,price_tick=100000),
        event(6,"order","09:30:01",order_id=20,side="B",ord_type="L",qty=300,price_tick=99800),
    ])


@pytest.mark.parametrize("limit",[100000,100100])
@pytest.mark.skipif(not acceleration_available(), reason="深市参考深度投影需要 Numba")
def test_execution_leaving_level_depth_identifies_quantity_and_depth_scores(limit):
    frame = partial_level()
    order = reconstruct_sse_orders(frame,window_spec=WINDOW).orders[10]
    assert order.execution_exhausted_level is False
    assert (order.original_qty,order.submit_ts) == (400,order.first_ts)
    reference = pd.concat([frame,pd.DataFrame([
        event(4,"order",order_id=10,side="B",ord_type="L",qty=400,price_tick=limit)])],ignore_index=True)
    reference = reference.sort_values("seq").assign(code="000001")
    expected,actual = project_depth_match_events(reference),project_depth_match_events(frame)
    assert actual.Q_observable.all() and actual.origin_observable.all()
    assert actual.A.tolist() == [1,0]
    # Every admissible original limit gives the same scores and stock values.
    np.testing.assert_array_equal(score_depth_match(actual)[0],score_depth_match(expected)[0])
    expected_values,actual_values = aggregate_depth_match(expected)[0],aggregate_depth_match(actual)[0]
    assert all(np.isfinite(value) for value in actual_values.values())
    for column,value in expected_values.items():
        np.testing.assert_equal(actual_values[column],value)


def residual_beyond_executions():
    return pd.DataFrame([
        event(1,"order","09:29:58",order_id=1,side="B",ord_type="L",qty=500,price_tick=99900),
        event(2,"order","09:29:58",order_id=2,side="S",ord_type="L",qty=600,price_tick=100000),
        event(3,"order","09:29:58",order_id=3,side="S",ord_type="L",qty=2000,price_tick=100200),
        event(5,"trade",bid_id=10,ask_id=2,side="B",qty=600,price_tick=100000),
        event(6,"order",order_id=10,side="B",ord_type="L",qty=400,price_tick=100100),
        event(7,"cancel","09:30:00.100",order_id=10,side="B",qty=400),
    ])


@pytest.mark.skipif(not acceleration_available(), reason="深市参考深度投影需要 Numba")
def test_residual_beyond_executed_levels_identifies_limit_order():
    frame = residual_beyond_executions()
    order = reconstruct_sse_orders(frame,window_spec=WINDOW).orders[10]
    assert (order.original_type,order.original_price,order.original_qty) == ("L",100100,1000)
    assert reconstruct_sse_orders(residual(),window_spec=WINDOW).orders[10].original_type is None
    reference = frame.loc[~frame.seq.eq(6)]
    reference = pd.concat([reference,pd.DataFrame([
        event(4,"order",order_id=10,side="B",ord_type="L",qty=1000,price_tick=100100)])],ignore_index=True)
    reference = reference.sort_values("seq").assign(code="000001")
    expected,actual = project_depth_match_events(reference),project_depth_match_events(frame)
    for column in ("Q","D1","D2","p1","p2","A","R2","B1","E","excess_cancel","active_qty","submit_ns"):
        np.testing.assert_array_equal(actual[column],expected[column])
    with pytest.raises(ValueError,match="original type"):
        reconstruct_sse_orders(frame,window_spec=WINDOW,
                               submissions={10:facts(qty=None,price_tick=None,ord_type="M")})


def test_cutoff_discards_payload_and_late_submission_evidence():
    frame = residual()
    expected = reconstruct_sse_orders(frame,window_spec=WINDOW)
    future = event(8,"trade","09:35:00",qty=-100,bid_id=999,ask_id=998,side="B")
    actual = reconstruct_sse_orders(pd.concat([frame,pd.DataFrame([future])],ignore_index=True),
                                   window_spec=WINDOW,submissions={10:facts(known_at=pd.Timestamp("2026-06-30 09:35:00"))})
    assert actual.orders == expected.orders
    np.testing.assert_array_equal(actual.checkpoints,expected.checkpoints)


@pytest.mark.parametrize("change",[dict(qty=999),dict(price_tick=100100),dict(ord_type="Z"),
                                   dict(submit_ts=pd.Timestamp("2026-06-30 09:30:01")),
                                   dict(submit_ts=pd.Timestamp("2026-06-30 09:29:59.990")),dict(evidence_id="")])
def test_submission_evidence_must_agree_with_observed_constraints(change):
    with pytest.raises(ValueError):
        reconstruct_sse_orders(residual(),window_spec=WINDOW,submissions={10:facts(**change)})


def test_source_duplicates_are_deduplicated_and_conflicts_rejected():
    frame = residual()
    replay = reconstruct_sse_orders(pd.concat([frame,frame.iloc[[0]]]),window_spec=WINDOW)
    assert len(replay.events) == len(frame)
    changed = frame.iloc[[0]].copy(); changed["qty"] += 1
    with pytest.raises(ValueError,match="sequence conflict"):
        reconstruct_sse_orders(pd.concat([frame,changed]),window_spec=WINDOW)


def test_company_received_time_is_preserved():
    from snapshot.events import build_event_stream
    frame = residual().rename(columns={"ts":"data_time","price_tick":"price"})
    frame["price"] /= 10000
    frame["received_time"] = frame.data_time + pd.Timedelta(milliseconds=20)
    actual = build_event_stream(*(frame.loc[frame.etype.eq(kind)] for kind in ("order","trade","cancel")))
    assert "received_ts" in actual
    np.testing.assert_array_equal((actual.received_ts-actual.ts).dt.total_seconds(),np.full(len(actual),0.02))


def test_price_uncertainty_is_local_to_required_formula_branches():
    source = residual()
    # Q != D1 makes both one-level price variants zero without a price value.
    projection = project_depth_match_events(source,submission_evidence={10:facts(price_tick=None,ord_type=None)})
    scores,_ = score_depth_match(projection)
    assert scores[0,2] == scores[0,3] == 0
    assert projection.R2.iloc[0] == -1


def test_unidentified_population_does_not_turn_partial_scores_into_stock_factors():
    frame = residual()
    frame.loc[frame.seq.eq(6),"ts"] += pd.Timedelta(milliseconds=10)
    projection = project_depth_match_events(frame)
    scores,_ = score_depth_match(projection)
    assert np.isfinite(scores).any()
    values,diag = aggregate_depth_match(projection)
    assert all(np.isnan(value) for value in values.values())
    assert not diag["population_observable"]


def test_raw_bank_contract_reports_fields_and_preserves_native_counts():
    from algobench.exchange_observability import require_original_submissions, OriginalSubmissionUnavailable
    with pytest.raises(OriginalSubmissionUnavailable) as caught:
        require_original_submissions(residual())
    assert caught.value.missing_by_field["submission_event_boundary"] == [10]
    assert caught.value.reconstruction_diagnostics["logical_orders"] == 4


def test_sse_sql_uses_the_existing_company_tables_and_exclusive_cutoff():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[3]/"scripts/run_open5m_cancel_phase_panel.py"
    spec = importlib.util.spec_from_file_location("sse_phase_source_test",path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    query=module.build_source_sql("2026-06-30",["600000","688981"])
    assert query.count("data_time<'2026-06-30 09:35:00'") == 3
    assert "FROM `order`" in query and "FROM trade" in query and "FROM cancel" in query


def test_live_audit_loads_the_production_raw_bank_registry():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[3]/"scripts/audit_sse_factor_inputs.py"
    spec = importlib.util.spec_from_file_location("sse_audit_source_test",path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    registry = module.target_registry()
    assert registry.formal_factor_ids
    assert len(registry.formal_factor_ids) == len(set(registry.formal_factor_ids))
    assert len(registry.registry_hash) == 64


def test_repeated_receipts_preserve_earliest_arrival_and_unique_cancel_events():
    frame = residual()
    frame["received_ts"] = frame.ts + pd.Timedelta(milliseconds=20)
    repeated = frame.iloc[[-1]].copy()
    repeated["received_ts"] += pd.Timedelta(milliseconds=30)
    duplicated = pd.concat([repeated,frame],ignore_index=True).sort_values("seq",kind="stable")
    actual = reconstruct_sse_orders(duplicated,window_spec=WINDOW)
    assert len(actual.events) == len(frame)
    assert actual.events.iloc[-1].received_ts == frame.iloc[-1].received_ts
    kwargs = dict(day="2026-06-30",code="600000",submission_evidence={10:facts()})
    reference = compute_cancel_phase_directions_stock_day(frame,**kwargs)
    candidate = compute_cancel_phase_directions_stock_day(duplicated,**kwargs)
    for side in ("buy","sell"):
        assert candidate[side][1]["cancel_events"] == reference[side][1]["cancel_events"]
        for column,value in reference[side][0].items():
            np.testing.assert_equal(candidate[side][0][column],value)


def test_future_evidence_payload_cannot_change_cutoff_results():
    replay = reconstruct_sse_orders(residual(),window_spec=WINDOW,
        submissions={999:facts(evidence_id="",qty=-1,ord_type="Z",
                              known_at=pd.Timestamp("2026-06-30 09:35:00"))})
    assert replay.orders[10].original_qty == 1000
    assert replay.orders[10].evidence is None


def test_snapshot_audit_checks_full_fingerprint_at_native_event_cut():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[3]/"scripts/audit_sse_factor_inputs.py"
    spec = importlib.util.spec_from_file_location("sse_snapshot_audit_test",path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    pad = lambda values: tuple((values+[0]*10)[:10])
    levels = (pad([100000,99900]),pad([300,500]),pad([100100]),pad([2000]))
    stamp = pd.Timestamp("2026-06-30 09:30:02").value
    fingerprint = (1,600,600*100000,800,2000,levels)
    # Both fingerprints have identical ten-level prices and quantities; the
    # second has an inconsistent full-depth total and must not match.
    wrong = (*fingerprint[:3],801,*fingerprint[4:])
    audit = module.SnapshotCutAudit([(stamp,fingerprint),(stamp,wrong)])
    reconstruct_sse_orders(residual(),window_spec=WINDOW,source_checkpoint=audit.consume)
    assert audit.diagnostics()["matching_snapshots"] == 1
    assert audit.diagnostics()["unique_event_cuts"] == 1
    assert audit.diagnostics()["unmatched_snapshots"] == 1


def test_published_residual_order_time_identifies_phase_without_extra_evidence():
    actual = compute_cancel_phase_directions_stock_day(residual(),day="2026-06-30",code="600000")
    expected = compute_cancel_phase_directions_stock_day(gold(residual()),day="2026-06-30",code="000001")
    for side in ("buy","sell"):
        assert actual[side][1]["all_columns_identified"]
        for column,value in expected[side][0].items():
            if column not in ("date","code"):
                np.testing.assert_equal(actual[side][0][column],value)
