"""Calendar-causal calculations for the sixteen frozen six-input candidates."""
from __future__ import annotations

import numpy as np
import pandas as pd

from project_factor_candidates_batch1b import FACTORS
from algobench.factor_candidates_batch1a import history_z, consecutive, industry_relative


def vid(family, number):
    return f'VAR-{family}-{number:02d}'


def stock_history(frame, calendar):
    f=frame.set_index('date').reindex(calendar)
    valid=f.pool.fillna(False).astype(bool) & ~f.is_suspended.fillna(True).astype(bool)
    values={}
    for name,first in [('flow54',0),('flow133',4),('withdrawal',2)]:
        buy=pd.to_numeric(f[FACTORS[first]],errors='coerce')
        sell=pd.to_numeric(f[FACTORS[first+1]],errors='coerce')
        pair=np.isfinite(buy) & np.isfinite(sell) & valid
        values[name]=((buy+sell)/2 if name=='withdrawal' else buy-sell).where(pair)
    flow=values['flow54']
    average=flow.shift(1).rolling(5,min_periods=5).mean()
    # A known absent observation interrupts the run; the left calendar edge is censored.
    states=np.sign(flow)
    streak=consecutive(states.fillna(0.),maximum=5).where(flow.notna()).shift(1)
    withdrawal=values['withdrawal']
    observed=withdrawal.dropna()
    threshold=observed.shift(1).rolling(20,min_periods=10).quantile(.9,interpolation='linear').reindex(calendar)
    valid_history_z=history_z(observed).reindex(calendar)
    opportunities=f.pool.fillna(False).astype(int).cumsum().shift(1,fill_value=0)
    out=pd.DataFrame(dict(date=calendar,code=str(frame.code.iloc[0]),
        current54=flow.to_numpy(),current133=values['flow133'].to_numpy(),
        withdrawal_exceeds=(withdrawal>threshold).astype(float).where(withdrawal.notna() & threshold.notna()).to_numpy(),
        withdrawal_z=valid_history_z.to_numpy(),
        opportunity_history=opportunities.to_numpy(),
        streak_structural=(streak.isna() & (opportunities.eq(0) | flow.shift(1).notna())).to_numpy()))
    for number,value in [(1,average),(2,streak),(5,history_z(average))]:
        out[vid('EXEC-CROSSDAY-001',number)]=value.to_numpy()
    return out


def finite_mean(values):
    f=values.loc[np.isfinite(values)]
    return float(f.mean()) if len(f) else np.nan


def market_day(frame):
    x=frame.current54.loc[np.isfinite(frame.current54)]
    y=frame.current133.loc[np.isfinite(frame.current133)]
    magnitude=x.abs()
    total=float(magnitude.sum())
    return dict(date=str(frame.date.iloc[0]),
        **{vid('CROWD-COMMONFLOW-001',1):finite_mean(x),
           vid('CROWD-COMMONFLOW-001',2):finite_mean(y),
           vid('CROWD-COMMONFLOW-001',3):float(np.sign(x).mean()) if len(x) else np.nan,
           vid('CROWD-SYNC-001',2):len(x)*float((magnitude*magnitude).sum())/total**2 if len(x) and total>0 else np.nan,
           vid('CROWD-WITHDRAWAL-001',1):finite_mean(frame.withdrawal_exceeds),
           vid('CROWD-WITHDRAWAL-001',2):finite_mean(frame.withdrawal_z)},
        flow54_valid=len(x),flow133_valid=len(y),eligible_rows=len(frame),
        withdrawal_threshold_valid=int(frame.withdrawal_exceeds.notna().sum()),
        withdrawal_z_valid=int(frame.withdrawal_z.notna().sum()))


def market_history(frame, calendar):
    f=frame.set_index('date').reindex(calendar)
    for target,source in [(vid('CROWD-COMMONFLOW-001',4),vid('CROWD-COMMONFLOW-001',1)),
                          (vid('CROWD-COMMONFLOW-001',6),vid('CROWD-COMMONFLOW-001',2)),
                          (vid('CROWD-COMMONFLOW-001',8),vid('CROWD-COMMONFLOW-001',3)),
                          (vid('CROWD-SYNC-001',5),vid('CROWD-SYNC-001',2))]:
        f[target]=history_z(f[source])
    return f.reset_index(names='date')


def industry_main(frame):
    """Visible same-industry peers excluding self, minus visible outside-industry peers."""
    f=frame
    valid=np.isfinite(f.current54) & f.industry.notna()
    value=f.current54.where(valid)
    keys=[f.date,f.industry]
    group_sum=value.groupby(keys,dropna=False).transform('sum')
    group_n=valid.groupby(keys,dropna=False).transform('sum')
    all_sum=value.groupby(f.date).transform('sum')
    all_n=valid.groupby(f.date).transform('sum')
    peers=group_n-valid.astype(int)
    outside=all_n-group_n
    result=(group_sum-value.fillna(0.))/peers.where(peers>0)-(all_sum-group_sum)/outside.where(outside>0)
    return result.where(f.industry.notna() & peers.ge(5) & outside.gt(0))


def crossday_industry(frame):
    return industry_relative(frame,frame[vid('EXEC-CROSSDAY-001',1)])


def industry_history(frame, calendar):
    f=frame.set_index('date').reindex(calendar)
    return history_z(f[vid('INDUSTRY-ALGOFLOW-001',1)])


def stock_cross(frame):
    out=frame.copy()
    out[vid('EXEC-CROSSDAY-001',4)]=crossday_industry(frame)
    out[vid('INDUSTRY-ALGOFLOW-001',1)]=industry_main(frame)
    return out


def industry_coverage(frame):
    f=frame[['date','industry']].copy();f['valid']=np.isfinite(frame.current54)
    result=f.groupby(['date','industry'],dropna=False,sort=True).agg(
        industry_members=('valid','size'),industry_valid_f54=('valid','sum')).reset_index()
    known=f.industry.notna() & f.valid
    all_known=known.groupby(f.date).sum()
    result['outside_valid_f54']=result.date.map(all_known)-result.industry_valid_f54
    result.loc[result.industry.isna(),'outside_valid_f54']=np.nan
    result['industry_known']=result.industry.notna()
    return result
