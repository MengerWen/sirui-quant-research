"""Causal PLAN §2.5 event pre-state over one in-memory stock-day slice."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .event_windows import EventWindows
from .formal_evaluation_specs import FactorWindowSpec
from .paths import ensure_reuse_paths
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions, attach_replay_metadata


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
TOPN_BOUNDARY_COLUMNS = ("bid_topn_count_pre", "ask_topn_count_pre",
    "bid_topn_boundary_pre", "ask_topn_boundary_pre")
PAIR_CANDIDATE_PRESTATE_COLUMNS = (
    "seq",
    "event_leg",
    "action_order_id",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "spread_ticks_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
)
PAIR_CANDIDATE_PRESTATE_LEGS = ("order", "cancel")


class _PostStateFrame:
    def __init__(self, frame=None, *, factory=None, args=(), kwargs=None, projection_factory=None):
        import threading
        self._frame, self._factory = frame, factory
        self._args, self._kwargs = args, kwargs or {}
        self._projection_factory = projection_factory
        self._projection_frame = None
        self._transforms = []
        self._lock = threading.RLock()

    @classmethod
    def deferred(cls, factory, *args, projection_factory=None, **kwargs):
        return cls(factory=factory, args=args, kwargs=kwargs, projection_factory=projection_factory)

    def project(self, columns):
        with self._lock:
            if self._projection_frame is not None and set(columns).issubset(self._projection_frame.columns):
                return self._projection_frame.loc[:, list(columns)].copy()
            if (self._factory is not None and self._projection_factory is not None
                    and all(len(row) == 4 and row[3] is not None for row in self._transforms)):
                required = tuple(dict.fromkeys((*columns,
                    *(name for row in self._transforms for name in row[3]))))
                value = self._projection_factory(*self._args, columns=required, **self._kwargs)
                for function, args, kwargs, _ in self._transforms:
                    value = function(value, *args, **kwargs)
                self._projection_frame = value
                return value.loc[:, list(columns)].copy()
            return self.frame.loc[:, list(columns)]

    @property
    def frame(self):
        with self._lock:
            if self._factory is not None:
                value = self._factory(*self._args, **self._kwargs)
                for function, args, kwargs, *_ in self._transforms:
                    value = function(value, *args, **kwargs)
                self._frame, self._factory = value, None
                self._projection_factory = None
                self._projection_frame = None
                self._args, self._kwargs, self._transforms = (), {}, []
            return self._frame

    def transform(self, function, *args, projection_columns=None, **kwargs):
        with self._lock:
            self._projection_frame = None
            if self._factory is not None:
                self._transforms.append((function, args, kwargs,
                    None if projection_columns is None else tuple(projection_columns)))
            else:
                self._frame = function(self._frame, *args, **kwargs)

    def __getstate__(self):
        with self._lock:
            return {name: value for name, value in self.__dict__.items() if name != '_lock'}

    def __setstate__(self, state):
        import threading
        if 'frame' in state and '_factory' not in state:
            state = dict(_frame=state['frame'], _factory=None, _args=(), _kwargs={}, _transforms=[])
        state.setdefault('_projection_factory', None)
        state.setdefault('_projection_frame', None)
        self.__dict__.update(state)
        self._lock = threading.RLock()

    def __deepcopy__(self, memo):
        return self

    def __eq__(self, other):
        return self is other or isinstance(other, _PostStateFrame) and self.frame.equals(other.frame)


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

    __slots__ = ("_tree", "_total")

    def __init__(self, size: int = 0) -> None:
        self._tree = [0] * (int(size) + 1)
        self._total = 0

    @property
    def size(self) -> int:
        return len(self._tree) - 1

    def append(self, value: int) -> int:
        index = len(self._tree)
        lower = index - (index & -index)
        covered = self.prefix_sum(index - 1) - self.prefix_sum(lower)
        change = int(value)
        self._tree.append(covered + change)
        self._total += change
        return index

    def add(self, index: int, delta: int) -> None:
        position = int(index)
        if position <= 0 or position > self.size:
            raise IndexError(f"Fenwick index out of range: {position}")
        change = int(delta)
        size = len(self._tree) - 1
        while position <= size:
            self._tree[position] += change
            position += position & -position
        self._total += change

    def prefix_sum(self, index: int) -> int:
        position = min(max(int(index), 0), self.size)
        total = 0
        while position > 0:
            total += self._tree[position]
            position -= position & -position
        return int(total)

    @property
    def total(self) -> int:
        return int(self._total)

    def find_by_order(self, rank: int) -> int:
        """Return the 1-based index containing one positive prefix rank."""

        target = int(rank)
        if target <= 0 or target > self.total:
            raise IndexError(f"Fenwick rank out of range: {target}")
        size = len(self._tree) - 1
        index = 0
        bit = 1 << (size.bit_length() - 1)
        while bit:
            candidate = index + bit
            if candidate <= size and self._tree[candidate] < target:
                target -= self._tree[candidate]
                index = candidate
            bit >>= 1
        return index + 1


class _DepthIndex:
    """Fixed-coordinate depth totals with directly sliceable active levels."""

    __slots__ = (
        "_prices",
        "_price_positions",
        "_quantities",
        "_active_positions",
        "_totals",
    )

    def __init__(self, price_ticks: list[int]) -> None:
        self._prices = np.asarray(
            sorted({int(value) for value in price_ticks if int(value) > 0}),
            dtype=np.int64,
        )
        self._price_positions = {
            int(price): position
            for position, price in enumerate(self._prices.tolist())
        }
        size = len(self._prices)
        self._quantities = {
            "B": np.zeros(size, dtype=np.int64),
            "S": np.zeros(size, dtype=np.int64),
        }
        self._active_positions: dict[str, list[int]] = {"B": [], "S": []}
        self._totals = {"B": 0, "S": 0}

    def price_position(self, price_tick: int) -> int:
        try:
            return self._price_positions[int(price_tick)]
        except KeyError as exc:
            raise ValueError(
                f"price is absent from stock-day coordinates: {price_tick}"
            ) from exc

    def add(self, side: int | str, price_position: int, delta: int) -> None:
        normalized = _depth_side(side)
        position = int(price_position)
        if position < 0 or position >= len(self._prices):
            raise IndexError(f"depth price position out of range: {position}")
        change = int(delta)
        previous = int(self._quantities[normalized][position])
        updated = previous + change
        if updated < 0:
            raise ValueError(
                "negative incremental depth "
                f"side={normalized} price={int(self._prices[position])} "
                f"qty={updated}"
            )
        if change == 0:
            return
        self._quantities[normalized][position] = updated
        self._totals[normalized] += change
        if previous == 0 and updated > 0:
            insort(self._active_positions[normalized], position)
        elif previous > 0 and updated == 0:
            active = self._active_positions[normalized]
            active_position = bisect_left(active, position)
            if (
                active_position >= len(active)
                or active[active_position] != position
            ):
                raise RuntimeError(
                    "active depth position missing during zero transition"
                )
            active.pop(active_position)

    def total(self, side: int | str) -> int:
        return int(self._totals[_depth_side(side)])

    def best(self, side: int | str) -> tuple[int | None, int]:
        normalized = _depth_side(side)
        active = self._active_positions[normalized]
        if not active:
            return None, 0
        position = active[-1] if normalized == "B" else active[0]
        return (
            int(self._prices[position]),
            int(self._quantities[normalized][position]),
        )

    def top_n(
        self,
        side: int | str,
        n: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        normalized = _depth_side(side)
        active = self._active_positions[normalized]
        active_total = len(active)
        count = min(max(int(n), 0), active_total)
        if count == 0:
            return (
                np.empty(0, dtype=np.int64),
                np.empty(0, dtype=np.int64),
            )
        if normalized == "B":
            selected = active[-count:][::-1]
        else:
            selected = active[:count]
        positions = np.asarray(selected, dtype=np.intp)
        return (
            self._prices[positions].copy(),
            self._quantities[normalized][positions].copy(),
        )


def _depth_side(side: int | str) -> str:
    if side in (1, "B"):
        return "B"
    if side in (-1, "S"):
        return "S"
    raise ValueError(f"unsupported depth side: {side!r}")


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


def _resting_depth_state(
    book: object,
    order_id: int,
) -> tuple[str, int, int] | None:
    state = book.orders.get(int(order_id))
    if (
        state is None
        or not bool(state.resting)
        or int(state.remaining) <= 0
    ):
        return None
    return str(state.side), int(state.price_i), int(state.remaining)


def _sync_depth_order(
    depth_index: _DepthIndex,
    *,
    before: tuple[str, int, int] | None,
    after: tuple[str, int, int] | None,
) -> None:
    if before is not None:
        side, price_tick, quantity = before
        depth_index.add(
            side,
            depth_index.price_position(price_tick),
            -quantity,
        )
    if after is not None:
        side, price_tick, quantity = after
        depth_index.add(
            side,
            depth_index.price_position(price_tick),
            quantity,
        )


def build_event_prestate(
    windows: EventWindows,
    *,
    top_n: int = 5,
    trade_lookback_ms: int = 1000,
    lifecycle_replay: object | None = None,
    accelerated: bool = True,
    projected_columns: Sequence[str] | None = None,
    emitted_event_legs: Sequence[str] | None = None,
    _column_hashes: dict | None = None,
    _replay_book: object | None = None,
    _capture_post: bool = False,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    replay_plan: object | None = None,
    capture_post: bool = False,
) -> pd.DataFrame:
    """Capture one causal pre-state row per evidence action.

    By default, a trade emits a bid and an ask action leg.  A projection may
    retain either leg when downstream logic consumes only event-level state.
    Context rows restore the opening book but are not emitted and do not seed
    evidence-window recent trade activity.  The current event is applied only
    after all of its rows have been materialised.
    """

    if not isinstance(replay_options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    explicit_post_capture = bool(_capture_post or capture_post)
    _capture_post = bool(explicit_post_capture or replay_options.post_event_hold)
    if int(top_n) <= 0:
        raise ValueError("top_n must be positive")
    if int(trade_lookback_ms) <= 0:
        raise ValueError("trade_lookback_ms must be positive")
    if lifecycle_replay is not None and not callable(
        getattr(lifecycle_replay, "consume", None)
    ):
        raise TypeError("lifecycle_replay must expose consume(row, submit_pre=...)")
    allowed_columns = EVENT_PRESTATE_COLUMNS + (("trade_price_tick", "trade_direction") if replay_options.execution_prices else ())
    columns = (
        allowed_columns
        if projected_columns is None
        else tuple(dict.fromkeys(str(value) for value in projected_columns))
    )
    if replay_options.execution_prices:
        columns = tuple(dict.fromkeys((*columns, 'trade_price_tick', 'trade_direction')))
    unknown_columns = sorted(set(columns) - set(allowed_columns + TOPN_BOUNDARY_COLUMNS))
    if unknown_columns or not columns:
        raise ValueError(
            "event prestate projection contains invalid columns: "
            f"{unknown_columns or ['<empty>']}"
        )
    legs = (
        ("order", "trade_bid", "trade_ask", "cancel")
        if emitted_event_legs is None
        else tuple(dict.fromkeys(str(value) for value in emitted_event_legs))
    )
    unknown_legs = sorted(
        set(legs) - {"order", "trade_bid", "trade_ask", "cancel"}
    )
    if unknown_legs or not legs:
        raise ValueError(
            "event prestate emitted legs contain invalid values: "
            f"{unknown_legs or ['<empty>']}"
        )
    context = windows.context_events
    evidence = windows.evidence_events
    if context.empty and evidence.empty:
        empty = _empty_event_prestate(top_n=top_n, trade_lookback_ms=trade_lookback_ms,
            window_spec=windows.window_spec)
        if replay_options.execution_prices:
            for field in ('trade_price_tick', 'trade_direction'):
                empty[field] = pd.Series(dtype='int64')
        result = _project_event_prestate(
            empty,
            columns=columns,
            legs=legs,
        )
        return attach_replay_metadata(result, replay_options, accelerated=False, plan=replay_plan)
    if windows.canonical_block is not None:
        events = windows.canonical_block.frame.iloc[
            windows.canonical_block.replay_positions
        ]
    else:
        context = context.copy()
        evidence = evidence.copy()
        context["formal_view"] = "context"
        evidence["formal_view"] = "evidence"
        replay_input = pd.concat([context, evidence], ignore_index=True)
        ensure_reuse_paths()
        from lowlat.events import standardize_events

        events = standardize_events(replay_input)

    ensure_reuse_paths()
    from snapshot.orderbook import BUY, SELL, OrderBook, normalize_ord_type, normalize_side
    day, code, channel_no = _validate_stock_day(events)
    from .sse_reconstruction import is_sse_frame
    is_sse = is_sse_frame(events)
    replay_options = replay_options.resolve(is_sse=is_sse)
    if is_sse and (replay_options.fix_a or replay_plan is not None):
        raise ValueError("SZSE replay options require native SZSE events")
    from .replay_options import validate_replay_events
    validate_replay_events(replay_options, events)
    if not is_sse and replay_plan is None and (replay_options.enabled or capture_post):
        from .szse_replay import ReplayPlan
        from .replay_options import evidence_cutoff
        replay_plan = ReplayPlan.from_events(events, cutoff=evidence_cutoff(windows, events),
            cancel_classification=replay_options.cancel_classification,
            terminal_closure=replay_options.terminal_closure)
    from .replay_options import validate_replay_plan
    validate_replay_plan(replay_options, replay_plan, events=events)
    day_text = day.date().isoformat()
    _validate_views(events, day, windows.window_spec)
    if events.duplicated(["channel_no", "seq"]).any():
        raise ValueError("event pre-state requires unique seq within the stock-day channel")
    if is_sse and not events["ts"].is_monotonic_increasing:
        raise ValueError("SSE event time reverses channel sequence")
    if is_sse and lifecycle_replay is not None:
        raise ValueError("SSE native resting events do not certify original submission attributes")
    if accelerated and lifecycle_replay is None and not is_sse and _replay_book is None:
        from .event_prestate_accel import build_event_prestate_accelerated

        accelerated = build_event_prestate_accelerated(
            windows,
            events,
            top_n=int(top_n),
            trade_lookback_ms=int(trade_lookback_ms),
            event_prestate_columns=columns,
            emitted_event_legs=legs,
            _column_hashes=_column_hashes,
            replay_options=replay_options, replay_plan=replay_plan, capture_post=_capture_post,
            defer_post=bool(windows.canonical_block is not None
                and windows.canonical_block.deferred_post_state and not explicit_post_capture),
        )
        if accelerated is not None:
            from snapshot.order_semantics import carry_order_semantics
            carry_order_semantics(events, accelerated)
            return accelerated

    if not is_sse and _replay_book is None and (replay_options.enabled or replay_plan is not None):
        from .szse_replay import SZSEReplayBook
        _replay_book = SZSEReplayBook(replay_plan, fix_a=replay_options.fix_a,
            fix_c=replay_options.fix_c, validate=False,
            cutoff_truncation=replay_options.cutoff_truncation is not None)

    if is_sse:
        from snapshot.sse_orderbook import SSEOrderBook

        book = SSEOrderBook()
    else:
        book = OrderBook(strict=False)
    if _replay_book is not None:
        if is_sse:
            raise ValueError('SZSE replay entry requires native SZSE events')
        book = _replay_book
    order_prices = pd.to_numeric(
        events.loc[events["etype"].astype(str).eq("order"), "price_tick"],
        errors="coerce",
    )
    fifo = _PriceTimeFifo(
        [int(value) for value in order_prices.dropna().tolist() if int(value) > 0]
    )
    depth_index = _DepthIndex(
        [int(value) for value in order_prices.dropna().tolist() if int(value) > 0]
    )
    submit_meta_by_order: dict[int, _SubmitMeta] = {}
    recent_trades: deque[_PriorTrade] = deque()
    recent_trade_count = 0
    recent_trade_qty = 0
    last_trade_side = ""
    last_trade_direction = 0
    last_trade_qty = 0
    rows: list[tuple[object, ...]] = []
    post_books = []
    lookback = pd.Timedelta(milliseconds=int(trade_lookback_ms))
    lookback_seconds = float(trade_lookback_ms) / 1000.0

    if is_sse:
        from snapshot.sse_orderbook import source_event_rows
        source_rows = source_event_rows(events)
    else:
        source_rows = events.itertuples(index=False)
    for event in source_rows:
        if _replay_book is not None:
            book.begin_event(event)
        event_ts = event.ts if is_sse else pd.Timestamp(event.ts)
        event_kind = str(event.etype)
        event_seq = int(event.seq)
        event_pos = int(event.event_pos)
        event_qty = int(event.qty)
        is_evidence = str(event.formal_view) == "evidence"
        lifecycle_submit_pre: dict[str, object] | None = None

        if is_evidence:
            cutoff = event_ts - lookback
            while recent_trades and recent_trades[0].ts < cutoff:
                expired = recent_trades.popleft()
                recent_trade_count -= 1
                recent_trade_qty -= expired.qty
            common = _book_prestate(
                book,
                top_n=int(top_n),
                buy=BUY,
                sell=SELL,
                depth_index=depth_index,
            )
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
                relative = _side_relative_prestate(
                    book,
                    action,
                    common,
                )
                rows.append(
                    (
                        day_text,
                        code,
                        channel_no,
                        event_seq,
                        event_ts,
                        event_pos,
                        event_kind,
                        action.leg,
                        action.order_id,
                        action.side,
                        action.ord_type,
                        action.price_tick,
                        event_qty,
                        common["best_bid_tick_pre"],
                        common["best_ask_tick_pre"],
                        common["best_bid_qty_pre"],
                        common["best_ask_qty_pre"],
                        common["bid_prices_topn_pre"],
                        common["bid_qty_topn_pre"],
                        common["ask_prices_topn_pre"],
                        common["ask_qty_topn_pre"],
                        common["bid_depth_topn_pre"],
                        common["ask_depth_topn_pre"],
                        common["bid_depth_total_pre"],
                        common["ask_depth_total_pre"],
                        common["spread_ticks_pre"],
                        relative["same_best_qty_pre"],
                        relative["opponent_best_qty_pre"],
                        relative["same_depth_topn_pre"],
                        relative["opponent_depth_topn_pre"],
                        common["book_imbalance_pre"],
                        common["microprice_tick_pre"],
                        relative["price_level_qty_pre"],
                        fifo.qty_ahead(action, common),
                        last_trade_side,
                        last_trade_direction,
                        last_trade_qty,
                        recent_trade_count,
                        recent_trade_qty,
                        recent_trade_qty / lookback_seconds,
                        common["pre_state_complete_pre"],
                        action.ref_complete,
                        eligibility[
                            "amount_reference_price_tick_pre"
                        ],
                        eligibility["amount_reference_reason_pre"],
                        eligibility["count_eligible_pre"],
                        eligibility["qty_eligible_pre"],
                        eligibility["amount_eligible_pre"],
                    )
                )
                if action.leg == "order":
                    lifecycle_submit_pre = {
                        "best_bid_tick_pre": common[
                            "best_bid_tick_pre"
                        ],
                        "best_ask_tick_pre": common[
                            "best_ask_tick_pre"
                        ],
                        "amount_reference_price_tick_pre": eligibility[
                            "amount_reference_price_tick_pre"
                        ],
                        "amount_reference_reason_pre": eligibility[
                            "amount_reference_reason_pre"
                        ],
                        "count_eligible_pre": eligibility[
                            "count_eligible_pre"
                        ],
                        "qty_eligible_pre": eligibility[
                            "qty_eligible_pre"
                        ],
                        "amount_eligible_pre": eligibility[
                            "amount_eligible_pre"
                        ],
                    }

        if lifecycle_replay is not None:
            lifecycle_replay.consume(
                event,
                submit_pre=lifecycle_submit_pre,
            )

        if event_kind == "order":
            order_id = int(event.order_id)
            before_depth = _resting_depth_state(book, order_id)
            submit_meta_by_order[order_id] = _SubmitMeta(
                seq=event_seq,
                event_pos=event_pos,
                last_related_event_pos=event_pos,
                side=normalize_side(event.side),
                ord_type=normalize_ord_type(event.ord_type),
                price_tick=int(event.price_tick),
                best_bid_tick_pre=depth_index.best(BUY)[0],
                best_ask_tick_pre=depth_index.best(SELL)[0],
            )
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_order(order_id, str(event.side), int(event.price_tick),
                                 event_qty, str(event.ord_type))
            _sync_depth_order(
                depth_index,
                before=before_depth,
                after=_resting_depth_state(book, order_id),
            )
            fifo.add_from_book(book, order_id)
        elif event_kind == "trade":
            bid_id = int(event.bid_id)
            ask_id = int(event.ask_id)
            before_depth = {
                order_id: _resting_depth_state(book, order_id)
                for order_id in {bid_id, ask_id}
            }
            if is_evidence:
                direction = _trade_direction(
                    bid_id,
                    ask_id,
                    trade_event_pos=event_pos,
                    submit_meta_by_order=submit_meta_by_order,
                )
                if is_sse:
                    direction = {"B": 1, "S": -1}.get(str(event.side), 0)
                last_trade_direction = direction
                last_trade_side = "B" if direction > 0 else "S" if direction < 0 else ""
                last_trade_qty = event_qty
                recent_trades.append(
                    _PriorTrade(
                        ts=event_ts,
                        qty=event_qty,
                        direction=direction,
                    )
                )
                recent_trade_count += 1
                recent_trade_qty += event_qty
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_trade(bid_id, ask_id, event_qty)
            for order_id, previous in before_depth.items():
                _sync_depth_order(
                    depth_index,
                    before=previous,
                    after=_resting_depth_state(book, order_id),
                )
            fifo.reduce(bid_id, event_qty)
            fifo.reduce(ask_id, event_qty)
            for order_id in (bid_id, ask_id):
                meta = submit_meta_by_order.get(order_id)
                if meta is not None:
                    meta.last_related_event_pos = event_pos
        elif event_kind == "cancel":
            order_id = int(event.order_id)
            before_depth = _resting_depth_state(book, order_id)
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_cancel(order_id, event_qty)
            _sync_depth_order(
                depth_index,
                before=before_depth,
                after=_resting_depth_state(book, order_id),
            )
            fifo.reduce(order_id, event_qty)
            meta = submit_meta_by_order.get(order_id)
            if meta is not None:
                meta.last_related_event_pos = event_pos
        else:
            raise ValueError(f"unknown event type: {event_kind!r}")

        if _replay_book is not None:
            for published_id in book.finish_event():
                _sync_depth_order(depth_index, before=None,
                    after=_resting_depth_state(book, published_id))
                fifo.add_from_book(book, published_id)
        if _capture_post and is_evidence:
            post_books.append((event_pos, _book_prestate(book, top_n=int(top_n),
                buy=BUY, sell=SELL, depth_index=depth_index)))

    if is_sse:
        book.assert_conservation()
    result = pd.DataFrame(rows, columns=EVENT_PRESTATE_COLUMNS)
    if result.empty:
        empty = _empty_event_prestate(
            top_n=top_n,
            trade_lookback_ms=trade_lookback_ms,
            window_spec=windows.window_spec,
        )
        if replay_options.execution_prices:
            for field in ('trade_price_tick', 'trade_direction'):
                empty[field] = pd.Series(dtype='int64')
        return attach_replay_metadata(_project_event_prestate(empty, columns=columns, legs=legs),
            replay_options, accelerated=False, plan=replay_plan)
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
    result.attrs["source_event_order_proven"] = True
    result.attrs["window"] = windows.window_spec.output_token
    result.attrs["factor_window_id"] = windows.window_spec.window_id
    result.attrs["factor_window_spec_hash"] = windows.window_spec.spec_hash
    result.attrs["top_n"] = int(top_n)
    result.attrs["trade_lookback_ms"] = int(trade_lookback_ms)
    result.attrs["fifo_queue_schema_version"] = "fifo_queue_v1"
    from snapshot.order_semantics import carry_order_semantics
    carry_order_semantics(events, result)
    if _replay_book is not None and (_replay_book.fix_a or _replay_book.fix_c):
        from .szse_replay import REPLAY_VERSION
        result.attrs['szse_replay_version'] = REPLAY_VERSION
        result.attrs['szse_replay_fix_a'] = bool(_replay_book.fix_a)
        result.attrs['szse_replay_fix_c'] = bool(_replay_book.fix_c)
    if _capture_post:
        post = result.copy()
        states = dict(post_books)
        for name in next(iter(states.values()), {}):
            if name in post:
                post[name] = [states[int(pos)][name] for pos in post.event_pos]
        post.attrs = result.attrs.copy()
        result.attrs['szse_post_state_frame'] = _PostStateFrame(post)
    if replay_options.enabled or replay_plan is not None or capture_post:
        result = attach_replay_metadata(result, replay_options, accelerated=False, plan=replay_plan)
    if replay_options.execution_prices:
        from .replay_options import execution_event_fields
        result['trade_price_tick'], result['trade_direction'] = execution_event_fields(events, result.event_pos)
    if is_sse:
        result.attrs["order_event_semantics"] = "native_resting_add"
        result.attrs["original_submissions_established"] = False
        result.attrs["legal_unrested_trade_legs"] = book.legal_unrested_trade_legs
    return _project_event_prestate(result, columns=columns, legs=legs)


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


def _validate_views(
    events: pd.DataFrame,
    day: pd.Timestamp,
    window_spec: FactorWindowSpec,
) -> None:
    start = day + _time_offset(window_spec.evidence_start)
    end = day + _time_offset(window_spec.evidence_end_exclusive)
    context = events["formal_view"].eq("context")
    evidence = events["formal_view"].eq("evidence")
    if not events.loc[context, "ts"].lt(start).all():
        raise ValueError(
            "context_events must be strictly before "
            f"{window_spec.evidence_start.isoformat()}"
        )
    evidence_ts = events.loc[evidence, "ts"]
    if not (evidence_ts.ge(start) & evidence_ts.lt(end)).all():
        raise ValueError(
            "evidence_events must be inside "
            f"[{window_spec.evidence_start.isoformat()},"
            f"{window_spec.evidence_end_exclusive.isoformat()})"
        )
    context_seq = events.loc[context, "seq"]
    evidence_seq = events.loc[evidence, "seq"]
    if len(context_seq) and len(evidence_seq) and int(context_seq.max()) >= int(evidence_seq.min()):
        raise ValueError("context seq must precede every evidence seq")


def _book_prestate(
    book: object,
    *,
    top_n: int,
    buy: str,
    sell: str,
    depth_index: _DepthIndex | None = None,
) -> dict[str, object]:
    if depth_index is None:
        bid_prices, bid_qty = book.depth(buy, top_n=top_n)
        ask_prices, ask_qty = book.depth(sell, top_n=top_n)
        all_bid_qty = int(sum(book.bid_book.values()))
        all_ask_qty = int(sum(book.ask_book.values()))
    else:
        bid_price_values, bid_qty_values = depth_index.top_n(buy, top_n)
        ask_price_values, ask_qty_values = depth_index.top_n(sell, top_n)
        bid_prices = bid_price_values.tolist()
        bid_qty = bid_qty_values.tolist()
        ask_prices = ask_price_values.tolist()
        ask_qty = ask_qty_values.tolist()
        all_bid_qty = depth_index.total(buy)
        all_ask_qty = depth_index.total(sell)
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
        from snapshot.sse_orderbook import SSEOrderBook
        is_sse = isinstance(book, SSEOrderBook)
        return (
            _Action(
                leg="trade_bid",
                order_id=bid_id,
                side="B",
                ord_type=str(bid.ord_type) if bid is not None else "",
                price_tick=int(bid.price_i) if bid is not None else 0,
                ref_complete=bid is not None if is_sse else refs_complete,
            ),
            _Action(
                leg="trade_ask",
                order_id=ask_id,
                side="S",
                ord_type=str(ask.ord_type) if ask is not None else "",
                price_tick=int(ask.price_i) if ask is not None else 0,
                ref_complete=ask is not None if is_sse else refs_complete,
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


def _empty_event_prestate(
    *,
    top_n: int,
    trade_lookback_ms: int,
    window_spec: FactorWindowSpec,
) -> pd.DataFrame:
    result = pd.DataFrame(columns=EVENT_PRESTATE_COLUMNS)
    result.attrs["event_prestate_schema_version"] = "event_prestate_v1"
    result.attrs["source_event_order_proven"] = True
    result.attrs["window"] = window_spec.output_token
    result.attrs["factor_window_id"] = window_spec.window_id
    result.attrs["factor_window_spec_hash"] = window_spec.spec_hash
    result.attrs["top_n"] = int(top_n)
    result.attrs["trade_lookback_ms"] = int(trade_lookback_ms)
    result.attrs["fifo_queue_schema_version"] = "fifo_queue_v1"
    return result


DEPTH_CHECKPOINT_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "seq",
    "ts",
    "event_pos",
    "best_bid_tick",
    "best_bid_qty",
    "second_bid_tick",
    "second_bid_qty",
    "best_ask_tick",
    "best_ask_qty",
    "second_ask_tick",
    "second_ask_qty",
)


def build_depth_checkpoints(
    windows: EventWindows,
    *,
    top_n: int = 2,
) -> pd.DataFrame:
    """Replay one stock-day and capture depth after every causal event."""

    if int(top_n) < 2:
        raise ValueError("depth checkpoints require top_n >= 2")
    if windows.canonical_block is not None:
        events = windows.canonical_block.frame
    else:
        replay_input = pd.concat(
            [
                windows.context_events,
                windows.evidence_events,
                windows.future_forbidden,
            ],
            ignore_index=True,
        )
        if replay_input.empty:
            return _empty_depth_checkpoints(top_n=top_n)
        ensure_reuse_paths()
        from lowlat.events import standardize_events

        events = standardize_events(replay_input)
    if events.empty:
        return _empty_depth_checkpoints(top_n=top_n)
    ensure_reuse_paths()
    from snapshot.orderbook import BUY, SELL, OrderBook

    day, code, channel_no = _validate_stock_day(events)
    if events.duplicated(["channel_no", "seq"]).any():
        raise ValueError("depth checkpoints require unique seq within channel")
    from .sse_reconstruction import is_sse_frame
    is_sse = is_sse_frame(events)
    if is_sse and not events["ts"].is_monotonic_increasing:
        raise ValueError("SSE event time reverses channel sequence")
    order_prices = pd.to_numeric(
        events.loc[events["etype"].astype(str).eq("order"), "price_tick"],
        errors="coerce",
    )
    depth = _DepthIndex(
        [int(value) for value in order_prices.dropna().tolist() if int(value) > 0]
    )
    if is_sse:
        from snapshot.sse_orderbook import SSEOrderBook

        book = SSEOrderBook()
    else:
        book = OrderBook(strict=False)
    rows: list[tuple[object, ...]] = []
    if is_sse:
        from snapshot.sse_orderbook import source_event_rows
        source_rows = source_event_rows(events)
    else:
        source_rows = events.itertuples(index=False)
    for event in source_rows:
        kind = str(event.etype)
        if kind == "order":
            order_id = int(event.order_id)
            before = _resting_depth_state(book, order_id)
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_order(order_id, str(event.side), int(event.price_tick),
                                 int(event.qty), str(event.ord_type))
            _sync_depth_order(
                depth,
                before=before,
                after=_resting_depth_state(book, order_id),
            )
        elif kind == "trade":
            ids = {int(event.bid_id), int(event.ask_id)}
            before = {
                order_id: _resting_depth_state(book, order_id)
                for order_id in ids
            }
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_trade(int(event.bid_id), int(event.ask_id), int(event.qty))
            for order_id, previous in before.items():
                _sync_depth_order(
                    depth,
                    before=previous,
                    after=_resting_depth_state(book, order_id),
                )
        elif kind == "cancel":
            order_id = int(event.order_id)
            before = _resting_depth_state(book, order_id)
            if is_sse:
                book.apply_source_event(event)
            else:
                book.apply_cancel(order_id, int(event.qty))
            _sync_depth_order(
                depth,
                before=before,
                after=_resting_depth_state(book, order_id),
            )
        else:
            raise ValueError(f"unknown event type: {kind!r}")
        bid_prices, bid_qty = depth.top_n(BUY, int(top_n))
        ask_prices, ask_qty = depth.top_n(SELL, int(top_n))
        rows.append(
            (
                day.date().isoformat(),
                code,
                channel_no,
                int(event.seq),
                pd.Timestamp(event.ts),
                int(event.event_pos),
                _array_value(bid_prices, 0),
                _array_value(bid_qty, 0),
                _array_value(bid_prices, 1),
                _array_value(bid_qty, 1),
                _array_value(ask_prices, 0),
                _array_value(ask_qty, 0),
                _array_value(ask_prices, 1),
                _array_value(ask_qty, 1),
            )
        )
    if is_sse:
        book.assert_conservation()
    result = pd.DataFrame(rows, columns=DEPTH_CHECKPOINT_COLUMNS)
    for column in DEPTH_CHECKPOINT_COLUMNS:
        if column.endswith("_tick") or column.endswith("_qty"):
            result[column] = pd.array(result[column], dtype="Int64")
    result.attrs["depth_checkpoint_schema_version"] = "depth_checkpoint_v1"
    result.attrs["top_n"] = int(top_n)
    result.attrs["state_timing"] = "post_event"
    return result


def attach_lagged_opponent_depth(
    orders: pd.DataFrame,
    checkpoints: pd.DataFrame,
    *,
    offsets_ms: Sequence[int],
) -> pd.DataFrame:
    """Attach causal opponent depth at fixed lags around each submit event."""

    _required = ("date", "code", "channel_no", "side", "submit_ts")
    missing = sorted(set(_required).difference(orders.columns))
    if missing:
        raise ValueError(f"orders are missing required columns: {missing}")
    seq_column = "submit_seq" if "submit_seq" in orders else "seq"
    if seq_column not in orders:
        raise ValueError("orders require submit_seq or seq")
    missing = sorted(set(DEPTH_CHECKPOINT_COLUMNS).difference(checkpoints.columns))
    if missing:
        raise ValueError(f"checkpoints are missing required columns: {missing}")
    offsets = tuple(dict.fromkeys(int(value) for value in offsets_ms))
    if not offsets:
        raise ValueError("offsets_ms cannot be empty")
    result = orders.copy()
    row_count = len(result)
    checkpoint_groups = {
        (str(key[0]), str(key[1]), int(key[2])): group.sort_values(
            ["seq", "event_pos"], kind="mergesort"
        ).reset_index(drop=True)
        for key, group in checkpoints.groupby(
            ["date", "code", "channel_no"], sort=False, dropna=False
        )
    }
    attached = {
        offset: {
            "depth": np.full(row_count, np.nan),
            "price": np.full(row_count, np.nan),
            "second": np.full(row_count, np.nan),
            "observable": np.zeros(row_count, dtype=bool),
        }
        for offset in offsets
    }
    order_groups = result.groupby(
        ["date", "code", "channel_no"], sort=False, dropna=False
    ).indices
    for raw_key, row_positions in order_groups.items():
        key = (str(raw_key[0]), str(raw_key[1]), int(raw_key[2]))
        group = checkpoint_groups.get(key)
        if group is None or group.empty:
            continue
        positions = np.asarray(row_positions, dtype=np.intp)
        selected_orders = result.iloc[positions]
        checkpoint_ts = (
            pd.to_datetime(group["ts"])
            .to_numpy(dtype="datetime64[ns]")
            .astype("int64")
        )
        checkpoint_seq = pd.to_numeric(group["seq"]).to_numpy(dtype=np.int64)
        order_ts = (
            pd.to_datetime(selected_orders["submit_ts"])
            .to_numpy(dtype="datetime64[ns]")
            .astype("int64")
        )
        order_seq = pd.to_numeric(selected_orders[seq_column]).to_numpy(
            dtype=np.int64
        )
        sides = selected_orders["side"].astype(str).str.upper().to_numpy()
        checkpoint_values = {
            column: pd.to_numeric(group[column], errors="coerce").to_numpy(
                dtype=float, na_value=np.nan
            )
            for column in (
                "best_bid_tick",
                "best_bid_qty",
                "second_bid_tick",
                "best_ask_tick",
                "best_ask_qty",
                "second_ask_tick",
            )
        }
        for offset in offsets:
            if offset == 0:
                starts = np.searchsorted(checkpoint_ts, order_ts, side="left")
                ends = np.searchsorted(checkpoint_ts, order_ts, side="right")
                checkpoint_positions = starts - 1
                for order_position in np.flatnonzero(ends > starts):
                    start = int(starts[order_position])
                    end = int(ends[order_position])
                    within = np.searchsorted(
                        checkpoint_seq[start:end],
                        order_seq[order_position],
                        side="left",
                    )
                    checkpoint_positions[order_position] = start + within - 1
            else:
                target_ts = order_ts + int(offset) * 1_000_000
                checkpoint_positions = np.searchsorted(
                    checkpoint_ts, target_ts, side="right"
                ) - 1
            valid = checkpoint_positions >= 0
            if not valid.any():
                continue
            local = np.flatnonzero(valid)
            destination = positions[local]
            source = checkpoint_positions[local]
            local_sides = sides[local]
            buy = local_sides == "B"
            sell = local_sides == "S"
            valid_side = buy | sell
            if not valid_side.any():
                continue
            destination = destination[valid_side]
            source = source[valid_side]
            buy = buy[valid_side]
            depth = np.where(
                buy,
                checkpoint_values["best_ask_qty"][source],
                checkpoint_values["best_bid_qty"][source],
            )
            price = np.where(
                buy,
                checkpoint_values["best_ask_tick"][source],
                checkpoint_values["best_bid_tick"][source],
            )
            second = np.where(
                buy,
                checkpoint_values["second_ask_tick"][source],
                checkpoint_values["second_bid_tick"][source],
            )
            attached[offset]["depth"][destination] = depth
            attached[offset]["price"][destination] = price
            attached[offset]["second"][destination] = second
            attached[offset]["observable"][destination] = np.isfinite(depth) & (
                depth > 0
            )
    for offset in offsets:
        token = _lag_token(offset)
        result[f"opponent_best_qty_{token}"] = pd.array(
            attached[offset]["depth"], dtype="Int64"
        )
        result[f"opponent_best_price_tick_{token}"] = pd.array(
            attached[offset]["price"], dtype="Int64"
        )
        result[f"opponent_second_price_tick_{token}"] = pd.array(
            attached[offset]["second"], dtype="Int64"
        )
        result[f"lag_observable_{token}"] = attached[offset]["observable"]
        result[f"lag_descriptive_only_{token}"] = offset > 0
    result.attrs["lagged_depth_schema_version"] = "lagged_opponent_depth_v1"
    result.attrs["positive_offsets_descriptive_only"] = True
    result.attrs["offsets_ms"] = offsets
    return result


def _empty_depth_checkpoints(*, top_n: int) -> pd.DataFrame:
    result = pd.DataFrame(columns=DEPTH_CHECKPOINT_COLUMNS)
    result.attrs["depth_checkpoint_schema_version"] = "depth_checkpoint_v1"
    result.attrs["top_n"] = int(top_n)
    result.attrs["state_timing"] = "post_event"
    return result


def _array_value(values: np.ndarray, position: int) -> int | None:
    return int(values[position]) if position < len(values) else None


def _lag_token(offset_ms: int) -> str:
    value = int(offset_ms)
    return f"lag_{'m' if value < 0 else 'p' if value > 0 else 'z'}{abs(value)}ms"


def _project_event_prestate(
    frame: pd.DataFrame,
    *,
    columns: Sequence[str],
    legs: Sequence[str],
) -> pd.DataFrame:
    if (
        tuple(columns) == EVENT_PRESTATE_COLUMNS
        and tuple(legs) == ("order", "trade_bid", "trade_ask", "cancel")
    ):
        return frame
    selected = frame.loc[frame["event_leg"].isin(legs)]
    boundary_columns = set(columns).intersection(TOPN_BOUNDARY_COLUMNS)
    if boundary_columns:
        selected = selected.copy()
        for side, reduce in (("bid", np.min), ("ask", np.max)):
            books = selected[f"{side}_prices_topn_pre"]
            count, boundary = f"{side}_topn_count_pre", f"{side}_topn_boundary_pre"
            if count in boundary_columns:
                selected[count] = np.fromiter((len(book) for book in books), dtype=np.int64, count=len(books))
            if boundary in boundary_columns:
                selected[boundary] = [float(reduce(book)) if len(book) else np.nan for book in books]
    result = selected.loc[:, list(columns)].reset_index(drop=True).copy()
    result.attrs.update(frame.attrs)
    return result


def _time_offset(value) -> pd.Timedelta:
    return pd.Timedelta(
        hours=value.hour,
        minutes=value.minute,
        seconds=value.second,
        microseconds=value.microsecond,
    )
