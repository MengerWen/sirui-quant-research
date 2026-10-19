from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .events import add_snapshot_engine_path
from .features import BUY, SELL, FeatureState, compute_order_features, midpoint_i, normalize_ord_type, normalize_side, update_mid_change_state
from .lifecycle import build_lifecycle
from .returns import session_name


@dataclass
class ReplayResult:
    order_features: pd.DataFrame
    event_records: pd.DataFrame
    midpoints: pd.DataFrame
    lifecycle: pd.DataFrame
    quality: dict[str, int | float | str]


def replay_day(
    *,
    snapshot_engine_root: str,
    events: pd.DataFrame,
    code: str,
    date: str,
    price_scale: int = 10000,
    event_types_for_cluster: list[str] | tuple[str, ...] = ("L", "U"),
    strict: bool = True,
    continuous_only: bool = True,
    synthetic_orders: pd.DataFrame | None = None,
    replay_version: str = 'native-corrected-v1',
) -> ReplayResult:
    add_snapshot_engine_path(snapshot_engine_root)
    from snapshot.native_replay import prepare_replay, apply_replay_event

    if price_scale != 10000 and replay_version == 'native-corrected-v1':
        raise ValueError('native replay requires price_scale=10000')
    if synthetic_orders is not None and len(synthetic_orders) and replay_version == 'native-corrected-v1':
        raise ValueError('synthetic mutation requires an explicit simulation replay contract')
    book,native = prepare_replay(events,code=code,date=date,replay_version=replay_version,strict=strict)
    events = native.rename(columns={'etype':'evtype','price_tick':'price_i'})
    feature_state = FeatureState()
    clusterable_types = {x.upper()[:1] for x in event_types_for_cluster}

    feature_rows: list[dict[str, object]] = []
    event_rows: list[dict[str, object]] = []
    midpoint_rows: list[dict[str, object]] = []
    synthetic = _prepare_synthetic_orders(synthetic_orders)
    synthetic_idx = 0

    for row in events.itertuples(index=False):
        evtype = str(row.evtype)
        ts = pd.Timestamp(row.ts)
        while synthetic_idx < len(synthetic) and pd.Timestamp(synthetic.at[synthetic_idx, "data_time"]) <= ts:
            syn_row = synthetic.iloc[synthetic_idx]
            _apply_synthetic_order(
                book,
                feature_state,
                feature_rows,
                event_rows,
                code=code,
                date=date,
                row=syn_row,
                clusterable_types=clusterable_types,
                continuous_only=continuous_only,
            )
            synthetic_idx += 1
        sess = session_name(ts)
        in_continuous = sess is not None

        quote_before = (midpoint_i(book),book.best_price(BUY),book.best_price(SELL))

        if evtype == "order":
            side = normalize_side(row.side)
            ord_type = normalize_ord_type(row.ord_type)
            feat = compute_order_features(book, feature_state, ts=ts, side=side, price_i=int(row.price_i), ord_type=ord_type)
            include_feature = ord_type in clusterable_types and bool(feat["clusterable"]) and (in_continuous or not continuous_only)
            common = _common_event_fields(code, date, row, ts)
            if include_feature:
                feature_rows.append(
                    {
                        **common,
                        "side": side,
                        "order_id": int(row.order_id),
                        "qty": int(row.qty),
                        "ord_type": ord_type,
                        **feat,
                    }
                )
            event_rows.append(
                {
                    **common,
                    "event_type": "add",
                    "order_id": int(row.order_id),
                    "maker_order_id": int(row.order_id),
                    "side": side,
                    "price_tick": int(feat["price_tick"]),
                    "qty": int(row.qty),
                    "ord_type": ord_type,
                    "at_best": bool(feat["at_best"]),
                }
            )
        elif evtype == "trade":
            event_rows.extend(_trade_rows(book, code, date, row, ts))
        elif evtype == "cancel":
            event_rows.append(_cancel_row(book, code, date, row, ts))
        else:
            raise ValueError(f"unknown evtype={evtype!r}")
        from types import SimpleNamespace
        event = SimpleNamespace(**row._asdict())
        event.etype,event.price_tick = evtype,row.price_i
        apply_replay_event(book,event)
        update_mid_change_state(feature_state, book, ts)
        mid,bid,ask = quote_before if replay_version == 'original' else (midpoint_i(book),book.best_price(BUY),book.best_price(SELL))
        midpoint_rows.append(dict(code=code,date=date,data_time=ts,channel_no=int(row.channel_no),seq=int(row.seq),
            mid_tick=float(mid) if mid is not None else 0.0,best_bid_tick=int(bid or 0),best_ask_tick=int(ask or 0)))

    while synthetic_idx < len(synthetic):
        syn_row = synthetic.iloc[synthetic_idx]
        _apply_synthetic_order(
            book,
            feature_state,
            feature_rows,
            event_rows,
            code=code,
            date=date,
            row=syn_row,
            clusterable_types=clusterable_types,
            continuous_only=continuous_only,
        )
        synthetic_idx += 1

    order_features = pd.DataFrame(feature_rows)
    event_records = pd.DataFrame(event_rows)
    midpoints = pd.DataFrame(midpoint_rows)
    lifecycle = build_lifecycle(order_features, event_records)
    quality = {
        "code": code,
        "date": date,
        "n_events": int(len(events)),
        "n_order_features": int(len(order_features)),
        "n_event_records": int(len(event_records)),
        "missing_refs": int(getattr(book, "missing_refs", 0)),
        "n_synthetic_orders": int(len(synthetic)),
        "native_replay_contract": replay_version,
        "temporal_state_contract": 'post-event-hold-v1' if replay_version != 'original' else 'pre-event-hold-v1',
    }
    return ReplayResult(order_features, event_records, midpoints, lifecycle, quality)


def _common_event_fields(code: str, date: str, row: object, ts: pd.Timestamp) -> dict[str, object]:
    return {
        "code": code,
        "date": date,
        "data_time": ts,
        "channel_no": int(getattr(row, "channel_no")),
        "seq": int(getattr(row, "seq")),
    }


def _trade_rows(book: object, code: str, date: str, row: object, ts: pd.Timestamp) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for order_id in (int(row.bid_id), int(row.ask_id)):
        state = book.orders.get(order_id)
        if state is None:
            continue
        side = normalize_side(state.side)
        best = book.best_price(side)
        rows.append(
            {
                **_common_event_fields(code, date, row, ts),
                "event_type": "trade",
                "order_id": order_id,
                "maker_order_id": order_id,
                "side": side,
                "price_tick": int(row.price_i),
                "qty": int(row.qty),
                "ord_type": normalize_ord_type(state.ord_type),
                "at_best": bool(best is not None and int(state.price_i) == int(best)),
            }
        )
    return rows


def _cancel_row(book: object, code: str, date: str, row: object, ts: pd.Timestamp) -> dict[str, object]:
    order_id = int(row.order_id)
    state = book.orders.get(order_id)
    if state is None:
        side = ""
        price_tick = 0
        ord_type = ""
        at_best = False
    else:
        side = normalize_side(state.side)
        price_tick = int(state.price_i)
        ord_type = normalize_ord_type(state.ord_type)
        best = book.best_price(side)
        at_best = bool(best is not None and price_tick == int(best))
    return {
        **_common_event_fields(code, date, row, ts),
        "event_type": "cancel",
        "order_id": order_id,
        "maker_order_id": order_id,
        "side": side,
        "price_tick": price_tick,
        "qty": int(row.qty),
        "ord_type": ord_type,
        "at_best": at_best,
    }


def _prepare_synthetic_orders(synthetic_orders: pd.DataFrame | None) -> pd.DataFrame:
    if synthetic_orders is None or not len(synthetic_orders):
        return pd.DataFrame(columns=["data_time"])
    out = synthetic_orders.copy()
    out["data_time"] = pd.to_datetime(out["data_time"])
    if "synthetic_child_idx" not in out.columns:
        out["synthetic_child_idx"] = range(len(out))
    if "synthetic_agent" not in out.columns:
        out["synthetic_agent"] = "synthetic"
    if "side" not in out.columns:
        out["side"] = "B"
    if "qty" not in out.columns:
        out["qty"] = 100
    if "ord_type" not in out.columns:
        out["ord_type"] = "L"
    if "price_tick" not in out.columns:
        out["price_tick"] = 0
    out["order_id"] = out.get("order_id", pd.Series([-9_000_000_000 - i for i in range(len(out))], index=out.index))
    out["seq"] = out.get("seq", pd.Series([-9_000_000_000 - i for i in range(len(out))], index=out.index))
    out["channel_no"] = out.get("channel_no", -1)
    return out.sort_values(["data_time", "synthetic_child_idx"], kind="mergesort").reset_index(drop=True)


def _apply_synthetic_order(
    book: object,
    feature_state: FeatureState,
    feature_rows: list[dict[str, object]],
    event_rows: list[dict[str, object]],
    *,
    code: str,
    date: str,
    row: pd.Series,
    clusterable_types: set[str],
    continuous_only: bool,
) -> None:
    ts = pd.Timestamp(row["data_time"])
    sess = session_name(ts)
    if continuous_only and sess is None:
        return
    side = normalize_side(row["side"])
    ord_type = normalize_ord_type(row.get("ord_type", "L"))
    price_i = int(row.get("price_tick", 0) or 0)
    if price_i <= 0:
        best = book.best_price(side)
        price_i = int(best or 0)
    if price_i > 0 and "price_offset_ticks" in row:
        offset = int(row.get("price_offset_ticks", 0) or 0)
        price_i = price_i + offset if side == BUY else price_i - offset
    qty = int(row.get("qty", 0) or 0)
    order_id = int(row["order_id"])
    seq = int(row["seq"])
    channel_no = int(row.get("channel_no", -1))
    feat = compute_order_features(book, feature_state, ts=ts, side=side, price_i=price_i, ord_type=ord_type)
    include_feature = ord_type in clusterable_types and bool(feat["clusterable"])
    common = {
        "code": code,
        "date": date,
        "data_time": ts,
        "channel_no": channel_no,
        "seq": seq,
        "is_synthetic": True,
        "synthetic_agent": row.get("synthetic_agent", "synthetic"),
        "synthetic_child_idx": int(row.get("synthetic_child_idx", 0)),
    }
    if include_feature:
        feature_rows.append(
            {
                **common,
                "side": side,
                "order_id": order_id,
                "qty": qty,
                "ord_type": ord_type,
                **feat,
            }
        )
    event_rows.append(
        {
            **common,
            "event_type": "add",
            "order_id": order_id,
            "maker_order_id": order_id,
            "side": side,
            "price_tick": int(feat["price_tick"]),
            "qty": qty,
            "ord_type": ord_type,
            "at_best": bool(feat["at_best"]),
        }
    )
    book.apply_order(order_id, side, price_i, qty, ord_type)
    update_mid_change_state(feature_state, book, ts)
