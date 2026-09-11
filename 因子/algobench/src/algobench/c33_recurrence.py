"""Shared profile fields for the first qualifying pair at each recurrence anchor."""
import numpy as np
from numba import njit


ANCHOR_AMOUNT_COLUMNS = [f'{measure}_anchor_{coordinate}_{suffix}'
    for coordinate in ('amount_limit', 'amount_mid')
    for measure, suffix in (('min', 'ratio'), ('max', 'ratio'), ('valid', 'count'))]
STATE_CHANGE_COLUMNS = ['state', 'left_bin', 'right_bin', 'changed_occurrence_count', 'comparable_occurrence_count']


def relation_count_layout(times, stocks, sides, values, stock_count, stock_time_order=None, included_stocks=None):
    valid = (sides != 0) & np.isfinite(values) & (values > 0)
    if included_stocks is not None:
        valid &= included_stocks[stocks]
    ids = np.flatnonzero(valid)
    time_order = ids[np.lexsort((ids, times[ids], stocks[ids]))] if stock_time_order is None else stock_time_order[valid[stock_time_order]]
    value_order = ids[np.lexsort((values[ids], stocks[ids]))]
    starts = np.r_[0, np.cumsum(np.bincount(stocks[ids], minlength=stock_count))].astype(np.int64)
    ranks = np.zeros(len(times), dtype=np.int64)
    ranks[value_order] = np.arange(len(ids)) - np.repeat(starts[:-1], np.diff(starts))
    has_orders = np.bincount(stocks[ids] * 2 + (sides[ids] == -1), minlength=stock_count * 2).reshape(stock_count, 2) > 0
    return time_order, value_order, starts, ranks, has_orders


def fused_recurrence_layout(times, stocks, sides, qty, coordinates, stock_count, delta, sparse_limit=24.):
    known = np.flatnonzero(sides != 0)
    order = known[np.lexsort((known, times[known], stocks[known]))]
    starts = np.r_[0, np.cumsum(np.bincount(stocks[known], minlength=stock_count))].astype(np.int64)
    sizes = np.diff(starts)
    spans = np.ones(stock_count, dtype=np.int64)
    present = np.flatnonzero(sizes)
    spans[present] = np.maximum(1, times[order[starts[present + 1] - 1]] - times[order[starts[present]]])
    dense_stocks = sizes * float(delta) / spans > sparse_limit / 2
    has_orders = np.zeros((stock_count, 5, 2), dtype=bool)
    layouts = []
    for k in range(5):
        values = qty if k == 0 else coordinates[:, k - 1]
        valid = (sides != 0) & np.isfinite(values) & (values > 0)
        has_orders[:, k] = np.bincount(stocks[valid] * 2 + (sides[valid] == -1), minlength=stock_count * 2).reshape(stock_count, 2) > 0
        layouts.append(relation_count_layout(times, stocks, sides, values, stock_count, order, dense_stocks)
                       if dense_stocks.sum() >= 2 else None)
    return order, starts, spans, has_orders, layouts


@njit(cache=True, nogil=True)
def _fused_sparse_recurrence(times, sides, qty, coordinates, order, starts, has_orders,
                              stock_a, stock_b, delta, minute_units):
    integers = np.zeros((len(stock_a), 5, 3, 5), dtype=np.int64)
    floating = np.full((len(stock_a), 5, 3, 3), np.nan)
    eligibility = np.zeros((len(stock_a), 5, 3), dtype=np.bool_)
    bounds, ends = np.empty(2, dtype=np.int64), np.empty(2, dtype=np.int64)
    seen, left = np.empty(2, dtype=np.int64), np.empty(2, dtype=np.int64)
    anchor = np.empty((5, 3), dtype=np.int64)
    mass, masks = np.empty((5, 3), dtype=np.int64), np.empty((5, 3), dtype=np.int64)
    gap_mean, gap_m2 = np.empty((5, 3)), np.empty((5, 3))
    matches = np.empty((5, 2), dtype=np.int64)
    for pair in range(len(stock_a)):
        a, b = stock_a[pair], stock_b[pair]
        bounds[0], bounds[1] = starts[a], starts[b]
        ends[0], ends[1] = starts[a + 1], starts[b + 1]
        for k in range(5):
            eligibility[pair, k, 0] = has_orders[a, k, 0] and has_orders[b, k, 0]
            eligibility[pair, k, 1] = has_orders[a, k, 1] and has_orders[b, k, 1]
            eligibility[pair, k, 2] = ((has_orders[a, k, 0] and has_orders[b, k, 1]) or
                                      (has_orders[a, k, 1] and has_orders[b, k, 0]))
        if bounds[0] == ends[0] or bounds[1] == ends[1]:
            continue
        seen[:], left[:] = bounds, bounds
        anchor[:] = -1
        mass[:], masks[:] = 0, 0
        gap_mean[:], gap_m2[:] = 0., 0.
        while seen[0] < ends[0] or seen[1] < ends[1]:
            if seen[0] == ends[0]:
                source = 1
            elif seen[1] == ends[1]:
                source = 0
            else:
                ia, ib = order[seen[0]], order[seen[1]]
                source = 0 if times[ia] < times[ib] or (times[ia] == times[ib] and ia < ib) else 1
            other = 1 - source
            i = order[seen[source]]
            while left[other] < seen[other] and times[order[left[other]]] < times[i] - delta:
                left[other] += 1
            matches[:] = 0
            for position in range(left[other], seen[other]):
                j = order[position]
                side = int(sides[j] == -1)
                if qty[i] == qty[j]:
                    matches[0, side] += 1
                for k in range(4):
                    x, y = coordinates[i, k], coordinates[j, k]
                    if np.isfinite(x) and np.isfinite(y) and x > 0 and y > 0 and _within_scale_relation(x, y, 500):
                        matches[k + 1, side] += 1
            own_side = int(sides[i] == -1)
            for k in range(5):
                for side in range(2):
                    count = matches[k, side]
                    if not count:
                        continue
                    d = side if side == own_side else 2
                    row = integers[pair, k, d]
                    if anchor[k, d] < 0 or times[i] - anchor[k, d] > delta:
                        if row[1]:
                            gap = float(times[i] - anchor[k, d])
                            deviation = gap - gap_mean[k, d]
                            gap_mean[k, d] += deviation / row[1]
                            gap_m2[k, d] += deviation * (gap - gap_mean[k, d])
                        anchor[k, d] = times[i]
                        row[1] += 1
                        mass[k, d] = 0
                        masks[k, d] |= 1 << (times[i] // minute_units)
                    row[0] += count
                    mass[k, d] += count
                    row[3] = max(row[3], mass[k, d])
            seen[source] += 1
        for k in range(5):
            for d in range(3):
                row = integers[pair, k, d]
                for minute in range(5):
                    row[2] += (masks[k, d] >> minute) & 1
                row[4] = int(row[1] >= 2 and row[2] >= 2)
                if row[1] >= 2:
                    floating[pair, k, d, 0] = gap_mean[k, d]
                    floating[pair, k, d, 1] = np.sqrt(max(0., gap_m2[k, d] / (row[1] - 1)))
                    if gap_mean[k, d] > 0:
                        floating[pair, k, d, 2] = floating[pair, k, d, 1] / gap_mean[k, d]
    return integers, floating, eligibility


def fused_recurrence_block(times, sides, qty, coordinates, layout, stock_a, stock_b, delta, minute_units, sparse_limit=24.):
    order, starts, spans, has_orders, dense_layouts = layout
    sizes = np.diff(starts)
    a, b = sizes[stock_a], sizes[stock_b]
    density = np.divide(2. * a * b * delta, np.maximum(1, a + b) * np.maximum(spans[stock_a], spans[stock_b]))
    sparse = density <= sparse_limit
    result = [np.zeros((len(stock_a), 5, 3, 5), dtype=np.int64), np.full((len(stock_a), 5, 3, 3), np.nan),
              np.zeros((len(stock_a), 5, 3), dtype=bool)]
    if sparse.any():
        values = _fused_sparse_recurrence(times, sides, qty, coordinates, order, starts, has_orders,
                                         stock_a[sparse], stock_b[sparse], delta, minute_units)
        for target, values in zip(result, values):
            target[sparse] = values
    if (~sparse).any():
        for k in range(5):
            values = qty if k == 0 else coordinates[:, k - 1]
            if dense_layouts[k] is None:
                raise ValueError('dense relation layout is unavailable')
            reduced = recurrence_relation_block(times, sides, values, *dense_layouts[k], stock_a[~sparse],
                                                stock_b[~sparse], delta, minute_units, k == 0, -1.)
            for target, values in zip(result, reduced):
                target[~sparse, k] = values
    return tuple(result)


@njit(cache=True, nogil=True)
def recurrence_relation_block(times, sides, values, time_order, value_order, starts, ranks, has_orders,
                               stock_a, stock_b, delta, minute_units, exact=False, sparse_limit=24.):
    """Reduce every relation using window counts and non-extending occurrence anchors."""
    from_scale = not exact
    integers = np.zeros((len(stock_a), 3, 5), dtype=np.int64)
    floating = np.full((len(stock_a), 3, 3), np.nan)
    eligibility = np.zeros((len(stock_a), 3), dtype=np.bool_)
    for pair in range(len(stock_a)):
        bounds = np.array([starts[stock_a[pair]], starts[stock_b[pair]]], dtype=np.int64)
        ends = np.array([starts[stock_a[pair] + 1], starts[stock_b[pair] + 1]], dtype=np.int64)
        sizes = ends - bounds
        if not sizes[0] or not sizes[1]:
            continue
        seen, left = bounds.copy(), bounds.copy()
        span = 1
        for source in range(2):
            if sizes[source]:
                span = max(span, times[time_order[ends[source] - 1]] - times[time_order[bounds[source]]])
        sparse = max(sizes[0], sizes[1]) * float(delta) / span <= sparse_limit
        tree = np.zeros((1 if sparse else max(sizes[0], sizes[1]) + 1, 2, 2), dtype=np.int64)
        has = np.empty((2, 2), dtype=np.bool_)
        has[0] = has_orders[stock_a[pair]]
        has[1] = has_orders[stock_b[pair]]
        eligibility[pair, 0] = has[0, 0] and has[1, 0]
        eligibility[pair, 1] = has[0, 1] and has[1, 1]
        eligibility[pair, 2] = (has[0, 0] and has[1, 1]) or (has[0, 1] and has[1, 0])
        if (times[time_order[bounds[0]]] > times[time_order[ends[1] - 1]] + delta or
                times[time_order[bounds[1]]] > times[time_order[ends[0] - 1]] + delta):
            continue
        anchor = np.full(3, -1, dtype=np.int64)
        mass = np.zeros(3, dtype=np.int64)
        masks = np.zeros(3, dtype=np.int64)
        gap_mean, gap_m2 = np.zeros(3), np.zeros(3)
        matches = np.zeros(2, dtype=np.int64)
        while seen[0] < ends[0] or seen[1] < ends[1]:
            if seen[0] == ends[0]:
                source = 1
            elif seen[1] == ends[1]:
                source = 0
            else:
                ia, ib = time_order[seen[0]], time_order[seen[1]]
                source = 0 if times[ia] < times[ib] or (times[ia] == times[ib] and ia < ib) else 1
            other = 1 - source
            i = time_order[seen[source]]
            while left[other] < seen[other] and times[time_order[left[other]]] < times[i] - delta:
                j = time_order[left[other]]
                if not sparse:
                    p, side = ranks[j] + 1, int(sides[j] == -1)
                    while p <= sizes[other]:
                        tree[p, other, side] -= 1
                        p += p & -p
                left[other] += 1
            x = values[i]
            matches[0], matches[1] = 0, 0
            if sparse:
                for position in range(left[other], seen[other]):
                    j = time_order[position]
                    if _relation_scale_match(x, values[j], from_scale):
                        matches[int(sides[j] == -1)] += 1
            else:
                lo, hi = 0, sizes[other]
                while lo < hi:
                    mid = (lo + hi) // 2
                    v = values[value_order[bounds[other] + mid]]
                    inside = _relation_scale_match(x, v, from_scale)
                    if v < x and not inside:
                        lo = mid + 1
                    else:
                        hi = mid
                lower = lo
                lo, hi = lower, sizes[other]
                while lo < hi:
                    mid = (lo + hi) // 2
                    v = values[value_order[bounds[other] + mid]]
                    inside = _relation_scale_match(x, v, from_scale)
                    if v > x and not inside:
                        hi = mid
                    else:
                        lo = mid + 1
                for side in range(2):
                    p = lo
                    while p:
                        matches[side] += tree[p, other, side]
                        p -= p & -p
                    p = lower
                    while p:
                        matches[side] -= tree[p, other, side]
                        p -= p & -p
            own_side = int(sides[i] == -1)
            for side in range(2):
                count = matches[side]
                if count == 0:
                    continue
                d = side if side == own_side else 2
                row = integers[pair, d]
                if anchor[d] < 0 or times[i] - anchor[d] > delta:
                    if row[1]:
                        gap = float(times[i] - anchor[d])
                        deviation = gap - gap_mean[d]
                        gap_mean[d] += deviation / row[1]
                        gap_m2[d] += deviation * (gap - gap_mean[d])
                    anchor[d] = times[i]
                    row[1] += 1
                    mass[d] = 0
                    masks[d] |= 1 << (times[i] // minute_units)
                row[0] += count
                mass[d] += count
                row[3] = max(row[3], mass[d])
            if not sparse:
                p = ranks[i] + 1
                while p <= sizes[source]:
                    tree[p, source, own_side] += 1
                    p += p & -p
            seen[source] += 1
        for d in range(3):
            row = integers[pair, d]
            for minute in range(5):
                row[2] += (masks[d] >> minute) & 1
            row[4] = int(row[1] >= 2 and row[2] >= 2)
            if row[1] >= 2:
                floating[pair, d, 0] = gap_mean[d]
                floating[pair, d, 1] = np.sqrt(max(0., gap_m2[d] / (row[1] - 1)))
                if gap_mean[d] > 0:
                    floating[pair, d, 2] = floating[pair, d, 1] / gap_mean[d]
    return integers, floating, eligibility


@njit(cache=True, nogil=True)
def _relation_scale_match(a, b, continuous):
    if not continuous:
        return a == b
    return _within_scale_relation(a, b, 500)


# Imported after the public declarations to avoid the contract/reducer import cycle.
from .c33_continuous_accel import within_scale as _within_scale_relation


@njit(cache=True, nogil=True)
def group_gap_entries(relation_count, entries):
    """按块内关系行号归组，保留每个关系的原始间隔次序。"""
    counts = np.zeros(relation_count, dtype=np.int64)
    for row in range(len(entries)):
        counts[entries[row, 0]] += 1
    identifiers = np.flatnonzero(counts)
    offsets = np.empty(len(identifiers) + 1, dtype=np.int32)
    offsets[0] = 0
    positions = np.zeros(relation_count, dtype=np.int64)
    for row in range(len(identifiers)):
        key = identifiers[row]
        positions[key] = offsets[row]
        offsets[row + 1] = offsets[row] + counts[key]
    gaps, numbers = np.empty(len(entries), dtype=np.int64), np.empty(len(entries), dtype=np.int64)
    for row in range(len(entries)):
        key = entries[row, 0]
        position = positions[key]
        gaps[position], numbers[position] = entries[row, 1], entries[row, 2]
        positions[key] += 1
    return identifiers, offsets, gaps, numbers


def expand_gap_entries(keys, entries):
    """仅为枚举参考和内存结果展开关系身份。"""
    return np.column_stack((keys[entries[:, 0]], entries[:, 1:]))


def amount_coordinates(frame):
    return np.column_stack([frame[name].to_numpy(float) if name in frame else np.full(len(frame), np.nan)
                            for name in ('amount_limit', 'amount_mid')])


@njit(inline='always')
def record_anchor_amounts(profile, amounts, a, b):
    for coordinate in range(2):
        x, y = amounts[a, coordinate], amounts[b, coordinate]
        if np.isfinite(x) and np.isfinite(y) and x > 0 and y > 0:
            ratio = x / y
            start = 3 * coordinate
            profile[start] = min(profile[start], ratio)
            profile[start + 1] = max(profile[start + 1], ratio)
            profile[start + 2] += 1


def anchor_profile_columns(profiles):
    return {name: profiles[:, index].astype(np.int64) if index % 3 == 2 else
            np.where(profiles[:, index // 3 * 3 + 2] > 0, profiles[:, index], np.nan)
            for index, name in enumerate(ANCHOR_AMOUNT_COLUMNS)}
