"""Discrete per-tick stopping hazards with interval-censored likelihood."""
from __future__ import annotations
from dataclasses import dataclass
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
        a=self.log_survival(lower,x)
        delta=np.sum((exposure(upper+1,self.knots)-exposure(lower,self.knots))*(-np.logaddexp(0,self.eta(x))),axis=1)
        return a+np.log(-np.expm1(delta))

    def conditional_quantile(self,u,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        u=np.broadcast_to(np.asarray(u,float),lower.shape)
        if not np.isfinite(u).all() or ((u<0)|(u>1)).any():raise ValueError('invalid quantile')
        continued=-np.logaddexp(0,self.eta(x))
        base=exposure(lower,self.knots)
        delta=np.sum((exposure(upper+1,self.knots)-base)*continued,axis=1)
        target=np.log1p(np.minimum(u,1-1e-15)*np.expm1(delta))
        left,right=lower.copy(),upper.copy()
        while np.any(left<right):
            middle=(left+right)//2
            relative=np.sum((exposure(middle+1,self.knots)-base)*continued,axis=1)
            tolerance=8*np.finfo(float).eps*np.maximum(np.abs(relative),np.abs(target))
            reached=relative<=target+tolerance
            right=np.where(reached,middle,right)
            left=np.where(reached,left,middle+1)
        return np.where(u==0,lower,np.where(u==1,upper,left))

    def sample(self,lower,upper,x,*,seed,m=20):
        lower,upper=validate_intervals(lower,upper)
        rng=np.random.default_rng(seed)
        return np.stack([self.conditional_quantile(rng.random(len(lower)),lower,upper,x) for _ in range(m)],axis=1)

    def conditional_mode(self,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        best=lower.copy();score=self.interval_log_probability(best,best,x)
        for knot in self.knots:
            candidate=np.maximum(lower,knot);candidate=np.minimum(candidate,upper)
            value=self.interval_log_probability(candidate,candidate,x)
            better=value>score;best=np.where(better,candidate,best);score=np.maximum(score,value)
        return best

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


def fit_tick_hazard(x,lower,upper,*,feature_names,market,fitting_dates,
                    knots=DEFAULT_KNOTS,weight=None,max_iterations=200,batch_rows=65536,
                    support_lower=None,support_upper=None):
    lower,upper=validate_intervals(lower,upper)
    x=np.asarray(x,float)
    if x.ndim!=2 or x.shape!=(len(lower),len(feature_names)) or not np.isfinite(x).all():
        raise ValueError('invalid fitting matrix')
    if market not in ('XSHG','XSHE') or any(d>='2026-01-01' for d in fitting_dates):
        raise ValueError('model must have one exchange and training-only dates')
    if len(lower)==0:raise ValueError('no identifiable limit observations')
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
    def objective(parameter):
        total,gradient=0.,np.zeros_like(parameter)
        for start in range(0,len(x),batch_rows):
            sl=slice(start,min(start+batch_rows,len(x)))
            loss,grad=likelihood_gradient(parameter,design[sl],lower[sl],upper[sl],knots,weights[sl])
            if conditional:
                normalization,normalization_grad=likelihood_gradient(parameter,design[sl],support_lower[sl],support_upper[sl],knots,weights[sl])
                loss-=normalization;grad-=normalization_grad
            total+=loss;gradient+=grad
        return total/weights.sum(),gradient/weights.sum()
    result=minimize(objective,initial,jac=True,method='L-BFGS-B',bounds=[(-20,20)]*len(initial),
                    options=dict(maxiter=max_iterations,ftol=1e-10,gtol=1e-7))
    optimizer=dict(success=bool(result.success),message=str(result.message),iterations=int(result.nit),
                   loss=float(result.fun),rows=len(x),exact_rows=int((lower==upper).sum()),
                   gradient_max=float(np.max(np.abs(result.jac))),bounds=[-20,20],
                   standardized_feature_bounds=[-8,8],hazard_logit_bounds=[-40,40],conditional_entry_support=conditional,
                   exact_stops_by_band=np.bincount(np.searchsorted(knots,lower[lower==upper],side='right')-1,minlength=len(knots)).tolist())
    return TickHazard(tuple(knots),result.x[:len(knots)],result.x[len(knots):],tuple(feature_names),
                      mean,scale,market,tuple(fitting_dates),optimizer)
