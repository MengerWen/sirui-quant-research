"""Exact Q/T reductions over stock-pair windows without dense pair expansion."""
from __future__ import annotations

import numpy as np
from numba import njit
from .c33_recurrence import record_anchor_amounts


@njit(cache=True, nogil=True)
def _time_group_counts(times, sides, order, starts, delta, sign, degree, prior):
    for g in range(len(starts) - 1):
        begin, end = starts[g], starts[g + 1]
        counts = np.zeros(2, dtype=np.int64)
        left = begin
        for p in range(begin, end):
            i = order[p]
            while left < p and times[order[left]] < times[i] - delta:
                counts[int(sides[order[left]] == -1)] -= 1
                left += 1
            for d in range(2):
                degree[i, d] += sign * counts[d]
                prior[i, d] += sign * counts[d]
            counts[int(sides[i] == -1)] += 1
        counts[:] = 0
        right = end - 1
        for p in range(end - 1, begin - 1, -1):
            i = order[p]
            while right > p and times[order[right]] > times[i] + delta:
                counts[int(sides[order[right]] == -1)] -= 1
                right -= 1
            for d in range(2):
                degree[i, d] += sign * counts[d]
            counts[int(sides[i] == -1)] += 1


def count_group_layout(times, keys, eligible):
    indices = np.flatnonzero(eligible)
    order = indices[np.lexsort((indices, times[indices], keys[indices]))]
    starts = np.r_[0, np.flatnonzero(np.diff(keys[order]) != 0) + 1, len(order)].astype(np.int64)
    return order, starts


def full_market_quantity_counts(times, stocks, quantities, sides, delta, *, layouts=None):
    """Exact per-order degrees and later-endpoint counts, independent of pair density."""
    if layouts is None:
        _, qids = np.unique(quantities, return_inverse=True)
        stock_count = int(np.max(stocks)) + 1 if len(stocks) else 0
        layouts = [count_group_layout(times, key, sides != 0)
                   for key in (qids, qids * max(1, stock_count) + stocks)]
    degree = np.zeros((len(times), 2), dtype=np.int64)
    prior = np.zeros_like(degree)
    for sign, (order, starts) in zip((1, -1), layouts):
        _time_group_counts(times, sides, order, starts, delta, sign, degree, prior)
    return degree, prior


def quantity_window_layout(times, stocks, quantities, sides, *, groups=None, time_unit_ns=1):
    from .cross_stock_prescreen import prepare_pair_groups
    groups = groups or prepare_pair_groups(quantities, stocks, times)
    base = groups.stock_order
    group_ids = np.repeat(np.arange(len(groups.stock_offsets) - 1), np.diff(groups.stock_offsets))
    eligible = sides[base] != 0
    base, group_ids = base[eligible], group_ids[eligible]
    keys = group_ids * 2 + (sides[base] == -1)
    side_order = np.argsort(keys, kind='stable')
    order, keys = base[side_order], keys[side_order]
    if len(order) == 0:
        return order, np.zeros((0, 3), dtype=np.int64), np.array([0], dtype=np.int64), np.zeros((0, 5), dtype=np.uint64)
    boundary = np.r_[0, np.flatnonzero(np.diff(keys // 2) != 0) + 1, len(order)]
    starts = np.column_stack((boundary[:-1], np.searchsorted(keys, (keys[boundary[:-1]] // 2) * 2 + 1), boundary[1:]))
    group_quantities = quantities[order[starts[:, 0]]]
    quantity_groups = np.r_[0, np.flatnonzero(np.diff(group_quantities) != 0) + 1, len(starts)]
    masks = np.zeros((len(starts), 5), dtype=np.uint64)
    group_ids = np.repeat(np.arange(len(starts), dtype=np.int32), starts[:, 2] - starts[:, 0])
    seconds = times[order] // (1_000_000_000 // time_unit_ns)
    np.bitwise_or.at(masks, (group_ids, seconds // 64), np.uint64(1) << (seconds % 64).astype(np.uint64))
    return order, starts, quantity_groups, masks


@njit(cache=True, nogil=True)
def quantity_window_stream(times, stocks, quantities, sides, order, bins, amounts, quantity_count,
                              stock_count, bin_count, starts, quantity_groups, masks, partition, partitions, totals, buffer_rows=65536, time_unit_ns=1):
    n, ns = len(times), bins.shape[1]
    counts, lags, minutes, incidence, degree, states = totals
    relation_rows, gap_rows = [], []
    amount_rows = []
    deltas = (20_000_000 // time_unit_ns, 100_000_000 // time_unit_ns, 1_000_000_000 // time_unit_ns)
    begins, ends, seen = [np.empty(4, dtype=np.int64) for _ in range(3)]
    left = np.empty((4, 3), dtype=np.int64)
    zero_left = np.empty(4, dtype=np.int64)
    recurrence = np.empty((3, 3, 8 + 2 * ns), dtype=np.int64)
    profiles = np.empty((3, 3, 6), dtype=np.float64)
    pair_counts = np.empty(3, dtype=np.int64)
    relation_positions = np.empty((3, 3), dtype=np.int64)
    gaps = dict()
    for qgroup in range(len(quantity_groups) - 1):
        for ga in range(quantity_groups[qgroup], quantity_groups[qgroup + 1]):
            first_a = order[starts[ga, 0]]
            stock_a, quantity = stocks[first_a], quantities[first_a]
            if stock_a % partitions != partition:
                continue
            for gb in range(ga + 1, quantity_groups[qgroup + 1]):
                possible = False
                for word in range(5):
                    value = masks[gb, word]
                    expanded = value | (value << 1) | (value >> 1)
                    if word:
                        expanded |= masks[gb, word - 1] >> 63
                    if word < 4:
                        expanded |= masks[gb, word + 1] << 63
                    if masks[ga, word] & expanded:
                        possible = True
                        break
                if not possible:
                    continue
                stock_b = stocks[order[starts[gb, 0]]]
                for source in range(4):
                    group, side = (ga if source < 2 else gb), source % 2
                    begins[source], ends[source] = starts[group, side], starts[group, side + 1]
                    seen[source] = zero_left[source] = begins[source]
                    for w in range(3):
                        left[source, w] = begins[source]
                recurrence.fill(0)
                profiles.fill(0)
                profiles[:, :, 0] = profiles[:, :, 3] = np.inf
                profiles[:, :, 1] = profiles[:, :, 4] = -np.inf
                gaps.clear()
                while True:
                    selected, i = -1, -1
                    for source in range(4):
                        if seen[source] < ends[source]:
                            candidate = order[seen[source]]
                            if i < 0 or times[candidate] < times[i] or (times[candidate] == times[i] and candidate < i):
                                selected, i = source, candidate
                    if selected < 0:
                        break
                    other_stock = 2 if selected < 2 else 0
                    minute = times[i] // (60_000_000_000 // time_unit_ns)
                    for other_side in range(2):
                        target = other_stock + other_side
                        direction = other_side if selected % 2 == other_side else 2
                        while zero_left[target] < seen[target] and times[order[zero_left[target]]] < times[i]:
                            zero_left[target] += 1
                        zero = seen[target] - zero_left[target]
                        for w in range(3):
                            while left[target, w] < seen[target] and times[order[left[target, w]]] < times[i] - deltas[w]:
                                left[target, w] += 1
                            pairs = seen[target] - left[target, w]
                            pair_counts[w] = pairs
                            if pairs == 0:
                                continue
                            counts[quantity, direction, w] += pairs
                            minutes[quantity, direction, w, minute] += pairs
                            value = recurrence[direction, w]
                            if value[1] == 0 or times[i] - value[2] > deltas[w]:
                                if value[1]:
                                    gap = times[i] - value[2]
                                    key = (direction, w, gap)
                                    if key in gaps:
                                        gaps[key] += 1
                                    else:
                                        gaps[key] = 1
                                    value[6] += gap
                                    value[7] += 1
                                value[1] += 1
                                value[2] = times[i]
                                value[3] = 0
                                first = order[left[target, w]]
                                a, b = (i, first) if selected < 2 else (first, i)
                                for state in range(ns):
                                    states[1, w, direction, state, bins[a, state], bins[b, state]] += 1
                                    if value[1] > 1:
                                        states[3, w, direction, state, bins[a, state], bins[b, state]] += 1
                                        states[2, w, direction, state, bins[a, state], bins[b, state]] += int(
                                            value[8 + 2 * state] != bins[a, state] or value[9 + 2 * state] != bins[b, state])
                                    value[8 + 2 * state], value[9 + 2 * state] = bins[a, state], bins[b, state]
                                record_anchor_amounts(profiles[direction, w], amounts, a, b)
                            value[0] += pairs
                            value[3] += pairs
                            value[4] = max(value[4], value[3])
                            value[5] |= 1 << minute
                        for w in range(3):
                            lags[quantity, direction, w, 0] += zero
                            lags[quantity, direction, w, 1] += pair_counts[0] - zero
                            if w >= 1:
                                lags[quantity, direction, w, 2] += pair_counts[1] - pair_counts[0]
                            if w == 2:
                                lags[quantity, direction, w, 3] += pair_counts[2] - pair_counts[1]
                    seen[selected] += 1
                for d in range(3):
                    for w in range(3):
                        v = recurrence[d, w]
                        if v[0]:
                            incidence[stock_a, d, w] += v[0]
                            incidence[stock_b, d, w] += v[0]
                            relation_positions[d, w] = len(relation_rows)
                            relation_rows.append((quantity, stock_a, stock_b, d, w,
                                v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]))
                            p = profiles[d, w]
                            amount_rows.append((p[0], p[1], p[2], p[3], p[4], p[5]))
                for key, number in gaps.items():
                    gap_rows.append((relation_positions[key[0], key[1]], key[2], number))
                if len(relation_rows) >= buffer_rows or len(gap_rows) >= 16 * buffer_rows:
                    yield _pack_rows(relation_rows, gap_rows, amount_rows)
                    relation_rows.clear()
                    gap_rows.clear()
                    amount_rows.clear()
    yield _pack_rows(relation_rows, gap_rows, amount_rows)


@njit(cache=True, nogil=True)
def _pack_rows(relation_rows, gap_rows, amount_rows):
    r = np.empty((len(relation_rows), 13), dtype=np.int64)
    g = np.empty((len(gap_rows), 3), dtype=np.int64)
    profiles = np.empty((len(relation_rows), 6), dtype=np.float64)
    for row in range(len(relation_rows)):
        for col in range(13):
            r[row, col] = relation_rows[row][col]
        for col in range(6):
            profiles[row, col] = amount_rows[row][col]
    for row in range(len(gap_rows)):
        for col in range(3):
            g[row, col] = gap_rows[row][col]
    return r, g, profiles


def quantity_totals(n, quantity_count, stock_count, state_count, bin_count):
    return (np.zeros((quantity_count, 3, 3), dtype=np.int64),
        np.zeros((quantity_count, 3, 3, 4), dtype=np.int64),
        np.zeros((quantity_count, 3, 3, 5), dtype=np.int64),
        np.zeros((stock_count, 3, 3), dtype=np.int64),
        np.zeros((3, 3, 0), dtype=np.int32),
        np.zeros((4, 3, 3, state_count, bin_count, bin_count), dtype=np.int64))
