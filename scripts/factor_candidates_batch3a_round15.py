"""Frozen stock, market and industry forms on accepted batch 3a daily reductions."""
from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.factor_candidates_batch1a import history_z, industry_relative
import factor_candidates_batch3a as daily


def vid(family, n):
    return 'VAR-'+family+'-'+f'{n:02d}'


def stock_history(frame, calendar):
    f = frame.set_index('date').reindex(calendar)
    result = daily.temporal(f)
    result['date'] = calendar
    result['code'] = frame.code.iloc[0]
    return result


def cross_stock(frame):
    f = frame.copy()
    for family, target in (('AUCTION-IMBALANCE-001', 5), ('AUCTION-INSTABILITY-001', 2),
                           ('AUCTION-REVISION-001', 2), ('CLOSEAUC-RESID-002', 4)):
        source = vid(family, 1)
        valid = f[source].notna() & f.industry.notna()
        count = valid.groupby([f.date, f.industry], dropna=False).transform('sum')
        f[vid(family, target)] = industry_relative(f, f[source]).where(count.ge(6))
    return f


def covered_stat(values, eligible, *, median=False):
    eligible = eligible.fillna(False).astype(bool)
    valid = eligible & np.isfinite(values)
    n, observed = int(eligible.sum()), int(valid.sum())
    if not n or observed/n < .9:
        return np.nan
    return float(values.loc[valid].median() if median else values.loc[valid].mean())


def market_day(frame, bounds):
    f = frame.copy()
    known = f.is_suspended.notna()
    active = known & ~f.is_suspended.fillna(True).astype(bool)
    low = active & f.limit_down.gt(0) & np.isfinite(f.limit_down)
    high = active & f.limit_up.gt(0) & np.isfinite(f.limit_up)
    out = dict(date=f.date.iloc[0])
    def blocked(side, eligible):
        denom = int(eligible.sum())
        a = bounds[side]
        valid, count = np.asarray(a['valid'], float), np.asarray(a['blocked'], float)
        if not denom or len(valid) != 20 or (valid/denom < .9).any() or (count > valid).any():
            return np.nan
        return float(np.mean(count/valid))
    out[vid('BREADTH-CONSTRAINT-001', 1)] = blocked('lower', low)
    out[vid('BREADTH-CONSTRAINT-001', 7)] = blocked('upper', high)
    for n, field, eligible in ((3, 'upper_touch', high), (4, 'lower_touch', low),
                               (8, 'upper_unlocked', high), (9, 'lower_unlocked', low)):
        out[vid('BREADTH-CONSTRAINT-001', n)] = covered_stat(f[field], eligible)
    up, down = out[vid('BREADTH-CONSTRAINT-001', 3)], out[vid('BREADTH-CONSTRAINT-001', 4)]
    out[vid('BREADTH-CONSTRAINT-001', 5)] = up-down
    out[vid('BREADTH-CONSTRAINT-001', 6)] = up+down
    locked = ((f.upper_touch.eq(1) & f.upper_unlocked.eq(0)) |
              (f.lower_touch.eq(1) & f.lower_unlocked.eq(0)))
    for n, field, direction in ((1, 'depth', 'low'), (3, 'spread', 'high')):
        eligible = active & ~locked & f[field+'_threshold'].notna()
        values = (f[field].lt(f[field+'_threshold']) if direction == 'low' else f[field].gt(f[field+'_threshold'])).astype(float)
        values = values.where(f[field].gt(0) & np.isfinite(f[field]))
        out[vid('LIQUIDITY-COMMON-001', n)] = covered_stat(values, eligible)
    for n, field in ((4, 'spread'), (5, 'depth')):
        eligible = active & ~locked & f[field+'_median'].gt(0)
        values = np.log(f[field].where(f[field].gt(0))/f[field+'_median'])
        out[vid('LIQUIDITY-COMMON-001', n)] = covered_stat(values, eligible, median=True)
    f['composite'] = (f.spread_z-f.depth_z)/2
    eligible = active & ~locked
    market = covered_stat(f.composite, eligible, median=True)
    industries = []
    for industry, group in f.loc[f.industry.notna()].groupby('industry', sort=True):
        value = covered_stat(group.composite, eligible.reindex(group.index), median=True)
        industries.append(dict(date=out['date'], industry=industry,
                               **{vid('LIQCOMMON-INDUSTRY-002', 1):value-market}))
    return out, industries


def shared_history(market, industry, calendar):
    m = market.set_index('date').reindex(calendar)
    for family in ('BREADTH-CONSTRAINT-001', 'LIQUIDITY-COMMON-001'):
        m[vid(family, 2)] = history_z(m[vid(family, 1)])
    parts = []
    if not industry.empty:
        for name, frame in industry.groupby('industry', sort=True):
            p = frame.set_index('date').reindex(calendar)
            p[vid('LIQCOMMON-INDUSTRY-002', 2)] = history_z(p[vid('LIQCOMMON-INDUSTRY-002', 1)])
            p['industry'] = name
            parts.append(p.reset_index(names='date'))
    return m.reset_index(names='date'), pd.concat(parts, ignore_index=True) if parts else industry
