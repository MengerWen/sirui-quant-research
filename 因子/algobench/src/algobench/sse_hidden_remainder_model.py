"""Exchange-specific rare-depth identification and visible-excess distributions."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit

FEATURES=('growth_board','log_price_tick','seconds_0_30','seconds_30_60','seconds_60_120',
          'date_trend','quarter_sine','quarter_cosine','exhausted_level')


def features(frame,level):
    dates=pd.to_datetime(frame.date)
    quarter=(dates.dt.month.to_numpy()-1)//3
    trend=(dates-pd.Timestamp('2024-01-01')).dt.days.to_numpy()/365.25
    return np.column_stack([frame.growth_board,frame.log_price_tick,frame.seconds_0_30,
                             frame.seconds_30_60,frame.seconds_60_120,trend,
                             np.sin(quarter*np.pi/2),np.cos(quarter*np.pi/2),level])


def groups(frame,level):
    price=np.rint(np.exp(frame.log_price_tick.to_numpy()))/100
    price_bin=np.searchsorted([5,10,20,50],price,side='right')
    time_bin=np.searchsorted([30,60,120],frame.seconds.to_numpy(),side='right')
    index=pd.MultiIndex.from_arrays([frame.board.astype(str),price_bin,time_bin,np.asarray(level,np.int64)])
    codes,unique=index.factorize(sort=False)
    keys=np.asarray([f'{b}|{p}|{t}|{int(l)}' for b,p,t,l in unique],object)
    return keys[codes].tolist()


def reached_levels(frame):
    columns=('market','date','code','channel_no','order_id','board','growth_board','log_price_tick',
             'seconds_0_30','seconds_30_60','seconds_60_120','seconds','executed','residual_qty',
             'exhausted','proof_qty','opposite_quantities')
    selected=frame.loc[frame.active & frame.side.eq('B') & frame.episode_complete,list(columns)].copy()
    if selected.empty:return selected
    quantities=np.asarray([(list(v)+[0]*10)[:10] for v in selected.opposite_quantities],np.int64)
    cumulative=quantities.cumsum(axis=1)
    reached=(cumulative<=selected.executed.to_numpy()[:,None]) & (quantities>0)
    row,level=np.nonzero(reached)
    virtual=selected.iloc[row].reset_index(drop=True)
    virtual['exhausted_level']=level+1
    virtual['cumulative_depth']=cumulative[row,level]
    virtual['stop']=(virtual.executed.eq(virtual.cumulative_depth)&virtual.residual_qty.eq(0)&virtual.exhausted)
    virtual['rare']=np.where(virtual.board.eq('star'),virtual.cumulative_depth.lt(200),virtual.cumulative_depth.mod(100).ne(0))
    virtual['group']=groups(virtual,level+1)
    return virtual


@dataclass
class HiddenRemainder:
    market: str
    fitting_dates: tuple[str,...]
    mean: np.ndarray
    scale: np.ndarray
    coefficient: np.ndarray
    density: dict
    excess: dict
    optimizer: dict

    def rate(self,frame,level):
        if self.optimizer.get('identified') is False:return np.full(len(frame),np.nan)
        x=(features(frame,level)-self.mean)/self.scale
        return expit(np.clip(self.coefficient[0]+np.clip(x,-8,8)@self.coefficient[1:],-40,40))

    def probability(self,frame):
        frame=frame.reset_index(drop=True)
        # NaN explicitly retains the unidentified sell-side probability.
        probability=np.full(len(frame),np.nan)
        exact=frame.proof_qty.ge(0).to_numpy() | frame.residual_qty.gt(0).to_numpy()
        probability[exact]=0
        probability[frame.proof_qty.gt(frame.executed+frame.residual_qty).to_numpy()]=1
        virtual=reached_levels(frame)
        if virtual.empty:return probability
        stop=virtual.loc[virtual.stop].copy()
        if stop.empty:return probability
        identifiers=['date','code','channel_no','order_id']
        identities=pd.MultiIndex.from_frame(frame[identifiers])
        positions=identities.get_indexer(pd.MultiIndex.from_frame(stop[identifiers]))
        if (positions<0).any():raise ValueError('hidden-remainder order identity missing')
        rate=self.rate(stop,stop.exhausted_level.to_numpy())
        unknown=~exact[positions]
        rare=stop.rare.to_numpy(bool)
        probability[positions[unknown&rare]]=1.
        codes,unique=pd.factorize(stop.group,sort=False)
        counts=[self.density.get(key,{}) for key in unique]
        stopped=np.asarray([v.get('stop',0) for v in counts],float)[codes]
        continued=np.asarray([v.get('continue',0) for v in counts],float)[codes]
        selected=unknown&~rare&(stopped>0)&np.isfinite(rate)
        p=rate[selected]/np.maximum(1-rate[selected],1e-12)*continued[selected]/stopped[selected]
        probability[positions[selected]]=np.minimum(1.,p)
        return probability

    def excess_quantile(self,frame,u):
        answer=np.full(len(frame),np.nan)
        keys=groups(frame,frame.levels.to_numpy())
        u=np.broadcast_to(np.asarray(u,float),(len(frame),))
        indices=pd.Series(np.arange(len(frame))).groupby(keys,sort=False).indices
        boards=frame.board.to_numpy()
        for key,rows in indices.items():
            item=self.excess.get(key) or self.excess.get(str(boards[rows[0]])+'|all')
            if item:
                j=np.searchsorted(item['cdf'],np.minimum(u[rows],1-1e-15),side='left')
                answer[rows]=np.asarray(item['values'])[np.minimum(j,len(item['values'])-1)]
        return answer

    def to_dict(self):
        return dict(schema='original-order-rare-depth-remainder-v1',market=self.market,
                    fitting_dates=list(self.fitting_dates),features=list(FEATURES),mean=self.mean.tolist(),
                    scale=self.scale.tolist(),coefficient=self.coefficient.tolist(),density=self.density,
                    excess=self.excess,optimizer=self.optimizer,
                    identification='buy-side rare-depth transport conditional on board, date, time, price and exhausted level; sell-side unknown')

    @property
    def parameter_hash(self):
        return hashlib.sha256(json.dumps(self.to_dict(),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

    @classmethod
    def from_dict(cls,v):
        if v['schema']!='original-order-rare-depth-remainder-v1':raise ValueError('hidden-remainder identity differs')
        return cls(v['market'],tuple(v['fitting_dates']),np.array(v['mean']),np.array(v['scale']),
                   np.array(v['coefficient']),v['density'],v['excess'],v['optimizer'])


def fit_hidden_remainder(frame,*,market,fitting_dates,max_iterations=200):
    if market not in ('XSHG','XSHE') or any(d>='2026-01-01' for d in fitting_dates):raise ValueError('one exchange and training dates required')
    if set(frame.market.unique())!={market} or set(frame.date.unique())-set(fitting_dates):raise ValueError('foreign exchange or holdout rows')
    virtual=reached_levels(frame)
    rare=virtual.loc[virtual.rare].copy()
    identified=not rare.empty and rare.stop.nunique()==2
    x=features(rare,rare.exhausted_level.to_numpy());y=rare.stop.to_numpy(float)
    mean=x.mean(0) if len(x) else np.zeros(len(FEATURES))
    scale=x.std(0) if len(x) else np.ones(len(FEATURES));scale=np.where(scale>1e-12,scale,1)
    design=np.column_stack([np.ones(len(x)),np.clip((x-mean)/scale,-8,8)])
    def objective(beta):
        eta=design@beta
        return float(np.mean(np.logaddexp(0,eta)-y*eta)),design.T@(expit(eta)-y)/len(y)
    initial=np.zeros(design.shape[1])
    if identified:
        initial[0]=np.log(y.mean()/(1-y.mean()))
        result=minimize(objective,initial,jac=True,method='L-BFGS-B',bounds=[(-20,20)]*len(initial),
                        options=dict(maxiter=max_iterations,gtol=1e-7,ftol=1e-10))
    else:
        from types import SimpleNamespace
        result=SimpleNamespace(success=True,message='rare-depth rate unidentified; probability intervals retained',
                               nit=0,fun=None,jac=np.zeros_like(initial),x=initial)
    density={}
    for key,part in virtual.loc[~virtual.rare].groupby('group',sort=True):
        density[key]=dict(stop=int(part.stop.sum()),continue_=int((~part.stop).sum()))
        density[key]['continue']=density[key].pop('continue_')
    visible=virtual.loc[~virtual.stop & virtual.proof_qty.gt(virtual.cumulative_depth)].copy()
    visible['excess']=visible.proof_qty-visible.cumulative_depth
    excess={}
    items=list(visible.groupby('group',sort=True))+[(b+'|all',p) for b,p in visible.groupby('board',sort=True)]
    for key,part in items:
        counts=part.excess.value_counts().sort_index()
        # A bounded empirical discrete CDF retains its original integer support.
        values=counts.index.to_numpy(np.int64);cdf=counts.cumsum().to_numpy()/counts.sum()
        if len(values)>4096:
            chosen=np.unique(np.searchsorted(cdf,np.linspace(0,1,4096),side='left').clip(0,len(values)-1))
            values,cdf=values[chosen],cdf[chosen];cdf[-1]=1
        excess[key]=dict(values=values.tolist(),cdf=cdf.tolist(),rows=len(part))
    optimizer=dict(success=bool(result.success),message=str(result.message),iterations=int(result.nit),
                   loss=float(result.fun) if result.fun is not None else None,identified=identified,
                   fit_status='fitted' if identified else 'unidentified',rare_rows=len(rare),rare_stops=int(rare.stop.sum()),
                   visible_excess_rows=len(visible),gradient_max=float(np.max(np.abs(result.jac))),
                   coefficient_bounds=[-20,20],feature_bounds=[-8,8])
    return HiddenRemainder(market,tuple(fitting_dates),mean,scale,result.x,density,excess,optimizer)
