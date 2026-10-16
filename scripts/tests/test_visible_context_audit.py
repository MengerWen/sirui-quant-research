from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
from algobench.formal_contexts import build_order_context_matrix
from algobench.formal_f63_scale_audit import build_scale_audit
from algobench.visible_candidate_policy import _ACTIVE
from test_formal_contexts import _order_inputs


@pytest.mark.parametrize('kind',('V','X'))
@pytest.mark.parametrize('version',(1,2))
def test_visible_neartouch_audit_uses_the_scored_public_qualification(kind,version):
    lifecycle,prestate,events,_ = _order_inputs()
    lifecycle['ord_type'] = kind
    lifecycle['submit_price_tick'] = np.nan
    prestate['best_bid_tick_pre'] = np.nan
    prestate['best_ask_tick_pre'] = np.nan
    policy = SimpleNamespace(pure_ids=frozenset(lifecycle.order_id),version=version,
        v1_marketability=lambda ids: np.ones(len(ids)))
    token = _ACTIVE.set(policy)
    try:
        contexts = build_order_context_matrix(lifecycle,prestate,events,depth_scale=900.,
            marketability_scale_ticks=2.8853900817779268,book_decay_ticks=4.328085122666891)
    finally:
        _ACTIVE.reset(token)
    position = contexts.ids.index('x06_passive_neartouch')
    np.testing.assert_array_equal(contexts.values[:,position],np.zeros(2))
    np.testing.assert_array_equal(contexts.coverage[:,position],np.ones(2,bool))
    aggregation = SimpleNamespace(order_id=contexts.order_ids,count_base_mask=np.ones(2,bool),
        buy_side_mask=np.array([True,False]),sell_side_mask=np.array([False,True]),window_count=2.)
    mechanisms = SimpleNamespace(order_ids=contexts.order_ids,union=np.array([.4,.8]),observable=np.array([True,False]))
    specification = dict(specification_id='f63_v2',scale_comparison=dict(reference_specification_id='f63_1tick'))
    frame,audit = build_scale_audit(contexts,mechanisms,aggregation,specification,2.8853900817779268)
    np.testing.assert_array_equal(frame.new_context,contexts.values[:,position])
    np.testing.assert_array_equal(frame.old_context,frame.new_context)
    np.testing.assert_array_equal(frame.old_coverage,contexts.coverage[:,position])
    np.testing.assert_array_equal(frame.new_coverage,contexts.coverage[:,position])
    assert audit['order_count'] == 2
