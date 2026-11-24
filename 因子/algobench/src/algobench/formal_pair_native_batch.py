"""在生产批次的数组内核边界调用 C++，保留公共分组、剪枝与数学运算。"""
import ctypes as ct

import numpy as np

from .formal_pair_native import (
    _Amplitude, _BboVariant, _I, _P, _array, _pointer,
    current_native_library, current_pair_native_execution,
)
from .formal_primitives import DEFAULT_RAGGED_PAIR_BATCH


def _pointers(arrays):
    return (_P * len(arrays))(*(_pointer(value) for value in arrays))


class _NumpyLoop(ct.Structure):
    _fields_ = [(name, _P) for name in ('loop', 'context', 'auxdata')] + [
        ('requires_pyapi', ct.c_uint8), ('no_floatingpoint_errors', ct.c_uint8)]


VERIFIED_NUMPY_MATH_VERSION = '2.4.6'


def numpy_math_loops(*, include_expm1=False):
    """为配对内核提供冻结 float64 数学实现，并保留其运行依赖。"""
    if current_pair_native_execution().enabled:
        native = current_native_library()
        if native.frozen_math_loops is not None:
            count = 5 if include_expm1 else 4
            return (_P * count)(*native.frozen_math_loops[:count]), (native,)
    if np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        raise RuntimeError('production native math requires the verified NumPy 2.4.6 capsule ABI')
    get_pointer = ct.pythonapi.PyCapsule_GetPointer
    get_pointer.argtypes = [ct.py_object, ct.c_char_p]
    get_pointer.restype = _P
    capsules, pointers = [], []
    operations = (np.exp, np.log, np.sqrt, np.power)
    if include_expm1:
        operations = (*operations, np.expm1)
    for operation in operations:
        dtypes = (np.dtype('float64'),) * (operation.nin + 1)
        resolved, capsule = operation._resolve_dtypes_and_context(dtypes)
        strides = (8, 0, 8) if operation.nin == 2 else (8, 8)
        operation._get_strided_loop(capsule, fixed_strides=strides)
        pointer = get_pointer(capsule, b'numpy_1.24_ufunc_call_info')
        info = _NumpyLoop.from_address(pointer)
        if resolved != dtypes or info.requires_pyapi or not info.loop:
            raise RuntimeError('production native math requires a GIL-free float64 ufunc loop')
        capsules.append(capsule)
        pointers.append(pointer)
    return (_P * len(pointers))(*pointers), tuple(capsules)


def _workspace(arrays):
    if sum(value.nbytes for value in arrays) > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native production batch workspace exceeds the configured bound')


def response_range_winners(weighted, levels, left, right, sides, rule, block_size, events):
    native = current_native_library()
    weighted = np.ascontiguousarray(weighted, dtype=np.float64)
    levels = np.ascontiguousarray(levels)
    if levels.dtype not in (np.dtype('int32'), np.dtype('int64')):
        raise ValueError('response sparse index must use int32 or int64')
    left, right, sides = _array(left, np.int64), _array(right, np.int64), _array(sides, np.int8)
    if (weighted.ndim != 3 or weighted.shape[0] != 2 or weighted.shape[2] != events
            or levels.ndim != 4 or levels.shape[1:3] != weighted.shape[:2]
            or not 0 <= rule < weighted.shape[1] or block_size <= 0
            or left.shape != right.shape or left.shape != sides.shape
            or np.any(left < 0) or np.any(right > events)):
        raise ValueError('response range arrays have invalid axes')
    output = np.empty(len(left), np.int64)
    _workspace((weighted, levels, left, right, sides, output))
    native.check(native.library.pair_response_range(len(left), events, weighted.shape[1],
        levels.shape[3], block_size, levels.dtype.itemsize, rule,
        *(_pointer(value) for value in (weighted, levels, left, right, sides, output))))
    return output


def response_excluding_winners(weighted, left, right, sides, cancel, replacement, offsets, triggers, rule):
    native = current_native_library()
    weighted = np.ascontiguousarray(weighted, dtype=np.float64)
    integers = [_array(value, np.int64) for value in (left, right, cancel, replacement, offsets, triggers)]
    sides = _array(sides, np.int8)
    rows = len(left)
    if (weighted.ndim != 3 or weighted.shape[0] != 2 or not 0 <= rule < weighted.shape[1]
            or any(len(value) != rows for value in (integers[1], integers[2], integers[3], sides))
            or len(integers[4]) != weighted.shape[2] + 1
            or np.any(integers[0] < 0) or np.any(integers[1] > weighted.shape[2])
            or np.any(sides < 0) or np.any(sides > 1)):
        raise ValueError('response exclusion arrays have invalid axes')
    output = np.empty(rows, np.int64)
    _workspace((weighted, *integers, sides, output))
    native.check(native.library.pair_response_excluding(rows, weighted.shape[2], weighted.shape[1], rule,
        *(_pointer(value) for value in (weighted, integers[0], integers[1], sides,
            integers[2], integers[3], integers[4], integers[5], output))))
    return output


def reduce_weighted_bbo_support(best, buy, edge, event, chase, weighted, aggressive, retreat):
    native = current_native_library()
    if best.dtype != np.float64 or best.ndim != 2 or best.shape[0] != 2 or not best.flags.c_contiguous or not best.flags.writeable:
        raise ValueError('BBO support state must be a writable contiguous float64 event array')
    edge, event = _array(edge, np.int64), _array(event, np.int64)
    buy, chase = _array(buy, np.uint8), _array(chase, np.uint8)
    weighted = _array(weighted, np.float64, len(edge))
    if (len(event) != len(edge) or len(chase) != len(edge) or np.any(edge < 0)
            or np.any(edge >= len(buy)) or np.any(event < 0) or np.any(event >= best.shape[1])):
        raise ValueError('BBO support indices are outside the prepared axes')
    retained, amplitudes = [], []
    for values, offsets, maximum, minimum in (aggressive, retreat):
        arrays = (_array(values, np.float64), _array(offsets, np.int64, len(buy) + 1),
            _array(maximum, np.float64, len(buy)), _array(minimum, np.float64, len(buy)))
        retained.extend(arrays)
        amplitudes.append(_Amplitude(*(_pointer(value) for value in arrays), len(arrays[0])))
    state = _BboVariant(*amplitudes, _pointer(best))
    positive = np.empty(1, np.int64)
    _workspace((best, edge, event, buy, chase, weighted, *retained))
    native.check(native.library.pair_bbo_weighted_support(len(edge), best.shape[1],
        *(_pointer(value) for value in (edge, event, buy, chase, weighted)), ct.byref(state), _pointer(positive)))
    return int(positive[0])


def bbo_product_ranges(values, offsets, groups, kernels, penalty):
    native = current_native_library()
    values, offsets = _array(values, np.float64), _array(offsets, np.int64)
    groups = _array(groups, np.int64)
    kernels = _array(kernels, np.float64, len(groups))
    starts, stops, counts = np.empty(len(groups), np.int64), np.empty(len(groups), np.int64), np.empty(2, np.int64)
    arrays = values, offsets, groups, kernels, starts, stops, counts
    _workspace(arrays)
    native.check(native.library.pair_bbo_product_ranges(len(values), len(offsets), len(groups), float(penalty),
        *(_pointer(value) for value in arrays)))
    return int(counts[0]), int(counts[1]), starts, stops


def bbo_linear_windows(kernel, inputs, prepared, ranges, theta_wall, theta_events):
    """Preserve the raw batch boundaries that establish BBO graph ordinals."""
    events, groups = len(inputs.ts), len(prepared['buy'])
    integer_axes = (_array(inputs.ts, np.int64), _array(inputs.seq, np.int64, events),
        *(_array(prepared[name], np.int64, groups)
          for name in ('submit_ts', 'terminal_ts', 'action_ts', 'action_seq')))
    float_axes = (*(_array(values, np.float64, events) for values in (inputs.bid, inputs.ask)),
        *(_array(prepared[name], np.float64, groups) for name in ('old_price', 'submit_seq', 'terminal_seq')),
        _array(inputs.delta, np.float64, events))
    side = _array(prepared['buy'], np.bool_)
    float_pointers = _pointers(float_axes)
    for group, starts, stops, axis in ranges:
        group = _array(group, np.int64)
        starts, stops = (_array(values, np.int64, len(group)) for values in (starts, stops))
        axis = _array(axis, np.int64)
        if not len(group):
            continue
        if (group.min() < 0 or group.max() >= groups or np.any(starts < 0)
                or np.any(starts > stops) or np.any(stops > len(axis))
                or len(axis) and (axis[0] < 0 or axis[-1] >= events)):
            raise ValueError('native BBO linear window indices are outside the prepared axes')
        cumulative = np.cumsum(stops - starts, dtype=np.int64)
        integer_pointers = _pointers((group, starts, cumulative, axis, *integer_axes))
        total = int(cumulative[-1])
        for begin in range(0, total, DEFAULT_RAGGED_PAIR_BATCH):
            end = min(begin + DEFAULT_RAGGED_PAIR_BATCH, total)
            output = tuple(np.empty(end - begin, dtype) for dtype in (np.int64, np.int64, np.bool_, np.float64))
            count = kernel(len(group), begin, end, integer_pointers, float_pointers, _pointer(side),
                           float(theta_wall), float(theta_events), *(_pointer(values) for values in output))
            yield tuple(values[:count] for values in output)


def bbo_connected_components(rows, columns, left_count, right_count):
    native = current_native_library()
    for axis in (rows, columns):
        if axis.ndim != 1 or axis.dtype != np.int64 or not axis.flags.c_contiguous:
            raise ValueError('native BBO component edges must be contiguous int64 axes')
    if len(rows) != len(columns) or left_count < 0 or right_count < 0:
        raise ValueError('native BBO component axes do not align')
    nodes = left_count + right_count
    # The input edges are borrowed. Only the node labels need new workspace.
    if nodes * 12 + 8 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native BBO component labels exceed the configured workspace')
    labels, count = np.empty(nodes, np.int64), np.empty(1, np.int64)
    native.check(native.library.pair_bbo_connected_components(len(rows), left_count, right_count,
        *(_pointer(value) for value in (rows, columns, labels, count))))
    return int(count[0]), labels.astype(np.int32) if nodes <= np.iinfo(np.int32).max else labels


def bbo_single_side_node_codes(graph, ts, seq):
    native = current_native_library()
    if (graph.ndim != 2 or graph.shape[0] != 9 or graph.shape[1] == 0
            or ts.ndim != 1 or seq.shape != ts.shape):
        raise ValueError('native BBO node input dimensions differ')
    columns = tuple(graph[index] for index in range(6))
    if any(column.dtype != np.int64 or not column.flags.c_contiguous for column in (*columns, ts, seq)):
        return None
    # 边排名数组交给求解器，工作区预算只计原生节点表及其排序索引。
    order_budget = (current_pair_native_execution().maximum_workspace_bytes - 32 * len(ts)) // 128
    if not len(ts) or order_budget <= 0:
        return None
    edges = graph.shape[1]
    left, right = np.empty(edges, np.int64), np.empty(edges, np.int64)
    accepted = np.empty(1, np.int64)
    native.check(native.library.pair_bbo_single_side_nodes(edges, len(ts), order_budget, _pointers(columns),
        *(_pointer(value) for value in (ts, seq, left, right, accepted))))
    return (left, right) if accepted[0] else None


def bbo_positive_axes(left, right, scores, penalty):
    native = current_native_library()
    for array, dtype in ((left, np.int64), (right, np.int64), (scores, np.float64)):
        if array.ndim != 1 or array.dtype != dtype or not array.flags.c_contiguous or len(array) != len(left):
            raise ValueError('native BBO matching requires aligned contiguous edge axes')
    if not len(left):
        return left, right, left, right, scores
    left_count, right_count = int(left.max()) + 1, int(right.max()) + 1
    # Only the rank maps and IDs are additional scratch. The three borrowed output edge arrays feed the solver.
    if (left_count + right_count) * 16 + 24 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native BBO axis ranks exceed the configured workspace')
    left_ids, right_ids = np.empty(left_count, np.int64), np.empty(right_count, np.int64)
    rows, columns, weights = np.empty_like(left), np.empty_like(right), np.empty_like(scores)
    counts = np.empty(3, np.int64)
    native.check(native.library.pair_bbo_positive_axes(len(left), left_count, right_count, float(penalty),
        *(_pointer(value) for value in (left, right, scores, left_ids, right_ids, rows, columns, weights, counts))))
    left_size, right_size, edge_size = counts
    return left_ids[:left_size], right_ids[:right_size], rows[:edge_size], columns[:edge_size], weights[:edge_size]


def bbo_component_csr(rows, columns, weights, row_ranks, column_ranks):
    edge_count = len(rows)
    edge_inputs = ((rows, np.int64), (columns, np.int64), (weights, np.float64))
    rank_inputs = ((row_ranks, np.int64), (column_ranks, np.int64))
    if (any(len(a) != edge_count for a, _ in edge_inputs)
            or any(a.ndim != 1 or a.dtype != dtype or not a.flags.c_contiguous
                for a, dtype in (*edge_inputs, *rank_inputs))):
        raise ValueError('native BBO component CSR requires contiguous edges and ranks')
    if len(row_ranks) * 4 > current_pair_native_execution().maximum_workspace_bytes:
        raise MemoryError('native BBO component CSR cursors exceed the configured workspace')
    offsets = np.empty(len(row_ranks) + 1, dtype=np.int32)
    indices = np.empty(edge_count, dtype=np.int32)
    data = np.empty(edge_count, dtype=np.float64)
    native = current_native_library()
    native.check(native.library.pair_bbo_component_csr(edge_count, len(row_ranks), len(column_ranks),
        *(_pointer(v) for v in (rows, columns, weights, row_ranks, column_ranks, offsets, indices, data))))
    return offsets, indices, data


def bbo_range_query(roots, lower, upper, left, right, first_group, last_group, maximum,
        first_priority, order, groups, values, priority, kernels, bases, maxima, logs, penalty, rows, successors):
    native = current_native_library()
    integers = [_array(value, np.int64) for value in (roots, lower, upper, left, right,
        first_group, last_group, first_priority, order, groups, priority, bases, logs, rows, successors)]
    floating = [np.ascontiguousarray(value, dtype=np.float64) for value in (maximum, values, kernels, maxima)]
    winners, scores, ordinals = np.empty(len(rows), np.int64), np.empty(len(rows)), np.empty(len(rows), np.int64)
    counts = np.empty(2, np.int64)
    _workspace((*integers, *floating, winners, scores, ordinals))
    native.check(native.library.pair_bbo_range_query(len(rows), len(kernels), len(maxima), len(successors), float(penalty),
        _pointers(integers), _pointers(floating), _pointer(winners), _pointer(scores), _pointer(ordinals), _pointer(counts)))
    return winners, scores, ordinals, int(counts[0]), int(counts[1])


def f40_linear_features(starts, stops, episode, order, count, sequence, price, quantity, order_id,
        end_sequence, episode_price, consumed, timestamp, end_timestamp, raw_units,
        event_limit, price_limit, envelope_price, ratio_upper, ratio_lower,
        theta_wall, theta_event, theta_price, theta_qty, best_only, score_floor, *,
        ordered_assignment=None, finite_columns=False):
    if ordered_assignment is None:
        native = current_native_library()
        kernel = native.library.pair_f40_linear_features
    else:
        native = ordered_assignment
        kernel = (native.library.pair_f40_finite_ordered_linear_features if finite_columns
                  else native.library.pair_f40_ordered_linear_features)
    integers = [_array(value, np.int64) for value in (starts, stops, end_sequence, timestamp, end_timestamp)]
    floating = [_array(value, np.float64) for value in (sequence, price, quantity, order_id, episode_price, consumed)]
    parameters = np.asarray((raw_units, event_limit, price_limit, envelope_price, ratio_upper, ratio_lower,
        theta_wall, theta_event, theta_price, theta_qty, score_floor), dtype=np.float64)
    ep, op, base, ratios, counts = (np.empty(count, np.int64), np.empty(count, np.int64),
        np.empty(count), np.empty(count), np.empty(2, np.int64))
    _workspace((*integers, *floating, parameters, ep, op, base, ratios))
    native.check(kernel(episode, order, count,
        _pointers(integers), _pointers(floating), _pointer(parameters), int(best_only),
        *(_pointer(value) for value in (ep, op, base, ratios, counts))))
    retained, full = map(int, counts)
    return ep[:retained], op[:retained], base[:retained], ratios[:retained], full
