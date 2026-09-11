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
