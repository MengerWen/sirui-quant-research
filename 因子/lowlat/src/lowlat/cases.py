from __future__ import annotations

import pandas as pd

from .events import standardize_events


def select_run_cases(runs: pd.DataFrame, *, limit: int = 5) -> pd.DataFrame:
    if runs.empty:
        return runs.copy()
    score = (
        runs["message_count"].astype(float)
        + runs["duration_ms"].astype(float).rdiv(100000.0).fillna(0)
        + runs["price_trend"].isin(["chasing", "mixed"]).astype(float)
    )
    out = runs.assign(case_score=score).sort_values(["case_score", "message_count"], ascending=False)
    return out.head(limit).reset_index(drop=True)


def event_table_for_run(events: pd.DataFrame, run: pd.Series | dict[str, object]) -> pd.DataFrame:
    ev = standardize_events(events)
    order_ids = set(int(x) for x in run.get("order_ids", []))
    order_seqs = set(int(x) for x in run.get("order_seqs", []))
    cancel_seqs = set(int(x) for x in run.get("cancel_seqs", []))
    trade_seqs = set(int(x) for x in run.get("trade_seqs", []))
    mask = (
        ev["seq"].isin(order_seqs | cancel_seqs | trade_seqs)
        | ev["order_id"].isin(order_ids)
        | ev["bid_id"].isin(order_ids)
        | ev["ask_id"].isin(order_ids)
    )
    cols = ["event_pos", "channel_no", "ts", "etype", "seq", "order_id", "bid_id", "ask_id", "side", "qty", "price_tick", "ord_type"]
    return ev.loc[mask, cols].sort_values("seq").reset_index(drop=True)


def case_event_tables(
    events: pd.DataFrame,
    cases: pd.DataFrame,
    *,
    quotes: pd.DataFrame | None = None,
    price_scale: int = 10000,
) -> pd.DataFrame:
    """Build Table-2-style event evidence rows for selected HS3 cases."""
    rows: list[pd.DataFrame] = []
    quote_cols = ["event_pos", "best_bid_after", "best_ask_after"]
    ev = standardize_events(events)
    for case_rank, (_, run) in enumerate(cases.iterrows(), start=1):
        table = event_table_for_run(ev, run)
        if table.empty:
            continue
        table.insert(0, "case_rank", case_rank)
        table.insert(1, "run_id", int(run.get("run_id", case_rank)))
        table["run_side"] = run.get("side", "")
        table["terminal_type"] = run.get("terminal_type", "")
        table["price_trend"] = run.get("price_trend", "")
        table["rel_ms"] = (
            pd.to_datetime(table["ts"]) - pd.Timestamp(table["ts"].iloc[0])
        ).dt.total_seconds() * 1000
        table["event_idx"] = range(len(table))
        table["price"] = table["price_tick"].astype(float) / price_scale
        table["message"] = table.apply(_message_label, axis=1)
        rows.append(table)
    if not rows:
        return _empty_case_events()
    out = pd.concat(rows, ignore_index=True)
    if quotes is not None and not quotes.empty:
        q = quotes[[c for c in quote_cols if c in quotes.columns]].copy()
        out = out.merge(q, on="event_pos", how="left")
        out["best_bid"] = out["best_bid_after"].fillna(0).astype(float) / price_scale
        out["best_ask"] = out["best_ask_after"].fillna(0).astype(float) / price_scale
    else:
        out["best_bid"] = 0.0
        out["best_ask"] = 0.0
    keep = [
        "case_rank",
        "run_id",
        "rel_ms",
        "event_idx",
        "ts",
        "message",
        "etype",
        "channel_no",
        "seq",
        "order_id",
        "bid_id",
        "ask_id",
        "side",
        "qty",
        "price",
        "best_bid",
        "best_ask",
        "ord_type",
        "run_side",
        "terminal_type",
        "price_trend",
    ]
    return out[[c for c in keep if c in out.columns]].sort_values(["case_rank", "seq"]).reset_index(drop=True)


def _message_label(row: pd.Series) -> str:
    if row["etype"] == "order":
        side = "买" if str(row.get("side", "")).upper() == "B" else "卖"
        kind = "限价" if str(row.get("ord_type", "L")).upper()[:1] == "L" else "适销"
        return f"{side}{kind}提交"
    if row["etype"] == "cancel":
        return "撤单"
    if row["etype"] == "trade":
        return "成交"
    return str(row["etype"])


def _empty_case_events() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "case_rank",
            "run_id",
            "rel_ms",
            "event_idx",
            "ts",
            "message",
            "etype",
            "channel_no",
            "seq",
            "order_id",
            "bid_id",
            "ask_id",
            "side",
            "qty",
            "price",
            "best_bid",
            "best_ask",
            "ord_type",
            "run_side",
            "terminal_type",
            "price_trend",
        ]
    )
