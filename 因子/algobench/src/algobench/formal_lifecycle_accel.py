"""在引用完整、数量守恒的订单账本上执行原生数组回放。"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:
    njit = None


_NA = np.iinfo(np.int64).min
_PAIR_CHILD_CAPTURE = ContextVar("lifecycle_pair_child_capture", default=None)


@contextmanager
def capture_replayed_pair_children():
    children = []
    token = _PAIR_CHILD_CAPTURE.set(children)
    try:
        yield children
    finally:
        _PAIR_CHILD_CAPTURE.reset(token)


def inferred_optional_int64(values, missing=None):
    """沿用整数列表的推断合同，无缺失交付 int64，有缺失交付 pd.NA object。"""
    result=np.asarray(values,dtype=np.int64)
    missing=result==_NA if missing is None else np.asarray(missing,dtype=bool)
    if missing.shape!=result.shape:
        raise ValueError('optional integer mask differs from source shape')
    if missing.any():
        result=result.astype(object)
        result[missing]=pd.NA
    return result


_REASONS = (
    "consistent_submit_bbo_ord_type_seq", "equal_submit_seq", "conflict_reference_side",
    "conflict_non_adjacent_seq", "pre_state_unavailable", "invalid_limit_price",
    "conflict_non_marketable_limit", "unsupported_ord_type_U", "unsupported_ord_type_blank",
)


def _replay(kind, seq, event_pos, quantity, owner, bid, ask, order_pos, side, ord_type, price, pre_bid, pre_ask):
    remaining = quantity[order_pos].copy()
    traded, cancelled = np.zeros(len(order_pos), dtype=np.int64), np.zeros(len(order_pos), dtype=np.int64)
    first_trade = np.full(len(order_pos), -1, dtype=np.int64)
    last_trade = np.full(len(order_pos), -1, dtype=np.int64)
    first_cancel = np.full(len(order_pos), -1, dtype=np.int64)
    last_cancel = np.full(len(order_pos), -1, dtype=np.int64)
    last_child = np.full(len(order_pos), -1, dtype=np.int64)
    related = event_pos[order_pos].copy()
    before, after = np.zeros((len(kind), 2), dtype=np.int64), np.zeros((len(kind), 2), dtype=np.int64)
    reasons = np.zeros(len(kind), dtype=np.int8)
    aggressors = np.full(len(kind), -1, dtype=np.int64)
    for pos in range(len(kind)):
        if kind[pos] == 0:
            continue
        if kind[pos] == 1:
            a, b = bid[pos], ask[pos]
            if seq[order_pos[a]] == seq[order_pos[b]]:
                reasons[pos] = 1
            else:
                candidate = a if seq[order_pos[a]] > seq[order_pos[b]] else b
                expected_side = 1 if candidate == a else -1
                opponent = pre_ask[candidate] if side[candidate] == 1 else pre_bid[candidate]
                if side[candidate] != expected_side:
                    reasons[pos] = 2
                elif event_pos[pos] != related[candidate] + 1:
                    reasons[pos] = 3
                elif opponent == _NA or opponent <= 0:
                    reasons[pos] = 4
                elif ord_type[candidate] == 0 and price[candidate] <= 0:
                    reasons[pos] = 5
                elif ord_type[candidate] == 0 and (
                    (side[candidate] == 1 and price[candidate] < opponent)
                    or (side[candidate] == -1 and price[candidate] > opponent)):
                    reasons[pos] = 6
                elif ord_type[candidate] >= 2:
                    reasons[pos] = 7 if ord_type[candidate] == 2 else 8
                else:
                    aggressors[pos] = candidate
            for role in range(2):
                index = a if role == 0 else b
                before[pos, role] = remaining[index]
                remaining[index] -= quantity[pos]
                after[pos, role] = remaining[index]
                traded[index] += quantity[pos]
                if first_trade[index] < 0:
                    first_trade[index] = pos
                last_trade[index] = last_child[index] = pos
                related[index] = event_pos[pos]
        else:
            index = owner[pos]
            before[pos, 0] = remaining[index]
            remaining[index] -= quantity[pos]
            after[pos, 0] = remaining[index]
            cancelled[index] += quantity[pos]
            if first_cancel[index] < 0:
                first_cancel[index] = pos
            last_cancel[index] = last_child[index] = pos
            related[index] = event_pos[pos]
    return (remaining, traded, cancelled, first_trade, last_trade, first_cancel, last_cancel,
        last_child, before, after, reasons, aggressors)


_replay = njit(cache=True, nogil=True)(_replay) if njit else _replay


@lru_cache(maxsize=1)
def prepare_lifecycle_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    code = types.Array(types.int8, 1, "A", readonly=True)
    _replay.compile((code,) + (integer,) * 7 + (code, code) + (integer,) * 3)
    _replay.disable_compile()


def _ordered_submit_index(submitted, sequence, order_ids):
    submit_sequence = submitted.seq.to_numpy(copy=False)
    submit_orders = submitted.action_order_id.to_numpy(copy=False)
    if (submit_sequence.dtype != np.int64 or submit_orders.dtype != np.int64
            or np.any(submit_sequence[1:] <= submit_sequence[:-1])):
        return None
    positions = np.searchsorted(submit_sequence, sequence)
    present = np.flatnonzero(positions < len(submit_sequence))
    locations = positions[present]
    matched = (submit_sequence[locations] == sequence[present]) & (submit_orders[locations] == order_ids[present])
    found = np.full(len(sequence), -1, dtype=np.int64)
    found[present[matched]] = locations[matched]
    return found


def clean_lifecycle(events, prestate, window_spec, *, _column_hashes=None, materialize_children=True):
    """Return the full v1 ledger, or None when its clean-ledger proof does not apply."""
    if njit is None or events.empty:
        return None
    if not materialize_children and _column_hashes is not None:
        raise ValueError('full lifecycle identity requires materialized child events')
    from . import formal_lifecycle as reference
    day, code, channel = reference._validate_stock_day(events)
    reference._validate_view_boundaries(events, day, window_spec)
    seq = events.seq.to_numpy(dtype=np.int64, copy=False)
    # In addition to sequence causality, every referenced submit must already
    # have been encountered in the replay. Unusual orderings use the scalar path.
    if np.any(seq[1:] <= seq[:-1]):
        return None
    kinds = events.etype.to_numpy()
    if not np.isin(kinds, ("order", "trade", "cancel")).all():
        return None
    kind = np.where(kinds == "order", 0, np.where(kinds == "trade", 1, 2)).astype(np.int8)
    order_pos, trade_pos, cancel_pos = (np.flatnonzero(kind == value) for value in range(3))
    if not len(order_pos):
        return None
    ids = events.order_id.to_numpy(dtype=np.int64, copy=False)[order_pos]
    quantities = events.qty.to_numpy(dtype=np.int64, copy=False)
    if (np.any(ids <= 0) or len(np.unique(ids)) != len(ids) or np.any(quantities <= 0)
        or quantities.max() > min(2**53, np.iinfo(np.int64).max // (2 * len(events)))):
        return None
    axis = pd.Index(ids)
    owner = axis.get_indexer(events.order_id.to_numpy())
    bid = axis.get_indexer(events.bid_id.to_numpy())
    ask = axis.get_indexer(events.ask_id.to_numpy())
    child_pos = np.concatenate((trade_pos, trade_pos, cancel_pos))
    child_owner = np.concatenate((bid[trade_pos], ask[trade_pos], owner[cancel_pos]))
    if np.any(child_owner < 0) or np.any(order_pos[child_owner] >= child_pos):
        return None
    totals = np.zeros(len(ids), dtype=np.int64)
    np.add.at(totals, child_owner, quantities[child_pos])
    if np.any(totals > quantities[order_pos]):
        return None
    side = events.side.to_numpy()[order_pos]
    types = events.ord_type.to_numpy()[order_pos]
    if not np.isin(types, ("L", "M", "U", "")).all():
        return None
    cancel_vendor=events.vendor_cancel_side_raw.iloc[cancel_pos] if 'vendor_cancel_side_raw' in events else None
    vendor_cancel = [None] * len(cancel_pos)
    if cancel_vendor is not None and not cancel_vendor.isna().all():
        vendor_cancel = [reference._optional_vendor_side(value) for value in cancel_vendor]
        if any(vendor in ("B", "S") and side[owner[pos]] in ("B", "S") and vendor != side[owner[pos]]
               for pos, vendor in zip(cancel_pos, vendor_cancel)):
            return None
    evidence = events.formal_view.to_numpy()[order_pos] == "evidence"
    selected = np.flatnonzero(evidence)
    if not len(selected):
        return reference._empty_formal_lifecycle(window_spec)
    submitted = prestate.loc[prestate.event_leg.eq("order")]
    order_sequences = seq[order_pos]
    found = _ordered_submit_index(submitted, order_sequences, ids)
    if found is None:
        key_columns = ["seq", "action_order_id"]
        if submitted.duplicated(key_columns).any():
            return None
        keys = pd.MultiIndex.from_frame(submitted[key_columns])
        found = keys.get_indexer(pd.MultiIndex.from_arrays((order_sequences, ids)))
    present = found >= 0
    def integer_column(name):
        column = submitted[name]
        if not (pd.api.types.is_integer_dtype(column.dtype) or pd.api.types.is_float_dtype(column.dtype)):
            return None
        output = np.full(len(ids), _NA, dtype=np.int64)
        nonmissing = column.dropna()
        if np.any(nonmissing <= _NA) or np.any(nonmissing >= 2**63):
            return None
        try:
            raw = column.to_numpy(dtype=np.int64, na_value=_NA)
        except (ValueError, TypeError, OverflowError):
            return None
        output[present] = raw[found[present]]
        return output
    pre_bid, pre_ask, amount = (integer_column(name) for name in
        ("best_bid_tick_pre", "best_ask_tick_pre", "amount_reference_price_tick_pre"))
    if any(value is None for value in (pre_bid, pre_ask, amount)):
        return None
    price = events.price_tick.to_numpy(dtype=np.int64, copy=False)[order_pos]
    output = _replay(kind, seq, events.event_pos.to_numpy(dtype=np.int64, copy=False), quantities,
        owner, bid, ask, order_pos, np.where(side == "B", 1, np.where(side == "S", -1, 0)).astype(np.int8),
        pd.Index(["L", "M", "U", ""]).get_indexer(types).astype(np.int8), price, pre_bid, pre_ask)
    (remaining, traded, cancelled, first_trade, last_trade, first_cancel, last_cancel,
        last_child, before, after, reasons, aggressors) = output
    target = np.full(len(ids), -1, dtype=np.int64)
    target[selected] = np.arange(len(selected))
    timestamps = events.ts.tolist() if materialize_children else events.ts.to_numpy('datetime64[ns]')
    trade_vendor = (events.vendor_aggressor_side_raw.iloc[trade_pos]
        if materialize_children and "vendor_aggressor_side_raw" in events else None)
    vendor_trade = ([reference._optional_vendor_side(value) for value in trade_vendor]
        if trade_vendor is not None and not trade_vendor.isna().all() else [None] * len(trade_pos))
    if materialize_children:
        trades,cancels = materialize_lifecycle_children(selected_count=len(selected),target=target,
            trade_pos=trade_pos,cancel_pos=cancel_pos,bid=bid,ask=ask,owner=owner,aggressors=aggressors,
            seq=seq,quantities=quantities,prices=events.price_tick.to_numpy(dtype=np.int64,copy=False),
            ids=ids,before=before,after=after,reason_codes=reasons,timestamps=timestamps,
            side=side,vendor_trade=vendor_trade,vendor_cancel=vendor_cancel)
    else:
        trades,cancels = ([[] for _ in selected] for _ in range(2))
    def nullable(values):
        values = values[selected]
        return pd.arrays.IntegerArray(values.copy(), values == _NA)
    def inferred_optional(values):
        return inferred_optional_int64(values[selected])
    def child_sequence(positions):
        result = np.full(len(ids), _NA, dtype=np.int64)
        valid = positions >= 0
        result[valid] = seq[positions[valid]]
        return nullable(result)
    def child_timestamp(positions):
        if not materialize_children:
            positions=positions[selected]
            return np.where(positions>=0,timestamps[np.maximum(positions,0)],np.datetime64('NaT','ns'))
        return [timestamps[pos] if pos >= 0 else pd.NaT for pos in positions[selected]]
    def boolean_column(name):
        result = np.zeros(len(ids), dtype=bool)
        result[present] = submitted[name].fillna(False).astype(bool).to_numpy()[found[present]]
        return result[selected]
    amount_reason = np.full(len(ids), "not_evidence_order", dtype=object)
    amount_reason[present] = submitted.amount_reference_reason_pre.astype(str).to_numpy()[found[present]]
    live = remaining[selected] > 0
    observation_token = window_spec.evidence_end_exclusive.strftime("%H%M")
    observation_reason = "observation_end_" + observation_token
    observation_end = day + reference._time_offset(window_spec.evidence_end_exclusive)
    final_positions = last_child.copy()
    final_positions[selected[live]] = -1
    submit_times=([timestamps[pos] for pos in order_pos[selected]] if materialize_children else timestamps[order_pos[selected]])
    terminal_times=([timestamps[pos] if pos>=0 else observation_end for pos in final_positions[selected]]
        if materialize_children else np.where(final_positions[selected]>=0,
            timestamps[np.maximum(final_positions[selected],0)],observation_end.to_datetime64()))
    result = pd.DataFrame(dict(date=[day.date().isoformat()] * len(selected), code=[code] * len(selected),
        channel_no=np.full(len(selected), channel, dtype=np.int64), order_id=ids[selected],
        submit_seq=seq[order_pos[selected]], submit_ts=submit_times,
        side=side[selected].tolist(), ord_type=types[selected].tolist(), submit_price_tick=price[selected],
        submit_qty=quantities[order_pos[selected]], pre_best_bid_tick=inferred_optional(pre_bid),
        pre_best_ask_tick=inferred_optional(pre_ask), effective_price_tick_pre=inferred_optional(amount),
        amount_reference_price_tick_pre=nullable(amount), amount_reference_reason_pre=amount_reason[selected].tolist(),
        count_eligible_pre=boolean_column("count_eligible_pre"), qty_eligible_pre=boolean_column("qty_eligible_pre"),
        amount_eligible_pre=boolean_column("amount_eligible_pre"), trade_events=trades, cancel_events=cancels,
        first_trade_ts=child_timestamp(first_trade), first_trade_seq=child_sequence(first_trade),
        last_trade_ts=child_timestamp(last_trade), last_trade_seq=child_sequence(last_trade),
        first_cancel_ts=child_timestamp(first_cancel), first_cancel_seq=child_sequence(first_cancel),
        last_cancel_ts=child_timestamp(last_cancel), last_cancel_seq=child_sequence(last_cancel),
        traded_qty=traded[selected], cancelled_qty=cancelled[selected], live_qty=remaining[selected],
        fill_ratio=traded[selected] / quantities[order_pos[selected]], cancel_ratio=cancelled[selected] / quantities[order_pos[selected]],
        terminal_seq=child_sequence(final_positions), terminal_ts=terminal_times,
        terminal_reason=["last_trade" if pos >= 0 and kind[pos] == 1 else "last_cancel" if pos >= 0 else observation_reason for pos in final_positions[selected]],
        end_state=np.where(live, "live_at_" + observation_token, np.where(cancelled[selected] > 0,
            np.where(traded[selected] > 0, "partial_cancelled", "unfilled_cancelled"), "filled")).tolist(),
        conservation_ok=np.ones(len(selected), dtype=bool), ref_complete=np.ones(len(selected), dtype=bool),
        anomaly_reasons=[[] for _ in selected], observable_for_lifecycle=np.ones(len(selected), dtype=bool)),
        columns=reference.FORMAL_LIFECYCLE_COLUMNS)
    result.attrs.update(reference._empty_formal_lifecycle(window_spec).attrs)
    if _column_hashes is not None:
        from .formal_exactness import constant_string_column_hashes, empty_sequence_column_hashes
        from .formal_lifecycle_identity import lifecycle_child_hashes
        _column_hashes.update(lifecycle_child_hashes(selected=selected, ids=ids, side=side,
            seq=seq, timestamp_ns=events.ts.to_numpy(dtype="datetime64[ns]").view(np.int64),
            quantities=quantities, prices=events.price_tick.to_numpy(dtype=np.int64),
            trade_pos=trade_pos, cancel_pos=cancel_pos, bid=bid, ask=ask, owner=owner,
            before=before, after=after, reasons=reasons, aggressors=aggressors,
            vendor_trade=vendor_trade, vendor_cancel=vendor_cancel, reason_names=_REASONS))
        _column_hashes.update(date=constant_string_column_hashes(day.date().isoformat(), len(selected)),
            code=constant_string_column_hashes(code, len(selected)),
            anomaly_reasons=empty_sequence_column_hashes(len(selected)))
    pair_children = _PAIR_CHILD_CAPTURE.get()
    if pair_children is not None and np.all(np.isin(side[selected], ("B", "S"))):
        pair_children.append(_pair_children_from_clean_replay(
            ids[selected], order_sequences[selected], quantities[order_pos[selected]],
            target, child_owner, child_pos, kind,
            seq, quantities, events.ts.to_numpy(dtype="datetime64[ns]").view(np.int64), before,
            window_spec.spec_hash,
        ))
    return result


def _pair_children_from_clean_replay(order_id, submit_seq, submit_qty, target, child_owner, child_pos,
                                    kind, seq, quantities, timestamps, before, window_spec_hash):
    from .formal_pairing import _CancelColumns, _ChildEventCSR
    from .formal_pair_stream import ReplayedPairChildren

    owners = target[child_owner]
    keep = owners >= 0
    owners, positions = owners[keep], child_pos[keep]
    order = np.lexsort((seq[positions], owners))
    owners, positions = owners[order], positions[order]
    traded = kind[positions] == 1
    offsets = np.r_[0, np.cumsum(np.bincount(owners, minlength=len(order_id)), dtype=np.int64)]

    # Clean replay guarantees nonnegative integer quantities, a non-overflowing
    # global sum, and per-order cumulative quantities representable as float64.
    consumed = np.r_[0, np.cumsum(quantities[positions], dtype=np.int64)]
    trade_count = np.r_[0, np.cumsum(traded, dtype=np.int64)]
    starts = offsets[owners]
    children = _ChildEventCSR(
        offsets, seq[positions], (consumed[1:] - consumed[starts]).astype(np.float64),
        trade_count[1:] - trade_count[starts],
    )

    cancel_positions, cancel_owners = positions[~traded], owners[~traded]
    cancel_offsets = np.r_[0, np.cumsum(
        np.bincount(cancel_owners, minlength=len(order_id)), dtype=np.int64)]
    ordinals = np.arange(len(cancel_owners), dtype=np.int64) - cancel_offsets[cancel_owners]
    valid = timestamps[cancel_positions] != _NA
    cancel_positions = cancel_positions[valid]
    cancels = _CancelColumns(
        cancel_owners[valid], ordinals[valid], seq[cancel_positions], timestamps[cancel_positions],
        before[cancel_positions, 0].astype(np.float64), quantities[cancel_positions].astype(np.float64),
    )
    return ReplayedPairChildren(order_id, submit_seq, submit_qty, int(consumed[-1]), window_spec_hash,
                                cancels, children)


def materialize_lifecycle_children(**arguments):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if settings.enabled and settings.lifecycle_children_manifest:
        from .formal_lifecycle_children_native import load_lifecycle_children_library
        return load_lifecycle_children_library(settings.lifecycle_children_manifest).materialize(**arguments)
    return materialize_lifecycle_children_python(**arguments)


def materialize_lifecycle_children_python(*, selected_count, target, trade_pos, cancel_pos, bid, ask, owner,
        aggressors, seq, quantities, prices, ids, before, after, reason_codes, timestamps,
        side, vendor_trade, vendor_cancel):
    from . import formal_lifecycle as reference
    trades,cancels = ([[] for _ in range(selected_count)] for _ in range(2))
    seq_values,quantity_values,ids_values = seq.tolist(),quantities.tolist(),ids.tolist()
    price_values = prices.tolist()
    for pos, vendor in zip(trade_pos, vendor_trade):
        a, b = bid[pos], ask[pos]
        if target[a] < 0 and target[b] < 0:
            continue
        candidate = aggressors[pos]
        determined = candidate >= 0
        formal = dict(formal_aggressor_determined=bool(determined),
            formal_aggressor_order_id=ids_values[candidate] if determined else None,
            formal_aggressor_side=str(side[candidate]) if determined else "",
            formal_aggressor_reason=_REASONS[reason_codes[pos]])
        agreement = reference._vendor_agrees_formal(vendor, formal)
        for role, index, other in ((0, a, b), (1, b, a)):
            if target[index] >= 0:
                trades[target[index]].append(dict(seq=seq_values[pos], ts=timestamps[pos], qty=quantity_values[pos],
                    price_tick=price_values[pos], side_role="bid" if role == 0 else "ask",
                    counterparty_order_id=ids_values[other], remaining_before=int(before[pos, role]),
                    remaining_after=int(after[pos, role]), **formal, vendor_aggressor_side_raw=vendor,
                    vendor_agrees_formal=agreement))
    for pos, vendor in zip(cancel_pos, vendor_cancel):
        index = target[owner[pos]]
        if index >= 0:
            cancels[index].append(dict(seq=seq_values[pos], ts=timestamps[pos], qty=quantity_values[pos],
                remaining_before=int(before[pos, 0]), remaining_after=int(after[pos, 0]), vendor_cancel_side_raw=vendor))
    return trades,cancels
