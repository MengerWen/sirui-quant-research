"""Frozen daily-only candidate features; consumes offline L1 and reference frames."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .grouped_calibration_precheck import _deletion_medians


def positive(values):
    return values.where(np.isfinite(values) & values.gt(0))


def history_z(values, window=60, minimum=40):
    history = values.shift(1).rolling(window, min_periods=minimum)
    deviation = history.std(ddof=1)
    return (values-history.mean()) / deviation.where(deviation.gt(0))


def consecutive(states, maximum=10):
    out = np.zeros(len(states), float)
    run, sign, uncertain = 0, 0, True
    for i, value in enumerate(states):
        if not np.isfinite(value):
            run, sign, out[i], uncertain = 0, 0, np.nan, True
        elif value == 0:
            run, sign, uncertain = 0, 0, False
        else:
            if value == sign:run = min(run+1, maximum)
            else:
                if sign != 0:uncertain = False
                run = 1
            sign = value
            out[i] = np.nan if uncertain and run < maximum else value*run
    return pd.Series(out, index=states.index)


def stock_features(frame):
    """One stock on the complete exchange calendar; T post-open fields stay unused."""
    f = frame.copy()
    valid = f['volume'].gt(0)
    amount = positive(f['total_turnover']).where(valid)
    count = positive(f['num_trades']).where(valid)
    shares = positive(f['circulation_a'].ffill())
    turnover = positive(f['volume']/shares).where(valid)
    grain = amount/count
    returns = (positive(f['close'])/positive(f['prev_close'])-1).where(valid)
    adv = amount.shift(1).rolling(20, min_periods=15).mean()
    attention = turnover.shift(1)/turnover.shift(2).rolling(20, min_periods=15).mean()
    gap = (positive(f['open'])/positive(f['prev_close'])-1)*10000
    vol = returns.shift(1).rolling(20, min_periods=15).std(ddof=1)
    path1 = returns.shift(1)
    upper, lower, close = (positive(f[c]) for c in ['limit_up','limit_down','close'])
    known = upper.gt(lower) & upper.notna() & lower.notna() & close.notna()
    state = pd.Series(np.where(np.rint(close*100).eq(np.rint(upper*100)), 1.,
                              np.where(np.rint(close*100).eq(np.rint(lower*100)), -1., 0.)), index=f.index)
    state = state.where(known & valid)
    streak_state = state.mask(f['volume'].eq(0), 0.)
    values = {
        'ACTIVITY-CAPACITY-001-01': adv,
        'ACTIVITY-CAPACITY-001-02': adv/(positive(f['close']).shift(1)*shares.shift(1)),
        'ACTIVITY-CAPACITY-001-04': history_z(np.log(positive(adv))),
        'ACTIVITY-CAPACITY-001-07': count.shift(1).rolling(20,min_periods=15).mean(),
        'ACTIVITY-ATTENTION-001-01': attention,
        'ACTIVITY-ATTENTION-001-02': turnover.shift(1),
        'ACTIVITY-ATTENTION-001-04': history_z(np.log(positive(attention))),
        'ACTIVITY-GRAIN-001-01': grain.shift(1),
        'ACTIVITY-GRAIN-001-02': history_z(np.log(positive(grain.shift(1))),20,15),
        'ACTIVITY-GRAIN-001-04': np.log(positive(grain)).diff().shift(1),
        'ACTIVITY-GRAIN-001-05': (positive(f['volume'])/count).where(valid).shift(1),
        'ACTIVITY-GRAIN-001-06': grain.shift(1).rolling(20,min_periods=15).mean(),
        'PREV-PATH-001-01': path1,
        'PREV-PATH-001-02': (1+returns).shift(1).rolling(3,min_periods=3).apply(np.prod,raw=True)-1,
        'PREV-PATH-001-03': (1+returns).shift(1).rolling(5,min_periods=5).apply(np.prod,raw=True)-1,
        'PREV-PATH-001-05': history_z(path1),
        'PREV-PATH-001-06': ((f['close']-f['low'])/(f['high']-f['low']).where(f['high'].gt(f['low']))).where(valid).shift(1),
        'PREV-LIMIT-001-01': state.shift(1),
        'PREV-LIMIT-001-02': consecutive(streak_state).shift(1),
        'GAP-STATE-001-01': gap,
        'GAP-STATE-001-03': history_z(gap),
        'VOL-STATE-001-01': vol,
        'VOL-STATE-001-03': history_z(np.log(positive(vol))),
        'VOL-STATE-001-05': ((f['high']-f['low'])/positive(f['prev_close'])).where(valid).shift(1).rolling(20,min_periods=15).mean()*10000,
    }
    return pd.DataFrame({'VAR-'+key:value for key,value in values.items()}, index=f.index).replace([np.inf,-np.inf],np.nan)


INDUSTRY_FORMS = {
    'ACTIVITY-CAPACITY-001-03': ('ACTIVITY-CAPACITY-001-01',True),
    'ACTIVITY-ATTENTION-001-03': ('ACTIVITY-ATTENTION-001-01',True),
    'ACTIVITY-GRAIN-001-03': ('ACTIVITY-GRAIN-001-01',True),
    'PREV-PATH-001-04': ('PREV-PATH-001-01',False),
    'GAP-STATE-001-02': ('GAP-STATE-001-01',False),
    'VOL-STATE-001-02': ('VOL-STATE-001-01',True),
}


def industry_relative(frame, values):
    """Exact median of visible peers, excluding the target, over both exchanges."""
    out = np.full(len(frame),np.nan)
    valid = np.isfinite(values) & frame['industry'].notna()
    selected = frame.loc[valid,['date','industry']]
    positions_in_frame=np.flatnonzero(valid.to_numpy())
    numbers=values.to_numpy()
    for positions in selected.groupby(['date','industry'],sort=False,observed=True).indices.values():
        source_positions=positions_in_frame[positions]
        order=np.argsort(numbers[source_positions],kind='stable')
        ordered=source_positions[order]
        out[ordered]=numbers[ordered]-_deletion_medians(numbers[ordered])
    return pd.Series(out,index=frame.index)


def cross_stock_features(frame, index_daily):
    f = frame.copy()
    for target,(source,logarithm) in INDUSTRY_FORMS.items():
        values=f['VAR-'+source]
        f['VAR-'+target]=industry_relative(f,np.log(positive(values)) if logarithm else values)
    market = f.groupby('date',sort=True)['VAR-GAP-STATE-001-01'].median().to_frame('VAR-MARKET-GAP-001-01')
    market['VAR-MARKET-GAP-001-02']=history_z(market['VAR-MARKET-GAP-001-01'])
    idx=index_daily.set_index('date').reindex(market.index)
    market['VAR-MARKET-GAP-001-04']=(positive(idx['open'])/positive(idx['close'].shift(1))-1)*10000
    return f,market.reset_index()


def lifecycle_grid(raw, calendar):
    """Same inclusive listing intervals as the formal pools; statuses are annotations."""
    metadata = raw[['code','listed_date','de_listed_date']].drop_duplicates()
    if metadata.groupby('code')['listed_date'].nunique().gt(1).any():
        raise ValueError('listing origin changed within candidate inputs')
    metadata=metadata.sort_values('de_listed_date').drop_duplicates('code',keep='last').set_index('code')
    pieces=[]
    for code,group in raw.groupby('code',sort=True):
        m=metadata.loc[code]
        f=group.set_index('date').reindex(calendar)
        f['code']=code
        f['listed_date']=m['listed_date']
        f['de_listed_date']=m['de_listed_date']
        active=(pd.Index(calendar) >= str(m['listed_date'])) & (
            (pd.Index(calendar) <= str(m['de_listed_date'])) if str(m['de_listed_date']) not in ('','nan','<NA>','NaT') else True)
        # SSE build_day establishes membership from that day's instrument rows.
        if code.startswith('6'):active &= pd.Index(calendar).isin(group['date'])
        f['pool']=active
        pieces.append(f.reset_index(names='date'))
    return pd.concat(pieces,ignore_index=True)
