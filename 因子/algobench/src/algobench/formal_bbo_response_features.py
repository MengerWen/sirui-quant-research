"""在一次完整候选遍历中准备 BBO 线性响应核的输入。"""
from functools import lru_cache
import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


def _linear_features(edge, event, bid_changed, bid, ask, ts, seq, own,
        buy, old_price, submit_seq, submit_ts, terminal_ts, terminal_seq, action_seq,
        action_ts, delta, theta_wall, theta_events):
    groups = np.empty(len(edge), dtype=np.int64)
    events = np.empty(len(edge), dtype=np.int64)
    chase = np.empty(len(edge), dtype=np.bool_)
    exponent = np.empty(len(edge), dtype=np.float64)
    count = 0
    for i in range(len(edge)):
        group, position = edge[i], event[i]
        if ((bid_changed[position] == buy[group]) == own
            and (old_price[group] < ask[position] if buy[group] else old_price[group] > bid[position])
            and submit_seq[group] < seq[position] and seq[position] < action_seq[group]
            and submit_ts[group] < ts[position] and ts[position] <= terminal_ts[group]
            and (not np.isfinite(terminal_seq[group]) or seq[position] <= terminal_seq[group])):
            groups[count], events[count] = group, position
            chase[count] = (1 if buy[group] else -1) * delta[position] > 0
            wall = (action_ts[group] - ts[position]) / 1e9
            gap = max(action_seq[group] - seq[position] - 1, 0)
            exponent[count] = -.5 * (wall / theta_wall) - .5 * (gap / theta_events)
            count += 1
    return groups[:count], events[:count], chase[:count], exponent[:count]


_linear_features = njit(cache=True, nogil=True, error_model="numpy")(_linear_features) if njit else _linear_features


@lru_cache(maxsize=1)
def prepare_bbo_response_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    boolean = types.Array(types.boolean, 1, "A", readonly=True)
    _linear_features.compile((integer, integer, boolean, floating, floating, integer, integer,
        types.boolean, boolean, floating, floating, integer, integer, floating, integer,
        integer, floating, types.float64, types.float64))
    _linear_features.disable_compile()
