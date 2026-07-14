from __future__ import annotations

import pandas as pd

from .events import standardize_events


def build_lifecycle(events: pd.DataFrame, *, immediate_window_events: int = 3) -> pd.DataFrame:
    """Build a per-order lifecycle table for SZSE-style complete references."""
    ev = standardize_events(events)
    orders = ev[ev["etype"] == "order"].copy()
    if orders.empty:
        return _empty_lifecycle()
    orders = orders.set_index("order_id", drop=False)
    trade_rows: dict[int, list[dict[str, object]]] = {int(oid): [] for oid in orders.index}
    for row in ev[ev["etype"] == "trade"].itertuples(index=False):
        for oid_col in ("bid_id", "ask_id"):
            oid = int(getattr(row, oid_col))
            if oid in trade_rows:
                trade_rows[oid].append(
                    {
                        "ts": getattr(row, "ts"),
                        "seq": int(getattr(row, "seq")),
                        "qty": int(getattr(row, "qty")),
                        "price_tick": int(getattr(row, "price_tick")),
                        "event_pos": int(getattr(row, "event_pos")),
                        "side_role": "bid" if oid_col == "bid_id" else "ask",
                    }
                )
    cancel_events = ev[ev["etype"] == "cancel"]
    cancel_qty = cancel_events.groupby("order_id")["qty"].sum()
    cancel_first = cancel_events.sort_values(["channel_no", "seq"]).groupby("order_id").first()
    # Materialise scalar lookups as dicts: per-order .loc access dominated runtime.
    cancel_qty_map = {int(k): int(v) for k, v in cancel_qty.items()}
    cancel_first_ts = {int(k): v for k, v in cancel_first["ts"].items()}
    cancel_first_seq = {int(k): int(v) for k, v in cancel_first["seq"].items()}
    cancel_first_pos = {int(k): int(v) for k, v in cancel_first["event_pos"].items()}
    rows: list[dict[str, object]] = []
    for order in orders.itertuples(index=False):
        oid_i = int(order.order_id)
        trades = trade_rows.get(oid_i, [])
        traded_qty = int(sum(int(t["qty"]) for t in trades))
        cqty = cancel_qty_map.get(oid_i, 0)
        order_qty = int(order.qty)
        order_pos = int(order.event_pos)
        order_ts = order.ts
        remaining = max(order_qty - traded_qty - cqty, 0)
        first_trade = min(trades, key=lambda t: int(t["event_pos"])) if trades else None
        is_taker = bool(first_trade and int(first_trade["event_pos"]) - order_pos <= immediate_window_events)
        has_cancel = oid_i in cancel_first_ts
        if has_cancel:
            terminal_ts = cancel_first_ts[oid_i]
        elif first_trade is not None:
            terminal_ts = first_trade["ts"]
        else:
            terminal_ts = order_ts
        life_ms = (pd.Timestamp(terminal_ts) - pd.Timestamp(order_ts)).total_seconds() * 1000
        rows.append(
            {
                "order_id": oid_i,
                "code": order.code,
                "side": order.side,
                "submit_ts": order_ts,
                "submit_seq": int(order.seq),
                "submit_pos": order_pos,
                "submit_price_tick": int(order.price_tick),
                "submit_qty": order_qty,
                "ord_type": order.ord_type,
                "trades": trades,
                "trade_seqs": [int(t["seq"]) for t in trades],
                "traded_qty": traded_qty,
                "cancel_ts": cancel_first_ts[oid_i] if has_cancel else pd.NaT,
                "cancel_seq": cancel_first_seq[oid_i] if has_cancel else 0,
                "cancel_pos": cancel_first_pos[oid_i] if has_cancel else -1,
                "cancel_qty": cqty,
                "remaining_qty": remaining,
                "life_ms": float(life_ms),
                "fill_ratio": traded_qty / order_qty if order_qty else 0.0,
                "is_taker": is_taker,
                "role": "taker" if is_taker else "maker",
                "terminal_ts": terminal_ts,
            }
        )
    return pd.DataFrame(rows).sort_values("submit_seq").reset_index(drop=True)


def conservation_report(lifecycle: pd.DataFrame, events: pd.DataFrame | None = None) -> pd.DataFrame:
    if lifecycle.empty:
        return pd.DataFrame(
            [{"orders": 0, "conservation_failures": 0, "conservation_failure_rate": 0.0}]
        )
    lhs = lifecycle["submit_qty"].astype("int64")
    rhs = (
        lifecycle["traded_qty"].astype("int64")
        + lifecycle["cancel_qty"].astype("int64")
        + lifecycle["remaining_qty"].astype("int64")
    )
    failures = lhs != rhs
    row: dict[str, object] = {
        "orders": int(len(lifecycle)),
        "conservation_failures": int(failures.sum()),
        "conservation_failure_rate": float(failures.mean()),
        "taker_orders": int(lifecycle["is_taker"].sum()),
        "maker_orders": int((~lifecycle["is_taker"]).sum()),
    }
    if events is not None:
        ev = standardize_events(events)
        order_ids = set(lifecycle["order_id"].astype("int64"))
        cancels = ev[ev["etype"] == "cancel"]
        trades = ev[ev["etype"] == "trade"]
        row["cancel_ref_hit_rate"] = float(cancels["order_id"].isin(order_ids).mean()) if len(cancels) else 1.0
        trade_refs = pd.concat([trades["bid_id"], trades["ask_id"]], ignore_index=True) if len(trades) else pd.Series(dtype="int64")
        row["trade_ref_hit_rate"] = float(trade_refs.isin(order_ids).mean()) if len(trade_refs) else 1.0
    return pd.DataFrame([row])


def _empty_lifecycle() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "order_id",
            "code",
            "side",
            "submit_ts",
            "submit_seq",
            "submit_pos",
            "submit_price_tick",
            "submit_qty",
            "ord_type",
            "trades",
            "trade_seqs",
            "traded_qty",
            "cancel_ts",
            "cancel_seq",
            "cancel_pos",
            "cancel_qty",
            "remaining_qty",
            "life_ms",
            "fill_ratio",
            "is_taker",
            "role",
            "terminal_ts",
        ]
    )
