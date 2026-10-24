"""原生可见订单的数值分类；账本与输出验收复用公开回放入口。"""
from __future__ import annotations

import numpy as np
import pandas as pd
from ..events import datetime_series

try:
    from numba import njit
except ImportError:
    njit = None


LABELS = np.array(['published', 'active_cancel', 'immediate_no_residual',
    'U_missing_own_quote', 'M_zero_fill_unclassified', 'partial_remainder_exception',
    'R_d', 'M_multilevel_missing_cancel', 'M_missing_opposite_quote',
    'Z', 'R_a', 'R_b', 'R_c'], dtype=object)


def _update_level(bids, asks, side, position, delta, best_bid, best_ask):
    levels = bids if side == 1 else asks
    levels[position] += delta
    if levels[position] < 0:
        return best_bid, best_ask, False
    if side == 1:
        if levels[position] > 0 and position > best_bid:
            best_bid = position
        while best_bid >= 0 and bids[best_bid] == 0:
            best_bid -= 1
    else:
        if levels[position] > 0 and position < best_ask:
            best_ask = position
        while best_ask < len(asks) and asks[best_ask] == 0:
            best_ask += 1
    return best_bid, best_ask, True


def _scan_impl(kinds, sequence, quantity, event_price, order_slot, bid_slot, ask_slot,
               side, order_type, original, initial, levels, endpoint, contiguous,
               cancel_sequence, adjacent, full, has_cancel, prices, close_limits,
               observable_immediate, ambiguous_automatic):
    n, m = len(original), len(prices)
    result = np.zeros((n, 11), dtype=np.int64)
    result[:, 8] = -1
    remaining = np.zeros(n, dtype=np.int64)
    resting = np.zeros(n, dtype=np.bool_)
    coordinates = np.full(n, -1, dtype=np.int64)
    seen = np.zeros(n, dtype=np.bool_)
    bids, asks = np.zeros(m, dtype=np.int64), np.zeros(m, dtype=np.int64)
    best_bid, best_ask, pending = -1, m, -1
    valid = True
    for event in range(len(kinds) + 1):
        if pending >= 0 and (event == len(kinds) or sequence[event] > endpoint[pending]):
            if remaining[pending] and not result[pending, 1] and result[pending, 5]:
                price = result[pending, 6]
                if price <= 0:
                    return result, remaining, False
                position = np.searchsorted(prices, price)
                if position == m or prices[position] != price:
                    return result, remaining, False
                coordinates[pending], resting[pending] = position, True
                best_bid, best_ask, valid = _update_level(bids, asks, side[pending], position,
                    remaining[pending], best_bid, best_ask)
                if not valid:
                    return result, remaining, False
            pending = -1
        if event == len(kinds):
            break
        kind = kinds[event]
        if kind == 0:
            slot = order_slot[event]
            if slot < 0 or seen[slot]:
                return result, remaining, False
            seen[slot] = True
            own = best_bid if side[slot] == 1 else best_ask
            opposite = best_ask if side[slot] == 1 else best_bid
            own_present = 0 <= own < m
            opposite_present = 0 <= opposite < m
            rest = original[slot] - initial[slot]
            if rest < 0:
                return result, remaining, False
            label, automatic, uncertain = 0, False, False
            price = event_price[event]
            otype = order_type[slot]
            if otype == 2:
                price = prices[own] if own_present else 0
                if not own_present:
                    if initial[slot] == 0 and adjacent[slot] and full[slot]:
                        label, automatic = (2 if observable_immediate else 9), True
                    else:
                        label, uncertain = 3, True
                elif has_cancel[slot]:
                    label = 1
            elif otype == 1:
                price = prices[opposite] if opposite_present else 0
                if observable_immediate and adjacent[slot] and full[slot]:
                    label, automatic = 2, True
                elif initial[slot] == 0:
                    if adjacent[slot] and full[slot]:
                        label, automatic = 9, True
                    else:
                        label, uncertain = 4, True
                elif has_cancel[slot]:
                    if adjacent[slot]:
                        if not full[slot]:
                            label, uncertain = 5, True
                        elif levels[slot] >= 2:
                            label, automatic = 10, True
                        elif opposite_present:
                            opposite_levels = asks if side[slot] == 1 else bids
                            if np.count_nonzero(opposite_levels) == 1 and initial[slot] == opposite_levels[opposite]:
                                label, automatic = 11, ambiguous_automatic
                            else:
                                label, uncertain = 12, True
                        else:
                            label, uncertain = 12, True
                    elif levels[slot] >= 2:
                        label, uncertain = 6, True
                    else:
                        label = 1
                elif rest and levels[slot] >= 2 and endpoint[slot] != sequence[-1]:
                    label, uncertain = 7, True
                if rest and not automatic and price <= 0:
                    label, uncertain = 8, True
            elif otype != 0:
                return result, remaining, False
            elif has_cancel[slot]:
                label = 1
            if uncertain:
                automatic = True
            terminal = bool(initial[slot] and rest and endpoint[slot] == sequence[-1] and not has_cancel[slot])
            has_add = bool(rest > 0 and not automatic and not terminal)
            if initial[slot] == 0 and not automatic:
                has_add = True
            result[slot, 0], result[slot, 1], result[slot, 2] = label, automatic, uncertain
            result[slot, 3] = rest if has_add else 0
            result[slot, 4] = initial[slot] + result[slot, 3]
            result[slot, 5], result[slot, 6], result[slot, 7] = has_add, price, terminal
            if automatic and has_cancel[slot]:
                result[slot, 8] = cancel_sequence[slot]
            remaining[slot] = original[slot]
            if otype == 1:
                pending = slot
            elif not (otype == 2 and not own_present) and price > 0:
                position = np.searchsorted(prices, price)
                if position == m or prices[position] != price:
                    return result, remaining, False
                coordinates[slot], resting[slot] = position, True
                best_bid, best_ask, valid = _update_level(bids, asks, side[slot], position,
                    original[slot], best_bid, best_ask)
                if not valid:
                    return result, remaining, False
        else:
            for leg in range(2 if kind == 1 else 1):
                slot = (bid_slot[event] if leg == 0 else ask_slot[event]) if kind == 1 else order_slot[event]
                if slot < 0 or not seen[slot] or quantity[event] > remaining[slot]:
                    return result, remaining, False
                remaining[slot] -= quantity[event]
                if resting[slot]:
                    best_bid, best_ask, valid = _update_level(bids, asks, side[slot], coordinates[slot],
                        -quantity[event], best_bid, best_ask)
                    if not valid:
                        return result, remaining, False
    if close_limits:
        for slot in range(n):
            if not result[slot, 7] or order_type[slot] != 0 or not contiguous[slot]:
                continue
            opposite = best_ask if side[slot] == 1 else best_bid
            missing = opposite < 0 or opposite >= m
            limit = result[slot, 6]
            outside = missing or (prices[opposite] > limit if side[slot] == 1 else prices[opposite] < limit)
            if limit > 0 and outside:
                result[slot, 7], result[slot, 5] = False, True
                result[slot, 3] = original[slot] - initial[slot]
                result[slot, 4] = original[slot]
                result[slot, 9], result[slot, 10] = True, 1 if missing else 2
    return result, remaining, True


if njit is not None:
    _update_level = njit(cache=True)(_update_level)
    _scan = njit(cache=True, nogil=True)(_scan_impl)
else:
    _scan = None


def prepare_visible_numeric_kernel():
    if _scan is None:
        return
    from numba import types
    def array(dtype):
        return types.Array(dtype, 1, 'A', readonly=True)
    i8, i64, boolean = array(types.int8), array(types.int64), array(types.boolean)
    signature = (i8,) + (i64,)*6 + (i8,)*2 + (i64,)*4 + (boolean, i64) + (boolean,)*3 + (i64,) + (types.boolean,)*3
    if signature not in _scan.overloads:
        _scan.compile(signature)
    _scan.disable_compile()


def numeric_visible_evidence(summary, order, trade, cancel, events, *, terminal_contract,
                             observable_immediate=True, ambiguous_automatic=True):
    """仅接收既有初始撮合验收的原生输入；其他形态交回完整入口。"""
    if _scan is None or summary.empty or events.empty:
        return None
    events = events if events.seq.is_monotonic_increasing else events.sort_values('seq', kind='stable')
    identities = pd.Index(summary.order_id)
    kinds = events.evtype.map({'order': 0, 'trade': 1, 'cancel': 2})
    sides = summary.side.map({'B': 1, 'S': -1})
    types = summary.ord_type.map({'L': 0, 'M': 1, 'U': 2})
    if kinds.isna().any() or sides.isna().any() or types.isna().any() or events.qty.le(0).any():
        return None
    first = cancel.sort_values('seq', kind='stable').drop_duplicates('order_id')
    first_slots = identities.get_indexer(first.order_id)
    if (first_slots < 0).any():
        return None
    n = len(summary)
    first_seq, first_qty = np.zeros(n, np.int64), np.zeros(n, np.int64)
    first_time = np.zeros(n, np.int64)
    has_cancel = np.zeros(n, np.bool_)
    has_cancel[first_slots] = True
    first_seq[first_slots] = first.seq.to_numpy(np.int64)
    first_qty[first_slots] = first.qty.to_numpy(np.int64)
    first_time[first_slots] = datetime_series(first.data_time).to_numpy('datetime64[ns]').view(np.int64)
    endpoints = summary.initial_end_seq.to_numpy(np.int64)
    if np.any(endpoints == np.iinfo(np.int64).max):
        return None
    initial = summary.initial_quantity.to_numpy(np.int64)
    original = summary.qty.to_numpy(np.int64)
    contiguous = summary.initial_block_contiguous.to_numpy(np.bool_)
    adjacent = (has_cancel & contiguous & (first_seq == endpoints + 1)
        & (first_time == summary.initial_end_time.to_numpy('datetime64[ns]').view(np.int64)))
    full = has_cancel & (first_qty == original - initial)
    prices = np.unique(events.price_i.to_numpy(np.int64))
    prices = prices[prices > 0]
    result, remaining, valid = _scan(kinds.to_numpy(np.int8), events.seq.to_numpy(np.int64),
        events.qty.to_numpy(np.int64), events.price_i.to_numpy(np.int64),
        identities.get_indexer(events.order_id), identities.get_indexer(events.bid_id),
        identities.get_indexer(events.ask_id), sides.to_numpy(np.int8), types.to_numpy(np.int8),
        original, initial, summary.initial_levels.to_numpy(np.int64), endpoints, contiguous,
        first_seq, adjacent, full, has_cancel, prices, terminal_contract is not None,
        observable_immediate, ambiguous_automatic)
    if not valid:
        return None
    evidence = pd.DataFrame(dict(order_id=summary.order_id.to_numpy(np.int64),
        label=LABELS[result[:, 0]], automatic=result[:, 1].astype(bool),
        uncertain=result[:, 2].astype(bool), ambiguous=result[:, 0] == 11, initial_quantity=initial,
        original_quantity=original, published_remainder=result[:, 3], visible_quantity=result[:, 4],
        has_visible_add=result[:, 5].astype(bool), resting_price_tick=result[:, 6],
        terminal_incomplete=result[:, 7].astype(bool)))
    removed = pd.array(result[:, 8], dtype='Int64')
    removed[result[:, 8] < 0] = pd.NA
    evidence['removed_cancel_seq'] = removed
    proofs = {int(summary.order_id.iloc[slot]): dict(contract=terminal_contract,
        reason='opposite_empty' if result[slot, 10] == 1 else 'opposite_outside_limit')
        for slot in np.flatnonzero(result[:, 9])}
    immediate = result[:, 0] == 2
    return dict(evidence=evidence.set_index('order_id'), source_live_quantity=sum(map(int, remaining)),
        terminal_price_proofs=proofs, immediate_residual_orders=int(immediate.sum()),
        immediate_residual_removed_quantity=int((original[immediate] - initial[immediate]).sum()))
