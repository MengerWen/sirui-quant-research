from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pandas as pd

from .events import standardize_events


@dataclass(frozen=True)
class RunLinkParams:
    link_window_ms: int = 100
    window_offset_ms: int = 0
    qty_tol: float = 0.0
    abs_qty_tol_lots: float = 0.0
    abs_qty_tol_min_lots: float = 0.0
    price_band_ticks: int | None = None
    require_same_channel: bool = False


def build_runs(
    events: pd.DataFrame,
    lifecycle: pd.DataFrame,
    *,
    link_window_ms: int = 100,
    window_offset_ms: object = 0,
    qty_tol: float = 0.0,
    abs_qty_tol_lots: float = 0.0,
    abs_qty_tol_min_lots: float = 0.0,
    price_band_ticks: int | None = None,
    require_same_channel: bool = False,
    seed_phase: str | None = "cont",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """HS3 strategic run reconstruction from cancel -> repost/execution links."""
    ev = standardize_events(events)
    if lifecycle.empty:
        return _empty_runs(), _empty_links()
    life = lifecycle.set_index("order_id", drop=False)
    order_side = life["side"].astype(str).to_dict()
    order_is_taker = life["is_taker"].astype(bool).to_dict()
    order_submit_ts = pd.to_datetime(life["submit_ts"]).to_dict()
    order_price_tick = life["submit_price_tick"].astype(int).to_dict()
    if "submit_channel" in life.columns:
        order_channel = life["submit_channel"].astype(int).to_dict()
    elif "channel_no" in life.columns:
        order_channel = life["channel_no"].astype(int).to_dict()
    else:
        orders = ev[ev["etype"] == "order"]
        order_channel = orders.set_index("order_id")["channel_no"].astype(int).to_dict() if not orders.empty else {}
    records = list(ev.itertuples(index=False))
    # int64 ns timestamps precomputed once; the forward scan compared these as
    # integers instead of rebuilding pd.Timestamp(row.ts) per scanned record.
    record_ts_ns = ev["ts"].to_numpy(dtype="datetime64[ns]").astype("int64")
    record_ts_ns_list = record_ts_ns.tolist()
    used_repost_orders: set[int] = set()
    used_terminal_trades: set[int] = set()
    links: list[dict[str, object]] = []
    cancels = ev[ev["etype"] == "cancel"]
    if seed_phase is not None and "phase" in cancels.columns:
        cancels = cancels[cancels["phase"] == seed_phase]
    cancels = cancels.sort_values(["channel_no", "seq"])
    link_window_td = pd.to_timedelta(int(link_window_ms), unit="ms")
    for cancel in cancels.itertuples(index=False):
        oid = int(cancel.order_id)
        if oid not in order_side:
            continue
        side = str(order_side[oid])
        qty = int(cancel.qty)
        if qty <= 0:
            continue
        cancel_ts = pd.Timestamp(cancel.ts)
        offset_ms = _resolve_window_offset_ms(window_offset_ms, cancel)
        start_ts = cancel_ts + pd.to_timedelta(offset_ms, unit="ms")
        end_ts = start_ts + link_window_td
        start_ns = start_ts.value
        end_ns = end_ts.value
        candidate = _first_link_candidate(
            records,
            record_ts_ns=record_ts_ns_list,
            scan_start_pos=int(cancel.event_pos) + 1 if offset_ms == 0 else bisect_left(record_ts_ns_list, start_ns),
            start_ns=start_ns,
            end_ns=end_ns,
            side=side,
            qty=qty,
            qty_tol=qty_tol,
            abs_qty_tol_lots=abs_qty_tol_lots,
            abs_qty_tol_min_lots=abs_qty_tol_min_lots,
            price_band_ticks=price_band_ticks,
            require_same_channel=require_same_channel,
            used_repost_orders=used_repost_orders,
            used_terminal_trades=used_terminal_trades,
            cancel_ts=cancel_ts,
            origin_price_tick=int(order_price_tick[oid]),
            origin_channel=int(order_channel.get(oid, int(getattr(cancel, "channel_no", 0)))),
            order_side=order_side,
            order_is_taker=order_is_taker,
            order_submit_ts=order_submit_ts,
            order_price_tick=order_price_tick,
            order_channel=order_channel,
        )
        if candidate is None:
            continue
        if candidate["target_kind"] == "repost":
            used_repost_orders.add(int(candidate["target_order_id"]))
        else:
            used_terminal_trades.add(int(candidate["target_seq"]))
        lag_ms = (pd.Timestamp(candidate["target_ts"]) - pd.Timestamp(cancel.ts)).total_seconds() * 1000
        links.append(
            {
                "from_order_id": oid,
                "from_cancel_seq": int(cancel.seq),
                "from_cancel_pos": int(cancel.event_pos),
                "from_cancel_ts": cancel.ts,
                "from_cancel_qty": qty,
                "side": side,
                "target_kind": candidate["target_kind"],
                "target_order_id": int(candidate.get("target_order_id", 0)),
                "target_seq": int(candidate["target_seq"]),
                "target_pos": int(candidate["target_pos"]),
                "target_ts": candidate["target_ts"],
                "target_qty": int(candidate["target_qty"]),
                "lag_ms": float(lag_ms),
                "link_window_ms": int(link_window_ms),
                "window_offset_ms": int(offset_ms),
                "qty_tol": float(qty_tol),
                "abs_qty_tol_lots": float(abs_qty_tol_lots),
                "abs_qty_tol_min_lots": float(abs_qty_tol_min_lots),
                "price_band_ticks": pd.NA if price_band_ticks is None else int(price_band_ticks),
                "require_same_channel": bool(require_same_channel),
                "d_qty": int(candidate["target_qty"]) - int(qty),
                "d_price_ticks": candidate["d_price_ticks"],
                "same_channel": bool(candidate["same_channel"]),
            }
        )
    links_df = pd.DataFrame(links) if links else _empty_links()
    runs_df = _assemble_runs(life, links_df)
    return runs_df, links_df


def _first_link_candidate(
    records: list[object],
    *,
    record_ts_ns: object,
    scan_start_pos: int,
    start_ns: int,
    end_ns: int,
    side: str,
    qty: int,
    qty_tol: float,
    abs_qty_tol_lots: float,
    abs_qty_tol_min_lots: float,
    price_band_ticks: int | None,
    require_same_channel: bool,
    used_repost_orders: set[int],
    used_terminal_trades: set[int],
    cancel_ts: pd.Timestamp,
    origin_price_tick: int,
    origin_channel: int,
    order_side: dict[int, str],
    order_is_taker: dict[int, bool],
    order_submit_ts: dict[int, pd.Timestamp],
    order_price_tick: dict[int, int],
    order_channel: dict[int, int],
) -> dict[str, object] | None:
    abs_allowance = abs_qty_tol_lots * 100 if qty >= abs_qty_tol_min_lots * 100 else 0
    max_diff = max(qty_tol * qty, abs_allowance, 0)
    for i in range(scan_start_pos, len(records)):
        row_ts_ns = record_ts_ns[i]
        if row_ts_ns < start_ns:
            continue
        if row_ts_ns > end_ns:
            break
        row = records[i]
        if row.etype == "order":
            oid = int(row.order_id)
            if oid in used_repost_orders:
                continue
            if str(row.side) != side:
                continue
            if str(row.ord_type)[:1] != "L" or int(row.price_tick) <= 0:
                continue
            d_price_ticks = int(row.price_tick) - int(origin_price_tick)
            same_channel = int(getattr(row, "channel_no", 0)) == int(origin_channel)
            if require_same_channel and not same_channel:
                continue
            if price_band_ticks is not None and abs(d_price_ticks) > int(price_band_ticks):
                continue
            if abs(int(row.qty) - qty) <= max_diff:
                return {
                    "target_kind": "repost",
                    "target_order_id": oid,
                    "target_seq": int(row.seq),
                    "target_pos": int(row.event_pos),
                    "target_ts": row.ts,
                    "target_qty": int(row.qty),
                    "d_price_ticks": int(d_price_ticks),
                    "same_channel": bool(same_channel),
                }
        elif row.etype == "trade" and int(row.seq) not in used_terminal_trades:
            active_id = int(row.bid_id) if side == "B" else int(row.ask_id)
            if active_id not in order_side:
                continue
            if str(order_side[active_id]) != side or not bool(order_is_taker[active_id]):
                continue
            if pd.Timestamp(order_submit_ts[active_id]) < cancel_ts:
                continue
            target_price = int(order_price_tick.get(active_id, int(getattr(row, "price_tick", 0))))
            d_price_ticks = target_price - int(origin_price_tick)
            same_channel = int(order_channel.get(active_id, int(getattr(row, "channel_no", 0)))) == int(origin_channel)
            if require_same_channel and not same_channel:
                continue
            if price_band_ticks is not None and abs(d_price_ticks) > int(price_band_ticks):
                continue
            if abs(int(row.qty) - qty) <= max_diff:
                return {
                    "target_kind": "active_execution",
                    "target_order_id": active_id,
                    "target_seq": int(row.seq),
                    "target_pos": int(row.event_pos),
                    "target_ts": row.ts,
                    "target_qty": int(row.qty),
                    "d_price_ticks": int(d_price_ticks),
                    "same_channel": bool(same_channel),
                }
    return None


def _resolve_window_offset_ms(spec: object, cancel: Any) -> int:
    if spec is None:
        return 0
    if callable(spec):
        return int(spec(cancel) or 0)
    if isinstance(spec, pd.Series):
        if int(cancel.event_pos) in spec.index:
            return int(spec.loc[int(cancel.event_pos)])
        if int(cancel.seq) in spec.index:
            return int(spec.loc[int(cancel.seq)])
        return 0
    if isinstance(spec, Mapping):
        keys = (int(cancel.event_pos), int(cancel.seq), int(cancel.order_id))
        for key in keys:
            if key in spec:
                return int(spec[key])
        return 0
    return int(spec)


def _assemble_runs(life: pd.DataFrame, links: pd.DataFrame) -> pd.DataFrame:
    if links.empty:
        return _empty_runs()
    link_by_from = {int(row.from_order_id): row for row in links.itertuples(index=False)}
    next_order = {
        int(row.from_order_id): int(row.target_order_id)
        for row in links.itertuples(index=False)
        if row.target_kind == "repost"
    }
    terminal_exec = {
        int(row.from_order_id): row
        for row in links.itertuples(index=False)
        if row.target_kind == "active_execution"
    }
    targets = set(next_order.values())
    origins = sorted(set(int(x) for x in links["from_order_id"]) - targets, key=lambda oid: int(life.loc[oid, "submit_seq"]) if oid in life.index else oid)
    rows: list[dict[str, object]] = []
    for idx, origin in enumerate(origins, start=1):
        order_ids: list[int] = []
        cancel_seqs: list[int] = []
        link_lags: list[float] = []
        terminal_type = "naked_cancel"
        cur = origin
        seen: set[int] = set()
        final_exec_seq = 0
        while cur in life.index and cur not in seen:
            seen.add(cur)
            order_ids.append(cur)
            if int(life.loc[cur, "cancel_seq"]) > 0:
                cancel_seqs.append(int(life.loc[cur, "cancel_seq"]))
            if cur in terminal_exec:
                terminal_type = "active_execution"
                final_exec_seq = int(terminal_exec[cur].target_seq)
                link_lags.append(float(terminal_exec[cur].lag_ms))
                break
            if cur not in next_order:
                if int(life.loc[cur, "traded_qty"]) > 0:
                    terminal_type = "passive_execution"
                elif int(life.loc[cur, "remaining_qty"]) > 0:
                    terminal_type = "day_end"
                break
            edge = link_by_from.get(cur)
            if edge is not None:
                link_lags.append(float(edge.lag_ms))
            cur = next_order[cur]
        trade_seqs = sorted({int(seq) for oid in order_ids for seq in life.loc[oid, "trade_seqs"]})
        if final_exec_seq and final_exec_seq not in trade_seqs:
            trade_seqs.append(final_exec_seq)
        start_ts = life.loc[order_ids[0], "submit_ts"]
        end_ts = _run_end_ts(life, order_ids, final_exec_seq=final_exec_seq, terminal_type=terminal_type)
        message_count = len(order_ids) + len(cancel_seqs) + len(trade_seqs)
        price_path = [int(life.loc[oid, "submit_price_tick"]) for oid in order_ids]
        side = str(life.loc[order_ids[0], "side"])
        rows.append(
            {
                "run_id": idx,
                "code": life.loc[order_ids[0], "code"],
                "side": side,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "duration_ms": float((pd.Timestamp(end_ts) - pd.Timestamp(start_ts)).total_seconds() * 1000),
                "order_ids": order_ids,
                "order_seqs": [int(life.loc[oid, "submit_seq"]) for oid in order_ids],
                "cancel_seqs": cancel_seqs,
                "trade_seqs": trade_seqs,
                "message_count": int(message_count),
                "n_orders": len(order_ids),
                "n_cancels": len(cancel_seqs),
                "n_trades": len(trade_seqs),
                "terminal_type": terminal_type,
                "active_executed": terminal_type == "active_execution",
                "passive_executed": any(int(life.loc[oid, "traded_qty"]) > 0 for oid in order_ids),
                "price_path": price_path,
                "qty_path": [int(life.loc[oid, "submit_qty"]) for oid in order_ids],
                "repost_lag_ms": link_lags,
                "price_trend": _price_trend(side, price_path),
            }
        )
    return pd.DataFrame(rows)


def _run_end_ts(life: pd.DataFrame, order_ids: list[int], *, final_exec_seq: int, terminal_type: str) -> object:
    last = order_ids[-1]
    if final_exec_seq:
        for trade in life.loc[last, "trades"]:
            if int(trade["seq"]) == final_exec_seq:
                return trade["ts"]
    if pd.notna(life.loc[last, "cancel_ts"]):
        return life.loc[last, "cancel_ts"]
    return life.loc[last, "terminal_ts"]


def _price_trend(side: str, prices: list[int]) -> str:
    if len(prices) < 2:
        return "flat"
    diffs = [b - a for a, b in zip(prices, prices[1:])]
    if side == "B":
        if all(d >= 0 for d in diffs) and any(d > 0 for d in diffs):
            return "chasing"
        if all(d <= 0 for d in diffs) and any(d < 0 for d in diffs):
            return "conceding"
    else:
        if all(d <= 0 for d in diffs) and any(d < 0 for d in diffs):
            return "chasing"
        if all(d >= 0 for d in diffs) and any(d > 0 for d in diffs):
            return "conceding"
    return "mixed"


def _empty_links() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "from_order_id",
            "from_cancel_seq",
            "from_cancel_pos",
            "from_cancel_ts",
            "from_cancel_qty",
            "side",
            "target_kind",
            "target_order_id",
            "target_seq",
            "target_pos",
            "target_ts",
            "target_qty",
            "lag_ms",
            "link_window_ms",
            "window_offset_ms",
            "qty_tol",
            "abs_qty_tol_lots",
            "abs_qty_tol_min_lots",
            "price_band_ticks",
            "require_same_channel",
            "d_qty",
            "d_price_ticks",
            "same_channel",
        ]
    )


def _empty_runs() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "run_id",
            "code",
            "side",
            "start_ts",
            "end_ts",
            "duration_ms",
            "order_ids",
            "order_seqs",
            "cancel_seqs",
            "trade_seqs",
            "message_count",
            "n_orders",
            "n_cancels",
            "n_trades",
            "terminal_type",
            "active_executed",
            "passive_executed",
            "price_path",
            "qty_path",
            "repost_lag_ms",
            "price_trend",
        ]
    )
