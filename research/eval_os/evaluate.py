"""Layer 1 diagnostics on PIT-aligned inputs; no execution or portfolio simulator."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import rankdata


def _values(series):
    return series.to_numpy(dtype=float, na_value=np.nan)


def _mean(x):
    x = np.asarray(x, float)
    return float(x[np.isfinite(x)].mean()) if np.isfinite(x).any() else np.nan


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    return None if isinstance(value, (float, np.floating)) and not np.isfinite(value) else value


def _corr(x, y):
    good = np.isfinite(x) & np.isfinite(y)
    x, y = x[good], y[good]
    if len(x) < 2 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return np.nan
    return float(np.corrcoef(x, y)[0, 1])


def statistics(values, *, horizon=1, hac_lag=5, periods_per_year=252):
    """Gap-preserving Bartlett Newey-West, adapted from paired_hac (zero comparator)."""
    if (not isinstance(horizon, int) or horizon < 1 or not isinstance(hac_lag, int)
            or hac_lag < 0 or periods_per_year <= 0):
        raise ValueError('invalid horizon, HAC lag or annualization')
    a = np.asarray(values, float)
    if a.ndim != 1:
        raise ValueError('statistics requires one value per observation')
    valid = np.isfinite(a)
    n = int(valid.sum())
    lag = min(max(hac_lag, horizon - 1), max(0, len(a) - 1))
    mean = _mean(a)
    sd = float(a[valid].std(ddof=1)) if n > 1 else np.nan
    z = np.where(valid, a - mean, 0.)
    lrvar = z @ z + sum(2 * (1 - k / (lag + 1)) * (z[k:] @ z[:-k]) for k in range(1, lag + 1))
    lrvar = max(0., float(lrvar)) / (n - 1) if n > 1 else np.nan
    se = np.sqrt(lrvar / n) if n else np.nan
    # Bartlett taper alone understates overlap variance for an h-day sum. Floor at h*variance.
    annual_sd = np.sqrt(max(horizon * sd**2, lrvar)) * np.sqrt(periods_per_year) / horizon
    return dict(n=n, mean=mean, std=sd, ir=mean / sd if sd > 0 else np.nan,
                win_rate=_mean(a[valid] > 0), hac_lag=lag, hac_lag_requested=max(hac_lag, horizon-1), hac_t=mean / se if se > 0 else np.nan,
                hac_se=se, annualized_volatility=annual_sd,
                annualized_ir=(mean * periods_per_year / horizon / annual_sd if annual_sd > 0 else np.nan))


def tradability_mask(frame, *, exclude_st=False, min_listing_days=60):
    """Conservative two-sided mask; all provided PIT states fail closed on unknowns."""
    mask = np.ones(len(frame), bool)
    for col in ('halted', 'limit_up', 'limit_down', *(('st',) if exclude_st else ())):
        if col in frame:
            mask &= frame[col].eq(False).fillna(False).to_numpy(bool)
    if 'listing_days' in frame:
        mask &= frame['listing_days'].ge(min_listing_days).fillna(False).to_numpy(bool)
    if 'price_return' in frame:
        if 'limit_pct' in frame:
            limit = _values(frame['limit_pct'])
        elif 'board' in frame:
            limit = _values(frame['board'].map({'main': .1, 'chinext': .2, 'star': .2, 'bse': .3}))
            if 'st' in frame:
                limit = np.where((limit == .1) & frame['st'].eq(True).fillna(False), .05, limit)
                limit = np.where(frame['st'].isna(), np.nan, limit)
        else:
            raise ValueError('price_return requires PIT board or limit_pct')
        mask &= (limit > 0) & (np.abs(_values(frame['price_return'])) < limit - 1e-10)
    return mask


def _ic(x, y, winsor):
    valid = np.isfinite(x) & np.isfinite(y)
    x, y = x[valid], y[valid]
    if len(x) < 2:
        return np.nan, np.nan
    pearson = _corr(*(np.clip(a, *np.quantile(a, winsor)) for a in (x, y))) if winsor else _corr(x, y)
    return pearson, _corr(rankdata(x), rankdata(y))


def _fwl(day, x, y, eligible, industry, styles):
    columns = list(styles or ()) + ([industry] if industry else [])
    valid = eligible & np.isfinite(x) & np.isfinite(y) & day[columns].notna().all(axis=1).to_numpy()
    s = day[list(styles or ())].to_numpy(float, na_value=np.nan)
    valid &= np.isfinite(s).all(axis=1)
    if valid.sum() < 3:
        return np.nan
    dummies = pd.get_dummies(day.loc[valid, industry], dtype=float).to_numpy() if industry else np.ones((valid.sum(), 1))
    design = np.column_stack((dummies, s[valid]))  # industry dummies span the intercept
    xy = np.column_stack((x[valid], y[valid]))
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


def _legs(y, picks):
    ids, top, bottom = picks
    market, long, short = (_mean(y[i]) for i in (ids, top, bottom))
    return dict(top=long, bottom=short, spread=long - short, market=market, top_excess=long - market)


def _tail(y, q):
    """Outcome-conditioned diagnostic only; never used to choose a position."""
    valid = np.isfinite(y)
    if not valid.any():
        return y.copy()
    lo, hi = np.quantile(y[valid], (q, 1 - q))
    return np.where((y >= lo) & (y <= hi), y, np.nan)


def _turnover(previous, current):
    if previous is None or previous.empty or current.empty:
        return np.nan
    # One-way traded notional = sum |delta weight|; sell+buy replacement costs 2 units.
    return float(current.subtract(previous, fill_value=0).abs().sum())


def _break_even(returns, turnover):
    a, b = np.asarray(returns, float), np.asarray(turnover, float)
    valid = np.isfinite(a) & np.isfinite(b)
    return float(1e4 * a[valid].sum() / b[valid].sum()) if b[valid].sum() > 0 else np.nan


def _slice(x, y, eligible, top_k, top_q, winsor):
    picks = _selection(x, eligible, top_k, top_q)
    ids, top, bottom = picks
    ic, rank_ic = _ic(x[ids], y[ids], winsor)
    return dict(ic=ic, rank_ic=rank_ic, **_legs(y, picks), eligible_n=len(ids),
                priced_n=int(np.isfinite(y[ids]).sum()), top_priced_n=int(np.isfinite(y[top]).sum()),
                bottom_priced_n=int(np.isfinite(y[bottom]).sum())), picks


def evaluate_cross_section(frame, *, date='date', asset='asset', signal='signal', target='forward_return',
                           top_k=None, top_q=.1, quantiles=5, winsor=(.01, .99), industry=None, styles=None,
                           horizon=1, hac_lag=5, periods_per_year=252, exclude_st=False, min_listing_days=60,
                           decay=None, decay_horizons=None, overnight=None, intraday=None, tail_q=.01):
    """One row per date/asset; decimal forward returns, PIT masks and exposures supplied by caller.

    decay maps arbitrary horizon labels to return column names (or aligned Series/arrays).
    decay_horizons maps labels to holding lengths in observation units, if known.
    Returns daily DataFrame and summary; buy/sell blocked states excluded conservatively.
    """
    if (top_k is not None and top_k < 1) or not 0 < top_q <= .5 or quantiles < 2 or not 0 < tail_q < .5:
        raise ValueError('invalid portfolio or tail configuration')
    if winsor is not None and not 0 <= winsor[0] < winsor[1] <= 1:
        raise ValueError('invalid winsor quantiles')
    if frame.empty or frame[[date, asset]].isna().any().any() or frame.duplicated([date, asset]).any():
        raise ValueError('requires nonempty unique date/asset keys')
    if set(decay_horizons or {}) - set(decay or {}):
        raise ValueError('decay_horizons keys must exist in decay')
    for value in (decay or {}).values():
        if isinstance(value, pd.Series) and not value.index.equals(frame.index):
            raise ValueError('decay Series must match input row index')
    frame = frame.assign(**{f'__decay_{key}': frame[col] if isinstance(col, str) else col for key, col in (decay or {}).items()})
    frame = frame.sort_values([date, asset])
    rows, previous, previous_scores, contributions = [], None, None, []
    for stamp, day in frame.groupby(date, sort=True):
        x, y = _values(day[signal]), _values(day[target])
        base = tradability_mask(day, min_listing_days=min_listing_days)
        non_st = base & day['st'].eq(False).fillna(False).to_numpy(bool) if 'st' in day else base
        eligible = non_st if exclude_st else base
        row, picks = _slice(x, y, eligible, top_k, top_q, winsor)
        ids, top, bottom = picks
        row[date] = stamp
        for tag, mask in [('all_including_st', base), ('ex_st', non_st)]:
            part, _ = _slice(x, y, mask, top_k, top_q, winsor)
            row.update({f'{tag}.{k}': v for k, v in part.items()})
        central = np.full(len(y), np.nan)
        central[ids] = _tail(y[ids], tail_q)
        row.update({f'central.{k}': v for k, v in _legs(central, picks).items()})
        if overnight is not None and intraday is not None:
            for tag, col in [('overnight', overnight), ('intraday', intraday)]:
                row.update({f'{tag}.{k}': v for k, v in _legs(_values(day[col]), picks).items()})
        if industry or styles:
            row['residual_ic'] = _fwl(day, x, y, eligible, industry, styles)
        # Tie-aware per-date quantile groups, adapted from rank_quality; outcome validity never determines ranks.
        group = np.minimum(quantiles - 1, ((rankdata(x[ids]) - 1) * quantiles / max(1, len(ids))).astype(int))
        averages = np.array([_mean(y[ids[group == j]]) for j in range(quantiles)])
        row.update({f'q{j + 1}': value for j, value in enumerate(averages)})
        good = np.isfinite(averages)
        row['monotonicity'] = _corr(np.arange(quantiles)[good], rankdata(averages[good]))
        codes = day[asset].to_numpy()
        weights = pd.Series(1. / max(len(top), 1), index=codes[top], dtype=float)
        row['effective_holdings'] = float(len(top))  # equal weight: 1 / sum(w^2)
        row['turnover'] = _turnover(previous, weights)
        previous = weights
        scores = pd.Series(x[ids], index=codes[ids])
        common = scores.index.intersection(previous_scores.index) if previous_scores is not None else []
        row['signal_autocorr'] = _corr(scores.loc[common].to_numpy(), previous_scores.loc[common].to_numpy()) if len(common) else np.nan
        previous_scores = scores
        contributions.append(pd.Series(np.where(np.isfinite(y[top]), y[top], np.nan) / max(len(top), 1), index=codes[top]))
        for key in (decay or {}):
            z = _values(day[f'__decay_{key}'])
            ic, rank_ic = _ic(x[ids], z[ids], winsor)
            row.update({f'decay.{key}.{k}': v for k, v in dict(ic=ic, rank_ic=rank_ic, **_legs(z, picks)).items()})
        rows.append(row)
    daily = pd.DataFrame(rows).set_index(date)
    ordinary_days = np.isfinite(_tail(daily['market'].to_numpy(), tail_q))
    for col in ('top', 'bottom', 'spread', 'market', 'top_excess'):
        daily[f'central_days.{col}'] = daily[col].where(ordinary_days)
    stat = dict(horizon=horizon, hac_lag=hac_lag, periods_per_year=periods_per_year)
    summary = {c: statistics(daily[c], **stat) for c in daily if c != 'turnover' and not c.endswith('_n') and not c.startswith('decay.')}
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
    summary.update(signal_half_life=float(-np.log(2) / np.log(rho)) if 0 < rho < 1 else np.nan,
                   signal_half_life_status='finite' if 0 < rho < 1 else ('nondecaying' if rho >= 1 else 'not_estimable'),
                   top5_positive_contribution_share=float(positive.nlargest(5).sum() / positive.sum()) if len(positive) else np.nan,
                   turnover=_mean(daily['turnover']), break_even_bps=_break_even(daily['top'] / horizon, daily['turnover']),
                   turnover_basis='sum_abs_delta_long_weights; bps per buy or sell notional; first date excluded',
                   decay_horizons=decay_horizons or {},
                   st_split='provided' if 'st' in frame else 'not_provided',
                   overnight_split='provided' if overnight is not None and intraday is not None else 'not_provided',
                   tail_split='ex_post_fixed_picks_conditioned_on_observed_returns')
    return dict(daily=daily, summary=_json_safe(summary))


def evaluate_time_series(frame, *, date='date', signal='signal', target='forward_return', horizon=1,
                         hac_lag=5, periods_per_year=252, overnight=None, intraday=None, tail_q=.01):
    """Signal is decision-time position (not lagged internally); returns align to its forward window."""
    if frame.empty or frame[date].isna().any() or frame[date].duplicated().any() or not 0 < tail_q < .5:
        raise ValueError('requires nonempty unique dates and valid tail quantile')
    day = frame.sort_values(date).set_index(date)
    w, r = _values(day[signal]), _values(day[target])
    w = np.where(np.isfinite(w), w, np.nan)
    r = np.where(np.isfinite(r), r, np.nan)
    gross = w * r
    gross[~np.isfinite(gross)] = np.nan
    turnover = np.r_[np.nan, np.abs(np.diff(w))]
    central = np.isfinite(_tail(r, tail_q))
    daily = pd.DataFrame(dict(return_=gross, market=r, excess=gross-r, turnover=turnover,
                              central=np.where(central, gross, np.nan), central_market=np.where(central, r, np.nan),
                              central_excess=np.where(central, gross-r, np.nan)), index=day.index)
    if overnight is not None and intraday is not None:
        for tag, col in [('overnight', overnight), ('intraday', intraday)]:
            market = _values(day[col])
            daily[tag], daily[f'{tag}_market'], daily[f'{tag}_excess'] = w * market, market, (w - 1) * market
    summary = {c: statistics(daily[c], horizon=horizon, hac_lag=hac_lag, periods_per_year=periods_per_year)
               for c in daily if c != 'turnover'}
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
                 payoff_ratio=_mean(finite[finite > 0]) / -_mean(finite[finite < 0]), turnover=_mean(turnover),
                 break_even_bps=_break_even(gross / horizon, turnover),
                 path_basis='daily_equivalent_log_proxy' if horizon > 1 else 'compounded_valid_segments',
                 turnover_basis='absolute position change; bps per buy or sell notional; first date excluded')
    summary['overnight_split'] = 'provided' if overnight is not None and intraday is not None else 'not_provided'
    summary['st_split'] = 'not_applicable_single_asset'
    summary['tail_split'] = 'ex_post_conditioned_on_observed_returns'
    return dict(daily=daily, summary=_json_safe(summary))
