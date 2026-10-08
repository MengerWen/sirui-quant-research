"""How often do SSE pure-trade orders that empty a price level hide an IOC remainder?

For every continuous-auction aggressor, record the opposite best depth at its
first execution, the price levels it consumed, and the opposite book after its
last execution. Orders without any native A that emptied their last level are
ambiguous: an exact-size order and a best-five IOC whose remainder was
cancelled unpublished look identical. Lot rules prove a hidden remainder for
STAR buys below 200 shares and main-board buys off 100-share lots.

Only derived per-order features are written (server output directory); the
summary holds aggregates.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
REPO = Path(os.environ.get("SIRUI_REPO_ROOT", "/home/wenjie/src/sirui-quant-research"))
for sub in ("因子/algobench/src", "lv2_snapshot_workspace/src"):
    sys.path.insert(0, str(REPO / sub))

import numpy as np
import pandas as pd

from snapshot.events import build_event_stream
from snapshot.io import TABLE_COLUMNS, iter_table_by_code
from snapshot.query_plan import QueryPlan
from snapshot.sse_orderbook import SSEOrderBook

TICK = 100  # price_i uses price * 10000; SSE A-share tick is 0.01


def load(day, code):
    plan = QueryPlan.create(day, (code,), data_time_upper_bound=day + " 14:57:00")
    tables = {}
    for spec in plan.specs():
        frames = [frame for stock, frame in iter_table_by_code(spec) if stock == code]
        tables[spec.table] = (pd.concat(frames, ignore_index=True) if frames
                              else pd.DataFrame(columns=TABLE_COLUMNS[spec.table]))
    events = build_event_stream(tables["order"], tables["trade"], tables["cancel"])
    return events.rename(columns={"evtype": "etype", "price_i": "price_tick"})


def continuous(ts, side):
    s = ts.hour * 3600 + ts.minute * 60 + ts.second
    return (34200 <= s <= 41400 or 46800 <= s < 53820) and side in ("B", "S")


def best_two(book_side, buy):
    if not book_side:
        return None, 0, None
    prices = sorted(book_side, reverse=buy)
    return prices[0], book_side[prices[0]], (prices[1] if len(prices) > 1 else None)


def replay(day, code):
    events = load(day, code)
    book = SSEOrderBook()
    arrival, last = {}, {}
    for ev in events.itertuples(index=False):
        agg = None
        if ev.etype == "trade" and continuous(ev.ts, str(ev.side)):
            agg = int(ev.bid_id if ev.side == "B" else ev.ask_id)
            if agg not in book.observed_orders:
                opp = book.ask_book if ev.side == "B" else book.bid_book
                p1, d1, p2 = best_two(opp, buy=(ev.side != "B"))
                arrival[agg] = (ev.side, ev.ts, p1, d1, p2)
        book.apply_source_event(ev)
        if agg is not None:
            opp = book.ask_book if ev.side == "B" else book.bid_book
            nxt = (min(opp) if ev.side == "B" else max(opp)) if opp else None
            rec = last.setdefault(agg, dict(levels=set()))
            rec["levels"].add(int(ev.price_tick))
            rec["last_price"], rec["next_price"] = int(ev.price_tick), nxt
            rec["next_qty"] = opp.get(nxt, 0) if nxt is not None else 0
    rows = []
    star = code.startswith("688")
    for agg, (side, ts, p1, d1, p2) in arrival.items():
        ledger = book.observed_orders[agg]
        rec = last[agg]
        pure = ledger.native_add_seq is None
        nxt, lp = rec["next_price"], rec["last_price"]
        gap = None if nxt is None else abs(nxt - lp) / TICK
        rows.append(dict(
            day=day, code=code, board="star" if star else "main", side=side,
            window=ts.hour == 9 and 30 <= ts.minute < 35,
            pure_trade=pure, exhausted=bool(ledger.last_execution_exhausted_level),
            qty=int(ledger.observed_qty) if pure else int(ledger.traded_qty), d1=int(d1),
            levels=len(rec["levels"]), next_exists=nxt is not None,
            next_gap_ticks=gap, next_gap_pct=None if nxt is None else abs(nxt - lp) / lp,
            first_price=p1, second_gap_ticks=None if (p2 is None or p1 is None) else abs(p2 - p1) / TICK))
    return pd.DataFrame(rows)


def level_one_outcomes(frame):
    """Buy aggressors that emptied the first opposite level, by what followed.

    stop: pure trade, one level, emptied it (exact size or hidden remainder);
    rest: residual A after one level; cont: executed at a second level.
    """
    stop = frame.pure_trade & (frame.levels == 1) & frame.exhausted
    rest = ~frame.pure_trade & (frame.levels == 1)
    cont = frame.levels >= 2
    return stop, rest, cont


def ratio_estimate(frame, board):
    b = frame[(frame.side == "B") & (frame.board == board) & (frame.d1 > 0)]
    stop, rest, cont = level_one_outcomes(b)
    rare = (b.d1 < 200) if board == "star" else (b.d1 % 100 != 0)
    out = {}
    # In the rare-depth stratum no lawful buy can equal the level, so every
    # "stop" hides a remainder. Its share among level-emptying buys measures
    # how often such buyers use an IOC that stops at the first level.
    a1, v1 = int((stop & rare).sum()), int(((rest | cont) & rare).sum())
    r = a1 / (a1 + v1) if a1 + v1 else float("nan")
    a0, v0 = int((stop & ~rare).sum()), int(((rest | cont) & ~rare).sum())
    hidden = r / (1 - r) * v0 if 0 <= r < 1 else float("nan")
    out.update(rare_stop=a1, rare_visible=v1, hidden_rate=r,
               common_stop=a0, common_visible=v0, estimated_hidden_in_common_stop=hidden,
               estimated_hidden_share_of_common_stop=hidden / a0 if a0 else float("nan"),
               estimated_hidden_share_of_all_stop=(a1 + hidden) / (a0 + a1) if a0 + a1 else float("nan"))
    # Stability of the rate across depth buckets inside the rare stratum.
    edges = (1, 50, 100, 150, 200) if board == "star" else None
    if edges:
        buckets = {}
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = (b.d1 >= lo) & (b.d1 < hi)
            s, v = int((stop & m).sum()), int(((rest | cont) & m).sum())
            buckets[f"{lo}-{hi - 1}"] = dict(stop=s, visible=v, rate=s / (s + v) if s + v else None)
        out["rare_buckets"] = buckets
    else:
        m_lt = rare & (b.d1 < 100)
        m_gt = rare & (b.d1 > 100)
        out["rare_buckets"] = {
            label: dict(stop=int((stop & m).sum()), visible=int(((rest | cont) & m).sum()),
                        rate=float((stop & m).sum() / ((stop | rest | cont) & m).sum()) if ((stop | rest | cont) & m).any() else None)
            for label, m in (("below_100", m_lt), ("above_100_odd", m_gt))}
    w = b[b.window]
    ws, wr, wc = level_one_outcomes(w)
    wrare = (w.d1 < 200) if board == "star" else (w.d1 % 100 != 0)
    out["window"] = dict(rare_stop=int((ws & wrare).sum()), rare_visible=int(((wr | wc) & wrare).sum()),
                         common_stop=int((ws & ~wrare).sum()), common_visible=int(((wr | wc) & ~wrare).sum()))
    return out


def summarize(frame):
    out = {}
    pt = frame[frame.pure_trade]
    ex = pt[pt.exhausted]
    buy = ex[ex.side == "B"]
    for board in ("star", "main"):
        b = buy[buy.board == board]
        provable = (b.qty < 200) if board == "star" else (b.qty % 100 != 0)
        single = b.levels == 1
        part = {"ratio_estimate": ratio_estimate(frame, board)}
        for label, sel in (("provable_hidden", provable), ("not_provable", ~provable)):
            g = b[sel]
            if g.empty:
                part[label] = dict(n=0)
                continue
            part[label] = dict(
                n=int(len(g)), single_level=float(np.mean(g.levels == 1)),
                levels_ge5=float(np.mean(g.levels >= 5)), next_missing=float(np.mean(~g.next_exists)),
                next_gap_1tick=float(np.mean(g.next_gap_ticks == 1)),
                next_gap_le2=float(np.mean(g.next_gap_ticks <= 2)),
                next_gap_pct_q=[float(q) for q in np.nanquantile(g.next_gap_pct.astype(float), [0.1, 0.5, 0.9])]
                if g.next_exists.any() else None,
                stop_with_next_within_5_levels_and_2pct=float(np.mean(g.next_exists & (g.levels < 5) & (g.next_gap_pct <= 0.02))))
        part["exhausted_single_level_buys"] = int(single.sum())
        part["provable_hidden_single_level"] = int((provable & single).sum())
        part["all_pure_trade_buys"] = int(len(pt[(pt.side == "B") & (pt.board == board)]))
        part["window_exhausted_pure_trade_buys"] = int(b.window.sum())
        out[board] = part
    return out


def main():
    days = sys.argv[1].split(",")
    codes = sys.argv[2].split(",")
    output = Path(sys.argv[3])
    output.mkdir(parents=True, exist_ok=True)
    frames, progress = [], []
    for day in days:
        for code in codes:
            started = time.perf_counter()
            frame = replay(day, code)
            frames.append(frame)
            progress.append(dict(day=day, code=code, aggressors=len(frame), seconds=round(time.perf_counter() - started, 1)))
            print(json.dumps(progress[-1]), flush=True)
    frame = pd.concat(frames, ignore_index=True)
    frame.to_parquet(output / "aggressor-features.parquet", index=False)
    summary = dict(stock_days=len(progress), aggressors=len(frame), overall=summarize(frame),
                   by_day={d: summarize(frame[frame.day == d]) for d in days}, progress=progress)
    (output / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary["overall"], indent=1))


if __name__ == "__main__":
    main()
