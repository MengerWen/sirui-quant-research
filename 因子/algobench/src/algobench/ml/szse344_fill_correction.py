"""Execution-only fill and carry calculations for signed D2e windows."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .contracts import ContractError


@dataclass(frozen=True)
class SideFill:
    fraction: np.ndarray
    price: np.ndarray


@dataclass(frozen=True)
class FillReturns:
    f_in: np.ndarray
    f_out: np.ndarray
    planned_return: np.ndarray
    filled_return: np.ndarray
    needs_carry: np.ndarray
    unresolved: np.ndarray


def window_side_fill(windows, limit, side):
    """Recover the observed counterparty price on fully covered signed windows."""
    if side not in ('bid', 'ask'):
        raise ContractError('Unknown counterparty side')
    duration = windows['window_seconds'].to_numpy(float)
    absent = windows[f'no_{side}_seconds'].to_numpy(float)
    mean = windows[f'{side}_mean'].to_numpy(float)
    limit = np.asarray(limit, dtype=float)
    covered = ~windows['missing_quote'].to_numpy(bool) & windows['uncovered_seconds'].eq(0).to_numpy()
    if limit.shape != duration.shape or not (
            np.isfinite(duration) & (duration > 0) & (absent >= 0) & (absent <= duration)).all():
        raise ContractError('Invalid signed window duration or limit alignment')
    present = duration - absent
    fraction = np.where(covered, present / duration, np.nan)
    price = np.full_like(mean, np.nan)
    complete_side = covered & (absent == 0)
    price[complete_side] = mean[complete_side]
    partial = covered & (absent > 0) & (present > 0) & np.isfinite(mean)
    if partial.any():
        limit_ticks = limit[partial] * 100
        present_ms = present[partial] * 1000
        absent_ms = absent[partial] * 1000
        for units in (limit_ticks, present_ms, absent_ms):
            if not np.isfinite(units).all() or (np.abs(units - np.rint(units)) > 1e-7).any():
                raise ContractError('Signed limit price or duration is off the tick/millisecond grid')
        if (limit_ticks <= 0).any() or (np.rint(present_ms) <= 0).any():
            raise ContractError('Missing positive signed limit price or quote duration')

        # Recover the original integral in cent-milliseconds before subtraction.
        # The error bound covers the original positive dot product and conversions.
        total_units = mean[partial] * duration[partial] * 100_000
        terms = windows.loc[partial, 'snapshot_count'].to_numpy(float) + 1
        error_bound = 4 * np.finfo(float).eps * (terms + 3) * np.abs(total_units)
        nearest = np.rint(total_units)
        if (error_bound >= .5).any() or (np.abs(nearest - total_units) > error_bound).any():
            raise ContractError('Signed window integral cannot be uniquely recovered on the grid')
        observed = nearest - np.rint(limit_ticks) * np.rint(absent_ms)
        if (observed <= 0).any():
            raise ContractError('Recovered counterparty integral must be positive')
        price[partial] = observed / (100 * np.rint(present_ms))
    return SideFill(fraction, price)


def fill_adjusted_returns(entry, exit_, carry_price, *, side):
    """Value planned capital and filled capital with separate exit tranches."""
    carry = np.asarray(carry_price, dtype=float)
    f_in, f_out = entry.fraction, exit_.fraction
    if side not in ('long', 'short') or any(
            x.shape != f_in.shape for x in (f_out, entry.price, exit_.price, carry)):
        raise ContractError('Invalid direction or misaligned fill arrays')
    held = f_in > 0
    needs_carry = held & (f_out < 1)
    carry_priced = np.isfinite(carry) & (carry > 0)
    unresolved = needs_carry & ~carry_priced
    window_priced = held & (f_out > 0)
    delayed_priced = needs_carry & carry_priced

    def tranche(price, mask):
        entry_price = entry.price[mask]
        exit_price = price[mask]
        return (exit_price / entry_price if side == 'long' else entry_price / exit_price) - 1

    filled = np.where(held & np.isfinite(f_out), 0., np.nan)
    filled[window_priced] += f_out[window_priced] * tranche(exit_.price, window_priced)
    filled[delayed_priced] += (1 - f_out[delayed_priced]) * tranche(carry, delayed_priced)
    filled[unresolved] = np.nan
    return FillReturns(f_in, f_out, np.where(f_in == 0, 0., f_in * filled),
                       filled, needs_carry, unresolved)


def carry_sessions(exit_day, horizon, next_trading_days):
    """Yield (days delayed, start, end) with half-open continuous sessions."""
    if horizon not in ('morning', 'close'):
        raise ContractError('Unsupported carry horizon')
    days = tuple(next_trading_days)
    if len(days) != 5 or tuple(sorted(set(days))) != days or days[0] <= exit_day:
        raise ContractError('Carry requires the following five market trading dates')
    if horizon == 'morning':
        yield 0, pd.Timestamp(f'{exit_day} 13:00:00'), pd.Timestamp(f'{exit_day} 14:57:00')
    for delay, day in enumerate(days, 1):
        yield delay, pd.Timestamp(f'{day} 09:30:00'), pd.Timestamp(f'{day} 11:30:00')
        yield delay, pd.Timestamp(f'{day} 13:00:00'), pd.Timestamp(f'{day} 14:57:00')


def first_continuous_quote(quotes, *, side, start, end, halted):
    """Return (timestamp, price) from a normalized single-stock snapshot frame."""
    if side not in ('long', 'short'):
        raise ContractError('Unknown carry direction')
    if halted or quotes.empty:
        return None
    book_side = 'bid' if side == 'long' else 'ask'
    stamp = quotes['source_event_time']
    price = quotes[f'{book_side}_price_1']
    quantity = quotes[f'{book_side}_qty_1']
    valid = (stamp.ge(start) & stamp.lt(end) & price.gt(0) & np.isfinite(price)
             & quantity.gt(0) & np.isfinite(quantity))
    candidates = stamp.loc[valid]
    if candidates.empty:
        return None
    index = candidates.idxmin()
    return candidates.loc[index], float(price.loc[index])
