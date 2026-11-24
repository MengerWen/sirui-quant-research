"""Single-sided BBO responses reduced after the response transformation."""

from copy import copy
from dataclasses import dataclass
from functools import lru_cache
import time

import numpy as np
import pandas as pd

try:
    from numba import njit, types
    from numba.typed import Dict
    _ACTION_GROUP_KEY_TYPE = types.UniTuple(types.int64, 4)
except ImportError:
    njit = None

from .formal_structural_calibration import (
    _ragged_window_pairs, _global_positive_matching_pairs, unique_matching_edge_positions,
    _solve_matching_codes, _DENSE_MATCHING_MAX_NODES,
)
from .formal_bbo_response_features import _linear_features as _linear_response_features
from .formal_pair_native import current_pair_native_execution, reduce_bbo_support

_EVENT_GROUP_MIN_CANDIDATES = 65536
_INDEXED_MIN_CANDIDATES = 1000000
_INDEXED_MIN_DENSITY = 16
_PRUNED_MIN_WINDOW_PAIRS = 100000
_PRUNED_ACTION_BLOCK = 65536
_PRUNED_TIME_BUCKET_NS = 250_000_000


def _first_action_per_order(data, positions, codes, count):
    selected = np.full(count, -1, dtype=np.int64)
    for offset in range(len(positions)):
        position, code = positions[offset], codes[offset]
        previous = selected[code]
        if previous < 0 or (data[3, position], data[4, position], data[5, position]) < (
                data[3, previous], data[4, previous], data[5, previous]):
            selected[code] = position
    return selected


_first_action_per_order = njit(cache=True, nogil=True)(_first_action_per_order) if njit else _first_action_per_order


@lru_cache(maxsize=1)
def prepare_bbo_node_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    _first_action_per_order.compile((types.Array(types.int64, 2, "A", readonly=True), integer, integer, types.int64))
    _first_action_per_order.disable_compile()


def _complete_graph_node_codes(data, positions, ts, seq):
    """Recover the contractual node axes by sorting unique nodes, not edges."""
    event_codes, events = pd.factorize(data[0, positions], sort=False)
    event_order = np.lexsort((seq[events], ts[events]))
    ordered_events = events[event_order]
    if len(events) > 1 and np.any((ts[ordered_events[1:]] == ts[ordered_events[:-1]])
            & (seq[ordered_events[1:]] == seq[ordered_events[:-1]])):
        return None
    event_rank = np.empty(len(events), dtype=np.int64)
    event_rank[event_order] = np.arange(len(events))
    order_codes, orders = pd.factorize(data[2, positions], sort=False)
    first = _first_action_per_order(data, positions, order_codes, len(orders))
    order_priority = np.lexsort((data[2, first], data[5, first], data[4, first], data[3, first]))
    order_rank = np.empty(len(orders), dtype=np.int64)
    order_rank[order_priority] = np.arange(len(orders))
    return event_rank[event_codes], order_rank[order_codes]


def _positive_numeric_pairs(left, right, values, penalty, *, component_finder=None, positive_axes=None,
                            sparse_solver=None, unique_csr_builder=None):
    if positive_axes is None:
        adjusted = values - float(penalty)
        valid = np.isfinite(adjusted) & (adjusted > 0.)
        left_ids, rows = np.unique(left[valid], return_inverse=True)
        right_ids, columns = np.unique(right[valid], return_inverse=True)
        weights = adjusted[valid]
    else:
        left_ids, right_ids, rows, columns, weights = positive_axes(left, right, values, penalty)
    if not len(rows):
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    if max(len(left_ids), len(right_ids)) <= _DENSE_MATCHING_MAX_NODES:
        # Small graphs keep the existing dense objective and tie handling.
        graph = pd.DataFrame(dict(_left=left, _right=right, edge_score=values))
        graph.attrs["unique_pairs"] = True
        matched = _global_positive_matching_pairs(graph, left="_left", right="_right", value="edge_score", penalty=penalty)
        return matched["_left"].to_numpy(dtype=np.int64), matched["_right"].to_numpy(dtype=np.int64)
    selected_rows, selected_columns = _solve_matching_codes(rows, columns, weights,
        left_count=len(left_ids), right_count=len(right_ids), component_finder=component_finder,
        sparse_solver=sparse_solver, unique_csr_builder=unique_csr_builder)
    actual = (selected_rows < len(left_ids)) & (selected_columns < len(right_ids))
    return left_ids[selected_rows[actual]], right_ids[selected_columns[actual]]


@dataclass(frozen=True)
class BboMatchingResult:
    matches: pd.DataFrame
    best_positive: np.ndarray
    telemetry: dict
    event_best: np.ndarray | None = None


def _number(frame, name):
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def _ns(values):
    from .formal_datetime import to_datetime
    return to_datetime(values, errors="coerce").to_numpy(dtype="datetime64[ns]").astype(np.int64)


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
        if penalty == 0.0:
            # 零门限与严格正值具有同一边界，包括乘积下溢到零的情况。
            starts[i] = first_positive
            continue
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


_product_ranges = njit(cache=True, nogil=True)(_product_ranges_impl) if njit else _product_ranges_impl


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


def _rehash_edges_impl(slots, data, count):
    slots.fill(-1)
    mask = len(slots) - 1
    for row in range(count):
        slot = _edge_slot(data[0, row], data[1, row], data[2, row], mask)
        while slots[slot] >= 0:
            slot = (slot + 1) & mask
        slots[slot] = row


def _put_edge_impl(slots, data, scores, count, event, side, replacement, score,
                   action_ts, action_seq, cancel, new_ts, new_seq, ordinal):
    mask = len(slots) - 1
    slot = _edge_slot(event, side, replacement, mask)
    row = slots[slot]
    while row >= 0 and (data[0, row] != event or data[1, row] != side
                        or data[2, row] != replacement):
        slot = (slot + 1) & mask
        row = slots[slot]
    if row < 0:
        row = count
        count += 1
        slots[slot] = row
        data[0, row], data[1, row], data[2, row] = event, side, replacement
    elif score < scores[row] or (score == scores[row] and (action_ts, action_seq, cancel) >= (
            data[3, row], data[4, row], data[5, row])):
        return count
    # 同一事件的时间与序号固定；完全同分保留第一条来源记录。
    scores[row] = score
    data[3, row], data[4, row], data[5, row] = action_ts, action_seq, cancel
    data[6, row], data[7, row] = new_ts, new_seq
    data[8, row] = ordinal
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


def _merge_graph_edges(slots, data, scores, count, incoming, values, source_offset):
    for row in range(len(values)):
        count = _put_edge(slots, data, scores, count,
            incoming[0, row], incoming[1, row], incoming[2, row], values[row],
            incoming[3, row], incoming[4, row], incoming[5, row],
            incoming[6, row], incoming[7, row], source_offset + incoming[8, row])
    return count


_merge_graph_edges = njit(cache=True, nogil=True)(_merge_graph_edges) if njit else _merge_graph_edges


def _graph_function(name, reference):
    if current_pair_native_execution().enabled:
        from . import formal_bbo_native
        return getattr(formal_bbo_native, name)
    return reference


class BboEdgeAccumulator:
    """逐批保留完整图的唯一边，使用原始整数键核对哈希碰撞。"""

    component_finder = None
    sparse_solver = None
    positive_axes = None
    linear_windows = None
    single_side_node_codes = None
    unique_csr_builder = None
    compact_slot_indices = False

    def __init__(self):
        self.count = 0
        self.source_count = 0
        self.data = np.empty((9, 0), dtype=np.int64)
        self.scores = np.empty(0, dtype=np.float64)
        self.slots = np.full(16, -1, dtype=self._slot_dtype(0))
        self._event_workspace = None
        self.indexed_candidates_evaluated = 0
        self.indexed_nodes_visited = 0

    def append(self, event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq):
        self._reserve(len(event))
        self.count = _graph_function('accumulate_edges', _accumulate_edges)(self.slots, self.data, self.scores, self.count,
            event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq, self.source_count)
        self.source_count += len(event)

    def merge_graph(self, data, scores, source_count):
        """Append an ordered shard's complete unique graph using original winners."""
        if (data.shape != (9, len(scores)) or source_count < 0
                or len(scores) and (data[8].min() < 0 or data[8].max() >= source_count)):
            raise ValueError("BBO shard graph has invalid source ordinals")
        self._reserve(len(scores))
        self.count = _graph_function('merge_graph_edges', _merge_graph_edges)(self.slots, self.data, self.scores, self.count,
            data, scores, self.source_count)
        self.source_count += source_count

    def _slot_dtype(self, count):
        if self.compact_slot_indices and count <= 2**31:
            return np.int32
        return np.int64

    def _reserve(self, incoming):
        needed = self.count + incoming
        if needed > len(self.scores):
            capacity = max(16, len(self.scores) * 2, needed)
            data = np.empty((9, capacity), dtype=np.int64)
            scores = np.empty(capacity, dtype=np.float64)
            data[:, :self.count], scores[:self.count] = self.data[:, :self.count], self.scores[:self.count]
            self.data, self.scores = data, scores
        if needed * 2 > len(self.slots):
            capacity = 1 << (max(16, needed * 2) - 1).bit_length()
            slots = np.empty(capacity, dtype=self._slot_dtype(needed))
            _graph_function('rehash_edges', _rehash_edges)(slots, self.data, self.count)
            self.slots = slots

    def append_ranges(self, starts, stops, events, kernels, values, sources, prepared, *,
                      block_size=250000, graph_coverage=None):
        """Traverse every ragged candidate directly into the complete unique graph."""
        if block_size <= 0 or np.any(stops < starts):
            raise ValueError("invalid BBO candidate ranges or block size")
        remaining = int(np.sum(stops-starts, dtype=np.int64))
        candidate, amplitude = 0, int(starts[0]) if len(starts) else 0
        arrays = tuple(prepared[name] for name in (
            "positions", "buy", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        options = {} if graph_coverage is None else {"graph_coverage": graph_coverage}
        while remaining:
            limit = min(block_size, remaining)
            self._reserve(limit)
            self.count, candidate, amplitude, consumed = _graph_function('accumulate_ranges', _accumulate_ranges)(
                self.slots, self.data, self.scores, self.count, starts, stops, events, kernels,
                values, sources, *arrays, candidate, amplitude, limit, self.source_count, **options)
            if consumed != limit:
                raise RuntimeError("BBO range traversal did not cover its declared candidates")
            self.source_count += consumed
            remaining -= consumed

    def append_event_ranges(self, starts, stops, events, kernels, values, sources, prepared, *,
            block_size=250000, replacement_encoding=None, amplitude_encoding=None, graph_coverage=None):
        """先归并同一事件内的重复边，再交给原全图累加器；保持来源序号。"""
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
        options = {} if graph_coverage is None else {"graph_coverage": graph_coverage}
        while remaining:
            limit = min(block_size, remaining)
            # 当前事件的唯一边跨块保留；预留其全部待归并边及本块最大新增量。
            self._reserve(limit + used)
            self.count, candidate, amplitude, consumed, current_event, used = _graph_function(
                'accumulate_event_ranges', _accumulate_event_ranges)(
                self.slots, self.data, self.scores, self.count, starts, stops, events, kernels,
                values, sources, *arrays, row_codes, order, offsets, local, local_scores, ordinals, touched, present,
                candidate, amplitude, limit, self.source_count, current_event, used, **options)
            if consumed != limit:
                raise RuntimeError("BBO event traversal did not cover its declared candidates")
            remaining -= consumed
        self.count = _graph_function('flush_event_edges', _flush_event_edges)(self.slots, self.data, self.scores, self.count, current_event,
            local, local_scores, ordinals, touched, used, present, *arrays)
        self.source_count += total

    def append_indexed_event_ranges(self, starts, stops, events, kernels, groups, index, prepared, penalty):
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
        successors = np.empty(len(group_kernels), dtype=np.int64)
        arrays = tuple(prepared[name] for name in (
            "positions", "buy", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        for start, stop in zip(boundaries[:-1], boundaries[1:]):
            candidates = order[start:stop]
            active = groups[candidates]
            group_kernels[active] = kernels[candidates]
            group_bases[active] = self.source_count + offsets[candidates] - starts[candidates]
            winners, scores, ordinals, visits, evaluated = index.query(group_kernels, group_bases, penalty,
                maxima=maxima, compact=True, successors=successors)
            self._reserve(int(np.count_nonzero(winners >= 0)))
            self.count = _graph_function('accumulate_indexed_edges', _accumulate_indexed_edges)(self.slots, self.data, self.scores, self.count,
                events[candidates[0]], winners, scores, ordinals, index.sources, *arrays)
            self.indexed_nodes_visited += visits
            self.indexed_candidates_evaluated += evaluated
            group_kernels[active] = 0.0
        self.source_count += total

    def frame(self, ts, seq):
        order = np.argsort(self.data[8, :self.count], kind="stable")
        d = self.data[:, order]
        return pd.DataFrame(dict(event_id=d[0], side=np.where(d[1] == 0, "B", "S"),
            episode_end_ts=ts[d[0]], episode_end_seq=seq[d[0]], action_ts=d[3], action_seq=d[4],
            cancel_order_id=d[5], replacement_order_id=d[2], replacement_submit_ts=d[6],
            replacement_submit_seq=d[7], edge_score=self.scores[order]))

    def match(self, ts, seq, penalty, *, accelerated=True):
        """Rank the complete graph on numeric columns and expand matched rows only."""
        d = self.data[:, :self.count]
        scores = self.scores[:self.count]
        single_side = (self.single_side_node_codes(d, ts, seq)
            if accelerated and self.single_side_node_codes is not None and self.count >= 65536 else None)
        selections = []
        sides = (None,) if single_side is not None else (0, 1)
        for side in sides:
            positions = None if side is None else np.flatnonzero(d[1] == side)
            if positions is not None and not len(positions):
                continue
            codes = single_side if positions is None else (
                _complete_graph_node_codes(d, positions, ts, seq)
                if accelerated and njit is not None and len(positions) >= 65536 else None)
            if codes is None:
                # Stable edge ordering also handles distinct events with equal
                # timestamp and sequence fields in external inputs.
                order = np.lexsort((d[8, positions], -scores[positions], d[2, positions],
                    d[5, positions], d[4, positions], d[3, positions], seq[d[0, positions]], ts[d[0, positions]]))
                positions = positions[order]
                left = pd.factorize(d[0, positions], sort=False)[0]
                action_order = np.lexsort((d[2, positions], d[5, positions], d[4, positions], d[3, positions]))
                right = np.empty(len(positions), dtype=np.int64)
                right[action_order] = pd.factorize(d[2, positions[action_order]], sort=False)[0]
                graph = pd.DataFrame(dict(_left=left, _right=right, edge_score=scores[positions]))
                graph.attrs["unique_pairs"] = True
                matched = _global_positive_matching_pairs(graph, left="_left", right="_right", value="edge_score", penalty=penalty)
                matched_left, matched_right = matched["_left"].to_numpy(dtype=np.int64), matched["_right"].to_numpy(dtype=np.int64)
            else:
                left, right = codes
                matched_left, matched_right = _positive_numeric_pairs(
                    left, right, scores if positions is None else scores[positions], penalty,
                    component_finder=self.component_finder, positive_axes=self.positive_axes,
                    sparse_solver=self.sparse_solver, unique_csr_builder=self.unique_csr_builder
                )
            selected = unique_matching_edge_positions(left, right, matched_left,
                matched_right, left_count=int(left.max())+1)
            winners = selected if positions is None else positions[selected]
            order = np.lexsort((right[selected], d[7, winners], d[6, winners],
                seq[d[0, winners]], ts[d[0, winners]]))
            selections.append(winners[order])
        order = np.concatenate(selections) if selections else np.empty(0, dtype=np.int64)
        selected = d[:, order]
        return pd.DataFrame(dict(event_id=selected[0], side=np.where(selected[1] == 0, "B", "S"),
            episode_end_ts=ts[selected[0]], episode_end_seq=seq[selected[0]], action_ts=selected[3], action_seq=selected[4],
            cancel_order_id=selected[5], replacement_order_id=selected[2], replacement_submit_ts=selected[6],
            replacement_submit_seq=selected[7], edge_score=scores[order]))

    def retained_bytes(self):
        return (self.data.nbytes + self.scores.nbytes + self.slots.nbytes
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


def _zero_penalty_amplitude_summary(values, group, count):
    counts = np.zeros(count, dtype=np.int64)
    maximum, minimum = np.zeros(count), np.full(count, np.inf)
    for i in range(len(values)):
        value, key = values[i], group[i]
        if np.isfinite(value) and value > 0:
            counts[key] += 1
            maximum[key] = max(maximum[key], value)
            minimum[key] = min(minimum[key], value)
    offsets = np.empty(count + 1, dtype=np.int64)
    offsets[0] = 0
    for i in range(count):
        offsets[i + 1] = offsets[i] + counts[i]
    return np.empty(0), offsets, maximum, minimum


def _zero_penalty_amplitudes(values, group, count):
    _, offsets, maximum, minimum = _zero_penalty_amplitude_summary(values, group, count)
    grouped = np.empty(offsets[-1])
    cursors = offsets[:-1].copy()
    for i in range(len(values)):
        value, key = values[i], group[i]
        if np.isfinite(value) and value > 0:
            grouped[cursors[key]] = value
            cursors[key] += 1
    return grouped, offsets, maximum, minimum


def _zero_penalty_product_count(values, offsets, minimum, groups, kernels):
    positive = 0
    for i in range(len(groups)):
        kernel, group = kernels[i], groups[i]
        if not np.isfinite(kernel) or kernel <= 0:
            continue
        start, stop = offsets[group], offsets[group + 1]
        if start == stop:
            continue
        if kernel * minimum[group] > 0:
            positive += stop - start
        else:
            # 下溢边界逐项使用原乘法，不用除法或对数近似判定。
            for j in range(start, stop):
                if kernel * values[j] > 0:
                    positive += 1
    return positive


def _reduce_zero_penalty_responses(best, buy, edge, event, chase, weighted, aggressive, retreat):
    positive = 0
    a_values, a_offsets, a_maximum, a_minimum = aggressive
    r_values, r_offsets, r_maximum, r_minimum = retreat
    for i in range(len(edge)):
        group, kernel = edge[i], weighted[i]
        if chase[i]:
            maximum, minimum = a_maximum[group], a_minimum[group]
            start, stop = a_offsets[group], a_offsets[group + 1]
        else:
            maximum, minimum = r_maximum[group], r_minimum[group]
            start, stop = r_offsets[group], r_offsets[group + 1]
        # 指数和强度沿用调用方的 NumPy float64 结果，保持原乘法次序。
        response = kernel * maximum
        if np.isfinite(response) and response > 0.:
            side = 0 if buy[group] else 1
            if response > best[side, event[i]]:
                best[side, event[i]] = response
        if not np.isfinite(kernel) or kernel <= 0.:
            continue
        if kernel * minimum > 0.:
            positive += stop - start
        elif chase[i]:
            for position in range(start, stop):
                if kernel * a_values[position] > 0.:
                    positive += 1
        else:
            for position in range(start, stop):
                if kernel * r_values[position] > 0.:
                    positive += 1
    return positive


def _positive_product_thresholds(kernels):
    tiny = np.nextafter(0., 1.)
    thresholds = np.empty(len(kernels))
    for i in range(len(kernels)):
        kernel = kernels[i]
        value = (tiny / kernel) * .5
        if value == 0.:
            value = tiny
        # 用原 float64 乘法校准边界，除法只提供起点，不决定资格。
        while value * kernel == 0.:
            value = np.nextafter(value, np.inf)
        previous = np.nextafter(value, 0.)
        while previous > 0. and previous * kernel > 0.:
            value = previous
            previous = np.nextafter(value, 0.)
        thresholds[i] = value
    return thresholds


def _histogram_product_count(values, start, stop, minimum, thresholds, cumulative):
    if start == stop or len(thresholds) == 0:
        return 0
    if minimum >= thresholds[-1]:
        return (stop - start) * cumulative[-1]
    positive = 0
    for i in range(start, stop):
        position = np.searchsorted(thresholds, values[i], side="right")
        if position:
            positive += cumulative[position - 1]
    return positive


def _register_action_bitmap(old, buy, ranks, lookup):
    duplicate = np.zeros(len(old), dtype=np.bool_)
    for i in range(len(old)):
        if ranks[i] < 0 or old[i] < 0:
            continue
        key = (old[i], np.int64(buy[i]), ranks[i] // 64)
        bit = np.uint64(1) << np.uint64(ranks[i] % 64)
        previous = lookup.get(key, np.uint64(0))
        duplicate[i] = (previous & bit) != 0
        lookup[key] = previous | bit
    return duplicate


if njit:
    _zero_penalty_amplitude_summary = njit(cache=True, nogil=True)(_zero_penalty_amplitude_summary)
    _zero_penalty_amplitudes = njit(cache=True, nogil=True)(_zero_penalty_amplitudes)
    _zero_penalty_product_count = njit(cache=True, nogil=True)(_zero_penalty_product_count)
    _reduce_zero_penalty_responses = njit(cache=True, nogil=True)(_reduce_zero_penalty_responses)
    _positive_product_thresholds = njit(cache=True, nogil=True)(_positive_product_thresholds)
    _histogram_product_count = njit(cache=True, nogil=True)(_histogram_product_count)
    _register_action_bitmap = njit(cache=True, nogil=True)(_register_action_bitmap)


def _action_group_codes(old, buy, action_ts, action_seq, lookup):
    representatives = np.empty(len(old), dtype=np.int64)
    groups = np.empty(len(old), dtype=np.int64)
    count = 0
    for i in range(len(old)):
        key = (old[i], np.int64(buy[i]), action_ts[i], action_seq[i])
        group = lookup.get(key, -1)
        if group == -1:
            group = count
            lookup[key] = group
            representatives[count] = i
            count += 1
        groups[i] = group
    return representatives[:count], groups


_action_group_codes = njit(cache=True, nogil=True)(_action_group_codes) if njit else _action_group_codes


def _array_action_group_codes(old,buy,action_ts,action_seq):
    capacity=1
    while capacity<2*len(old):
        capacity*=2
    slots=np.full(capacity,-1,dtype=np.int64)
    representatives=np.empty(len(old),dtype=np.int64)
    groups=np.empty(len(old),dtype=np.int64)
    count=0
    mask=capacity-1
    for i in range(len(old)):
        slot=_edge_slot(action_seq[i],np.int64(buy[i]),old[i]^action_ts[i],mask)
        previous=slots[slot]
        while previous>=0 and (old[previous]!=old[i] or buy[previous]!=buy[i]
                or action_ts[previous]!=action_ts[i] or action_seq[previous]!=action_seq[i]):
            slot=(slot+1)&mask
            previous=slots[slot]
        if previous<0:
            slots[slot]=i
            representatives[count]=i
            groups[i]=count
            count+=1
        else:
            groups[i]=groups[previous]
    return representatives[:count],groups


_array_action_group_codes=njit(cache=True,nogil=True)(_array_action_group_codes) if njit else _array_action_group_codes


def prepare_bbo_calibration_kernels():
    if njit is None:
        return
    from .formal_bbo_response_features import prepare_bbo_response_kernel
    prepare_bbo_response_kernel()
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    boolean = types.Array(types.boolean, 1, "A", readonly=True)
    amplitudes = types.Tuple((floating, integer, floating, floating))
    signatures = (
        (_action_group_codes, (integer, boolean, integer, integer,
            types.DictType(_ACTION_GROUP_KEY_TYPE, types.int64))),
        (_array_action_group_codes,(integer,boolean,integer,integer)),
        (_zero_penalty_amplitudes, (floating, integer, types.int64)),
        (_zero_penalty_amplitude_summary, (floating, integer, types.int64)),
        (_reduce_zero_penalty_responses, (types.Array(types.float64, 2, "A"),
            boolean, integer, integer, boolean, floating, amplitudes, amplitudes)),
    )
    for kernel, signature in signatures:
        if signature not in kernel.overloads:
            kernel.compile(signature)
        kernel.disable_compile()


def _canonical_action_groups(old, buy, action_ts, action_seq,*,canonical_order=True):
    if njit:
        representatives,groups=_array_action_group_codes(old,buy,action_ts,action_seq)
    else:
        representatives,groups=_action_group_codes(old,buy,action_ts,action_seq,{})
    if not canonical_order:
        return representatives,groups
    order = np.lexsort((action_seq[representatives], action_ts[representatives],
                       buy[representatives], old[representatives]))
    rank = np.empty(len(order), dtype=np.int64)
    rank[order] = np.arange(len(order))
    return representatives[order], rank[groups]


class BboWindowFeatureCache:
    """当前候选批次内共享同源窗口；响应幅度和支持仍由各消费者独立归约。"""

    _geometry = ('old_id','buy','action_ts','action_seq','submit_seq','submit_ts',
        'terminal_ts','terminal_seq','old_price','is_limit','starts','stops')

    def __init__(self, *, maximum_bytes):
        if maximum_bytes < 0:
            raise ValueError('BBO window feature cache requires a nonnegative byte budget')
        self.maximum_bytes = maximum_bytes
        self.source = self.batch = None
        self.hits = self.misses = self.peak_bytes = self.reused_window_pairs = 0
        self.projection_hits = self.projection_peak_bytes = 0
        self.maximum_projection_bytes = min(maximum_bytes,64*1024**2)
        self.clear()

    def bind(self, inputs):
        if self.source is None:
            self.source = inputs._action_prestate
        elif self.source is not inputs._action_prestate:
            raise ValueError('BBO window features require the same event source')
        inputs.window_features = self

    def clear(self):
        self.entries, self.bytes = {},0
        self.action_projection = None
        self.batch = None

    def begin(self, batch):
        if batch is not self.batch:
            self.clear()
            self.batch = batch

    def lookup_projection(self, inputs, keys):
        entry=self.action_projection
        if (entry is not None and entry[0] is inputs._lifecycle_source and len(keys)==len(entry[1])
                and all(np.array_equal(a,b) for a,b in zip(keys,entry[1]))):
            self.projection_hits += 1
            return entry[2],entry[3],dict(entry[4])
        return None

    def store_projection(self, inputs, keys, representatives, groups, prepared):
        size=sum(value.nbytes for value in (*keys,representatives,groups,*prepared.values()))
        if size <= self.maximum_projection_bytes:
            self.action_projection=(inputs._lifecycle_source,tuple(value.copy() for value in keys),
                representatives.copy(),groups.copy(),{name:value.copy() for name,value in prepared.items()})
            self.projection_peak_bytes=max(self.projection_peak_bytes,size)

    def lookup(self, key, prepared):
        entry = self.entries.get(key)
        if entry is not None and all(np.array_equal(prepared[name],entry[0][name],equal_nan=True)
                for name in self._geometry):
            self.hits += 1
            return entry
        self.misses += 1
        return None

    def store(self, key, prepared, viable, chunks, size):
        old = self.entries.get(key)
        if old is not None:
            self.bytes -= old[3]
        self.entries[key] = ({name:prepared[name].copy() for name in self._geometry},viable.copy(),chunks,size)
        self.bytes += size
        self.peak_bytes = max(self.peak_bytes,self.bytes)

    def telemetry(self):
        return dict(limit_bytes=self.maximum_bytes,peak_bytes=self.peak_bytes,hits=self.hits,
            misses=self.misses,reused_window_pairs=self.reused_window_pairs,
            action_projection_hits=self.projection_hits,
            action_projection_limit_bytes=self.maximum_projection_bytes,
            action_projection_peak_bytes=self.projection_peak_bytes)


class BboResponseInputs:
    """Common event axis and per-batch order projections for own/opp responses."""

    def __init__(self, artifacts):
        from .formal_factor_input import DEFAULT_FACTOR_INPUT_OPTIONS
        self.input_options = getattr(artifacts, 'input_options', DEFAULT_FACTOR_INPUT_OPTIONS)
        self._lifecycle_source = artifacts.lifecycle
        self.pair_context = getattr(artifacts, 'pair_stock_context', None)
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
        self.direction_axes={(changed,positive):np.flatnonzero((self.bid_changed==changed)&((self.delta>0)==positive))
            for changed in (False,True) for positive in (False,True)}
        self.strength = -np.expm1(-np.abs(self.delta) / (self.ask - self.bid))
        self.event_count = len(before)
        self._action_prestate = artifacts.event_prestate
        self._reset_variant_state()

    def for_variant(self, artifacts):
        if artifacts.lifecycle is not self._lifecycle_source or artifacts.event_prestate is not self._action_prestate:
            raise ValueError('BBO variants require the same lifecycle and event geometry')
        variant = copy(self)
        variant.input_options = artifacts.input_options
        variant.pair_context = artifacts.pair_stock_context
        variant._reset_variant_state()
        return variant

    def _reset_variant_state(self):
        self.window_features = None
        self.action_axis = None
        self.record_action_diagnostics = False
        self.whole_day_actions = False
        self.action_totals = dict(batch_action_groups=0, unique_actions=0, cross_batch_duplicate_actions=0)
        self.clear_batch()

    def _prepare_action_axis(self):
        if self.action_axis is not None:
            return
        axis_rows = np.rec.fromarrays((np.r_[_ns(self._action_prestate["ts"]), self.order_projection["submit_ts"]],
            np.r_[_number(self._action_prestate, "seq").astype(np.int64), self.order_projection["submit_seq"].astype(np.int64)]),
            names="timestamp,sequence")
        self.action_axis = np.unique(axis_rows)
        order_actions = np.rec.fromarrays((self.order_projection["submit_ts"],
            self.order_projection["submit_seq"].astype(np.int64)), names="timestamp,sequence")
        _, inverse, multiplicities = np.unique(order_actions, return_inverse=True, return_counts=True)
        self.duplicate_order_action_axis = np.zeros(len(self.action_axis), dtype=bool)
        duplicate_actions = order_actions[multiplicities[inverse] > 1]
        self.duplicate_order_action_axis[np.searchsorted(self.action_axis, duplicate_actions)] = True
        self.cancel_counts = None
        if {"event_leg", "action_order_id"} <= set(self._action_prestate):
            cancels = self._action_prestate.loc[self._action_prestate.event_leg.eq("cancel"),
                ["action_order_id", "seq", "ts"]].drop_duplicates()
            self.cancel_counts = cancels.groupby("action_order_id", sort=False).size().reindex(self.orders.index, fill_value=0).to_numpy()
        if njit:
            self._action_bitmap = Dict.empty(types.UniTuple(types.int64, 3), types.uint64)
            self._window_bitmap = Dict.empty(types.UniTuple(types.int64, 3), types.uint64)
        else:
            self._action_bitmap, self._window_bitmap = {}, {}
        self._unknown_actions, self._unknown_windows = set(), set()

    def clear_batch(self):
        self._cached_batch = None
        self._cached_profile = None
        self._cached_projection = None
        self._cached_support = None
        self._cached_support_groups = None
        self._cached_zero_penalty_support = None
        self._cached_zero_pair_batch = None
        self._cached_zero_pair_profile = None
        self._cached_zero_pairs = None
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

    def support_groups(self, prepared):
        if self._cached_support_groups is not None:
            return self._cached_support_groups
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
        self._cached_support_groups = representatives, group
        return self._cached_support_groups

    def prepare_support(self, prepared):
        if self._cached_support is not None:
            return self._cached_support
        positions = prepared["positions"]
        representatives, group = self.support_groups(prepared)
        score = prepared["scores"][positions]
        amplitudes = tuple(_group_amplitudes(np.clip(score * prepared[name], 0, 1), group, len(representatives))
            for name in ("aggressive", "retreat"))
        self._cached_support = representatives, amplitudes
        return self._cached_support

    def prepare_zero_penalty_support(self, prepared):
        if self._cached_zero_penalty_support is None:
            representatives, group = self.support_groups(prepared)
            score = prepared["scores"][prepared["positions"]]
            amplitudes = tuple(_zero_penalty_amplitudes(np.clip(score * prepared[name], 0, 1),
                group, len(representatives)) for name in ("aggressive", "retreat"))
            self._cached_zero_penalty_support = representatives, amplitudes
        return self._cached_zero_penalty_support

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

    def action_profile_key(self, params):
        quote = getattr(self.pair_context, 'quote_tick_metadata', None)
        return (params.c_price, params.c_quantity_reduction, params.c_queue_improvement,
            params.theta_marketability_ticks, self.input_options,
            getattr(quote, 'raw_units_per_tick', None), getattr(quote, 'metadata_hash', None),
            'replacement_action_profile_v1')

    def public_profiles(self, arrays, params, positions, profiles):
        if not self.input_options.public_order_behavior:
            return profiles
        from .formal_factor_input import public_response_profiles
        from .formal_response_engine import ResponseActionProfileSignature
        a = arrays.array
        signature = ResponseActionProfileSignature('replacement_action_profile_v1',
            params.c_price, params.c_quantity_reduction, params.c_queue_improvement,
            theta_marketability_ticks=params.theta_marketability_ticks)
        return public_response_profiles(self.pair_context, signature,
            cancel_ids=np.asarray(a('cancel_order_id'), np.int64)[positions],
            cancel_sequences=np.asarray(a('cancel_seq'), np.int64)[positions],
            replacement_ids=np.asarray(a('replacement_order_id'), np.int64)[positions],
            cancel_remaining=np.asarray(a('cancel_remaining_before'), float)[positions],
            profiles=profiles)

    def prepare_pairs(self, arrays, params):
        profile = self.action_profile_key(params)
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
        aggressive, retreat, _ = self.public_profiles(arrays, params, positions,
            (aggressive, retreat, np.zeros(len(positions))))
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
        self._cached_support_groups = None
        self._cached_zero_penalty_support = None
        self._cached_replacement_encoding = None
        self._cached_amplitude_encoding = {}
        self._cached_range_indexes = {}
        self._cached_group_priority = None
        return projection

    def prepare_zero_penalty_actions(self, arrays, params,*,canonical_order=True,compact_amplitudes=False):
        profile = self.action_profile_key(params),bool(canonical_order),bool(compact_amplitudes)
        if arrays is self._cached_zero_pair_batch and profile == self._cached_zero_pair_profile:
            return self._cached_zero_pairs
        a = arrays.array
        scores = np.asarray(a("edge_score"), dtype=float)
        positions = np.flatnonzero(np.isfinite(scores) & (scores > 0))
        if not len(positions) or not len(self.orders):
            return None
        selected=slice(None) if len(positions)==len(scores) else positions
        old = np.asarray(a("cancel_order_id"), dtype=np.int64)[selected]
        buy = np.asarray(a("side"))[selected] == "B"
        action_ts = np.minimum(_ns(a("cancel_ts"))[selected], _ns(a("replacement_submit_ts"))[selected])
        action_seq = np.minimum(np.asarray(a("cancel_seq"), dtype=np.int64)[selected],
                                np.asarray(a("replacement_submit_seq"), dtype=np.int64)[selected])
        cache=self.window_features
        keys=(positions,old,buy,action_ts,action_seq,np.asarray([canonical_order],dtype=bool))
        cached=cache.lookup_projection(self,keys) if cache is not None else None
        if cached is not None:
            representatives,groups,p=cached
            known=p['old_index']>=0
            locations=np.maximum(p['old_index'],0)
        else:
            representatives, groups = _canonical_action_groups(old, buy, action_ts, action_seq,
                canonical_order=canonical_order)
            locations = self.orders.index.get_indexer(old[representatives])
            known = locations >= 0
            locations = np.maximum(locations, 0)
            p = {name: self.order_projection[name][locations] for name in (
                "submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit")}
            p["is_limit"] = p["is_limit"] & known
            p.update(buy=buy[representatives], action_ts=action_ts[representatives],
                     action_seq=action_seq[representatives], old_id=old[representatives],
                     old_index=np.where(known, locations, -1))
            starts = np.searchsorted(self.ts, p["action_ts"] - 3_110_000_000, side="left")
            stops = np.searchsorted(self.ts, p["action_ts"], side="right")
            starts = np.maximum(starts, np.searchsorted(self.ts, p["submit_ts"], side="right"))
            stops = np.minimum(stops, np.searchsorted(self.ts, p["terminal_ts"], side="right"))
            if self.seq_monotonic:
                starts = np.maximum(starts, np.searchsorted(self.seq, p["submit_seq"], side="right"))
                stops = np.minimum(stops, np.searchsorted(self.seq, p["action_seq"], side="left"))
                terminal_stop = np.searchsorted(self.seq, np.where(np.isfinite(p["terminal_seq"]),
                    p["terminal_seq"], np.inf), side="right")
                stops = np.minimum(stops, terminal_stop)
            p.update(starts=starts, stops=np.maximum(starts, stops))
            if cache is not None:
                cache.store_projection(self,keys,representatives,groups,p)
        directed = np.asarray(a("directed_price_change_ticks"), dtype=float)[selected]
        aggressive = -np.expm1(-np.maximum(directed, 0) / params.c_price)
        from .formal_response_engine import response_retreat_profile_array
        retreat = response_retreat_profile_array(directed_price_change=directed,
            cancel_remaining_before=np.asarray(a("cancel_remaining_before"))[selected],
            replacement_submit_qty=np.asarray(a("replacement_submit_qty"))[selected],
            c_price=params.c_price, c_quantity_reduction=params.c_quantity_reduction)
        aggressive, retreat, _ = self.public_profiles(arrays, params, selected,
            (aggressive, retreat, np.zeros(len(positions))))
        amplitude_kernel=_zero_penalty_amplitude_summary if compact_amplitudes else _zero_penalty_amplitudes
        amplitudes = tuple(amplitude_kernel(np.clip(scores[selected] * action, 0, 1),
            groups, len(representatives)) for action in (aggressive, retreat))
        if self.record_action_diagnostics or self.whole_day_actions:
            self._prepare_action_axis()
            keys = np.rec.fromarrays((p["action_ts"], p["action_seq"]), names="timestamp,sequence")
            ranks = np.searchsorted(self.action_axis, keys)
            on_axis = ranks < len(self.action_axis)
            on_axis[on_axis] &= self.action_axis[ranks[on_axis]] == keys[on_axis]
            ranks = np.where(on_axis, ranks, -1).astype(np.int64)
            if self.record_action_diagnostics:
                duplicate = _register_action_bitmap(p["old_index"], p["buy"], ranks, self._action_bitmap)
                viable = p["is_limit"] & (p["old_price"] > 0) & (p["submit_ts"] != np.iinfo(np.int64).min)
                viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
                duplicate_window = np.zeros(len(known), dtype=bool)
                duplicate_window[viable] = _register_action_bitmap(p["old_index"][viable], p["buy"][viable], ranks[viable], self._window_bitmap)
                for group in np.flatnonzero((ranks < 0) | (p["old_index"] < 0)):
                    key = (int(p["old_id"][group]), bool(p["buy"][group]), int(p["action_ts"][group]), int(p["action_seq"][group]))
                    duplicate[group] = key in self._unknown_actions
                    self._unknown_actions.add(key)
                    if viable[group]:
                        duplicate_window[group] = key in self._unknown_windows
                        self._unknown_windows.add(key)
                    if len(self._unknown_actions) > 500_000:
                        raise MemoryError("BBO composite action statistics exceed their admission budget")
                self.action_totals["batch_action_groups"] += len(known)
                self.action_totals["unique_actions"] += int(np.count_nonzero(~duplicate))
                self.action_totals["cross_batch_duplicate_actions"] += int(np.count_nonzero(duplicate))
                p["duplicate_window"] = duplicate_window
            p["repeatable"] = np.ones(len(known), dtype=bool)
            if self.cancel_counts is not None:
                new_ts = _ns(a("replacement_submit_ts"))[selected][representatives]
                new_seq = np.asarray(a("replacement_submit_seq"), dtype=np.int64)[selected][representatives]
                singleton = known & (self.cancel_counts[locations] == 1) & (ranks >= 0)
                singleton &= (p["action_ts"] == new_ts) & (p["action_seq"] == new_seq)
                singleton &= ~self.duplicate_order_action_axis[np.maximum(ranks, 0)]
                p["repeatable"] = ~singleton
        self._cached_zero_pair_batch, self._cached_zero_pair_profile = arrays, profile
        self._cached_zero_pairs = p, amplitudes
        return self._cached_zero_pairs

    def support_windows(self, prepared, viable, *, own,amplitude_viability=None):
        """Enumerate the exact BBO side sub-axis, retaining original event IDs."""
        for groups, starts, stops, axis in self.support_ranges(prepared, viable,
                own=own, amplitude_viability=amplitude_viability):
            for group, event in _ragged_window_pairs(starts, stops):
                yield groups[group], axis[event]

    def support_ranges(self, prepared, viable, *, own, amplitude_viability=None):
        for buy in (True, False):
            lanes=((viable,self.changed_axes[buy==own]),) if amplitude_viability is None else tuple(
                (viable & active,self.direction_axes[buy==own,chase==buy])
                for chase,active in zip((True,False),amplitude_viability))
            for active,axis in lanes:
                groups = np.flatnonzero(active & (prepared["buy"] == buy))
                if not len(groups) or not len(axis):
                    continue
                starts = np.searchsorted(axis, prepared["starts"][groups], side="left")
                stops = np.searchsorted(axis, prepared["stops"][groups], side="left")
                yield groups, starts, stops, axis


def _positive_window_products(collectors,p,prepared,viable):
    first=collectors[0]
    inputs=first.inputs
    if (first.params.p!=1 or not inputs.seq_monotonic or not len(inputs.ts)
            or np.any(inputs.ts[1:]<inputs.ts[:-1])
            or np.any((inputs.seq < -2**52)|(inputs.seq > 2**52))
            or np.any((p['action_seq'] < -2**52)|(p['action_seq'] > 2**52))):
        return False
    start=np.minimum(p['starts'],len(inputs.ts)-1)
    with np.errstate(over='ignore',under='ignore',invalid='ignore'):
        cost=np.ceil(np.maximum((p['action_ts']-inputs.ts[start])/1e9,0)/first.params.theta_wall_seconds)
        cost+=np.ceil(np.maximum(p['action_seq']-inputs.seq[start]-1,0)/first.params.theta_events)+2
        lower=np.exp(-cost)*float(np.min(inputs.strength))
        for _,amplitudes in prepared:
            for values,offsets,maximum,minimum in amplitudes:
                needed=viable & (p['stops']>p['starts']) & (offsets[1:]>offsets[:-1])
                if np.any(~((lower[needed]*minimum[needed])>0)):
                    return False
    return True


def _counted_response_windows(collectors,p,prepared,viable,amplitude_viability,*,positive_products):
    from .formal_bbo_response_features import _window_tree,_window_counts,_pruned_ranges
    first=collectors[0]
    inputs=first.inputs
    if njit is None or not positive_products:
        return None
    lanes=[]
    window_pairs=0
    for buy in (True,False):
        for kind,chase in enumerate((True,False)):
            groups=np.flatnonzero(viable & (p['buy']==buy) & amplitude_viability[kind])
            axis=inputs.direction_axes[buy==first.own,chase==buy]
            if not len(groups) or not len(axis):
                continue
            starts=np.searchsorted(axis,p['starts'][groups],side='left')
            stops=np.searchsorted(axis,p['stops'][groups],side='left')
            window_pairs+=int(np.sum(stops-starts))
            lanes.append((buy,kind,groups,axis,starts,stops))
    if window_pairs<_PRUNED_MIN_WINDOW_PAIRS:
        return None
    counts=np.zeros(len(collectors),dtype=np.int64)
    eligible=0
    for buy,kind,groups,axis,starts,stops in lanes:
        quotes=inputs.ask[axis] if buy else inputs.bid[axis]
        low,high,_,leaves=_window_tree(quotes,np.empty((0,len(axis))))
        events=_window_counts(starts,stops,p['old_price'][groups],buy,quotes,low,high,leaves)
        eligible+=int(events.sum())
        for variant,(_,amplitudes) in enumerate(prepared):
            offsets=amplitudes[kind][1]
            counts[variant]+=np.sum(events*(offsets[groups+1]-offsets[groups]))

    def pairs():
        for buy,kind,groups,axis,starts,stops in lanes:
            maxima=np.vstack([amplitudes[kind][2][groups] for _,amplitudes in prepared])
            order=np.lexsort((-np.max(maxima,axis=0),p['action_ts'][groups]//_PRUNED_TIME_BUCKET_NS))
            for offset in range(0,len(order),_PRUNED_ACTION_BLOCK):
                positions=order[offset:offset+_PRUNED_ACTION_BLOCK]
                selected=groups[positions]
                left,right=int(starts[positions].min()),int(stops[positions].max())
                if right<=left:
                    continue
                events=axis[left:right]
                quotes=inputs.ask[events] if buy else inputs.bid[events]
                normalized=np.vstack([collector.best[0 if buy else 1,events]/inputs.strength[events]
                    for collector in collectors])
                low,high,minimum,leaves=_window_tree(quotes,normalized)
                group,begin,end=_pruned_ranges(starts[positions]-left,stops[positions]-left,
                    p['old_price'][selected],buy,p['action_ts'][selected],p['action_seq'][selected],
                    maxima[:,positions],inputs.ts[events],inputs.seq[events],quotes,low,high,minimum,leaves,
                    float(first.params.theta_wall_seconds),float(first.params.theta_events),
                    normalized,inputs.strength[events])
                for slot,event in _ragged_window_pairs(begin,end):
                    yield selected[group[slot]],events[event]
    return counts,pairs(),dict(counted_eligible_pairs=eligible,queried_window_pairs=window_pairs)


def consume_zero_penalty_variants(collectors, batches):
    """同源变体共享窗口和时间核，幅度、最大值及严格正计数独立归约。"""
    first=collectors[0]
    compatible=all(c.support_only and c.penalty==0. and not c.whole_day_actions
        and not c.record_action_diagnostics and c._finished is None
        and c.own==first.own and c.inputs._action_prestate is first.inputs._action_prestate
        and c.inputs._lifecycle_source is first.inputs._lifecycle_source
        and (c.params.theta_wall_seconds,c.params.theta_events,c.params.p)==
            (first.params.theta_wall_seconds,first.params.theta_events,first.params.p)
        for c in collectors)
    started=time.perf_counter()
    prepared=[c.inputs.prepare_zero_penalty_actions(a,c.params,canonical_order=False,compact_amplitudes=True)
        for c,a in zip(collectors,batches)] if compatible else []
    if prepared and all(p is not None for p in prepared):
        geometry=prepared[0][0]
        compatible=all(all(np.array_equal(geometry[name],p[0][name],equal_nan=True)
            for name in BboWindowFeatureCache._geometry) for p in prepared[1:])
    else:
        compatible=False
    if not compatible:
        for collector,batch in zip(collectors,batches):
            collector.consume(batch)
        return dict(shared_window_pairs=0,shared_window_chunks=0)
    p=prepared[0][0]
    viable=p['is_limit'] & (p['old_price']>0) & (p['submit_ts']!=np.iinfo(np.int64).min)
    viable &= np.logical_or.reduce([(a[0][2]>0)|(a[1][2]>0) for _,a in prepared])
    positive_products=_positive_window_products(collectors,p,prepared,viable)
    if not positive_products:
        prepared=[c.inputs.prepare_zero_penalty_actions(a,c.params,canonical_order=False)
            for c,a in zip(collectors,batches)]
    amplitude_viability=tuple(np.logical_or.reduce([a[kind][2]>0 for _,a in prepared]) for kind in (0,1))
    pairs=chunks=0
    counted=_counted_response_windows(collectors,p,prepared,viable,amplitude_viability,
        positive_products=positive_products)
    telemetry={}
    reductions=[amplitudes for _,amplitudes in prepared]
    settings = current_pair_native_execution()
    native = settings.enabled and not settings.production_algorithms
    if counted is None:
        windows=(first.inputs.support_windows(p,viable,own=first.own,amplitude_viability=amplitude_viability)
            if native else first._compute_weighted_action_windows(p,viable,amplitude_viability=amplitude_viability))
    else:
        counts,raw,telemetry=counted
        for collector,count in zip(collectors,counts):
            collector.positive_count+=int(count)
        zero_offsets=np.zeros(len(p['buy'])+1,dtype=np.int64)
        reductions=[tuple((a[0],zero_offsets,a[2],a[3]) for a in amplitudes) for _,amplitudes in prepared]
        windows=raw if native else first._weight_action_windows(p,raw)
    for window in windows:
        if native:
            edge,event=window
            counts,eligible=reduce_bbo_support(collectors,p,edge,event,reductions)
            pairs+=eligible
            chunks+=1
            for collector,count in zip(collectors,counts):
                collector.positive_count+=int(count)
            continue
        edge,event,chase,weighted=window
        pairs+=len(edge)
        chunks+=1
        reduce = _reduce_zero_penalty_responses
        if settings.enabled and settings.production_algorithms:
            from .formal_pair_native_batch import reduce_weighted_bbo_support
            reduce = reduce_weighted_bbo_support
        for collector,amplitudes in zip(collectors,reductions):
            collector.positive_count+=int(reduce(
                collector.best,p['buy'],edge,event,chase,weighted,*amplitudes))
    elapsed=(time.perf_counter()-started)/len(collectors)
    for collector in collectors:
        collector.elapsed+=elapsed
        if collector._owns_inputs:
            collector.inputs.clear_batch()
    if counted is not None:
        telemetry['pruned_window_pairs']=telemetry['counted_eligible_pairs']-pairs
    return dict(shared_window_pairs=pairs,shared_window_chunks=chunks,**telemetry)


class BboResponseCollector:
    """Consume every eligible residual/no-price pair before local-best pruning.

    Calibration retains one maximum per real event and response side. Scoring
    retains event/replacement edges above the common frozen penalty; neither
    mode retains the raw pair stream.
    """

    def __init__(self, artifacts, params, *, support_only=False, inputs=None,
                 whole_day_actions=False, action_cache_max_bytes=512 * 1024**2,
                 maximum_day_actions=4_000_000, record_action_diagnostics=False):
        self.params = params
        self.general_range_index = False
        self.support_only = support_only
        self.own = params.registered_logic == "best_quote_response_own_bbo"
        if params.registered_logic not in {"best_quote_response_own_bbo", "best_quote_response_opposite_bbo"}:
            raise ValueError("unknown BBO response specification")
        self.penalty = float(params.lambda42)
        if whole_day_actions and (not support_only or self.penalty != 0.):
            raise ValueError("whole-day actions require zero-penalty calibration supports")
        if action_cache_max_bytes < 0:
            raise ValueError("action cache budget must be nonnegative")
        self.whole_day_actions = bool(whole_day_actions)
        self.action_cache_max_bytes = int(action_cache_max_bytes)
        self.maximum_day_actions = int(maximum_day_actions)
        self._day_actions = {}
        self._action_cache_bytes = 0
        self.action_diagnostics = dict(batch_action_groups=0, unique_actions=0,
            cross_batch_duplicate_actions=0, window_traversals=0,
            repeated_window_traversals=0, window_pairs=0, repeated_window_pairs=0,
            cached_window_bytes=0, regenerated_window_traversals=0)
        self.inputs = inputs if inputs is not None else BboResponseInputs(artifacts)
        self.record_action_diagnostics = bool(record_action_diagnostics)
        self.inputs.record_action_diagnostics |= self.record_action_diagnostics
        self.inputs.whole_day_actions |= self.whole_day_actions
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
        self.graph_coverage = None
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
        if self.support_only and self.penalty == 0.0:
            prepared = self.inputs.prepare_zero_penalty_actions(arrays, self.params)
            if prepared is None:
                return
            if self.whole_day_actions:
                self._accumulate_day_actions(*prepared)
            else:
                if self.record_action_diagnostics:
                    self._record_batch_actions(*prepared)
                self._consume_actions(*prepared, zero_penalty_support=True)
        else:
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
        zero_penalty_support = self.support_only and self.penalty == 0.0
        representatives, amplitudes = (self.inputs.prepare_zero_penalty_support(prepared)
            if zero_penalty_support else self.inputs.prepare_support(prepared))
        p = {name: prepared[name][representatives] for name in (
            "submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit",
            "buy", "action_ts", "action_seq", "starts", "stops")}
        self._consume_actions(p, amplitudes, zero_penalty_support=zero_penalty_support, prepared=prepared)

    def _consume_actions(self, p, amplitudes, *, zero_penalty_support, prepared=None):
        viable = p["is_limit"] & (p["old_price"] > 0) & (p["submit_ts"] != np.iinfo(np.int64).min)
        viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
        product_ranges = getattr(self._accumulator, "product_ranges", _product_ranges)
        graph_options = ({}, {}) if self.graph_coverage is None else self.graph_coverage(prepared, amplitudes)
        settings = current_pair_native_execution()
        if zero_penalty_support and settings.enabled and not settings.production_algorithms:
            for edge,event in self.inputs.support_windows(p,viable,own=self.own):
                counts,_=reduce_bbo_support((self,),p,edge,event,(amplitudes,))
                self.positive_count+=int(counts[0])
            return
        for edge, event, chase, weighted in self._weighted_action_windows(p, viable):
            if zero_penalty_support and njit is not None:
                reduce = _reduce_zero_penalty_responses
                if settings.enabled and settings.production_algorithms:
                    from .formal_pair_native_batch import reduce_weighted_bbo_support
                    reduce = reduce_weighted_bbo_support
                self.positive_count += int(reduce(
                    self.best, p["buy"], edge, event, chase, weighted, *amplitudes))
                continue
            response = weighted * np.where(chase, amplitudes[0][2][edge], amplitudes[1][2][edge])
            _update_response_best(self.best, p["buy"], edge, event, response)
            for kind, wanted in enumerate((True, False)):
                use = chase == wanted
                if zero_penalty_support:
                    values, offsets, _, minimum = amplitudes[kind]
                    self.positive_count += int(_zero_penalty_product_count(values, offsets, minimum,
                        edge[use], weighted[use]))
                    continue
                values, offsets, _, sources = amplitudes[kind]
                positive_count, rejected_count, starts, stops = product_ranges(values, offsets, edge[use], weighted[use], self.penalty)
                self.positive_count += int(positive_count)
                self.rejected_count += int(rejected_count)
                if self.support_only:
                    continue
                events, kernels = event[use], weighted[use]
                candidate_count = int(positive_count) - int(rejected_count)
                indexed = False
                use_range_index = (getattr(self._accumulator, "supports_range_index", True)
                    and not getattr(self._accumulator, "prefer_direct_ranges", False))
                if candidate_count >= _INDEXED_MIN_CANDIDATES and use_range_index:
                    monotone = _ranges_have_monotone_kernels(starts, stops, events, kernels,
                        edge[use], self.inputs.group_priority(prepared)[1])
                    if monotone or self.general_range_index:
                        index = self.inputs.range_index(prepared, kind)
                        nonempty = stops > starts
                        indexed = candidate_count >= getattr(self,'range_index_min_density',_INDEXED_MIN_DENSITY) * index.query_row_upper_bound(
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
                            if use_range_index else None, **graph_options[kind])
                else:
                    self.traversal_diagnostics["direct_candidates"] += candidate_count
                    self._accumulator.append_ranges(starts, stops, events, kernels, values, sources, prepared,
                        **graph_options[kind])

    def _weighted_action_windows(self, p, viable):
        cache = self.inputs.window_features
        if cache is None or not cache.maximum_bytes or not self.support_only or self.penalty!=0.:
            yield from self._compute_weighted_action_windows(p,viable)
            return
        key = (self.own,float(self.params.theta_wall_seconds),float(self.params.theta_events),float(self.params.p))
        entry = cache.lookup(key,p)
        if entry is not None:
            _,covered,chunks,_ = entry
            covered_is_viable = bool(np.all(viable[covered]))
            for chunk in chunks:
                if covered_is_viable:
                    cache.reused_window_pairs += len(chunk[0])
                    yield chunk
                    continue
                use = viable[chunk[0]]
                cache.reused_window_pairs += int(np.count_nonzero(use))
                if use.all():
                    yield chunk
                elif use.any():
                    yield tuple(array[use] for array in chunk)
            yield from self._compute_weighted_action_windows(p,viable & ~covered)
            return
        size = viable.nbytes+sum(p[name].nbytes for name in cache._geometry)
        chunks = [] if cache.bytes+size <= cache.maximum_bytes else None
        for chunk in self._compute_weighted_action_windows(p,viable):
            if chunks is not None:
                size += sum(array.nbytes for array in chunk)
                if cache.bytes+size <= cache.maximum_bytes:
                    chunks.append(tuple(array.copy() for array in chunk))
                else:
                    chunks = None
            yield chunk
        if chunks is not None:
            cache.store(key,p,viable,chunks,size)

    def _compute_weighted_action_windows(self, p, viable,*,amplitude_viability=None):
        linear_windows = self._accumulator.linear_windows
        if linear_windows is not None and self.params.p == 1 and njit is not None:
            ranges = self.inputs.support_ranges(p, viable, own=self.own, amplitude_viability=amplitude_viability)
            for edge, event, chase, exponent in linear_windows(
                    self.inputs, p, ranges, self.params.theta_wall_seconds, self.params.theta_events):
                np.exp(exponent, out=exponent)
                np.multiply(self.strength[event], exponent, out=exponent)
                yield edge, event, chase, exponent
            return
        yield from self._weight_action_windows(p,self.inputs.support_windows(p,viable,
            own=self.own,amplitude_viability=amplitude_viability))

    def _weight_action_windows(self,p,windows):
        for edge,event in windows:
            if njit is not None and self.params.p == 1:
                edge, event, chase, exponent = _linear_response_features(edge, event,
                    self.bid_changed, self.bid, self.ask, self.ts, self.seq, self.own,
                    p["buy"], p["old_price"], p["submit_seq"], p["submit_ts"], p["terminal_ts"],
                    p["terminal_seq"], p["action_seq"], p["action_ts"], self.delta,
                    float(self.params.theta_wall_seconds), float(self.params.theta_events))
                kernel = np.exp(exponent,out=exponent)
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
            weighted = np.multiply(self.strength[event],kernel,out=kernel)
            yield edge, event, chase, weighted

    def _record_batch_actions(self, p, amplitudes):
        viable = p["is_limit"] & (p["old_price"] > 0) & (p["submit_ts"] != np.iinfo(np.int64).min)
        viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
        keys = {}
        if self.whole_day_actions:
            for group in np.flatnonzero(viable & p["repeatable"]):
                key = (int(p["old_id"][group]), bool(p["buy"][group]),
                       int(p["action_ts"][group]), int(p["action_seq"][group]))
                keys[int(group)] = key
                if key not in self._day_actions:
                    if len(self._day_actions) >= self.maximum_day_actions:
                        raise MemoryError("reusable BBO action metadata exceeds its admission budget")
                    self._day_actions[key] = {}
        if not self.record_action_diagnostics:
            return keys, viable
        diagnostics = self.action_diagnostics
        diagnostics.update(self.inputs.action_totals)
        traversed = viable.copy()
        if self.whole_day_actions:
            for group, key in keys.items():
                traversed[group] = "histograms" not in self._day_actions[key]
        diagnostics["window_traversals"] += int(np.count_nonzero(traversed))
        diagnostics["repeated_window_traversals"] += int(np.count_nonzero(viable & p["duplicate_window"]))
        for buy in (False, True):
            positions = np.flatnonzero(viable & (p["buy"] == buy))
            axis = self.inputs.changed_axes[buy == self.own]
            pairs = np.searchsorted(axis, p["stops"][positions], side="left") - np.searchsorted(axis, p["starts"][positions], side="left")
            diagnostics["window_pairs"] += int(pairs[traversed[positions]].sum())
            diagnostics["repeated_window_pairs"] += int(pairs[p["duplicate_window"][positions]].sum())
        return keys, viable

    def _accumulate_day_actions(self, p, amplitudes):
        keys, viable = self._record_batch_actions(p, amplitudes)
        singleton = viable & ~p["repeatable"]
        if singleton.any():
            # 唯一新单动作只出现一次，立即计算与全日最大归约等价。
            narrowed = dict(p)
            narrowed["is_limit"] = p["is_limit"] & singleton
            self._consume_actions(narrowed, amplitudes, zero_penalty_support=True)
        fresh = np.zeros(len(viable), dtype=bool)
        for group, key in keys.items():
            fresh[group] = "histograms" not in self._day_actions[key]
        pieces = {int(group): [] for group in np.flatnonzero(fresh)}
        for edge, event, chase, weighted in self._weighted_action_windows(p, fresh):
            positive = np.isfinite(weighted) & (weighted > 0.)
            edge, event, chase, weighted = edge[positive], event[positive], chase[positive], weighted[positive]
            boundaries = np.r_[0, np.flatnonzero(edge[1:] != edge[:-1]) + 1, len(edge)]
            for start, stop in zip(boundaries[:-1], boundaries[1:]):
                if stop > start:
                    pieces[int(edge[start])].append((event[start:stop], chase[start:stop], weighted[start:stop]))
        for group, runs in pieces.items():
            entry = self._day_actions[keys[group]]
            vectors = tuple(np.concatenate([run[column] for run in runs]) if runs else
                            np.empty(0, dtype=(np.int64, bool, np.float64)[column]) for column in range(3))
            histograms = []
            for wanted in (True, False):
                weights = vectors[2][vectors[1] == wanted]
                thresholds, counts = np.unique(_positive_product_thresholds(weights), return_counts=True)
                histograms.append((thresholds, np.cumsum(counts, dtype=np.int64)))
            entry["histograms"] = tuple(histograms)
            entry["maximum"] = np.zeros(2)
            entry["parameters"] = {name: value[group].item() for name, value in p.items()
                                   if name not in {"duplicate_window", "repeatable", "old_index"}}
            size = sum(vector.nbytes for vector in vectors)
            entry["windows"] = None
            if self._action_cache_bytes + size <= self.action_cache_max_bytes:
                for vector in vectors:
                    vector.setflags(write=False)
                entry["windows"] = vectors
                self._action_cache_bytes += size
        self.action_diagnostics["cached_window_bytes"] = self._action_cache_bytes
        for group, key in keys.items():
            entry = self._day_actions[key]
            for kind in (0, 1):
                values, offsets, maximum, minimum = amplitudes[kind]
                entry["maximum"][kind] = max(entry["maximum"][kind], maximum[group])
                thresholds, cumulative = entry["histograms"][kind]
                self.positive_count += int(_histogram_product_count(values, int(offsets[group]),
                    int(offsets[group + 1]), minimum[group], thresholds, cumulative))

    def _finish_day_actions(self):
        for entry in self._day_actions.values():
            if "histograms" not in entry:
                continue
            p = {name: np.asarray([value]) for name, value in entry["parameters"].items()}
            windows = entry["windows"]
            if windows is None:
                self.action_diagnostics["regenerated_window_traversals"] += 1
                parts = [(event, chase, weighted) for _, event, chase, weighted in
                         self._weighted_action_windows(p, np.asarray([True]))]
            else:
                parts = [windows]
            for event, chase, weighted in parts:
                response = weighted * np.where(chase, entry["maximum"][0], entry["maximum"][1])
                _update_response_best(self.best, p["buy"], np.zeros(len(event), dtype=np.int64), event, response)
        self._day_actions.clear()
        self._action_cache_bytes = 0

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
        if self.whole_day_actions:
            response_started = time.perf_counter()
            self._finish_day_actions()
            self.elapsed += time.perf_counter() - response_started
        else:
            self._day_actions.clear()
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
        if self.support_only:
            self.best.setflags(write=False)
        self._finished = BboMatchingResult(result, self.best[self.best > 0], {
            "registered_logic": self.params.registered_logic,
            "single_side_bbo_events": len(self.ts), "observable_transition_candidates": self.event_count,
            "positive_response_candidates": self.positive_count, "penalty_rejected_candidates": self.rejected_count,
            "matching_graph_edges": graph_edges, "matched_edges": len(result),
            "traversal_diagnostics": dict(self.traversal_diagnostics),
            "action_diagnostics": dict(self.action_diagnostics),
            "graph_storage": self._storage_telemetry,
            "response_seconds": self.elapsed, "matching_seconds": time.perf_counter() - started},
            event_best=self.best if self.support_only else None)
        # Later scorers need selected edges and event support, not the candidate graph.
        self.edges = self.edges.iloc[:0].copy()
        return self._finished

    def export_graph(self):
        """Transfer bounded graph winners before the global matching step."""
        if self._finished is not None or self._edge_runs or self.whole_day_actions or self.record_action_diagnostics:
            raise ValueError("BBO graph export requires an unfinished production collector")
        graph = (self._accumulator._complete_graph()
                 if hasattr(self._accumulator, "_complete_graph") else self._accumulator)
        order = np.argsort(graph.data[8, :graph.count], kind="stable")
        return dict(data=graph.data[:, order].copy(), scores=graph.scores[order].copy(),
            source_count=self._accumulator.source_count, best=self.best.copy(),
            positive_count=self.positive_count, rejected_count=self.rejected_count,
            traversal_diagnostics=dict(self.traversal_diagnostics), elapsed=self.elapsed)

    def merge_graph(self, graph):
        if self._finished is not None or self.support_only or self._edge_runs:
            raise ValueError("BBO graph merge requires an unfinished production collector")
        if graph["best"].shape != self.best.shape:
            raise ValueError("BBO shard graph belongs to a different event axis")
        if not isinstance(self._accumulator, BboEdgeAccumulator):
            if self._accumulator.count:
                raise ValueError("BBO graph merge must start before candidate consumption")
            self._accumulator = BboEdgeAccumulator()
        self._accumulator.merge_graph(graph["data"], graph["scores"], graph["source_count"])
        np.maximum(self.best, graph["best"], out=self.best)
        self.positive_count += graph["positive_count"]
        self.rejected_count += graph["rejected_count"]
        self.elapsed += graph["elapsed"]
        for name, value in graph["traversal_diagnostics"].items():
            self.traversal_diagnostics[name] += value

    def retained_bytes(self):
        histograms = sum(array.nbytes for entry in self._day_actions.values()
                         for pair in entry.get("histograms", ()) for array in pair)
        return histograms + self._action_cache_bytes + self.best.nbytes + self._accumulator.retained_bytes() + int(self.edges.memory_usage(index=True, deep=True).sum()) + sum(int(run.memory_usage(index=True, deep=True).sum()) for run in self._edge_runs if run is not None) + (0 if self._finished is None else int(self._finished.matches.memory_usage(index=True, deep=True).sum()) + self._finished.best_positive.nbytes)
