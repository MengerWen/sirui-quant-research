"""v3 验收的数据合同拒绝及原生排队冲击敏感性；不改变生产定义。"""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import numpy as np
import pandas as pd


DATA_REJECTIONS = frozenset((
    'corrected replay has unknown order references',
    'corrected replay has source limit_price violations',
    'corrected replay has noncontiguous initial matching blocks',
    'corrected replay has uncertain or ambiguous order types',
    'corrected replay has conflicting market-order resting prices',
    'corrected replay requires closure of every terminal matching block',
))


class UnavailableStockDay(Exception):
    def __init__(self, reason, evidence):
        super().__init__(reason)
        self.evidence = evidence


def validate_stock_day(raw, events, plan, options, day):
    from snapshot.replay.options import validate_replay_plan
    try:
        validate_replay_plan(options, plan, events=events)
    except ValueError as error:
        if str(error) not in DATA_REJECTIONS:
            raise
        order, trade, cancel = raw
        ids = pd.Index(order.order_id)
        absent = ~trade.bid_id.isin(ids) | ~trade.ask_id.isin(ids)
        rows = trade.loc[absent]
        missing = sorted(set(rows.loc[~rows.bid_id.isin(ids), 'bid_id'])
                         | set(rows.loc[~rows.ask_id.isin(ids), 'ask_id']))
        stamps = pd.to_datetime(rows.data_time,format='mixed')
        inside = stamps.ge(day+' 09:30:00') & stamps.lt(day+' 09:35:00')
        evidence = dict(source_rows=dict(order=len(order), trade=len(trade), cancel=len(cancel)),
            missing_order_ids=[int(oid) for oid in missing], missing_trade_rows=len(rows),
            missing_trade_rows_in_window=int(inside.sum()),
            first_time=str(stamps.min()) if len(rows) else None,
            last_time=str(stamps.max()) if len(rows) else None,
            plan={k:v for k,v in plan.diagnostics.items() if isinstance(v,(str,int,float,bool))})
        raise UnavailableStockDay(str(error), evidence) from error


def queue_evidence_frame(frame, facts):
    projected = frame.copy(deep=False)
    initial = frame.action_order_id.map(facts.initial_quantity).fillna(0).to_numpy(float)
    has_add = frame.action_order_id.map(facts.has_add).fillna(False).to_numpy(bool)
    return projected.assign(visible_initial_quantity=initial, visible_has_add=has_add)


def queue_categories(frame, facts, native_strength):
    selected = native_strength > 0
    initial = frame.action_order_id.map(facts.initial_quantity).fillna(0).to_numpy(float)
    add = frame.action_order_id.map(facts.has_add).fillna(False).to_numpy(bool)
    quantity = pd.to_numeric(frame.qty).to_numpy(float)
    category = np.where((initial == 0) & add, 'passive', np.where((initial>0) & add,
        'partial_then_rest',np.where(initial==quantity,'fully_immediate','other_unrested')))
    rows = []
    for name in ('fully_immediate','partial_then_rest','passive','other_unrested'):
        for side in ('B','S'):
            mask = selected & (category == name) & frame.action_side.eq(side).to_numpy()
            rows.append(dict(category=name, side=side, events=int(mask.sum()),
                             strength=float(native_strength[mask].sum())))
    return rows


@contextmanager
def queue_residual_only(facts, diagnostics):
    """仅改原生队列冲击数量，价格、类型、上下文及 union 保持原生。"""
    import algobench.formal_impacts as impacts
    original = impacts._queue_dilution_arrays
    original_scalar = impacts._queue_dilution
    seen = set()

    def arrays(frame, *, public_order_behavior=False):
        if public_order_behavior:
            raise ValueError('W7 requires native input options')
        side, strength = original(frame)
        positions = np.flatnonzero(strength>0)
        keys = (list(frame.iloc[positions][['code','channel_no','seq']].itertuples(index=False,name=None))
                if {'code','channel_no','seq'}.issubset(frame.columns) else frame.index[positions].tolist())
        measured = np.zeros(len(frame),float)
        for position,key in zip(positions,keys):
            if key not in seen:
                seen.add(key)
                measured[position] = strength[position]
        if measured.any():
            diagnostics.extend(queue_categories(frame, facts, measured))
        return original(queue_evidence_frame(frame, facts), public_order_behavior=True)

    def scalar(row):
        oid = int(row.action_order_id)
        if oid not in facts.index or not facts.loc[oid,'has_add']:
            return '', 0.
        changed = row.copy()
        changed['qty'] = max(float(row.qty)-float(facts.loc[oid,'initial_quantity']),0.)
        return original_scalar(changed)

    with patch.object(impacts,'_queue_dilution_arrays',arrays), patch.object(impacts,'_queue_dilution',scalar):
        yield
