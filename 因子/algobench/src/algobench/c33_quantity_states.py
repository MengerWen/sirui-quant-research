"""Exact stock-oriented Q state histograms over shared quantity/time groups."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
import heapq
import numpy as np
from numba import njit
from .event_prestate_accel import _fenwick_add, _fenwick_prefix


@njit(cache=True, nogil=True)
def _reduce(times, stocks, sides, bins, order, offsets, thresholds, jobs, stock_count, bin_count):
    ns = bins.shape[1]
    result = np.zeros((3, 3, ns, bin_count, bin_count), dtype=np.int64)
    tree = np.zeros((2, ns, bin_count, stock_count + 1), dtype=np.int32)
    own_stock = np.zeros((stock_count, 2, ns, bin_count), dtype=np.int32)
    totals = np.zeros((2, ns, bin_count), dtype=np.int32)
    for job in range(len(jobs)):
        group, window = jobs[job, 0], jobs[job, 1]
        begin, end = offsets[group], offsets[group + 1]
        if end - begin < 2:
            continue
        tree.fill(0)
        own_stock.fill(0)
        totals.fill(0)
        left = begin
        for position in range(begin, end):
            i = order[position]
            while left < position and times[order[left]] < times[i] - thresholds[window]:
                j = order[left]
                if sides[j] != 0:
                    side = 0 if sides[j] == 1 else 1
                    for state in range(ns):
                        bucket = bins[j, state]
                        _fenwick_add(tree[side, state, bucket], stocks[j], -1)
                        own_stock[stocks[j], side, state, bucket] -= 1
                        totals[side, state, bucket] -= 1
                left += 1
            if sides[i] == 0:
                continue
            own_side = 0 if sides[i] == 1 else 1
            for side in range(2):
                direction = own_side if own_side == side else 2
                for state in range(ns):
                    own_bin = bins[i, state]
                    for bucket in range(bin_count):
                        if totals[side, state, bucket] == 0:
                            continue
                        below = _fenwick_prefix(tree[side, state, bucket], stocks[i])
                        above = totals[side, state, bucket] - below - own_stock[stocks[i], side, state, bucket]
                        result[window, direction, state, bucket, own_bin] += below
                        result[window, direction, state, own_bin, bucket] += above
            for state in range(ns):
                bucket = bins[i, state]
                _fenwick_add(tree[own_side, state, bucket], stocks[i], 1)
                own_stock[stocks[i], own_side, state, bucket] += 1
                totals[own_side, state, bucket] += 1
    return result


def quantity_pair_states(times, stocks, sides, bins, groups, thresholds, stock_count, bin_count, *, workers=1):
    result = np.zeros((3, 3, bins.shape[1], bin_count, bin_count), dtype=np.int64)
    if not bins.shape[1] or not len(times):
        return result
    workers = max(1, int(workers))
    sizes = np.diff(groups.quantity_offsets)
    jobs = [[] for _ in range(workers)]
    load = [(0, slot) for slot in range(workers)]
    heapq.heapify(load)
    for group in np.argsort(sizes)[::-1]:
        if sizes[group] < 2:
            continue
        for window in range(len(thresholds)):
            weight, slot = heapq.heappop(load)
            jobs[slot].append((int(group), window))
            heapq.heappush(load, (weight + int(sizes[group]), slot))
    jobs = [np.asarray(v, dtype=np.int64).reshape(-1, 2) for v in jobs]
    args = (times, stocks, sides, bins, groups.quantity_order, groups.quantity_offsets, thresholds)
    _reduce(*args, jobs[0][:0], stock_count, bin_count)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for states in pool.map(lambda work: _reduce(*args, work, stock_count, bin_count), jobs):
            result += states
    return result
