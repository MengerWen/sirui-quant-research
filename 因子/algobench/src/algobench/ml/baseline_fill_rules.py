"""Selection and execution for the F1–F9 frozen-baseline replay."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import fsum

import numpy as np

from .open5m_330_evaluation import select_quantile_group


SECOND = 1_000_000_000
MINUTE = 60 * SECOND
OPEN_AM = (9 * 60 + 30) * MINUTE
CLOSE_AM = (11 * 60 + 30) * MINUTE
OPEN_PM = 13 * 60 * MINUTE
CLOSE_PM = (14 * 60 + 57) * MINUTE
DECISION = (9 * 60 + 35) * MINUTE
DAY = 24 * 60 * MINUTE
BUY_FEE = .9e-4
SELL_FEE = 5.9e-4


def book_present(prices, quantities):
    prices, quantities = np.asarray(prices, float), np.asarray(quantities, float)
    return np.isfinite(prices) & (prices > 0) & np.isfinite(quantities) & (quantities > 0)


def select(scores, eligible, q, *, side):
    admitted = np.flatnonzero(eligible)
    if not admitted.size:
        return admitted
    tail = 'top' if side == 'long' else 'bottom'
    return admitted[select_quantile_group(np.asarray(scores)[admitted], quantile=q, tail=tail).members]


@dataclass(frozen=True)
class ExitSlice:
    stamp: int
    fraction: float
    price: float


class QuoteSide:
    """A side of the book in one continuous session, including explicit empty updates."""

    def __init__(self, times, prices, quantities, end):
        times = np.asarray(times, dtype=np.int64)
        prices = np.asarray(prices, dtype=float)
        if (times.ndim != 1 or times.shape != prices.shape or times.shape != np.shape(quantities)
                or np.any(times[1:] <= times[:-1]) or np.any(times >= end)):
            raise ValueError('Invalid session quote grid')
        ends = np.r_[times[1:], end][:len(times)]
        valid = book_present(prices, quantities)
        self.starts, self.ends, self.prices = times[valid], ends[valid], prices[valid]
        self.end = end

    def measure(self, start, end):
        left = self.ends.searchsorted(start, side='right')
        right = self.starts.searchsorted(end, side='left')
        overlap = np.minimum(self.ends[left:right], end) - np.maximum(self.starts[left:right], start)
        duration = int(overlap.sum())
        price = float(overlap @ self.prices[left:right]) / duration if duration else 0.
        return duration, price

    def minute_slices(self, start):
        i = self.starts.searchsorted(start, side='left')
        while i < len(self.starts):
            begin = int(self.starts[i])
            end = min(begin + MINUTE, self.end)
            duration, price = self.measure(begin, end)
            yield ExitSlice(end, duration / MINUTE, price)
            if duration == MINUTE:
                break
            i = self.starts.searchsorted(end, side='left')

    def scheduled_slice(self, start):
        duration, price = self.measure(start, self.end)
        if duration:
            yield ExitSlice(self.end, duration / (self.end - start), price)


@dataclass
class Position:
    """Fractions are relative to actual entry quantity. Each retry acts on the remainder."""

    side: str
    entry_fraction: float
    entry_price: float
    remaining: float = 1.
    sales: list[ExitSlice] = field(default_factory=list)
    terminal: str = ''
    terminal_stamp: int = 0
    terminal_price: float = 0.

    def __post_init__(self):
        if self.side not in ('long', 'short') or not 0 <= self.entry_fraction <= 1:
            raise ValueError('Invalid entry fraction or direction')
        if self.entry_fraction == 0:
            self.remaining = 0.
        elif not np.isfinite(self.entry_price) or self.entry_price <= 0:
            raise ValueError('Filled entry requires a positive price')

    def fill(self, trade):
        if not 0 <= trade.fraction <= 1:
            raise ValueError('Invalid exit fraction')
        if not self.remaining or not trade.fraction:
            return
        if (not np.isfinite(trade.price) or trade.price <= 0
                or self.sales and trade.stamp < self.sales[-1].stamp):
            raise ValueError('Invalid exit price or chronology')
        self.sales.append(ExitSlice(trade.stamp, self.remaining * trade.fraction, trade.price))
        self.remaining *= 1 - trade.fraction

    def finish(self, *, stamp, delisted=False, last_price=0.):
        if self.remaining <= 0:
            return
        if not delisted and (not np.isfinite(last_price) or last_price <= 0):
            raise ValueError('Open position requires a valid terminal valuation')
        self.terminal = 'delisted' if delisted else 'marked'
        self.terminal_stamp = stamp
        self.terminal_price = float(last_price)

    @property
    def released(self):
        if self.terminal == 'delisted':
            return self.terminal_stamp
        if not self.remaining and self.sales:
            return self.sales[-1].stamp
        return np.iinfo(np.int64).max if self.remaining else 0

    def outstanding(self, stamp):
        if stamp >= self.released:
            return 0.
        exited = fsum(sale.fraction for sale in self.sales if sale.stamp <= stamp)
        return self.entry_fraction * max(0., 1 - exited)

    def planned_return(self):
        if self.remaining and not self.terminal:
            raise ValueError('Open position requires terminal valuation')
        direction = self.side

        def tranche(price):
            return price / self.entry_price - 1 if direction == 'long' else self.entry_price / price - 1

        realized = fsum(sale.fraction * tranche(sale.price) for sale in self.sales)
        if self.terminal == 'delisted':
            realized -= self.remaining
        if self.terminal == 'marked':
            realized += self.remaining * tranche(self.terminal_price)
        return self.entry_fraction * realized

    def turnover(self):
        """Return buy and sell notional on unit planned opening capital."""
        if not self.entry_fraction:
            return 0., 0.
        if self.side == 'long':
            exited = fsum(sale.fraction * sale.price / self.entry_price for sale in self.sales)
            return self.entry_fraction, self.entry_fraction * exited
        covered = fsum(sale.fraction * sale.price / self.entry_price for sale in self.sales)
        return self.entry_fraction * covered, self.entry_fraction


@dataclass
class LegState:
    """Track a single configuration, independently of other q, horizons and legs."""

    held: dict = field(default_factory=dict)

    def available(self, codes, stamp):
        self.held = {code: (lot, weight) for code, (lot, weight) in self.held.items()
                     if lot.released > stamp}
        return ~np.isin(codes, list(self.held))

    def selection(self, scores, codes, eligible, stamp, q, *, side, intersection=None):
        available = self.available(codes, stamp)
        occupied = fsum(lot.outstanding(stamp) * weight for lot, weight in self.held.values())
        selected = select(scores, np.asarray(eligible, bool) & available, q, side=side)
        if intersection is not None:
            selected = selected[intersection[selected]]
        return selected, occupied, int((~available & eligible).sum())

    def register(self, selected, codes, positions, stamp):
        for i in selected:
            lot = positions.get(i)
            if lot is not None and lot.released > stamp and lot.entry_fraction:
                self.held[codes[i]] = lot, 1. / len(selected)

    def trade(self, scores, codes, eligible, positions, stamp, q, *, side):
        selected, occupied, blocked = self.selection(scores, codes, eligible, stamp, q, side=side)
        if not selected.size:
            return selected, 0., occupied, blocked
        self.register(selected, codes, dict(enumerate(positions)), stamp)
        result = fsum(positions[i].planned_return() for i in selected) / len(selected)
        return selected, result, occupied, blocked
