from __future__ import annotations

from pathlib import Path

import pandas as pd

from .events import standardize_events
from .paths import ensure_snapshot_on_path


def replay_best_quotes(events: pd.DataFrame, *, strict: bool = False, snapshot_src: str | Path | None = None) -> pd.DataFrame:
    """Replay events through the validated snapshot OrderBook and record best quotes."""
    ensure_snapshot_on_path(snapshot_src) if snapshot_src is not None else ensure_snapshot_on_path()
    from snapshot.orderbook import BUY, SELL, OrderBook

    ev = standardize_events(events)
    book = OrderBook(strict=strict)
    rows: list[dict[str, object]] = []
    for row in ev.itertuples(index=False):
        before_bid = book.best_price(BUY)
        before_ask = book.best_price(SELL)
        if row.etype == "order":
            book.apply_order(row.order_id, row.side, row.price_tick, row.qty, row.ord_type)
        elif row.etype == "trade":
            book.apply_trade(row.bid_id, row.ask_id, row.qty)
        elif row.etype == "cancel":
            book.apply_cancel(row.order_id, row.qty)
        after_bid = book.best_price(BUY)
        after_ask = book.best_price(SELL)
        rows.append(
            {
                "event_pos": int(row.event_pos),
                "seq": int(row.seq),
                "ts": row.ts,
                "etype": row.etype,
                "best_bid_before": before_bid or 0,
                "best_ask_before": before_ask or 0,
                "best_bid_after": after_bid or 0,
                "best_ask_after": after_ask or 0,
                "bid_improved": bool(after_bid and before_bid and after_bid > before_bid),
                "ask_improved": bool(after_ask and before_ask and after_ask < before_ask),
            }
        )
    return pd.DataFrame(rows)
