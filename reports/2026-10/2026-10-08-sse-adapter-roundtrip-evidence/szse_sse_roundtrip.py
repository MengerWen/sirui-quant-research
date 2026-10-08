"""Round-trip one SZSE stock-day through SSE publication rules and the SSE adapter.

``szse_to_sse_publication`` rewrites SZSE company tables as SSE would publish
them: no entry message for orders that execute on arrival, a residual A after
the initial executions, no message for an IOC remainder cancelled with the
last execution, nothing for a market order cancelled without execution, and
directed trades. Own messages SSE does not publish are removed from the
sequence; ``compress`` (< 1) additionally slows the channel clock.

``roundtrip_tables`` feeds the publication to ``algobench.sse_order_flow`` and
restores the SZSE code, so the production old raw-bank can consume the result.
Environment hook (formal_panel patch): SIRUI_SSE_ROUNDTRIP=1; optional
SIRUI_SSE_ROUNDTRIP_COMPRESS and SIRUI_SSE_ROUNDTRIP_CLOCK (adapter clock scale
applied to the doubled publication sequence; default 0.5 / compress).
"""
from __future__ import annotations

import json
import os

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


def _own_best_prices(order, trade, cancel):
    """Resting price of SZSE own-best (U) orders from an SZSE-semantics replay."""
    from snapshot.events import build_event_stream
    from snapshot.orderbook import OrderBook

    book, prices = OrderBook(strict=False), {}
    for row in build_event_stream(order, trade, cancel).itertuples(index=False):
        if row.evtype == "order":
            book.apply_order(row.order_id, row.side, row.price_i, row.qty, row.ord_type)
            if str(row.ord_type).upper().startswith("U"):
                state = book.orders[int(row.order_id)]
                prices[int(row.order_id)] = state.price_i if state.resting else None
        elif row.evtype == "trade":
            book.apply_trade(row.bid_id, row.ask_id, row.qty)
        else:
            book.apply_cancel(row.order_id, row.qty)
    return prices


def szse_to_sse_publication(order, trade, cancel, *, compress: float = 1.0):
    from algobench.paths import ensure_reuse_paths
    from algobench.sse_order_flow import equivalent_sequence

    ensure_reuse_paths()

    order = order.sort_values("seq").reset_index(drop=True)
    trade = trade.sort_values("seq").reset_index(drop=True)
    cancel = cancel.sort_values("seq").reset_index(drop=True)
    kinds = _text(order.ord_type).str[:1]
    o_seq = pd.Series(order.seq.to_numpy(np.int64), index=order.order_id.to_numpy(np.int64))
    t_ts = pd.to_datetime(trade.data_time)
    bid_seq = o_seq.reindex(trade.bid_id.to_numpy(np.int64)).to_numpy(float)
    ask_seq = o_seq.reindex(trade.ask_id.to_numpy(np.int64)).to_numpy(float)
    directed = _continuous(t_ts) & np.isfinite(bid_seq) & np.isfinite(ask_seq)
    buyer = bid_seq > ask_seq
    aggressor = np.where(buyer, trade.bid_id, trade.ask_id).astype(np.int64)
    side = np.where(directed, np.where(buyer, "B", "S"), "N")
    runs = (pd.DataFrame(dict(aggressor=aggressor[directed], qty=trade.qty.to_numpy(np.int64)[directed],
                              price=trade.price.to_numpy(float)[directed], seq=trade.seq.to_numpy(np.int64)[directed],
                              ts=t_ts.to_numpy()[directed]))
            .groupby("aggressor").agg(executed=("qty", "sum"), last_price=("price", "last"),
                                      last_seq=("seq", "max"), first_ts=("ts", "min"), last_ts=("ts", "max")))
    c_ts = pd.to_datetime(cancel.data_time)
    first_cancel = (cancel.assign(_ts=c_ts.to_numpy(), _row=cancel.index).drop_duplicates("order_id")
                    .set_index("order_id"))
    u_prices = _own_best_prices(order, trade, cancel) if (kinds == "U").any() else {}
    # A resting order cannot move: a later passive fill fixes an own-best order's
    # price better than the replay's view of the own side at arrival.
    for oid in order.order_id[kinds.eq("U").to_numpy()].astype(np.int64):
        legs = trade.loc[(trade.bid_id.eq(oid) | trade.ask_id.eq(oid)) & (aggressor != oid)]
        if len(legs):
            u_prices[int(oid)] = int(round(float(legs.price.iloc[0]) * 10000))

    removed, drop_orders, drop_cancels, residuals = [], [], [], []
    stats = dict(orders=len(order), execution_born=0, residuals=0, hidden_remainders=0, zero_fill_market=0,
                 own_best=0, own_best_unrested=0)
    new_price = order.price.to_numpy(float).copy()
    for i, row in enumerate(order.itertuples(index=False)):
        oid, kind, qty = int(row.order_id), kinds[i], int(row.qty)
        cancel_hit = first_cancel.loc[oid] if oid in first_cancel.index else None
        if oid in runs.index:
            run = runs.loc[oid]
            stats["execution_born"] += 1
            removed.append(int(row.seq))
            drop_orders.append(i)
            remainder = qty - int(run.executed)
            if remainder <= 0:
                continue
            hidden = (kind == "M" and cancel_hit is not None and cancel_hit._ts == run.last_ts
                      and int(cancel_hit.qty) == remainder)
            if hidden:
                stats["hidden_remainders"] += 1
                removed.append(int(cancel_hit.seq))
                drop_cancels.append(int(cancel_hit._row))
                continue
            price = float(run.last_price) if kind == "M" else float(row.price)
            ts = run.first_ts if run.first_ts == run.last_ts else run.last_ts
            residuals.append(dict(after=int(run.last_seq), channel_no=row.channel_no, code=row.code, qty=remainder,
                                  price=price, data_time=ts, received_time=getattr(row, "received_time", ts), side=row.side,
                                  order_id=oid, ord_type="L"))
            stats["residuals"] += 1
        elif kind == "M":
            if cancel_hit is not None and cancel_hit._ts == pd.Timestamp(row.data_time) and int(cancel_hit.qty) == qty:
                stats["zero_fill_market"] += 1
                removed += [int(row.seq), int(cancel_hit.seq)]
                drop_orders.append(i)
                drop_cancels.append(int(cancel_hit._row))
            else:
                raise ValueError(f"unexecuted SZSE market order without immediate cancel: {oid}")
        elif kind == "U":
            stats["own_best"] += 1
            price = u_prices.get(oid)
            if price is None:
                stats["own_best_unrested"] += 1
                removed.append(int(row.seq))
                drop_orders.append(i)
                if cancel_hit is not None:
                    removed.append(int(cancel_hit.seq))
                    drop_cancels.append(int(cancel_hit._row))
            else:
                new_price[i] = price / 10000
    pub_order = order.assign(price=new_price, ord_type="L").drop(index=drop_orders)
    pub_cancel = cancel.drop(index=drop_cancels)
    # SZSE vendor directions of the rows that survive, in sequence order.
    vendor = dict(trade=trade.side.to_numpy(), cancel=pub_cancel.side.to_numpy())
    pub_trade = trade.assign(side=side)
    # Renumber without the removed own slots, doubled so each residual A can
    # take the odd slot right after its last initial execution.
    removed = np.sort(np.asarray(removed, dtype=np.int64))

    def renumber(seqs):
        seqs = np.asarray(seqs, dtype=np.int64)
        return 2 * (seqs - np.searchsorted(removed, seqs, side="left"))

    pub_order = pub_order.assign(seq=renumber(pub_order.seq))
    pub_trade = pub_trade.assign(seq=renumber(pub_trade.seq))
    pub_cancel = pub_cancel.assign(seq=renumber(pub_cancel.seq))
    if residuals:
        extra = pd.DataFrame(residuals)
        extra["seq"] = renumber(extra.pop("after")) + 1
        pub_order = pd.concat([pub_order, extra[ORDER_COLUMNS]], ignore_index=True)
    frames = [f.assign(received_time=f.received_time if "received_time" in f else f.data_time)[cols]
              for f, cols in ((pub_order, ORDER_COLUMNS), (pub_trade, TRADE_COLUMNS), (pub_cancel, CANCEL_COLUMNS))]
    if isinstance(compress, dict):
        # Time-varying clock: each gap between consecutive own messages shrinks by
        # the SSE/SZSE channel-rate ratio of the bucket the later message falls in.
        every = pd.concat([f[["seq", "data_time"]] for f in frames]).sort_values("seq")
        ts = pd.to_datetime(every.data_time)
        start = ts.dt.normalize() + pd.Timedelta(compress["start"])
        bucket = ((ts - start).dt.total_seconds() // compress["bucket_seconds"]).astype(int).to_numpy()
        factors = np.asarray(compress["factors"], dtype=float)
        factor = np.where((bucket >= 0) & (bucket < len(factors)), factors[np.clip(bucket, 0, len(factors) - 1)],
                          compress["default"])
        seqs = every.seq.to_numpy(np.int64)
        gaps = np.maximum(1, np.round(np.diff(seqs) * factor[1:])).astype(np.int64)
        mapped = np.concatenate([[int(seqs[0] * compress["default"])], int(seqs[0] * compress["default"]) + np.cumsum(gaps)])
        lookup = pd.Series(mapped, index=seqs)
        frames = [f.assign(seq=lookup.reindex(f.seq.to_numpy(np.int64)).to_numpy(np.int64)) for f in frames]
    elif compress != 1.0:
        every = np.sort(np.concatenate([f.seq.to_numpy(np.int64) for f in frames]))
        lookup = pd.Series(equivalent_sequence(every, compress), index=every)
        frames = [f.assign(seq=lookup.reindex(f.seq.to_numpy(np.int64)).to_numpy(np.int64)) for f in frames]
    code = _text(order.code.iloc[:1]).iloc[0].zfill(6)
    fake = "6" + code[1:]
    frames = [f.assign(code=fake).sort_values("seq").reset_index(drop=True) for f in frames]
    return (*frames, stats, vendor)


def roundtrip_tables(order, trade, cancel, *, window_spec, compress=1.0, clock=None, price_offset_ticks=0,
                     clock_profile=None):
    from algobench.sse_order_flow import ClockProfile, sse_to_szse_tables

    o, t, c, stats, vendor = szse_to_sse_publication(order, trade, cancel, compress=compress)
    scale = (0.5 / (compress["default"] if isinstance(compress, dict) else compress)) if clock is None else clock
    profile = None if clock_profile is None else ClockProfile(
        start=clock_profile["start"], bucket_seconds=float(clock_profile["bucket_seconds"]),
        scales=tuple(clock_profile["scales"]), default=float(clock_profile["default"]))
    out = sse_to_szse_tables(o, t, c, window_spec=window_spec, clock_scale=scale, clock_profile=profile)
    stats = dict(stats, **{f"adapter_{k}": v for k, v in out.diagnostics.items()})
    code = order.code.iloc[0]

    def restore(frame, like):
        # Same columns and code value as the production extraction.
        return frame.assign(code=code)[list(like.columns)]

    if price_offset_ticks:
        # Alternative convention: orders executed on entry without a residual get a
        # limit one or more ticks beyond their least favourable execution price.
        born = set(out.order.order_id) - set(o.order_id)  # no published A: executed on entry
        mask = out.order.order_id.isin(born)
        sign = out.order.side.map({"B": 1, "S": -1}).fillna(0)
        out.order.loc[mask, "price"] = (out.order.price + sign * 0.01 * price_offset_ticks)[mask].round(4)
        stats["price_offset_orders"] = int(mask.sum())
    if len(out.trade) != len(vendor["trade"]) or len(out.cancel) != len(vendor["cancel"]):
        raise ValueError("round trip changed the trade or cancel population")
    return (restore(out.order, order), restore(out.trade.assign(side=vendor["trade"]), trade),
            restore(out.cancel.assign(side=vendor["cancel"]), cancel), stats)


def roundtrip_from_environment(order, trade, cancel, *, date, code, window_spec, fallback):
    """formal_panel hook: return converted tables, or the fallback on failure (logged)."""
    if os.environ.get("SIRUI_SSE_ROUNDTRIP") != "1":
        return fallback(order, trade, cancel, date=date, code=code)
    compress = float(os.environ.get("SIRUI_SSE_ROUNDTRIP_COMPRESS", "1"))
    profile = os.environ.get("SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE")
    if profile:
        compress = json.load(open(profile, encoding="utf-8"))
    clock = os.environ.get("SIRUI_SSE_ROUNDTRIP_CLOCK")
    offset = int(os.environ.get("SIRUI_SSE_ROUNDTRIP_PRICE_OFFSET_TICKS", "0"))
    adapter_profile = os.environ.get("SIRUI_SSE_ROUNDTRIP_ADAPTER_PROFILE")
    adapter_profile = None if not adapter_profile else json.load(open(adapter_profile, encoding="utf-8"))
    record = dict(date=str(date), code=str(code), compress=compress if not isinstance(compress, dict) else "profile")
    try:
        o, t, c, stats = roundtrip_tables(order, trade, cancel, window_spec=window_spec, compress=compress,
                                          clock=None if clock is None else float(clock), price_offset_ticks=offset,
                                          clock_profile=adapter_profile)
        record.update(status="ok", **stats)
    except Exception as error:  # record the failure and use the 2026-10-07 masking for this stock-day
        o, t, c = fallback(order, trade, cancel, date=date, code=code)
        record.update(status="failed", error=f"{type(error).__name__}: {error}"[:300])
    path = os.environ.get("SIRUI_SSE_ROUNDTRIP_LOG")
    if path:
        line = json.dumps(record, default=lambda v: v.item() if hasattr(v, "item") else str(v)) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o664)
        try:
            os.write(fd, line.encode("ascii", "replace"))
        finally:
            os.close(fd)
    return o, t, c
