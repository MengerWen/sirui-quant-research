"""Causal opening depth primitives for the registered H01 research."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class OpeningDepth:
    prices: np.ndarray
    quantities: np.ndarray
    valid: np.ndarray
    seconds: np.ndarray
    adjacent: np.ndarray


def opening_depth(stamps, prices, quantities, *, start, end, maximum_gap):
    """Check full ten-level frames and preserve breaks in the observed path.

    Prices and quantities have shape (frame, side, level), with bid before ask.
    Timestamps and the window bounds use the source clock in nanoseconds.
    """
    stamps = np.asarray(stamps, dtype=np.int64)
    prices = np.asarray(prices, dtype=np.float64)
    quantities = np.asarray(quantities, dtype=np.float64)
    shape = (len(stamps), 2, 10)
    gaps = np.diff(stamps)
    if (prices.shape != shape or quantities.shape != shape or np.any(gaps <= 0)
            or not start < end or maximum_gap <= 0 or np.any((stamps < start) | (stamps >= end))):
        raise ValueError('Opening depth expects unique ordered timestamps in the half-open window')
    valid = (np.isfinite(prices).all(axis=(1, 2)) & np.isfinite(quantities).all(axis=(1, 2))
             & (prices > 0).all(axis=(1, 2)) & (quantities > 0).all(axis=(1, 2))
             & (prices[:, 0, 0] < prices[:, 1, 0])
             & (np.diff(prices[:, 0], axis=1) < 0).all(axis=1)
             & (np.diff(prices[:, 1], axis=1) > 0).all(axis=1))
    duration = np.diff(np.append(stamps, end))
    seconds = np.where(valid & (duration <= maximum_gap), duration / 1e9, 0.)
    adjacent = valid[:-1] & valid[1:] & (gaps <= maximum_gap)
    return OpeningDepth(prices, quantities, valid, seconds, adjacent)


def depth_flow(day):
    """Return the raw ten-level OFI and duration-weighted mean two-sided depth."""
    missing = np.full(10, np.nan)
    if not day.seconds.size or not day.seconds[-1] or not day.adjacent.any():
        return missing, missing.copy()
    old_bid, old_ask = day.prices[:-1, 0], day.prices[:-1, 1]
    bid, ask = day.prices[1:, 0], day.prices[1:, 1]
    past_q, current_q = day.quantities[:-1], day.quantities[1:]
    increments = (np.where(bid >= old_bid, current_q[:, 0], 0.)
                  - np.where(bid <= old_bid, past_q[:, 0], 0.)
                  - np.where(ask <= old_ask, current_q[:, 1], 0.)
                  + np.where(ask >= old_ask, past_q[:, 1], 0.))
    total_depth = day.quantities[day.valid].sum(axis=1) / 2.
    return increments[day.adjacent].sum(axis=0), np.average(total_depth, weights=day.seconds[day.valid], axis=0)


def residual_flow(ofi_days, depth_days, *, lookback=20, minimum_days=10):
    """Normalize and regress using only preceding calendar rows, with gaps kept."""
    ofi_days, depth_days = np.asarray(ofi_days, dtype=float), np.asarray(depth_days, dtype=float)
    if ofi_days.shape != depth_days.shape or ofi_days.ndim != 2 or ofi_days.shape[1] != 10:
        raise ValueError('Flow and depth need ten columns on the same calendar')
    if not 2 <= minimum_days <= lookback:
        raise ValueError('Insufficient regression history')
    normalized = np.full((len(ofi_days), 3), np.nan)
    result = np.full((len(ofi_days), 2), np.nan)
    for at, ofi in enumerate(ofi_days):
        start = max(0, at - lookback)
        prior = depth_days[start:at]
        complete = np.isfinite(prior).all(axis=1) & (prior > 0).all(axis=1)
        if complete.sum() < minimum_days or not np.isfinite(ofi).all():
            continue
        x = ofi / prior[complete].mean(axis=0)
        normalized[at] = (x[0], x[1:5].mean(), x[5:].mean())
        rows = normalized[start:at]
        rows = rows[np.isfinite(rows).all(axis=1)]
        if len(rows) < minimum_days:
            continue
        centered = rows[:, 0] - rows[:, 0].mean()
        variance = float(centered @ centered)
        if variance > 0:
            beta = centered @ rows[:, 1:] / variance
            conditional = rows[:, 1:].mean(axis=0) + beta * (x[0] - rows[:, 0].mean())
            result[at] = normalized[at, 1:] - conditional
    return result


def gap_cost(day, q0, tick):
    """Time-weighted cost increment and fraction of valid time with enough depth."""
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError('A positive price tick is required')
    result = np.full(2, np.nan)
    coverage = np.full(2, np.nan)
    if not np.isfinite(q0) or q0 <= 0 or not day.seconds.any():
        return result, coverage
    weights = day.seconds[day.valid]
    mid = day.prices[day.valid, :, 0].mean(axis=1)
    for side in range(2):
        prices = day.prices[day.valid, side]
        qty = day.quantities[day.valid, side]
        covered = (qty.sum(axis=1) >= 2 * q0) & (weights > 0)
        coverage[side] = weights[covered].sum() / weights.sum()
        if not covered.any():
            continue
        qty = qty[covered]
        previous = np.cumsum(qty, axis=1) - qty
        near = np.clip(q0 - previous, 0., qty)
        far = np.clip(2 * q0 - previous, 0., qty)
        px = prices[covered]
        cost = np.abs((far * px).sum(axis=1) / (2 * q0) - mid[covered])
        cost -= np.abs((near * px).sum(axis=1) / q0 - mid[covered])
        result[side] = np.average(cost / tick, weights=weights[covered])
    return result, coverage
