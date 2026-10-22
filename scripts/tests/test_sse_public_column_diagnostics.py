import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from diagnose_sse_public_columns import decompose
from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER


def test_union_exclusion_retained_scores_and_context_form_exact_directional_contribution():
    ids=np.array([1,2])
    axis=SimpleNamespace(order_id=ids,count_base_mask=np.array([True,True]),
        buy_side_mask=np.array([True,True]),sell_side_mask=np.array([False,False]))
    scores={m:np.zeros(2) for m in FORMAL_SCORER_MEMBER_ORDER}
    scores['f14_pricesave_c']=np.array([.7,0.])
    scores['f13_refresh_c']=np.array([.2,.4])
    column='f63_algo_neartouch__side_buy__den_all_orders__win_0930_0935'
    def info(a,b):
        return dict(a=np.array(a),b=np.array(b),numerator=np.array(a)*np.array(b),denominator=2.,
            kind='union_context',zero_activity=False,inferred_b=False,
            a_reason='union A propagation',b_reason='public context x06')
    left=dict(bank=dict(aggregation_context=axis,scorer_scores=scores),
              products={column:info([.7,.4],[.5,.2])})
    right=dict(bank=dict(aggregation_context=axis),products={column:info([.5,.4],[.5,.5])})
    time=pd.Timestamp('2026-06-30 09:30:00')
    facts=pd.DataFrame(dict(order_id=ids,has_add=True,quantity=100,display_price=100.,
        execution_price=np.nan,first_time=time)).set_index('order_id',drop=False)
    replay=SimpleNamespace(lifecycle=pd.DataFrame(dict(order_id=ids,ord_type='L',
        effective_price_tick_pre=100.,submit_qty=100.,submit_ts=time)))
    rows,checks=decompose('000001','px',left,right,facts,replay)
    by_reason={row['reason']:row for row in rows}
    excluded=next(row for reason,row in by_reason.items() if reason.startswith('union A excludes'))
    assert excluded['orders']==1
    assert excluded['score_difference']==pytest.approx(-.125)
    assert by_reason['retained member public-score propagation']['score_difference']==pytest.approx(.075)
    assert by_reason['public context x06']['score_difference']==pytest.approx(.06)
    assert sum(r['score_difference'] for r in rows)==pytest.approx(.01)
    assert checks[0]['closure_maximum']<1e-15


@pytest.mark.parametrize('column',[
    'f105_queue_competition__side_buy__den_all_orders__win_0930_0935',
    'f110_taker_buy_pressure__side_sell__den_all_orders__win_0930_0935',
    'f111_taker_sell_pressure__side_buy__den_all_orders__win_0930_0935',
    'f112_trend_execution_buy__side_sell__den_all_orders__win_0930_0935',
    'f113_trend_execution_sell__side_buy__den_all_orders__win_0930_0935',
    'f114_counterflow_buy_liquidity__side_sell__den_all_orders__win_0930_0935',
    'f115_counterflow_sell_liquidity__side_buy__den_all_orders__win_0930_0935',
    'f66_algo_ofi8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935',
    'f81_algo_recent_jump_eventmatch_c__side_sell__den_all_orders__win_0930_0935',
])
def test_static_independent_and_directional_zero_columns_keep_their_identity(column):
    from algobench.sse_visible_v3 import public_revision_reasons
    assert public_revision_reasons(column)==[]
