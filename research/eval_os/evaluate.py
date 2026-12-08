"""Layer 1 PIT diagnostics and fixed-notional portfolio accounting (not execution simulation)."""
from __future__ import annotations

from collections import defaultdict, deque

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from .portfolio import StaggeredBook
from .telemetry import (boolean_state, data_funnel_report, evaluate_execution_diagnostics,
                        st_state, tradability_steps)


def _values(series):
    return series.to_numpy(dtype=float, na_value=np.nan)


def _mean(x):
    x = np.asarray(x, float)
    return float(x[np.isfinite(x)].mean()) if np.isfinite(x).any() else np.nan


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return None if isinstance(value, (float, np.floating)) and not np.isfinite(value) else value


def _corr(x, y):
    good = np.isfinite(x) & np.isfinite(y)
    x, y = x[good], y[good]
    if len(x) < 2 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return np.nan
    return float(np.corrcoef(x, y)[0, 1])


def statistics(values, *, horizon=1, hac_lag=5, periods_per_year=252, overlap_horizon=None):
    """Gap-preserving Bartlett Newey-West, adapted from paired_hac (zero comparator).

    For overlap_horizon>1 use max(overlap * sample variance, Bartlett LRV)
    for inference and annualization: a conservative overlap correction under
    white-noise increments, not a universal bound for arbitrary dependence.
    Independent/sparse nonoverlapping observations use overlap_horizon=1:
    Bartlett SE unchanged; annualized volatility keeps the sample variance floor.
    Strong positive autocorrelation can raise LRV above either floor. Degenerate
    constant samples have zero variance and undefined t/IR, not giant t values.
    """
    if (not isinstance(horizon, int) or horizon < 1 or not isinstance(hac_lag, int)
            or hac_lag < 0 or periods_per_year <= 0):
        raise ValueError('invalid horizon, HAC lag or annualization')
    overlap = horizon if overlap_horizon is None else overlap_horizon
    if not isinstance(overlap, int) or overlap < 1:
        raise ValueError('invalid overlap horizon')
    a = np.asarray(values, float)
    if a.ndim != 1:
        raise ValueError('statistics requires one value per observation')
    valid = np.isfinite(a)
    n = int(valid.sum())
    lag = min(max(hac_lag, overlap - 1), max(0, len(a) - 1))
    mean = _mean(a)
    observed = a[valid]
    degenerate = n > 1 and np.all(observed == observed[0])
    # Centering a constant like .1 can otherwise manufacture rounding noise.
    sd = 0. if degenerate else float(observed.std(ddof=1)) if n > 1 else np.nan
    z = np.zeros_like(a) if degenerate else np.where(valid, a - mean, 0.)
    lrvar = z @ z + sum(2 * (1 - k / (lag + 1)) * (z[k:] @ z[:-k]) for k in range(1, lag + 1))
    lrvar = max(0., float(lrvar)) / (n - 1) if n > 1 else np.nan
    # Apply the SAME overlap floor to inference and annualized risk. Preserve the
    # original Bartlett SE for nonoverlapping observations (negative autocorrelation).
    if overlap > 1:
        lrvar = max(overlap * sd**2, lrvar)
    se = np.sqrt(lrvar / n) if n else np.nan
    annual_sd = np.sqrt(max(overlap * sd**2, lrvar)) * np.sqrt(periods_per_year) / horizon
    return dict(n=n, mean=mean, std=sd, ir=mean / sd if sd > 0 else np.nan,
                win_rate=_mean(a[valid] > 0), hac_lag=lag, hac_lag_requested=max(hac_lag, overlap-1), hac_t=mean / se if se > 0 else np.nan,
                hac_se=se, annualized_volatility=annual_sd,
                annualized_ir=(mean * periods_per_year / horizon / annual_sd if annual_sd > 0 else np.nan))


def tradability_mask(frame, *, date='date', exclude_st=False, min_listing_days=60, warn=True):
    """Conservative PIT entry mask; explicit unknown trading states fail closed."""
    mask = np.ones(len(frame), bool)
    for step in tradability_steps(frame, date=date, exclude_st=exclude_st,
                                  min_listing_days=min_listing_days, warn=warn).values():
        mask &= step
    return mask


def _ic(x, y, winsor):
    valid = np.isfinite(x) & np.isfinite(y)
    x, y = x[valid], y[valid]
    if len(x) < 2:
        return np.nan, np.nan
    pearson = _corr(*(np.clip(a, *np.quantile(a, winsor)) for a in (x, y))) if winsor else _corr(x, y)
    return pearson, _corr(rankdata(x), rankdata(y))


def _fwl(day, x, y, eligible, industry, styles, winsor):
    columns = list(styles or ()) + ([industry] if industry else [])
    valid = eligible & np.isfinite(x) & np.isfinite(y) & day[columns].notna().all(axis=1).to_numpy()
    s = day[list(styles or ())].to_numpy(float, na_value=np.nan)
    valid &= np.isfinite(s).all(axis=1)
    if valid.sum() < 3:
        return np.nan
    dummies = pd.get_dummies(day.loc[valid, industry], dtype=float).to_numpy() if industry else np.ones((valid.sum(), 1))
    design = np.column_stack((dummies, s[valid]))  # industry dummies span the intercept
    xv = x[valid]
    if winsor is not None:
        # Inner observed order statistics: linear interpolation can itself be
        # contaminated by the very extreme observation being winsorized.
        lo = np.quantile(xv, winsor[0], method='higher')
        hi = np.quantile(xv, winsor[1], method='lower')
        if lo >= hi:
            return np.nan
        xv = np.clip(xv, lo, hi)
    xy = np.column_stack((xv, y[valid]))
    coef, _, rank, _ = np.linalg.lstsq(design, xy, rcond=None)
    residual = xy - design @ coef
    if len(xy) - rank < 2 or np.any(np.linalg.norm(residual, axis=0) <= 1e-12 * np.linalg.norm(xy, axis=0)):
        return np.nan
    # FWL correlation uses the actual orthogonal residuals (no post-projection clipping).
    return _corr(*residual.T)


def _selection(x, eligible, top_k, top_q):
    ids = np.flatnonzero(eligible & np.isfinite(x))
    order = ids[np.argsort(x[ids], kind='stable')]
    k = min(top_k if top_k is not None else int(np.ceil(top_q * len(ids))), len(ids) // 2)
    return ids, order[-k:] if k else order[:0], order[:k]


def _legs(y, picks, penalty=None, *, market_ids=None):
    ids, top, bottom = picks
    market = _mean(y[ids if market_ids is None else market_ids])
    long = _mean(y[top] if penalty is None else np.where(np.isfinite(y[top]), y[top], penalty))
    # bottom is the underlying return of the short leg; a missing short must
    # receive the opposite sign to express a conservative loss in the spread.
    short = _mean(y[bottom] if penalty is None else np.where(np.isfinite(y[bottom]), y[bottom], -penalty))
    return dict(top=long, bottom=short, spread=long - short, market=market, top_excess=long - market)


def _tail(y, q):
    """Outcome-conditioned diagnostic only; never used to choose a position."""
    valid = np.isfinite(y)
    if not valid.any():
        return y.copy()
    lo, hi = np.quantile(y[valid], (q, 1 - q))
    return np.where((y >= lo) & (y <= hi), y, np.nan)



def _break_even(returns, turnover):
    a, b = np.asarray(returns, float), np.asarray(turnover, float)
    valid = np.isfinite(a) & np.isfinite(b)
    return float(1e4 * a[valid].sum() / b[valid].sum()) if b[valid].sum() > 0 else np.nan


def _missing(y, top, bottom):
    result = {}
    for name, selected in [('top', top), ('bottom', bottom)]:
        n = int((~np.isfinite(y[selected])).sum())
        result[f'{name}_missing_exit_n'] = n
        result[f'{name}_missing_exit_rate'] = n / len(selected) if len(selected) else np.nan
        result[f'{name}_selected_n'] = len(selected)
    return result


def _slice(x, y, eligible, top_k, top_q, winsor, penalty=None):
    picks = _selection(x, eligible, top_k, top_q)
    ids, top, bottom = picks
    ic, rank_ic = _ic(x[ids], y[ids], winsor)
    # Report selected zero scores and selected members of a tie straddling the cutoff.
    notes = np.zeros(len(top), bool)
    if len(top):
        boundary = x[top[0]]
        crossing = (x[ids] == boundary).sum() > (x[top] == boundary).sum()
        notes = (x[top] == 0) | (crossing & (x[top] == boundary))
    return dict(ic=ic, rank_ic=rank_ic, **_legs(y, picks, penalty, market_ids=np.flatnonzero(eligible)), eligible_n=len(ids),
                priced_n=int(np.isfinite(y[ids]).sum()), top_priced_n=int(np.isfinite(y[top]).sum()),
                bottom_priced_n=int(np.isfinite(y[bottom]).sum()),
                top_tied_or_zero_share=_mean(notes), **_missing(y, top, bottom)), picks


def _check_quantiles(value):
    if value is not None and not (len(value) == 2 and 0 <= value[0] < value[1] <= 1):
        raise ValueError('invalid winsor quantiles')


def _check_penalty(penalty):
    if penalty is not None and (not np.isfinite(penalty) or not -1 <= penalty <= 0):
        raise ValueError('missing_exit_penalty must be a decimal return in [-1, 0]')


def _strict_mean(values, penalty=None):
    if not len(values):
        return 0.
    if penalty is not None:
        values = np.where(np.isfinite(values), values, penalty)
    return float(np.mean(values)) if np.isfinite(values).all() else np.nan


def _book_row(book, row, i, proposed, gross, excess, *, prices=None, benchmark=None, missing_exit_penalty=None):
    row.update(book.advance(i, proposed))
    if prices is None:
        # Capital-weighted forward-window return credited to entry date; not a
        # realized daily P&L. Every sleeve owns 1/slots of initial capital.
        row['gross_return'] = gross / book.slots if row['rebalance'] else 0.
        row['excess_return'] = excess / book.slots if row['rebalance'] else 0.
    else:
        row['gross_return'] = book.marked_return(prices, missing_exit_penalty=missing_exit_penalty)
        row['excess_return'] = row['gross_return'] - benchmark(row)
    row['one_way_turnover'] = .5 * row['two_way_turnover']
    row['turnover'] = row['two_way_turnover']  # explicit compatibility alias


def _cost_summary(daily, cost_bps, *, book, daily_target, hac_lag, periods_per_year):
    costs = tuple(float(bps) for bps in cost_bps)
    if any(not np.isfinite(bps) or bps < 0 for bps in costs) or len(set(costs)) != len(costs):
        raise ValueError('cost_bps must contain distinct finite nonnegative rates')
    t = daily['two_way_turnover']
    gross, excess = daily['gross_return'], daily['excess_return']
    # Entry-credited forward windows overlap; marked one-period returns do not.
    # Overlap factor is the number of simultaneous entry windows, not the
    # full horizon when entries occur only every rebalance_every observations.
    stat = dict(horizon=1, overlap_horizon=1 if daily_target else book.slots,
                hac_lag=hac_lag if daily_target else max(hac_lag, book.horizon-1),
                periods_per_year=periods_per_year)
    ladder = {}
    for rate in costs:
        key = str(rate)
        cost = t * rate * 1e-4
        daily[f'cost.{key}.cost'] = cost
        daily[f'cost.{key}.net_gross'] = gross - cost
        daily[f'cost.{key}.net_excess'] = excess - cost
        ladder[key] = dict(cost_bps=rate, mean_trading_cost=_mean(cost),
                           net_gross=statistics(gross-cost, **stat),
                           net_excess=statistics(excess-cost, **stat),
                           terminal_liquidation_cost_if_flattened=float(book.weights.abs().sum()) * rate * 1e-4)
    gross_be = _break_even(gross, t)
    priced = np.isfinite(excess)
    total_turnover = float(t.sum())
    priced_turnover = float(t[priced].sum())
    gross_priced_turnover = float(t[np.isfinite(gross)].sum())

    def full_turnover_break_even(returns):
        known = returns[np.isfinite(returns)]
        # Unknown returns contribute no positive credit, but every trade is
        # charged. This is a zero-credit scenario, not a worst-case bound.
        return float(1e4 * known.sum() / total_turnover) if total_turnover > 0 else np.nan

    return dict(total_two_way_turnover=total_turnover, priced_day_two_way_turnover=priced_turnover,
                gross_priced_day_two_way_turnover=gross_priced_turnover,
                unpriced_day_turnover_share=(total_turnover-priced_turnover)/total_turnover if total_turnover else np.nan,
                full_turnover_conservative_break_even_bps=full_turnover_break_even(excess),
                full_turnover_gross_break_even_bps=full_turnover_break_even(gross),
                full_turnover_break_even_basis='known returns only / all traded notional; zero-credit missing return scenario',
                two_way_turnover=_mean(t), one_way_turnover=_mean(t)*.5, turnover=_mean(t),
                excess_break_even_bps=_break_even(excess, t), gross_break_even_bps=gross_be,
                break_even_bps=gross_be, cost_ladder=ladder,
                gross_return=statistics(gross, **stat), excess_return=statistics(excess, **stat),
                cost_basis='one-way fee bps applied to sum absolute changes in traded risky-asset weights',
                turnover_basis='fixed-notional staggered sleeve weight changes; includes initial entry and cash transitions; '
                               'net same-date buys/sells; turnover aliases two_way_turnover; no price drift or final liquidation',
                return_basis='fixed-notional one-period marked returns' if daily_target else
                             'capital-weighted forward-window returns credited at entry; not realized daily P&L',
                horizon=book.horizon, rebalance_every=book.rebalance_every, sleeve_slots=book.slots,
                ending_gross_weight=float(book.weights.abs().sum()),
                capital_utilization=_mean(daily.capital_utilization),
                mean_abs_net_exposure=_mean(daily.net_gross_weight),
                position_active_rate=_mean(daily.held_assets > 0),
                break_even_basis='sum capital-weighted returns / sum two-way traded notional, paired finite dates',
                cost_return_coverage=_mean(np.isfinite(excess)))


def _missing_summary(daily):
    result = {}
    for name in ('top', 'bottom'):
        n = int(daily[f'{name}_missing_exit_n'].sum())
        selected = int(daily[f'{name}_selected_n'].sum())
        result[f'{name}_missing_exit_n'] = n
        result[f'{name}_missing_exit_rate'] = n / selected if selected else np.nan
    return result


def evaluate_cross_section(frame, *, date='date', asset='asset', signal='signal', target='forward_return',
                           top_k=None, top_q=.1, quantiles=5, winsor=(.01, .99), industry=None, styles=None,
                           horizon=1, hac_lag=5, periods_per_year=252, exclude_st=False, min_listing_days=60,
                           decay=None, decay_horizons=None, overnight=None, intraday=None, tail_q=.01,
                           rebalance_every=1, daily_target=None, cost_bps=(0., 5., 10., 20.),
                           missing_exit_penalty=None, fwl_winsor=(.01, .99), exchange='exchange'):
    """One row per date/asset; decimal forward returns, PIT masks and exposures supplied by caller.

    decay maps arbitrary horizon labels to return column names (or aligned Series/arrays).
    decay_horizons maps labels to holding lengths in observation units, if known.
    Returns daily DataFrame and summary; buy/sell blocked states excluded conservatively.
    Look-ahead-independent picks use the caller's target for all return diagnostics.
    For cost accounting, one sleeve (1/ceil(horizon/rebalance_every) of initial
    capital) opens per scheduled entry, expires at horizon, and nets against other
    sleeves. If daily_target is provided, it must be the same execution interval's
    one-period return, including currently held assets. Otherwise forward-window
    contributions are credited at entry (not realized daily P&L). See portfolio.py.
    """
    if (top_k is not None and top_k < 1) or not 0 < top_q <= .5 or quantiles < 2 or not 0 < tail_q < .5:
        raise ValueError('invalid portfolio or tail configuration')
    _check_quantiles(winsor)
    _check_quantiles(fwl_winsor)
    _check_penalty(missing_exit_penalty)
    book = StaggeredBook(horizon, rebalance_every)
    if horizon == 1 and daily_target is not None and daily_target != target:
        raise ValueError('one-period daily_target must match target when horizon=1')
    if frame.empty or frame[[date, asset]].isna().any().any() or frame.duplicated([date, asset]).any():
        raise ValueError('requires nonempty unique date/asset keys')
    if (overnight is None) != (intraday is None):
        raise ValueError('overnight and intraday must be supplied together for the selected target')
    if set(decay_horizons or {}) - set(decay or {}):
        raise ValueError('decay_horizons keys must exist in decay')
    for value in (decay or {}).values():
        if isinstance(value, pd.Series) and not value.index.equals(frame.index):
            raise ValueError('decay Series must match input row index')
    frame = frame.assign(**{f'__decay_{key}': frame[col] if isinstance(col, str) else col for key, col in (decay or {}).items()})
    funnel = data_funnel_report(frame, date=date, asset=asset, signal=signal, target=target,
                                exchange=exchange, exclude_st=exclude_st, min_listing_days=min_listing_days)
    frame = frame.sort_values([date, asset])
    rows, previous_scores, contributions = [], None, []
    for i, (stamp, day) in enumerate(frame.groupby(date, sort=True)):
        x, y = _values(day[signal]), _values(day[target])
        base = tradability_mask(day, date=date, min_listing_days=min_listing_days, warn=False)
        state = st_state(day, required=exclude_st)
        if state is not None:
            st, known = state
            non_st = base & known & ~st
        else:
            non_st = base
        eligible = non_st if exclude_st else base
        row, picks = _slice(x, y, eligible, top_k, top_q, winsor, missing_exit_penalty)
        ids, top, bottom = picks
        market_ids = np.flatnonzero(eligible)
        row['market_eligible_n'] = len(market_ids)
        row[date] = stamp
        for tag, mask in [('all_including_st', base), ('ex_st', non_st)]:
            part, _ = _slice(x, y, mask, top_k, top_q, winsor, missing_exit_penalty)
            row.update({f'{tag}.{k}': v for k, v in part.items()})
        central = np.full(len(y), np.nan)
        central[market_ids] = _tail(y[market_ids], tail_q)
        row.update({f'central.{k}': v for k, v in _legs(central, picks, market_ids=market_ids).items()})
        if overnight is not None and intraday is not None:
            o, d = _values(day[overnight]), _values(day[intraday])
            matched = np.isfinite(y) & np.isfinite(o) & np.isfinite(d)
            for tag, component in [('overnight', o), ('intraday', d),
                                   ('attribution_target', y), ('attribution_residual', y-o-d)]:
                row.update({f'{tag}.{k}': v for k, v in _legs(np.where(matched, component, np.nan), picks, market_ids=market_ids).items()})
        if industry or styles:
            row['residual_ic'] = _fwl(day, x, y, eligible, industry, styles, fwl_winsor)
        # Tie-aware per-date quantile groups, adapted from rank_quality; outcome validity never determines ranks.
        group = np.minimum(quantiles - 1, ((rankdata(x[ids]) - 1) * quantiles / max(1, len(ids))).astype(int))
        averages = np.array([_mean(y[ids[group == j]]) for j in range(quantiles)])
        row.update({f'q{j + 1}': value for j, value in enumerate(averages)})
        good = np.isfinite(averages)
        row['monotonicity'] = _corr(np.arange(quantiles)[good], rankdata(averages[good]))
        codes = day[asset].to_numpy()
        weights = pd.Series(1. / max(len(top), 1), index=codes[top], dtype=float)
        row['effective_holdings'] = float(len(top))  # equal weight: 1 / sum(w^2)
        gross = _strict_mean(y[top], missing_exit_penalty)
        excess = gross - row['market'] if len(top) else 0.
        prices = pd.Series(_values(day[daily_target]), index=codes) if daily_target else None
        _book_row(book, row, i, weights, gross, excess, prices=prices,
                  benchmark=lambda r: _mean(_values(day[daily_target])[market_ids])*r['capital_utilization']
                  if r['capital_utilization'] else 0.,
                  missing_exit_penalty=missing_exit_penalty)
        scores = pd.Series(x[ids], index=codes[ids])
        common = scores.index.intersection(previous_scores.index) if previous_scores is not None else []
        row['signal_autocorr'] = _corr(scores.loc[common].to_numpy(), previous_scores.loc[common].to_numpy()) if len(common) else np.nan
        previous_scores = scores
        contributions.append(pd.Series(np.where(np.isfinite(y[top]), y[top], np.nan) / max(len(top), 1), index=codes[top]))
        for key in (decay or {}):
            z = _values(day[f'__decay_{key}'])
            ic, rank_ic = _ic(x[ids], z[ids], winsor)
            row.update({f'decay.{key}.{k}': v for k, v in dict(ic=ic, rank_ic=rank_ic, **_legs(z, picks, market_ids=market_ids)).items()})
        rows.append(row)
    daily = pd.DataFrame(rows).set_index(date)
    ordinary_days = np.isfinite(_tail(daily['market'].to_numpy(), tail_q))
    for col in ('top', 'bottom', 'spread', 'market', 'top_excess'):
        daily[f'central_days.{col}'] = daily[col].where(ordinary_days)
    stat = dict(horizon=horizon, hac_lag=hac_lag, periods_per_year=periods_per_year)
    accounting = {'turnover', 'two_way_turnover', 'one_way_turnover', 'rebalance', 'gross_return',
                  'excess_return', 'capital_utilization', 'concurrent_positions', 'held_assets', 'net_gross_weight', 'max_single_asset_weight'}
    summary = {c: statistics(daily[c], **stat) for c in daily
               if c not in accounting and not c.endswith('_n') and not c.startswith('decay.')}
    for key in (decay or {}):
        for metric in ('ic', 'rank_ic', 'top', 'bottom', 'spread', 'market', 'top_excess'):
            c = f'decay.{key}.{metric}'
            h = (decay_horizons or {}).get(key)
            result = statistics(daily[c], **(stat | {'horizon': 1 if h is None else h}))
            # Arbitrary labels (5m, 20d...) cannot be parsed into a decision frequency safely.
            summary[c] = result if h is not None else {k: result[k] for k in ('n', 'mean', 'std', 'ir', 'win_rate')}
    by_stock = pd.concat(contributions).groupby(level=0).sum(min_count=1)
    positive = by_stock[by_stock > 0]
    rho = _mean(daily['signal_autocorr'])
    selected_n = daily['top_selected_n'].sum()
    tied_share = float((daily['top_tied_or_zero_share'] * daily['top_selected_n']).sum() / selected_n) if selected_n else np.nan
    summary.update(signal_half_life=float(-np.log(2) / np.log(rho)) if 0 < rho < 1 else np.nan,
                   signal_half_life_status='finite' if 0 < rho < 1 else ('nondecaying' if rho >= 1 else 'not_estimable'),
                   top5_positive_contribution_share=float(positive.nlargest(5).sum() / positive.sum()) if len(positive) else np.nan,
                   **_cost_summary(daily, cost_bps, book=book, daily_target=daily_target,
                                   hac_lag=hac_lag, periods_per_year=periods_per_year),
                   **_missing_summary(daily), data_funnel=funnel, mechanism='cross_section',
                   target_column=target, missing_exit_penalty=missing_exit_penalty, fwl_winsor=fwl_winsor,
                   top_tied_or_zero_share=tied_share,
                   top_tied_or_zero_mean_daily_share=_mean(daily['top_tied_or_zero_share']),
                   selection_statistics_basis='all decision dates; cost ladder uses scheduled cohort entries only',
                   decay_horizons=decay_horizons or {},
                   st_split='provided' if funnel['st_source_columns'] else 'not_provided',
                   benchmark_basis='PIT tradable pool independent of score availability; scaled by deployed capital',
                   overnight_split='provided' if overnight is not None and intraday is not None else 'not_provided',
                   attribution_basis='same target-finite paired rows; residual=target-overnight-intraday (includes compound interaction)',
                   attribution_columns=dict(target=target, overnight=overnight, intraday=intraday),
                   tail_split='ex_post_fixed_picks_conditioned_on_observed_returns')
    if (daily['top_tied_or_zero_share'] > 0).any():
        funnel['anomalies'].append(dict(code='top_tied_or_zero', share=summary['top_tied_or_zero_share']))
    if summary['top_missing_exit_n'] or summary['bottom_missing_exit_n']:
        funnel['anomalies'].append(dict(code='missing_exit', **_missing_summary(daily)))
    return dict(daily=daily, summary=_json_safe(summary))


def evaluate_time_series(frame, *, date='date', signal='signal', target='forward_return', horizon=1,
                         hac_lag=5, periods_per_year=252, overnight=None, intraday=None, tail_q=.01,
                         rebalance_every=1, daily_target=None, cost_bps=(0., 5., 10., 20.),
                         missing_exit_penalty=None):
    """Signal is decision-time position (not lagged internally); returns align to its forward window."""
    if frame.empty or frame[date].isna().any() or frame[date].duplicated().any() or not 0 < tail_q < .5:
        raise ValueError('requires nonempty unique dates and valid tail quantile')
    if (overnight is None) != (intraday is None):
        raise ValueError('overnight and intraday must be supplied together for the selected target')
    day = frame.sort_values(date).set_index(date)
    w, r = _values(day[signal]), _values(day[target])
    w = np.where(np.isfinite(w), w, np.nan)
    r = np.where(np.isfinite(r), r, np.nan)
    gross = w * r
    gross[~np.isfinite(gross)] = np.nan
    _check_penalty(missing_exit_penalty)
    book = StaggeredBook(horizon, rebalance_every)
    if horizon == 1 and daily_target is not None and daily_target != target:
        raise ValueError('one-period daily_target must match target when horizon=1')
    central = np.isfinite(_tail(r, tail_q))
    daily = pd.DataFrame(dict(return_=gross, market=r, excess=gross-r,
                              central=np.where(central, gross, np.nan), central_market=np.where(central, r, np.nan),
                              central_excess=np.where(central, gross-r, np.nan)), index=day.index)
    if overnight is not None and intraday is not None:
        o, d = _values(day[overnight]), _values(day[intraday])
        matched = np.isfinite(r) & np.isfinite(o) & np.isfinite(d)
        for tag, values in [('overnight', o), ('intraday', d),
                            ('attribution_target', r), ('attribution_residual', r-o-d)]:
            market = np.where(matched, values, np.nan)
            daily[tag], daily[f'{tag}_market'], daily[f'{tag}_excess'] = w * market, market, (w - 1) * market
    summary = {c: statistics(daily[c], horizon=horizon, hac_lag=hac_lag, periods_per_year=periods_per_year)
               for c in daily if c != 'turnover'}
    rows = []
    if daily_target:
        raw_marked = _values(day[daily_target])
        marked = np.where(np.isfinite(raw_marked), raw_marked, np.nan)
    else:
        marked = None
    benchmark_slots = deque()
    for i, (weight, ret) in enumerate(zip(w, r)):
        row = {}
        valid_signal = np.isfinite(weight)
        proposed = pd.Series([weight], index=['asset']) if valid_signal and weight != 0 else pd.Series(dtype=float)
        # The benchmark owns one fully invested unit per VALID scheduled
        # decision (even if actual strategy is cash), with the same expiry.
        # Unknown decisions open neither strategy nor benchmark slots.
        while benchmark_slots and benchmark_slots[0] <= i:
            benchmark_slots.popleft()
        if book.rebalances(i) and valid_signal:
            benchmark_slots.append(i + horizon)
        benchmark_capital = len(benchmark_slots) / book.slots
        row['benchmark_capital_utilization'] = benchmark_capital
        if not valid_signal or weight == 0:
            asset_gross = 0.
        elif not np.isfinite(ret) and missing_exit_penalty is not None:
            asset_gross = abs(weight) * missing_exit_penalty
        else:
            asset_gross = weight * ret
        price = pd.Series([marked[i]], index=['asset']) if marked is not None else None
        _book_row(book, row, i, proposed, asset_gross, asset_gross-ret if valid_signal else 0., prices=price,
                  benchmark=lambda _: marked[i] * benchmark_capital if benchmark_capital else 0.,
                  missing_exit_penalty=missing_exit_penalty)
        rows.append(row)
    daily = pd.concat([daily, pd.DataFrame(rows, index=daily.index)], axis=1)
    daily['missing_exit_n'] = (np.isfinite(w) & (w != 0) & ~np.isfinite(r)).astype(int)
    costs = _cost_summary(daily, cost_bps, book=book, daily_target=daily_target,
                          hac_lag=hac_lag, periods_per_year=periods_per_year)
    finite = gross[np.isfinite(gross)]
    if (finite <= -1).any():
        raise ValueError('compounding requires returns above -100%')
    # Overlapping horizons: daily-equivalent log return proxy, not an executable path.
    logs = np.log1p(gross) / horizon
    drawdowns = []
    for segment in np.split(logs, np.flatnonzero(~np.isfinite(logs))):
        wealth = np.cumsum(np.r_[0., segment[np.isfinite(segment)]])
        drawdowns.append(np.expm1(np.min(wealth - np.maximum.accumulate(wealth))))
    mean_log = _mean(logs)
    downside = np.sqrt(_mean(np.minimum(finite, 0)**2))
    stats = summary['return_']
    stats.update(total_return=float(np.expm1(np.nansum(logs))) if len(finite) else np.nan,
                 annualized_return=float(np.expm1(periods_per_year * mean_log)), sharpe=stats['annualized_ir'],
                 sortino=float(_mean(finite) / downside * np.sqrt(periods_per_year / horizon)) if downside > 0 else np.nan,
                 max_drawdown=min(drawdowns) if len(finite) else np.nan,
                 payoff_ratio=_mean(finite[finite > 0]) / -_mean(finite[finite < 0]),
                 turnover=costs['turnover'], two_way_turnover=costs['two_way_turnover'],
                 one_way_turnover=costs['one_way_turnover'], break_even_bps=costs['gross_break_even_bps'],
                 excess_break_even_bps=costs['excess_break_even_bps'],
                 gross_break_even_bps=costs['gross_break_even_bps'],
                 path_basis='daily_equivalent_log_proxy' if horizon > 1 else 'compounded_valid_segments',
                 turnover_basis=costs['turnover_basis'])
    summary.update(costs, mechanism='single_asset', target_column=target, missing_exit_penalty=missing_exit_penalty,
                   benchmark_basis='one fully invested benchmark slot per valid scheduled decision (including zero weight); '
                                   'same sleeve capital and expiry, unknown decisions add neither slot',
                   benchmark_capital_utilization=_mean(daily.benchmark_capital_utilization),
                   missing_exit_n=int(daily['missing_exit_n'].sum()),
                   missing_exit_rate=int(daily['missing_exit_n'].sum()) / int((np.isfinite(w) & (w != 0)).sum())
                   if (np.isfinite(w) & (w != 0)).any() else np.nan)
    summary['overnight_split'] = 'provided' if overnight is not None and intraday is not None else 'not_provided'
    summary['attribution_basis'] = 'same target-finite paired rows; residual=target-overnight-intraday (includes compound interaction)'
    summary['attribution_columns'] = dict(target=target, overnight=overnight, intraday=intraday)
    summary['st_split'] = 'not_applicable_single_asset'
    summary['tail_split'] = 'ex_post_conditioned_on_observed_returns'
    return dict(daily=daily, summary=_json_safe(summary))


def evaluate_events(frame, *, date='date', asset='asset', signal='signal', target='forward_return',
                    event=None, benchmark=None, direction='positive', horizon=1, rebalance_every=1,
                    daily_target=None, daily_benchmark=None, cost_bps=(0., 5., 10., 20.),
                    missing_exit_penalty=None, hac_lag=5, periods_per_year=252,
                    exclude_st=False, min_listing_days=60, exchange='exchange'):
    """Long-only event baskets; by default positive finite signals trigger events.

    Use event=<boolean column> for explicit triggers or direction='nonzero' to
    trade either sign *as a long event*. Signal magnitude does not set weights.
    Equal weight within a day's triggered basket; each sleeve reserves 1/slots
    of capital, including empty days (cash). Benchmark defaults to the eligible
    cross-sectional mean at entry, or an explicit per-asset matched return column.
    """
    if frame.empty or frame[[date, asset]].isna().any().any() or frame.duplicated([date, asset]).any():
        raise ValueError('requires nonempty unique date/asset keys')
    if direction not in ('positive', 'negative', 'nonzero'):
        raise ValueError('invalid event direction')
    if horizon == 1 and daily_target is not None and daily_target != target:
        raise ValueError('one-period daily_target must match target when horizon=1')
    if daily_target and benchmark and not daily_benchmark:
        raise ValueError('daily_benchmark required with daily_target and explicit window benchmark')
    if horizon == 1 and daily_target is not None and benchmark is not None and daily_benchmark != benchmark:
        raise ValueError('one-period daily_benchmark must match benchmark when horizon=1')
    _check_penalty(missing_exit_penalty)
    book = StaggeredBook(horizon, rebalance_every)
    # An explicit trigger column is the signal; it does not require a dummy
    # continuous score, and unknown trigger states remain visible in the funnel.
    if event is not None:
        triggered, known = boolean_state(frame[event])
        trigger_signal = '__eval_event_trigger'
        frame = frame.assign(**{trigger_signal: np.where(known, triggered.astype(float), np.nan)})
        signal = trigger_signal
    funnel = data_funnel_report(frame, date=date, asset=asset, signal=signal, target=target,
                                exchange=exchange, exclude_st=exclude_st, min_listing_days=min_listing_days)
    rows, traded, all_excess, capital_allocated = [], [], [], defaultdict(float)
    for i, (stamp, day) in enumerate(frame.sort_values([date, asset]).groupby(date, sort=True)):
        x, y = _values(day[signal]), _values(day[target])
        finite = np.isfinite(x)
        if event is not None:
            trigger, known = boolean_state(day[event])
            trigger &= known & finite
        elif direction == 'positive':
            trigger = finite & (x > 0)
        elif direction == 'negative':
            trigger = finite & (x < 0)
        else:
            trigger = finite & (x != 0)
        eligible = tradability_mask(day, date=date, exclude_st=exclude_st, min_listing_days=min_listing_days, warn=False)
        selected = np.flatnonzero(trigger & eligible) if book.rebalances(i) else np.array([], dtype=int)
        codes = day[asset].to_numpy()
        weights = pd.Series(1. / max(len(selected), 1), index=codes[selected], dtype=float)
        chosen = y[selected]
        base = _values(day[benchmark])[selected] if benchmark else np.full(len(selected), _mean(y[eligible]))
        scenario = chosen if missing_exit_penalty is None else np.where(np.isfinite(chosen), chosen, missing_exit_penalty)
        event_excess = scenario - base
        all_excess.extend(event_excess.tolist())
        traded.extend(codes[selected].tolist())
        for code, weight in weights.items():
            capital_allocated[code] += float(weight)/book.slots
        raw_priced = int(np.isfinite(chosen).sum())
        substituted = len(chosen)-raw_priced if missing_exit_penalty is not None else 0
        scenario_priced = int(np.isfinite(event_excess).sum())
        row = dict(triggered_n=int(trigger.sum()), eligible_event_n=int((trigger & eligible).sum()),
                   event_n=len(selected), event_window_return=_mean(scenario),
                   event_window_excess=_mean(event_excess), event_priced_n=raw_priced,
                   event_raw_priced_n=raw_priced, event_penalty_substituted_n=substituted,
                   event_scenario_priced_n=scenario_priced,
                   event_missing_exit_n=len(chosen)-raw_priced)
        prices = pd.Series(_values(day[daily_target]), index=codes) if daily_target else None

        def marked_benchmark(r):
            if not r['capital_utilization']:
                return 0.
            if daily_benchmark:
                return book.marked_return(pd.Series(_values(day[daily_benchmark]), index=codes))
            return _mean(_values(day[daily_target])[eligible]) * r['capital_utilization']

        _book_row(book, row, i, weights, _strict_mean(scenario), _strict_mean(event_excess),
                  prices=prices, benchmark=marked_benchmark, missing_exit_penalty=missing_exit_penalty)
        row[date] = stamp
        rows.append(row)
    daily = pd.DataFrame(rows).set_index(date)
    total = int(daily.event_n.sum())
    observed = np.asarray(all_excess, dtype=float)
    valid = np.isfinite(observed)
    weeks = pd.to_datetime(daily.index).to_period('W')
    daily_dates = pd.to_datetime(daily.index).normalize()
    day_counts = daily.event_n.groupby(daily_dates).sum()
    week_counts = daily.event_n.groupby(weeks).sum()
    busiest_stock = pd.Series(traded).value_counts().max() if total else 0
    summary = dict(mechanism='sparse_events', target_column=target, event_count=total,
                   triggered_event_count=int(daily.triggered_n.sum()),
                   eligible_event_count=int(daily.eligible_event_n.sum()),
                   mean_daily_events=float(day_counts.mean()), mean_weekly_events=float(week_counts.mean()),
                   mean_concurrent_events=_mean(daily.concurrent_positions),
                   mean_daily_concurrent_events=float(daily.concurrent_positions.groupby(daily_dates).mean().mean()),
                   mean_weekly_concurrent_events=float(daily.concurrent_positions.groupby(weeks).mean().mean()),
                   max_concurrent_events=int(daily.concurrent_positions.max()),
                   event_hit_rate=_mean(observed[valid] > 0), event_window_excess=_mean(observed),
                   event_priced_n=int(daily.event_raw_priced_n.sum()),
                   event_raw_priced_n=int(daily.event_raw_priced_n.sum()),
                   event_penalty_substituted_n=int(daily.event_penalty_substituted_n.sum()),
                   event_scenario_priced_n=int(daily.event_scenario_priced_n.sum()),
                   event_excess_observations=int(valid.sum()),
                   event_missing_exit_n=int(daily.event_missing_exit_n.sum()),
                   event_missing_exit_rate=float(daily.event_missing_exit_n.sum()/total) if total else np.nan,
                   max_single_asset_event_share=float(busiest_stock/total) if total else np.nan,
                   max_single_asset_capital_share=max(capital_allocated.values())/sum(capital_allocated.values()) if capital_allocated else np.nan,
                   max_single_asset_peak_weight=float(daily.max_single_asset_weight.max()),
                   event_capital_concentration_basis='cumulative entry sleeve allocation / total entry allocated capital; '
                                                     'peak weight is absolute concurrent holding / initial capital',
                   max_single_day_event_share=float(day_counts.max()/total) if total else np.nan,
                   data_funnel=funnel,
                   missing_exit_penalty=missing_exit_penalty,
                   **_cost_summary(daily, cost_bps, book=book, daily_target=daily_target,
                                   hac_lag=hac_lag, periods_per_year=periods_per_year))
    if summary['event_missing_exit_n']:
        funnel['anomalies'].append(dict(code='missing_exit', n=summary['event_missing_exit_n']))
    return dict(daily=daily, summary=_json_safe(summary))
