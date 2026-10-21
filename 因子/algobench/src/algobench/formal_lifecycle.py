"""Formal PLAN §2.3 lifecycle over the leakage-safe first-hour views.

The historical lowlat/AlgoBench lifecycle remains unchanged.  This module
reuses lowlat event standardisation and the shared snapshot order book for
action-before BBO state, but keeps an independent integer ledger: quantities
are never clipped, and every invalid transition remains visible in the
derived order row.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Mapping

import numpy as np
import pandas as pd

from .event_windows import EventWindows
from .exchange_observability import require_original_submissions
from .formal_evaluation_specs import FactorWindowSpec
from .paths import ensure_reuse_paths, formal_lifecycle_path


FORMAL_LIFECYCLE_SCHEMA_VERSION = "lifecycle_v1"
FORMAL_LIFECYCLE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "order_id",
    "submit_seq",
    "submit_ts",
    "side",
    "ord_type",
    "submit_price_tick",
    "submit_qty",
    "pre_best_bid_tick",
    "pre_best_ask_tick",
    "effective_price_tick_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
    "trade_events",
    "cancel_events",
    "first_trade_ts",
    "first_trade_seq",
    "last_trade_ts",
    "last_trade_seq",
    "first_cancel_ts",
    "first_cancel_seq",
    "last_cancel_ts",
    "last_cancel_seq",
    "traded_qty",
    "cancelled_qty",
    "live_qty",
    "fill_ratio",
    "cancel_ratio",
    "terminal_seq",
    "terminal_ts",
    "terminal_reason",
    "end_state",
    "conservation_ok",
    "ref_complete",
    "anomaly_reasons",
    "observable_for_lifecycle",
)

# Only this narrow projection is consumed while creating an order ledger.
# Keeping the full event-prestate rows here used to build a dictionary for
# every evidence order with roughly fifty values that lifecycle never reads.
_LIFECYCLE_PRESTATE_COLUMNS = (
    "seq",
    "action_order_id",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
)

PAIR_LIFECYCLE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "order_id",
    "submit_seq",
    "submit_ts",
    "side",
    "ord_type",
    "submit_price_tick",
    "submit_qty",
    "pre_best_bid_tick",
    "pre_best_ask_tick",
    "effective_price_tick_pre",
    "amount_reference_price_tick_pre",
    "trade_events",
    "cancel_events",
)

_PAIR_LIFECYCLE_PRESTATE_COLUMNS = (
    "seq",
    "action_order_id",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "amount_reference_price_tick_pre",
)


@dataclass
class _Ledger:
    date: str
    code: str
    channel_no: int
    order_id: int
    submit_seq: int
    submit_ts: pd.Timestamp
    side: str
    ord_type: str
    submit_price_tick: int
    submit_qty: int
    submit_event_pos: int
    pre_best_bid_tick: int | None
    pre_best_ask_tick: int | None
    amount_reference_price_tick_pre: int | None
    amount_reference_reason_pre: str
    count_eligible_pre: bool
    qty_eligible_pre: bool
    amount_eligible_pre: bool
    traded_qty: int = 0
    cancelled_qty: int = 0
    remaining: int = 0
    trade_events: list[dict[str, object]] = field(default_factory=list)
    cancel_events: list[dict[str, object]] = field(default_factory=list)
    ref_complete: bool = True
    anomaly_reasons: list[str] = field(default_factory=list)
    last_related_event_pos: int = -1
    last_child_seq: int | None = None
    last_child_ts: pd.Timestamp | None = None
    last_child_kind: str | None = None

    def __post_init__(self) -> None:
        self.remaining = int(self.submit_qty)
        self.last_related_event_pos = int(self.submit_event_pos)

    def add_anomaly(self, reason: str) -> None:
        if reason not in self.anomaly_reasons:
            self.anomaly_reasons.append(reason)


@dataclass(slots=True)
class _PairLedger:
    date: str
    code: str
    channel_no: int
    order_id: int
    submit_seq: int
    submit_ts: pd.Timestamp
    side: str
    ord_type: str
    submit_price_tick: int
    submit_qty: int
    pre_best_bid_tick: int | None
    pre_best_ask_tick: int | None
    amount_reference_price_tick_pre: int | None
    remaining: int
    trade_events: list[dict[str, object]] = field(default_factory=list)
    cancel_events: list[dict[str, object]] = field(default_factory=list)


class FormalLifecycleReplay:
    """Incremental lifecycle ledger consumed by the shared event replay."""

    def __init__(
        self,
        *,
        day: pd.Timestamp,
        code: str,
        channel_no: int,
        window_spec: FactorWindowSpec,
        pre_state_by_submit_seq: Mapping[int, Mapping[str, object]] | None = None,
    ) -> None:
        self.day = pd.Timestamp(day)
        self.date_text = self.day.date().isoformat()
        self.code = str(code)
        self.channel_no = int(channel_no)
        self.window_spec = window_spec
        self.observation_end = self.day + _time_offset(
            window_spec.evidence_end_exclusive
        )
        self.external_pre_state = pre_state_by_submit_seq or {}
        self.ledgers: dict[int, _Ledger] = {}
        self.target_ids: set[int] = set()
        self.orphan_anomalies: list[str] = []
        self.elapsed_seconds = 0.0
        self._finished = False
        self._measure_individual_events = True
        self.order_flow_semantics = None

    def consume(
        self,
        row: object,
        *,
        submit_pre: Mapping[str, object] | None = None,
    ) -> None:
        if self._finished:
            raise RuntimeError("formal lifecycle replay is already finished")
        if not self._measure_individual_events:
            self._consume(row, submit_pre=submit_pre or {})
            return
        started = time.perf_counter()
        try:
            self._consume(row, submit_pre=submit_pre or {})
        finally:
            self.elapsed_seconds += time.perf_counter() - started

    def _consume(
        self,
        row: object,
        *,
        submit_pre: Mapping[str, object],
    ) -> None:
        event_kind = str(row.etype)
        event_pos = int(row.event_pos)
        event_seq = int(row.seq)
        event_ts = row.ts
        if not isinstance(event_ts, pd.Timestamp):
            event_ts = pd.Timestamp(event_ts)

        if event_kind == "order":
            order_id = int(row.order_id)
            pre_best_bid = _optional_int(submit_pre.get("best_bid_tick_pre"))
            pre_best_ask = _optional_int(submit_pre.get("best_ask_tick_pre"))
            supplied = self.external_pre_state.get(event_seq, {})
            if "best_bid_tick" in supplied:
                pre_best_bid = _optional_int(supplied.get("best_bid_tick"))
            if "best_ask_tick" in supplied:
                pre_best_ask = _optional_int(supplied.get("best_ask_tick"))
            duplicate = order_id in self.ledgers
            ledger = _Ledger(
                date=self.date_text,
                code=self.code,
                channel_no=self.channel_no,
                order_id=order_id,
                submit_seq=event_seq,
                submit_ts=event_ts,
                side=str(row.side),
                ord_type=str(row.ord_type),
                submit_price_tick=int(row.price_tick),
                submit_qty=int(row.qty),
                submit_event_pos=event_pos,
                pre_best_bid_tick=pre_best_bid,
                pre_best_ask_tick=pre_best_ask,
                amount_reference_price_tick_pre=_optional_int(
                    submit_pre.get("amount_reference_price_tick_pre")
                ),
                amount_reference_reason_pre=str(
                    submit_pre.get("amount_reference_reason_pre", "not_evidence_order")
                ),
                count_eligible_pre=_optional_bool(
                    submit_pre.get("count_eligible_pre")
                ),
                qty_eligible_pre=_optional_bool(submit_pre.get("qty_eligible_pre")),
                amount_eligible_pre=_optional_bool(
                    submit_pre.get("amount_eligible_pre")
                ),
            )
            if duplicate:
                ledger.add_anomaly(
                    f"duplicate_order_id:order_id={order_id}:seq={event_seq}"
                )
            if order_id <= 0:
                ledger.add_anomaly(
                    f"invalid_order_id:order_id={order_id}:seq={event_seq}"
                )
            if ledger.submit_qty <= 0:
                ledger.add_anomaly(f"nonpositive_submit_qty:seq={event_seq}")
            self.ledgers[order_id] = ledger
            if str(row.formal_view) == "evidence":
                self.target_ids.add(order_id)
            return

        if event_kind == "trade":
            bid_id = int(row.bid_id)
            ask_id = int(row.ask_id)
            missing_refs: list[tuple[str, int]] = []
            if bid_id not in self.ledgers:
                missing_refs.append(("bid_id", bid_id))
            if ask_id not in self.ledgers:
                missing_refs.append(("ask_id", ask_id))
            aggressor = _classify_formal_aggressor(
                row=row,
                ledgers=self.ledgers,
                missing_refs=missing_refs,
            )
            vendor_aggressor_side = _optional_vendor_side(
                getattr(row, "vendor_aggressor_side_raw", None)
            )
            vendor_agreement = _vendor_agrees_formal(
                vendor_aggressor_side,
                aggressor,
            )
            for role, order_id, counterparty_id in (
                ("bid", bid_id, ask_id),
                ("ask", ask_id, bid_id),
            ):
                ledger = self.ledgers.get(order_id)
                if ledger is None:
                    continue
                if missing_refs:
                    ledger.ref_complete = False
                    for ref_name, ref_value in missing_refs:
                        ledger.add_anomaly(
                            "missing_order_ref:trade:"
                            f"{ref_name}={ref_value}:seq={event_seq}"
                        )
                before, after = _reduce_ledger(
                    ledger,
                    qty=int(row.qty),
                    event_kind="trade",
                    seq=event_seq,
                )
                ledger.traded_qty += int(row.qty)
                ledger.trade_events.append(
                    {
                        "seq": event_seq,
                        "ts": event_ts,
                        "qty": int(row.qty),
                        "price_tick": int(row.price_tick),
                        "side_role": role,
                        "counterparty_order_id": counterparty_id,
                        "remaining_before": before,
                        "remaining_after": after,
                        **aggressor,
                        "vendor_aggressor_side_raw": vendor_aggressor_side,
                        "vendor_agrees_formal": vendor_agreement,
                    }
                )
                ledger.last_related_event_pos = event_pos
                ledger.last_child_seq = event_seq
                ledger.last_child_ts = event_ts
                ledger.last_child_kind = "trade"
            if missing_refs and not any(
                order_id in self.ledgers for order_id in (bid_id, ask_id)
            ):
                self.orphan_anomalies.extend(
                    f"missing_order_ref:trade:{name}={value}:seq={event_seq}"
                    for name, value in missing_refs
                )
            return

        if event_kind == "cancel":
            order_id = int(row.order_id)
            ledger = self.ledgers.get(order_id)
            if ledger is None:
                self.orphan_anomalies.append(
                    f"missing_order_ref:cancel:order_id={order_id}:seq={event_seq}"
                )
                return
            vendor_cancel_side = _optional_vendor_side(
                getattr(row, "vendor_cancel_side_raw", None)
            )
            if (
                vendor_cancel_side in {"B", "S"}
                and ledger.side in {"B", "S"}
                and vendor_cancel_side != ledger.side
            ):
                ledger.add_anomaly(
                    "cross_side_mismatch:cancel:"
                    f"vendor_side={vendor_cancel_side}:"
                    f"order_side={ledger.side}:seq={event_seq}"
                )
            before, after = _reduce_ledger(
                ledger,
                qty=int(row.qty),
                event_kind="cancel",
                seq=event_seq,
            )
            ledger.cancelled_qty += int(row.qty)
            ledger.cancel_events.append(
                {
                    "seq": event_seq,
                    "ts": event_ts,
                    "qty": int(row.qty),
                    "remaining_before": before,
                    "remaining_after": after,
                    "vendor_cancel_side_raw": vendor_cancel_side,
                }
            )
            ledger.last_related_event_pos = event_pos
            ledger.last_child_seq = event_seq
            ledger.last_child_ts = event_ts
            ledger.last_child_kind = "cancel"
            return

        raise ValueError(f"unknown event type: {event_kind!r}")

    def finish(self) -> pd.DataFrame:
        if self._finished:
            raise RuntimeError("formal lifecycle replay is already finished")
        started = time.perf_counter()
        self._finished = True
        try:
            return _materialize_replay(self)
        finally:
            self.elapsed_seconds += time.perf_counter() - started


def build_cancel_phase_lifecycle(windows: EventWindows, *, submission_evidence=None) -> pd.DataFrame:
    """Replay the shared ledger with count eligibility only.

    Phase factors consume no price or BBO fields. Their pre-submit count
    eligibility is exactly positive order identity and positive quantity.
    Child references, quantity conservation and anomalies still use the
    formal ledger, including pre-open context.
    """
    from .sse_reconstruction import is_sse_frame, reconstruct_sse_orders, phase_lifecycle
    if any(is_sse_frame(frame) for frame in (windows.context_events, windows.evidence_events)):
        events = pd.concat([windows.context_events, windows.evidence_events], ignore_index=True)
        return phase_lifecycle(reconstruct_sse_orders(events, window_spec=windows.window_spec,
                                                      submissions=submission_evidence))
    clean = _clean_count_lifecycle(windows)
    if clean is not None:
        clean.attrs["phase_clean_integer_reduction"] = True
        return clean
    orders = windows.evidence_events.loc[windows.evidence_events["etype"].eq("order")]
    prestate = pd.DataFrame({
        "seq": orders["seq"], "event_leg": "order", "action_order_id": orders["order_id"],
        "count_eligible_pre": orders["order_id"].gt(0) & orders["qty"].gt(0),
        "qty_eligible_pre": orders["order_id"].gt(0) & orders["qty"].gt(0),
        "amount_eligible_pre": False, "best_bid_tick_pre": pd.NA,
        "best_ask_tick_pre": pd.NA, "amount_reference_price_tick_pre": pd.NA,
        "amount_reference_reason_pre": "not_consumed_by_phase",
    })
    return build_formal_lifecycle(windows, event_prestate=prestate, _phase_projection=True)


def _clean_count_lifecycle(windows: EventWindows) -> pd.DataFrame | None:
    """Prove the positive-quantity ledger is clean using integer reductions.

    Unique submissions, earlier known references and positive children whose
    total does not exceed submission imply every prefix has positive remaining
    before a child, nonnegative remaining after it, and exact conservation.
    Any case outside that proof is handled by the shared event replay.
    """
    events = _formal_lifecycle_events(windows)
    if events.empty:
        return None
    day, _, channel = _validate_stock_day(events)
    _validate_view_boundaries(events, day, windows.window_spec)
    seq = events["seq"].to_numpy(dtype=np.int64, copy=False)
    if len(np.unique(seq)) != len(seq):
        raise ValueError("formal lifecycle requires unique seq within the stock-day channel")
    kinds = events["etype"].to_numpy()
    if not np.isin(kinds, ("order", "trade", "cancel")).all():
        return None
    order_pos = np.flatnonzero(kinds == "order")
    if not len(order_pos):
        return None
    ids = events["order_id"].to_numpy(dtype=np.int64, copy=False)[order_pos]
    quantities = events["qty"].to_numpy(dtype=np.int64, copy=False)
    # The scalar reference uses Python integers. Bound sums before int64 work.
    if np.any(ids <= 0) or len(np.unique(ids)) != len(ids) or np.any(quantities <= 0) or quantities.max() > np.iinfo(np.int64).max // (2 * len(events)):
        return None
    trade_pos = np.flatnonzero(kinds == "trade")
    cancel_pos = np.flatnonzero(kinds == "cancel")
    child_pos = np.concatenate((trade_pos, trade_pos, cancel_pos))
    child_ids = np.concatenate((events["bid_id"].to_numpy(dtype=np.int64)[trade_pos],
                                events["ask_id"].to_numpy(dtype=np.int64)[trade_pos],
                                events["order_id"].to_numpy(dtype=np.int64)[cancel_pos]))
    order_sort = np.argsort(ids, kind="stable")
    sorted_ids = ids[order_sort]
    found = np.searchsorted(sorted_ids, child_ids)
    if np.any(found >= len(ids)) or not np.array_equal(sorted_ids[found], child_ids):
        return None
    owner = order_sort[found]
    if np.any(seq[order_pos[owner]] >= seq[child_pos]):
        return None
    totals = np.zeros(len(ids), dtype=np.int64)
    np.add.at(totals, owner, quantities[child_pos])
    if np.any(totals > quantities[order_pos]):
        return None
    if "vendor_cancel_side_raw" in events and len(cancel_pos):
        vendor = events["vendor_cancel_side_raw"].iloc[cancel_pos]
        submitted = events["side"].iloc[order_pos[owner[-len(cancel_pos):]]].to_numpy()
        if np.any(vendor.isin(("B", "S")).to_numpy() & np.isin(submitted, ("B", "S")) & (vendor.fillna("").to_numpy() != submitted)):
            return None
    evidence = events["formal_view"].to_numpy()[order_pos] == "evidence"
    # Preserve the reference ledger's target-set order, including FFT grouping.
    target_ids = np.asarray(list(set(ids[evidence].tolist())), dtype=np.int64)
    selected = order_sort[np.searchsorted(sorted_ids, target_ids)]
    return pd.DataFrame({
        "channel_no": np.full(len(selected), channel, dtype=np.int64),
        "order_id": ids[selected], "submit_ts": events["ts"].iloc[order_pos[selected]].to_numpy(),
        "side": events["side"].iloc[order_pos[selected]].to_numpy(),
        "count_eligible_pre": np.ones(len(selected), dtype=bool),
        "conservation_ok": np.ones(len(selected), dtype=bool),
        "ref_complete": np.ones(len(selected), dtype=bool),
        "anomaly_reasons": [[] for _ in selected],
        "observable_for_lifecycle": np.ones(len(selected), dtype=bool),
    })


def build_formal_lifecycle(
    windows: EventWindows,
    *,
    pre_state_by_submit_seq: Mapping[int, Mapping[str, object]] | None = None,
    event_prestate: pd.DataFrame | None = None,
    _phase_projection: bool = False,
    accelerated: bool = True,
    _column_hashes: dict | None = None,
) -> pd.DataFrame:
    """Build the formal lifecycle for orders submitted in ``evidence_events``.

    ``context_events`` is replayed only to restore the 09:30 order book.
    ``future_forbidden`` is deliberately never concatenated or inspected.
    Optional caller-supplied pre-state rows may override ``best_bid_tick``
    and ``best_ask_tick`` by order submit sequence for compatibility.
    """

    context = windows.context_events
    evidence = windows.evidence_events
    require_original_submissions(context, evidence)
    if context.empty and evidence.empty:
        return _empty_formal_lifecycle(windows.window_spec)

    if event_prestate is None:
        from .event_prestate import build_event_prestate

        event_prestate = build_event_prestate(windows)
    elif not isinstance(event_prestate, pd.DataFrame):
        raise TypeError("event_prestate must be a pandas DataFrame")
    required_prestate = {
        "seq",
        "event_leg",
        "action_order_id",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "amount_reference_price_tick_pre",
        "amount_reference_reason_pre",
        "count_eligible_pre",
        "qty_eligible_pre",
        "amount_eligible_pre",
    }
    missing_prestate = sorted(required_prestate - set(event_prestate.columns))
    if missing_prestate:
        raise KeyError(f"event_prestate is missing required columns: {missing_prestate}")
    from .szse_replay import observable_factor_windows
    windows = observable_factor_windows(windows, event_prestate)
    events = _formal_lifecycle_events(windows)
    if accelerated and not _phase_projection and not pre_state_by_submit_seq:
        from .formal_lifecycle_accel import clean_lifecycle
        clean = clean_lifecycle(events, event_prestate, windows.window_spec, _column_hashes=_column_hashes)
        if clean is not None:
            from snapshot.order_semantics import carry_order_semantics
            carry_order_semantics(events, clean)
            return clean
    order_prestate = {
        (int(row.seq), int(row.action_order_id)): row._asdict()
        for row in event_prestate.loc[
            event_prestate["event_leg"].eq("order"),
            _LIFECYCLE_PRESTATE_COLUMNS,
        ].itertuples(index=False)
    }

    replay = begin_formal_lifecycle_replay(
        windows,
        pre_state_by_submit_seq=pre_state_by_submit_seq,
        _events=events,
    )
    # Time the batch once.  ``FormalLifecycleReplay.consume`` deliberately
    # retains per-call timing for incremental callers, but paying for two
    # high-resolution clock reads on every L2 event is pure overhead here.
    replay_started = time.perf_counter()
    replay._measure_individual_events = False
    try:
        for row in events.itertuples(index=False):
            key = (
                (int(row.seq), int(row.order_id))
                if str(row.etype) == "order"
                else None
            )
            replay.consume(
                row,
                submit_pre=(
                    order_prestate.get(key, {}) if key is not None else None
                ),
            )
    finally:
        replay._measure_individual_events = True
        replay.elapsed_seconds += time.perf_counter() - replay_started
    if _phase_projection:
        return _materialize_phase_replay(replay)
    return replay.finish()


def build_pair_lifecycle(
    windows: EventWindows,
    *,
    event_prestate: pd.DataFrame,
) -> pd.DataFrame:
    """Build only lifecycle state that can affect pair enumeration."""

    require_original_submissions(windows.context_events, windows.evidence_events)
    if not isinstance(event_prestate, pd.DataFrame):
        raise TypeError("event_prestate must be a pandas DataFrame")
    missing_prestate = sorted(
        set(_PAIR_LIFECYCLE_PRESTATE_COLUMNS) - set(event_prestate.columns)
    )
    if missing_prestate:
        raise KeyError(
            f"event_prestate is missing required columns: {missing_prestate}"
        )

    from .szse_replay import observable_factor_windows
    windows = observable_factor_windows(windows, event_prestate)
    events = _formal_lifecycle_events(windows)
    if events.empty:
        return _empty_pair_lifecycle(windows.window_spec)
    day, code, channel_no = _validate_stock_day(events)
    _validate_view_boundaries(events, day, windows.window_spec)
    if events.duplicated(["channel_no", "seq"]).any():
        raise ValueError(
            "formal lifecycle requires unique seq within the stock-day channel"
        )

    order_prestate = {
        (int(row.seq), int(row.action_order_id)): (
            _optional_int(row.best_bid_tick_pre),
            _optional_int(row.best_ask_tick_pre),
            _optional_int(row.amount_reference_price_tick_pre),
        )
        for row in event_prestate.loc[
            event_prestate["event_leg"].eq("order"),
            _PAIR_LIFECYCLE_PRESTATE_COLUMNS,
        ].itertuples(index=False)
    }
    date_text = day.date().isoformat()
    ledgers: dict[int, _PairLedger] = {}
    target_ids: set[int] = set()

    for row in events.itertuples(index=False):
        event_kind = str(row.etype)
        event_seq = int(row.seq)
        if event_kind == "order":
            order_id = int(row.order_id)
            pre_bid, pre_ask, amount_reference = order_prestate.get(
                (event_seq, order_id), (None, None, None)
            )
            submit_qty = int(row.qty)
            ledgers[order_id] = _PairLedger(
                date=date_text,
                code=code,
                channel_no=channel_no,
                order_id=order_id,
                submit_seq=event_seq,
                submit_ts=row.ts,
                side=str(row.side),
                ord_type=str(row.ord_type),
                submit_price_tick=int(row.price_tick),
                submit_qty=submit_qty,
                pre_best_bid_tick=pre_bid,
                pre_best_ask_tick=pre_ask,
                amount_reference_price_tick_pre=amount_reference,
                remaining=submit_qty,
            )
            if str(row.formal_view) == "evidence":
                target_ids.add(order_id)
            continue

        qty = int(row.qty)
        if event_kind == "trade":
            for order_id in (int(row.bid_id), int(row.ask_id)):
                ledger = ledgers.get(order_id)
                if ledger is None:
                    continue
                ledger.trade_events.append({"seq": event_seq, "qty": qty})
                ledger.remaining -= qty
            continue

        if event_kind == "cancel":
            ledger = ledgers.get(int(row.order_id))
            if ledger is None:
                continue
            before = ledger.remaining
            after = before - qty
            ledger.cancel_events.append(
                {
                    "seq": event_seq,
                    "ts": row.ts,
                    "qty": qty,
                    "remaining_before": before,
                    "remaining_after": after,
                }
            )
            ledger.remaining = after
            continue

        raise ValueError(f"unknown event type: {event_kind!r}")

    rows = []
    for ledger in sorted(
        (ledgers[order_id] for order_id in target_ids if order_id in ledgers),
        key=lambda value: value.submit_seq,
    ):
        amount_reference = (
            ledger.amount_reference_price_tick_pre
            if ledger.amount_reference_price_tick_pre is not None
            else pd.NA
        )
        rows.append(
            {
                "date": ledger.date,
                "code": ledger.code,
                "channel_no": ledger.channel_no,
                "order_id": ledger.order_id,
                "submit_seq": ledger.submit_seq,
                "submit_ts": ledger.submit_ts,
                "side": ledger.side,
                "ord_type": ledger.ord_type,
                "submit_price_tick": ledger.submit_price_tick,
                "submit_qty": ledger.submit_qty,
                "pre_best_bid_tick": (
                    ledger.pre_best_bid_tick
                    if ledger.pre_best_bid_tick is not None
                    else pd.NA
                ),
                "pre_best_ask_tick": (
                    ledger.pre_best_ask_tick
                    if ledger.pre_best_ask_tick is not None
                    else pd.NA
                ),
                "effective_price_tick_pre": amount_reference,
                "amount_reference_price_tick_pre": amount_reference,
                "trade_events": ledger.trade_events,
                "cancel_events": ledger.cancel_events,
            }
        )
    result = (
        pd.DataFrame(rows, columns=PAIR_LIFECYCLE_COLUMNS)
        if rows
        else _empty_pair_lifecycle(windows.window_spec)
    )
    if rows:
        result["amount_reference_price_tick_pre"] = pd.array(
            result["amount_reference_price_tick_pre"], dtype="Int64"
        )
    _set_pair_lifecycle_attrs(result, windows.window_spec)
    return result


def begin_formal_lifecycle_replay(
    windows: EventWindows,
    *,
    pre_state_by_submit_seq: Mapping[int, Mapping[str, object]] | None = None,
    _events: pd.DataFrame | None = None,
) -> FormalLifecycleReplay:
    """Create the lifecycle ledger used by fused and legacy replay paths."""

    events = _formal_lifecycle_events(windows) if _events is None else _events
    require_original_submissions(events)
    day, code, channel_no = _validate_stock_day(events)
    _validate_view_boundaries(events, day, windows.window_spec)
    if events.duplicated(["channel_no", "seq"]).any():
        raise ValueError(
            "formal lifecycle requires unique seq within the stock-day channel"
        )
    replay = FormalLifecycleReplay(
        day=day,
        code=code,
        channel_no=channel_no,
        window_spec=windows.window_spec,
        pre_state_by_submit_seq=pre_state_by_submit_seq,
    )
    from snapshot.order_semantics import is_adapted_frame, SSE_ADAPTED
    if is_adapted_frame(events):
        replay.order_flow_semantics = SSE_ADAPTED
    return replay


def _formal_lifecycle_events(windows: EventWindows) -> pd.DataFrame:
    if windows.canonical_block is not None:
        return windows.canonical_block.frame.iloc[
            windows.canonical_block.replay_positions
        ]
    context = windows.context_events.copy()
    evidence = windows.evidence_events.copy()
    context["formal_view"] = "context"
    evidence["formal_view"] = "evidence"
    replay_input = pd.concat([context, evidence], ignore_index=True)
    ensure_reuse_paths()
    from lowlat.events import standardize_events

    return standardize_events(
        replay_input,
        passthrough_vendor_side=True,
    )


def _materialize_replay(replay: FormalLifecycleReplay) -> pd.DataFrame:
    rows = [
        _materialize(
            replay.ledgers[order_id],
            replay.observation_end,
            replay.window_spec.evidence_end_exclusive.strftime("%H%M"),
        )
        for order_id in replay.target_ids
        if order_id in replay.ledgers
    ]
    if not rows:
        result = _empty_formal_lifecycle(replay.window_spec)
    else:
        result = pd.DataFrame(rows, columns=FORMAL_LIFECYCLE_COLUMNS)
        result = result.sort_values("submit_seq", kind="mergesort").reset_index(
            drop=True
        )
        for column in (
            "first_trade_seq",
            "last_trade_seq",
            "first_cancel_seq",
            "last_cancel_seq",
            "terminal_seq",
        ):
            result[column] = pd.array(result[column], dtype="Int64")
        result["amount_reference_price_tick_pre"] = pd.array(
            result["amount_reference_price_tick_pre"], dtype="Int64"
        )
        for column in (
            "count_eligible_pre",
            "qty_eligible_pre",
            "amount_eligible_pre",
            "conservation_ok",
            "ref_complete",
            "observable_for_lifecycle",
        ):
            result[column] = result[column].astype(bool)
    result.attrs["lifecycle_schema_version"] = FORMAL_LIFECYCLE_SCHEMA_VERSION
    result.attrs["window"] = replay.window_spec.output_token
    result.attrs["factor_window_id"] = replay.window_spec.window_id
    result.attrs["factor_window_spec_hash"] = replay.window_spec.spec_hash
    # ``begin_formal_lifecycle_replay`` validates the replay boundary and the
    # materializer never consumes ``future_forbidden`` rows.  Preserve that
    # proof so downstream scorers do not rescan every child event merely to
    # establish the same window invariant again.
    result.attrs["child_event_window_spec_hash"] = (
        replay.window_spec.spec_hash
    )
    result.attrs["orphan_event_anomalies"] = tuple(
        dict.fromkeys(replay.orphan_anomalies)
    )
    if replay.order_flow_semantics is not None:
        result.attrs["order_flow_semantics"] = replay.order_flow_semantics
    return result


def write_formal_lifecycle(
    lifecycle: pd.DataFrame,
    output_root: str | Path,
    *,
    config_hash: str,
) -> Path:
    """Persist one stock-day formal lifecycle under its versioned directory."""

    if lifecycle.empty:
        raise ValueError("cannot infer code/date for an empty formal lifecycle")
    codes = lifecycle["code"].astype(str).unique().tolist()
    dates = lifecycle["date"].astype(str).unique().tolist()
    if len(codes) != 1 or len(dates) != 1:
        raise ValueError("formal lifecycle persistence requires exactly one code and date")
    from .data import write_with_metadata

    path = formal_lifecycle_path(
        output_root,
        codes[0],
        dates[0],
        window_token=str(lifecycle.attrs.get("window", "win_0930_1030")),
    )
    return write_with_metadata(lifecycle, path, config_hash=config_hash)


def _validate_stock_day(events: pd.DataFrame) -> tuple[pd.Timestamp, str, int]:
    days = events["ts"].dt.normalize().drop_duplicates()
    codes = events["code"].astype(str).drop_duplicates()
    channels = events["channel_no"].astype("int64").drop_duplicates()
    if len(days) != 1:
        raise ValueError("formal lifecycle requires exactly one trading date")
    if len(codes) != 1:
        raise ValueError("formal lifecycle requires exactly one code")
    if len(channels) != 1:
        raise ValueError("formal lifecycle requires channel_no to be constant per stock-day")
    return pd.Timestamp(days.iloc[0]), str(codes.iloc[0]), int(channels.iloc[0])


def _validate_view_boundaries(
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


def _reduce_ledger(
    ledger: _Ledger,
    *,
    qty: int,
    event_kind: str,
    seq: int,
) -> tuple[int, int]:
    before = int(ledger.remaining)
    if before <= 0:
        ledger.add_anomaly(f"duplicate_terminal:{event_kind}:seq={seq}")
    if qty <= 0:
        ledger.add_anomaly(f"nonpositive_child_qty:{event_kind}:seq={seq}")
    after = before - int(qty)
    ledger.remaining = after
    if qty > before:
        ledger.add_anomaly(f"over_reduction:{event_kind}:seq={seq}")
    if after < 0:
        ledger.add_anomaly(f"negative_remaining:{event_kind}:seq={seq}")
    return before, after


def _classify_formal_aggressor(
    *,
    row: object,
    ledgers: Mapping[int, _Ledger],
    missing_refs: list[tuple[str, int]],
) -> dict[str, object]:
    unknown = {
        "formal_aggressor_determined": False,
        "formal_aggressor_order_id": None,
        "formal_aggressor_side": "",
    }
    if missing_refs:
        return {**unknown, "formal_aggressor_reason": "missing_order_reference"}

    bid = ledgers[int(getattr(row, "bid_id"))]
    ask = ledgers[int(getattr(row, "ask_id"))]
    if bid.submit_seq == ask.submit_seq:
        return {**unknown, "formal_aggressor_reason": "equal_submit_seq"}
    candidate = bid if bid.submit_seq > ask.submit_seq else ask
    expected_side = "B" if candidate.order_id == bid.order_id else "S"
    if candidate.side != expected_side:
        return {**unknown, "formal_aggressor_reason": "conflict_reference_side"}

    trade_seq = int(getattr(row, "seq"))
    trade_pos = int(getattr(row, "event_pos"))
    if trade_seq <= candidate.submit_seq:
        return {**unknown, "formal_aggressor_reason": "conflict_trade_before_submit"}
    if trade_pos != candidate.last_related_event_pos + 1:
        return {**unknown, "formal_aggressor_reason": "conflict_non_adjacent_seq"}

    opponent_best = (
        candidate.pre_best_ask_tick if candidate.side == "B" else candidate.pre_best_bid_tick
    )
    if opponent_best is None or opponent_best <= 0:
        return {**unknown, "formal_aggressor_reason": "pre_state_unavailable"}

    ord_type = candidate.ord_type
    if ord_type == "M":
        marketable = True
    elif ord_type == "L":
        if candidate.submit_price_tick <= 0:
            return {**unknown, "formal_aggressor_reason": "invalid_limit_price"}
        marketable = (
            candidate.submit_price_tick >= opponent_best
            if candidate.side == "B"
            else candidate.submit_price_tick <= opponent_best
        )
        if not marketable:
            return {**unknown, "formal_aggressor_reason": "conflict_non_marketable_limit"}
    else:
        # A same-side U amount reference does not itself prove aggressor side;
        # keep U/other special orders unknown rather than guessing maker/taker.
        return {**unknown, "formal_aggressor_reason": f"unsupported_ord_type_{ord_type or 'blank'}"}

    return {
        "formal_aggressor_determined": True,
        "formal_aggressor_order_id": candidate.order_id,
        "formal_aggressor_side": candidate.side,
        "formal_aggressor_reason": "consistent_submit_bbo_ord_type_seq",
    }


def _vendor_agrees_formal(
    vendor_side: str | None,
    formal: Mapping[str, object],
) -> str:
    if vendor_side not in {"B", "S", "N"}:
        return "vendor_missing"
    if vendor_side == "N":
        return "vendor_n"
    if not bool(formal.get("formal_aggressor_determined")):
        return "formal_undetermined"
    return "agree" if vendor_side == formal.get("formal_aggressor_side") else "disagree"


def _ledger_quality(ledger: _Ledger) -> tuple[bool, bool]:
    live_qty = int(ledger.remaining)
    quantity_equation = ledger.submit_qty == ledger.traded_qty + ledger.cancelled_qty + live_qty
    has_quantity_error = any(
        reason.startswith(("over_reduction:", "negative_remaining:", "nonpositive_"))
        for reason in ledger.anomaly_reasons
    )
    conservation_ok = bool(quantity_equation and live_qty >= 0 and not has_quantity_error)
    observable = bool(conservation_ok and ledger.ref_complete and not ledger.anomaly_reasons)
    return conservation_ok, observable


def _materialize_phase_replay(replay: FormalLifecycleReplay) -> pd.DataFrame:
    columns = ("channel_no", "order_id", "submit_ts", "side", "count_eligible_pre",
               "conservation_ok", "ref_complete", "anomaly_reasons", "observable_for_lifecycle")
    rows = []
    for order_id in replay.target_ids:
        ledger = replay.ledgers[order_id]
        conservation, observable = _ledger_quality(ledger)
        rows.append((ledger.channel_no, ledger.order_id, ledger.submit_ts, ledger.side,
                     ledger.count_eligible_pre, conservation, ledger.ref_complete,
                     list(ledger.anomaly_reasons), observable))
    return pd.DataFrame(rows, columns=columns)


def _materialize(
    ledger: _Ledger,
    observation_end: pd.Timestamp,
    observation_end_token: str,
) -> dict[str, object]:
    live_qty = int(ledger.remaining)
    observation_reason = f"observation_end_{observation_end_token}"
    if live_qty > 0:
        end_state = f"live_at_{observation_end_token}"
        terminal_seq: object = pd.NA
        terminal_ts = observation_end
        terminal_reason = observation_reason
    else:
        if ledger.cancelled_qty > 0:
            end_state = "partial_cancelled" if ledger.traded_qty > 0 else "unfilled_cancelled"
        else:
            end_state = "filled"
        terminal_seq = ledger.last_child_seq if ledger.last_child_seq is not None else pd.NA
        terminal_ts = ledger.last_child_ts if ledger.last_child_ts is not None else observation_end
        terminal_reason = (
            f"last_{ledger.last_child_kind}"
            if ledger.last_child_kind is not None
            else observation_reason
        )

    conservation_ok, observable = _ledger_quality(ledger)
    denominator = ledger.submit_qty if ledger.submit_qty > 0 else None

    return {
        "date": ledger.date,
        "code": ledger.code,
        "channel_no": ledger.channel_no,
        "order_id": ledger.order_id,
        "submit_seq": ledger.submit_seq,
        "submit_ts": ledger.submit_ts,
        "side": ledger.side,
        "ord_type": ledger.ord_type,
        "submit_price_tick": ledger.submit_price_tick,
        "submit_qty": ledger.submit_qty,
        "pre_best_bid_tick": (
            ledger.pre_best_bid_tick
            if ledger.pre_best_bid_tick is not None
            else pd.NA
        ),
        "pre_best_ask_tick": (
            ledger.pre_best_ask_tick
            if ledger.pre_best_ask_tick is not None
            else pd.NA
        ),
        "effective_price_tick_pre": (
            ledger.amount_reference_price_tick_pre
            if ledger.amount_reference_price_tick_pre is not None
            else pd.NA
        ),
        "amount_reference_price_tick_pre": (
            ledger.amount_reference_price_tick_pre
            if ledger.amount_reference_price_tick_pre is not None
            else pd.NA
        ),
        "amount_reference_reason_pre": ledger.amount_reference_reason_pre,
        "count_eligible_pre": ledger.count_eligible_pre,
        "qty_eligible_pre": ledger.qty_eligible_pre,
        "amount_eligible_pre": ledger.amount_eligible_pre,
        "trade_events": ledger.trade_events,
        "cancel_events": ledger.cancel_events,
        "first_trade_ts": _child_value(ledger.trade_events, 0, "ts", pd.NaT),
        "first_trade_seq": _child_value(ledger.trade_events, 0, "seq", pd.NA),
        "last_trade_ts": _child_value(ledger.trade_events, -1, "ts", pd.NaT),
        "last_trade_seq": _child_value(ledger.trade_events, -1, "seq", pd.NA),
        "first_cancel_ts": _child_value(ledger.cancel_events, 0, "ts", pd.NaT),
        "first_cancel_seq": _child_value(ledger.cancel_events, 0, "seq", pd.NA),
        "last_cancel_ts": _child_value(ledger.cancel_events, -1, "ts", pd.NaT),
        "last_cancel_seq": _child_value(ledger.cancel_events, -1, "seq", pd.NA),
        "traded_qty": ledger.traded_qty,
        "cancelled_qty": ledger.cancelled_qty,
        "live_qty": live_qty,
        "fill_ratio": ledger.traded_qty / denominator if denominator is not None else float("nan"),
        "cancel_ratio": ledger.cancelled_qty / denominator if denominator is not None else float("nan"),
        "terminal_seq": terminal_seq,
        "terminal_ts": pd.Timestamp(terminal_ts),
        "terminal_reason": terminal_reason,
        "end_state": end_state,
        "conservation_ok": conservation_ok,
        "ref_complete": bool(ledger.ref_complete),
        "anomaly_reasons": list(ledger.anomaly_reasons),
        "observable_for_lifecycle": observable,
    }


def _child_value(
    events: list[dict[str, object]],
    index: int,
    key: str,
    default: object,
) -> object:
    return events[index][key] if events else default


def _optional_int(value: object) -> int | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, (int, np.integer)):
        return int(value)
    if pd.isna(value):
        return None
    return int(value)


def _optional_bool(value: object) -> bool:
    if value is None or value is pd.NA:
        return False
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if pd.isna(value):
        return False
    return bool(value)


def _optional_vendor_side(value: object) -> str | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, str):
        text = value
    elif isinstance(value, (bytes, bytearray)):
        text = value.decode("ascii", errors="ignore")
    else:
        if pd.isna(value):
            return None
        text = str(value)
    normalized = text.strip().upper()
    return normalized or None


def _empty_formal_lifecycle(window_spec: FactorWindowSpec) -> pd.DataFrame:
    result = pd.DataFrame(columns=FORMAL_LIFECYCLE_COLUMNS)
    result.attrs["lifecycle_schema_version"] = FORMAL_LIFECYCLE_SCHEMA_VERSION
    result.attrs["window"] = window_spec.output_token
    result.attrs["factor_window_id"] = window_spec.window_id
    result.attrs["factor_window_spec_hash"] = window_spec.spec_hash
    result.attrs["child_event_window_spec_hash"] = window_spec.spec_hash
    result.attrs["orphan_event_anomalies"] = ()
    return result


def _empty_pair_lifecycle(window_spec: FactorWindowSpec) -> pd.DataFrame:
    result = pd.DataFrame(columns=PAIR_LIFECYCLE_COLUMNS)
    _set_pair_lifecycle_attrs(result, window_spec)
    return result


def _set_pair_lifecycle_attrs(
    result: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> None:
    result.attrs["lifecycle_schema_version"] = FORMAL_LIFECYCLE_SCHEMA_VERSION
    result.attrs["lifecycle_projection"] = "pair_candidate_v1"
    result.attrs["window"] = window_spec.output_token
    result.attrs["factor_window_id"] = window_spec.window_id
    result.attrs["factor_window_spec_hash"] = window_spec.spec_hash
    result.attrs["child_event_window_spec_hash"] = window_spec.spec_hash


def _time_offset(value) -> pd.Timedelta:
    return pd.Timedelta(
        hours=value.hour,
        minutes=value.minute,
        seconds=value.second,
        microseconds=value.microsecond,
    )
