"""Discrete per-tick stopping hazards with interval-censored likelihood."""
from __future__ import annotations
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

DEFAULT_KNOTS=(0,1,2,3,5,10,20,50,100,200,500,1000,5000)


@dataclass
class TickHazard:
    knots: tuple[int,...]
    intercept: np.ndarray
    coefficient: np.ndarray
    feature_names: tuple[str,...]
    feature_mean: np.ndarray
    feature_scale: np.ndarray
    market: str
    fitting_dates: tuple[str,...]
    optimizer: dict

    def standardize(self,x):
        x=np.asarray(x,dtype=float)
        if x.ndim!=2 or x.shape[1]!=len(self.coefficient) or not np.isfinite(x).all():
            raise ValueError('invalid hazard design matrix')
        return np.clip((x-self.feature_mean)/self.feature_scale,-8,8)

    def eta(self,x):
        return np.clip(self.standardize(x)@self.coefficient[:,None]+self.intercept[None,:],-40,40)

    def log_survival(self,k,x):
        eta=self.eta(x)
        return np.sum(exposure(k,self.knots)*(-np.logaddexp(0,eta)),axis=1)

    def interval_log_probability(self,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        continued=-np.logaddexp(0,self.eta(x))
        a=np.sum(exposure(lower,self.knots)*continued,axis=1)
        delta=np.sum((exposure(upper+1,self.knots)-exposure(lower,self.knots))*continued,axis=1)
        return a+np.log(-np.expm1(delta))

    def prepare(self,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        return PreparedTickHazard(lower,upper,self.knots,-np.logaddexp(0,self.eta(x)))

    def conditional_quantile(self,u,lower,upper,x):
        return self.prepare(lower,upper,x).quantile(u)

    def sample(self,lower,upper,x,*,seed,m=20):
        lower,upper=validate_intervals(lower,upper)
        rng=np.random.default_rng(seed)
        prepared=self.prepare(lower,upper,x)
        return np.stack([prepared.quantile(rng.random(len(lower))) for _ in range(m)],axis=1)

    def conditional_mode(self,lower,upper,x):
        return self.prepare(lower,upper,x).mode()

    def to_dict(self):
        value=dict(schema='original-order-censored-tick-hazard-v1',knots=list(self.knots),
                   intercept=self.intercept.tolist(),coefficient=self.coefficient.tolist(),
                   feature_names=list(self.feature_names),feature_mean=self.feature_mean.tolist(),
                   feature_scale=self.feature_scale.tolist(),market=self.market,
                   fitting_dates=list(self.fitting_dates),optimizer=self.optimizer)
        return value

    @property
    def parameter_hash(self):
        return hashlib.sha256(json.dumps(self.to_dict(),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

    @classmethod
    def from_dict(cls,value):
        if value['schema']!='original-order-censored-tick-hazard-v1':raise ValueError('hazard identity differs')
        return cls(tuple(value['knots']),np.array(value['intercept']),np.array(value['coefficient']),
                   tuple(value['feature_names']),np.array(value['feature_mean']),np.array(value['feature_scale']),
                   value['market'],tuple(value['fitting_dates']),value['optimizer'])


def validate_intervals(lower,upper):
    lower,upper=np.asarray(lower,np.int64),np.asarray(upper,np.int64)
    if lower.ndim!=1 or lower.shape!=upper.shape or ((lower<0)|(upper<lower)).any():
        raise ValueError('invalid finite tick intervals')
    return lower,upper


def exposure(k,knots):
    """Number of opportunities strictly before k in each hazard band."""
    k=np.asarray(k,np.int64)
    start=np.asarray(knots,np.int64)
    widths=np.diff(np.r_[start,np.iinfo(np.int64).max//4])
    return np.minimum(np.maximum(k[:,None]-start[None,:],0),widths[None,:])


def likelihood_gradient(parameter,x,lower,upper,knots,weight=None):
    lower,upper=validate_intervals(lower,upper)
    bands=len(knots)
    raw_eta=parameter[:bands][None,:]+x@parameter[bands:,None]
    eta=np.clip(raw_eta,-40,40)
    hazard=expit(eta)
    log_continue=-np.logaddexp(0,eta)
    n_lower,n_upper=exposure(lower,knots),exposure(upper+1,knots)
    a=np.sum(n_lower*log_continue,axis=1)
    difference=np.sum((n_upper-n_lower)*log_continue,axis=1)
    log_probability=a+np.log(-np.expm1(difference))
    ratio=np.exp(difference)/(-np.expm1(difference))
    gradient_eta=-n_lower*hazard+ratio[:,None]*(n_upper-n_lower)*hazard
    gradient_eta*=((raw_eta>-40)&(raw_eta<40))
    weights=np.ones(len(x)) if weight is None else np.asarray(weight,float)
    if weights.shape!=(len(x),) or not np.isfinite(weights).all() or (weights<=0).any():
        raise ValueError('invalid likelihood weights')
    gradient_eta*=weights[:,None]
    gradient=np.r_[gradient_eta.sum(axis=0),x.T@gradient_eta.sum(axis=1)]
    return -float(np.sum(weights*log_probability)),-gradient


@dataclass
class PreparedTickHazard:
    """复用同一批订单的概率状态，保留逐 tick 搜索及其舍入边界。"""
    lower: np.ndarray
    upper: np.ndarray
    knots: tuple[int,...]
    continued: np.ndarray
    reference_knots: tuple[int,...] | None = None
    reference_continued: np.ndarray | None = None
    cut: np.ndarray | None = None

    def __post_init__(self):
        self.base=exposure(self.lower if self.cut is None else np.minimum(self.lower,self.cut),self.knots)
        if self.reference_knots is not None:
            self.reference_base=exposure(np.maximum(self.lower,self.cut),self.reference_knots)

    def from_lower(self,upper):
        if self.reference_knots is None:
            return np.sum((exposure(upper,self.knots)-self.base)*self.continued,axis=1)
        return np.sum((exposure(np.minimum(upper,self.cut),self.knots)-self.base)*self.continued,axis=1)+np.sum(
            (exposure(np.maximum(upper,self.cut),self.reference_knots)-self.reference_base)*self.reference_continued,axis=1)

    def relative(self,lower,upper):
        if self.reference_knots is None:
            return np.sum((exposure(upper,self.knots)-exposure(lower,self.knots))*self.continued,axis=1)
        return np.sum((exposure(np.minimum(upper,self.cut),self.knots)-exposure(np.minimum(lower,self.cut),self.knots))*self.continued,axis=1)+np.sum(
            (exposure(np.maximum(upper,self.cut),self.reference_knots)-exposure(np.maximum(lower,self.cut),self.reference_knots))*self.reference_continued,axis=1)

    def log_survival(self,k):
        if self.reference_knots is None:
            return np.sum(exposure(k,self.knots)*self.continued,axis=1)
        return np.sum(exposure(np.minimum(k,self.cut),self.knots)*self.continued,axis=1)+np.sum(
            (exposure(np.maximum(k,self.cut),self.reference_knots)-exposure(self.cut,self.reference_knots))*self.reference_continued,axis=1)

    def interval_log_probability(self,lower,upper):
        return self.log_survival(lower)+np.log(-np.expm1(self.relative(lower,upper+1)))

    def quantile(self,u):
        lower,upper=self.lower,self.upper
        u=np.broadcast_to(np.asarray(u,float),lower.shape)
        if not np.isfinite(u).all() or ((u<0)|(u>1)).any():raise ValueError('invalid quantile')
        target=np.log1p(np.minimum(u,1-1e-15)*np.expm1(self.from_lower(upper+1)))
        left,right=lower.copy(),upper.copy()
        while np.any(left<right):
            middle=(left+right)//2;relative=self.from_lower(middle+1)
            reached=relative<=target+8*np.finfo(float).eps*np.maximum(np.abs(relative),np.abs(target))
            right=np.where(reached,middle,right);left=np.where(reached,left,middle+1)
        return np.where(u==0,lower,np.where(u==1,upper,left))

    def mode(self):
        lower,upper=self.lower,self.upper
        best=lower.copy();score=self.interval_log_probability(best,best)
        candidates=list(self.knots)
        if self.reference_knots is not None:
            candidates=[self.cut,*sorted(set(self.knots)|set(self.reference_knots))]
        for candidate in candidates:
            candidate=np.minimum(np.maximum(candidate,lower),upper)
            value=self.interval_log_probability(candidate,candidate)
            better=value>score;best=np.where(better,candidate,best);score=np.maximum(score,value)
        return best


def fit_tick_hazard(x,lower,upper,*,feature_names,market,fitting_dates,
                    knots=DEFAULT_KNOTS,weight=None,max_iterations=200,batch_rows=65536,
                    support_lower=None,support_upper=None,workers=1):
    lower,upper=validate_intervals(lower,upper)
    x=np.asarray(x,float)
    if x.ndim!=2 or x.shape!=(len(lower),len(feature_names)) or not np.isfinite(x).all():
        raise ValueError('invalid fitting matrix')
    if market not in ('XSHG','XSHE') or any(d>='2026-01-01' for d in fitting_dates):
        raise ValueError('model must have one exchange and training-only dates')
    if len(lower)==0:raise ValueError('no identifiable limit observations')
    if not 1<=workers<=16 or batch_rows<1:raise ValueError('invalid fitting resource budget')
    conditional=support_lower is not None or support_upper is not None
    if conditional:
        support_lower,support_upper=validate_intervals(support_lower,support_upper)
        if support_lower.shape!=lower.shape or ((lower<support_lower)|(upper>support_upper)).any():
            raise ValueError('observation lies outside accepted-order support')
    mean,scale=x.mean(axis=0),x.std(axis=0)
    scale=np.where(scale>1e-12,scale,1)
    design=np.clip((x-mean)/scale,-8,8)
    weights=np.ones(len(x)) if weight is None else np.asarray(weight,float)
    initial=np.r_[np.full(len(knots),-2.),np.zeros(x.shape[1])]
    weight_sum=weights.sum()
    def batch(parameter,start):
            sl=slice(start,min(start+batch_rows,len(x)))
            loss,grad=likelihood_gradient(parameter,design[sl],lower[sl],upper[sl],knots,weights[sl])
            if conditional:
                normalization,normalization_grad=likelihood_gradient(parameter,design[sl],support_lower[sl],support_upper[sl],knots,weights[sl])
                loss-=normalization;grad-=normalization_grad
            return loss,grad
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def objective(parameter):
            starts=range(0,len(x),batch_rows)
            results=(batch(parameter,s) for s in starts) if workers==1 else pool.map(lambda s:batch(parameter,s),starts)
            total,gradient=0.,np.zeros_like(parameter)
            for loss,grad in results:total+=loss;gradient+=grad
            return total/weight_sum,gradient/weight_sum
        result=minimize(objective,initial,jac=True,method='L-BFGS-B',bounds=[(-20,20)]*len(initial),
                        options=dict(maxiter=max_iterations,ftol=1e-10,gtol=1e-7))
    optimizer=dict(success=bool(result.success),message=str(result.message),iterations=int(result.nit),
                   loss=float(result.fun),rows=len(x),exact_rows=int((lower==upper).sum()),
                   gradient_max=float(np.max(np.abs(result.jac))),bounds=[-20,20],
                   standardized_feature_bounds=[-8,8],hazard_logit_bounds=[-40,40],conditional_entry_support=conditional,
                   exact_stops_by_band=np.bincount(np.searchsorted(knots,lower[lower==upper],side='right')-1,minlength=len(knots)).tolist())
    return TickHazard(tuple(knots),result.x[:len(knots)],result.x[len(knots):],tuple(feature_names),
                      mean,scale,market,tuple(fitting_dates),optimizer)
