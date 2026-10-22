"""原生沪市 v2 的公开订单事实与 v5 因子输入。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .sse_reconstruction import SSEReconstruction


FACT_COLUMNS = ('order_id', 'side', 'quantity', 'has_add', 'initial_quantity',
    'display_price', 'execution_price', 'first_time', 'initial_end_seq',
    'last_initial_time', 'removed_cancel_seq', 'complete')


def public_order_facts(replay: SSEReconstruction) -> pd.DataFrame:
    """按深市 public_order_facts 的 schema 投影 r2/r3 已认证的 W5 字段。"""
    if replay.replay_version != 'sse-native-resting-v2':
        raise ValueError('SSE public v5 requires sse-native-resting-v2')
    start = replay.day + pd.Timedelta(hours=9, minutes=30)
    rows = []
    for oid, order in replay.orders.items():
        if order.observed_qty <= 0:
            continue
        fills = [t for t in order.initial_trades if t[1] >= start]
        price = (float((max if order.side == 'B' else min)(t[3] for t in fills))
                 if fills else np.nan)
        first = pd.Timestamp(fills[0][1] if fills else order.first_ts)
        rows.append(dict(order_id=oid, side=order.side, quantity=int(order.observed_qty),
            has_add=order.native_add_seq is not None,
            initial_quantity=sum(t[2] for t in order.initial_trades),
            display_price=float(order.resting_price) if order.native_add_seq is not None else np.nan,
            execution_price=price, first_time=first, initial_end_seq=order.episode_closed_seq,
            last_initial_time=pd.Timestamp(fills[-1][1]) if fills else first,
            removed_cancel_seq=None, complete=order.episode_closed_seq is not None))
    return pd.DataFrame(rows, columns=FACT_COLUMNS).set_index('order_id', drop=False)
