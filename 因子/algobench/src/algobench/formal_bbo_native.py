"""BBO 完整唯一边图的原生更新；沿用现有容量、来源序号和输出展开。"""
import ctypes as ct

import numpy as np

from .formal_pair_native import _I, _P, _array, _pointer, current_native_library, current_pair_native_execution


class _Graph(ct.Structure):
    _fields_ = [(name, _P) for name in ('slots', 'data', 'scores')] + [
        (name, _I) for name in ('count', 'capacity', 'slot_count', 'slot_width')]


def _graph(slots, data, scores, count):
    for values, dtypes in ((slots, (np.int32, np.uint32, np.int64)), (data, (np.int64,)), (scores, (np.float64,))):
        if values is not None and (values.dtype not in dtypes or not values.flags.c_contiguous
                or not values.flags.writeable):
            raise ValueError('native BBO graph state must be typed writable contiguous arrays')
    if data.ndim != 2 or data.shape[0] != 9 or scores is not None and scores.shape != (data.shape[1],):
        raise ValueError('native BBO graph state has invalid shape')
    slot_width = -4 if slots.dtype == np.uint32 else slots.itemsize
    return _Graph(_pointer(slots), _pointer(data), None if scores is None else _pointer(scores),
        count, data.shape[1], len(slots), slot_width)


def _pointers(arrays):
    return (_P*len(arrays))(*(None if a is None else _pointer(a) for a in arrays))


def _workspace(arrays):
    if sum(a.nbytes for a in arrays if a is not None) > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native BBO input workspace exceeds the configured bound')


def rehash_edges(slots, data, count):
    native = current_native_library()
    graph = _graph(slots, data, None, count)
    native.check(native.library.pair_bbo_graph_rehash(ct.byref(graph)))


def accumulate_edges(slots, data, scores, count, event, side, replacement, score,
        action_ts, action_seq, cancel, new_ts, new_seq, source_offset, *, ordinals=None):
    native = current_native_library()
    graph = _graph(slots, data, scores, count)
    rows = len(event)
    integers = [_array(a, np.int64, rows) for a in (event, side, replacement, action_ts,
        action_seq, cancel, new_ts, new_seq)]
    values = _array(score, np.float64, rows)
    ordinal = None if ordinals is None else _array(ordinals, np.int64, rows)
    _workspace([*integers, values, ordinal])
    native.check(native.library.pair_bbo_graph_edges(ct.byref(graph), rows, source_offset,
        _pointers(integers), _pointer(values), None if ordinal is None else _pointer(ordinal)))
    return int(graph.count)


def merge_graph_edges(slots, data, scores, count, incoming, values, source_offset):
    return accumulate_edges(slots, data, scores, count, incoming[0], incoming[1], incoming[2], values,
        incoming[3], incoming[4], incoming[5], incoming[6], incoming[7], source_offset, ordinals=incoming[8])


def _range_inputs(starts, stops, events, kernels, values, sources, positions, buy, new_id,
        action_ts, action_seq, old_id, new_ts, new_seq, row_codes=None, order=None, offsets=None):
    integers = [None if a is None else _array(a, np.int64) for a in
        (starts, stops, events, sources, positions, new_id, action_ts, action_seq, old_id,
            new_ts, new_seq, row_codes, order, offsets)]
    floating = [None if a is None else _array(a, np.float64) for a in (kernels, values)]
    buy = _array(buy, np.uint8)
    _workspace([*integers, *floating, buy])
    return integers, floating, buy


def accumulate_ranges(slots, data, scores, count, starts, stops, events, kernels,
        values, sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        candidate, amplitude, limit, source_offset, *, graph_coverage=None):
    native = current_native_library()
    graph = _graph(slots, data, scores, count)
    integers, floating, buy = _range_inputs(starts, stops, events, kernels, values, sources,
        positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq)
    state = np.array((candidate, amplitude, 0, -1, 0, 0), np.int64)
    _advance_ranges(native, graph, len(starts), limit, source_offset, 0, integers, floating, buy,
                    None, None, None, state, graph_coverage)
    return int(graph.count), *map(int, state[:3])


def accumulate_event_ranges(slots, data, scores, count, starts, stops, events, kernels,
        values, sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        row_codes, order, offsets, local, local_scores, ordinals, touched, present,
        candidate, amplitude, limit, source_offset, current_event, used, *, graph_coverage=None):
    native = current_native_library()
    graph = _graph(slots, data, scores, count)
    integers, floating, buy = _range_inputs(starts, stops, events, kernels, values, sources,
        positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq, row_codes, order, offsets)
    state = np.array((candidate, amplitude, 0, current_event, used, 0), np.int64)
    _advance_ranges(native, graph, len(order), limit, source_offset, 1, integers, floating, buy,
                    _pointers((local, ordinals, touched)), _pointer(local_scores), _pointer(present),
                    state, graph_coverage)
    return int(graph.count), *map(int, state[:5])


def _advance_ranges(native, graph, windows, limit, source_offset, event_mode, integers, floating,
                    buy, work, local_scores, present, state, coverage):
    args = (ct.byref(graph), windows, limit, source_offset, event_mode, _pointers(integers),
            _pointers(floating), _pointer(buy), work, local_scores, present, _pointer(state))
    if coverage is None:
        native.check(native.library.pair_bbo_graph_ranges(*args))
        return
    ranks, positions, counters = coverage
    ranks = _array(ranks, np.int64, len(floating[1])+1)
    positions = _array(positions, np.int64, int(ranks[-1]))
    _workspace([*integers, *floating, buy, ranks, positions])
    native.check(native.library.pair_bbo_graph_covered_ranges_v3(*args, _pointer(ranks), _pointer(positions)))
    counters[0] += int(state[5])


def flush_event_edges(slots, data, scores, count, event, local, local_scores, ordinals,
        touched, used, present, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq):
    native = current_native_library()
    graph = _graph(slots, data, scores, count)
    integers, _, buy = _range_inputs(None, None, None, None, None, None,
        positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq)
    native.check(native.library.pair_bbo_graph_flush(ct.byref(graph), event, used, _pointers(integers),
        _pointer(buy), _pointers((local, ordinals, touched)), _pointer(local_scores), _pointer(present)))
    return int(graph.count)


def accumulate_indexed_edges(slots, data, scores, count, event, winners, values, ordinals,
        sources, positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq):
    native = current_native_library()
    graph = _graph(slots, data, scores, count)
    integers, _, buy = _range_inputs(None, None, None, None, None, sources,
        positions, buy, new_id, action_ts, action_seq, old_id, new_ts, new_seq)
    winners = _array(winners, np.int64)
    values, ordinals = _array(values, np.float64, len(winners)), _array(ordinals, np.int64, len(winners))
    native.check(native.library.pair_bbo_graph_indexed(ct.byref(graph), len(winners), event,
        _pointer(winners), _pointer(values), _pointer(ordinals), _pointers(integers), _pointer(buy)))
    return int(graph.count)


def accumulate_intervals(slots, row_starts, row_stops, row_offsets, row_origins, event_codes, event_sides,
        data, scores, count, fallback_slots, fallback_data, fallback_scores, fallback_count,
        starts, stops, events, kernels, values, sources, row_codes, sides,
        positions, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        candidate, amplitude, limit, source_offset, multiply, tiles, *, striped=False):
    native = current_native_library()
    direct = _graph(np.empty(0, np.int64), data, scores, count)
    fallback = _graph(fallback_slots, fallback_data, fallback_scores, fallback_count)
    integers, floating, _ = _range_inputs(starts, stops, events, kernels, values, sources,
        positions, np.empty(0, np.uint8), new_id, action_ts, action_seq, old_id, new_ts, new_seq, row_codes)
    grid = [_array(a, np.int64) for a in (row_starts, row_stops, row_offsets, row_origins, event_codes)]
    bounds = populations = None
    if tiles is not None:
        offsets, lower, filled = tiles
        grid.append(_array(offsets, np.int64))
        bounds, populations = _pointer(lower), _pointer(filled)
    event_sides, sides = _array(event_sides, np.int8), _array(sides, np.int8)
    if slots.dtype != np.int32 or not slots.flags.c_contiguous or not slots.flags.writeable:
        raise ValueError('native BBO interval slots must be writable contiguous int32')
    state = np.zeros(10, np.int64)
    state[:2] = candidate, amplitude
    arguments = (ct.byref(direct), ct.byref(fallback),
        _pointer(slots), _pointers(grid), _pointer(event_sides), _pointers(integers), _pointers(floating),
        _pointer(sides), len(starts), limit, source_offset, int(multiply))
    if striped:
        accumulate = getattr(native.library, 'pair_bbo_graph_striped_side_intervals', None)
        if accumulate is None:
            raise ValueError('BBO 连续区间试算需要原生连续区间接口')
        native.check(accumulate(*arguments, _pointer(state)))
    else:
        native.check(native.library.pair_bbo_graph_side_intervals(
            *arguments, bounds, populations, _pointer(state)))
    return int(direct.count), int(fallback.count), *map(int, state)
