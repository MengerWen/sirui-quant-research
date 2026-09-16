"""Single-sided BBO responses reduced after the response transformation."""

from dataclasses import dataclass
from functools import lru_cache
import time

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:
    njit = None

from .formal_structural_calibration import (
    _ragged_window_pairs, _global_positive_matching_pairs, unique_matching_edge_positions,
    _solve_matching_codes, _DENSE_MATCHING_MAX_NODES,
)
from .formal_bbo_response_features import _linear_features as _linear_response_features

_EVENT_GROUP_MIN_CANDIDATES = 65536
_INDEXED_MIN_CANDIDATES = 1000000
_INDEXED_MIN_DENSITY = 16


def _first_action_per_order_impl(action_ts, action_seq, cancel, positions, codes, count):
    selected = np.full(count, -1, dtype=np.int64)
    for offset in range(len(positions)):
        position, code = positions[offset], codes[offset]
        previous = selected[code]
        if previous < 0 or (action_ts[position], action_seq[position], cancel[position]) < (
                action_ts[previous], action_seq[previous], cancel[previous]):
            selected[code] = position
    return selected


_first_action_kernel = njit(cache=True, nogil=True)(_first_action_per_order_impl) if njit else _first_action_per_order_impl


def _first_action_per_order(data, positions, codes, count):
    return _first_action_kernel(data[3], data[4], data[5], positions, codes, count)


@lru_cache(maxsize=1)
def prepare_bbo_node_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    narrow = types.Array(types.int32, 1, "A", readonly=True)
    for sequence in (narrow, integer):
        for cancel in (narrow, integer):
            _first_action_kernel.compile((integer, sequence, cancel, integer, integer, types.int64))
    _first_action_kernel.disable_compile()


def _complete_graph_node_codes(data, positions, ts, seq):
    """Recover the contractual node axes by sorting unique nodes, not edges."""
    event_codes, events = pd.factorize(data[0][positions], sort=False)
    event_order = np.lexsort((seq[events], ts[events]))
    ordered_events = events[event_order]
    if len(events) > 1 and np.any((ts[ordered_events[1:]] == ts[ordered_events[:-1]])
            & (seq[ordered_events[1:]] == seq[ordered_events[:-1]])):
        return None
    event_rank = np.empty(len(events), dtype=np.int64)
    event_rank[event_order] = np.arange(len(events))
    order_codes, orders = pd.factorize(data[2][positions], sort=False)
    first = _first_action_per_order(data, positions, order_codes, len(orders))
    order_priority = np.lexsort((data[2][first], data[5][first], data[4][first], data[3][first]))
    order_rank = np.empty(len(orders), dtype=np.int64)
    order_rank[order_priority] = np.arange(len(orders))
    return event_rank[event_codes], order_rank[order_codes]


def _positive_numeric_pairs(left, right, values, penalty, *, dense=False):
    adjusted = values - float(penalty)
    valid = np.isfinite(adjusted) & (adjusted > 0.)
    if not valid.any():
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    if dense and valid.all():
        # 完整图的节点轴已经连续编码，所有边仍有效时其排序重编码为恒等映射。
        left_ids = np.arange(int(left.max()) + 1, dtype=np.int64)
        right_ids = np.arange(int(right.max()) + 1, dtype=np.int64)
        rows, columns = left, right
    else:
        left_ids, rows = np.unique(left[valid], return_inverse=True)
        right_ids, columns = np.unique(right[valid], return_inverse=True)
    if max(len(left_ids), len(right_ids)) <= _DENSE_MATCHING_MAX_NODES:
        # Small graphs keep the existing dense objective and tie handling.
        graph = pd.DataFrame(dict(_left=left, _right=right, edge_score=values))
        graph.attrs["unique_pairs"] = True
        matched = _global_positive_matching_pairs(graph, left="_left", right="_right", value="edge_score", penalty=penalty)
        return matched["_left"].to_numpy(dtype=np.int64), matched["_right"].to_numpy(dtype=np.int64)
    selected_rows, selected_columns = _solve_matching_codes(rows, columns, adjusted[valid],
        left_count=len(left_ids), right_count=len(right_ids))
    actual = (selected_rows < len(left_ids)) & (selected_columns < len(right_ids))
    return left_ids[selected_rows[actual]], right_ids[selected_columns[actual]]


@dataclass(frozen=True)
class BboMatchingResult:
    matches: pd.DataFrame
    best_positive: np.ndarray
    telemetry: dict


def _number(frame, name):
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def _ns(values):
    return pd.to_datetime(values, errors="coerce").to_numpy(dtype="datetime64[ns]").astype(np.int64)


def _product_ranges_impl(values, offsets, groups, kernels, penalty):
    positive = rejected = 0
    starts = offsets[groups + 1].copy()
    stops = starts.copy()
    for i in range(len(groups)):
        kernel = kernels[i]
        if not np.isfinite(kernel) or kernel <= 0:
            continue
        start, stop = offsets[groups[i]], offsets[groups[i] + 1]
        low, high = start, stop
        while low < high:
            mid = (low + high) // 2
            if kernel * values[mid] <= 0.0:
                low = mid + 1
            else:
                high = mid
        first_positive = low
        positive += stop - first_positive
        low, high = first_positive, stop
        while low < high:
            mid = (low + high) // 2
            if kernel * values[mid] <= penalty:
                low = mid + 1
            else:
                high = mid
        rejected += low - first_positive
        starts[i] = low
    return positive, rejected, starts, stops


_product_ranges = njit(cache=True)(_product_ranges_impl) if njit else _product_ranges_impl


def _product_counts(values, offsets, groups, kernels, penalty):
    return _product_ranges(values, offsets, groups, kernels, penalty)[:2]


def _ranges_have_monotone_kernels(starts, stops, events, kernels, groups, priority):
    selected = np.flatnonzero(stops > starts)
    order = selected[np.lexsort((priority[groups[selected]], events[selected]))]
    same_event = events[order[1:]] == events[order[:-1]]
    return not np.any(same_event & (kernels[order[1:]] > kernels[order[:-1]]))


def _eligible_response_pairs_impl(edge, event, bid_changed, bid, ask, ts, seq, own,
                                  buy, old_price, submit_seq, submit_ts, terminal_ts, terminal_seq, action_seq):
    eligible = np.zeros(len(edge), dtype=np.bool_)
    for i in range(len(edge)):
        group, position = edge[i], event[i]
        if ((bid_changed[position] == buy[group]) == own
            and (old_price[group] < ask[position] if buy[group] else old_price[group] > bid[position])
            and submit_seq[group] < seq[position] and seq[position] < action_seq[group]
            and submit_ts[group] < ts[position] and ts[position] <= terminal_ts[group]
            and (not np.isfinite(terminal_seq[group]) or seq[position] <= terminal_seq[group])):
            eligible[i] = True
    return eligible


def _update_response_best_impl(best, buy, edge, event, response):
    for i in range(len(response)):
        value = response[i]
        if np.isfinite(value) and value > 0.:
            side = 0 if buy[edge[i]] else 1
            if value > best[side, event[i]]:
                best[side, event[i]] = value


_eligible_response_pairs = njit(cache=True, nogil=True)(_eligible_response_pairs_impl) if njit else _eligible_response_pairs_impl
_update_response_best = njit(cache=True, nogil=True)(_update_response_best_impl) if njit else _update_response_best_impl


def _edge_winner_positions_impl(side, event, replacement, score, event_ts, event_seq,
                                action_ts, action_seq, cancel):
    winners = {}
    for i in range(len(event)):
        key = (int(side[i]), int(event[i]), int(replacement[i]))
        if key not in winners:
            winners[key] = i
            continue
        previous = winners[key]
        if (
            -score[i], event_ts[i], event_seq[i], action_ts[i], action_seq[i], cancel[i]
        ) < (
            -score[previous], event_ts[previous], event_seq[previous],
            action_ts[previous], action_seq[previous], cancel[previous]
        ):
            winners[key] = i
    result = np.empty(len(winners), dtype=np.int64)
    for i, value in enumerate(winners.values()):
        result[i] = value
    return result


_edge_winner_positions = njit(cache=True)(_edge_winner_positions_impl) if njit else _edge_winner_positions_impl


def _dense_edge_winner_positions_impl(codes, count, score, event_ts, event_seq, action_ts, action_seq, cancel,
                                     event_positions, action_positions, cancel_positions):
    winners = np.full(count, -1, dtype=np.int64)
    for i in range(len(codes)):
        code = codes[i]
        previous = winners[code]
        if previous < 0:
            winners[code] = i
            continue
        event = i if event_positions is None else event_positions[i]
        action = i if action_positions is None else action_positions[i]
        source = i if cancel_positions is None else cancel_positions[i]
        previous_event = previous if event_positions is None else event_positions[previous]
        previous_action = previous if action_positions is None else action_positions[previous]
        previous_source = previous if cancel_positions is None else cancel_positions[previous]
        if (-score[i], event_ts[event], event_seq[event], action_ts[action], action_seq[action], cancel[source]) < (
            -score[previous], event_ts[previous_event], event_seq[previous_event], action_ts[previous_action],
            action_seq[previous_action], cancel[previous_source]):
            winners[code] = i
    return winners


_dense_edge_winner_positions = njit(cache=True)(_dense_edge_winner_positions_impl) if njit else _dense_edge_winner_positions_impl


def _edge_slot(event, side, replacement, mask):
    # 订单 ID 常连续；先混合高低位，避免线性探测将整段 ID 堆在相邻桶中。
    value = ((replacement & 0xffffffff) ^ (replacement >> 32)
        ^ (event * 2654435761) ^ (side * 2246822519)) & 0xffffffff
    value = ((value ^ (value >> 16)) * 0x85ebca6b) & 0xffffffff
    value = ((value ^ (value >> 13)) * 0xc2b2ae35) & 0xffffffff
    return (value ^ (value >> 16)) & mask


_edge_slot = njit(cache=True, inline="always")(_edge_slot) if njit else _edge_slot


def _edge_value(data, column, row):
    if data.shape[0] == 9:
        return data[column, row]
    if column == 3:
        return data[0, row]
    if column == 6:
        return data[1, row]
    if column == 8:
        return data[2, row]
    physical = 3 if column in (0, 1) else 4 if column in (2, 5) else 5
    word = data[physical, row]
    if column in (1, 5, 7):
        return word >> 32
    value = word & 0xffffffff
    return value if value < 0x80000000 else value - 0x100000000


def _pack_edge_integers(low, high):
    return (np.int64(low) & 0xffffffff) | (np.int64(high) << np.int64(32))


def _write_edge(data, row, event, side, replacement, action_ts, action_seq, cancel, new_ts, new_seq, ordinal):
    if data.shape[0] == 6:
        data[0, row], data[1, row], data[2, row] = action_ts, new_ts, ordinal
        data[3, row] = _pack_edge_integers(event, side)
        data[4, row] = _pack_edge_integers(replacement, cancel)
        data[5, row] = _pack_edge_integers(action_seq, new_seq)
    else:
        data[0, row], data[1, row], data[2, row] = event, side, replacement
        data[3, row], data[4, row], data[5, row] = action_ts, action_seq, cancel
        data[6, row], data[7, row], data[8, row] = new_ts, new_seq, ordinal


if njit:
    _edge_value = njit(cache=True, inline="always")(_edge_value)
    _pack_edge_integers = njit(cache=True, inline="always")(_pack_edge_integers)
    _write_edge = njit(cache=True, inline="always")(_write_edge)


def _rehash_edges_impl(slots, data, count):
    mask = len(slots) - 1
    for row in range(count):
        slot = _edge_slot(_edge_value(data, 0, row), _edge_value(data, 1, row), _edge_value(data, 2, row), mask)
        while slots[slot] >= 0:
            slot = (slot + 1) & mask
        slots[slot] = row


def _put_edge_impl(slots, data, scores, count, event, side, replacement, score,
        action_ts, action_seq, cancel, new_ts, new_seq, ordinal):
    mask = len(slots) - 1
    slot = _edge_slot(event, side, replacement, mask)
    row = slots[slot]
    while row >= 0 and (_edge_value(data, 0, row) != event or _edge_value(data, 1, row) != side
                        or _edge_value(data, 2, row) != replacement):
        slot = (slot + 1) & mask
        row = slots[slot]
    if row < 0:
        row = count
        count += 1
        slots[slot] = row
    elif score < scores[row] or (score == scores[row] and (action_ts, action_seq, cancel) >= (
            _edge_value(data, 3, row), _edge_value(data, 4, row), _edge_value(data, 5, row))):
        return count
    scores[row] = score
    _write_edge(data, row, event, side, replacement, action_ts, action_seq, cancel, new_ts, new_seq, ordinal)
    return count


_put_edge = njit(cache=True, inline="always")(_put_edge_impl) if njit else _put_edge_impl


def _accumulate_edges_impl(slots, data, scores, count, event, side, replacement, score,
                           action_ts, action_seq, cancel, new_ts, new_seq, source_offset):
    for i in range(len(event)):
        count = _put_edge(slots, data, scores, count, event[i], side[i], replacement[i], score[i],
            action_ts[i], action_seq[i], cancel[i], new_ts[i], new_seq[i], source_offset+i)
    return count


def _accumulate_ranges_impl(slots, data, scores, count, starts, stops, events, kernels,
        values, sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        candidate, amplitude, limit, source_offset):
    consumed = 0
    while candidate < len(starts) and consumed < limit:
        if amplitude >= stops[candidate]:
            candidate += 1
            if candidate < len(starts):
                amplitude = starts[candidate]
            continue
        event, kernel = events[candidate], kernels[candidate]
        stop = min(stops[candidate], amplitude + limit - consumed)
        ordinal_offset = source_offset + consumed - amplitude
        consumed += stop - amplitude
        while amplitude < stop:
            original = sources[amplitude]
            source = positions[original]
            count = _put_edge(slots, data, scores, count, event, 0 if buy[original] else 1,
                new_id[source], kernel*values[amplitude], action_ts[original], action_seq[original],
                old_id[source], new_ts[original], new_seq[original], ordinal_offset+amplitude)
            amplitude += 1
    return count, candidate, amplitude, consumed


_rehash_edges = njit(cache=True, nogil=True)(_rehash_edges_impl) if njit else _rehash_edges_impl
_accumulate_edges = njit(cache=True, nogil=True)(_accumulate_edges_impl) if njit else _accumulate_edges_impl
_accumulate_ranges = njit(cache=True, nogil=True)(_accumulate_ranges_impl) if njit else _accumulate_ranges_impl


def _flush_event_edges_impl(slots, data, scores, count, event, local, local_scores, ordinals,
        touched, used, present, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq):
    for i in range(used):
        row = touched[i]
        original = local[row]
        source = positions[original]
        count = _put_edge(slots, data, scores, count, event, 0 if buy[original] else 1, new_id[source],
            local_scores[row], action_ts[original], action_seq[original], old_id[source], new_ts[original],
            new_seq[original], ordinals[row])
        present[row] = False
    return count


_flush_event_edges = njit(cache=True, inline="always")(_flush_event_edges_impl) if njit else _flush_event_edges_impl


def _accumulate_event_ranges_impl(slots, data, scores, count, starts, stops, events, kernels,
        values, sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        row_codes, order, offsets, local, local_scores, ordinals, touched, present,
        candidate, amplitude, limit, source_offset, current_event, used):
    consumed = 0
    while candidate < len(order) and consumed < limit:
        original_candidate = order[candidate]
        if amplitude >= stops[original_candidate]:
            candidate += 1
            if candidate < len(order):
                amplitude = starts[order[candidate]]
            continue
        event = events[original_candidate]
        if event != current_event:
            count = _flush_event_edges(slots, data, scores, count, current_event, local, local_scores, ordinals,
                touched, used, present, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq)
            used = 0
            current_event = event
        kernel = kernels[original_candidate]
        stop = min(stops[original_candidate], amplitude + limit - consumed)
        ordinal_offset = source_offset + offsets[original_candidate] - starts[original_candidate]
        consumed += stop - amplitude
        while amplitude < stop:
            row = row_codes[amplitude]
            score = kernel * values[amplitude]
            wins = not present[row] or score > local_scores[row]
            if not wins and score == local_scores[row]:
                original = sources[amplitude]
                previous = local[row]
                wins = (action_ts[original], action_seq[original], old_id[positions[original]]) < (
                    action_ts[previous], action_seq[previous], old_id[positions[previous]])
            if wins:
                if not present[row]:
                    present[row] = True
                    touched[used] = row
                    used += 1
                local_scores[row] = score
                local[row] = sources[amplitude]
                ordinals[row] = ordinal_offset + amplitude
            amplitude += 1
    return count, candidate, amplitude, consumed, current_event, used


_accumulate_event_ranges = njit(cache=True, nogil=True)(_accumulate_event_ranges_impl) if njit else _accumulate_event_ranges_impl


def _accumulate_indexed_edges_impl(slots, data, scores, count, event, winners, values, ordinals,
        sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq):
    for row in range(len(winners)):
        amplitude = winners[row]
        if amplitude < 0:
            continue
        original = sources[amplitude]
        source = positions[original]
        count = _put_edge(slots, data, scores, count, event, 0 if buy[original] else 1, new_id[source],
            values[row], action_ts[original], action_seq[original], old_id[source],
            new_ts[original], new_seq[original], ordinals[row])
    return count


_accumulate_indexed_edges = njit(cache=True, nogil=True)(_accumulate_indexed_edges_impl) if njit else _accumulate_indexed_edges_impl


class BboEdgeAccumulator:
    """逐批保留完整图的唯一边，使用原始整数键核对哈希碰撞。"""

    def __init__(self):
        self.count = 0
        self.source_count = 0
        self._set_storage(np.empty((6, 0), dtype=np.int64))
        self.scores = np.empty(0, dtype=np.float64)
        self.slots = np.full(16, -1, dtype=np.int32)
        self._event_workspace = None
        self._width_prepared = None
        self.indexed_candidates_evaluated = 0
        self.indexed_nodes_visited = 0

    def append(self, event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq):
        self._ensure_width((event, side, replacement, action_ts, action_seq, cancel, new_ts, new_seq, ()))
        self._reserve(len(event))
        self.count = _accumulate_edges(self.slots, self._storage, self.scores, self.count,
            event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq, self.source_count)
        self.source_count += len(event)

    def _set_storage(self, data):
        # 时间及来源序号保留 int64；其余六列两两装入一个连续 int64 缓冲区。
        # int32 视图只还原整数位模式，参与匹配的分数始终保持 float64。
        self._storage = data
        if data.shape[0] == 9:
            self._columns = tuple(data[index] for index in range(9))
        else:
            low = 0 if np.little_endian else 1
            halves = {index: data[index].view(np.int32) for index in (3, 4, 5)}
            self._columns = (halves[3][low::2], halves[3][1-low::2], halves[4][low::2],
                data[0], halves[5][low::2], halves[4][1-low::2], data[1], halves[5][1-low::2], data[2])

    @property
    def data(self):
        return self._storage if self._storage.shape[0] == 9 else np.asarray(self._columns, dtype=np.int64)

    @data.setter
    def data(self, values):
        self._set_storage(np.asarray(values, dtype=np.int64))

    def _ensure_width(self, columns):
        # 任何键或序号超出 int32 时，完整图整体拓宽，保留已写入的所有边。
        if self._storage.shape[0] == 9:
            return
        bounds = np.iinfo(np.int32)
        for index in (0, 1, 2, 4, 5, 7):
            values = columns[index]
            if len(values) and getattr(values, "dtype", None) != np.dtype(np.int32) and (
                    values.min() < bounds.min or values.max() > bounds.max):
                data = np.empty((9, len(self.scores)), dtype=np.int64)
                for target, source in zip(data, self._columns):
                    target[:self.count] = source[:self.count]
                self._set_storage(data)
                return

    def _prepare_ranges(self, events, prepared):
        self._ensure_width((events, (), (), (), (), (), (), (), ()))
        if prepared is not self._width_prepared:
            self._ensure_width(((), (), prepared["new_id"], prepared["action_ts"],
                prepared["action_seq"], prepared["old_id"], prepared["new_ts"], prepared["new_seq"], ()))
            self._width_prepared = prepared

    def clear_batch(self):
        self._width_prepared = None

    def _reserve_data(self, needed):
        if needed > len(self.scores):
            capacity = max(16, len(self.scores) * 2, needed)
            data = np.empty((self._storage.shape[0], capacity), dtype=np.int64)
            scores = np.empty(capacity, dtype=np.float64)
            data[:, :self.count] = self._storage[:, :self.count]
            scores[:self.count] = self.scores[:self.count]
            self._set_storage(data)
            self.scores = scores

    def _reserve(self, incoming):
        needed = self.count + incoming
        self._reserve_data(needed)
        if needed * 2 > len(self.slots):
            capacity = 1 << (max(16, needed * 2) - 1).bit_length()
            dtype = np.int32 if needed <= np.iinfo(np.int32).max else np.int64
            self.slots = np.full(capacity, -1, dtype=dtype)
            _rehash_edges(self.slots, self._storage, self.count)

    def append_ranges(self, starts, stops, events, kernels, values, sources, prepared, *, block_size=250000):
        """Traverse every ragged candidate directly into the complete unique graph."""
        self._prepare_ranges(events, prepared)
        if block_size <= 0 or np.any(stops < starts):
            raise ValueError("invalid BBO candidate ranges or block size")
        remaining = int(np.sum(stops-starts, dtype=np.int64))
        candidate, amplitude = 0, int(starts[0]) if len(starts) else 0
        arrays = tuple(prepared[name] for name in (
            "positions", "buy", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        while remaining:
            limit = min(block_size, remaining)
            self._reserve(limit)
            self.count, candidate, amplitude, consumed = _accumulate_ranges(
                self.slots, self._storage, self.scores, self.count, starts, stops, events, kernels,
                values, sources, *arrays, candidate, amplitude, limit, self.source_count)
            if consumed != limit:
                raise RuntimeError("BBO range traversal did not cover its declared candidates")
            self.source_count += consumed
            remaining -= consumed

    def append_event_ranges(self, starts, stops, events, kernels, values, sources, prepared, *,
            block_size=250000, replacement_encoding=None, amplitude_encoding=None):
        """先归并同一事件内的重复边，再交给原全图累加器；保持来源序号。"""
        self._prepare_ranges(events, prepared)
        if block_size <= 0 or np.any(stops < starts):
            raise ValueError("invalid BBO candidate ranges or block size")
        lengths = stops - starts
        remaining = int(np.sum(lengths, dtype=np.int64))
        if not remaining:
            return
        offsets = np.empty(len(starts), dtype=np.int64)
        offsets[0] = 0
        np.cumsum(lengths[:-1], out=offsets[1:])
        order = np.argsort(events, kind="stable")
        # 幅度行直接寻址事件工作区；未获胜的候选无需读取原始订单投影。
        if amplitude_encoding is None:
            new_codes, unique = (pd.factorize(prepared["new_id"], sort=False)
                if replacement_encoding is None else replacement_encoding)
            capacity = 2 * len(unique)
            row_codes = (new_codes[prepared["positions"][sources]] * 2
                + (~prepared["buy"][sources]).astype(np.int64))
        else:
            row_codes, capacity = amplitude_encoding
        if self._event_workspace is None or len(self._event_workspace[-1]) < capacity:
            self._event_workspace = (np.empty(capacity, dtype=np.int64),
                np.empty(capacity, dtype=np.float64), np.empty(capacity, dtype=np.int64), np.empty(capacity, dtype=np.int64),
                np.zeros(capacity, dtype=np.bool_))
        local, local_scores, ordinals, touched, present = self._event_workspace
        arrays = tuple(prepared[name] for name in (
            "positions", "buy", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        candidate, amplitude = 0, int(starts[order[0]])
        total = remaining
        current_event, used = -1, 0
        while remaining:
            limit = min(block_size, remaining)
            # 当前事件的唯一边跨块保留；预留其全部待归并边及本块最大新增量。
            self._reserve(limit + used)
            self.count, candidate, amplitude, consumed, current_event, used = _accumulate_event_ranges(
                self.slots, self._storage, self.scores, self.count, starts, stops, events, kernels,
                values, sources, *arrays, row_codes, order, offsets, local, local_scores, ordinals, touched, present,
                candidate, amplitude, limit, self.source_count, current_event, used)
            if consumed != limit:
                raise RuntimeError("BBO event traversal did not cover its declared candidates")
            remaining -= consumed
        self.count = _flush_event_edges(self.slots, self._storage, self.scores, self.count, current_event,
            local, local_scores, ordinals, touched, used, present, *arrays)
        self.source_count += total

    def append_indexed_event_ranges(self, starts, stops, events, kernels, groups, index, prepared, penalty):
        self._prepare_ranges(events, prepared)
        lengths = stops - starts
        if np.any(lengths < 0):
            raise ValueError("invalid BBO candidate ranges")
        total = int(lengths.sum())
        if not total:
            return
        offsets = np.r_[0, np.cumsum(lengths[:-1])].astype(np.int64)
        active_ranges = np.flatnonzero(lengths > 0)
        order = active_ranges[np.lexsort((groups[active_ranges], events[active_ranges]))]
        if len(order) > 1 and np.any((events[order[1:]] == events[order[:-1]])
                & (groups[order[1:]] == groups[order[:-1]])):
            raise ValueError("indexed BBO ranges require unique nonempty event/action groups")
        boundaries = np.r_[0, np.flatnonzero(events[order[1:]] != events[order[:-1]]) + 1, len(order)]
        group_kernels = np.zeros(len(index.priority), dtype=np.float64)
        group_bases = np.empty(len(index.priority), dtype=np.int64)
        maxima = np.empty((int(index.logs[-1]) + 1, len(group_kernels)), dtype=np.float64)
        arrays = tuple(prepared[name] for name in (
            "positions", "buy", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        for start, stop in zip(boundaries[:-1], boundaries[1:]):
            candidates = order[start:stop]
            active = groups[candidates]
            group_kernels[active] = kernels[candidates]
            group_bases[active] = self.source_count + offsets[candidates] - starts[candidates]
            winners, scores, ordinals, visits, evaluated = index.query(group_kernels, group_bases, penalty, maxima=maxima, compact=True)
            self._reserve(int(np.count_nonzero(winners >= 0)))
            self.count = _accumulate_indexed_edges(self.slots, self._storage, self.scores, self.count,
                events[candidates[0]], winners, scores, ordinals, index.sources, *arrays)
            self.indexed_nodes_visited += visits
            self.indexed_candidates_evaluated += evaluated
            group_kernels[active] = 0.0
        self.source_count += total

    def frame(self, ts, seq):
        order = np.argsort(self._columns[8][:self.count], kind="stable")
        d = tuple(column[order].astype(np.int64, copy=False) for column in self._columns)
        return pd.DataFrame(dict(event_id=d[0], side=np.where(d[1] == 0, "B", "S"),
            episode_end_ts=ts[d[0]], episode_end_seq=seq[d[0]], action_ts=d[3], action_seq=d[4],
            cancel_order_id=d[5], replacement_order_id=d[2], replacement_submit_ts=d[6],
            replacement_submit_seq=d[7], edge_score=self.scores[order]))

    def match(self, ts, seq, penalty, *, accelerated=True):
        """Rank the complete graph on numeric columns and expand matched rows only."""
        d = tuple(column[:self.count] for column in self._columns)
        scores = self.scores[:self.count]
        selections = []
        for side in (0, 1):
            positions = np.flatnonzero(d[1] == side)
            if not len(positions):
                continue
            codes = (_complete_graph_node_codes(d, positions, ts, seq)
                if accelerated and njit is not None and len(positions) >= 65536 else None)
            if codes is None:
                # Stable edge ordering also handles distinct events with equal
                # timestamp and sequence fields in external inputs.
                order = np.lexsort((d[8][positions], -scores[positions], d[2][positions],
                    d[5][positions], d[4][positions], d[3][positions], seq[d[0][positions]], ts[d[0][positions]]))
                positions = positions[order]
                left = pd.factorize(d[0][positions], sort=False)[0]
                action_order = np.lexsort((d[2][positions], d[5][positions], d[4][positions], d[3][positions]))
                right = np.empty(len(positions), dtype=np.int64)
                right[action_order] = pd.factorize(d[2][positions[action_order]], sort=False)[0]
                graph = pd.DataFrame(dict(_left=left, _right=right, edge_score=scores[positions]))
                graph.attrs["unique_pairs"] = True
                matched = _global_positive_matching_pairs(graph, left="_left", right="_right", value="edge_score", penalty=penalty)
                matched_left, matched_right = matched["_left"].to_numpy(dtype=np.int64), matched["_right"].to_numpy(dtype=np.int64)
            else:
                left, right = codes
                matched_left, matched_right = _positive_numeric_pairs(left, right, scores[positions], penalty, dense=True)
            selected = unique_matching_edge_positions(left, right, matched_left,
                matched_right, left_count=int(left.max())+1)
            winners = positions[selected]
            order = np.lexsort((right[selected], d[7][winners], d[6][winners],
                seq[d[0][winners]], ts[d[0][winners]]))
            selections.append(winners[order])
        order = np.concatenate(selections) if selections else np.empty(0, dtype=np.int64)
        selected = tuple(column[order].astype(np.int64, copy=False) for column in d)
        return pd.DataFrame(dict(event_id=selected[0], side=np.where(selected[1] == 0, "B", "S"),
            episode_end_ts=ts[selected[0]], episode_end_seq=seq[selected[0]], action_ts=selected[3], action_seq=selected[4],
            cancel_order_id=selected[5], replacement_order_id=selected[2], replacement_submit_ts=selected[6],
            replacement_submit_seq=selected[7], edge_score=scores[order]))

    def retained_bytes(self):
        return (sum(column.nbytes for column in self._columns) + self.scores.nbytes + self.slots.nbytes
            + sum(array.nbytes for array in self._event_workspace or ()))


def _packed_edge_winner_positions(keys, score, event_ts, event_seq, action_ts, action_seq, cancel, *, positions=None):
    # pandas supplies dense codes in first-occurrence order. The scoring loop
    # then uses an array lookup while retaining the contractual source order.
    codes, unique = pd.factorize(keys, sort=False, use_na_sentinel=False)
    return _dense_edge_winner_positions(codes, len(unique), score,
        event_ts, event_seq, action_ts, action_seq, cancel, *(positions or (None, None, None)))


def _group_amplitudes(values, group, count):
    positive = np.isfinite(values) & (values > 0)
    sources = np.flatnonzero(positive)
    group, values = group[positive], values[positive]
    order = np.lexsort((values, group))
    values, group = values[order], group[order]
    offsets = np.r_[0, np.cumsum(np.bincount(group, minlength=count))].astype(np.int64)
    maximum = np.zeros(count)
    present = offsets[1:] > offsets[:-1]
    maximum[present] = values[offsets[1:][present] - 1]
    return values, offsets, maximum, sources[order]


class BboResponseInputs:
    """Common event axis and per-batch order projections for own/opp responses."""

    def __init__(self, artifacts):
        self.orders = artifacts.lifecycle.set_index("order_id", drop=False)
        self.order_projection = {
            "submit_seq": _number(self.orders, "submit_seq"),
            "submit_ts": _ns(self.orders["submit_ts"]),
            "terminal_ts": _ns(self.orders["terminal_ts"]),
            "terminal_seq": _number(self.orders, "terminal_seq") if "terminal_seq" in self.orders else np.full(len(self.orders), np.nan),
            "old_price": _number(self.orders, "submit_price_tick"),
            "is_limit": self.orders["ord_type"].astype(str).to_numpy() == "L",
        }
        event_columns = ("event_pos", "seq", "channel_no", "ts", "best_bid_tick_pre", "best_ask_tick_pre")
        rows = artifacts.event_prestate.loc[:, event_columns].sort_values(["event_pos", "seq"], kind="stable").drop_duplicates(["channel_no", "seq"])
        before, after = rows.iloc[:-1], rows.iloc[1:]
        bid, ask = _number(before, "best_bid_tick_pre"), _number(before, "best_ask_tick_pre")
        next_bid, next_ask = _number(after, "best_bid_tick_pre"), _number(after, "best_ask_tick_pre")
        db, da = next_bid - bid, next_ask - ask
        known = np.isfinite(bid + ask + next_bid + next_ask) & (bid > 0) & (ask > bid) & (next_bid > 0) & (next_ask > next_bid)
        single = known & ((db != 0) ^ (da != 0))
        self.ts = _ns(before["ts"])[single]
        self.seq = _number(before, "seq")[single].astype(np.int64)
        self.seq_monotonic = bool(np.all(self.seq[1:] >= self.seq[:-1]))
        self.bid, self.ask = bid[single], ask[single]
        self.bid_changed = db[single] != 0
        self.changed_axes = {flag: np.flatnonzero(self.bid_changed == flag) for flag in (False, True)}
        self.delta = np.where(self.bid_changed, db[single], da[single])
        self.strength = -np.expm1(-np.abs(self.delta) / (self.ask - self.bid))
        self.event_count = len(before)
        self._cached_batch = None
        self._cached_profile = None
        self._cached_projection = None
        self._cached_support = None
        self._cached_replacement_encoding = None
        self._cached_amplitude_encoding = {}
        self._cached_range_indexes = {}
        self._cached_group_priority = None

    def clear_batch(self):
        self._cached_batch = None
        self._cached_profile = None
        self._cached_projection = None
        self._cached_support = None
        self._cached_replacement_encoding = None
        self._cached_amplitude_encoding = {}
        self._cached_range_indexes = {}
        self._cached_group_priority = None

    def replacement_encoding(self, prepared):
        if self._cached_replacement_encoding is None:
            self._cached_replacement_encoding = pd.factorize(prepared["new_id"], sort=False)
        return self._cached_replacement_encoding

    def amplitude_encoding(self, prepared, kind):
        if kind not in self._cached_amplitude_encoding:
            _, amplitudes = self.prepare_support(prepared)
            sources = amplitudes[kind][3]
            codes, unique = self.replacement_encoding(prepared)
            rows = codes[prepared["positions"][sources]] * 2 + (~prepared["buy"][sources]).astype(np.int64)
            self._cached_amplitude_encoding[kind] = rows, 2 * len(unique)
        return self._cached_amplitude_encoding[kind]

    def prepare_support(self, prepared):
        if self._cached_support is not None:
            return self._cached_support
        positions = prepared["positions"]
        old = prepared["old_id"][positions]
        keys = (old, prepared["buy"], prepared["action_ts"], prepared["action_seq"])
        order = np.lexsort(keys[::-1])
        changed = np.ones(len(order), dtype=bool)
        if len(order) > 1:
            changed[1:] = np.logical_or.reduce([key[order[1:]] != key[order[:-1]] for key in keys])
        representatives = order[changed]
        group = np.empty(len(order), dtype=np.int64)
        group[order] = np.cumsum(changed) - 1
        score = prepared["scores"][positions]
        amplitudes = tuple(_group_amplitudes(np.clip(score * prepared[name], 0, 1), group, len(representatives))
            for name in ("aggressive", "retreat"))
        self._cached_support = representatives, amplitudes
        return self._cached_support

    def group_priority(self, prepared):
        if self._cached_group_priority is None:
            representatives, _ = self.prepare_support(prepared)
            keys = (prepared["action_ts"][representatives], prepared["action_seq"][representatives],
                prepared["old_id"][prepared["positions"][representatives]])
            order = np.lexsort(keys[::-1])
            changed = np.ones(len(order), dtype=bool)
            changed[1:] = np.logical_or.reduce([key[order[1:]] != key[order[:-1]] for key in keys])
            priority = np.empty(len(order), dtype=np.int64)
            priority[order] = np.cumsum(changed) - 1
            self._cached_group_priority = order, priority
        return self._cached_group_priority

    def range_index(self, prepared, kind):
        if kind not in self._cached_range_indexes:
            from .formal_bbo_range_index import BboRangeIndex
            _, amplitudes = self.prepare_support(prepared)
            order, priority = self.group_priority(prepared)
            values, offsets, _, sources = amplitudes[kind]
            row_codes, _ = self.amplitude_encoding(prepared, kind)
            self._cached_range_indexes[kind] = BboRangeIndex.build(values, offsets, sources, row_codes, priority,
                group_order=order)
        return self._cached_range_indexes[kind]

    def prepare_pairs(self, arrays, params):
        profile = (params.c_price, params.c_quantity_reduction)
        if arrays is self._cached_batch and profile == self._cached_profile:
            return self._cached_projection
        a = arrays.array
        scores = np.asarray(a("edge_score"), dtype=float)
        old_id, new_id = np.asarray(a("cancel_order_id"), dtype=np.int64), np.asarray(a("replacement_order_id"), dtype=np.int64)
        locations = self.orders.index.get_indexer(old_id)
        valid = (locations >= 0) & np.isfinite(scores) & (scores > 0)
        if not valid.any():
            return
        positions = np.flatnonzero(valid)
        selected = locations[positions]
        submit_seq, submit_ts, terminal_ts, terminal_seq, old_price, is_limit = (
            self.order_projection[name][selected]
            for name in ("submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit")
        )
        buy = np.asarray(a("side"))[positions] == "B"
        cancel_ts, new_ts = _ns(a("cancel_ts"))[positions], _ns(a("replacement_submit_ts"))[positions]
        cancel_seq = np.asarray(a("cancel_seq"), dtype=np.int64)[positions]
        new_seq = np.asarray(a("replacement_submit_seq"), dtype=np.int64)[positions]
        action_ts, action_seq = np.minimum(cancel_ts, new_ts), np.minimum(cancel_seq, new_seq)
        directed = np.asarray(a("directed_price_change_ticks"), dtype=float)[positions]
        aggressive = -np.expm1(-np.maximum(directed, 0) / params.c_price)
        from .formal_response_engine import response_retreat_profile_array
        retreat = response_retreat_profile_array(directed_price_change=directed,
            cancel_remaining_before=np.asarray(a("cancel_remaining_before"))[positions],
            replacement_submit_qty=np.asarray(a("replacement_submit_qty"))[positions],
            c_price=params.c_price, c_quantity_reduction=params.c_quantity_reduction)
        starts = np.searchsorted(self.ts, action_ts - 3_110_000_000, side="left")
        stops = np.searchsorted(self.ts, action_ts, side="right")
        # A response can only explain an event during the old order's lifetime.
        starts = np.maximum(starts, np.searchsorted(self.ts, submit_ts, side="right"))
        stops = np.minimum(stops, np.searchsorted(self.ts, terminal_ts, side="right"))
        if self.seq_monotonic:
            starts = np.maximum(starts, np.searchsorted(self.seq, submit_seq, side="right"))
            stops = np.minimum(stops, np.searchsorted(self.seq, action_seq, side="left"))
            terminal_stop = np.searchsorted(self.seq, np.where(np.isfinite(terminal_seq), terminal_seq, np.inf), side="right")
            stops = np.minimum(stops, terminal_stop)
        stops = np.maximum(starts, stops)
        projection = {name: value for name, value in locals().items() if name in ('scores', 'old_id', 'new_id', 'positions', 'submit_seq', 'submit_ts', 'terminal_ts', 'terminal_seq', 'old_price', 'is_limit', 'buy', 'cancel_ts', 'new_ts', 'cancel_seq', 'new_seq', 'action_ts', 'action_seq', 'directed', 'aggressive', 'retreat', 'starts', 'stops')}
        self._cached_batch, self._cached_profile, self._cached_projection = arrays, profile, projection
        self._cached_support = None
        self._cached_replacement_encoding = None
        self._cached_amplitude_encoding = {}
        self._cached_range_indexes = {}
        self._cached_group_priority = None
        return projection

    def support_windows(self, prepared, viable, *, own):
        """Enumerate the exact BBO side sub-axis, retaining original event IDs."""
        for buy in (True, False):
            groups = np.flatnonzero(viable & (prepared["buy"] == buy))
            axis = self.changed_axes[buy == own]
            if not len(groups) or not len(axis):
                continue
            starts = np.searchsorted(axis, prepared["starts"][groups], side="left")
            stops = np.searchsorted(axis, prepared["stops"][groups], side="left")
            for group, event in _ragged_window_pairs(starts, stops):
                yield groups[group], axis[event]


class BboResponseCollector:
    """Consume every eligible residual/no-price pair before local-best pruning.

    Calibration retains one maximum per real event and response side. Scoring
    retains event/replacement edges above the common frozen penalty; neither
    mode retains the raw pair stream.
    """

    def __init__(self, artifacts, params, *, support_only=False, inputs=None):
        self.params = params
        self.support_only = support_only
        self.own = params.registered_logic == "best_quote_response_own_bbo"
        if params.registered_logic not in {"best_quote_response_own_bbo", "best_quote_response_opposite_bbo"}:
            raise ValueError("unknown BBO response specification")
        self.penalty = float(params.lambda42)
        self.inputs = inputs if inputs is not None else BboResponseInputs(artifacts)
        self._owns_inputs = inputs is None
        for name in ("orders", "ts", "seq", "seq_monotonic", "bid", "ask", "bid_changed", "delta", "strength", "event_count"):
            setattr(self, name, getattr(self.inputs, name))
        self.best = np.zeros((2, len(self.ts)))
        self.edges = pd.DataFrame()
        self._edge_runs = []
        self._accumulator = BboEdgeAccumulator()
        self._finished = None
        if not support_only:
            from .formal_bbo_interval import build_interval_accumulator
            interval = build_interval_accumulator(self.orders, self.ts, self.bid_changed, own=self.own)
            if interval is not None:
                self._accumulator = interval
        self._storage_telemetry = None
        self.positive_count = 0
        self.rejected_count = 0
        self.traversal_diagnostics = {name: 0 for name in (
            "indexed_candidates", "event_candidates", "direct_candidates",
            "low_density_candidates", "nonmonotone_candidates",
            "indexed_nodes_visited", "indexed_candidates_evaluated")}
        self.elapsed = 0.0

    def consume(self, arrays):
        if self._finished is not None:
            raise RuntimeError("BBO response collector is already complete")
        started = time.perf_counter()
        if not len(self.ts) or arrays.num_rows == 0:
            return
        prepared = self.inputs.prepare_pairs(arrays, self.params)
        if prepared is None:
            return
        self._consume_grouped(prepared)
        if hasattr(self._accumulator, "clear_batch"):
            self._accumulator.clear_batch()
        if self._owns_inputs:
            self.inputs.clear_batch()
        self.elapsed += time.perf_counter() - started

    def _consume_grouped(self, prepared):
        # 同一旧单与动作锚具有相同的资格及时间核；仅响应幅度随新单变化。
        # 核非负，逐事件最大值可先对幅度取最大值，乘法顺序保持不变。
        representatives, amplitudes = self.inputs.prepare_support(prepared)
        p = {name: prepared[name][representatives] for name in (
            "submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit",
            "buy", "action_ts", "action_seq", "starts", "stops")}
        viable = p["is_limit"] & (p["old_price"] > 0) & (p["submit_ts"] != np.iinfo(np.int64).min)
        viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
        for edge, event in self.inputs.support_windows(p, viable, own=self.own):
            if njit is not None and self.params.p == 1:
                edge, event, chase, exponent = _linear_response_features(edge, event,
                    self.bid_changed, self.bid, self.ask, self.ts, self.seq, self.own,
                    p["buy"], p["old_price"], p["submit_seq"], p["submit_ts"], p["terminal_ts"],
                    p["terminal_seq"], p["action_seq"], p["action_ts"], self.delta,
                    float(self.params.theta_wall_seconds), float(self.params.theta_events))
                kernel = np.exp(exponent)
            else:
                eligible = _eligible_response_pairs(edge, event, self.bid_changed, self.bid, self.ask,
                    self.ts, self.seq, self.own, p["buy"], p["old_price"], p["submit_seq"], p["submit_ts"],
                    p["terminal_ts"], p["terminal_seq"], p["action_seq"])
                edge, event = edge[eligible], event[eligible]
                chase = np.where(p["buy"][edge], 1, -1) * self.delta[event] > 0
                wall = (p["action_ts"][edge] - self.ts[event]) / 1e9
                gap = np.maximum(p["action_seq"][edge] - self.seq[event] - 1, 0)
                kernel = np.exp(-.5 * (wall / self.params.theta_wall_seconds) ** self.params.p
                                -.5 * (gap / self.params.theta_events) ** self.params.p)
            weighted = self.strength[event] * kernel
            response = weighted * np.where(chase, amplitudes[0][2][edge], amplitudes[1][2][edge])
            _update_response_best(self.best, p["buy"], edge, event, response)
            for kind, (wanted, (values, offsets, _, sources)) in enumerate(zip((True, False), amplitudes)):
                use = chase == wanted
                positive_count, rejected_count, starts, stops = _product_ranges(values, offsets, edge[use], weighted[use], self.penalty)
                self.positive_count += int(positive_count)
                self.rejected_count += int(rejected_count)
                if self.support_only:
                    continue
                events, kernels = event[use], weighted[use]
                candidate_count = int(positive_count) - int(rejected_count)
                indexed = False
                if candidate_count >= _INDEXED_MIN_CANDIDATES and getattr(self._accumulator, "supports_range_index", True):
                    monotone = _ranges_have_monotone_kernels(starts, stops, events, kernels,
                        edge[use], self.inputs.group_priority(prepared)[1])
                    if monotone:
                        index = self.inputs.range_index(prepared, kind)
                        nonempty = stops > starts
                        indexed = candidate_count >= _INDEXED_MIN_DENSITY * index.query_row_upper_bound(
                            edge[use][nonempty], events[nonempty])
                    if not indexed:
                        self.traversal_diagnostics["low_density_candidates" if monotone else
                            "nonmonotone_candidates"] += candidate_count
                if indexed:
                    self.traversal_diagnostics["indexed_candidates"] += candidate_count
                    self._accumulator.append_indexed_event_ranges(starts, stops, events, kernels, edge[use],
                        self.inputs.range_index(prepared, kind), prepared, self.penalty)
                    self.traversal_diagnostics["indexed_nodes_visited"] = self._accumulator.indexed_nodes_visited
                    self.traversal_diagnostics["indexed_candidates_evaluated"] = self._accumulator.indexed_candidates_evaluated
                elif candidate_count >= _EVENT_GROUP_MIN_CANDIDATES:
                    self.traversal_diagnostics["event_candidates"] += candidate_count
                    self._accumulator.append_event_ranges(starts, stops, events, kernels, values, sources, prepared,
                        amplitude_encoding=self.inputs.amplitude_encoding(prepared, kind)
                            if getattr(self._accumulator, "supports_range_index", True) else None)
                else:
                    self.traversal_diagnostics["direct_candidates"] += candidate_count
                    self._accumulator.append_ranges(starts, stops, events, kernels, values, sources, prepared)

    def _candidate_frame(self, prepared, pieces):
        """Reduce graph edges on source indices before expanding repeated row fields."""
        event, original, score = (np.concatenate([part[i] for part in pieces]) for i in range(3))
        pieces.clear()
        source = prepared["positions"][original]
        side = (~prepared["buy"][original]).astype(np.int8)
        # Encode source IDs before the event expansion; candidates reference the
        # existing event/action/order arrays until their winner positions are known.
        codes, replacements = pd.factorize(prepared["new_id"], sort=False)
        if 2 * len(self.ts) * len(replacements) <= np.iinfo(np.int64).max:
            keys = (event.astype(np.int64) * len(replacements) + codes[source]) * 2 + side
            winners = _packed_edge_winner_positions(keys, score, self.ts, self.seq,
                prepared["action_ts"], prepared["action_seq"], prepared["old_id"],
                positions=(event, original, source))
        else:
            winners = _edge_winner_positions(side, event, prepared["new_id"][source], score, self.ts[event], self.seq[event],
                prepared["action_ts"][original], prepared["action_seq"][original], prepared["old_id"][source])
        event, original, source = event[winners], original[winners], source[winners]
        return pd.DataFrame({
            "event_id": event, "side": np.where(prepared["buy"][original], "B", "S"),
            "episode_end_ts": self.ts[event], "episode_end_seq": self.seq[event],
            "action_ts": prepared["action_ts"][original], "action_seq": prepared["action_seq"][original],
            "cancel_order_id": prepared["old_id"][source], "replacement_order_id": prepared["new_id"][source],
            "replacement_submit_ts": prepared["new_ts"][original],
            "replacement_submit_seq": prepared["new_seq"][original], "edge_score": score[winners]})

    def _append_edges(self, run):
        """Merge equal-generation runs so old edges are not sorted every batch."""
        level = 0
        while level < len(self._edge_runs) and self._edge_runs[level] is not None:
            run = self._compact(pd.concat([self._edge_runs[level], run], ignore_index=True), ordered=False)
            self._edge_runs[level] = None
            level += 1
        if level == len(self._edge_runs):
            self._edge_runs.append(run)
        else:
            self._edge_runs[level] = run

    @staticmethod
    def _compact(frame, *, ordered=True, unique=False):
        if frame.empty:
            return frame.reset_index(drop=True)
        side = frame["side"].to_numpy()
        if not np.isin(side, ("B", "S")).all():
            raise ValueError("BBO matching edges require a known buy or sell side")
        side_code = (side == "S").astype(np.int8)
        event = frame["event_id"].to_numpy(dtype=np.int64)
        replacement = frame["replacement_order_id"].to_numpy(dtype=np.int64)
        priority = (replacement, frame["cancel_order_id"].to_numpy(dtype=np.int64),
            frame["action_seq"].to_numpy(dtype=np.int64), frame["action_ts"].to_numpy(dtype=np.int64),
            frame["episode_end_seq"].to_numpy(dtype=np.int64), frame["episode_end_ts"].to_numpy(dtype=np.int64),
            -frame["edge_score"].to_numpy(dtype=np.float64))
        # Hash reduction keeps one contractual winner per graph edge. Complete
        # ties retain their first source row; only the winners need sorting.
        if unique:
            winners = np.arange(len(frame), dtype=np.int64)
        else:
            event_code, events = pd.factorize(event, sort=False)
            replacement_code, replacements = pd.factorize(replacement, sort=False)
            if 2 * len(events) * len(replacements) <= np.iinfo(np.int64).max:
                # Dense node codes make a reversible, collision-free integer key.
                keys = (event_code.astype(np.int64) * len(replacements) + replacement_code) * 2 + side_code
                winners = _packed_edge_winner_positions(keys, -priority[-1],
                    priority[-2], priority[-3], priority[-4], priority[-5], priority[-6])
            else:
                winners = _edge_winner_positions(side_code, event, replacement, -priority[-1],
                    priority[-2], priority[-3], priority[-4], priority[-5], priority[-6])
        if ordered:
            winners = winners[np.lexsort((winners, *(values[winners] for values in priority)))]
        return frame.iloc[winners].reset_index(drop=True)

    def finish(self):
        if self._finished is not None:
            return self._finished
        started = time.perf_counter()
        if hasattr(self._accumulator, "telemetry"):
            self._storage_telemetry = self._accumulator.telemetry()
        runs = [run for run in self._edge_runs if run is not None]
        if not runs and self._accumulator.count:
            graph_edges = self._accumulator.count
            result = self._accumulator.match(self.ts, self.seq, self.penalty)
            self._accumulator = BboEdgeAccumulator()
            return self._finish_result(result, graph_edges, started)
        if self._accumulator.count:
            runs.append(self._accumulator.frame(self.ts, self.seq))
        self._accumulator = BboEdgeAccumulator()
        if runs:
            self.edges = self._compact(runs[0] if len(runs) == 1 else pd.concat(runs, ignore_index=True))
            self._edge_runs.clear()
            del runs
        matches = []
        for _, frame in self.edges.groupby("side", sort=True) if not self.edges.empty else ():
            frame = frame.sort_values(["episode_end_ts", "episode_end_seq", "action_ts", "action_seq", "cancel_order_id", "replacement_order_id"], kind="stable").copy()
            # Node ranks inherit the contractual event/action ordering.
            frame["_left"] = pd.factorize(frame.event_id, sort=False)[0]
            actions = frame.sort_values(["action_ts", "action_seq", "cancel_order_id", "replacement_order_id"], kind="stable").drop_duplicates("replacement_order_id")
            frame["_right"] = pd.Index(actions.replacement_order_id).get_indexer(frame.replacement_order_id)
            frame.attrs["unique_pairs"] = True
            pairs = _global_positive_matching_pairs(frame, left="_left", right="_right", value="edge_score", penalty=self.penalty)
            positions = unique_matching_edge_positions(frame["_left"].to_numpy(dtype=np.int64),
                frame["_right"].to_numpy(dtype=np.int64), pairs["_left"].to_numpy(dtype=np.int64),
                pairs["_right"].to_numpy(dtype=np.int64), left_count=int(frame["_left"].max())+1)
            selected = frame.iloc[positions].sort_values(["episode_end_ts", "episode_end_seq",
                "replacement_submit_ts", "replacement_submit_seq", "_right"], kind="stable")
            selected.attrs.clear()
            matches.append(selected.drop(columns=["_left", "_right"]))
        result = pd.concat(matches, ignore_index=True) if matches else self.edges.iloc[:0].copy()
        return self._finish_result(result, len(self.edges), started)

    def _finish_result(self, result, graph_edges, started):
        self._finished = BboMatchingResult(result, self.best[self.best > 0], {
            "registered_logic": self.params.registered_logic,
            "single_side_bbo_events": len(self.ts), "observable_transition_candidates": self.event_count,
            "positive_response_candidates": self.positive_count, "penalty_rejected_candidates": self.rejected_count,
            "matching_graph_edges": graph_edges, "matched_edges": len(result),
            "traversal_diagnostics": dict(self.traversal_diagnostics),
            "graph_storage": self._storage_telemetry,
            "response_seconds": self.elapsed, "matching_seconds": time.perf_counter() - started})
        # Later scorers need selected edges and event support, not the candidate graph.
        self.edges = self.edges.iloc[:0].copy()
        return self._finished

    def retained_bytes(self):
        return self.best.nbytes + self._accumulator.retained_bytes() + int(self.edges.memory_usage(index=True, deep=True).sum()) + sum(int(run.memory_usage(index=True, deep=True).sum()) for run in self._edge_runs if run is not None) + (0 if self._finished is None else int(self._finished.matches.memory_usage(index=True, deep=True).sum()) + self._finished.best_positive.nbytes)
