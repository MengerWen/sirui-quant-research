"""Batch 3b numerical contracts on signed ETF, stock-minute and weight inputs."""
from __future__ import annotations

import numpy as np
import pandas as pd

import check_factor_candidates_batch3b
from algobench.factor_candidates_batch1a import history_z, industry_relative, positive


def trade_flows(frame, day, etfs):
    """One native trade identity; classification coverage uses exact milli-yuan amounts."""
    f = frame.loc[frame.code.isin(etfs)].copy()
    times = pd.to_datetime(f.data_time, format='ISO8601', errors='raise')
    f = f.loc[times.ge(day+' 09:30:00') & times.lt(day+' 09:35:00')].copy()
    identity = ['code', 'channel_no', 'seq']
    payload = identity+['data_time', 'price', 'qty', 'side']
    f = f.drop_duplicates(payload)
    if f.duplicated(identity).any():
        raise ValueError('conflicting native ETF trade identity')
    price = pd.to_numeric(f.price, errors='raise').to_numpy(float)
    quantity_values = pd.to_numeric(f.qty, errors='raise')
    quantity = quantity_values.to_numpy(float)
    ticks = np.rint(price*1000)
    if (not np.isfinite(price).all() or not np.isfinite(quantity).all()
            or (price <= 0).any() or (quantity <= 0).any()
            or not np.equal(quantity, np.floor(quantity)).all()
            or not np.equal(ticks/1000, price).all()):
        raise ValueError('ETF trade price, quantity or 0.001-yuan tick contract differs')
    amounts = np.asarray([int(p)*int(q) for p, q in zip(ticks, quantity_values)], dtype=object)
    known = f.side.isin(['B', 'S']).to_numpy()
    sign = f.side.map({'B': 1, 'S': -1}).fillna(0).to_numpy(int)
    f['amount_ticks'], f['known_ticks'], f['net_ticks'] = amounts, np.where(known, amounts, 0), amounts*sign
    grouped = f.groupby('code', sort=False).agg(total=('amount_ticks', 'sum'), known=('known_ticks', 'sum'),
                                               net=('net_ticks', 'sum'), rows=('code', 'size'))
    result = pd.DataFrame(index=pd.Index(etfs, name='etf'),
                          columns=['net_flow', 'total_amount', 'classified_fraction', 'rows'], dtype=float)
    result['rows'] = 0
    for code, row in grouped.iterrows():
        total, classified = int(row.total), int(row.known)
        result.loc[code, 'rows'] = int(row.rows)
        result.loc[code, 'total_amount'] = total/1000
        result.loc[code, 'classified_fraction'] = classified/total
        if 20*classified >= 19*total:
            result.loc[code, 'net_flow'] = int(row.net)/1000
    return result


def lagged_weights(snapshots, day, etfs):
    cutoff = (pd.Period(day, freq='M')-2).end_time.date().isoformat()
    f = snapshots.loc[snapshots.date.le(cutoff) & snapshots.etf.isin(etfs)].copy()
    latest = f.groupby('etf').date.max()
    if set(latest.index) != set(etfs):
        return None
    f = f.loc[f.date.eq(f.etf.map(latest))]
    if f.duplicated(['etf', 'code']).any() or not np.isfinite(f.weight).all() or f.weight.lt(0).any():
        raise ValueError('invalid or duplicate index weights')
    if f.groupby('etf').weight.sum().le(0).any():
        return None
    return f[['etf', 'code', 'weight']].reset_index(drop=True)


def mapped_pressure(flows, weights, codes, adv):
    result = pd.Series(np.nan, index=pd.Index(codes, name='code'), dtype=float)
    if weights is None or set(weights.etf) != set(flows.index):
        return result
    matrix = weights.pivot(index='code', columns='etf', values='weight').reindex(index=codes, columns=flows.index).fillna(0)
    member = matrix.gt(0).any(axis=1)
    missing = matrix.loc[:, flows.isna()].gt(0).any(axis=1)
    amount = matrix.dot(flows.fillna(0))
    result = (amount/positive(adv.reindex(codes))).where(~missing)
    result.loc[~member] = 0
    return result


def pressure_industry(frame, values):
    valid = values.notna() & frame.industry.notna()
    count = valid.groupby([frame.date, frame.industry], observed=True).transform('sum')
    return industry_relative(frame, values).where(count.ge(6))


def minute_primitives(frame, day):
    """Only 09:31–09:35 labels enter endpoint returns and ETF selection turnover."""
    expected = pd.date_range(day+' 09:31', day+' 09:35', freq='min')
    stamps = pd.to_datetime(frame.timestamp, format='ISO8601', errors='raise')
    f = frame.loc[stamps.isin(expected)].copy()
    f['timestamp'] = stamps.loc[f.index]
    f['code'] = f.rq_code.astype('string').str[:6]
    if f.duplicated(['code', 'timestamp']).any():
        raise ValueError('duplicate early minute identity')
    for column in ('close', 'volume', 'total_turnover'):
        f[column] = pd.to_numeric(f[column], errors='raise').astype(float)
    endpoints = f.loc[f.timestamp.isin([expected[0], expected[-1]])]
    closes = endpoints.pivot(index='code', columns='timestamp', values='close').reindex(columns=[expected[0], expected[-1]])
    volume = endpoints.pivot(index='code', columns='timestamp', values='volume').reindex(columns=closes.columns)
    valid = ((closes.notna() & closes.gt(0) & np.isfinite(closes)).fillna(False).all(axis=1)
             & (volume.notna() & volume.gt(0) & np.isfinite(volume)).fillna(False).all(axis=1))
    returns = (closes.iloc[:, 1]/closes.iloc[:, 0]-1).where(valid)
    groups = f.groupby('code', sort=False)
    count = groups.size()
    finite = f.total_turnover.ge(0) & np.isfinite(f.total_turnover)
    amount = f.total_turnover.where(finite).groupby(f.code).sum(min_count=5).where(count.eq(5))
    return pd.DataFrame(dict(ret=returns, early_amount=amount))


def etf_lead(returns, weights, etfs):
    result = pd.DataFrame(index=pd.Index(etfs, name='etf'), columns=['lead_bp', 'coverage'], dtype=float)
    if weights is None:
        return result
    for etf in etfs:
        members = weights.loc[weights.etf.eq(etf)].set_index('code').weight
        full = float(members.sum())
        if full <= 0:
            continue
        basket_returns = returns.reindex(members.index)
        valid = basket_returns.notna() & np.isfinite(basket_returns)
        covered = float(members.loc[valid].sum())
        result.loc[etf, 'coverage'] = covered/full
        if covered/full >= .95 and np.isfinite(returns.get(etf, np.nan)):
            result.loc[etf, 'lead_bp'] = 10000*(returns[etf]-np.average(basket_returns.loc[valid], weights=members.loc[valid]))
    return result


def historical_etf_turnover(amount, calendar):
    return amount.reindex(calendar).rolling(20, min_periods=15).mean().shift(1)


def choose_etf(weights, turnover, codes):
    result = pd.Series(pd.NA, index=pd.Index(codes, name='code'), dtype='string')
    if weights is None:
        return result
    choices = weights.loc[weights.weight.gt(0), ['code', 'etf']].copy()
    choices['turnover'] = choices.etf.map(turnover)
    choices = choices.loc[choices.turnover.notna() & np.isfinite(choices.turnover)]
    choices = choices.sort_values(['code', 'turnover', 'etf'], ascending=[True, False, True], kind='stable').drop_duplicates('code')
    mapping = choices.set_index('code').etf
    return result.index.to_series().map(mapping).astype('string')


def lead_histories(delta, calendar):
    raw = delta.reindex(calendar)
    return {'raw': raw, 'ts_zscore_own_history': raw.apply(history_z), 'change_vs_prev_day': raw-raw.shift(1)}


def selected_lead_values(selected, history, day):
    return pd.DataFrame({form: selected.map(values.loc[day]) for form, values in history.items()}, index=selected.index)


def pressure_panel(primitives, snapshots, raw, days, pool, etfs):
    """Assemble the frozen three PRESSURE forms on the complete PIT calendar."""
    amount = raw.pivot(index='date', columns='code', values='total_turnover').reindex(days)
    volume = raw.pivot(index='date', columns='code', values='volume').reindex_like(amount)
    adv = positive(amount).where(volume.gt(0)).shift(1).rolling(20, min_periods=15).mean()
    flows = primitives.pivot(index='date', columns='etf', values='net_flow').reindex(index=days, columns=etfs)
    result = pool[['date', 'code', 'market', 'industry']].copy().reset_index(drop=True)
    values = pd.Series(np.nan, index=result.index)
    for day, positions in result.groupby('date', sort=False).groups.items():
        codes = result.loc[positions, 'code'].tolist()
        weights = lagged_weights(snapshots, day, etfs)
        current = mapped_pressure(flows.loc[day], weights, codes, adv.loc[day])
        values.loc[positions] = current.reindex(codes).to_numpy()
    result['VAR-ETF-PRESSURE-001-01'] = values
    result['VAR-ETF-PRESSURE-001-02'] = pressure_industry(result, values)
    wide = result.pivot(index='date', columns='code', values='VAR-ETF-PRESSURE-001-01').reindex(days)
    z = history_z(wide)
    lookup = pd.MultiIndex.from_frame(result[['date', 'code']])
    result['VAR-ETF-PRESSURE-001-03'] = z.stack(future_stack=True).reindex(lookup).to_numpy()
    return result


def lead_panel(stock_primitives, etf_primitives, snapshots, days, pool, etfs):
    """Compute each ETF history before mapping the current selected ETF to a stock."""
    amount = etf_primitives.pivot(index='date', columns='code', values='early_amount').reindex(columns=etfs)
    turnover = historical_etf_turnover(amount, days)
    delta = pd.DataFrame(np.nan, index=days, columns=etfs)
    selected_parts = []
    by_stock = {d: g.set_index('code').ret for d, g in stock_primitives.groupby('date', sort=False)}
    by_etf = {d: g.set_index('code').ret for d, g in etf_primitives.groupby('date', sort=False)}
    for day, group in pool.groupby('date', sort=False):
        weights = lagged_weights(snapshots, day, etfs)
        returns = pd.concat([by_stock.get(day, pd.Series(dtype=float)), by_etf.get(day, pd.Series(dtype=float))])
        if returns.index.has_duplicates:
            raise ValueError('ETF and stock endpoint identities overlap')
        delta.loc[day] = etf_lead(returns, weights, etfs).lead_bp.reindex(etfs)
        selected = choose_etf(weights, turnover.loc[day], group.code.tolist())
        selected_parts.append(pd.DataFrame(dict(date=day, code=selected.index, selected_etf=selected.to_numpy())))
    selection = pd.concat(selected_parts, ignore_index=True)
    history = lead_histories(delta, days)
    values = []
    names = dict(raw='VAR-ETF-LEAD-001-01', ts_zscore_own_history='VAR-ETF-LEAD-001-02',
                 change_vs_prev_day='VAR-ETF-LEAD-001-03')
    for day, group in selection.groupby('date', sort=False):
        selected = group.set_index('code').selected_etf
        mapped = selected_lead_values(selected, history, day).rename(columns=names)
        mapped['date'], mapped['code'] = day, mapped.index
        values.append(mapped.reset_index(drop=True))
    result = pool[['date', 'code', 'market']].merge(pd.concat(values, ignore_index=True),
        on=['date', 'code'], how='left', validate='one_to_one')
    return result, selection, delta
