"""Self-financing base holdings and the share/cash differences from adding T."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .contracts import ContractError


def target_units(weights, reference, opening, nav):
    """Convert weights at their reference close, then size at the execution open.

    Prices are in the same economic share units on both dates. Multiplying each
    observed price by its as-of cumulative factor lets those units stay fixed
    across splits and reinvested dividends, including on open T transactions.
    """
    weights, reference, opening = (np.asarray(x, dtype=float) for x in (weights, reference, opening))
    if (weights.ndim != 1 or weights.shape != reference.shape or weights.shape != opening.shape
            or not np.isfinite(weights).all() or np.any(weights < 0)
            or not np.isfinite(nav) or nav <= 0):
        raise ContractError('Invalid base sizing inputs')
    active = weights > 0
    if (not active.any() or not np.isfinite(reference[active]).all()
            or not np.isfinite(opening[active]).all()
            or np.any(reference[active] <= 0) or np.any(opening[active] <= 0)):
        raise ContractError('Base sizing requires positive as-of marks for target securities')
    relative = weights[active] / reference[active]
    target = np.zeros_like(weights)
    target[active] = relative * (nav / (relative @ opening[active]))
    return target


def market_value(units, prices):
    active = units != 0
    marks = prices[active]
    if not np.isfinite(marks).all() or np.any(marks < 0):
        raise ContractError('Missing valuation for a held security')
    return float(units[active] @ marks)


def transaction_fees(quantities, prices, rates):
    quantities = np.asarray(quantities, dtype=float)
    active = quantities != 0
    notionals = quantities[active] * np.asarray(prices)[active]
    return float(np.sum(np.abs(notionals) * np.where(notionals > 0, rates[0], rates[1])))


class BaseBook:
    def __init__(self, size, nominal, fee_rates=(0., 0.)):
        if not np.isfinite(nominal) or nominal <= 0:
            raise ContractError('Initial nominal value must be finite and positive')
        self.units = np.zeros(size)
        self.target = np.zeros(size)
        self.cash = float(nominal)
        self.fee_rates = fee_rates
        self.fees = 0.

    def open(self, prices, executable, target=None):
        if target is not None:
            self.target = target.copy()
        changed = np.asarray(executable, dtype=bool) & (self.target != self.units)
        change = self.target[changed] - self.units[changed]
        cost = transaction_fees(change, prices[changed], self.fee_rates)
        self.cash -= market_value(change, prices[changed]) + cost
        self.fees += cost
        self.units[changed] = self.target[changed]

    def retire(self, indices):
        self.units[indices] = 0.
        self.target[indices] = 0.

    def value(self, prices):
        return self.cash + market_value(self.units, prices)


@dataclass
class OpenTrade:
    direction: int
    remaining: float
    entry_price: float


class OverlayBook:
    """Maintain actual inventory and cash flows of its deviation from the base."""

    def __init__(self, size, market=None, fee_rates=(0., 0.)):
        self.units = np.zeros(size)
        self.base_units = np.zeros(size)
        self.salable = np.zeros(size)
        self.cash_difference = 0.
        self.market = market
        self.market_cash = np.zeros(2) if market is not None else None
        self.pending: dict[tuple[int, int], OpenTrade] = {}
        self.fee_rates = fee_rates
        self.fees_difference = 0.

    def open(self, base_units, prices, executable):
        self.salable[:] = self.units
        target = base_units.copy()
        reserved = np.zeros_like(self.units)
        for (index, _), lot in self.pending.items():
            target[index] += lot.direction * lot.remaining
            if lot.direction == 1:
                reserved[index] = lot.remaining
        # A reduction can use only physical shares that a prior long T does not
        # need for its exit. A later short cover can make a blocked reduction
        # executable on a subsequent open.
        target = np.maximum(target, reserved)
        traded = np.asarray(executable, dtype=bool) & (target != self.units)
        self.salable[traded] = np.minimum(self.salable[traded], target[traded])
        actual_cash_flow = market_value(self.units[traded] - target[traded], prices[traded])
        base_cash_flow = market_value(self.base_units - base_units, prices)
        self.cash_difference += actual_cash_flow - base_cash_flow
        actual_fees = transaction_fees(target[traded] - self.units[traded], prices[traded], self.fee_rates)
        base_fees = transaction_fees(base_units - self.base_units, prices, self.fee_rates)
        self.cash_difference -= actual_fees - base_fees
        self.fees_difference += actual_fees - base_fees
        if self.market_cash is not None:
            actual_change = self.units[traded] - target[traded]
            base_change = self.base_units - base_units
            actual_market = self.market[traded]
            for i in range(2):
                members = self.market == i
                traded_members = actual_market == i
                self.market_cash[i] += (
                    market_value(actual_change[traded_members], prices[traded][traded_members])
                    - market_value(base_change[members], prices[members])
                    - transaction_fees(-actual_change[traded_members], prices[traded][traded_members], self.fee_rates)
                    + transaction_fees(-base_change[members], prices[members], self.fee_rates)
                )
        self.units[traded] = target[traded]
        self.base_units[:] = base_units

    def enter(self, index, direction, budget, price, fraction):
        key = index, direction
        if key in self.pending or budget <= 0 or fraction == 0:
            return 0.
        if (direction not in (-1, 1) or not 0 < fraction <= 1
                or not np.isfinite(price) or price <= 0 or not np.isfinite(budget)):
            raise ContractError('Invalid T entry')
        long = self.pending.get((index, 1))
        reserved = long.remaining if direction == -1 and long else 0.
        quantity = min(budget / price * fraction, self.salable[index] - reserved)
        if quantity > 0:
            self.pending[key] = OpenTrade(direction, quantity, price)
            self._trade(index, direction * quantity, price)
        return max(0., quantity)

    def exit(self, index, direction, quantity, price, *, final=False):
        key = index, direction
        lot = self.pending[key]
        if final or abs(quantity - lot.remaining) <= lot.remaining * 1e-12:
            quantity = lot.remaining
        if (not 0 < quantity <= lot.remaining or not np.isfinite(price) or price <= 0):
            raise ContractError('Invalid T exit')
        self._trade(index, -lot.direction * quantity, price)
        lot.remaining -= quantity
        if not lot.remaining:
            del self.pending[key]

    def _trade(self, index, signed_quantity, price):
        if signed_quantity < 0:
            available = min(self.units[index], self.salable[index])
            if -signed_quantity > available + abs(available) * 1e-12:
                raise ContractError('T sale exceeds salable holdings')
            self.salable[index] = max(0., self.salable[index] + signed_quantity)
        self.units[index] = max(0., self.units[index] + signed_quantity)
        cost = abs(signed_quantity * price) * self.fee_rates[0 if signed_quantity > 0 else 1]
        self.fees_difference += cost
        self._cash(index, -signed_quantity * price - cost)

    def _cash(self, index, amount):
        self.cash_difference += amount
        if self.market_cash is not None:
            self.market_cash[self.market[index]] += amount

    def retire(self, indices):
        for index in indices:
            self.pending.pop((index, 1), None)
            lot = self.pending.pop((index, -1), None)
            if lot is not None:
                # F5 charges the remaining entry notional as a loss on either
                # side. Remove the short sale proceeds as well as that loss.
                self._cash(index, -2 * lot.remaining * lot.entry_price)
        self.units[indices] = 0.
        self.base_units[indices] = 0.

    def value(self, base, prices):
        return self.cash_difference + market_value(self.units - base.units, prices)

    def market_values(self, base, prices):
        difference = self.units - base.units
        return tuple(float(self.market_cash[i]) + market_value(
            difference[self.market == i], prices[self.market == i]) for i in range(2))


def daily_values(base, addition, previous_base, previous_addition):
    wealth = base + addition
    previous_wealth = previous_base + previous_addition
    pnl = addition - previous_addition
    return dict(base=base, addition=addition, wealth=wealth, pnl=pnl,
                enhancement=pnl / previous_base if previous_base > 0 else None,
                base_return=(base - previous_base) / previous_base if previous_base > 0 else None,
                wealth_return=(wealth - previous_wealth) / previous_wealth if previous_wealth > 0 else None)
