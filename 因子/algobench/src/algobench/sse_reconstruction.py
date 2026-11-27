"""Causal SSE logical orders built alongside the native resting book.

Source message positions, logical births and available submission evidence
remain separate. No inferred birth is applied as a resting-book addition.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping

import numpy as np
import pandas as pd

from .formal_evaluation_specs import FactorWindowSpec
from .paths import ensure_reuse_paths


@dataclass(frozen=True)
class SubmissionEvidence:
    """Original attributes from an identified source, available before cutoff.

    An absent field is unknown. A resting A at an executed level, or an
    execution extreme, is not sufficient evidence for an original type or
    limit price.
    """

    evidence_id: str
    known_at: pd.Timestamp
    submit_ts: pd.Timestamp | None = None
    qty: int | None = None
    price_tick: int | None = None
    ord_type: str | None = None


class SSEInputUnavailable(ValueError):
    """A concrete factor contract could not be established for these orders."""

    def __init__(self, consumer: str, missing: Mapping[str, list[int]]):
        self.consumer = consumer
        self.missing = {name: list(ids) for name, ids in missing.items() if ids}
        detail = "; ".join(f"{name}: {len(ids)} orders {ids[:5]}"
                           for name, ids in self.missing.items())
        super().__init__(f"SSE {consumer} input evidence unavailable: {detail}")


@dataclass
class LogicalOrder:
    order_id: int
    side: str
    first_seq: int
    first_ts: pd.Timestamp
    first_pos: int
    pre_bid: tuple[tuple[int, ...], tuple[int, ...]]
    pre_ask: tuple[tuple[int, ...], tuple[int, ...]]
    initial_trades: list[tuple[int, pd.Timestamp, int, int]] = field(default_factory=list)
    passive_trades: list[tuple[int, pd.Timestamp, int, int]] = field(default_factory=list)
    cancels: list[tuple[int, pd.Timestamp, int]] = field(default_factory=list)
    native_add_seq: int | None = None
    native_add_ts: pd.Timestamp | None = None
    native_add_qty: int = 0
    resting_price: int | None = None
    observed_qty: int = 0
    live_qty: int = 0
    episode_closed_seq: int | None = None
    execution_exhausted_level: bool | None = None
    evidence: SubmissionEvidence | None = None

    @property
    def original_qty(self) -> int | None:
        if self.evidence is not None and self.evidence.qty is not None:
            return int(self.evidence.qty)
        # A residual accounts for the surviving initial quantity.
        if self.native_add_seq is not None:
            return int(self.native_add_qty + sum(t[2] for t in self.initial_trades))
        # An execution that leaves depth at its level completed the order under
        # price-time priority. An execution that empties the level may have been
        # followed by an unpublished IOC remainder cancellation.
        if self.initial_trades and self.execution_exhausted_level is False:
            return int(sum(t[2] for t in self.initial_trades))
        return None

    @property
    def submit_ts(self) -> pd.Timestamp | None:
        if self.evidence is not None and self.evidence.submit_ts is not None:
            return pd.Timestamp(self.evidence.submit_ts)
        if not self.initial_trades:
            return self.native_add_ts
        # The exchange stamps an incoming order and its immediate executions in
        # one matching event: a published residual order time equals its first
        # execution time at source precision. A later residual timestamp cannot
        # be the origin of an earlier trade.
        if self.native_add_seq is None or self.native_add_ts == self.first_ts:
            return self.first_ts
        return None

    @property
    def rests_beyond_executions(self) -> bool:
        if self.native_add_seq is None or not self.initial_trades or self.resting_price is None:
            return False
        sign = 1 if self.side == "B" else -1
        return all(sign*(self.resting_price-t[3]) > 0 for t in self.initial_trades)

    @property
    def original_type(self) -> str | None:
        if self.evidence is not None and self.evidence.ord_type is not None:
            return self.evidence.ord_type
        # Market-to-limit conversions rest at the last execution price or the
        # own best price; only a limit order rests beyond every executed level.
        return "L" if self.rests_beyond_executions else None

    @property
    def original_price(self) -> int | None:
        if self.evidence is not None and self.evidence.price_tick is not None:
            return int(self.evidence.price_tick)
        if self.original_type == "L":
            return self.resting_price
        return None


@dataclass
class SSEReconstruction:
    events: pd.DataFrame
    orders: dict[int, LogicalOrder] | None
    checkpoints: np.ndarray
    window_spec: FactorWindowSpec
    day: pd.Timestamp
    code: str
    channel_no: int
    cutoff: pd.Timestamp
    replay_version: str = "sse-native-resting-v2"
    cutoff_truncation_diagnostics: dict = field(default_factory=dict)
    book_state_captured: bool = True
    _numeric_order_projection: tuple | None = field(default=None,repr=False)
    _legal_unrested_trade_legs: int | None = field(default=None,repr=False)
    public_excess_cancel: pd.Series | None = field(default=None, repr=False)
    _prestate_order_slots: tuple[np.ndarray, ...] | None = field(default=None, repr=False)
    _public_aggressiveness: tuple[np.ndarray, ...] | None = field(default=None, repr=False)

    def evidence_orders(self) -> list[LogicalOrder]:
        if self.orders is None:
            raise ValueError('native logical order objects were not materialized')
        start = self.day + pd.Timedelta(hours=self.window_spec.evidence_start.hour,
                                       minutes=self.window_spec.evidence_start.minute,
                                       seconds=self.window_spec.evidence_start.second)
        return [order for order in self.orders.values()
                if start <= (order.submit_ts if order.submit_ts is not None else order.first_ts) < self.cutoff]

    def missing(self, *, time=False, qty=False, price=False, order_type=False) -> dict[str, list[int]]:
        result = {}
        # A first effect before the window proves an earlier origin. An unknown
        # origin with a within-window first effect can still change membership.
        candidates = self.evidence_orders()
        requirements = [("submit_ts", time, lambda o: o.submit_ts),
                        ("submit_qty", qty, lambda o: o.original_qty),
                        ("submit_price_tick", price, lambda o: o.original_price),
                        ("ord_type", order_type, lambda o: o.original_type)]
        candidates = list(candidates)
        for name, required, getter in requirements:
            if required:
                ids = [o.order_id for o in candidates if getter(o) is None]
                if ids:
                    result[name] = ids
        return result

    def diagnostics(self) -> dict:
        if self.orders is None:
            return _numeric_reconstruction_diagnostics(self)
        orders = self.evidence_orders()
        execution_only = [o for o in orders if o.native_add_seq is None]
        return dict(replay_contract=self.replay_version,
                    cutoff_truncation_diagnostics=dict(self.cutoff_truncation_diagnostics),
                    source_rows=len(self.events), logical_orders=len(self.orders),
                    observed_window_orders=len(orders),
                    execution_born_orders=sum(bool(o.initial_trades) for o in orders),
                    execution_only_orders=len(execution_only),
                    execution_only_quantity_identified=sum(o.original_qty is not None for o in execution_only),
                    execution_only_level_exhausted=sum(o.execution_exhausted_level is True for o in execution_only),
                    residual_limit_identified=sum(o.rests_beyond_executions for o in orders),
                    incomplete_episodes=sum(o.episode_closed_seq is None for o in orders),
                    submission_time_unknown=sum(o.submit_ts is None for o in orders),
                    submission_qty_unknown=sum(o.original_qty is None for o in orders),
                    submission_price_unknown=sum(o.original_price is None for o in orders),
                    source_received_time_present="received_ts" in self.events,
                    native_conservation=True)


def is_sse_frame(events: pd.DataFrame) -> bool:
    ensure_reuse_paths()
    from snapshot.order_semantics import is_native_sse_frame
    return is_native_sse_frame(events)


def reconstruct_sse_orders(events: pd.DataFrame, *, window_spec: FactorWindowSpec,
                           submissions: Mapping[int, SubmissionEvidence] | None = None,
                           source_checkpoint: Callable | None = None,
                           replay_options=None, capture_book_state=True,accelerated=True,
                           materialize_orders=True, compact_public_depth=False,
                           capture_prestate_order_slots=False,
                           capture_public_aggressiveness=False) -> SSEReconstruction:
    """Reconstruct one source channel; never inspect post-cutoff event payloads."""
    ensure_reuse_paths()
    from lowlat.events import _normalize_string_dictionary
    from snapshot.sse_orderbook import SSEOrderBook, source_event_rows
    from snapshot.replay.options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
    replay_options = DEFAULT_REPLAY_OPTIONS if replay_options is None else replay_options
    if not isinstance(replay_options, ReplayOptions):
        raise TypeError('replay_options must be ReplayOptions')
    replay_options = replay_options.resolve(is_sse=True)

    frame = events.rename(columns={"evtype": "etype", "price_i": "price_tick"},copy=False).copy()
    if frame.empty:
        raise ValueError("SSE reconstruction requires source context")
    timestamps = pd.to_datetime(frame.ts, errors="raise")
    if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
        timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if timestamps.isna().any() or timestamps.dt.normalize().nunique() != 1:
        raise ValueError("SSE input requires one valid exchange date")
    day = timestamps.iloc[0].normalize()
    end = window_spec.evidence_end_exclusive
    cutoff = day + pd.Timedelta(hours=end.hour, minutes=end.minute, seconds=end.second)
    frame["ts"] = timestamps
    frame = frame.loc[timestamps.lt(cutoff)].copy()
    if frame.empty:
        raise ValueError("SSE reconstruction has no pre-cutoff context")
    for name in ("seq", "channel_no", "order_id", "bid_id", "ask_id", "qty", "price_tick"):
        if frame[name].dtype==np.dtype('int64'):
            continue
        numeric = pd.to_numeric(frame[name], errors="raise")
        if numeric.isna().any() or not (numeric == numeric.astype("int64")).all():
            raise ValueError(f"invalid SSE integer {name}")
        frame[name] = numeric.astype("int64")
    frame['code']=_normalize_string_dictionary(frame.code,lambda values:values.astype(str).str.split('.').str[0])
    if frame.code.nunique() != 1 or not frame.code.iloc[0].startswith('6') or frame.channel_no.nunique() != 1:
        raise ValueError("SSE reconstruction requires one stock and channel")
    if "received_ts" in frame:
        frame["received_ts"] = pd.to_datetime(frame.received_ts, errors="raise")
        # Repeated receipt of the same native message is not a source conflict.
    source_columns = [c for c in frame if c not in ("event_pos", "formal_view", "phase", "received_ts")]
    unique=frame.seq.is_unique
    if unique:
        if not frame.seq.is_monotonic_increasing:
            frame=frame.sort_values('seq',kind='stable',ignore_index=True)
        elif not frame.index.equals(pd.RangeIndex(len(frame))):
            frame=frame.reset_index(drop=True)
    else:
        if 'received_ts' in frame:
            frame=frame.sort_values('received_ts',kind='stable')
        frame=frame.drop_duplicates(source_columns).sort_values('seq',kind='stable',ignore_index=True)
    if (not unique and frame.seq.duplicated().any()) or (frame.seq <= 0).any():
        raise ValueError("SSE source sequence conflict")
    if not frame.ts.is_monotonic_increasing:
        raise ValueError("SSE event time reverses channel sequence")
    for col in ("side", "ord_type"):
        frame[col]=_normalize_string_dictionary(frame[col],lambda values:values.fillna('').astype(str).str.upper())

    if type(capture_book_state) is not bool:
        raise TypeError('capture_book_state must be a boolean')
    if type(materialize_orders) is not bool:
        raise TypeError('materialize_orders must be a boolean')
    if accelerated and source_checkpoint is None and not submissions:
        projected=_numeric_reconstruction(frame,window_spec,day,cutoff,replay_options,
            materialize_orders=materialize_orders or capture_book_state,capture_book_state=capture_book_state,
            compact_public_depth=compact_public_depth, capture_prestate_order_slots=capture_prestate_order_slots,
            capture_public_aggressiveness=capture_public_aggressiveness)
        if projected is not None:
            return projected
    if capture_public_aggressiveness:
        raise ValueError('public aggressiveness requires a certified native replay')
    book = SSEOrderBook()
    orders: dict[int, LogicalOrder] = {}
    checkpoints = np.zeros((len(frame) if capture_book_state else 0, 8), dtype=np.int64)

    def quote(side):
        prices, quantities = book.depth(side, 2)
        return tuple(prices), tuple(quantities)

    before_bid, before_ask = (quote("B"), quote("S")) if capture_book_state else (((), ()), ((), ()))
    source_rows = frame.itertuples(index=False) if source_checkpoint is not None else source_event_rows(frame)
    for pos, row in enumerate(source_rows):
        if capture_book_state and source_checkpoint is not None:
            before_bid, before_ask = quote("B"), quote("S")
        event_ts = row.ts
        # New logical identities can only come from A or an unrested active T.
        birth_id = int(row.order_id) if row.etype == "order" else (
            int(row.bid_id if row.side == "B" else row.ask_id)
            if row.etype == "trade" and row.side in ("B", "S") else None)
        is_birth = birth_id is not None and birth_id not in book.observed_orders
        book.apply_source_event(row)
        if is_birth:
            observed = book.observed_orders[birth_id]
            orders[birth_id] = LogicalOrder(birth_id, observed.side, int(row.seq), event_ts,
                                            pos, before_bid, before_ask)
        if row.etype == "order":
            order = orders[int(row.order_id)]
            order.native_add_seq, order.native_add_ts = int(row.seq), event_ts
            order.native_add_qty, order.resting_price = int(row.qty), int(row.price_tick)
        elif row.etype == "trade":
            active = birth_id if birth_id is not None and book.pending_aggressor == birth_id else None
            for oid in (int(row.bid_id), int(row.ask_id)):
                target = orders[oid].initial_trades if oid == active else orders[oid].passive_trades
                target.append((int(row.seq), event_ts, int(row.qty), int(row.price_tick)))
        elif row.etype == "cancel":
            orders[int(row.order_id)].cancels.append((int(row.seq), event_ts, int(row.qty)))
        if capture_book_state:
            before_bid, before_ask = quote("B"), quote("S")
            for offset, (prices, quantities) in ((0, before_bid), (4, before_ask)):
                for level in range(min(2, len(prices))):
                    checkpoints[pos, offset+2*level:offset+2*level+2] = prices[level], quantities[level]
        if source_checkpoint is not None:
            source_checkpoint(row, book)
    cutoff_proofs = book.finalize_source_stream(last_seq=int(frame.seq.iloc[-1]),
        contract=replay_options.sse_cutoff_closure)
    book.assert_conservation()
    for oid, order in orders.items():
        observed = book.observed_orders[oid]
        order.observed_qty = observed.observed_qty
        state = book.orders.get(oid)
        order.live_qty = 0 if state is None else state.remaining
        order.episode_closed_seq = observed.initial_episode_end_seq
        order.execution_exhausted_level = observed.last_execution_exhausted_level
    for oid, evidence in (submissions or {}).items():
        if not isinstance(evidence, SubmissionEvidence):
            raise ValueError("submission evidence requires an identified source")
        known_at = pd.Timestamp(evidence.known_at)
        if pd.isna(known_at):
            raise ValueError("submission evidence requires a known availability time")
        if known_at >= cutoff:
            continue
        if not evidence.evidence_id.strip():
            raise ValueError("submission evidence requires an identified source")
        if int(oid) not in orders:
            raise ValueError("submission evidence references an unobserved order")
        order = orders[int(oid)]
        if evidence.submit_ts is not None:
            origin = pd.Timestamp(evidence.submit_ts)
            if pd.isna(origin) or origin.normalize() != day or origin > order.first_ts:
                raise ValueError("submission origin conflicts with source events")
            if order.submit_ts is not None and origin != order.submit_ts:
                raise ValueError("submission origin conflicts with published order time")
            if pd.Timestamp(evidence.known_at) < origin:
                raise ValueError("submission evidence precedes submission")
        if evidence.qty is not None and (int(evidence.qty) != evidence.qty or evidence.qty < order.observed_qty):
            raise ValueError("submission quantity conflicts with observed conservation")
        if evidence.qty is not None and order.original_qty is not None and evidence.qty != order.original_qty:
            raise ValueError("submission quantity conflicts with the observed initial episode")
        if evidence.ord_type is not None and evidence.ord_type not in ("L", "M", "U"):
            raise ValueError("unmapped original order type")
        if evidence.ord_type not in (None, "L") and order.rests_beyond_executions:
            raise ValueError("original type conflicts with residual beyond executions")
        if evidence.price_tick is not None:
            if int(evidence.price_tick) != evidence.price_tick or evidence.price_tick <= 0:
                raise ValueError("invalid original order price")
            if evidence.ord_type == "L":
                if order.resting_price is not None and order.resting_price != evidence.price_tick:
                    raise ValueError("original limit conflicts with residual price")
                sign = 1 if order.side == "B" else -1
                if any(sign*(evidence.price_tick-t[3]) < 0 for t in order.initial_trades):
                    raise ValueError("original limit conflicts with executions")
        elif evidence.ord_type == "L" and order.resting_price is not None:
            sign = 1 if order.side == "B" else -1
            if any(sign*(order.resting_price-t[3]) < 0 for t in order.initial_trades):
                raise ValueError("original limit conflicts with executions")
        order.evidence = evidence
    return SSEReconstruction(frame, orders, checkpoints, window_spec, day,
                             str(frame.code.iloc[0]), int(frame.channel_no.iloc[0]), cutoff,
                             replay_options.version,
                             dict(contract=replay_options.sse_cutoff_closure, blocks=len(cutoff_proofs),
                                  observed_quantity=sum(sum(t[2] for t in orders[oid].initial_trades)
                                                        for oid in cutoff_proofs)),
                             book_state_captured=capture_book_state)


def _numeric_reconstruction(frame,window_spec,day,cutoff,replay_options,*,materialize_orders,capture_book_state,
                            compact_public_depth,capture_prestate_order_slots,capture_public_aggressiveness):
    from .event_prestate_accel import scan_sse_order_ledger
    from snapshot.replay.options import SSE_CUTOFF_CLOSURE_CONTRACT
    if replay_options.sse_cutoff_closure not in (None,SSE_CUTOFF_CLOSURE_CONTRACT):
        return None
    projection=scan_sse_order_ledger(frame,window_start=day+pd.Timedelta(hours=9,minutes=30),
        close_initial=replay_options.sse_cutoff_closure is not None,capture_book_state=capture_book_state,
        capture_prestate_order_slots=capture_prestate_order_slots,
        capture_public_aggressiveness=capture_public_aggressiveness)
    if projection is None:
        return None
    ids,sides,data,initial_legs,proof,checkpoints,excess_cancel,prestate_slots=projection[:8]
    compact = compact_public_depth and capture_book_state and excess_cancel is not None
    orders = (_materialize_numeric_orders(frame,ids,sides,data,initial_legs,checkpoints)
              if materialize_orders and not compact else None)
    for values in (ids,sides,data):
        values.setflags(write=False)
    aggressiveness = None
    if capture_public_aggressiveness:
        atoms = projection[8]
        positions = data[:, 0].copy()
        atoms.setflags(write=False)
        positions.setflags(write=False)
        aggressiveness = (ids, sides, positions, atoms)
    return SSEReconstruction(frame,orders,checkpoints if capture_book_state else np.zeros((0,8),dtype=np.int64),window_spec,day,
        str(frame.code.iloc[0]),int(frame.channel_no.iloc[0]),cutoff,replay_options.version,
        dict(contract=replay_options.sse_cutoff_closure,blocks=int(proof is not None),
            observed_quantity=int(data[ids==proof,6][0]) if proof is not None else 0),
        book_state_captured=capture_book_state,
        _numeric_order_projection=(ids,sides,data) if compact or not capture_book_state else None,
        _prestate_order_slots=prestate_slots,
        _legal_unrested_trade_legs=int(np.count_nonzero(initial_legs)),
        public_excess_cancel=None if excess_cancel is None else pd.Series(excess_cancel,index=ids),
        _public_aggressiveness=aggressiveness)


def _materialize_numeric_orders(frame,ids,sides,data,initial_legs,checkpoints):
    timestamps=frame.ts.tolist()
    sequence,quantities,prices=frame.seq.tolist(),frame.qty.tolist(),frame.price_tick.tolist()
    orders={}
    for oid,sign,row in zip(ids.tolist(),sides.tolist(),data.tolist()):
        first,add=row[:2]
        quotes = (((), ()), ((), ()))
        if checkpoints is not None and first:
            before = checkpoints[first - 1].tolist()
            books = []
            for offset in (0, 4):
                level_prices = before[offset:offset + 4:2]
                level_sizes = before[offset + 1:offset + 4:2]
                count = sum(price > 0 for price in level_prices)
                books.append((tuple(level_prices[:count]), tuple(level_sizes[:count])))
            quotes = books
        order=LogicalOrder(oid,'B' if sign==1 else 'S',sequence[first],timestamps[first],first,
            *quotes,observed_qty=row[2],live_qty=row[3],
            episode_closed_seq=None if row[4]<0 else row[4],
            execution_exhausted_level=None if row[5]<0 else bool(row[5]))
        if add>=0:
            order.native_add_seq,order.native_add_ts=sequence[add],timestamps[add]
            order.native_add_qty,order.resting_price=quantities[add],prices[add]
        orders[oid]=order
    kind=frame.etype.to_numpy()
    bids,asks,owners=frame.bid_id.tolist(),frame.ask_id.tolist(),frame.order_id.tolist()
    for pos in np.flatnonzero(kind=='trade'):
        record=(sequence[pos],timestamps[pos],quantities[pos],prices[pos])
        (orders[bids[pos]].initial_trades if initial_legs[pos]==1 else orders[bids[pos]].passive_trades).append(record)
        (orders[asks[pos]].initial_trades if initial_legs[pos]==-1 else orders[asks[pos]].passive_trades).append(record)
    for pos in np.flatnonzero(kind=='cancel'):
        orders[owners[pos]].cancels.append((sequence[pos],timestamps[pos],quantities[pos]))
    return orders


def _numeric_reconstruction_diagnostics(replay):
    _,sides,data=replay._numeric_order_projection
    first,add=data[:,0],data[:,1]
    times=replay.events.ts.to_numpy('datetime64[ns]')
    start=replay.window_spec.evidence_start
    begin=replay.day+pd.Timedelta(hours=start.hour,minutes=start.minute,seconds=start.second)
    observed=(times[first]>=begin.to_datetime64())&(times[first]<replay.cutoff.to_datetime64())
    has_add=add>=0;initial=data[:,6]>0;pure=~has_add
    price=replay.events.price_tick.to_numpy(np.int64)[np.maximum(add,0)]
    beyond=has_add & initial & np.where(sides==1,price>data[:,8],price<data[:,8])
    def count(values):return int(np.count_nonzero(observed & values))
    return dict(replay_contract=replay.replay_version,
        cutoff_truncation_diagnostics=dict(replay.cutoff_truncation_diagnostics),
        source_rows=len(replay.events),logical_orders=len(data),observed_window_orders=int(observed.sum()),
        execution_born_orders=count(initial),execution_only_orders=count(pure),
        execution_only_quantity_identified=count(pure & (data[:,5]==0)),
        execution_only_level_exhausted=count(pure & (data[:,5]==1)),
        residual_limit_identified=count(beyond),incomplete_episodes=count(data[:,4]<0),
        submission_time_unknown=count(initial & has_add & (times[np.maximum(add,0)]!=times[first])),
        submission_qty_unknown=count(pure & (data[:,5]!=0)),submission_price_unknown=count(~beyond),
        source_received_time_present='received_ts' in replay.events,native_conservation=True)


def phase_lifecycle(replay: SSEReconstruction, *, require_identified=True) -> pd.DataFrame:
    """Project the narrow phase contract without requiring prices or types."""
    missing = replay.missing(time=True)
    if missing and require_identified:
        raise SSEInputUnavailable("cancel-phase", missing)
    columns = ["channel_no", "order_id", "submit_ts", "side", "count_eligible_pre",
               "conservation_ok", "ref_complete", "anomaly_reasons", "observable_for_lifecycle"]
    rows = [(replay.channel_no, o.order_id, o.submit_ts if o.submit_ts is not None else o.first_ts,
             o.side, True, True, True, [], True)
            for o in replay.evidence_orders()]
    result = pd.DataFrame(rows, columns=columns)
    result.attrs["sse_reconstruction"] = replay.diagnostics()
    result.attrs["sse_unidentified_origins"] = [o.order_id for o in replay.evidence_orders() if o.submit_ts is None]
    result.attrs["sse_unidentified_cancel_origins"] = [o.order_id for o in replay.evidence_orders()
                                                       if o.submit_ts is None and o.cancels]
    result.attrs["sse_order_sides"] = {o.order_id: o.side for o in replay.orders.values()}
    return result


def depth_projection(replay: SSEReconstruction, *, depth_mode='strict') -> pd.DataFrame:
    """Populate the existing depth kernel schema with explicit input masks."""
    from .depth_match_panel import PROJECT_COLUMNS
    from .depth_match_factors import validate_depth_mode
    validate_depth_mode(depth_mode)
    if not replay.book_state_captured:
        raise ValueError('depth projection requires captured native book state')

    timestamps = replay.events.ts.to_numpy(dtype="datetime64[ns]").astype("int64")
    rows = []
    pure_t_count = pure_t_exhausted = 0
    for order in replay.evidence_orders():
        sign = 1 if order.side == "B" else -1
        prices, quantities = order.pre_ask if sign == 1 else order.pre_bid
        p1, p2 = (list(prices)+[0, 0])[:2]
        d1, d2 = (list(quantities)+[0, 0])[:2]
        q = order.original_qty
        if depth_mode == 'public_qv' and order.native_add_seq is None and order.initial_trades:
            pure_t_count += 1
            pure_t_exhausted += order.execution_exhausted_level is True
            q = order.observed_qty
        origin = order.submit_ts
        kind, price = order.original_type, order.original_price
        # An order that executes on entry does so before its residual is
        # published; a native A without prior execution had no executable
        # opposite depth within its price limit.
        A = 1 if order.initial_trades else 0
        if kind == "U":
            A = 0
        elif kind == "M":
            A = int(d1 > 0)
        elif kind == "L" and price is not None:
            A = int(d1 > 0 and sign*(price-p1) >= 0)
        reach = int(sign*(price-p2) >= 0) if kind == "L" and price is not None and p2 > 0 and d2 > 0 else -1
        cap = int(A == 1 and reach == 0) if A >= 0 and reach >= 0 else -1
        active_qty = sum(t[2] for t in order.initial_trades)
        best_qty = sum(t[2] for t in order.initial_trades if t[3] == p1)
        E = int(d1 > 0 and active_qty == best_qty == d1) if order.episode_closed_seq is not None else -1
        excess = -1
        if order.passive_trades or E == 0:
            excess = 0
        elif E == 1 and order.initial_trades:
            last_trade = order.initial_trades[-1][1]
            if order.cancels and order.live_qty == 0:
                excess = int(order.cancels[-1][1] - last_trade <= pd.Timedelta(milliseconds=100))
            elif q is not None and q == order.observed_qty and last_trade + pd.Timedelta(milliseconds=100) < replay.cutoff:
                excess = 0
        stamp = order.first_ts if origin is None else origin
        lag = int(np.searchsorted(timestamps, stamp.value - 1_000_000_000, side="left")-1)
        lag_ok = lag >= 0 and origin is not None
        cp = replay.checkpoints[lag] if lag >= 0 else np.zeros(8, np.int64)
        lag_ok = lag_ok and not (cp[0] > 0 and cp[4] > 0 and cp[0] >= cp[4])
        lag_offset = 4 if sign == 1 else 0
        rows.append(dict(order_key=f"{replay.day.date()}:{replay.code}:{replay.channel_no}:{order.order_id}",
                         channel_no=replay.channel_no, seq=order.first_seq, submit_ns=stamp.value,
                         side=sign, Q=order.observed_qty if q is None else q,
                         D1=d1, D2=d2, p1=p1, p2=p2, A=A, R2=reach, B1=cap, E=E,
                         excess_cancel=excess, active_qty=active_qty,
                         lag_D1=int(cp[lag_offset+1]), lag_p1=int(cp[lag_offset]), lag_observable=lag_ok,
                         state_reason="original_marketability_unknown" if A < 0 else "observed",
                         Q_observable=q is not None, origin_observable=origin is not None))
    result = pd.DataFrame(rows, columns=(*PROJECT_COLUMNS, "Q_observable", "origin_observable"))
    result.attrs.update(sse_reconstruction=replay.diagnostics(),
                        population_observable=not bool(replay.missing(time=True)),
                        requires_identified_aggregate=True)
    if depth_mode == 'public_qv':
        result.attrs['pure_t_counts'] = (pure_t_count, pure_t_exhausted)
    return result
