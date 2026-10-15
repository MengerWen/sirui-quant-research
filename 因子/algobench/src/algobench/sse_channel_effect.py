"""Descriptive channel comparison and causal optional load normalization."""
from __future__ import annotations
from dataclasses import dataclass
import re
import numpy as np
import pandas as pd

KAPPA_POLICY='sse-equity-causal-channel-load-20d-v1'


@dataclass(frozen=True)
class SSEEventDistanceOption:
    day: str
    channel_no: int
    kappa: float
    history_dates: tuple[str,...]
    source_sha256: str
    policy: str=KAPPA_POLICY

    def __post_init__(self):
        if self.policy!=KAPPA_POLICY or self.channel_no not in range(1,7) or not np.isfinite(self.kappa) or self.kappa<=0:
            raise ValueError('invalid causal SSE event-distance option')
        if not self.history_dates or tuple(sorted(set(self.history_dates)))!=self.history_dates or any(d>=self.day for d in self.history_dates):
            raise ValueError('causal SSE event-distance option requires unique previous dates')
        if not re.fullmatch('[0-9a-f]{64}',self.source_sha256):raise ValueError('causal kappa requires source SHA-256')

    @classmethod
    def from_history(cls,counts,day,channel_no,calendar,source_sha256):
        if not re.fullmatch('[0-9a-f]{64}',source_sha256):raise ValueError('causal kappa requires source SHA-256')
        if calendar!=sorted(set(calendar)):raise ValueError('causal kappa requires unique chronological trading calendar')
        if channel_no not in range(1,7):raise ValueError('causal kappa requires an SSE channel in 1..6')
        counts=counts.copy()
        counts['date']=pd.to_datetime(counts.date,errors='raise').dt.strftime('%Y-%m-%d')
        values,dates=causal_kappa(counts,day,calendar)
        value=values[channel_no]
        if not np.isfinite(value):raise ValueError('causal kappa has no usable previous trading-day history')
        return cls(day,channel_no,value,tuple(sorted(dates)),source_sha256)

    @property
    def identity(self):
        return dict(policy=self.policy,date=self.day,channel_no=self.channel_no,kappa=self.kappa,
            history_dates=list(self.history_dates),source_sha256=self.source_sha256,
            distance='kappa * max(abs(delta_Q_equity)-1,0)',clock='sse-reconstructed-seq-equity-v1')

    def distance(self,left,right):
        return corrected_event_distance(left,right,self.kappa)


def causal_kappa(counts,day,calendar,window=20):
    """Use available observations only among the previous trading days."""
    if counts.duplicated(['date','channel_no']).any() or not counts.channel_no.isin(range(1,7)).all():
        raise ValueError('causal kappa requires unique date/channel rows in channels 1..6')
    pos=calendar.index(day);prior=calendar[max(0,pos-window):pos]
    f=counts.loc[counts.date.isin(prior)].copy()
    complete=f.groupby('date').channel_no.nunique().eq(6)
    dates=complete[complete].index.tolist();f=f.loc[f.date.isin(dates)]
    if not dates:return {ch:np.nan for ch in range(1,7)},dates
    n=pd.to_numeric(f.reconstructed_window_messages,errors='coerce')
    if not np.isfinite(n).all() or (n<=0).any():return {ch:np.nan for ch in range(1,7)},dates
    means=f.assign(n=n).groupby('channel_no').n.mean()
    return {ch:float(means.mean()/means.loc[ch]) for ch in range(1,7)},dates


def adopt_kappa(sse_spread,szse_spread,corrected_spread):
    values=np.array([sse_spread,szse_spread,corrected_spread],dtype=float)
    return bool(np.isfinite(values).all() and sse_spread>.10 and sse_spread>2*szse_spread and corrected_spread<=szse_spread)


def corrected_event_distance(left,right,kappa=1.):
    if not np.isfinite(kappa) or kappa<=0:raise ValueError('causal kappa must be finite and positive')
    endpoints=[]
    for values in (left,right):
        values=np.asarray(values)
        if (not np.issubdtype(values.dtype,np.integer) or np.any(values<0)
                or np.any(values>np.iinfo(np.int64).max)):
            raise ValueError('event positions must be nonnegative int64 integers')
        endpoints.append(values.astype(np.int64,copy=False))
    return kappa*np.maximum(abs(endpoints[0]-endpoints[1])-1,0)


def channel_regression(panel,value='theta_events__median'):
    import statsmodels.api as sm
    f=panel.copy();median=pd.to_numeric(f[value],errors='coerce')
    f=f.loc[np.isfinite(median)&median.gt(0)&f.channel_no.notna()].copy()
    f['y']=np.log(f[value]);activity=pd.to_numeric(f.log_trades_20d,errors='coerce')
    fallback=~np.isfinite(activity)
    activity=activity.where(~fallback,np.log(pd.to_numeric(f.window_trades,errors='coerce').where(f.window_trades>0)))
    f['activity_fallback']=fallback;f['activity']=activity
    f=f.loc[np.isfinite(f.activity)&f.board_type.notna()].copy()
    if f.empty:raise ValueError('no positive stock-day channel response')
    edges=f.activity.quantile([1/3,2/3]).to_numpy()
    f['activity_tertile']=np.searchsorted(edges,f.activity,side='left').astype(str)
    f['channel']=f.channel_no.astype(int).astype(str)
    x=pd.get_dummies(f[['channel','activity_tertile','board_type']],drop_first=True,dtype=float)
    x=sm.add_constant(x,has_constant='add')
    rank=int(np.linalg.matrix_rank(x.to_numpy()))
    if rank!=x.shape[1]:raise ValueError('channel regression design not identified')
    fit=sm.OLS(f.y,x).fit(cov_type='cluster',cov_kwds=dict(groups=f.code,use_correction=True))
    channels=sorted(f.channel.unique(),key=int);base=channels[0];rows=[]
    for ch in channels:
        key='channel_'+ch
        rows.append(dict(channel_no=int(ch),coefficient=0. if ch==base else float(fit.params[key]),
            clustered_se=0. if ch==base else float(fit.bse[key]),baseline=ch==base,
            stocks=int((f.channel==ch).sum())))
    coef=[r['coefficient'] for r in rows]
    return dict(stock_days=len(f),clusters=int(f.code.nunique()),rows=rows,spread=max(coef)-min(coef),
        r_squared=float(fit.rsquared),design_rank=rank,design_columns=x.shape[1],fallback_stock_days=int(f.activity_fallback.sum()),
        activity_tertile_edges=edges.tolist(),control_boards=sorted(f.board_type.unique()),
        standard_error='OLS sandwich clustered by stock; finite-sample correction',same_day_only=True)
