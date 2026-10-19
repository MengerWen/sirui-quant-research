from __future__ import annotations

from pathlib import Path

import pandas as pd

from .events import standardize_events
from .paths import ensure_snapshot_on_path


def replay_best_quotes(events: pd.DataFrame, *, strict: bool = True, snapshot_src: str | Path | None = None, replay_version='native-corrected-v1') -> pd.DataFrame:
    """记录原生消息前后最优价；历史原版本必须显式指定。"""
    ensure_snapshot_on_path(snapshot_src) if snapshot_src is not None else ensure_snapshot_on_path()
    from snapshot.orderbook import BUY, SELL
    from snapshot.native_replay import prepare_replay, apply_replay_event

    ev = standardize_events(events)
    book,ev = prepare_replay(ev,replay_version=replay_version,strict=strict)
    rows: list[dict[str, object]] = []
    for row in ev.itertuples(index=False):
        before_bid = book.best_price(BUY)
        before_ask = book.best_price(SELL)
        apply_replay_event(book,row)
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
    result = pd.DataFrame(rows)
    result.attrs['native_replay_contract'] = replay_version
    return result
