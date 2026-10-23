"""按原顺序分块准备完整 F40 候选，保留 NumPy 的最终权重运算。"""
import numpy as np
from functools import lru_cache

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


def linear_candidate_blocks(starts, stops, index, end_sequence, episode_price, consumed,
        end_timestamp, raw_units, parameters, envelope, *, max_pairs, best_only=False, score_floor=-np.inf):
    counts = stops - starts
    cumulative = np.cumsum(counts, dtype=np.int64)
    total = int(cumulative[-1]) if len(cumulative) else 0
    for begin in range(0, total, max_pairs):
        episode = int(np.searchsorted(cumulative, begin, side="right"))
        order = int(starts[episode] + begin - (cumulative[episode - 1] if episode else 0))
        ep, op, base, ratios, full_count = _linear_features(starts, stops, episode, order,
            min(max_pairs, total - begin), index["sequence"], index["price"], index["quantity"],
            index["order_id"], end_sequence, episode_price, consumed, index["timestamp_ns"],
            end_timestamp, float(raw_units), float(parameters.f40_search_event_gap),
            float(parameters.f40_price_upper_ticks), *envelope,
            float(parameters.theta_wall_seconds), float(parameters.theta_events), float(parameters.theta_price_ticks),
            float(parameters.theta_qty), best_only, float(score_floor))
        weight = np.exp((base - np.abs(np.log(ratios)) / parameters.theta_qty) / 3.0)
        yield ep, op, weight, full_count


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
