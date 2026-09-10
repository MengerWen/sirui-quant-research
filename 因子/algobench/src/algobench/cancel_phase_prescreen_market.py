"""事件后盘口更新在同时间戳最后序号生效；网格和区间均因果。"""
from __future__ import annotations
import numpy as np
import pandas as pd
from .event_prestate_accel import njit


def attach_numeric_events(canonical):
    """通过值域检查后共享规范化数值列；不适用的输入走原有入口。"""
    from dataclasses import replace
    from .event_windows import CanonicalEventArrays
    f=canonical.frame
    if f.empty or canonical.event_arrays is not None:return canonical
    kind=f.etype.map({'order':0,'trade':1,'cancel':2})
    sides=f.side.map({'B':1,'S':-1})
    types=f.ord_type.replace('','L').map({'L':0,'M':1,'U':2})
    orders=f.etype.eq('order')
    if kind.isna().any() or sides[orders].isna().any() or types[orders].isna().any():return canonical
    arrays=CanonicalEventArrays(kind=kind.to_numpy(np.int8),evidence=f.formal_view.eq('evidence').to_numpy(bool),
        ts_ns=f.ts.to_numpy('datetime64[ns]').astype(np.int64,copy=False),
        side=sides.fillna(0).to_numpy(np.int8),ord_type=types.fillna(0).to_numpy(np.int8),
        **{k:f[k].to_numpy(np.int64,copy=False) for k in ('seq','event_pos','qty','price_tick','order_id','bid_id','ask_id')})
    return replace(canonical,event_arrays=arrays)


@njit(cache=True)
def _trade_directions(kind, seq, order_slot, bid_slot, ask_slot, sides, types, prices, qty, quotes, norders):
    submitted = np.full(norders, -1, np.int64)
    last = np.full(norders, -1, np.int64)
    remaining = np.zeros(norders, np.int64)
    result = np.zeros(len(kind), np.int8)
    for i in range(len(kind)):
        if kind[i] == 0:
            s = order_slot[i]
            if submitted[s] >= 0: raise ValueError('duplicate book order')
            submitted[s] = i; last[s] = i; remaining[s] = qty[i]
        elif kind[i] == 1:
            b, a = bid_slot[i], ask_slot[i]
            if b < 0 or a < 0 or submitted[b] < 0 or submitted[a] < 0: continue
            bp, ap = submitted[b], submitted[a]
            if sides[bp] != 1 or sides[ap] != -1: continue
            s = b if bp > ap else a
            p = submitted[s]
            known = p > 0 and last[s] == i-1 and remaining[b] >= qty[i] and remaining[a] >= qty[i]
            if known: known=seq[i]-seq[last[s]]==1
            if known:
                bid, ask = quotes[p-1, 0], quotes[p-1, 3]
                opponent = ask if sides[p] == 1 else bid
                crosses = prices[p] >= opponent if sides[p] == 1 else prices[p] <= opponent
                known = bid > 0 and ask > bid and (types[p] == 1 or (types[p] == 0 and crosses))
            if known: result[i] = sides[p]; last[s] = i
            remaining[b] -= qty[i]; remaining[a] -= qty[i]
        else:
            s = order_slot[i]
            if s >= 0: remaining[s] -= qty[i]; last[s] = -1
    return result


def identify_trade_direction(frame, quotes, arrays=None,order_index=None):
    if arrays is not None and order_index is not None:
        # 空类型与 U 均不提供主动成交方向证据。
        types=arrays.ord_type.copy()
        types[~frame.ord_type.isin(('L','M')).to_numpy()]=-1
        return _trade_directions(arrays.kind,arrays.seq,order_index.order_slot,order_index.bid_slot,
            order_index.ask_slot,arrays.side,types,arrays.price_tick,arrays.qty,quotes,len(order_index.keys))
    keys = np.sort(frame.loc[frame.etype.eq('order'), 'order_id'].unique())
    def slots(name):
        values = frame[name].to_numpy(np.int64)
        p = np.searchsorted(keys, values)
        ok = p < len(keys)
        if len(keys): ok &= keys[np.minimum(p,len(keys)-1)] == values
        return np.where(ok, p, -1).astype(np.int64)
    kind = frame.etype.map({'order':0,'trade':1,'cancel':2}).to_numpy(np.int8) if arrays is None else arrays.kind
    sides = frame.side.map({'B':1,'S':-1}).fillna(0).to_numpy(np.int8) if arrays is None else arrays.side
    types = frame.ord_type.map({'L':0,'M':1}).fillna(-1).to_numpy(np.int8)
    return _trade_directions(kind, frame.seq.to_numpy(np.int64), slots('order_id'),slots('bid_id'),slots('ask_id'),
        sides,types,frame.price_tick.to_numpy(np.int64),frame.qty.to_numpy(np.int64),quotes,len(keys))


def quote_statistics(ts_ns, seq, values, *, start_ns, expiry_ns=1_000_000_000):
    ts, seq, values = np.asarray(ts_ns), np.asarray(seq), np.asarray(values)
    if len(ts) != len(seq) or values.shape != (len(ts), 6): raise ValueError('unaligned quote checkpoints')
    end = start_ns + 300_000_000_000
    keep = ts < end
    ts, seq, values = ts[keep], seq[keep], values[keep]
    if np.any(ts[1:]<ts[:-1]) or np.any((ts[1:]==ts[:-1])&(seq[1:]<seq[:-1])):
        order = np.lexsort((seq, ts))
        ts, values = ts[order], values[order]
    # 相同时间戳的中间盘口没有正时长，网格取该时刻最后一次更新。
    final = np.r_[ts[1:] != ts[:-1], True] if len(ts) else np.array([], bool)
    ts, values = ts[final], values[final]
    grid = start_ns + np.arange(300, dtype=np.int64)*1_000_000_000
    valid_grid = np.zeros(300, bool); mid_grid = np.full(300, np.nan)
    row = dict(rv=np.nan, rv_squared=np.nan, rv_pair_coverage=0., quote_grid_coverage=0.,
               spread_relative=np.nan, best_depth=np.nan, depth_imbalance=np.nan,
               quote_valid_seconds=0., quote_status='unobservable')
    if not len(ts): return row, mid_grid, valid_grid
    bid, bq, ask, aq = (values[:, i].astype(float) for i in (0, 1, 3, 4))
    valid = (bid > 0) & (ask > bid) & (bq > 0) & (aq > 0)
    mid = (bid + ask)/2
    source = np.searchsorted(ts, grid, side='right')-1
    safe = np.maximum(source, 0)
    valid_grid = (source >= 0) & valid[safe] & (grid - ts[safe] < expiry_ns)
    mid_grid[valid_grid] = mid[safe[valid_grid]]
    pairs = valid_grid[1:] & valid_grid[:-1]
    coverage = pairs.mean()
    if coverage >= .8:
        delta = np.log(mid_grid[1:][pairs])-np.log(mid_grid[:-1][pairs])
        row['rv_squared'] = float(delta @ delta); row['rv'] = float(np.sqrt(delta @ delta))
    row['rv_pair_coverage'] = float(coverage); row['quote_grid_coverage'] = float(valid_grid.mean())
    next_ts = np.r_[ts[1:], end]
    duration = np.maximum(0, np.minimum(np.minimum(next_ts, ts+expiry_ns), end) - np.maximum(ts, start_ns))
    duration = np.where(valid, duration, 0).astype(float)/1e9
    total = duration.sum()
    row['quote_valid_seconds'] = float(total)
    if total > 0:
        for name, value in (('spread_relative',(ask-bid)/np.where(mid > 0, mid, 1)),
                            ('best_depth',bq+aq), ('depth_imbalance',(bq-aq)/np.maximum(bq+aq, 1))):
            row[name] = float(np.sum(value*duration)/total)
        row['quote_status'] = 'observed' if coverage >= .8 else 'insufficient_rv_coverage'
    return row, mid_grid, valid_grid


def market_states(canonical, windows, *, day,order_index=None):
    from .event_prestate_accel import build_event_prestate_with_depth_accelerated
    start = pd.Timestamp(day+' 09:30:00').value
    events = canonical.frame
    frame = events.loc[events.ts.ge(pd.Timestamp(day+' 09:30:00')) & events.ts.lt(pd.Timestamp(day+' 09:35:00'))]
    if not events.empty and events.channel_no.nunique() != 1:
        raise ValueError('multi-channel book requires a verified channel merge contract')
    replay = build_event_prestate_with_depth_accelerated(windows, top_n=0,
        event_prestate_columns=(), emitted_event_legs=(), include_future=False)
    if replay is None:
        if len(events) and events.loc[events.etype.eq('order'), 'price_tick'].gt(0).any():
            raise ValueError('shared causal replay rejected nonempty book input')
        quotes = quote_statistics(np.array([], np.int64),np.array([], np.int64),np.empty((0,6)),start_ns=start)
    else:
        _, checkpoints = replay
        quotes = quote_statistics(checkpoints.ts_ns, checkpoints.seq, checkpoints.values, start_ns=start)
    trade_direction = np.zeros(len(events), dtype=np.int8) if replay is None else identify_trade_direction(events, checkpoints.values,canonical.event_arrays,order_index)
    direction_series = pd.Series(trade_direction, index=events.index)
    result, mid, mask = quotes
    trades = frame.loc[frame.etype.eq('trade')]
    ts=trades.ts.to_numpy('datetime64[ns]').view(np.int64);seq=trades.seq.to_numpy()
    if np.any(ts[1:]<ts[:-1]) or np.any((ts[1:]==ts[:-1])&(seq[1:]<seq[:-1])):
        trades=trades.sort_values(['ts','seq'],kind='stable')
    valid = trades.price_tick.gt(0) & trades.qty.gt(0)
    trades = trades.loc[valid]
    result.update(raw_order_messages=int(frame.etype.eq('order').sum()),
        raw_cancel_messages=int(frame.etype.eq('cancel').sum()), trade_count=len(trades),
        trade_amount=float((trades.price_tick.astype(float)/10000 * trades.qty).sum()),
        price=np.nan, first_price=np.nan, first_trade_ns=None, last_trade_ns=None,
        return_5m=np.nan, price_direction=np.nan, volume_imbalance=np.nan,
        trade_direction_coverage=np.nan, tick_price=.01,
        direction_method='referenced order sides, contiguous submission/execution, order type and causal submission BBO; unknown excluded',
        daily_open_return_proxy=np.nan, daily_open_proxy_status='not_in_L2_input')
    if len(trades):
        first,last=trades.iloc[0],trades.iloc[-1]
        result.update(price=float(last.price_tick/10000),first_price=float(first.price_tick/10000),
            first_trade_ns=int(first.ts.value),last_trade_ns=int(last.ts.value),
            return_5m=float(last.price_tick/first.price_tick-1),
            price_direction=float(0 if abs(last.price_tick-first.price_tick)<=100 else np.sign(last.price_tick-first.price_tick)))
        directions=direction_series.loc[trades.index].to_numpy()
        known=directions!=0; amount=trades.qty.to_numpy(float)
        denom=float(amount[known].sum())
        result['trade_direction_coverage']=float(denom/amount.sum())
        if denom>0:
            result['volume_imbalance']=float(np.sum(directions[known]*amount[known])/denom)
    reference=events.head(200).copy()
    if replay is not None:
        for i in range(6): reference[f'checkpoint_{i}']=checkpoints.values[:len(reference),i]
    return result, mid, mask, reference
