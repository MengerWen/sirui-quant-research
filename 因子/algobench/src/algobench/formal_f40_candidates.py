"""按原顺序分块准备完整 F40 候选，保留 NumPy 的最终权重运算。"""
import math
import numpy as np
from functools import lru_cache, partial

try:
    from numba import njit
except ImportError:
    njit = None


def _linear_features(starts, stops, episode, order, count, sequence, price, quantity, order_id,
        end_sequence, episode_price, consumed, timestamp, end_timestamp, raw_units,
        event_limit, price_limit, envelope_price, ratio_upper, ratio_lower,
        theta_wall, theta_event, theta_price, theta_qty, best_only, score_floor):
    episodes = np.empty(count, dtype=np.int64)
    orders = np.empty(count, dtype=np.int64)
    base = np.empty(count, dtype=np.float64)
    ratios = np.empty(count, dtype=np.float64)
    retained = full_count = 0
    bounded = np.isfinite(envelope_price) or np.isfinite(ratio_upper)
    lower_bound = -np.inf
    previous_episode = -1
    for _ in range(count):
        while order >= stops[episode]:
            episode += 1
            order = starts[episode]
        if episode != previous_episode:
            lower_bound = -np.inf
            previous_episode = episode
        gap = sequence[order] - float(end_sequence[episode])
        eligible = (np.isfinite(gap) and gap > 0 and gap <= event_limit
            and np.isfinite(price[order]) and np.isfinite(quantity[order])
            and np.isfinite(order_id[order]) and np.isfinite(episode_price[episode])
            and np.isfinite(consumed[episode]) and consumed[episode] > 0)
        if eligible:
            distance = abs(price[order] - episode_price[episode]) / raw_units
            eligible = distance <= price_limit
        if eligible:
            full_count += 1
            ratio = quantity[order] / consumed[episode]
            if not bounded or (distance <= envelope_price and ratio >= ratio_lower and ratio <= ratio_upper):
                wall = (timestamp[order] - end_timestamp[episode]) / 1e9
                # p == 1. Preserve the vector expression's operation order;
                # NumPy still evaluates log and exp on the retained arrays.
                score = -0.5 * (wall / theta_wall) - 0.5 * (gap / theta_event) - distance / theta_price
                # The quantity term is nonpositive. Keep a wide rounding margin
                # around a feasible score; all surviving weights use NumPy below.
                if score < score_floor or best_only and score < lower_bound:
                    order += 1
                    continue
                episodes[retained], orders[retained] = episode, order
                base[retained] = score
                ratios[retained] = ratio
                retained += 1
                if best_only and ratio > 0:
                    feasible = score - abs(np.log(ratio)) / theta_qty
                    if np.isfinite(feasible):
                        lower_bound = max(lower_bound, feasible - 1e-10 * max(1., abs(feasible)))
        order += 1
    return episodes[:retained], orders[:retained], base[:retained], ratios[:retained], full_count


_linear_features = njit(cache=True, nogil=True, error_model="numpy")(_linear_features) if njit else _linear_features


def _best_candidate_positions(episode_positions, weights, episode_count):
    selected = np.empty(min(len(weights), episode_count), dtype=np.int64)
    output = position = 0
    while position < len(weights):
        episode = episode_positions[position]
        best = position
        maximum = weights[position]
        invalid = np.isnan(maximum)
        position += 1
        while position < len(weights) and episode_positions[position] == episode:
            value = weights[position]
            invalid = invalid or np.isnan(value)
            if value > maximum:
                best, maximum = position, value
            position += 1
        if not invalid:
            selected[output] = best
            output += 1
    return selected[:output]


def _numpy_best_candidate_positions(episode_positions, weights, episode_count):
    if not len(weights):
        return np.empty(0, dtype=np.int64)
    boundaries = np.r_[0, np.flatnonzero(episode_positions[1:] != episode_positions[:-1]) + 1]
    maxima = np.maximum.reduceat(weights, boundaries)
    best = np.flatnonzero(weights == np.repeat(maxima, np.diff(np.r_[boundaries, len(weights)])))
    _, first = np.unique(episode_positions[best], return_index=True)
    return best[first]


best_candidate_positions = njit(cache=True, nogil=True)(_best_candidate_positions) if njit else _numpy_best_candidate_positions



def candidate_axis_positions(index, sequences, ids, source_sequences):
    """Resolve each source node once; filtered-out rows may have no valid endpoint."""
    with np.errstate(invalid="ignore"):
        positions = index.get_indexer(ids.astype(np.int64, copy=False))
        valid = positions >= 0
        if len(index):
            valid &= sequences[positions] == source_sequences.astype(np.int64, copy=False)
    dtype = np.int32 if len(index) <= np.iinfo(np.int32).max else np.int64
    return np.where(valid, positions, -1).astype(dtype, copy=False)


def _grouped_linear_inputs(starts, stops, index, end_sequence, episode_price, consumed,
                        end_timestamp, raw_units, parameters):
    if len(index["sequence"]) < 32768 or np.sum(stops - starts, dtype=np.int64) < 64_000_000:
        return None
    sequence, prices, quantities, order_ids = (
        np.ascontiguousarray(index[name], dtype=np.float64)
        for name in ("sequence", "price", "quantity", "order_id")
    )
    episode_price, consumed = (np.ascontiguousarray(column, dtype=np.float64)
                                for column in (episode_price, consumed))
    scales = (parameters.theta_wall_seconds, parameters.theta_events, parameters.theta_price_ticks, parameters.theta_qty)
    if (not all(math.isfinite(value) and value > 0 for value in scales)
            or not all(np.isfinite(column).all() for column in (sequence, prices, quantities, order_ids, episode_price, consumed))
            or min(prices.min(), quantities.min(), consumed.min()) <= 0
            or sequence[0] < 0 or sequence[-1] > 2**53 or np.any(sequence != np.trunc(sequence))
            or np.any(sequence[1:] <= sequence[:-1]) or np.any(end_sequence < 0) or np.any(end_sequence > 2**53)):
        return None
    wall_limit, event_limit, price_limit = (parameters.f40_search_wall_seconds,
        parameters.f40_search_event_gap, parameters.f40_price_upper_ticks)
    if not all(math.isfinite(value) and value > 0 for value in (wall_limit, event_limit, price_limit)):
        return None
    min_ratio = float(quantities.min()) / float(consumed.max())
    max_ratio = float(quantities.max()) / float(consumed.min())
    if min_ratio <= 0 or not math.isfinite(max_ratio):
        return None
    wall_scale, event_scale, price_scale, qty_scale = scales
    weight_bound = (0.5 * (wall_limit / wall_scale) + 0.5 * (event_limit / event_scale)
        + price_limit / price_scale + max(abs(math.log(min_ratio)), abs(math.log(max_ratio))) / qty_scale)
    # 同组相邻委托的序号距离至少增加一。留出原线性剪枝的浮点余量，
    # 并限制指数运算在正规数域内，首条的有序权重即为该组最大值。
    if weight_bound > 2000. or 0.5 / event_scale <= 1e-10 * max(1., weight_bound):
        return None
    end_float = end_sequence.astype(np.float64)
    lower = np.maximum(starts, np.searchsorted(sequence, end_float, side="right"))
    upper = np.minimum(stops, np.searchsorted(sequence, end_float + math.floor(event_limit), side="right"))
    upper = np.maximum(lower, upper)
    queries = np.ascontiguousarray(np.argsort(lower, kind="stable"), dtype=np.int64)
    windows = tuple(np.ascontiguousarray(column, dtype=np.int64)
                    for column in (lower, upper, index["timestamp_ns"], end_timestamp, end_sequence))
    features = (sequence, prices, quantities, episode_price, consumed)
    group_scales = np.array((raw_units, price_limit, wall_scale, event_scale, price_scale), dtype=np.float64)
    return queries, windows, features, group_scales


def grouped_linear_candidates(starts, stops, index, end_sequence, episode_price, consumed, end_timestamp,
                              raw_units, parameters, cutoff, left_axis, right_axis, observation, output):
    from .formal_pair_native import current_pair_native_execution
    from .formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION, numpy_math_loops
    from .formal_calibration_assignment_native import current_calibration_assignment
    native = current_calibration_assignment()
    settings = current_pair_native_execution()
    if (native is None or not native.shared_f40 or settings.enabled or parameters.p != 1
            or np.__version__ != VERIFIED_NUMPY_MATH_VERSION or not 1e-200 <= cutoff < 1
            or np.any(left_axis < 0) or np.any(right_axis < 0)):
        return None
    inputs = _grouped_linear_inputs(starts, stops, index, end_sequence, episode_price, consumed,
                                    end_timestamp, raw_units, parameters)
    if inputs is None:
        return None
    queries, windows, columns, scales = inputs
    try:
        math, _math_owner = numpy_math_loops()
    except RuntimeError:
        return None
    with native.f40_cost_groups(columns[1], columns[2]) as (handle, groups):
        if not handle:
            return None
        arguments = (handle, queries, windows, columns, np.append(scales, parameters.theta_qty),
                     cutoff, math, left_axis, right_axis)
        observed = (native.observe_f40_groups(*arguments,*observation) if output is None
                    else native.fill_f40_groups(*arguments,*output))
    from .formal_f40_streaming import _observe
    full, positive, intervals, near = observed
    _observe("grouped_observation" if output is None else "grouped_fill",
             episodes=len(queries), groups=groups, eligible=full,
             positive=positive, intervals=intervals, cutoff_checks=near)
    return full, positive


def linear_candidate_blocks(starts, stops, index, end_sequence, episode_price, consumed,
        end_timestamp, raw_units, parameters, envelope, *, max_pairs, best_only=False, score_floor=-np.inf):
    from .formal_pair_native import current_pair_native_execution
    settings = current_pair_native_execution()
    if best_only and score_floor == -np.inf and envelope == (np.inf, np.inf, 0.) and not settings.production_algorithms:
        from .formal_f40_execution import current_f40_execution
        if current_f40_execution().grouped_cost:
            from .formal_calibration_assignment_native import current_calibration_assignment
            from .formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION, numpy_math_loops
            native = current_calibration_assignment()
            group_inputs = (_grouped_linear_inputs(starts, stops, index, end_sequence, episode_price, consumed,
                end_timestamp, raw_units, parameters)
                if native is not None and np.__version__ == VERIFIED_NUMPY_MATH_VERSION else None)
            if group_inputs is not None:
                queries, windows, stock_columns, group_scales = group_inputs
                with native.f40_cost_groups(stock_columns[1], stock_columns[2]) as (handle, group_count):
                    if handle and group_count <= max_pairs:
                        try:
                            loops, _math_owner = numpy_math_loops()
                            weight_bound = (parameters.theta_qty, loops[1])
                        except RuntimeError:
                            weight_bound = None
                        episode_batch = max_pairs // group_count
                        evaluated = 0
                        for begin in range(0, len(queries), episode_batch):
                            ep, op, base, ratios, full = native.f40_cost_group_heads(handle,
                                queries[begin:begin + episode_batch], windows, stock_columns, group_scales,
                                group_count, weight_bound)
                            weights = np.exp((base - np.abs(np.log(ratios)) / parameters.theta_qty) / 3.0)
                            evaluated += len(ep)
                            yield ep, op, weights, full
                        from .formal_f40_streaming import _observe
                        _observe("grouped_cost", episodes=len(queries), groups=group_count, heads=evaluated)
                        return
    counts = stops - starts
    features = _linear_features
    ordered_assignment = None
    math_binding = None
    if settings.enabled and settings.production_algorithms:
        from .formal_pair_native_batch import f40_linear_features
        features = f40_linear_features
    elif not best_only:
        from .formal_calibration_assignment_native import current_calibration_assignment
        native = current_calibration_assignment()
        if native is not None and native.shared_f40 and np.any(counts >= 64):
            sequence = index["sequence"]
            workspace = 8 * (6 * len(starts) + 5 * len(sequence) + 11 + 4 * max_pairs)
            if (workspace <= settings.maximum_workspace_bytes and np.isfinite(sequence).all()
                    and np.all(sequence[:-1] <= sequence[1:])):
                from .formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION, f40_linear_features
                finite_columns = all(np.isfinite(column).all() for column in
                    (index["price"], index["quantity"], index["order_id"], episode_price))
                features = partial(f40_linear_features, ordered_assignment=native, finite_columns=finite_columns)
                if np.__version__ == VERIFIED_NUMPY_MATH_VERSION:
                    ordered_assignment = native
    cumulative = np.cumsum(counts, dtype=np.int64)
    total = int(cumulative[-1]) if len(cumulative) else 0
    for begin in range(0, total, max_pairs):
        episode = int(np.searchsorted(cumulative, begin, side="right"))
        order = int(starts[episode] + begin - (cumulative[episode - 1] if episode else 0))
        ep, op, base, ratios, full_count = features(starts, stops, episode, order,
            min(max_pairs, total - begin), index["sequence"], index["price"], index["quantity"],
            index["order_id"], end_sequence, episode_price, consumed, index["timestamp_ns"],
            end_timestamp, float(raw_units), float(parameters.f40_search_event_gap),
            float(parameters.f40_price_upper_ticks), *envelope,
            float(parameters.theta_wall_seconds), float(parameters.theta_events), float(parameters.theta_price_ticks),
            float(parameters.theta_qty), best_only, float(score_floor))
        weight = None
        if ordered_assignment is not None and len(base) >= 131_072:
            if math_binding is None:
                from .formal_pair_native_batch import numpy_math_loops
                try:
                    math_binding = numpy_math_loops()
                except RuntimeError:
                    ordered_assignment = None
            if math_binding is not None:
                weight = ordered_assignment.ordered_f40_weights(base, ratios, parameters.theta_qty, math_binding[0])
        if weight is None:
            weight = np.exp((base - np.abs(np.log(ratios)) / parameters.theta_qty) / 3.0)
        yield ep, op, weight, full_count


def native_candidate_blocks(starts, stops, index, end_sequence, episode_price, consumed,
        end_timestamp, raw_units, parameters, envelope, *, max_pairs, best_only=False,
        score_floor=-np.inf, linear_pruning=True):
    """借用逐股输入，在一个原生遍历中枚举、判门槛并计算 W。"""
    from .formal_pair_native import (current_native_library, current_pair_native_execution,
        _array, _pointer, _P)
    settings, native = current_pair_native_execution(), current_native_library()
    integers = [_array(v, np.int64) for v in (starts, stops, end_sequence,
        index['timestamp_ns'], end_timestamp)]
    episodes, orders = len(integers[0]), len(integers[3])
    if any(len(integers[k]) != episodes for k in (1, 2, 4)):
        raise ValueError('F40 episode columns have different lengths')
    floats = [_array(index[name], np.float64, orders) for name in ('sequence', 'price', 'quantity', 'order_id')]
    floats.extend(_array(v, np.float64, episodes) for v in (episode_price, consumed))
    if np.any(integers[0] < 0) or np.any(integers[1] < integers[0]) or np.any(integers[1] > orders):
        raise ValueError('F40 windows are outside the order axis')
    # 这些转换至多每股一份，输出只占三个有界向量。
    input_bytes = sum(v.nbytes for v in (*integers, *floats))
    bound = min(max_pairs, (settings.maximum_workspace_bytes-input_bytes)//24)
    if bound < 1:
        raise MemoryError('native F40 candidate workspace exceeds the configured bound')
    ip = (_P*len(integers))(*[_pointer(a) for a in integers])
    fp = (_P*len(floats))(*[_pointer(a) for a in floats])
    p = np.array((raw_units, parameters.f40_search_event_gap, parameters.f40_price_upper_ticks,
        *envelope, parameters.theta_wall_seconds, parameters.theta_events, parameters.theta_price_ticks,
        parameters.theta_qty, parameters.p, score_floor), np.float64)
    cumulative = np.cumsum(integers[1]-integers[0], dtype=np.int64)
    total = int(cumulative[-1]) if episodes else 0
    for begin in range(0, total, bound):
        episode = int(np.searchsorted(cumulative, begin, side='right'))
        order = int(integers[0][episode] + begin - (cumulative[episode-1] if episode else 0))
        count = min(bound, total-begin)
        ep, op, weight = np.empty(count, np.int64), np.empty(count, np.int64), np.empty(count)
        stats = np.empty(2, np.int64)
        native.check(native.library.pair_f40_candidates(episodes, orders, count, episode, order,
            ip, fp, _pointer(p), int(linear_pruning), int(best_only), _pointer(ep), _pointer(op),
            _pointer(weight), _pointer(stats)))
        retained, full_count = map(int, stats)
        yield ep[:retained], op[:retained], weight[:retained], full_count


@lru_cache(maxsize=1)
def prepare_f40_candidate_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    _linear_features.compile((integer, integer) + (types.int64,) * 3 + (floating,) * 4
        + (integer, floating, floating, integer, integer) + (types.float64,) * 10 + (types.boolean, types.float64))
    _linear_features.disable_compile()
    best_candidate_positions.compile((integer, floating, types.int64))
    best_candidate_positions.disable_compile()
