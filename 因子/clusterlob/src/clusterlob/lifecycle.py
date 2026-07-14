from __future__ import annotations

import pandas as pd


def build_lifecycle(order_features: pd.DataFrame, event_records: pd.DataFrame) -> pd.DataFrame:
    if not len(order_features):
        return pd.DataFrame()
    base_cols = [
        "code",
        "date",
        "order_id",
        "seq",
        "channel_no",
        "side",
        "price_tick",
        "qty",
        "ord_type",
        "data_time",
    ]
    optional = ["cluster_id", "cluster_name", "cluster_confidence", "V", "Tm", "T1", "Tprev", "SBS", "OBS"]
    base = order_features[[c for c in base_cols + optional if c in order_features.columns]].copy()
    base = base.rename(columns={"qty": "order_qty", "data_time": "entry_time"})

    if len(event_records):
        ev = event_records[event_records["event_type"].isin(["trade", "cancel"])].copy()
        agg = (
            ev.groupby("order_id", sort=False)
            .agg(
                traded_qty=("qty", lambda s: int(s[ev.loc[s.index, "event_type"].eq("trade")].sum())),
                cancelled_qty=("qty", lambda s: int(s[ev.loc[s.index, "event_type"].eq("cancel")].sum())),
                last_event_time=("data_time", "max"),
                n_child_events=("event_type", "size"),
            )
            .reset_index()
        )
    else:
        agg = pd.DataFrame(columns=["order_id", "traded_qty", "cancelled_qty", "last_event_time", "n_child_events"])

    out = base.merge(agg, on="order_id", how="left")
    out["traded_qty"] = out["traded_qty"].fillna(0).astype("int64")
    out["cancelled_qty"] = out["cancelled_qty"].fillna(0).astype("int64")
    out["remaining_qty"] = (out["order_qty"].astype("int64") - out["traded_qty"] - out["cancelled_qty"]).clip(lower=0)
    out["fill_ratio"] = out["traded_qty"] / out["order_qty"].where(out["order_qty"].ne(0), 1)
    out["cancel_ratio"] = out["cancelled_qty"] / out["order_qty"].where(out["order_qty"].ne(0), 1)
    out["last_event_time"] = out["last_event_time"].fillna(out["entry_time"])
    out["life_ms"] = (pd.to_datetime(out["last_event_time"]) - pd.to_datetime(out["entry_time"])).dt.total_seconds() * 1000.0
    out["qty_conservation_ok"] = out["order_qty"].astype("int64").eq(out["traded_qty"] + out["cancelled_qty"] + out["remaining_qty"])
    return out


def attach_cluster_names(lifecycle: pd.DataFrame, mapping: dict[int, str]) -> pd.DataFrame:
    out = lifecycle.copy()
    if "cluster_id" in out.columns:
        out["cluster_name"] = out["cluster_id"].map(lambda x: mapping.get(int(x), "unknown") if pd.notna(x) else "unassigned")
    return out
