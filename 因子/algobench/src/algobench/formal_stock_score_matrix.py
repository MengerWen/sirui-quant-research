"""Whole-stock continuous cluster and chain scores over immutable numeric axes."""
import math

import numpy as np
from numba import njit


@njit(cache=True)
def _sum_add(high, low, value):
    total = high + value
    if abs(high) >= abs(value):
        low += (high-total) + value
    else:
        low += (value-total) + high
    return total, low


@njit(cache=True)
def geometric_rows(values):
    output = np.empty(len(values), dtype=np.float64)
    for i in range(len(values)):
        total, correction, zero, invalid = 0., 0., False, False
        for j in range(values.shape[1]):
            value = values[i, j]
            if not math.isfinite(value) or value < 0:
                invalid = True
            elif value == 0:
                zero = True
            else:
                total, correction = _sum_add(total, correction, math.log(value))
        total = total + correction if correction != 0. and math.isfinite(correction) else total
        output[i] = math.nan if invalid else 0. if zero else math.exp(total / values.shape[1])
    return output


@njit(cache=True)
def cluster_score_matrix(values, theta_length):
    """Return f26/f27 columns in their original scalar multiplication order."""
    qualities = geometric_rows(values[:, 1:4])
    child_inputs = np.empty((len(values), 3))
    child_inputs[:, 0] = values[:, 1]
    child_inputs[:, 1] = values[:, 2]
    child_inputs[:, 2] = values[:, 4]
    child_qualities = geometric_rows(child_inputs)
    output = np.empty((len(values), 2))
    for i in range(len(values)):
        length = 1. - math.exp(-max(values[i, 0] - 1., 0.) / theta_length)
        output[i, 0] = length * qualities[i]
        output[i, 1] = length * child_qualities[i] * (.5 + .5 * max(values[i, 5], values[i, 6]))
    return output


@njit(cache=True)
def switching_scores(offsets, path, completion, quality, nodes, theta_length, gain_scale):
    motifs = np.empty((len(nodes), 4))
    for row in range(len(nodes)):
        start, end = offsets[row], offsets[row+1]
        invalid = start == end
        increase, correction, finish = 0., 0., math.nan
        if not invalid:
            finish = path[start] if end == start+1 else path[start+1]
            for at in range(start, end):
                invalid = invalid or math.isnan(path[at])
                if at > start:
                    increase, correction = _sum_add(increase, correction, max(path[at]-path[at-1], 0.))
                    finish = max(finish, path[at])
        motifs[row, 0] = math.nan if invalid else 1. - path[start]
        motifs[row, 1] = finish
        increase = increase + correction if correction != 0. and math.isfinite(correction) else increase
        motifs[row, 2] = 1. - math.exp(-increase / gain_scale)
        motifs[row, 3] = completion[row]
    score = geometric_rows(motifs)
    for row in range(len(nodes)):
        score[row] = quality[row] * (1. - math.exp(-max(nodes[row] - 1., 0.) / theta_length)) * score[row]
    return score


def component_scores(frame, kind, params, marketability=None):
    if kind == 'cluster':
        columns = ['node_count', 'edge_time_quality_mean', 'quantity_stability', 'depth_consumption',
                   'completion_ratio', 'state_response', 'market_volume_alignment']
        return cluster_score_matrix(frame[columns].to_numpy(dtype=np.float64), params.theta_chain_length)
    paths = frame.order_ids.to_numpy()
    lengths = np.fromiter(map(len, paths), dtype=np.int64, count=len(paths))
    offsets = np.r_[0, lengths.cumsum()]
    path = np.fromiter((marketability.get(int(order), math.nan) for orders in paths for order in orders),
        dtype=np.float64, count=int(offsets[-1]))
    return switching_scores(offsets, path, frame.completion_ratio.to_numpy(np.float64),
        frame.edge_quality_q20.to_numpy(np.float64), frame.node_count.to_numpy(np.float64),
        params.theta_chain_length, params.c_marketability_gain)
