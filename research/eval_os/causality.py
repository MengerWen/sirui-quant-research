"""Generator contract checks, not a substitute for auditing upstream PIT availability."""
from __future__ import annotations

import numpy as np
import pandas as pd


def _generate(generator_fn, data):
    result = generator_fn(data.copy(deep=True))
    if not isinstance(result, (pd.Series, pd.DataFrame)) or not result.index.equals(data.index):
        raise ValueError('generator must return a Series/DataFrame aligned to input row index')
    return result


def _same(left, right, context, atol):
    try:
        check = pd.testing.assert_series_equal if isinstance(left, pd.Series) else pd.testing.assert_frame_equal
        check(left, right, check_exact=atol == 0, atol=atol, rtol=0)
    except (AssertionError, TypeError) as exc:
        raise ValueError(f'causal_leak: {context}') from exc


def verify_label_poison(generator_fn, full_data, *, label_columns=('forward_return',), atol=0):
    """Independently replace each forbidden future label; signals must be invariant."""
    original = _generate(generator_fn, full_data)
    for column in label_columns:
        if column not in full_data:
            raise ValueError(f'missing poison label: {column}')
        poisoned = full_data.copy(deep=True)
        values = np.random.default_rng(20261207).normal(size=len(poisoned))
        poisoned[column] = values
        _same(original, _generate(generator_fn, poisoned), f'forbidden label {column}', atol)
    return True


def verify_generator_causality(generator_fn, full_data, cutoff_dates, *, date='date', label_columns=None, atol=0):
    """Assert prefix invariance at every requested cutoff and independence from future labels.

    Declare all forward-label columns (default detects forward_return). Raw input columns
    must already be PIT-correct. Output order/index and missing values must agree exactly.
    """
    if full_data.empty or not full_data.index.is_unique or full_data[date].isna().any() or atol < 0:
        raise ValueError('requires nonempty unique row index, valid dates and tolerance')
    stamps = pd.to_datetime(full_data[date])
    full = _generate(generator_fn, full_data)
    cutoffs = list(cutoff_dates)
    if not cutoffs:
        raise ValueError('at least one proper cutoff required')
    for cutoff in cutoffs:
        mask = stamps <= pd.Timestamp(cutoff)
        if not mask.any() or mask.all():
            raise ValueError('cutoff must leave both history and future observations')
        _same(full.loc[mask], _generate(generator_fn, full_data.loc[mask]), f'prefix at {cutoff}', atol)
    labels = tuple(dict.fromkeys([*(('forward_return',) if 'forward_return' in full_data else ()), *(label_columns or ())]))
    return verify_label_poison(generator_fn, full_data, label_columns=labels, atol=atol) if labels else True
