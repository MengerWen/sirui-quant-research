"""按事件 CSR 检查响应排除，并复用同一动作通道的完整批次值。"""
import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


def _trigger_exclusions(selected, cancel, replacement, offsets, triggers):
    result = np.zeros(len(selected), dtype=np.bool_)
    for row in range(len(selected)):
        event = selected[row]
        if event < 0:
            continue
        if event + 1 >= len(offsets):
            raise IndexError("response trigger event is outside the event axis")
        for position in range(offsets[event], offsets[event + 1]):
            trigger = triggers[position]
            if trigger == cancel[row] or trigger == replacement[row]:
                result[row] = True
                break
    return result


trigger_exclusions = njit(cache=True, nogil=True)(_trigger_exclusions) if njit else _trigger_exclusions


def _window_bounds(timestamps, sequences, action_timestamps, action_sequences, lookback, evidence_start):
    left = np.empty(len(action_timestamps), dtype=np.int64)
    right = np.empty(len(action_timestamps), dtype=np.int64)
    timestamp_right = sequence_right = lower = 0
    for row in range(len(action_timestamps)):
        timestamp, sequence = action_timestamps[row], action_sequences[row]
        if row == 0 or timestamp != action_timestamps[row - 1]:
            start = max(timestamp - lookback, evidence_start)
            lower = np.searchsorted(timestamps, start, side="left")
            timestamp_right = np.searchsorted(timestamps, timestamp, side="right")
        if row == 0 or sequence != action_sequences[row - 1]:
            sequence_right = np.searchsorted(sequences, sequence, side="left")
        left[row], right[row] = lower, min(timestamp_right, sequence_right)
    return left, right


_window_bounds_numba = njit(cache=True, nogil=True)(_window_bounds) if njit else None


def window_bounds(timestamps, sequences, action_timestamps, action_sequences, lookback, evidence_start):
    if action_timestamps.shape != action_sequences.shape or action_timestamps.ndim != 1:
        raise ValueError("response window action axes must be aligned one-dimensional arrays")
    if _window_bounds_numba is not None and len(action_timestamps) >= 64:
        changes = np.count_nonzero((action_timestamps[1:] != action_timestamps[:-1])
            | (action_sequences[1:] != action_sequences[:-1])) + 1
        if changes * 8 <= len(action_timestamps):
            return _window_bounds_numba(timestamps, sequences, action_timestamps,
                action_sequences, lookback, evidence_start)
    left = np.searchsorted(timestamps, np.maximum(action_timestamps - lookback, evidence_start), side="left")
    right = np.minimum(np.searchsorted(timestamps, action_timestamps, side="right"),
        np.searchsorted(sequences, action_sequences, side="left"))
    return left, right


def batch_action_consistencies(groups, positions, profiles, link_scores):
    modes = {"aggressive": 0, "retreat": 1, "queue": 2}
    shared, result = {}, {}
    for position in positions:
        group = groups[position]
        values = []
        for rule in group.rule_specs:
            if rule.action_mode not in modes:
                raise ValueError(f"unknown response action mode: {rule.action_mode!r}")
            key = group.action_profile_signature, rule.action_mode
            if key not in shared:
                shared[key] = np.minimum(np.maximum(np.multiply(link_scores,
                    profiles[group.action_profile_signature][modes[rule.action_mode]]), 0.), 1.)
            values.append(shared[key])
        result[position] = tuple(values)
    return result


def prepare_response_batch_array_kernel():
    if njit is None:
        return
    integer = np.zeros(1, dtype=np.int64)
    for readonly in (False, True):
        axis = integer.copy()
        axis.setflags(write=not readonly)
        _window_bounds_numba(axis, axis, integer, integer, 1000, 0)
    for dtype in (np.int32, np.int64):
        for readonly in (False, True):
            offsets = np.zeros(2, dtype=dtype)
            triggers = integer.copy()
            offsets.setflags(write=not readonly)
            triggers.setflags(write=not readonly)
            trigger_exclusions(integer, integer, integer, offsets, triggers)
    from .formal_response_engine import (
        _ordered_adaptive_pilot_mask_numba, _ordered_adaptive_pilot_mask_k_numba,
        _adaptive_refined_mask_numba,
    )
    scores, active = np.ones(1), np.ones(1, dtype=np.bool_)
    for readonly in (False, True):
        anchors = integer.copy()
        anchors.setflags(write=not readonly)
        _ordered_adaptive_pilot_mask_numba(anchors, scores, active)
        _ordered_adaptive_pilot_mask_k_numba(anchors, scores, active, 4)
        _adaptive_refined_mask_numba(anchors, scores, active, scores)
