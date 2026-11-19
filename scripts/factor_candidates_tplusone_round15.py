"""Causal minute primitives and five frozen TPLUSONE forms."""
from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.factor_candidates_batch1a import history_z, industry_relative

PREFIX = 'VAR-TPLUSONE-GAINMASS-001-'
COLUMNS = [PREFIX+f'{i:02d}' for i in range(1, 6)]


def minute_grid(frame, day):
    f = frame.copy()
    f['timestamp'] = pd.to_datetime(f.timestamp, errors='raise')
    expected = pd.date_range(day+' 09:31', periods=120, freq='min').append(
        pd.date_range(day+' 13:01', periods=120, freq='min'))
    if f.duplicated(['rq_code', 'timestamp']).any():
        raise ValueError('duplicate signed minute key')
    counts = f.groupby('rq_code').timestamp.agg(['count', 'nunique'])
    if not f.timestamp.isin(expected).all() or not counts.eq(240).all().all():
        raise ValueError('previous cost day requires the complete 240-label grid')
    return f.sort_values(['rq_code', 'timestamp'], kind='stable')


def reduce_day(previous, current, refs, day, previous_day, *, endpoint="09:35"):
    """Use today's selected minute close, yesterday's shares and price-only scale k."""
    out = refs[['code', 'k', 'previous_shares']].copy().reset_index(drop=True)
    if out.code.duplicated().any():
        raise ValueError('duplicate frozen pool reference')
    c = current.copy()
    c['timestamp'] = pd.to_datetime(c.timestamp, errors='raise')
    c = c.loc[c.timestamp.eq(pd.Timestamp(f'{day} {endpoint}'))].copy()
    c['code'] = c.rq_code.astype(str).str[:6]
    if c.code.duplicated().any():
        raise ValueError(f'duplicate {endpoint} endpoint')
    out = out.merge(c[['code', 'close', 'volume']].rename(columns={'close': 'current_price', 'volume': 'endpoint_volume'}),
                    on='code', how='left', validate='one_to_one')
    for name in ('current_price', 'endpoint_volume', 'k', 'previous_shares'):
        out[name] = pd.to_numeric(out[name], errors='coerce').astype(float)
    for name in ('mass', 'winning_fraction', 'winning_shares'):
        out[name] = np.nan
    if not previous.empty:
        p = minute_grid(previous, previous_day)
        p['code'] = p.rq_code.astype(str).str[:6]
        if p.groupby('code').rq_code.nunique().gt(1).any():
            raise ValueError('ambiguous minute market identity')
        p = p.merge(out[['code', 'current_price', 'endpoint_volume', 'k']], on='code', how='inner', validate='many_to_one')
        v = pd.to_numeric(p.volume, errors='raise').to_numpy(float)
        a = pd.to_numeric(p.total_turnover, errors='raise').to_numpy(float)
        if not np.isfinite(v).all() or not np.isfinite(a).all() or (v < 0).any() or (a < 0).any():
            raise ValueError('unknown or negative previous minute volume/turnover')
        invalid = p.loc[(v > 0) & (a <= 0), 'code'].unique()
        positive = p.loc[v > 0].copy()
        cost = positive.total_turnover.to_numpy(float)/positive.volume.to_numpy(float)*positive.k.to_numpy(float)
        price = positive.current_price.to_numpy(float)
        positive['mass_weight'] = np.maximum(price/cost-1, 0)*positive.volume.to_numpy(float)
        positive['winning_weight'] = np.where(cost < price, positive.volume.to_numpy(float), 0.)
        g = positive.groupby('code', sort=False)[['volume', 'mass_weight', 'winning_weight']].sum(min_count=1)
        g['mass'] = g.mass_weight/g.volume
        g['winning_fraction'] = g.winning_weight/g.volume
        g['winning_shares'] = g.winning_weight
        valid = (out.current_price.gt(0) & out.endpoint_volume.gt(0) & out.k.gt(0)
                 & np.isfinite(out.current_price) & np.isfinite(out.endpoint_volume) & np.isfinite(out.k)
                 & ~out.code.isin(invalid))
        for name in ('mass', 'winning_fraction', 'winning_shares'):
            out.loc[valid, name] = out.loc[valid, 'code'].map(g[name])
    out['date'] = day
    return out.replace([np.inf, -np.inf], np.nan)


def forms(primitives, pool, calendar):
    x = pool[['date', 'code', 'market', 'industry']].merge(primitives, on=['date', 'code'], how='left', validate='one_to_one')
    x = x.sort_values(['code', 'date'], kind='stable').reset_index(drop=True)
    x[COLUMNS[0]] = x.mass
    x[COLUMNS[3]] = x.winning_fraction
    x[COLUMNS[4]] = x.winning_shares/x.previous_shares.where(x.previous_shares.gt(0))
    x[COLUMNS[2]] = np.nan
    for indices in x.groupby('code', sort=False).indices.values():
        p = x.iloc[indices].set_index('date').reindex(calendar)
        x.loc[indices, COLUMNS[2]] = history_z(p.mass).reindex(x.iloc[indices].date).to_numpy()
    x[COLUMNS[1]] = industry_relative(x, x.mass)
    known = x.mass.notna() & x.industry.notna()
    peers = known.groupby([x.date, x.industry], dropna=False).transform('sum')-known.astype(int)
    x.loc[peers.lt(5), COLUMNS[1]] = np.nan
    return x[['date', 'code', 'market', 'industry', *COLUMNS]].sort_values(['date', 'code']).reset_index(drop=True)


def scalar_cost(previous, current, k):
    """Independent scalar sums for signed raw-minute prefixes."""
    import math
    weights, gains, winners = [], [], []
    if not math.isfinite(current) or current <= 0 or not math.isfinite(k) or k <= 0:
        return (math.nan, math.nan, math.nan)
    for row in previous.itertuples():
        v, a = float(row.volume), float(row.total_turnover)
        if not math.isfinite(v) or not math.isfinite(a) or v < 0 or a < 0:
            raise ValueError('unknown scalar minute cost input')
        if v == 0:
            continue
        if a <= 0:
            return (math.nan, math.nan, math.nan)
        cost = a/v*k
        weights.append(v)
        gains.append(max(current/cost-1, 0)*v)
        if cost < current:
            winners.append(v)
    denominator = math.fsum(weights)
    if not denominator > 0:
        return (math.nan, math.nan, math.nan)
    winning = math.fsum(winners)
    return math.fsum(gains)/denominator, winning/denominator, winning
