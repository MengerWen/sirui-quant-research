"""可见口径所需的原生委托初始处理块及撤单相邻证据。"""
from __future__ import annotations

import numpy as np
import pandas as pd


def szse_initial_processing(order, trade, cancel, *, day):
    """逐订单汇总初始主动成交；通道序号连续性和存储时间分别保留。"""
    tables = (order, trade, cancel)
    if len(set().union(*(set(f.channel_no) for f in tables))) > 1:
        raise ValueError('one channel is required')
    if len(set().union(*(set(f.code.astype(str)) for f in tables))) != 1:
        raise ValueError('one security is required')
    cutoff = pd.Timestamp(day + ' 09:35:00')
    if any(pd.to_datetime(f.data_time).ge(cutoff).any() for f in tables):
        raise ValueError('source reaches the exclusive cutoff')
    if order.order_id.duplicated().any():
        raise ValueError('duplicate order identity')
    seq = pd.concat([f.seq for f in tables], ignore_index=True)
    if seq.duplicated().any():
        raise ValueError('duplicate native event sequence')
    orders = order.sort_values('seq', kind='stable').reset_index(drop=True).copy()
    index = pd.Index(orders.order_id)
    source_seq = orders.seq.to_numpy(np.int64)
    bid = index.get_indexer(trade.bid_id)
    ask = index.get_indexer(trade.ask_id)
    known = (bid >= 0) & (ask >= 0)
    times = pd.to_datetime(trade.data_time)
    continuous = times.ge(day + ' 09:30:00') & times.lt(cutoff)
    valid = known & continuous.to_numpy()
    positions = np.flatnonzero(valid)
    newer_bid = source_seq[bid[positions]] > source_seq[ask[positions]]
    active = np.where(newer_bid, trade.bid_id.to_numpy()[positions], trade.ask_id.to_numpy()[positions])
    executions = pd.DataFrame(dict(order_id=active,
        qty=trade.qty.to_numpy(np.int64)[positions], price=trade.price.to_numpy()[positions],
        seq=trade.seq.to_numpy(np.int64)[positions], data_time=times.to_numpy()[positions]))
    if len(executions):
        runs = executions.sort_values('seq', kind='stable').groupby('order_id').agg(
            initial_quantity=('qty', 'sum'), initial_levels=('price', 'nunique'),
            initial_messages=('seq', 'size'), initial_end_seq=('seq', 'max'),
            initial_end_time=('data_time', 'last'))
    else:
        runs = pd.DataFrame(columns=['initial_quantity', 'initial_levels', 'initial_messages',
                                     'initial_end_seq', 'initial_end_time'])
        runs.index.name = 'order_id'
    result = orders.merge(runs, on='order_id', how='left', validate='one_to_one')
    for field in ('initial_quantity', 'initial_levels', 'initial_messages'):
        result[field] = result[field].fillna(0).astype('int64')
    result['initial_end_seq'] = result.initial_end_seq.fillna(result.seq).astype('int64')
    result['initial_end_time'] = pd.to_datetime(result.initial_end_time).fillna(pd.to_datetime(result.data_time))
    result['initial_block_contiguous'] = result.initial_end_seq.sub(result.seq).eq(result.initial_messages)
    result['ord_type'] = result.ord_type.map(lambda x: x.decode('ascii') if isinstance(x, bytes) else str(x)).str.upper()
    result.attrs['trade_messages_with_unknown_order_reference'] = int((~known & continuous.to_numpy()).sum())
    return result


def szse_cancel_adjacency(order, trade, cancel, *, day):
    """返回已知类型对照的分布；不凭该分布拟合撤单原因。"""
    initial = szse_initial_processing(order, trade, cancel, day=day)
    c = cancel.merge(initial[['order_id', 'ord_type', 'qty', 'initial_quantity', 'initial_levels',
        'initial_end_seq', 'initial_end_time', 'initial_block_contiguous']],
        on='order_id', how='left', suffixes=('_cancel', '_order'), validate='many_to_one')
    c = c.loc[pd.to_datetime(c.data_time).ge(day + ' 09:30:00')].copy()
    c['native_gap'] = c.seq - c.initial_end_seq
    c['time_delta_ns'] = (pd.to_datetime(c.data_time) - c.initial_end_time).astype('timedelta64[ns]').astype('int64')
    c['native_adjacent'] = c.native_gap.eq(1)
    c['same_timestamp'] = c.time_delta_ns.eq(0)
    c['adjacent_same_initial_block'] = c.native_adjacent & c.same_timestamp & c.initial_block_contiguous.fillna(False)
    c['full_remainder'] = c.qty_cancel.eq(c.qty_order - c.initial_quantity)

    def distribution(frame):
        gaps = frame.native_gap
        delta = frame.time_delta_ns.to_numpy(np.int64) / 1e6
        return dict(messages=len(frame), orders=int(frame.order_id.nunique()),
            native_adjacent=int(frame.native_adjacent.sum()), same_timestamp=int(frame.same_timestamp.sum()),
            adjacent_same_initial_block=int(frame.adjacent_same_initial_block.sum()),
            full_remainder=int(frame.full_remainder.sum()),
            native_gap_bins={
                'negative_or_zero': int(gaps.le(0).sum()), '1': int(gaps.eq(1).sum()),
                '2': int(gaps.eq(2).sum()), '3_to_10': int(gaps.between(3, 10).sum()),
                '11_to_100': int(gaps.between(11, 100).sum()), 'over_100': int(gaps.gt(100).sum())},
            time_delta_ms_quantiles={str(q): float(np.quantile(delta, q)) for q in (0, .5, .99, 1)} if len(delta) else {})

    first = c.sort_values('seq', kind='stable').drop_duplicates('order_id')
    multi = first.loc[first.ord_type.eq('M') & first.initial_levels.ge(2)]
    limits = c.loc[c.ord_type.eq('L')]
    return dict(code=str(initial.code.iloc[0]) if len(initial) else None,
        orders=len(initial), cancel_messages=len(c),
        unknown_cancel_references=int(c.ord_type.isna().sum()),
        unknown_trade_references=initial.attrs['trade_messages_with_unknown_order_reference'],
        multi_level_M=distribution(multi), L=distribution(limits))
