"""有界研究的独立标量参照；不参与正式采集或参数估计。"""
from collections import Counter
import math

import numpy as np
import pandas as pd


def verify_public_entry_scalar(value, *, quote, window_spec, sample):
    """逐订单复核公开软分支身份、状态和距离，返回有界计数。"""
    from algobench.formal_public_marketability_calibration import CATEGORIES
    pre = value.event_prestate.loc[value.event_prestate.event_leg.eq('order')].set_index('action_order_id')
    start=pd.Timestamp(quote.date+' '+str(window_spec.evidence_start))
    end=pd.Timestamp(quote.date+' '+str(window_spec.evidence_end_exclusive))
    counts=Counter(dict.fromkeys(CATEGORIES,0))
    rows=[]
    for order in value.lifecycle.itertuples(index=False):
        if not start<=order.submit_ts<end:
            continue
        if not order.visible_has_add:
            category,gap='pure_execution',math.nan
        elif order.visible_initial_quantity>0:
            category,gap='displayed_initial_execution',math.nan
        else:
            state=pre.loc[order.order_id]
            opponent=state.best_ask_tick_pre if order.side=='B' else state.best_bid_tick_pre
            if pd.isna(opponent):
                category,gap='soft_missing_opponent',math.nan
            else:
                difference=(float(opponent)-float(order.submit_price_tick))*(1 if order.side=='B' else -1)
                gap=max(difference/quote.raw_units_per_tick,0.)
                category='soft_positive' if gap>0 else 'soft_zero'
        counts[category]+=1
        rows.append((int(order.order_id),category,gap))
    if dict(counts)!=sample.summary['counts']:
        raise ValueError('independent scalar public-entry counts differ')
    if sample.observations is None:
        raise ValueError('scalar validation requires in-memory order observations')
    actual=sample.observations
    if actual.order_id.tolist()!=[r[0] for r in rows] or actual.category.tolist()!=[r[1] for r in rows]:
        raise ValueError('independent scalar public-entry identities or states differ')
    np.testing.assert_allclose(actual.gap_ticks,[r[2] for r in rows],rtol=0,atol=0,equal_nan=True)
    return dict(status='passed',orders=len(rows),comparison='per_order_identity_state_gap_exact')
