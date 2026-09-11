"""以精确矩形计数保留完整配对窗口的各级审计数量。"""
from functools import lru_cache
import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


def _orthogonal_counts(time_codes, lower, upper, left, right, query_order, time_count):
    count = len(left)
    tree = np.zeros(time_count + 1, dtype=np.int64)
    result = np.zeros(count, dtype=np.int64)
    cursor = 0
    for query in query_order:
        position = query if query < count else query - count
        stop = left[position] if query < count else right[position]
        while cursor < stop:
            cell = time_codes[cursor] + 1
            while cell < len(tree):
                tree[cell] += 1
                cell += cell & -cell
            cursor += 1
        high = low = 0
        cell = upper[position]
        while cell:
            high += tree[cell]
            cell -= cell & -cell
        cell = lower[position]
        while cell:
            low += tree[cell]
            cell -= cell & -cell
        result[position] += (high - low) * (-1 if query < count else 1)
    return result


_orthogonal_counts = njit(cache=True, nogil=True)(_orthogonal_counts) if njit else _orthogonal_counts


@lru_cache(maxsize=1)
def prepare_pair_count_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    _orthogonal_counts.compile((integer,) * 6 + (types.int64,))
    _orthogonal_counts.disable_compile()


def _range_counts(positions, times, queries, left, right, lower, upper):
    if not len(positions) or not len(queries):
        return np.zeros(len(queries), dtype=np.int64)
    points = times[positions]
    begin = np.searchsorted(positions, left[queries]).astype(np.int64)
    stop = np.searchsorted(positions, right[queries]).astype(np.int64)
    begin = np.minimum(begin, stop)
    if np.all(points[1:] >= points[:-1]):
        first = np.searchsorted(points, lower[queries], side="left")
        last = np.searchsorted(points, upper[queries], side="right")
        return np.maximum(np.minimum(stop, last) - np.maximum(begin, first), 0)
    axis, codes = np.unique(points, return_inverse=True)
    first = np.searchsorted(axis, lower[queries], side="left").astype(np.int64)
    last = np.searchsorted(axis, upper[queries], side="right").astype(np.int64)
    first = np.minimum(first, last)
    order = np.argsort(np.r_[begin, stop], kind="stable").astype(np.int64)
    return _orthogonal_counts(codes.astype(np.int64, copy=False), first, last,
        begin, stop, order, len(axis))


def complete_enumeration_counts(orders, cancels, order_segments, cancel_segments,
        grouped_index, wall_limit_ns, event_radius):
    """Return raw/basic/segment/missing counts, or use the general enumerator."""
    if njit is None or not len(orders) or not len(cancels):
        return None
    if np.any(orders.submit_seq[1:] < orders.submit_seq[:-1]):
        return None
    if len(np.unique(orders.order_id)) != len(orders):
        return None
    if np.any(order_segments != order_segments.astype(np.int32)):
        return None
    minimum, maximum = np.iinfo(np.int64).min, np.iinfo(np.int64).max
    wall = int(wall_limit_ns)
    if (wall < 0 or int(cancels.cancel_ts_ns.min()) - wall < minimum
            or int(cancels.cancel_ts_ns.max()) + wall > maximum):
        return None
    if event_radius is not None and (int(cancels.cancel_seq.min()) - event_radius < minimum
            or int(cancels.cancel_seq.max()) + event_radius > maximum):
        return None
    if len(grouped_index.groups) > 64:
        return None
    size = len(cancels)
    queries = np.arange(size, dtype=np.int64)
    lower, upper = cancels.cancel_ts_ns - wall, cancels.cancel_ts_ns + wall
    if event_radius is None:
        left, right = np.zeros(size, dtype=np.int64), np.full(size, len(orders), dtype=np.int64)
    else:
        left = np.searchsorted(orders.submit_seq, cancels.cancel_seq - event_radius, side="left")
        right = np.searchsorted(orders.submit_seq, cancels.cancel_seq + event_radius, side="right")
    raw = _range_counts(np.arange(len(orders), dtype=np.int64), orders.submit_ts_ns,
        queries, left, right, lower, upper)
    old = cancels.cancel_old_position
    basic_left = np.maximum(left, np.searchsorted(orders.submit_seq, orders.submit_seq[old], side="right"))
    basic_lower = np.maximum(lower, orders.submit_ts_ns[old])
    old_side = orders.side_code[old]
    basic, missing, matching = (np.zeros(size, dtype=np.int64) for _ in range(3))
    for side in np.unique(old_side):
        if side == 0:
            continue
        selected = np.flatnonzero(old_side == side)
        positions = np.flatnonzero(orders.side_code == side)
        basic[selected] = _range_counts(positions, orders.submit_ts_ns, selected,
            basic_left, right, basic_lower, upper)
        selected = selected[cancel_segments[selected] >= 0]
        positions = positions[order_segments[positions] < 0]
        missing[selected] = _range_counts(positions, orders.submit_ts_ns, selected,
            basic_left, right, basic_lower, upper)
    for (side, segment), group in grouped_index.groups.items():
        selected = np.flatnonzero((old_side == side) & (cancel_segments == segment))
        matching[selected] = _range_counts(group.canonical_positions, orders.submit_ts_ns,
            selected, basic_left, right, basic_lower, upper)
    missing[cancel_segments < 0] = basic[cancel_segments < 0]
    result = np.vstack((raw, raw - basic, basic - missing - matching, missing))
    if np.any(result < 0):
        raise RuntimeError("complete pair window audit has negative partition counts")
    return result
