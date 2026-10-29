"""在完整 BBO 候选集上用乘积分数上界定位每条图边的精确获胜来源。"""

from dataclasses import dataclass

import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


def _compile(function):
    return njit(cache=True, nogil=True)(function) if njit else function


@_compile
def _build_nodes(order, groups, values, priority, row_offsets):
    capacity = max(1, 2 * len(order))
    lower = np.empty(capacity, dtype=np.int64)
    upper = np.empty(capacity, dtype=np.int64)
    left = np.full(capacity, -1, dtype=np.int64)
    right = np.full(capacity, -1, dtype=np.int64)
    first_group = np.empty(capacity, dtype=np.int64)
    last_group = np.empty(capacity, dtype=np.int64)
    maximum = np.empty(capacity, dtype=np.float64)
    first_priority = np.empty(capacity, dtype=np.int64)
    roots = np.full(len(row_offsets) - 1, -1, dtype=np.int64)
    used = 0
    for row in range(len(roots)):
        start, stop = row_offsets[row], row_offsets[row + 1]
        if start == stop:
            continue
        root = used
        used += 1
        roots[row] = root
        lower[root], upper[root] = start, stop
        cursor = root
        while cursor < used:
            start, stop = lower[cursor], upper[cursor]
            first_group[cursor] = groups[order[start]]
            last_group[cursor] = groups[order[stop - 1]]
            if stop - start > 8:
                middle = (start + stop) // 2
                left[cursor], right[cursor] = used, used + 1
                lower[used], upper[used] = start, middle
                lower[used + 1], upper[used + 1] = middle, stop
                used += 2
            else:
                value = 0.0
                rank = np.iinfo(np.int64).max
                for pos in range(start, stop):
                    amplitude = order[pos]
                    value = max(value, values[amplitude])
                    rank = min(rank, priority[groups[amplitude]])
                maximum[cursor], first_priority[cursor] = value, rank
            cursor += 1
        for node in range(used - 1, root - 1, -1):
            a, b = left[node], right[node]
            if a >= 0:
                maximum[node] = max(maximum[a], maximum[b])
                first_priority[node] = min(first_priority[a], first_priority[b])
    return (roots, lower[:used].copy(), upper[:used].copy(), left[:used].copy(),
        right[:used].copy(), first_group[:used].copy(), last_group[:used].copy(),
        maximum[:used].copy(), first_priority[:used].copy())


@_compile
def _kernel_range_maxima(kernels, maxima):
    maxima[0, :] = kernels
    for level in range(1, len(maxima)):
        half = 1 << (level - 1)
        for start in range(len(kernels) - (1 << level) + 1):
            maxima[level, start] = max(maxima[level - 1, start], maxima[level - 1, start + half])


@_compile
def _kernel_successors(kernels, successors):
    next_active = len(kernels)
    monotone = True
    for group in range(len(kernels) - 1, -1, -1):
        if kernels[group] > 0.:
            if next_active < len(kernels) and kernels[group] < kernels[next_active]:
                monotone = False
            next_active = group
        successors[group] = next_active
    return monotone


@_compile
def _bound(node, first_group, last_group, maximum, maxima, logs, successors):
    start, stop = first_group[node], last_group[node]
    if len(successors):
        first = successors[start]
        kernel = maxima[0, first] if first <= stop else 0.
    else:
        level = logs[stop - start + 1]
        kernel = max(maxima[level, start], maxima[level, stop - (1 << level) + 1])
    return kernel * maximum[node]


@_compile
def _query_nodes(roots, lower, upper, left, right, first_group, last_group, maximum,
        first_priority, order, groups, values, priority, kernels, bases, maxima, logs, penalty, rows, successors):
    winners = np.full(len(rows), -1, dtype=np.int64)
    scores = np.zeros(len(rows), dtype=np.float64)
    ordinals = np.zeros(len(rows), dtype=np.int64)
    stack = np.empty(64, dtype=np.int64)
    visits = evaluated = 0
    for row in range(len(rows)):
        node = roots[rows[row]]
        if node < 0:
            continue
        stack[0] = node
        pending = 1
        best = penalty
        best_priority = np.iinfo(np.int64).max
        best_ordinal = np.iinfo(np.int64).max
        while pending:
            pending -= 1
            node = stack[pending]
            visits += 1
            bound = _bound(node, first_group, last_group, maximum, maxima, logs, successors)
            # 正有限核与幅度的 float64 乘法具有单调性；严格上界不改变舍入同分。
            if bound <= penalty or bound < best or (bound == best and first_priority[node] > best_priority):
                continue
            a, b = left[node], right[node]
            if a >= 0:
                a_bound = _bound(a, first_group, last_group, maximum, maxima, logs, successors)
                b_bound = _bound(b, first_group, last_group, maximum, maxima, logs, successors)
                if a_bound < b_bound or (a_bound == b_bound and first_priority[a] > first_priority[b]):
                    a, b = b, a
                stack[pending], stack[pending + 1] = b, a
                pending += 2
                continue
            for pos in range(lower[node], upper[node]):
                amplitude = order[pos]
                group = groups[amplitude]
                kernel = kernels[group]
                if kernel <= 0.0:
                    continue
                score = kernel * values[amplitude]
                evaluated += 1
                if score <= penalty or score <= 0.0:
                    continue
                rank, ordinal = priority[group], bases[group] + amplitude
                if score > best or (score == best and (rank < best_priority
                        or (rank == best_priority and ordinal < best_ordinal))):
                    best, best_priority, best_ordinal = score, rank, ordinal
                    winners[row], scores[row], ordinals[row] = amplitude, score, ordinal
    return winners, scores, ordinals, visits, evaluated


@_compile
def _collect_bin_rows(bins, bin_offsets, bin_rows, present, rows, stamp):
    count = 0
    for bucket in bins:
        for pos in range(bin_offsets[bucket], bin_offsets[bucket + 1]):
            row = bin_rows[pos]
            if present[row] != stamp:
                present[row] = stamp
                rows[count] = row
                count += 1
    return rows[:count]


@_compile
def _active_rows(kernels, bin_offsets, bin_rows, row_count, bin_width):
    bins = np.empty(len(bin_offsets) - 1, dtype=np.int64)
    count = 0
    for bucket in range(len(bin_offsets) - 1):
        active = False
        for group in range(bucket * bin_width, min((bucket + 1) * bin_width, len(kernels))):
            if kernels[group] > 0.0:
                active = True
                break
        if active:
            bins[count] = bucket
            count += 1
    return _collect_bin_rows(bins[:count], bin_offsets, bin_rows,
        np.zeros(row_count, dtype=np.int64), np.empty(row_count, dtype=np.int64), 1)


@_compile
def _active_event_row_count(bins, boundaries, bin_offsets, bin_rows, row_count):
    present = np.zeros(row_count, dtype=np.int64)
    rows = np.empty(row_count, dtype=np.int64)
    total = 0
    for event in range(len(boundaries) - 1):
        selected = bins[boundaries[event]:boundaries[event + 1]]
        total += len(_collect_bin_rows(selected, bin_offsets, bin_rows, present, rows, event + 1))
    return total


@dataclass(frozen=True)
class BboRangeIndex:
    values: np.ndarray
    sources: np.ndarray
    groups: np.ndarray
    priority: np.ndarray
    order: np.ndarray
    nodes: tuple
    logs: np.ndarray
    group_order: np.ndarray
    group_codes: np.ndarray
    bin_offsets: np.ndarray
    bin_rows: np.ndarray
    bin_width: int = 16

    @classmethod
    def build(cls, values, offsets, sources, row_codes, priority, *, group_order=None):
        if group_order is None:
            group_order = np.arange(len(offsets) - 1, dtype=np.int64)
        group_codes = np.empty(len(group_order), dtype=np.int64)
        group_codes[group_order] = np.arange(len(group_order), dtype=np.int64)
        groups = np.repeat(group_codes, np.diff(offsets))
        priority = priority[group_order]
        order = np.lexsort((groups, row_codes))
        row_offsets = np.r_[0, np.cumsum(np.bincount(row_codes))].astype(np.int64)
        nodes = _build_nodes(order, groups, values, priority, row_offsets)
        logs = np.zeros(len(offsets), dtype=np.int64)
        for length in range(2, len(logs)):
            logs[length] = logs[length // 2] + 1
        bins = groups // 16
        distinct = np.ones(len(order), dtype=bool)
        distinct[1:] = (bins[order[1:]] != bins[order[:-1]]) | (row_codes[order[1:]] != row_codes[order[:-1]])
        selected = order[distinct]
        selected = selected[np.argsort(bins[selected], kind="stable")]
        bin_offsets = np.r_[0, np.cumsum(np.bincount(bins[selected], minlength=(len(group_order) + 15) // 16))].astype(np.int64)
        return cls(values, sources, groups, priority, order, nodes, logs, group_order,
            group_codes, bin_offsets, row_codes[selected])

    def query_row_upper_bound(self, groups, events):
        """Count the same per-event active-bin row union used by compact queries."""
        if not len(groups):
            return 0
        bins = self.group_codes[groups] // self.bin_width
        order = np.lexsort((bins, events))
        distinct = np.ones(len(order), dtype=bool)
        distinct[1:] = (events[order[1:]] != events[order[:-1]]) | (bins[order[1:]] != bins[order[:-1]])
        selected = order[distinct]
        boundaries = np.r_[0, np.flatnonzero(events[selected][1:] != events[selected][:-1]) + 1, len(selected)]
        return int(_active_event_row_count(bins[selected], boundaries,
            self.bin_offsets, self.bin_rows, len(self.nodes[0])))

    def query(self, kernels, bases, penalty, *, maxima=None, compact=False, successors=None):
        kernels, bases = kernels[self.group_order], bases[self.group_order]
        rows = (_active_rows(kernels, self.bin_offsets, self.bin_rows, len(self.nodes[0]), self.bin_width)
            if compact else np.arange(len(self.nodes[0]), dtype=np.int64))
        if maxima is None:
            maxima = np.empty((int(self.logs[-1]) + 1, len(kernels)), dtype=np.float64)
        if successors is None:
            successors = np.empty(len(kernels), dtype=np.int64)
        if _kernel_successors(kernels, successors):
            maxima[0, :] = kernels
        else:
            _kernel_range_maxima(kernels, maxima)
            successors = successors[:0]
        from .formal_pair_native import current_pair_native_execution
        settings = current_pair_native_execution()
        query = _query_nodes
        if settings.enabled and settings.production_algorithms:
            from .formal_pair_native_batch import bbo_range_query
            query = bbo_range_query
        return query(*self.nodes, self.order, self.groups, self.values, self.priority,
            kernels, bases, maxima, self.logs, penalty, rows, successors)
