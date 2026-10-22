"""SZSE publication masking for independent original-order truth validation."""
from __future__ import annotations
import numpy as np
import pandas as pd
ORDER_COLUMNS = ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"]
TRADE_COLUMNS = ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "bid_id", "ask_id"]
CANCEL_COLUMNS = ["seq", "channel_no", "code", "qty", "data_time", "received_time", "side", "order_id"]

def _text(series):
    return series.map(lambda v: v.decode("ascii", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)).str.upper()

def _continuous(ts: pd.Series) -> np.ndarray:
    s = ts.dt.hour * 3600 + ts.dt.minute * 60 + ts.dt.second
    return ((s >= 34200) & (s <= 41400) | (s >= 46800) & (s < 53820)).to_numpy()

def _resolve_own_best(frames,own_ids,proved_prices):
    """Resolve U prices in the published book including converted M residuals."""
    from snapshot.events import build_event_stream
    from snapshot.orderbook import OrderBook
    book=OrderBook(strict=False);prices={};unrested=set()
    events=build_event_stream(*frames)
    source=[c for c in events if c!='received_ts']
    events=events.sort_values('received_ts',kind='stable').drop_duplicates(source).sort_values('seq',kind='stable')
    for row in events.itertuples(index=False):
        if row.evtype=='order':
            oid=int(row.order_id);price=int(row.price_i)
            if oid in own_ids:
                price=proved_prices.get(oid,book.best_price(row.side))
                if price is None:unrested.add(oid);continue
                prices[oid]=price
            book.apply_order(oid,row.side,price,row.qty,'L')
        elif row.evtype=='trade':book.apply_trade(row.bid_id,row.ask_id,row.qty)
        elif int(row.order_id) not in unrested:book.apply_cancel(row.order_id,row.qty)
    order,trade,cancel=frames
    order=order.loc[~order.order_id.isin(unrested)].copy()
    own=order.order_id.isin(prices)
    order.loc[own,'price']=order.loc[own,'order_id'].map(prices)/10000
    cancel=cancel.loc[~cancel.order_id.isin(unrested)].copy()
    return [order,trade,cancel],len(unrested)

def szse_to_sse_publication(order, trade, cancel, *, replay_plan=None):
    from algobench.paths import ensure_reuse_paths

    ensure_reuse_paths()

    order = order.sort_values("seq").reset_index(drop=True)
    trade = trade.sort_values("seq").reset_index(drop=True)
    cancel = cancel.sort_values("seq").reset_index(drop=True)
    if replay_plan is None and len(order):
        from .szse_replay import ReplayPlan
        from .replay_options import ReplayOptions, OBSERVABLE_REPLAY
        options = ReplayOptions(OBSERVABLE_REPLAY, True)
        replay_plan = ReplayPlan.from_tables(order, trade, cancel,
            day=str(pd.Timestamp(order.data_time.iloc[0]).date()),
            cancel_classification=options.cancel_classification,
            terminal_closure=options.terminal_closure)
    kinds = _text(order.ord_type).str[:1]
    o_seq = pd.Series(order.seq.to_numpy(np.int64), index=order.order_id.to_numpy(np.int64))
    t_ts = pd.to_datetime(trade.data_time)
    received = pd.to_datetime(trade.received_time if 'received_time' in trade else trade.data_time, format='mixed')
    bid_seq = o_seq.reindex(trade.bid_id.to_numpy(np.int64)).to_numpy(float)
    ask_seq = o_seq.reindex(trade.ask_id.to_numpy(np.int64)).to_numpy(float)
    directed = _continuous(t_ts) & np.isfinite(bid_seq) & np.isfinite(ask_seq)
    buyer = bid_seq > ask_seq
    aggressor = np.where(buyer, trade.bid_id, trade.ask_id).astype(np.int64)
    side = np.where(directed, np.where(buyer, "B", "S"), "N")
    runs = (pd.DataFrame(dict(aggressor=aggressor[directed], qty=trade.qty.to_numpy(np.int64)[directed],
                              price=trade.price.to_numpy(float)[directed], seq=trade.seq.to_numpy(np.int64)[directed],
                              ts=t_ts.to_numpy()[directed], received=received.to_numpy()[directed]))
            .groupby("aggressor").agg(executed=("qty", "sum"), last_price=("price", "last"),
                                      last_seq=("seq", "max"), first_ts=("ts", "min"), last_ts=("ts", "max"),
                                      last_received=("received", "last")))
    c_ts = pd.to_datetime(cancel.data_time)
    first_cancel = (cancel.assign(_ts=c_ts.to_numpy(), _row=cancel.index).drop_duplicates("order_id")
                    .set_index("order_id"))
    u_prices = {}
    # A resting order cannot move: a later passive fill fixes an own-best order's
    # price better than the replay's view of the own side at arrival.
    for oid in order.order_id[kinds.eq("U").to_numpy()].astype(np.int64):
        legs = trade.loc[(trade.bid_id.eq(oid) | trade.ask_id.eq(oid)) & (aggressor != oid)]
        if len(legs):
            u_prices[int(oid)] = int(round(float(legs.price.iloc[0]) * 10000))

    drop_orders, drop_cancels, residuals = [], [], []
    own_ids=set()
    stats = dict(orders=len(order), execution_born=0, residuals=0, hidden_remainders=0, zero_fill_market=0,
                 own_best=0, own_best_unrested=0)
    new_price = order.price.to_numpy(float).copy()
    for i, row in enumerate(order.itertuples(index=False)):
        oid, kind, qty = int(row.order_id), kinds[i], int(row.qty)
        classification = replay_plan.classifications[oid]
        cancel_hit = first_cancel.loc[oid] if oid in first_cancel.index else None
        if oid in runs.index:
            run = runs.loc[oid]
            stats["execution_born"] += 1
            drop_orders.append(i)
            remainder = qty - int(run.executed)
            if remainder <= 0:
                continue
            # 自动撤余量由已认证的 v6 可观测分类决定；同毫秒不等于自动撤单。
            hidden = not bool(classification.has_visible_add)
            if hidden:
                stats["hidden_remainders"] += 1
                if pd.notna(classification.removed_cancel_seq):
                    drop_cancels.extend(cancel.index[cancel.seq.eq(classification.removed_cancel_seq)])
                continue
            price = float(classification.resting_price_tick)/10000
            ts = run.first_ts if run.first_ts == run.last_ts else run.last_ts
            residuals.append(dict(after=int(run.last_seq), channel_no=row.channel_no, code=row.code, qty=remainder,
                                  price=price, data_time=ts, received_time=run.last_received, side=row.side,
                                  order_id=oid, ord_type="L"))
            stats["residuals"] += 1
        elif kind == "M":
            if not classification.has_visible_add:
                stats["zero_fill_market"] += 1
                drop_orders.append(i)
                if pd.notna(classification.removed_cancel_seq):
                    drop_cancels.extend(cancel.index[cancel.seq.eq(classification.removed_cancel_seq)])
            else:
                new_price[i] = float(classification.resting_price_tick)/10000
        elif kind == "U":
            stats["own_best"] += 1
            if classification.has_visible_add:
                new_price[i] = float(classification.resting_price_tick)/10000
            else:
                drop_orders.append(i)
                stats['own_best_unrested'] += 1
                if pd.notna(classification.removed_cancel_seq):
                    drop_cancels.extend(cancel.index[cancel.seq.eq(classification.removed_cancel_seq)])
    pub_order = order.assign(price=new_price, ord_type="L").drop(index=drop_orders)
    pub_cancel = cancel.drop(index=drop_cancels)
    # SZSE vendor directions of the rows that survive, in sequence order.
    vendor = dict(trade=trade.side.to_numpy(), cancel=pub_cancel.side.to_numpy())
    pub_trade = trade.assign(side=side)
    # 通道原序号保留公共空隙；逐股压缩会令不同股票的发布序号相撞。
    # 双倍原序号给最后一笔执行后的余量 A 留出独立槽位。
    def renumber(seqs):
        seqs = np.asarray(seqs, dtype=np.int64)
        if np.any(seqs > np.iinfo(np.int64).max//2):
            raise ValueError('publication sequence exceeds int64')
        return 2 * seqs

    pub_order = pub_order.assign(seq=renumber(pub_order.seq))
    pub_trade = pub_trade.assign(seq=renumber(pub_trade.seq))
    pub_cancel = pub_cancel.assign(seq=renumber(pub_cancel.seq))
    if residuals:
        extra = pd.DataFrame(residuals)
        extra["seq"] = renumber(extra.pop("after")) + 1
        pub_order = pd.concat([pub_order, extra[ORDER_COLUMNS]], ignore_index=True)
    frames = [f.assign(received_time=f.received_time if "received_time" in f else f.data_time)[cols]
              for f, cols in ((pub_order, ORDER_COLUMNS), (pub_trade, TRADE_COLUMNS), (pub_cancel, CANCEL_COLUMNS))]
    if own_ids:
        frames,stats['own_best_unrested']=_resolve_own_best(frames,own_ids,u_prices)
    return (*frames, stats)
