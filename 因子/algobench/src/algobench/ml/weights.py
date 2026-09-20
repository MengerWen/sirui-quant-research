"""Date-balanced exponential training weights and objective mappings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable, Sequence

import numpy as np

from .contracts import ContractError


HALF_LIVES = (120, 60, 40, 20)


@dataclass(frozen=True)
class WeightResult:
    values: np.ndarray
    raw_values: np.ndarray
    ages: np.ndarray
    row_dates: tuple[date, ...]
    half_life: int
    normalization_mean: float


def date_balanced_decay_weights(row_dates: Sequence[date], eligible: Iterable[bool], *, half_life: int) -> WeightResult:
    if half_life not in HALF_LIVES:
        raise ContractError(f"half-life must be one of {HALF_LIVES}")
    dates = tuple(row_dates)
    mask = np.asarray(tuple(eligible), dtype=bool)
    if len(dates) != mask.size or not mask.any():
        raise ContractError("row dates and nonempty eligible mask must align")
    date_ordinals = np.fromiter(
        (day.toordinal() for day in dates), dtype=np.int32, count=len(dates),
    )
    eligible_date_ordinals, inverse, counts = np.unique(
        date_ordinals[mask], return_inverse=True, return_counts=True,
    )
    ages_by_date = (
        eligible_date_ordinals.size
        - 1
        - np.arange(eligible_date_ordinals.size, dtype=np.int64)
    )
    # Python's scalar ``**`` and NumPy's vectorized power differ by an ulp for
    # some frozen H/age pairs.  Evaluate the exact old scalar expression only
    # once per date, then gather it by the np.unique inverse map.
    raw_by_date = np.fromiter(
        (
            2.0 ** (-int(age) / half_life) / int(count)
            for age, count in zip(ages_by_date, counts, strict=True)
        ),
        dtype=np.float64,
        count=eligible_date_ordinals.size,
    )
    raw = np.zeros(mask.size, dtype=np.float64)
    ages = np.full(mask.size, -1, dtype=np.int64)
    ages[mask] = ages_by_date[inverse]
    raw[mask] = raw_by_date[inverse]
    normalization_mean = float(raw[mask].mean())
    values = np.zeros_like(raw)
    values[mask] = raw[mask] / normalization_mean
    return WeightResult(values, raw, ages, dates, half_life, normalization_mean)


def normalized_weighted_loss(losses: Iterable[float], weights: Iterable[float]) -> float:
    loss = np.asarray(tuple(losses), dtype=np.float64)
    weight = np.asarray(tuple(weights), dtype=np.float64)
    if loss.shape != weight.shape or not np.isfinite(loss).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("losses and nonnegative weights must be finite and aligned")
    return float(np.dot(loss, weight) / weight.sum())


def sklearn_ridge_raw_alpha(normalized_lambda: float, sum_weights: float) -> float:
    if normalized_lambda < 0 or sum_weights <= 0:
        raise ContractError("invalid normalized lambda or weight sum")
    # sklearn minimizes sum(w * squared_error) + alpha * ||beta||^2.
    return float(sum_weights * normalized_lambda)


# ---------------------------------------------------------------------------
# Trading-day age and decay primitives shared by later study contracts.
#
# These are deliberately parameter-free about the frozen half-life table: the
# 127-factor line keeps ``HALF_LIVES`` above, while newer contracts supply
# their own policy and validate it themselves.
# ---------------------------------------------------------------------------


def trading_day_ages(
    row_dates: Sequence[date], *, calendar: Sequence[date],
) -> np.ndarray:
    """Age of each row in trading days, counted back from the calendar end."""

    ordered = tuple(calendar)
    if not ordered or ordered != tuple(sorted(set(ordered))):
        raise ContractError("the age calendar must be unique and increasing")
    position = {day: index for index, day in enumerate(ordered)}
    last = len(ordered) - 1
    ages = np.empty(len(tuple(row_dates)), dtype=np.int64)
    for index, day in enumerate(row_dates):
        if day not in position:
            raise ContractError(f"row date is outside the age calendar: {day}")
        ages[index] = last - position[day]
    return ages


def exponential_time_decay(ages: np.ndarray, *, half_life: int | None) -> np.ndarray:
    """``2 ** (-age / half_life)``; a null half-life means no decay."""

    age_array = np.asarray(ages, dtype=np.float64)
    if np.any(age_array < 0):
        raise ContractError("trading-day ages must be nonnegative")
    if half_life is None:
        return np.ones_like(age_array)
    if not isinstance(half_life, int) or isinstance(half_life, bool) or half_life <= 0:
        raise ContractError("half-life must be a positive integer or null")
    return np.power(2.0, -age_array / float(half_life))
