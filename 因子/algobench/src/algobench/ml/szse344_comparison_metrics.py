"""Paired D24 metrics from saved OOF predictions and signed daily data."""
from __future__ import annotations

from collections import defaultdict
import math

import numpy as np
import pandas as pd

from .contracts import ContractError
from .open5m_330_evaluation import select_quantile_group
from .szse344_evaluation import accumulator, evaluate_checkpoint, metrics


def longest_run(flags):
    positions = np.flatnonzero(~np.r_[False, flags, False])
    return int(np.diff(positions).max(initial=1)-1)


def path_risk(returns):
    """Compound unit capital separately within each priced segment."""
    returns = np.asarray(returns, dtype=float)
    wealth = np.full(returns.shape, np.nan)
    drawdown = np.full(returns.shape, np.nan)
    if (returns[np.isfinite(returns)] <= -1).any():
        raise ContractError('Standardized compounding requires returns above -100%')
    boundaries = np.flatnonzero(~np.isfinite(np.r_[np.nan, returns, np.nan]))
    for start, end in zip(boundaries[:-1], boundaries[1:]):
        if end - start <= 1:
            continue
        segment = np.cumprod(1+returns[start:end-1])
        wealth[start:end-1] = segment
        drawdown[start:end-1] = segment / np.maximum.accumulate(np.r_[1., segment])[1:] - 1
    return dict(wealth=[float(x) if np.isfinite(x) else None for x in wealth],
                break_days=int((~np.isfinite(returns)).sum()),
                max_drawdown=float(np.nanmin(drawdown)) if np.isfinite(drawdown).any() else None,
                drawdown_days=longest_run(drawdown < 0), loss_streak=longest_run(returns < 0))


def return_profile(returns, *, compound=True):
    returns = np.asarray(returns, dtype=float)
    finite = returns[np.isfinite(returns)]
    result = dict(**metrics(accumulator(returns)), expected_days=len(returns))
    if compound:
        result.update(path_risk(returns))
    if not finite.size:
        return result
    negative = np.minimum(finite, 0)
    downside = float(np.sqrt(np.mean(negative**2)))
    worst = np.sort(finite)[:math.ceil(.05*finite.size)]
    gains = np.sort(finite[finite > 0])
    result.update(median=float(np.median(finite)),
        quantiles={str(q): float(np.quantile(finite, q)) for q in (.05,.25,.75,.95)},
        winning_days=float(np.mean(finite > 0)), sd=float(finite.std(ddof=1)) if finite.size > 1 else None,
        downside_sd=downside, sortino=float(math.sqrt(252)*finite.mean()/downside) if downside else None,
        worst_day=float(worst[0]), worst_5pct_mean=float(worst.mean()),
        largest_5pct_share=float(gains[-math.ceil(.05*finite.size):].sum()/gains.sum()) if gains.size else None)
    return result


def paired_hac(old, new, *, lags=(5, 1, 10)):
    old, new = np.asarray(old, float), np.asarray(new, float)
    if old.ndim != 1 or old.shape != new.shape:
        raise ContractError('HAC requires aligned daily observations on the frozen calendar')
    paired = np.isfinite(old) & np.isfinite(new)
    n = int(paired.sum())
    if n < 2:
        return dict(n=n, missing_days=len(old)-n, mean=None, lags={})
    differences = new[paired] - old[paired]
    mean = float(differences.mean())
    residual = np.zeros_like(old)
    residual[paired] = differences - mean
    result = {}
    for lag in lags:
        if not 0 <= lag < len(old):
            continue
        long_variance = float(residual @ residual)
        overlaps = [n]
        for distance in range(1, lag+1):
            long_variance += 2*(1-distance/(lag+1))*float(residual[distance:] @ residual[:-distance])
            overlaps.append(int(np.count_nonzero(paired[distance:] & paired[:-distance])))
        se = math.sqrt(max(0., long_variance)/(n*(n-1)))
        statistic = mean / se if se else None
        result[str(lag)] = dict(se=se, t=statistic,
            p_normal=math.erfc(abs(statistic)/math.sqrt(2)) if statistic is not None else None,
            overlaps=overlaps)
    return dict(n=n, missing_days=len(old)-n, mean=mean, lags=result)


def holm(p_values):
    valid = sorted((value, name) for name, value in p_values.items() if value is not None)
    count = len(p_values)
    adjusted = {name: None for name in p_values}
    high = 0.
    for i, (value, name) in enumerate(valid):
        high = max(high, min(1., (count-i)*value))
        adjusted[name] = high
    return adjusted


def paired_blocks(old, new, *, length=10, repeats=5000, seed=20261109):
    old, new = np.asarray(old, float), np.asarray(new, float)
    if old.ndim != 1 or new.shape != old.shape or not 1 <= length <= len(old) or repeats < 1:
        raise ContractError('Invalid paired bootstrap shape or size')
    valid = np.isfinite(old) & np.isfinite(new)
    old, new = np.where(valid, old, np.nan), np.where(valid, new, np.nan)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, len(old)-length+1, size=(repeats, math.ceil(len(old)/length)))
    index = (starts[..., None] + np.arange(length)).reshape(repeats, -1)[:, :len(old)]
    draws = defaultdict(list)
    def risk_sample(values):
        clean = values[np.isfinite(values)]
        count = math.ceil(.05*len(clean))
        return dict(sharpe=metrics(accumulator(clean))['sharpe'],
            worst_5pct_mean=float(np.partition(clean, count-1)[:count].mean()) if count else None,
            max_drawdown=path_risk(values)['max_drawdown'])

    for draw in index:
        left, right = risk_sample(old[draw]), risk_sample(new[draw])
        for field in ('sharpe', 'worst_5pct_mean', 'max_drawdown'):
            if left.get(field) is not None and right.get(field) is not None:
                draws[field].append(right[field]-left[field])
    return {field: dict(valid=len(sample), ci95=np.quantile(sample,[.025,.975]).tolist())
            for field, sample in draws.items()}


def lane(scores, block, q=.05, *, side='long'):
    chosen = select_quantile_group(scores, quantile=q, tail='top' if side=='long' else 'bottom').members
    admitted = chosen & ~(block.no_long if side=='long' else block.no_short)
    priced = admitted & np.isfinite(block.raw_return if side=='long' else block.short_return)
    return chosen, admitted, priced


def rank_quality(scores, target):
    scores, target = np.asarray(scores), np.asarray(target)
    valid = np.isfinite(target)
    x, y = pd.Series(scores[valid]), pd.Series(target[valid])
    ic = x.rank().corr(y.rank()) if len(x) > 1 and x.nunique()>1 and y.nunique()>1 else None
    group = np.minimum(9, np.floor((x.rank(method='average')-1)*10/max(len(x), 1)).astype(int))
    deciles = y.groupby(group).mean().reindex(range(10)).to_numpy()
    return dict(rank_ic=float(ic) if ic is not None else None,
                decile_returns=[float(x) if np.isfinite(x) else None for x in deciles])


def pick_changes(block, old, new):
    old_pick, _, old_trade = lane(old, block)
    new_pick, _, new_trade = lane(new, block)
    same = old_trade & new_trade
    returns = block.raw_return
    old_n, new_n = int(old_trade.sum()), int(new_trade.sum())
    old_known = old_n or not (old_pick & ~block.no_long).any()
    new_known = new_n or not (new_pick & ~block.no_long).any()
    parts = {}
    if old_known and new_known:
        parts = dict(added=float(returns[new_trade & ~old_trade].sum()/max(new_n,1)),
                     removed=float(-returns[old_trade & ~new_trade].sum()/max(old_n,1)),
                     shared=float(returns[same].sum()*(1/max(new_n,1)-1/max(old_n,1))))
    return dict(jaccard=float((old_pick & new_pick).sum()/max((old_pick | new_pick).sum(),1)),
                added_picks=int((new_pick & ~old_pick).sum()), removed_picks=int((old_pick & ~new_pick).sum()),
                contribution=parts)


def trade_profile(scores, block, *, extras=None, q=.05, side='long'):
    selected, admitted, priced = lane(scores, block, q, side=side)
    count = int(selected.sum())
    returns = block.raw_return if side=='long' else block.short_return
    values = returns[priced]
    mid = block.mid_return if side=='long' else 1/(1+block.mid_return)-1
    mid_priced = priced & np.isfinite(mid)
    positive, negative = values[values > 0], values[values < 0]
    result = dict(selected=count, admitted=int(admitted.sum()), priced=int(priced.sum()),
        blocked=int((selected & ~admitted).sum()), missing_exit=int((admitted & ~priced).sum()),
        wins=int(len(positive)), losses=int(len(negative)),
        gain_sum=float(positive.sum()), loss_sum=float(negative.sum()),
        winning_trades=float(len(positive)/len(values)) if len(values) else None,
        payoff=float(positive.mean()/-negative.mean()) if len(positive) and len(negative) else None,
        trade_p05=float(np.quantile(values,.05)) if len(values) else None,
        counterparty_minus_mid=float((returns-mid)[mid_priced].mean()) if mid_priced.any() else None)
    if extras is None:
        result['extras_status'] = 'unavailable'
        return result
    aligned = extras.reindex(block.stock_codes)
    exposed = aligned.loc[selected]
    result['exposure'] = {name: exposed[name].value_counts(dropna=False).rename_axis('value').reset_index(name='n')
                          .astype({'value':str}).set_index('value').n.to_dict()
                          for name in ('industry','limit_state') if name in exposed}
    result['continuous_exposure'] = {}
    for name in ('market_cap','adv20','window_turnover','bid_depth','ask_depth','bid_notional','ask_notional',
                 'exit_window_turnover','exit_bid_depth','exit_ask_depth','exit_bid_notional','exit_ask_notional'):
        if name not in exposed:
            continue
        x = exposed[name].to_numpy(dtype=float)
        x = x[np.isfinite(x)]
        result['continuous_exposure'][name] = dict(covered=len(x), selected=count,
            median=float(np.median(x)) if len(x) else None)
    return result


def long_concentration(blocks, scores):
    by_stock = defaultdict(float)
    for block, score in zip(blocks, scores, strict=True):
        priced = lane(score, block)[2]
        if priced.any():
            for code, contribution in zip(block.stock_codes[priced], block.raw_return[priced]/priced.sum(), strict=True):
                by_stock[str(code)] += float(contribution)
    positive = sorted(((code,value) for code,value in by_stock.items() if value>0),
                      key=lambda row: (-row[1],row[0]))
    highest = positive[:5]
    return dict(distinct_traded=len(by_stock), top5=highest,
                top5_share_of_positive_stock_contribution=(
                    sum(value for _,value in highest)/sum(value for _,value in positive) if positive else None))


def market_strata(mid_by_day, folds):
    """Classify each OOF date using only the prior close-lane market proxy."""
    if not mid_by_day.index.is_unique or not mid_by_day.index.is_monotonic_increasing:
        raise ContractError('Market proxy must follow the unique Development calendar')
    fold_for = {str(d): fold.fold_id for fold in folds for d in fold.validation_dates}
    calendar = pd.DatetimeIndex(mid_by_day.index)
    lagged = mid_by_day.shift()
    vol = lagged.rolling(20, min_periods=15).std(ddof=1)
    before = calendar < pd.Timestamp(next(iter(fold_for)))
    cutoff = vol.loc[before].median()
    states = pd.Series('unknown', index=mid_by_day.index)
    if np.isfinite(cutoff):
        observed = lagged.notna() & vol.notna()
        direction = np.where(lagged.ge(0), 'nonnegative', 'negative')
        level = np.where(vol.gt(cutoff), 'high', 'low')
        states.loc[observed] = np.char.add(np.char.add(direction, '_'), level)[observed.to_numpy()]
    frame = pd.DataFrame(dict(month=calendar.to_period('M').astype(str),
        quarter=calendar.to_period('Q').astype(str), fold=mid_by_day.index.map(fold_for),
        market_state=states.to_numpy()), index=mid_by_day.index)
    return frame.loc[list(fold_for)], float(cutoff) if np.isfinite(cutoff) else None


def compare_scores(blocks, old, new, *, strata, extra=None, bootstrap=True, costs_bp=(0, 5, 10, 20)):
    dates = [str(b.trade_date) for b in blocks]
    if dates != sorted(set(dates)) or list(strata.index) != dates or len(old) != len(dates) or len(new) != len(dates):
        raise ContractError('D24 score and state calendar differs')
    lanes, profiles = {}, {}
    for name, vectors in [('old', old), ('new', new)]:
        _, daily = evaluate_checkpoint({'family':'regression'}, vectors, blocks, a_allocation='d23')
        daily = pd.DataFrame(daily).loc[lambda d: d.strategy.isin(['L','A'])]
        lanes[name] = daily.pivot(index='date', columns=['strategy','q'], values='value').reindex(dates)
        picks = [set(block.stock_codes[lane(vector, block)[0]])
                 for block, vector in zip(blocks, vectors, strict=True)]
        profiles[name] = dict(
            rank={d: rank_quality(x, b.raw_return) for d, b, x in zip(dates, blocks, vectors, strict=True)},
            execution={d: trade_profile(x, b, extras=extra.get(d) if extra is not None else None)
                       for d, b, x in zip(dates, blocks, vectors, strict=True)},
            execution_A5={d: {side: trade_profile(x, b, q=.025, side=side,
                extras=extra.get(d) if extra is not None else None) for side in ('long','short')}
                for d, b, x in zip(dates, blocks, vectors, strict=True)},
            L5_stock_concentration=long_concentration(blocks, vectors),
            replacement=[None, *(1 - len(a & b)/max(len(a | b), 1) for a,b in zip(picks, picks[1:]))])
    comparisons = {}
    for strategy, q in lanes['old'].columns:
        left = lanes['old'][strategy,q].to_numpy()
        right = lanes['new'][strategy,q].to_numpy()
        lane_summary = dict(old=return_profile(left), new=return_profile(right),
                            delta=return_profile(right-left, compound=False))
        lane_summary['daily'] = {
            name: [float(value) if np.isfinite(value) else None for value in returns]
            for name, returns in (('old', left), ('new', right), ('delta', right-left))
        }
        lane_summary['strata'] = {
            key: {str(level): dict(old=metrics(accumulator(left[positions])),
                                   new=metrics(accumulator(right[positions])),
                                   delta=metrics(accumulator((right-left)[positions])))
                  for level, positions in strata.groupby(key, dropna=False).indices.items()}
            for key in strata.columns
        }
        if q == .05:
            lane_summary['hac'] = paired_hac(left, right)
            if bootstrap and len(left)>=10:
                lane_summary['paired_blocks'] = paired_blocks(left,right)
        comparisons[f'{strategy}{q*100:g}'] = lane_summary
    lanes_long = {name: frame[('L',.05)].to_numpy() for name,frame in lanes.items()}
    pressure = {name: {str(bp): metrics(accumulator(
        daily-bp/10000*np.asarray([row['admitted']>0 for row in profiles[name]['execution'].values()])))
        for bp in costs_bp} for name, daily in lanes_long.items()}
    pressure_a = {name: {str(bp): metrics(accumulator(
        lanes[name][('A',.05)].to_numpy() - bp/20000*np.array([
            sum(leg['admitted']>0 for leg in day.values()) for day in profiles[name]['execution_A5'].values()])))
        for bp in costs_bp} for name in profiles}
    return dict(lanes=comparisons, profiles=profiles, extra_cost_L5=pressure, extra_cost_A5=pressure_a,
                selection_changes={d: pick_changes(b, x, y) for d, b, x, y in zip(dates,blocks,old,new,strict=True)})


def apply_holm(comparisons):
    """One family for 7 schemes x 2 horizons x the L5 and A5 mean differences."""
    family = {(scheme, horizon, lane): comparisons.get((scheme, horizon), {}).get('lanes', {})
              .get(lane, {}).get('hac', {}).get('lags', {}).get('5', {}).get('p_normal')
              for scheme in ('G1','G2','G3','G4','G5','G6','joint')
              for horizon in ('morning','close') for lane in ('L5','A5')}
    return {'/'.join(key): value for key, value in holm(family).items()}
