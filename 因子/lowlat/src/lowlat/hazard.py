from __future__ import annotations

import numpy as np
import pandas as pd

from .book_replay import replay_best_quotes
from .events import standardize_events


def response_hazard(
    events: pd.DataFrame,
    lifecycle: pd.DataFrame | None = None,
    *,
    max_lag_ms: int = 1000,
    bin_ms: int = 10,
    analysis_phase: str | None = "cont",
) -> pd.DataFrame:
    """HS2 response hazard after quote-improvement events.

    The bin size must be chosen from D0 timestamp diagnostics; this function
    does not hard-code the NASDAQ 2-3ms interpretation.
    """
    ev = standardize_events(events)
    quotes = replay_best_quotes(ev, strict=False)
    quote_cols = [
        "event_pos",
        "best_bid_after",
        "best_ask_after",
        "bid_improved",
        "ask_improved",
    ]
    merged = ev.merge(quotes[quote_cols], on="event_pos", how="left")
    merged = merged.sort_values("event_pos").reset_index(drop=True)
    improvements = merged[(merged["etype"] == "order") & (merged["bid_improved"] | merged["ask_improved"])]
    if analysis_phase is not None and "phase" in improvements.columns:
        improvements = improvements[improvements["phase"] == analysis_phase]
    life = _lifecycle_maps(lifecycle)
    records = list(merged.itertuples(index=False))
    outcomes: list[dict[str, object]] = []
    for imp in improvements.itertuples(index=False):
        side = "B" if bool(imp.bid_improved) else "S"
        improved_price = int(imp.best_bid_after if side == "B" else imp.best_ask_after)
        t0 = pd.Timestamp(imp.ts)
        for kind in RESPONSE_KINDS:
            outcome = _first_outcome(
                records,
                start_pos=int(imp.event_pos),
                t0=t0,
                max_lag_ms=max_lag_ms,
                response_kind=kind,
                improved_side=side,
                improved_price=improved_price,
                improved_order_id=int(imp.order_id),
                lifecycle_maps=life,
            )
            outcome.update(
                {
                    "improvement_pos": int(imp.event_pos),
                    "improvement_seq": int(imp.seq),
                    "improvement_ts": imp.ts,
                    "improved_side": side,
                    "improved_price_tick": improved_price,
                    "response_kind": kind,
                }
            )
            outcomes.append(outcome)
    grid = np.arange(bin_ms, max_lag_ms + bin_ms, bin_ms)
    rows: list[dict[str, object]] = []
    obs = pd.DataFrame(outcomes)
    for kind in RESPONSE_KINDS:
        part = obs[obs["response_kind"] == kind] if len(obs) else pd.DataFrame()
        lags = part["lag_ms"] if len(part) else pd.Series(dtype=float)
        observed = part["observed"] if len(part) else pd.Series(dtype=bool)
        for upper in grid:
            lower = upper - bin_ms
            hit_window = (lags >= lower) if lower == 0 else (lags > lower)
            at_risk = int((lags >= lower).sum())
            hits = int((hit_window & (lags <= upper) & observed).sum())
            censored = int((hit_window & (lags <= upper) & ~observed).sum())
            rows.append(
                {
                    "response_kind": kind,
                    "lag_ms": int(upper),
                    "bin_ms": int(bin_ms),
                    "events": int(len(improvements)),
                    "hits": hits,
                    "censored": censored,
                    "at_risk": at_risk,
                    "hazard": hits / at_risk if at_risk else 0.0,
                }
            )
    return pd.DataFrame(rows)


RESPONSE_KINDS = [
    "same_side_order",
    "same_side_cancel",
    "trade_against_improved_quote",
]


def _first_outcome(
    records: list[object],
    *,
    start_pos: int,
    t0: pd.Timestamp,
    max_lag_ms: int,
    response_kind: str,
    improved_side: str,
    improved_price: int,
    improved_order_id: int,
    lifecycle_maps: dict[str, dict[int, object]],
) -> dict[str, object]:
    """Return first response of one kind; other event types do not censor it.

    This is a single-risk-clock adaptation for 10ms A-share timestamps. Unlike
    the original competing-risk reading of H&S, each response kind is estimated
    independently and nonmatching messages are ignored until ``max_lag_ms``.
    """
    end_ts = t0 + pd.to_timedelta(int(max_lag_ms), unit="ms")
    for i in range(start_pos + 1, len(records)):
        row = records[i]
        ts = pd.Timestamp(row.ts)
        if ts > end_ts:
            break
        lag_ms = float((ts - t0).total_seconds() * 1000)
        if _matches_response(row, response_kind, improved_side, improved_price, improved_order_id, lifecycle_maps):
            return {
                "lag_ms": lag_ms,
                "observed": True,
                "response_seq": int(row.seq),
                "response_pos": int(row.event_pos),
                "censor_seq": 0,
                "censor_pos": -1,
            }
    return {
        "lag_ms": float(max_lag_ms),
        "observed": False,
        "response_seq": 0,
        "response_pos": -1,
        "censor_seq": 0,
        "censor_pos": -1,
    }


def _matches_response(
    row: object,
    response_kind: str,
    improved_side: str,
    improved_price: int,
    improved_order_id: int,
    lifecycle_maps: dict[str, dict[int, object]],
) -> bool:
    if response_kind == "same_side_order":
        return (
            row.etype == "order"
            and str(row.side) == improved_side
            and str(row.ord_type)[:1] == "L"
            and int(row.price_tick) > 0
        )
    if response_kind == "same_side_cancel":
        side_by_order = lifecycle_maps["side_by_order"]
        return row.etype == "cancel" and str(side_by_order.get(int(row.order_id), "")) == improved_side
    if response_kind == "trade_against_improved_quote":
        if row.etype != "trade" or int(row.price_tick) != int(improved_price):
            return False
        if improved_side == "B" and int(row.bid_id) == int(improved_order_id):
            return True
        if improved_side == "S" and int(row.ask_id) == int(improved_order_id):
            return True
        active_side = _active_trade_side(row, lifecycle_maps)
        against_side = "S" if improved_side == "B" else "B"
        return active_side in {"", against_side}
    raise ValueError(f"unknown response_kind={response_kind!r}")


def _active_trade_side(row: object, lifecycle_maps: dict[str, dict[int, object]]) -> str:
    side_by_order = lifecycle_maps["side_by_order"]
    taker_by_order = lifecycle_maps["taker_by_order"]
    bid_id = int(row.bid_id)
    ask_id = int(row.ask_id)
    if bool(taker_by_order.get(bid_id, False)):
        return str(side_by_order.get(bid_id, "B"))
    if bool(taker_by_order.get(ask_id, False)):
        return str(side_by_order.get(ask_id, "S"))
    return ""


def _lifecycle_maps(lifecycle: pd.DataFrame | None) -> dict[str, dict[int, object]]:
    if lifecycle is None or lifecycle.empty:
        return {"side_by_order": {}, "taker_by_order": {}}
    return {
        "side_by_order": lifecycle.set_index("order_id")["side"].astype(str).to_dict(),
        "taker_by_order": lifecycle.set_index("order_id")["is_taker"].astype(bool).to_dict(),
    }
