"""Exact Q/T reductions over stock-pair windows without dense pair expansion."""
from __future__ import annotations

import numpy as np
from numba import njit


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
def quantity_window_stream(times, stocks, quantities, sides, order, bins, quantity_count,
                              stock_count, bin_count, starts, quantity_groups, masks, partition, partitions, totals, buffer_rows=65536, time_unit_ns=1):
    n, ns = len(times), bins.shape[1]
    counts, lags, minutes, incidence, degree, states = totals
    relation_rows, gap_rows = [], []
    deltas = (20_000_000 // time_unit_ns, 100_000_000 // time_unit_ns, 1_000_000_000 // time_unit_ns)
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
                sequences = [order[starts[ga, 0]:starts[ga, 1]], order[starts[ga, 1]:starts[ga, 2]],
                             order[starts[gb, 0]:starts[gb, 1]], order[starts[gb, 1]:starts[gb, 2]]]
                seen = np.zeros(4, dtype=np.int64)
                left = np.zeros((4, 3), dtype=np.int64)
                right = np.zeros((4, 3), dtype=np.int64)
                zero_left = np.zeros(4, dtype=np.int64)
                histogram = np.zeros((4, 3, ns, bin_count), dtype=np.int64)
                recurrence = np.zeros((3, 3, 8), dtype=np.int64)
                gaps = dict()
                while True:
                    selected, i = -1, -1
                    for source in range(4):
                        if seen[source] < len(sequences[source]):
                            candidate = sequences[source][seen[source]]
                            if i < 0 or times[candidate] < times[i] or (times[candidate] == times[i] and candidate < i):
                                selected, i = source, candidate
                    if selected < 0:
                        break
                    other_stock = 2 if selected < 2 else 0
                    minute = times[i] // (60_000_000_000 // time_unit_ns)
                    for other_side in range(2):
                        target = other_stock + other_side
                        seq = sequences[target]
                        direction = other_side if selected % 2 == other_side else 2
                        while zero_left[target] < seen[target] and times[seq[zero_left[target]]] < times[i]:
                            zero_left[target] += 1
                        zero = seen[target] - zero_left[target]
                        pair_counts = np.zeros(3, dtype=np.int64)
                        for w in range(3):
                            while left[target, w] < seen[target] and times[seq[left[target, w]]] < times[i] - deltas[w]:
                                old = seq[left[target, w]]
                                for state in range(ns):
                                    histogram[target, w, state, bins[old, state]] -= 1
                                left[target, w] += 1
                            right[target, w] = max(right[target, w], seen[target])
                            while right[target, w] < len(seq) and times[seq[right[target, w]]] <= times[i] + deltas[w]:
                                right[target, w] += 1
                            degree[w, direction, i] += right[target, w] - left[target, w]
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
                                first = seq[left[target, w]]
                                a, b = (i, first) if selected < 2 else (first, i)
                                for state in range(ns):
                                    states[1, w, direction, state, bins[a, state], bins[b, state]] += 1
                            value[0] += pairs
                            value[3] += pairs
                            value[4] = max(value[4], value[3])
                            value[5] |= 1 << minute
                            for state in range(ns):
                                own = bins[i, state]
                                for value_bin in range(bin_count):
                                    number = histogram[target, w, state, value_bin]
                                    if number:
                                        if selected < 2:
                                            states[0, w, direction, state, own, value_bin] += number
                                        else:
                                            states[0, w, direction, state, value_bin, own] += number
                        for w in range(3):
                            lags[quantity, direction, w, 0] += zero
                            lags[quantity, direction, w, 1] += pair_counts[0] - zero
                            if w >= 1:
                                lags[quantity, direction, w, 2] += pair_counts[1] - pair_counts[0]
                            if w == 2:
                                lags[quantity, direction, w, 3] += pair_counts[2] - pair_counts[1]
                    for w in range(3):
                        for state in range(ns):
                            histogram[selected, w, state, bins[i, state]] += 1
                    seen[selected] += 1
                for d in range(3):
                    for w in range(3):
                        v = recurrence[d, w]
                        if v[0]:
                            incidence[stock_a, d, w] += v[0]
                            incidence[stock_b, d, w] += v[0]
                            relation_rows.append((quantity, stock_a, stock_b, d, w,
                                v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]))
                for key, number in gaps.items():
                    gap_rows.append((quantity, stock_a, stock_b, key[0], key[1], key[2], number))
                if len(relation_rows) >= buffer_rows or len(gap_rows) >= buffer_rows:
                    yield _pack_rows(relation_rows, gap_rows)
                    relation_rows.clear()
                    gap_rows.clear()
    yield _pack_rows(relation_rows, gap_rows)


@njit(cache=True, nogil=True)
def _pack_rows(relation_rows, gap_rows):
    r = np.empty((len(relation_rows), 13), dtype=np.int64)
    g = np.empty((len(gap_rows), 7), dtype=np.int64)
    for row in range(len(relation_rows)):
        for col in range(13):
            r[row, col] = relation_rows[row][col]
    for row in range(len(gap_rows)):
        for col in range(7):
            g[row, col] = gap_rows[row][col]
    return r, g


def quantity_totals(n, quantity_count, stock_count, state_count, bin_count):
    return (np.zeros((quantity_count, 3, 3), dtype=np.int64),
        np.zeros((quantity_count, 3, 3, 4), dtype=np.int64),
        np.zeros((quantity_count, 3, 3, 5), dtype=np.int64),
        np.zeros((stock_count, 3, 3), dtype=np.int64),
        np.zeros((3, 3, n), dtype=np.int32),
        np.zeros((2, 3, 3, state_count, bin_count, bin_count), dtype=np.int64))


def quantity_window_partition(*args):
    totals = quantity_totals(len(args[0]), args[6], args[7], args[5].shape[1], args[8])
    blocks = list(quantity_window_stream(*args, totals))
    return (*totals, np.concatenate([b[0] for b in blocks]), np.concatenate([b[1] for b in blocks]))
