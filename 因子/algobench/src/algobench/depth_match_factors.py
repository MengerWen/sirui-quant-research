"""All twelve scores and two-side reductions with explicit observability."""
from __future__ import annotations

from datetime import time
import numpy as np
import pandas as pd

from .depth_match_registry import NAMES, depth_match_columns
from .event_prestate_accel import njit


def _and(*conditions):
    a = np.stack(conditions)
    return np.where(np.any(a == 0, axis=0), 0., np.where(np.all(a == 1, axis=0), 1., np.nan))


def _adjacent_scan(A,exact,ts,sides,channels,q):
    previous=np.full(2,-1,np.int64);result=np.zeros(len(A),np.float64)
    for i in range(len(A)):
        side=0 if sides[i]==1 else 1;old=previous[side];repeat=0.
        if old>=0:
            if channels[old]!=channels[i] or A[old]<0:
                repeat=np.nan
            elif ts[i]<ts[old]:raise ValueError('order time reverses')
            elif ts[i]-ts[old]<=1_000_000_000 and q[i]!=q[old]:repeat=exact[old]
        result[i]=0. if exact[i]==0 or repeat==0 else exact[i]*repeat
        if A[i]!=0:previous[side]=i
    return result


_adjacent=njit(cache=True,nogil=True)(_adjacent_scan) if njit else _adjacent_scan


OPEN_START = time(9, 30)
OPEN_END = time(9, 35)
MINUTE_NS = 60_000_000_000


def window_bounds(day, start, cutoff):
    start_ns = pd.Timestamp.combine(day, start).value
    end_ns = pd.Timestamp.combine(day, cutoff).value
    if end_ns - start_ns != 5 * MINUTE_NS:
        raise ValueError('DM requires a five-minute window')
    return start_ns, end_ns


def score_depth_match(p: pd.DataFrame, *, window_start=OPEN_START,
                      cutoff=OPEN_END) -> tuple[np.ndarray, np.ndarray]:
    """Audit interface; production releases this stock-local array after reduction."""
    if p.empty:
        return np.empty((0,12)), np.empty((0,12), dtype=object)
    q,d,d2 = (p[c].to_numpy(np.int64) for c in ('Q','D1','D2'))
    if np.any(q <= 0) or np.any(d < 0) or np.any(d2 < 0):
        raise ValueError('invalid quantity')
    if np.any(d > np.iinfo(np.int64).max-d2):
        raise ValueError('two-level quantity overflow')
    A,R2,B1,E,excess = (p[c].to_numpy(np.int8) for c in ('A','R2','B1','E','excess_cancel'))
    if any(np.any(~np.isin(v,[-1,0,1])) for v in (A,R2,B1,E,excess)):
        raise ValueError('invalid observable mask')
    exact = _and(A, (q == d).astype(np.int8))
    # Missing book depth cannot establish a negative quantity match.
    exact[A == -1] = np.nan
    s = np.empty((len(p),12),np.float64)
    s[:,0] = exact
    s[:,1] = _and(exact,E)
    s[:,2] = _and(exact,R2)
    s[:,3] = _and(exact,B1)
    s[:,4] = _and(A, ((d >= 100) & (q == (d//100)*100)).astype(np.int8))
    soft = np.zeros(len(p),np.float64)
    support = (q <= d) & (d > 0)
    soft[support] = np.maximum(0.,1-(d[support]-q[support]).astype(np.float64)/(0.01*d[support]))
    s[:,5] = np.where(A < 0, np.nan, A*soft)
    fresh = (p.lag_observable.to_numpy(bool) & (d != p.lag_D1.to_numpy(np.int64)) &
             (p.p1.to_numpy(np.int64) == p.lag_p1.to_numpy(np.int64))).astype(np.int8)
    fresh[~p.lag_observable.to_numpy(bool)] = -1
    s[:,6] = _and(exact,fresh)
    ts=p.submit_ns.to_numpy(np.int64); sides=p.side.to_numpy(np.int8)
    channels=p.channel_no.to_numpy(np.int64)
    # Equal timestamps use channel sequence. Uncertain candidates block adjacency.
    s[:,7]=_adjacent(A,exact,ts,sides,channels,q)
    second = np.where((d2 > 0) & (p.p2.to_numpy(np.int64) > 0),1,-1)
    s[:,8]=_and(A,R2,second,(q == d+d2).astype(np.int8))
    s[:,9]=_and(A,(q>d).astype(np.int8),B1,E,excess)
    start, end = window_bounds(pd.Timestamp(int(ts[0]), unit='ns').date(), window_start, cutoff)
    if np.any((ts<start)|(ts>=end)):
        raise ValueError('submission outside factor window')
    s[:,10]=exact*np.exp2(-(end-ts)/60_000_000_000)
    s[:,11]=exact
    s[A<0,:]=np.nan
    reasons=np.full(s.shape,'observed',dtype=object)
    reasons[np.isnan(s)]='dependency_unknown'
    for j in range(12):
        reasons[(A<0),j]=p.state_reason.to_numpy(object)[A<0]
    reasons[np.isnan(s[:,6]),6]='lag_state_unknown'
    reasons[np.isnan(s[:,7]),7]='adjacent_order_unknown'
    reasons[np.isnan(s[:,1]),1]='initial_execution_unknown'
    reasons[np.isnan(s[:,9]),9]='remainder_cancel_unknown'
    if 'Q_observable' in p:
        unknown = ~p.Q_observable.to_numpy(bool)
        s[unknown,:] = np.nan
        reasons[unknown,:] = 'original_quantity_unknown'
    if 'origin_observable' in p:
        unknown = ~p.origin_observable.to_numpy(bool)
        for column in (6,7,10,11):
            s[unknown,column] = np.nan
            reasons[unknown,column] = 'original_time_unknown'
        # Adjacency depends on the preceding candidate's time and quantity too.
        previous = {}
        q_known = p.Q_observable.to_numpy(bool) if 'Q_observable' in p else np.ones(len(p),bool)
        for i,side in enumerate(sides):
            prior = previous.get(int(side))
            if prior is not None and (unknown[prior] or not q_known[prior]):
                if exact[i] != 0:
                    s[i,7] = np.nan
                    reasons[i,7] = 'adjacent_order_unknown'
            if A[i] != 0:
                previous[int(side)] = i
    return s,reasons


def aggregate_depth_match(p: pd.DataFrame, *, window_start=OPEN_START, cutoff=OPEN_END) -> tuple[dict,dict]:
    scores,reasons=score_depth_match(p, window_start=window_start, cutoff=cutoff)
    n=len(p)
    values={}
    diag={'N':n}
    for side_code,side in ((1,'buy'),(-1,'sell')):
        mask=p.side.to_numpy(np.int8)==side_code if n else np.zeros(0,bool)
        count=int(mask.sum()); diag[f'{side}_orders']=count
        for k,name in enumerate(NAMES):
            column=f'{name}_{side}'
            v=scores[mask,k]
            observable=int(np.isfinite(v).sum())
            numerator=float(np.nansum(v))
            if k == 11 and numerator:
                selected=p.loc[mask].submit_ns.to_numpy(np.int64)[v==1]
                start, _ = window_bounds(pd.Timestamp(int(selected[0]), unit='ns').date(),
                                         window_start, cutoff)
                minutes=(selected-start)//MINUTE_NS
                bins=np.bincount(minutes,minlength=5)
                prob=bins[bins>0]/numerator
                entropy=float(-np.sum(prob*np.log(prob))/np.log(5))
                numerator*=entropy
                diag[f'{column}__entropy']=entropy
            values[column]=(np.nan if n==0 or (count>0 and observable==0) else numerator/n)
            if p.attrs.get('requires_identified_aggregate', False):
                if not p.attrs.get('population_observable', False) or observable != count:
                    values[column] = np.nan
            diag[f'{column}__numerator']=numerator
            diag[f'{column}__observable']=observable
            diag[f'{column}__unknown']=count-observable
            diag[f'{column}__observable_rate']=observable/count if count else np.nan
            for reason in sorted(set(reasons[mask,k]) - {'observed'}):
                diag[f'{column}__reason__{reason}']=int(np.sum(reasons[mask,k]==reason))
    if 'sse_reconstruction' in p.attrs:
        diag['sse_reconstruction'] = p.attrs['sse_reconstruction']
        diag['population_observable'] = bool(p.attrs.get('population_observable',False))
        diag['all_columns_identified'] = all(np.isfinite(value) for value in values.values())
    return {c:values[c] for c in depth_match_columns()},diag
