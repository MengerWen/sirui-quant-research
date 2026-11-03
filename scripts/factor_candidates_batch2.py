"""Frozen batch 2 numerical functions on signed minute and reference frames."""
from __future__ import annotations

import numpy as np
import pandas as pd

import run_factor_candidates_batch1a
from algobench.factor_candidates_batch1a import history_z, industry_relative, positive


def vid(family, number):
    return f'VAR-{family}-001-{number:02d}'


def minute_summary(bars, day):
    """Early fields require five bars; historical fields require the full day."""
    f = bars.copy()
    f['timestamp'] = pd.to_datetime(f.timestamp, format='ISO8601')
    if f.duplicated(['rq_code', 'timestamp']).any():
        raise ValueError('duplicate minute keys')
    f = f.sort_values(['rq_code', 'timestamp'], kind='stable')
    expected = list(pd.date_range(day+' 09:31', day+' 11:30', freq='min')) + list(pd.date_range(day+' 13:01', day+' 15:00', freq='min'))
    early = f.loc[f.timestamp.isin(expected[:5])]
    early = early.loc[early.rq_code.isin(early.groupby('rq_code').size().loc[lambda s:s.eq(5)].index)]
    opening = early.groupby('rq_code', sort=False).agg(early_open=('open', 'first'),
        early_close=('close', 'last'), early_volume=('volume', 'sum')).reset_index()
    opening['code'], opening['date'] = opening.rq_code.str[:6], day
    opening = opening.drop(columns='rq_code')
    counts = f.groupby('rq_code', sort=False).size()
    complete = counts.index[counts.eq(240)]
    f = f.loc[f.rq_code.isin(complete)]
    if f.empty:
        return opening.reindex(columns=['code', 'date', 'early_open', 'early_close', 'early_volume', 'amount', 'auction_amount', 'close_ratio', 'prev_offset'])
    codes = f.rq_code.drop_duplicates().to_numpy()
    times = f.timestamp.to_numpy().reshape(-1, 240)
    if not (times == np.asarray(expected, dtype='datetime64[ns]')).all():
        raise ValueError('minute timestamps leave the signed 240-bar grid')
    arrays = {c:pd.to_numeric(f[c], errors='raise').to_numpy(float).reshape(-1, 240)
              for c in ('open', 'close', 'volume', 'total_turnover')}
    volume, amount, close = arrays['volume'], arrays['total_turnover'], arrays['close']
    if not np.isfinite(volume).all() or not np.isfinite(amount).all() or (volume < 0).any() or (amount < 0).any():
        raise ValueError('unknown or negative minute turnover')
    total = amount.sum(axis=1)
    last_price = np.where(volume[:, 237] > 0, close[:, 237], close[:, 236])
    traded = volume.sum(axis=1) > 0
    good = traded & (total > 0)
    ratio = np.divide(amount[:, -1], total, out=np.full(len(codes), np.nan), where=good)
    offset = np.divide(close[:, -1], last_price, out=np.full(len(codes), np.nan),
                       where=good & (last_price > 0) & np.isfinite(last_price))
    history = pd.DataFrame(dict(date=day, code=pd.Series(codes).str[:6],
        amount=np.where(good, total, np.nan), auction_amount=np.where(good, amount[:, -1], np.nan),
        close_ratio=ratio, prev_offset=(offset-1)*10000))
    return opening.merge(history, on=['date', 'code'], how='outer', validate='one_to_one')


def stock_temporal(frame, days, variants=None):
    """History-only quantities at T consume primitives no later than T-1."""
    f = frame.set_index('date').reindex(days)
    ratio = f.close_ratio.where(~f.is_suspended.fillna(True).astype(bool))
    amount = f.amount.where(~f.is_suspended.fillna(True).astype(bool))
    auction = f.auction_amount.where(~f.is_suspended.fillna(True).astype(bool))
    offset = f.prev_offset.where(~f.is_suspended.fillna(True).astype(bool))
    formulas = {
        vid('CLOSE-CONCENTRATION', 1): lambda:ratio.shift(1),
        vid('CLOSE-CONCENTRATION', 3): lambda:history_z(ratio).shift(1),
        vid('CLOSE-CONCENTRATION', 4): lambda:auction.shift(1)/positive(amount.shift(2).rolling(20, min_periods=15).mean()),
        vid('CLOSE-CONCENTRATION', 5): lambda:ratio.shift(1)-ratio.shift(2).rolling(20, min_periods=15).median(),
        vid('CLOSE-CONCENTRATION', 6): lambda:ratio.shift(1)*np.sign(offset.shift(1)),
        vid('PREV-CLOSE', 1): lambda:offset.shift(1),
        vid('PREV-CLOSE', 3): lambda:history_z(offset).shift(1),
    }
    values = {c:fn() for c,fn in formulas.items() if variants is None or c in variants}
    return pd.DataFrame(values, index=days).replace([np.inf, -np.inf], np.nan)


def historical_groups(raw, all_days):
    """Freeze size and twenty-day comparable return before the decision day."""
    f = raw.set_index('date').reindex(all_days)
    cap = positive(f.close)*positive(f.circulation_a.ffill())
    returns = (positive(f.close)/positive(f.prev_close)).where(f.volume.gt(0))
    momentum = returns.shift(1).rolling(20, min_periods=15).apply(np.nanprod, raw=True)-1
    return pd.DataFrame(dict(cap=cap.shift(1), momentum=momentum), index=all_days)


def stock_cross(frame, variants=None):
    f = frame.copy()
    for family in ('CLOSE-CONCENTRATION', 'PREV-CLOSE'):
        if variants is not None and vid(family, 2) not in variants:
            continue
        value = f[vid(family, 1)]
        valid = value.notna() & f.industry.notna()
        count = valid.groupby([f.date, f.industry], observed=True).transform('sum')
        f[vid(family, 2)] = industry_relative(f, value).where(count.ge(6))
    return f


def market_day(frame):
    """Equal-weight breadth and frozen size/momentum groups over the PIT pool."""
    f = frame.copy()
    usable = f.early_volume.gt(0) & f.early_open.gt(0) & f.early_close.gt(0)
    f['ret'] = (f.early_close/f.early_open-1).where(usable)
    f['prior_ret'] = (f.early_close/positive(f.prev_close)-1).where(usable)
    result = {vid('BREADTH-ONESIDED', 1): np.nan, vid('BREADTH-ONESIDED', 3): np.nan,
              vid('BREADTH-SECTOR', 1): np.nan, **{vid('STYLE-ROTATION', i):np.nan for i in (1, 3, 4, 5)}}
    if len(f) and f.ret.notna().mean() >= .9:
        good = f.ret.dropna()
        result[vid('BREADTH-ONESIDED', 1)] = abs(float(np.sign(good).mean()))
        caps = f.loc[f.ret.notna() & f.cap.gt(0), ['ret', 'cap']]
        if len(caps)/len(f) >= .9:
            spread = (caps.ret.mean()-np.average(caps.ret, weights=caps.cap))*10000
            result[vid('STYLE-ROTATION', 4)] = float(spread)
            result[vid('STYLE-ROTATION', 5)] = abs(float(spread))
    if len(f) and f.prior_ret.notna().mean() >= .9:
        result[vid('BREADTH-ONESIDED', 3)] = abs(float(np.sign(f.prior_ret.dropna()).mean()))
    industries, size, momentum = [], [], []
    eligible_sector, eligible_size, eligible_momentum = 0, 0, 0
    for _, group in f.loc[f.industry.notna()].groupby('industry', sort=True, observed=True):
        if len(group) >= 5:
            eligible_sector += 1
            if group.ret.notna().mean() >= .9:
                industries.append(float(group.ret.median()))
        for column, output in (('cap', size), ('momentum', momentum)):
            fixed = group.loc[group[column].notna() & np.isfinite(group[column])]
            if column == 'cap':
                fixed = fixed.loc[fixed.cap.gt(0)]
            if len(fixed) < 10:
                continue
            if column == 'cap':
                eligible_size += 1
            else:
                eligible_momentum += 1
            fixed = fixed.sort_values([column, 'code'], kind='stable')
            n = int(np.floor(len(fixed)*.3))
            lower, upper = fixed.head(n).ret, fixed.tail(n).ret
            if n >= 3 and lower.notna().mean() >= .9 and upper.notna().mean() >= .9:
                output.append(float((lower.mean()-upper.mean())*10000) if column == 'cap'
                              else float((upper.mean()-lower.mean())*10000))
    if eligible_sector and len(industries)/eligible_sector >= .9:
        result[vid('BREADTH-SECTOR', 1)] = float(np.median(np.abs(np.asarray(industries)-np.median(industries)))*10000)
    for number, values, denominator in ((1, size, eligible_size), (3, momentum, eligible_momentum)):
        if denominator and len(values)/denominator >= .9:
            result[vid('STYLE-ROTATION', number)] = float(np.mean(values))
    result.update(date=f.date.iloc[0], pool=len(f), early_valid=int(usable.sum()),
                  eligible_industries=eligible_sector, valid_industries=len(industries))
    return result


def paired_returns(futures, spot, day):
    expected = pd.date_range(day+' 09:31', day+' 10:00', freq='min')
    arrays = []
    for frame in (futures, spot):
        f = frame.copy()
        f['timestamp'] = pd.to_datetime(f.timestamp, format='ISO8601')
        f = f.loc[f.timestamp.isin(expected)].sort_values('timestamp')
        if f.timestamp.tolist() != expected.tolist() or not f.close.gt(0).all():
            return None
        values = f.close.to_numpy(float)
        if not np.isfinite(values).all():
            return None
        arrays.append(np.log(values[1:]/values[:-1]))
    future, cash = arrays
    return np.column_stack([future[:-1], future[1:], cash[:-1], cash[1:]])


def r_squared(y, predictors):
    total = np.sum((y-y.mean())**2)
    if not total > 0:
        return np.nan
    x = np.column_stack([np.ones(len(y)), predictors])
    coefficients = np.linalg.lstsq(x, y, rcond=None)[0]
    return float(1-np.sum((y-x@coefficients)**2)/total)


def lead_values(pairs):
    f, fn, s, sn = pairs.T
    with np.errstate(invalid='ignore', divide='ignore'):
        correlation = np.corrcoef(f, sn)[0, 1]-np.corrcoef(s, fn)[0, 1]
    cash_increment = r_squared(sn, np.column_stack([s, f]))-r_squared(sn, s)
    future_increment = r_squared(fn, np.column_stack([f, s]))-r_squared(fn, f)
    return float(correlation), float(cash_increment-future_increment)


def futures_history(pairs_by_day, days):
    result = pd.DataFrame({'date': days})
    for symbol, first in (('IC', 1), ('IM', 4)):
        corr, regression = [], []
        for i, _ in enumerate(days):
            valid = [pairs_by_day[d][symbol] for d in days[max(0, i-20):i]
                     if pairs_by_day[d][symbol] is not None]
            a, b = lead_values(np.concatenate(valid)) if len(valid) >= 15 else (np.nan, np.nan)
            corr.append(a)
            regression.append(b)
        result[vid('FUTLEAD-DOMINANCE', first)] = corr
        result[vid('FUTLEAD-DOMINANCE', first+1)] = history_z(pd.Series(corr))
        result[vid('FUTLEAD-DOMINANCE', first+2)] = regression
    return result


def market_history(frame):
    f = frame.sort_values('date').reset_index(drop=True).copy()
    for family in ('BREADTH-ONESIDED', 'BREADTH-SECTOR', 'STYLE-ROTATION'):
        f[vid(family, 2)] = history_z(f[vid(family, 1)])
    return f
