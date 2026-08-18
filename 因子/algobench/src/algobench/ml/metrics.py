"""Date-equal prediction validity and metrics."""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np

from .contracts import ContractError


def average_rank(values: Iterable[float]) -> np.ndarray:
    x = np.asarray(tuple(values), dtype=np.float64)
    if x.ndim != 1 or not np.isfinite(x).all():
        raise ContractError("ranks require finite one-dimensional values")
    order = np.argsort(x, kind="stable")
    ranks = np.empty(x.size, dtype=np.float64)
    start = 0
    while start < x.size:
        end = start + 1
        while end < x.size and x[order[end]] == x[order[start]]:
            end += 1
        ranks[order[start:end]] = (start + 1 + end) / 2.0
        start = end
    return ranks


def data_validity(*, n_prediction: int, n_evaluation: int, x_valid: bool, target_valid: bool) -> tuple[bool, int]:
    threshold = max(1000, math.ceil(0.5 * n_prediction))
    return x_valid and target_valid and n_evaluation >= threshold, threshold


def daily_rankic(scores: Iterable[float], raw_returns: Iterable[float], *, minimum_count: int = 1000) -> float:
    score = np.asarray(tuple(scores), dtype=np.float64)
    returns = np.asarray(tuple(raw_returns), dtype=np.float64)
    if score.shape != returns.shape or score.size < minimum_count:
        raise ContractError("daily RankIC inputs are incomplete or below the frozen minimum")
    if not np.isfinite(score).all() or not np.isfinite(returns).all():
        raise ContractError("data-valid date contains missing/nonfinite prediction or return")
    if np.ptp(score) <= 1.0e-12:
        raise ContractError("data-valid date contains a constant candidate score")
    return_rank = average_rank(returns)
    return daily_rankic_against_ranked_returns(
        score, return_rank, minimum_count=minimum_count,
    )


def daily_rankic_against_ranked_returns(
    scores: Iterable[float], return_rank: Iterable[float], *, minimum_count: int = 1000,
) -> float:
    """Compute RankIC while reusing one immutable return rank per date."""

    score = np.asarray(tuple(scores), dtype=np.float64)
    ranked_returns = np.asarray(tuple(return_rank), dtype=np.float64)
    if score.shape != ranked_returns.shape or score.size < minimum_count:
        raise ContractError("daily RankIC ranked inputs are incomplete or below the frozen minimum")
    if not np.isfinite(score).all() or not np.isfinite(ranked_returns).all():
        raise ContractError("data-valid date contains missing/nonfinite prediction or return rank")
    if np.ptp(score) <= 1.0e-12:
        raise ContractError("data-valid date contains a constant candidate score")
    score_rank = average_rank(score)
    return_rank = ranked_returns
    if np.ptp(return_rank) <= 1.0e-12:
        raise ContractError("data-valid date contains a constant raw-return rank")
    return float(np.corrcoef(score_rank, return_rank)[0, 1])


def equal_date_losses(prediction_days: Iterable[np.ndarray], target_days: Iterable[np.ndarray]) -> dict[str, float]:
    mse: list[float] = []
    mae: list[float] = []
    huber: list[float] = []
    delta = 1.345
    for prediction, target in zip(prediction_days, target_days, strict=True):
        p = np.asarray(prediction, dtype=np.float64)
        y = np.asarray(target, dtype=np.float64)
        if p.shape != y.shape or not np.isfinite(p).all() or not np.isfinite(y).all():
            raise ContractError("daily prediction and target arrays must be finite and aligned")
        error = p - y
        absolute = np.abs(error)
        mse.append(float(np.mean(error**2)))
        mae.append(float(np.mean(absolute)))
        huber.append(float(np.mean(np.where(absolute <= delta, 0.5 * error**2, delta * (absolute - 0.5 * delta)))))
    return {"mean_daily_mad_z_MSE": float(np.mean(mse)), "mean_daily_mad_z_MAE": float(np.mean(mae)), "mean_daily_huber": float(np.mean(huber))}
