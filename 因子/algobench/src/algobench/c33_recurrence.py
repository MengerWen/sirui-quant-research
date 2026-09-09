"""Shared profile fields for the first qualifying pair at each recurrence anchor."""
import numpy as np
from numba import njit


ANCHOR_AMOUNT_COLUMNS = [f'{measure}_anchor_{coordinate}_{suffix}'
    for coordinate in ('amount_limit', 'amount_mid')
    for measure, suffix in (('min', 'ratio'), ('max', 'ratio'), ('valid', 'count'))]
STATE_CHANGE_COLUMNS = ['state', 'left_bin', 'right_bin', 'changed_occurrence_count', 'comparable_occurrence_count']


@njit(cache=True, nogil=True)
def group_gap_entries(relation_count, entries):
    """按块内关系行号归组，保留每个关系的原始间隔次序。"""
    counts = np.zeros(relation_count, dtype=np.int64)
    for row in range(len(entries)):
        counts[entries[row, 0]] += 1
    identifiers = np.flatnonzero(counts)
    offsets = np.empty(len(identifiers) + 1, dtype=np.int32)
    offsets[0] = 0
    positions = np.zeros(relation_count, dtype=np.int64)
    for row in range(len(identifiers)):
        key = identifiers[row]
        positions[key] = offsets[row]
        offsets[row + 1] = offsets[row] + counts[key]
    gaps, numbers = np.empty(len(entries), dtype=np.int64), np.empty(len(entries), dtype=np.int64)
    for row in range(len(entries)):
        key = entries[row, 0]
        position = positions[key]
        gaps[position], numbers[position] = entries[row, 1], entries[row, 2]
        positions[key] += 1
    return identifiers, offsets, gaps, numbers


def expand_gap_entries(keys, entries):
    """仅为枚举参考和内存结果展开关系身份。"""
    return np.column_stack((keys[entries[:, 0]], entries[:, 1:]))


def amount_coordinates(frame):
    return np.column_stack([frame[name].to_numpy(float) if name in frame else np.full(len(frame), np.nan)
                            for name in ('amount_limit', 'amount_mid')])


@njit(inline='always')
def record_anchor_amounts(profile, amounts, a, b):
    for coordinate in range(2):
        x, y = amounts[a, coordinate], amounts[b, coordinate]
        if np.isfinite(x) and np.isfinite(y) and x > 0 and y > 0:
            ratio = x / y
            start = 3 * coordinate
            profile[start] = min(profile[start], ratio)
            profile[start + 1] = max(profile[start + 1], ratio)
            profile[start + 2] += 1


def anchor_profile_columns(profiles):
    return {name: profiles[:, index].astype(np.int64) if index % 3 == 2 else
            np.where(profiles[:, index // 3 * 3 + 2] > 0, profiles[:, index], np.nan)
            for index, name in enumerate(ANCHOR_AMOUNT_COLUMNS)}
