"""Continuous evaluation of the two-market frozen baselines on a common base."""
from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import product
from math import sqrt

import numpy as np

from algobench.ml.baseline_base_position import (
    BaseBook, OverlayBook, daily_values, market_value, target_units, transaction_fees,
)
from algobench.ml.baseline_fill_rules import DECISION, select
from algobench.ml.contracts import ContractError


WEIGHTS = ('index', 'equal')
SORTING = ('combined', 'separate')
HORIZONS = ('morning', 'close')
QUANTILES = (1, 5, 10, 20)
STAGES = ('oof', 'test_seen', 'test_unseen')
TOLERANCE = dict(rtol=1e-10, atol=1e-12)


@dataclass(frozen=True)
class Configuration:
    weight: str
    sorting: str
    horizon: str
    strategy: str
    q: int
    trade_fraction: float = .1

    @property
    def key(self):
        key = '-'.join((self.weight, self.sorting, self.horizon, self.strategy, str(self.q)))
        return key if self.trade_fraction == .1 else key + f'-t{self.trade_fraction * 100:g}'


CONFIGURATIONS = tuple(Configuration(*key) for key in product(
    WEIGHTS, SORTING, HORIZONS, ('L', 'A'), QUANTILES))


@dataclass(frozen=True)
class PriceDay:
    date: str
    stamp: int
    stage: str
    opening: np.ndarray
    closing: np.ndarray
    factors: np.ndarray
    executable: np.ndarray
    members: np.ndarray
    retired: np.ndarray
    weights: np.ndarray | None = None
    reference: np.ndarray | None = None


@dataclass(frozen=True)
class BaseDay:
    units: np.ndarray
    budget: np.ndarray
    value: float
    markets: tuple | None = None
    initial: tuple | None = None


def base_path(days, weight, nominal, *, market=None, fee_rates=(0., 0.)):
    book = BaseBook(len(days[0].opening), nominal, fee_rates)
    result = []
    budget = np.zeros_like(book.units)
    initial = None
    cash = None
    groups = () if market is None else (market == 0, market == 1)
    for day in days:
        book.retire(day.retired)
        target = None
        if day.weights is not None:
            opening_value = book.value(day.opening)
            if weight == 'index':
                target = target_units(day.weights, day.reference, day.opening, opening_value)
            else:
                target = target_units(day.weights > 0, day.opening, day.opening, opening_value)
        if groups and initial is None:
            if target is None:
                raise ContractError('Market attribution requires a base target on the first day')
            shanghai = market_value(target[groups[0]], day.opening[groups[0]])
            initial = (shanghai, nominal - shanghai)
            if min(initial) <= 0:
                raise ContractError('Both markets need positive initial base capital')
            cash = list(initial)
        before = book.units.copy() if groups else None
        book.open(day.opening, day.executable, target)
        value = book.value(day.closing)
        attributed = None
        if groups:
            change = book.units - before
            for i, members in enumerate(groups):
                cash[i] -= (market_value(change[members], day.opening[members])
                            + transaction_fees(change[members], day.opening[members], fee_rates))
            attributed = tuple(cash[i] + market_value(book.units[m], day.closing[m])
                               for i, m in enumerate(groups))
        result.append(BaseDay(book.units.copy(), budget, value, attributed, initial))
        budget = .1 * book.units * np.where(book.units > 0, day.closing, 0.)
    return result


def select_market(scores, admitted, shanghai, q, *, side, sorting):
    if sorting == 'combined':
        return select(scores, admitted, q, side=side)
    return np.concatenate([select(scores, admitted & group, q, side=side)
                           for group in (shanghai, ~shanghai)])


@dataclass(frozen=True)
class ExecutionDay:
    score: np.ndarray
    eligible: np.ndarray
    entry_fraction: dict
    entry_price: dict
    exit_fraction: dict
    exit_price: dict
    delayed: dict
    exit_stamp: int

    def trade_slices(self, index, side):
        tranches = self.delayed.get((index, side))
        if tranches is not None:
            return tranches
        fraction = self.exit_fraction[side][index]
        if fraction:
            return ((self.exit_stamp, fraction, self.exit_price[side][index]),)
        return ()


@dataclass
class EntryAudit:
    date: str
    index: int
    side: str
    status: str
    planned: float
    entry_fraction: float
    window_end: int
    entered: float = 0.
    closed_entry: float = 0.
    delayed_entry: float = 0.
    closed_gross: float = 0.
    terminal_gross: float = 0.
    retired_gross: float = 0.
    buy_fees: float = 0.
    sell_fees: float = 0.

    def fee(self, amount, direction, rates):
        if direction == 1:
            self.buy_fees += amount * rates[0]
        else:
            self.sell_fees += amount * rates[1]


def evaluate(config, days, base, executions, shanghai, nominal, *, fee_rates=(0., 0.),
             entry_audit=None, fixed_membership=False):
    if config.trade_fraction not in (.1, .2, .3):
        raise ContractError('T fraction must be 10%, 20% or 30%')
    if config.strategy not in ('L', 'S', 'A'):
        raise ContractError('Unknown T strategy')
    market = (~shanghai).astype(np.int8) if base[0].initial is not None else None
    overlay = OverlayBook(len(shanghai), market, fee_rates)
    previous_base, previous_add = nominal, 0.
    results, exits = [], []
    day_stamps = {day.stamp: day for day in days}
    day_ns = 86_400_000_000_000
    final_stamp = days[-1].stamp + day_ns
    if config.strategy == 'A':
        legs = (('long', 1, config.q / 200), ('short', -1, config.q / 200))
    else:
        side, direction = ('long', 1) if config.strategy == 'L' else ('short', -1)
        legs = ((side, direction, config.q / 100),)
    batches = {}
    # Each row holds actual entry notional, gross profit and paid T fees by market.
    trading = np.zeros((len(days), 2, 3))

    def batch_pnl(index, direction, quantity, price, *, stamp=None):
        entry_day, group, entry_price, detail = batches[index, direction]
        gross = direction * quantity * (price - entry_price)
        trading[entry_day, group, 1] += gross
        if stamp is not None:
            notional = quantity * price
            trading[entry_day, group, 2] += notional * fee_rates[1 if direction == 1 else 0]
            if detail is not None:
                detail.fee(notional, -direction, fee_rates)
                detail.closed_gross += gross
                detail.closed_entry += quantity * entry_price
                if stamp > detail.window_end:
                    detail.delayed_entry += quantity * entry_price
        elif detail is not None:
            detail.terminal_gross += gross

    def settle(cutoff):
        while exits and exits[0][0] <= cutoff:
            stamp, index, direction, shares, raw_price, final = heappop(exits)
            day_stamp = stamp - ((stamp - days[0].stamp) % day_ns)
            if (index, direction) not in overlay.pending or day_stamp not in day_stamps:
                raise ContractError('An exit did not match a live position and evaluation day')
            price = raw_price * day_stamps[day_stamp].factors[index]
            quantity = overlay.pending[index, direction].remaining if final else shares
            batch_pnl(index, direction, quantity, price, stamp=stamp)
            overlay.exit(index, direction, quantity, price, final=final)
            if (index, direction) not in overlay.pending:
                del batches[index, direction]

    for at, (day, benchmark, orders) in enumerate(zip(days, base, executions, strict=True)):
        for (index, direction), lot in list(overlay.pending.items()):
            if index in day.retired:
                # F5 assigns a complete loss to the unexecuted remainder on both sides.
                entry_day, group, _, detail = batches.pop((index, direction))
                loss = lot.remaining * lot.entry_price
                trading[entry_day, group, 1] -= loss
                if detail is not None:
                    detail.retired_gross -= loss
        overlay.retire(day.retired)
        overlay.open(benchmark.units, day.opening, day.executable)
        settle(day.stamp + DECISION)
        frozen = orders.eligible & day.members & np.isfinite(orders.score)
        admitted = frozen & (benchmark.units > 0)
        for index, _ in overlay.pending:
            admitted[index] = False
        selected_sh, selected_sz, filled, filled_sh = 0, 0, 0, 0
        for side, direction, q in legs:
            selected = select_market(orders.score, frozen if fixed_membership else admitted, shanghai, q, side=side,
                                     sorting=config.sorting)
            selected_sh += int(shanghai[selected].sum())
            selected_sz += len(selected) - int(shanghai[selected].sum())
            for index in selected:
                fraction = orders.entry_fraction[side][index]
                planned = benchmark.budget[index] * (config.trade_fraction / .1)
                detail = None
                if entry_audit is not None:
                    if benchmark.units[index] <= 0 or planned <= 0:
                        status = 'no_budget'
                    elif not admitted[index]:
                        status = 'open_batch'
                    elif fraction == 0:
                        status = 'no_entry_fill'
                    else:
                        status = 'inventory'
                    detail = EntryAudit(day.date, int(index), side, status, planned,
                                        fraction, orders.exit_stamp)
                    entry_audit.append(detail)
                if not admitted[index]:
                    continue
                price = orders.entry_price[side][index] * day.factors[index]
                shares = overlay.enter(index, direction, planned, price, fraction)
                if not shares:
                    continue
                group = 0 if shanghai[index] else 1
                batches[index, direction] = at, group, price, detail
                notional = shares * price
                trading[at, group, 0] += notional
                trading[at, group, 2] += notional * fee_rates[0 if direction == 1 else 1]
                if detail is not None:
                    detail.status = 'filled'
                    detail.entered = notional
                    detail.fee(notional, direction, fee_rates)
                filled += 1
                if market is not None:
                    filled_sh += int(shanghai[index])
                remaining = 1.
                for stamp, sold, raw_price in orders.trade_slices(index, side):
                    if stamp <= day.stamp + DECISION or not 0 < sold <= remaining + 1e-12:
                        raise ContractError('Exit slices do not match their entry')
                    remaining -= sold
                    if stamp < final_stamp:
                        heappush(exits, (stamp, index, direction, shares * sold, raw_price,
                                         remaining <= 1e-12))
        settle(day.stamp + day_ns - 1)
        addition = overlay.value(benchmark, day.closing)
        results.append(dict(date=day.date, stage=day.stage, config=config.key,
                            selected_sh=selected_sh, selected_sz=selected_sz, filled=filled,
                            **daily_values(benchmark.value, addition, previous_base, previous_add)))
        if market is not None:
            results[-1]['markets'] = [list(benchmark.markets), list(overlay.market_values(benchmark, day.closing)),
                                      [filled_sh, filled - filled_sh]]
        previous_base, previous_add = benchmark.value, addition
    for (index, direction), lot in overlay.pending.items():
        batch_pnl(index, direction, lot.remaining, days[-1].closing[index])
    for row, trades in zip(results, trading, strict=True):
        row['trading'] = trades.tolist()
    return results


def ratio_metrics(values, initial):
    curve = np.asarray([initial, *values], dtype=float)
    unavailable = dict(annual=None, volatility=None, max_drawdown=None)
    if not (np.isfinite(curve).all() and (curve > 0).all()):
        return unavailable
    returns = curve[1:] / curve[:-1] - 1
    return dict(annual=float((curve[-1] / initial) ** (252 / len(values)) - 1),
                volatility=float(returns.std(ddof=1) * sqrt(252)) if len(returns) > 1 else None,
                max_drawdown=float(np.min(curve / np.maximum.accumulate(curve) - 1)))


def summarize(rows, nominal):
    summaries = []
    previous_b, previous_a = nominal, 0.
    for stage in STAGES:
        part = [row for row in rows if row['stage'] == stage]
        if not part:
            continue
        e = np.asarray([r['enhancement'] for r in part if r['enhancement'] is not None], dtype=float)
        count = len(e)
        mean = float(e.mean()) if count else None
        sd = float(e.std(ddof=1)) if count > 1 else 0.
        summaries.append(dict(config=part[0]['config'], stage=stage, days=len(part), effective_days=count,
                              mean_bp=mean * 10_000 if count else None,
                              linear_annual=mean * 252 if count else None,
                              sharpe=mean / sd * sqrt(252) if sd > 0 else None,
                              t=mean / sd * sqrt(count) if sd > 0 else None,
                              cumulative_addition=(part[-1]['addition'] - previous_a) / nominal,
                              base=ratio_metrics([r['base'] for r in part], previous_b),
                              wealth=ratio_metrics([r['wealth'] for r in part], previous_b + previous_a)))
        previous_b, previous_a = part[-1]['base'], part[-1]['addition']
    return summaries


def verify_rows(rows, dates, config, nominal):
    if [(r['date'], r['config']) for r in rows] != [(date, config.key) for date in dates]:
        raise ContractError(f'Incomplete daily results for {config.key}')
    b, a, w, pnl = (np.asarray([r[name] for r in rows]) for name in ('base', 'addition', 'wealth', 'pnl'))
    if not all(np.isfinite(x).all() for x in (b, a, w, pnl)):
        raise ContractError(f'Non-finite valuations for {config.key}')
    np.testing.assert_allclose(w / nominal, (b + a) / nominal, **TOLERANCE)
    np.testing.assert_allclose(np.diff(w, prepend=nominal) / nominal,
                               (np.diff(b, prepend=nominal) + pnl) / nominal, **TOLERANCE)
    if (w > 0).all():
        linked = np.cumprod([1 + row['wealth_return'] for row in rows])
        np.testing.assert_allclose(linked, w / nominal, **TOLERANCE)
