from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.visible_candidate_policy import VisibleCandidatePolicy
from algobench.formal_window_states_v2 import build_window_states_v2


def observations():
    seq=np.arange(3,15)
    actual=np.where(seq%2,10.,9.99)
    visible=SimpleNamespace(
        order=pd.DataFrame(dict(order_id=[1,2],seq=[1,2],visible_has_add=[True,True])),
        trade=pd.DataFrame(dict(seq=seq,bid_id=1,ask_id=2,price=actual)),price_contexts={})
    policy=VisibleCandidatePolicy(visible,day='2026-06-30',code='000001',metadata={})
    rows=pd.DataFrame(dict(ts=pd.date_range('2026-06-30 09:30:00',periods=12,freq='s'),
        seq=seq,event_pos=seq,event_leg='trade_bid',price_tick=0,
        best_bid_tick_pre=99900,best_ask_tick_pre=100000,best_bid_qty_pre=100,best_ask_qty_pre=100,
        bid_depth_topn_pre=100,ask_depth_topn_pre=100,last_trade_direction_pre=1))
    return policy,rows


def evaluate(rows):
    return build_window_states_v2(rows,lambda_rv=.01,bid_depth_scale=100,ask_depth_scale=100,
        raw_units_per_tick=100,state_ids=('z07_trade_direction_price_change_alignment',))


def test_visible_alignment_uses_actual_trade_price_and_direction():
    policy,rows=observations()
    original=rows.copy(deep=True)
    assert not evaluate(rows).coverage[0]
    with policy.activate():
        result=evaluate(rows)
    assert result.coverage[0]
    assert result.telemetry['valid_trade_pairs']==11
    assert result.values[0]==pytest.approx(1/11)
    pd.testing.assert_frame_equal(rows,original)
    assert not evaluate(rows).coverage[0]


def test_visible_window_requires_matching_public_trade_identity():
    policy,rows=observations()
    rows.loc[0,'seq']=999
    with policy.activate(),pytest.raises(ValueError,match='成交'):
        evaluate(rows)


def test_v1_window_keeps_its_registered_observation():
    policy,rows=observations()
    policy.version=1
    with policy.activate():
        assert not evaluate(rows).coverage[0]
