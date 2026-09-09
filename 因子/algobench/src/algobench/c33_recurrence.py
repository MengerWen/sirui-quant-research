"""Shared profile fields for the first qualifying pair at each recurrence anchor."""
import numpy as np
from numba import njit


ANCHOR_AMOUNT_COLUMNS = [f'{measure}_anchor_{coordinate}_{suffix}'
    for coordinate in ('amount_limit', 'amount_mid')
    for measure, suffix in (('min', 'ratio'), ('max', 'ratio'), ('valid', 'count'))]
STATE_CHANGE_COLUMNS = ['state', 'left_bin', 'right_bin', 'changed_occurrence_count', 'comparable_occurrence_count']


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
