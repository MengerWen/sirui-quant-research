"""Fixed-notional staggered cohorts on a caller-supplied observation calendar.

This is weight/turnover accounting, not a share-level execution simulator:
no price drift, fill/slippage inference or forced terminal liquidation.
"""
from __future__ import annotations

from collections import defaultdict, deque
import math
import numpy as np
import pandas as pd


class StaggeredBook:
    def __init__(self, horizon, rebalance_every):
        if (type(horizon) is not int or horizon < 1 or
                type(rebalance_every) is not int or rebalance_every < 1):
            raise ValueError('horizon and rebalance_every must be positive integers')
        self.horizon = horizon
        self.rebalance_every = rebalance_every
        self.slots = math.ceil(horizon / rebalance_every)
        self.cohorts = deque()
        self.weights = pd.Series(dtype=float)

    def rebalances(self, index):
        return index % self.rebalance_every == 0

    def advance(self, index, proposed):
        """Expire old sleeves; net buys/sells at the same observation; cash is not traded."""
        old = self.weights
        while self.cohorts and self.cohorts[0][0] <= index:
            self.cohorts.popleft()
        entered = self.rebalances(index)
        if entered and not proposed.empty:
            self.cohorts.append((index + self.horizon, proposed.astype(float)))
        if not self.cohorts:
            current = pd.Series(dtype=float)
        elif len(self.cohorts) == 1:
            raw = self.cohorts[0][1]
            current = (raw / self.slots)
            current = current[current != 0.]
        else:
            # Sum exact unscaled cohort weights with math.fsum before scaling by slots
            # so exact long/short cancellations yield exact 0.0 without dropping tiny real weights.
            buckets = defaultdict(list)
            for _, raw in self.cohorts:
                for asset, weight in raw.items():
                    buckets[asset].append(float(weight))
            netted = {}
            for asset, parts in buckets.items():
                total = math.fsum(parts)
                if total != 0.:
                    netted[asset] = total / self.slots
            current = pd.Series(netted, dtype=float)
        self.weights = current
        return dict(two_way_turnover=float(current.subtract(old, fill_value=0).abs().sum()),
                    capital_utilization=float(sum(raw.abs().sum() for _, raw in self.cohorts) / self.slots),
                    concurrent_positions=sum(len(raw) for _, raw in self.cohorts),
                    held_assets=len(current), net_gross_weight=float(current.abs().sum()),
                    max_single_asset_weight=float(current.abs().max()) if len(current) else 0.,
                    rebalance=entered)

    def marked_return(self, prices, *, missing_exit_penalty=None):
        if self.weights.empty:
            return 0.
        returns = prices.reindex(self.weights.index).to_numpy(float)
        weights = self.weights.to_numpy()
        known = np.isfinite(returns)
        if known.all():
            return float(weights @ returns)
        if missing_exit_penalty is None:
            return np.nan
        # Impute a loss on absolute held notional, including short positions.
        return float(weights[known] @ returns[known] + np.abs(weights[~known]).sum() * missing_exit_penalty)
