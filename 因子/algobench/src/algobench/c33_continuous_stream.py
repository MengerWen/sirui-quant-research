"""Bounded exact continuous relationships, owned by the lower stock identifier."""
from __future__ import annotations
import numpy as np
from numba import njit
from .c33_continuous_accel import within_scale, _finish
from .c33_recurrence import record_anchor_amounts


def continuous_scale_layout(x, stock_order, stock_starts):
    """每只股票按规模建立索引，并保留时间序列中的原始位置。"""
    values = x[stock_order]
    order = np.empty(len(stock_order), dtype=np.int64)
    for left, right in zip(stock_starts[:-1], stock_starts[1:]):
        order[left:right] = left + np.argsort(values[left:right], kind='stable')
    return values[order], order


@njit(cache=True, nogil=True)
def scale_candidate_ranks(value, values, ranks, begin, end):
    """只裁掉精确最大容差之外的候选；返回值仍按时间位置排序。"""
    if end - begin <= 32:
        return None
    lo, hi = 0, len(values)
    while lo < hi:
        mid = (lo + hi) // 2
        if values[mid] < value and not within_scale(value, values[mid], 1000):
            lo = mid + 1
        else:
            hi = mid
    left = lo
    hi = len(values)
    while lo < hi:
        mid = (lo + hi) // 2
        if values[mid] <= value or within_scale(value, values[mid], 1000):
            lo = mid + 1
        else:
            hi = mid
    if lo - left >= (end - begin) // 2:
        return None
    selected = np.empty(lo - left, dtype=np.int64)
    size = 0
    for index in range(left, lo):
        rank = ranks[index]
        if begin <= rank < end:
            selected[size] = rank
            size += 1
    selected = selected[:size]
    selected.sort()
    return selected


@njit(cache=True, nogil=True)
def continuous_stock_stream(times, stocks, qty, sides, x, bins, amounts, is_amount,
                            stock_order, stock_starts, partition, partitions, totals, scale_values, scale_ranks,
                            time_unit_ns=1, use_scale_index=True):
    counts, distances, participants, states = totals
    tolerances = (100, 250, 500, 1000)
    current = np.empty((3, 4, 3, 20 + 2 * bins.shape[1]), dtype=np.float64)
    relation_keys, relation_values, gap_rows = [], [], []
    relation_positions = np.empty((3, 4, 3), dtype=np.int64)
    gaps = dict()
    for stock_a in range(partition, len(stock_starts) - 1, partitions):
        seq_a = stock_order[stock_starts[stock_a]:stock_starts[stock_a + 1]]
        if not len(seq_a):
            continue
        for stock_b in range(stock_a + 1, len(stock_starts) - 1):
            seq_b = stock_order[stock_starts[stock_b]:stock_starts[stock_b + 1]]
            if not len(seq_b):
                continue
            if use_scale_index:
                av = scale_values[stock_starts[stock_a]:stock_starts[stock_a + 1]]
                bv = scale_values[stock_starts[stock_b]:stock_starts[stock_b + 1]]
                if ((av[-1] < bv[0] and not within_scale(av[-1], bv[0], 1000))
                        or (bv[-1] < av[0] and not within_scale(bv[-1], av[0], 1000))):
                    continue
            current.fill(0)
            gaps.clear()
            for column in (10, 12, 14, 17):
                current[:, :, :, column] = np.inf
            for column in (11, 13, 15, 18):
                current[:, :, :, column] = -np.inf
            ai, bi, al, bl = 0, 0, 0, 0
            while ai < len(seq_a) or bi < len(seq_b):
                own = bi == len(seq_b) or (ai < len(seq_a) and (
                    times[seq_a[ai]] < times[seq_b[bi]] or (
                    times[seq_a[ai]] == times[seq_b[bi]] and seq_a[ai] < seq_b[bi])))
                if own:
                    i = seq_a[ai]
                    while bl < bi and times[seq_b[bl]] < times[i] - (1_000_000_000 // time_unit_ns):
                        bl += 1
                    target, begin, end = seq_b, bl, bi
                    ai += 1
                else:
                    i = seq_b[bi]
                    while al < ai and times[seq_a[al]] < times[i] - (1_000_000_000 // time_unit_ns):
                        al += 1
                    target, begin, end = seq_a, al, ai
                    bi += 1
                candidates = None
                if use_scale_index:
                    stock = stock_b if own else stock_a
                    offset, stop = stock_starts[stock], stock_starts[stock + 1]
                    candidates = scale_candidate_ranks(x[i], scale_values[offset:stop], scale_ranks[offset:stop],
                        begin + offset, end + offset)
                candidate_count = end - begin if candidates is None else len(candidates)
                for slot in range(candidate_count):
                    candidate = begin + slot if candidates is None else candidates[slot] - offset
                    j = target[candidate]
                    if not within_scale(x[i], x[j], 1000):
                        continue
                    direction = 0 if sides[i] == sides[j] == 1 else 1 if sides[i] == sides[j] == -1 else 2
                    lag = times[i] - times[j]
                    lag_bin = 0 if lag == 0 else 1 if lag <= (20_000_000 // time_unit_ns) else 2 if lag <= (100_000_000 // time_unit_ns) else 3
                    first_window = 0 if lag <= (20_000_000 // time_unit_ns) else 1 if lag <= (100_000_000 // time_unit_ns) else 2
                    first_tolerance = 3
                    for e in range(3):
                        if within_scale(x[i], x[j], tolerances[e]):
                            first_tolerance = e
                            break
                    a, b = (i, j) if stocks[i] < stocks[j] else (j, i)
                    distance = max(x[i], x[j]) / min(x[i], x[j]) - 1
                    distance_bin = 0 if distance <= .01 else 1 if distance <= .025 else 2 if distance <= .05 else 3 if distance <= .1 else 4
                    minute = times[i] // (60_000_000_000 // time_unit_ns)
                    c = counts[first_window, first_tolerance, direction]
                    c[0] += 1
                    c[1] += int(qty[i] == qty[j])
                    c[2 + lag_bin] += 1
                    c[6 + minute] += 1
                    c[15 + distance_bin] += 1
                    participants[first_window, first_tolerance, direction, i // 8] |= np.uint8(1 << (i % 8))
                    participants[first_window, first_tolerance, direction, j // 8] |= np.uint8(1 << (j % 8))
                    if is_amount:
                        c[11] += int(qty[i] == 100 or qty[j] == 100)
                        if qty[i] % 100 == 0 and qty[j] % 100 == 0:
                            c[12] += 1
                            pa, pb = x[i] / qty[i], x[j] / qty[j]
                            c[13] += int(max(x[i], x[j]) < min(x[i] + 100 * pa, x[j] + 100 * pb))
                            c[14] += int(max(x[i] - 50 * pa, x[j] - 50 * pb) < min(x[i] + 50 * pa, x[j] + 50 * pb))
                    for s in range(bins.shape[1]):
                        states[0, first_window, first_tolerance, direction, s, bins[a, s], bins[b, s]] += 1
                    quantity_ratio = float(qty[a]) / float(qty[b])
                    scale_mean = (x[i] + x[j]) / 2
                    for w in range(first_window, 3):
                        delta = (20_000_000 // time_unit_ns) if w == 0 else (100_000_000 // time_unit_ns) if w == 1 else (1_000_000_000 // time_unit_ns)
                        for e in range(first_tolerance, 4):
                            distances[w, e, direction] += distance
                            value = current[w, e, direction]
                            if value[1] == 0 or times[i] - value[2] > delta:
                                _finish(value)
                                if value[1]:
                                    gap = times[i] - np.int64(value[2])
                                    gap_key = (w, e, direction, gap)
                                    if gap_key in gaps:
                                        gaps[gap_key] += 1
                                    else:
                                        gaps[gap_key] = 1
                                    value[6] += gap
                                    value[7] += 1
                                value[1] += 1
                                value[2] = times[i]
                                value[3], value[8], value[9] = 0., 0., 0.
                                for s in range(bins.shape[1]):
                                    states[1, w, e, direction, s, bins[a, s], bins[b, s]] += 1
                                    if value[1] > 1:
                                        states[3, w, e, direction, s, bins[a, s], bins[b, s]] += 1
                                        states[2, w, e, direction, s, bins[a, s], bins[b, s]] += int(
                                            value[20 + 2 * s] != bins[a, s] or value[21 + 2 * s] != bins[b, s])
                                    value[20 + 2 * s], value[21 + 2 * s] = bins[a, s], bins[b, s]
                                record_anchor_amounts(value[14:20], amounts, a, b)
                            value[0] += 1
                            value[3] += 1
                            value[4] = max(value[4], value[3])
                            value[5] = np.int64(value[5]) | (1 << minute)
                            value[8] += quantity_ratio
                            value[9] += scale_mean
            for w in range(3):
                for e in range(4):
                    for direction in range(3):
                        value = current[w, e, direction]
                        if value[0]:
                            _finish(value)
                            relation_positions[w, e, direction] = len(relation_keys)
                            relation_keys.append((stock_a, stock_b, direction, w, e))
                            relation_values.append(value[:20].copy())
            for key, number in gaps.items():
                gap_rows.append((relation_positions[key[0], key[1], key[2]], key[3], number))
            if len(gap_rows) >= 16 * 65536 or len(relation_keys) >= 65536:
                yield _pack_continuous(relation_keys, relation_values, gap_rows)
                relation_keys.clear()
                relation_values.clear()
                gap_rows.clear()
    accumulate_continuous_count_bins(counts, participants, states)
    yield _pack_continuous(relation_keys, relation_values, gap_rows)


@njit(cache=True, nogil=True)
def accumulate_continuous_count_bins(counts, participants, states):
    """整数与参与位图先记最小命中格，再沿两个容差轴累计。"""
    for w in range(1, 3):
        counts[w] += counts[w - 1]
        participants[w] |= participants[w - 1]
        states[0, w] += states[0, w - 1]
    for e in range(1, 4):
        counts[:, e] += counts[:, e - 1]
        participants[:, e] |= participants[:, e - 1]
        states[0, :, e] += states[0, :, e - 1]


@njit(cache=True, nogil=True)
def _pack_continuous(relation_keys, relation_values, gaps):
    keys = np.empty((len(relation_keys), 5), dtype=np.int64)
    values = np.empty((len(relation_keys), 20), dtype=np.float64)
    for row in range(len(relation_keys)):
        key, value = relation_keys[row], relation_values[row]
        for col in range(5):
            keys[row, col] = key[col]
        values[row] = value
    gap_rows = np.empty((len(gaps), 3), dtype=np.int64)
    for row in range(len(gaps)):
        for col in range(3):
            gap_rows[row, col] = gaps[row][col]
    return keys, values, gap_rows


def continuous_totals(n, state_count, bin_count):
    return (np.zeros((3, 4, 3, 23), dtype=np.int64),
        np.zeros((3, 4, 3), dtype=np.float64),
        np.zeros((3, 4, 3, (n + 7) // 8), dtype=np.uint8),
        np.zeros((4, 3, 4, 3, state_count, bin_count, bin_count), dtype=np.int64))
