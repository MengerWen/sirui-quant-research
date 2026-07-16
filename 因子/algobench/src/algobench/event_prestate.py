"""Causal PLAN §2.5 event pre-state over one in-memory stock-day slice."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import pandas as pd

from .event_windows import EVIDENCE_END, EVIDENCE_START, EventWindows
from .paths import ensure_reuse_paths


EVENT_IDENTITY_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "seq",
    "ts",
    "event_pos",
    "etype",
    "event_leg",
    "action_order_id",
    "action_side",
    "ord_type",
    "price_tick",
    "qty",
)

PRE_STATE_FEATURE_COLUMNS = (
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "best_bid_qty_pre",
    "best_ask_qty_pre",
    "bid_prices_topn_pre",
    "bid_qty_topn_pre",
    "ask_prices_topn_pre",
    "ask_qty_topn_pre",
    "bid_depth_topn_pre",
    "ask_depth_topn_pre",
    "bid_depth_total_pre",
    "ask_depth_total_pre",
    "spread_ticks_pre",
    "same_best_qty_pre",
    "opponent_best_qty_pre",
    "same_depth_topn_pre",
    "opponent_depth_topn_pre",
    "book_imbalance_pre",
    "microprice_tick_pre",
    "price_level_qty_pre",
    "qty_ahead_pre",
    "last_trade_side_pre",
    "last_trade_direction_pre",
    "last_trade_qty_pre",
    "recent_trade_count_pre",
    "recent_trade_qty_pre",
    "trade_intensity_pre",
    "pre_state_complete_pre",
    "ref_complete_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
)

EVENT_PRESTATE_COLUMNS = EVENT_IDENTITY_COLUMNS + PRE_STATE_FEATURE_COLUMNS


@dataclass(frozen=True)
class _Action:
    leg: str
    order_id: int
    side: str
    ord_type: str
    price_tick: int
    ref_complete: bool


@dataclass(frozen=True)
class _PriorTrade:
    ts: pd.Timestamp
    qty: int
    direction: int


@dataclass
class _SubmitMeta:
    seq: int
    event_pos: int
    last_related_event_pos: int
    side: str
    ord_type: str
    price_tick: int
    best_bid_tick_pre: int | None
    best_ask_tick_pre: int | None


class _FenwickTree:
    """Integer prefix sums with O(log n) point updates and tail appends."""

    __slots__ = ("_tree",)

    def __init__(self, size: int = 0) -> None:
        self._tree = [0] * (int(size) + 1)

    @property
    def size(self) -> int:
        return len(self._tree) - 1

    def append(self, value: int) -> int:
        index = len(self._tree)
        lower = index - (index & -index)
        covered = self.prefix_sum(index - 1) - self.prefix_sum(lower)
        self._tree.append(covered + int(value))
        return index

    def add(self, index: int, delta: int) -> None:
        position = int(index)
        if position <= 0 or position > self.size:
            raise IndexError(f"Fenwick index out of range: {position}")
        while position <= self.size:
            self._tree[position] += int(delta)
            position += position & -position

    def prefix_sum(self, index: int) -> int:
        position = min(max(int(index), 0), self.size)
        total = 0
        while position > 0:
            total += self._tree[position]
            position -= position & -position
        return int(total)


@dataclass
class _FifoOrder:
    side: str
    price_tick: int
    position: int
    remaining: int


class _PriceTimeFifo:
    """Incremental price-priority totals plus FIFO within each price level."""

    __slots__ = ("_levels", "_orders", "_price_index", "_side_totals")

    def __init__(self, price_ticks: list[int]) -> None:
        prices = sorted({int(value) for value in price_ticks if int(value) > 0})
        self._price_index = {price: index for index, price in enumerate(prices, start=1)}
        self._side_totals = {
            "B": _FenwickTree(len(prices)),
            "S": _FenwickTree(len(prices)),
        }
        self._levels: dict[tuple[str, int], _FenwickTree] = {}
        self._orders: dict[int, _FifoOrder] = {}

    def qty_ahead(self, action: _Action, common: dict[str, object]) -> object:
        if action.leg == "order":
            price_tick = _action_level_price(action, common)
            if action.side not in self._side_totals or price_tick <= 0 or action.ord_type == "M":
                return pd.NA
            level = self._level(action.side, price_tick)
            return self._better_price_qty(action.side, price_tick) + level.prefix_sum(
                level.size
            )

        state = self._orders.get(int(action.order_id))
        if state is None:
            return pd.NA
        same_level_ahead = self._level(state.side, state.price_tick).prefix_sum(
            state.position - 1
        )
        return self._better_price_qty(state.side, state.price_tick) + same_level_ahead

    def add_from_book(self, book: object, order_id: int) -> None:
        state = book.orders.get(int(order_id))
        if state is None or not bool(state.resting) or int(state.remaining) <= 0:
            return
        previous = self._orders.get(int(order_id))
        if previous is not None and previous.remaining > 0:
            raise ValueError(f"duplicate live FIFO order_id={order_id}")
        side = str(state.side)
        price_tick = int(state.price_i)
        remaining = int(state.remaining)
        if side not in self._side_totals or price_tick not in self._price_index:
            raise ValueError(
                f"FIFO order has an unregistered price side={side!r} price_tick={price_tick}"
            )
        position = self._level(side, price_tick).append(remaining)
        self._orders[int(order_id)] = _FifoOrder(
            side=side,
            price_tick=price_tick,
            position=position,
            remaining=remaining,
        )
        self._side_totals[side].add(self._price_index[price_tick], remaining)

    def reduce(self, order_id: int, requested_qty: int) -> None:
        state = self._orders.get(int(order_id))
        if state is None:
            return
        reduction = min(max(int(requested_qty), 0), max(int(state.remaining), 0))
        if reduction == 0:
            return
        self._level(state.side, state.price_tick).add(state.position, -reduction)
        self._side_totals[state.side].add(self._price_index[state.price_tick], -reduction)
        state.remaining -= reduction

    def _level(self, side: str, price_tick: int) -> _FenwickTree:
        return self._levels.setdefault((str(side), int(price_tick)), _FenwickTree())

    def _better_price_qty(self, side: str, price_tick: int) -> int:
        index = self._price_index.get(int(price_tick))
        if index is None:
            raise ValueError(f"FIFO price is absent from the stock-day coordinates: {price_tick}")
        totals = self._side_totals[str(side)]
        if side == "B":
            return totals.prefix_sum(totals.size) - totals.prefix_sum(index)
        return totals.prefix_sum(index - 1)


def build_event_prestate(
    windows: EventWindows,
    *,
    top_n: int = 5,
    trade_lookback_ms: int = 1000,
) -> pd.DataFrame:
    """Capture one causal pre-state row per evidence action.

    A trade emits a bid and an ask action leg.  Context rows restore the
    opening book but are not emitted and do not seed evidence-window recent
    trade activity.  The current event is applied only after all of its rows
    have been materialised.
    """

    if int(top_n) <= 0:
        raise ValueError("top_n must be positive")
    if int(trade_lookback_ms) <= 0:
        raise ValueError("trade_lookback_ms must be positive")

    context = windows.context_events.copy()
    evidence = windows.evidence_events.copy()
    if context.empty and evidence.empty:
        return _empty_event_prestate(top_n=top_n, trade_lookback_ms=trade_lookback_ms)
    context["formal_view"] = "context"
    evidence["formal_view"] = "evidence"
    replay_input = pd.concat([context, evidence], ignore_index=True)

    ensure_reuse_paths()
    from lowlat.events import standardize_events
    from snapshot.orderbook import BUY, SELL, OrderBook, normalize_ord_type, normalize_side

    events = standardize_events(replay_input)
    day, code, channel_no = _validate_stock_day(events)
    _validate_views(events, day)
    if events.duplicated(["channel_no", "seq"]).any():
        raise ValueError("event pre-state requires unique seq within the stock-day channel")

    book = OrderBook(strict=False)
    order_prices = pd.to_numeric(
        events.loc[events["etype"].astype(str).eq("order"), "price_tick"],
        errors="coerce",
    )
    fifo = _PriceTimeFifo(
        [int(value) for value in order_prices.dropna().tolist() if int(value) > 0]
    )
    submit_meta_by_order: dict[int, _SubmitMeta] = {}
    recent_trades: deque[_PriorTrade] = deque()
    last_trade_side = ""
    last_trade_direction = 0
    last_trade_qty = 0
    rows: list[dict[str, object]] = []
    lookback = pd.Timedelta(milliseconds=int(trade_lookback_ms))
    lookback_seconds = float(trade_lookback_ms) / 1000.0

    for event in events.itertuples(index=False):
        event_ts = pd.Timestamp(event.ts)
        is_evidence = str(event.formal_view) == "evidence"

        if is_evidence:
            cutoff = event_ts - lookback
            while recent_trades and recent_trades[0].ts < cutoff:
                recent_trades.popleft()
            active_recent = [trade for trade in recent_trades if trade.ts <= event_ts]
            recent_qty = int(sum(trade.qty for trade in active_recent))
            common = _book_prestate(book, top_n=int(top_n), buy=BUY, sell=SELL)
            actions = _actions_before(
                event,
                book=book,
                normalize_side=normalize_side,
                normalize_ord_type=normalize_ord_type,
            )
            for action in actions:
                eligibility = _order_eligibility(
                    event,
                    action=action,
                    common=common,
                )
                rows.append(
                    {
                        "date": day.date().isoformat(),
                        "code": code,
                        "channel_no": channel_no,
                        "seq": int(event.seq),
                        "ts": event_ts,
                        "event_pos": int(event.event_pos),
                        "etype": str(event.etype),
                        "event_leg": action.leg,
                        "action_order_id": action.order_id,
                        "action_side": action.side,
                        "ord_type": action.ord_type,
                        "price_tick": action.price_tick,
                        "qty": int(event.qty),
                        **common,
                        **_side_relative_prestate(book, action, common),
                        "qty_ahead_pre": fifo.qty_ahead(action, common),
                        "last_trade_side_pre": last_trade_side,
                        "last_trade_direction_pre": last_trade_direction,
                        "last_trade_qty_pre": last_trade_qty,
                        "recent_trade_count_pre": len(active_recent),
                        "recent_trade_qty_pre": recent_qty,
                        "trade_intensity_pre": recent_qty / lookback_seconds,
                        "ref_complete_pre": action.ref_complete,
                        **eligibility,
                    }
                )

        event_kind = str(event.etype)
        if event_kind == "order":
            order_id = int(event.order_id)
            submit_meta_by_order[order_id] = _SubmitMeta(
                seq=int(event.seq),
                event_pos=int(event.event_pos),
                last_related_event_pos=int(event.event_pos),
                side=normalize_side(event.side),
                ord_type=normalize_ord_type(event.ord_type),
                price_tick=int(event.price_tick),
                best_bid_tick_pre=_book_best_or_none(book, BUY),
                best_ask_tick_pre=_book_best_or_none(book, SELL),
            )
            book.apply_order(
                order_id,
                str(event.side),
                int(event.price_tick),
                int(event.qty),
                str(event.ord_type),
            )
            fifo.add_from_book(book, order_id)
        elif event_kind == "trade":
            bid_id = int(event.bid_id)
            ask_id = int(event.ask_id)
            if is_evidence:
                direction = _trade_direction(
                    bid_id,
                    ask_id,
                    trade_event_pos=int(event.event_pos),
                    submit_meta_by_order=submit_meta_by_order,
                )
                last_trade_direction = direction
                last_trade_side = "B" if direction > 0 else "S" if direction < 0 else ""
                last_trade_qty = int(event.qty)
                recent_trades.append(
                    _PriorTrade(ts=event_ts, qty=int(event.qty), direction=direction)
                )
            book.apply_trade(bid_id, ask_id, int(event.qty))
            fifo.reduce(bid_id, int(event.qty))
            fifo.reduce(ask_id, int(event.qty))
            for order_id in (bid_id, ask_id):
                meta = submit_meta_by_order.get(order_id)
                if meta is not None:
                    meta.last_related_event_pos = int(event.event_pos)
        elif event_kind == "cancel":
            order_id = int(event.order_id)
            book.apply_cancel(order_id, int(event.qty))
            fifo.reduce(order_id, int(event.qty))
            meta = submit_meta_by_order.get(order_id)
            if meta is not None:
                meta.last_related_event_pos = int(event.event_pos)
        else:
            raise ValueError(f"unknown event type: {event_kind!r}")

    result = pd.DataFrame(rows, columns=EVENT_PRESTATE_COLUMNS)
    if result.empty:
        return _empty_event_prestate(top_n=top_n, trade_lookback_ms=trade_lookback_ms)
    for column in (
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "spread_ticks_pre",
        "qty_ahead_pre",
        "amount_reference_price_tick_pre",
    ):
        result[column] = pd.array(result[column], dtype="Int64")
    for column in (
        "pre_state_complete_pre",
        "ref_complete_pre",
        "count_eligible_pre",
        "qty_eligible_pre",
        "amount_eligible_pre",
    ):
        result[column] = pd.array(result[column], dtype="boolean")
    result.attrs["event_prestate_schema_version"] = "event_prestate_v1"
    result.attrs["window"] = "win_0930_1030"
    result.attrs["top_n"] = int(top_n)
    result.attrs["trade_lookback_ms"] = int(trade_lookback_ms)
    result.attrs["fifo_queue_schema_version"] = "fifo_queue_v1"
    return result


def _validate_stock_day(events: pd.DataFrame) -> tuple[pd.Timestamp, str, int]:
    days = events["ts"].dt.normalize().drop_duplicates()
    codes = events["code"].astype(str).drop_duplicates()
    channels = events["channel_no"].astype("int64").drop_duplicates()
    if len(days) != 1:
        raise ValueError("event pre-state requires exactly one trading date")
    if len(codes) != 1:
        raise ValueError("event pre-state requires exactly one code")
    if len(channels) != 1:
        raise ValueError("event pre-state requires channel_no to be constant per stock-day")
    return pd.Timestamp(days.iloc[0]), str(codes.iloc[0]), int(channels.iloc[0])


def _validate_views(events: pd.DataFrame, day: pd.Timestamp) -> None:
    start = day + EVIDENCE_START
    end = day + EVIDENCE_END
    context = events["formal_view"].eq("context")
    evidence = events["formal_view"].eq("evidence")
    if not events.loc[context, "ts"].lt(start).all():
        raise ValueError("context_events must be strictly before 09:30")
    evidence_ts = events.loc[evidence, "ts"]
    if not (evidence_ts.ge(start) & evidence_ts.lt(end)).all():
        raise ValueError("evidence_events must be inside [09:30,10:30)")
    context_seq = events.loc[context, "seq"]
    evidence_seq = events.loc[evidence, "seq"]
    if len(context_seq) and len(evidence_seq) and int(context_seq.max()) >= int(evidence_seq.min()):
        raise ValueError("context seq must precede every evidence seq")


def _book_prestate(book: object, *, top_n: int, buy: str, sell: str) -> dict[str, object]:
    bid_prices, bid_qty = book.depth(buy, top_n=top_n)
    ask_prices, ask_qty = book.depth(sell, top_n=top_n)
    all_bid_qty = int(sum(book.bid_book.values()))
    all_ask_qty = int(sum(book.ask_book.values()))
    best_bid = int(bid_prices[0]) if bid_prices else None
    best_ask = int(ask_prices[0]) if ask_prices else None
    best_bid_qty = int(bid_qty[0]) if bid_qty else 0
    best_ask_qty = int(ask_qty[0]) if ask_qty else 0
    bid_topn = int(sum(bid_qty))
    ask_topn = int(sum(ask_qty))
    depth_total = bid_topn + ask_topn
    bbo_depth = best_bid_qty + best_ask_qty
    complete = bool(best_bid is not None and best_ask is not None and bbo_depth > 0)
    return {
        "best_bid_tick_pre": best_bid if best_bid is not None else pd.NA,
        "best_ask_tick_pre": best_ask if best_ask is not None else pd.NA,
        "best_bid_qty_pre": best_bid_qty,
        "best_ask_qty_pre": best_ask_qty,
        "bid_prices_topn_pre": [int(value) for value in bid_prices],
        "bid_qty_topn_pre": [int(value) for value in bid_qty],
        "ask_prices_topn_pre": [int(value) for value in ask_prices],
        "ask_qty_topn_pre": [int(value) for value in ask_qty],
        "bid_depth_topn_pre": bid_topn,
        "ask_depth_topn_pre": ask_topn,
        "bid_depth_total_pre": all_bid_qty,
        "ask_depth_total_pre": all_ask_qty,
        "spread_ticks_pre": best_ask - best_bid if complete else pd.NA,
        "book_imbalance_pre": (bid_topn - ask_topn) / depth_total if depth_total else float("nan"),
        "microprice_tick_pre": (
            (best_ask * best_bid_qty + best_bid * best_ask_qty) / bbo_depth
            if complete
            else float("nan")
        ),
        "pre_state_complete_pre": complete,
    }


def _actions_before(
    event: object,
    *,
    book: object,
    normalize_side,
    normalize_ord_type,
) -> tuple[_Action, ...]:
    kind = str(getattr(event, "etype"))
    if kind == "order":
        return (
            _Action(
                leg="order",
                order_id=int(getattr(event, "order_id")),
                side=normalize_side(getattr(event, "side")),
                ord_type=normalize_ord_type(getattr(event, "ord_type")),
                price_tick=int(getattr(event, "price_tick")),
                ref_complete=True,
            ),
        )
    if kind == "cancel":
        order_id = int(getattr(event, "order_id"))
        state = book.orders.get(order_id)
        return (
            _Action(
                leg="cancel",
                order_id=order_id,
                side=str(state.side) if state is not None else "",
                ord_type=str(state.ord_type) if state is not None else "",
                price_tick=int(state.price_i) if state is not None else 0,
                ref_complete=state is not None,
            ),
        )
    if kind == "trade":
        bid_id = int(getattr(event, "bid_id"))
        ask_id = int(getattr(event, "ask_id"))
        bid = book.orders.get(bid_id)
        ask = book.orders.get(ask_id)
        refs_complete = bid is not None and ask is not None
        return (
            _Action(
                leg="trade_bid",
                order_id=bid_id,
                side="B",
                ord_type=str(bid.ord_type) if bid is not None else "",
                price_tick=int(bid.price_i) if bid is not None else 0,
                ref_complete=refs_complete,
            ),
            _Action(
                leg="trade_ask",
                order_id=ask_id,
                side="S",
                ord_type=str(ask.ord_type) if ask is not None else "",
                price_tick=int(ask.price_i) if ask is not None else 0,
                ref_complete=refs_complete,
            ),
        )
    raise ValueError(f"unknown event type: {kind!r}")


def _side_relative_prestate(
    book: object,
    action: _Action,
    common: dict[str, object],
) -> dict[str, int]:
    if action.side == "B":
        same_best = int(common["best_bid_qty_pre"])
        opponent_best = int(common["best_ask_qty_pre"])
        same_topn = int(common["bid_depth_topn_pre"])
        opponent_topn = int(common["ask_depth_topn_pre"])
        levels = book.bid_book
    elif action.side == "S":
        same_best = int(common["best_ask_qty_pre"])
        opponent_best = int(common["best_bid_qty_pre"])
        same_topn = int(common["ask_depth_topn_pre"])
        opponent_topn = int(common["bid_depth_topn_pre"])
        levels = book.ask_book
    else:
        same_best = opponent_best = same_topn = opponent_topn = 0
        levels = {}

    level_price = _action_level_price(action, common)
    return {
        "same_best_qty_pre": same_best,
        "opponent_best_qty_pre": opponent_best,
        "same_depth_topn_pre": same_topn,
        "opponent_depth_topn_pre": opponent_topn,
        "price_level_qty_pre": int(levels.get(level_price, 0)) if level_price > 0 else 0,
    }


def _action_level_price(action: _Action, common: dict[str, object]) -> int:
    if action.leg == "order" and action.ord_type == "U":
        value = common["best_bid_tick_pre"] if action.side == "B" else common["best_ask_tick_pre"]
        return 0 if pd.isna(value) else int(value)
    if action.leg == "order" and action.ord_type == "M":
        return 0
    return int(action.price_tick)


def _order_eligibility(
    event: object,
    *,
    action: _Action,
    common: dict[str, object],
) -> dict[str, object]:
    if action.leg != "order":
        return {
            "amount_reference_price_tick_pre": pd.NA,
            "amount_reference_reason_pre": "not_applicable",
            "count_eligible_pre": pd.NA,
            "qty_eligible_pre": pd.NA,
            "amount_eligible_pre": pd.NA,
        }

    base_eligible = bool(action.order_id > 0 and int(getattr(event, "qty")) > 0)
    reference: object = pd.NA
    reason = "unsupported_ord_type"
    if action.ord_type == "L":
        if action.price_tick > 0:
            reference = int(action.price_tick)
            reason = "submit_price"
        else:
            reason = "invalid_limit_price"
    elif action.ord_type == "M":
        candidate = common["best_ask_tick_pre"] if action.side == "B" else common["best_bid_tick_pre"]
        if not pd.isna(candidate) and int(candidate) > 0:
            reference = int(candidate)
            reason = "opponent_bbo"
        else:
            reason = "missing_opponent_bbo"
    elif action.ord_type == "U":
        candidate = common["best_bid_tick_pre"] if action.side == "B" else common["best_ask_tick_pre"]
        if not pd.isna(candidate) and int(candidate) > 0:
            reference = int(candidate)
            reason = "same_side_bbo"
        else:
            reason = "missing_same_side_bbo"

    amount_eligible = bool(base_eligible and not pd.isna(reference) and int(reference) > 0)
    return {
        "amount_reference_price_tick_pre": reference,
        "amount_reference_reason_pre": reason,
        "count_eligible_pre": base_eligible,
        "qty_eligible_pre": base_eligible,
        "amount_eligible_pre": amount_eligible,
    }


def _trade_direction(
    bid_id: int,
    ask_id: int,
    *,
    trade_event_pos: int,
    submit_meta_by_order: dict[int, _SubmitMeta],
) -> int:
    bid = submit_meta_by_order.get(int(bid_id))
    ask = submit_meta_by_order.get(int(ask_id))
    if bid is None or ask is None or bid.seq == ask.seq:
        return 0
    candidate = bid if bid.seq > ask.seq else ask
    expected_side = "B" if candidate is bid else "S"
    if candidate.side != expected_side:
        return 0
    if int(trade_event_pos) != candidate.last_related_event_pos + 1:
        return 0
    opponent_best = (
        candidate.best_ask_tick_pre
        if candidate.side == "B"
        else candidate.best_bid_tick_pre
    )
    if opponent_best is None or opponent_best <= 0:
        return 0
    if candidate.ord_type == "M":
        return 1 if candidate.side == "B" else -1
    if candidate.ord_type != "L" or candidate.price_tick <= 0:
        return 0
    marketable = (
        candidate.price_tick >= opponent_best
        if candidate.side == "B"
        else candidate.price_tick <= opponent_best
    )
    if not marketable:
        return 0
    return 1 if candidate.side == "B" else -1


def _book_best_or_none(book: object, side: str) -> int | None:
    value = book.best_price(side)
    return int(value) if value is not None else None


def _empty_event_prestate(*, top_n: int, trade_lookback_ms: int) -> pd.DataFrame:
    result = pd.DataFrame(columns=EVENT_PRESTATE_COLUMNS)
    result.attrs["event_prestate_schema_version"] = "event_prestate_v1"
    result.attrs["window"] = "win_0930_1030"
    result.attrs["top_n"] = int(top_n)
    result.attrs["trade_lookback_ms"] = int(trade_lookback_ms)
    result.attrs["fifo_queue_schema_version"] = "fifo_queue_v1"
    return result
