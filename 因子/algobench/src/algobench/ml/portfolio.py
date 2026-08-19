"""Frozen predictive combinations and gross-signal portfolio diagnostics."""

from __future__ import annotations

from typing import Mapping, Sequence

import numpy as np

from .contracts import ContractError
from .metrics import average_rank


APPROVED_COMBINATIONS = frozenset({"pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge"})


def require_approved_combination(combination: str) -> None:
    if combination not in APPROVED_COMBINATIONS:
        raise ContractError(f"unapproved representation/predictor combination: {combination}")


def fractional_decile_weights(scores: Sequence[float]) -> np.ndarray:
    values = np.asarray(scores, dtype=np.float64)
    if values.ndim != 1 or not values.size or not np.isfinite(values).all():
        raise ContractError("decile scores must be finite and nonempty")
    n = values.size
    weights = np.zeros((n, 10), dtype=np.float64)
    order = np.argsort(values, kind="stable")
    start = 0
    while start < n:
        end = start + 1
        while end < n and values[order[end]] == values[order[start]]:
            end += 1
        block_a, block_b = start / n, end / n
        width = block_b - block_a
        for decile in range(10):
            overlap = max(0.0, min(block_b, (decile + 1) / 10) - max(block_a, decile / 10))
            membership = overlap / width
            weights[order[start:end], decile] = membership / (0.1 * n)
        start = end
    if not np.allclose(weights.sum(axis=0), 1.0, atol=1e-12):
        raise ContractError("fractional decile weights do not close to one")
    return weights


def decile_returns(scores: Sequence[float], raw_returns: Sequence[float]) -> dict[str, object]:
    returns = np.asarray(raw_returns, dtype=np.float64)
    weights = fractional_decile_weights(scores)
    if returns.shape != (weights.shape[0],):
        raise ContractError("decile returns do not align with scores")
    finite = np.isfinite(returns)
    observed = np.where(finite, returns, 0.0)
    q = weights.T @ observed
    missing_weight = weights.T @ (~finite).astype(float)
    return {
        "quantile_returns": q,
        "raw_q10_minus_q1": float(q[9] - q[0]),
        "gross1_q10_minus_q1": float(0.5 * (q[9] - q[0])),
        "unobserved_weight_by_quantile": missing_weight,
        "raw_spread_gross_exposure": 2.0,
        "gross1_spread_gross_exposure": 1.0,
        "raw_spread_round_trip_turnover": 4.0,
        "gross1_spread_round_trip_turnover": 2.0,
    }


def requested_quantile_portfolio_returns(
    scores: Sequence[float], raw_returns: Sequence[float],
) -> dict[str, float]:
    """Return the three user-requested equal-weight gross portfolios.

    Ties at a quantile boundary retain the existing fractional-membership
    contract.  The short leg is signed as PnL, so a negative underlying return
    is a positive short return.  The long-short spread uses one full long and
    one full short leg; positive rescaling would not change its Sharpe ratio.
    """
    quantiles = np.asarray(
        decile_returns(scores, raw_returns)["quantile_returns"],
        dtype=np.float64,
    )
    return {
        "long_top20_return": float(0.5 * (quantiles[8] + quantiles[9])),
        "short_bottom20_return": float(-0.5 * (quantiles[0] + quantiles[1])),
        "long_short_top10_bottom10_return": float(quantiles[9] - quantiles[0]),
    }


def continuous_rank_weights(scores: Sequence[float]) -> np.ndarray:
    values = np.asarray(scores, dtype=np.float64)
    ranks = average_rank(values)
    percentile = (ranks - 0.5) / values.size
    centered = percentile - percentile.mean()
    gross = float(np.abs(centered).sum())
    if gross <= 1e-12:
        raise ContractError("constant scores cannot form continuous rank weights")
    weights = centered / gross
    if abs(weights.sum()) > 1e-12 or abs(np.abs(weights).sum() - 1.0) > 1e-12:
        raise ContractError("continuous rank weights violate net0/gross1")
    return weights


def gross_signal_return(weights: Sequence[float], raw_returns: Sequence[float]) -> dict[str, object]:
    weight = np.asarray(weights, dtype=np.float64)
    returns = np.asarray(raw_returns, dtype=np.float64)
    if weight.shape != returns.shape or not np.isfinite(weight).all():
        raise ContractError("portfolio weights and returns must align")
    finite = np.isfinite(returns)
    unobserved = float(np.abs(weight[~finite]).sum())
    gross = float(np.abs(weight).sum())
    return {
        "gross_return": float(np.dot(weight, np.where(finite, returns, 0.0))),
        "unobserved_absolute_weight": unobserved,
        "valid": unobserved <= 0.05 * gross,
        "gross_exposure": gross,
        "net_exposure": float(weight.sum()),
        "cost_status": "not_evaluated_costs_deferred",
    }


def cross_day_weight_churn(previous: Mapping[str, float], current: Mapping[str, float]) -> float:
    codes = set(previous).union(current)
    return 0.5 * sum(abs(float(current.get(code, 0.0)) - float(previous.get(code, 0.0))) for code in codes)


def intraday_round_trip_gross_turnover(weights: Sequence[float]) -> float:
    return 2.0 * float(np.abs(np.asarray(weights, dtype=np.float64)).sum())
