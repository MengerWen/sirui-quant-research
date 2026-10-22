"""Explicit SSE terminal closure preserves v1 facts and quantity uncertainty."""
from dataclasses import asdict
import hashlib
import json
import pickle
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import certify_sse_native_replay_r2 as cert
from snapshot.replay.options import (ReplayOptions,DEFAULT_REPLAY_OPTIONS,NATIVE_SSE_REPLAY,
    NATIVE_SSE_CUTOFF_REPLAY,SSE_CUTOFF_CLOSURE_CONTRACT)
from snapshot.sse_orderbook import SSEOrderBook
from algobench.sse_reconstruction import reconstruct_sse_orders


def event(seq,kind,**fields):
    return dict(code='600000',channel_no=1,seq=seq,etype=kind,ts=pd.Timestamp('2026-06-01 09:34:59.990'),
        order_id=0,bid_id=0,ask_id=0,side='',ord_type='',qty=0,price_tick=0)|fields


def tail(*,exhausted=True,successor=False):
    frame=pd.DataFrame([event(1,'order',order_id=1,side='S',ord_type='L',qty=100,price_tick=100000),
        event(2,'trade',bid_id=2,ask_id=1,side='B',qty=100 if exhausted else 50,price_tick=100000)])
    if successor:
        frame=pd.concat([frame,pd.DataFrame([event(3,'order',order_id=3,side='B',ord_type='L',qty=100,price_tick=99900)])],ignore_index=True)
    return frame


def test_v2_closes_at_last_observed_sequence_and_keeps_original_quantity_unknown():
    frame=tail()
    v1=reconstruct_sse_orders(frame,window_spec=cert.SPEC,replay_options=ReplayOptions(NATIVE_SSE_REPLAY,True))
    v2=reconstruct_sse_orders(frame,window_spec=cert.SPEC,replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY,True))
    assert v1.orders[2].episode_closed_seq is None
    assert v2.orders[2].episode_closed_seq==2
    assert v1.orders[2].original_qty is v2.orders[2].original_qty is None
    before,after=asdict(v1.orders[2]),asdict(v2.orders[2])
    before['episode_closed_seq']=after['episode_closed_seq']
    assert before==after
    np.testing.assert_array_equal(v1.checkpoints,v2.checkpoints)
    pd.testing.assert_frame_equal(v1.events,v2.events)


def test_midstream_closure_and_explicit_v1_are_bitwise_unchanged():
    frame=tail(successor=True)
    default=reconstruct_sse_orders(frame,window_spec=cert.SPEC)
    explicit=reconstruct_sse_orders(frame,window_spec=cert.SPEC,replay_options=ReplayOptions(NATIVE_SSE_REPLAY,True))
    v2=reconstruct_sse_orders(frame,window_spec=cert.SPEC,replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY,True))
    assert hashlib.sha256(pickle.dumps(default)).digest()==hashlib.sha256(pickle.dumps(v2)).digest()
    assert default.orders == explicit.orders
    np.testing.assert_array_equal(default.checkpoints, explicit.checkpoints)
    assert v2.orders[2].episode_closed_seq==3


def test_nonexhausting_tail_closes_without_changing_identified_quantity():
    frame=tail(exhausted=False)
    v2=reconstruct_sse_orders(frame,window_spec=cert.SPEC,replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY,True))
    assert v2.orders[2].episode_closed_seq==2
    assert v2.orders[2].original_qty==50


def test_default_metadata_uses_v2_and_szse_still_uses_v6():
    options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=True)
    expected=dict(version='sse-native-resting-v2',post_event_hold=True,fix_a=False,fix_c=False,
        temporal_state_contract='post-event-hold-grid-lag-v1',terminal_closure_contract='same-channel-native-successor-v1',
        trade_price_source='execution-v1',input_quality_contract='native-resting-passive-ledger-v1',
        sse_cutoff_closure_contract=SSE_CUTOFF_CLOSURE_CONTRACT)
    assert json.dumps(options.metadata(),sort_keys=True)==json.dumps(expected,sort_keys=True)
    explicit=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY,True)
    assert explicit.sse_cutoff_closure==SSE_CUTOFF_CLOSURE_CONTRACT
    assert DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).version == 'szse-matching-episodes-v6'
    assert DEFAULT_REPLAY_OPTIONS.metadata()['market_contracts']['XSHG'] == NATIVE_SSE_CUTOFF_REPLAY
    value = reconstruct_sse_orders(tail(), window_spec=cert.SPEC)
    assert value.diagnostics()['replay_contract'] == NATIVE_SSE_CUTOFF_REPLAY
    assert value.diagnostics()['cutoff_truncation_diagnostics'] == dict(
        contract=SSE_CUTOFF_CLOSURE_CONTRACT, blocks=1, observed_quantity=100)
    with pytest.raises(ValueError):
        explicit.resolve(is_sse=False)


def test_v1_stream_finalization_is_a_noop_and_v2_does_not_synthesize_a_successor():
    book=SSEOrderBook()
    for row in tail().itertuples(index=False):
        book.apply_source_event(row)
    before=pickle.dumps(book)
    assert book.finalize_source_stream(last_seq=2)=={}
    assert pickle.dumps(book)==before
    proofs=book.finalize_source_stream(last_seq=2,contract=SSE_CUTOFF_CLOSURE_CONTRACT)
    assert proofs[2]['end_seq']==2
    assert proofs[2]['basis']=='截止前同时间戳撮合'
    assert book.finalize_source_stream(last_seq=2,contract=SSE_CUTOFF_CLOSURE_CONTRACT)=={}
