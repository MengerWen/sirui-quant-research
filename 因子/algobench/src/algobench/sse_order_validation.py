"""Independent matching and proper order-level scoring for research outputs."""
from __future__ import annotations
from dataclasses import dataclass
from collections import Counter
from bisect import bisect_left,bisect_right
from itertools import accumulate
import numpy as np
from scipy.stats import rankdata
from .sse_order_research import FEATURES,TYPES,decode_types

SCORING_COLUMNS=tuple(sorted(set(FEATURES)|{
    'date','board','side','seconds','active','true_type','true_qty','true_price','v1_computable',
    'v1_qty','v1_price','estimate_unavailable','quantity_point','limit_point_conditional_L',
    'limit_q10_conditional_L','limit_q90_conditional_L','lower_k','upper_k','opposite_best',
    'executed','residual_qty','proof_qty','hidden_remainder_probability','types'}))


def scoring_frame(frame):
    """评分只保留数值及分层字段，原始证据与抽样数组仍保存在订单页。"""
    columns=[*SCORING_COLUMNS,*[c for c in ('stock_complete','episode_complete') if c in frame]]
    result=frame.loc[:,columns].copy()
    for name in ('date','board','side','true_type'):
        result[name]=result[name].astype('category')
    return result


@dataclass(frozen=True)
class Match:
    executed: int
    residual: int
    residual_price: int | None
    cancelled: int
    consumed: tuple[tuple[int,int],...]
    exhausted_levels: int


def match_order(side,kind,quantity,prices,depth,*,limit=None,protection=None,own_best=None):
    if side not in ('B','S') or quantity<=0:raise ValueError('invalid original order')
    if len(prices)!=len(depth) or any(q<=0 for q in depth):raise ValueError('invalid pre-arrival depth')
    sign=1 if side=='B' else -1
    if any(sign*(prices[j+1]-prices[j])<=0 for j in range(len(prices)-1)):raise ValueError('opposite levels out of price priority')
    if kind=='own_best':
        if own_best is not None and protection is not None and sign*(own_best-protection)>0:
            return Match(0,0,None,quantity,(),0)
        return Match(0,quantity if own_best is not None else 0,own_best,quantity if own_best is None else 0,(),0)
    if kind=='opposite_best':
        if not prices:return Match(0,0,None,quantity,(),0)
        limit=prices[0]
        if protection is not None and sign*(limit-protection)>0:return Match(0,0,None,quantity,(),0)
    if kind not in ('L','five_ioc','five_to_limit','opposite_best','all_ioc','fill_or_kill'):raise ValueError('unknown matching type')
    if kind=='L' and limit is None:raise ValueError('limit order requires a price')
    if kind in ('five_ioc','five_to_limit','all_ioc','fill_or_kill') and protection is None:
        protection=float('inf') if side=='B' else -float('inf')
    consumed=[];remaining=quantity;exhausted=0
    maximum_levels=5 if kind in ('five_ioc','five_to_limit') else len(prices)
    for p,d in list(zip(prices,depth))[:maximum_levels]:
        boundary=limit if kind in ('L','opposite_best') else protection
        if boundary is not None and sign*(p-boundary)>0:break
        amount=min(remaining,d)
        if amount:consumed.append((int(p),int(amount)));remaining-=amount
        if amount==d:exhausted+=1
        if remaining==0:break
    if kind=='fill_or_kill' and remaining:return Match(0,0,None,quantity,(),0)
    executed=quantity-remaining
    rest_price=None
    if remaining and kind in ('L','opposite_best'):rest_price=limit
    if remaining and kind=='five_to_limit':
        rest_price=consumed[-1][0] if consumed else own_best
        if rest_price is not None and protection is not None and sign*(rest_price-protection)>0:rest_price=None
    residual=remaining if rest_price is not None else 0
    return Match(executed,residual,int(rest_price) if residual else None,remaining-residual,tuple(consumed),exhausted)


class PreparedMatchingDepth:
    """Validate a pre-arrival book once and match repeated draws by exact prefix sums."""
    def __init__(self,side,prices,depth):
        if side not in ('B','S'):raise ValueError('invalid original order')
        self.sign=1 if side=='B' else -1
        if len(prices)!=len(depth) or any(q<=0 for q in depth):raise ValueError('invalid pre-arrival depth')
        self.prices=tuple(int(p) for p in prices)
        self.depth=tuple(int(q) for q in depth)
        self.signed=tuple(self.sign*p for p in self.prices)
        if any(a>=b for a,b in zip(self.signed,self.signed[1:])):raise ValueError('opposite levels out of price priority')
        # Python integers preserve exact quantity arithmetic beyond int64 totals.
        self.cumulative=tuple(accumulate(self.depth))

    def match(self,kind,quantity,*,limit=None,protection=None,own_best=None):
        if quantity<=0:raise ValueError('invalid original order')
        sign=self.sign;prices=self.prices
        if kind=='own_best':
            if own_best is not None and protection is not None and sign*(own_best-protection)>0:
                return Match(0,0,None,quantity,(),0)
            return Match(0,quantity if own_best is not None else 0,own_best,quantity if own_best is None else 0,(),0)
        if kind=='opposite_best':
            if not prices:return Match(0,0,None,quantity,(),0)
            limit=prices[0]
            if protection is not None and sign*(limit-protection)>0:return Match(0,0,None,quantity,(),0)
        if kind not in ('L','five_ioc','five_to_limit','opposite_best','all_ioc','fill_or_kill'):raise ValueError('unknown matching type')
        if kind=='L' and limit is None:raise ValueError('limit order requires a price')
        boundary=limit if kind in ('L','opposite_best') else protection
        maximum=5 if kind in ('five_ioc','five_to_limit') else len(prices)
        levels=min(maximum,len(prices),bisect_right(self.signed,sign*boundary) if boundary is not None else len(prices))
        executed=min(quantity,self.cumulative[levels-1] if levels else 0)
        remaining=quantity-executed
        if kind=='fill_or_kill' and remaining:return Match(0,0,None,quantity,(),0)
        consumed=[]
        if executed:
            stop=bisect_left(self.cumulative,executed,0,levels)+1
            prior=0
            for j in range(stop):
                amount=min(executed-prior,self.depth[j])
                consumed.append((prices[j],int(amount)));prior+=amount
        exhausted=bisect_right(self.cumulative,executed,0,levels)
        rest_price=None
        if remaining and kind in ('L','opposite_best'):rest_price=limit
        if remaining and kind=='five_to_limit':
            rest_price=consumed[-1][0] if consumed else own_best
            if rest_price is not None and protection is not None and sign*(rest_price-protection)>0:rest_price=None
        residual=remaining if rest_price is not None else 0
        return Match(executed,residual,int(rest_price) if residual else None,remaining-residual,tuple(consumed),exhausted)


def auc(y,p):
    y=np.asarray(y,bool);p=np.asarray(p,float)
    positive=int(y.sum());negative=len(y)-positive
    if not positive or not negative:return None
    return float((rankdata(p)[y].sum()-positive*(positive+1)/2)/(positive*negative))


class EstimateScoreAccumulator:
    """逐页复用订单评分；AUC 保留原始数值，直方图与分母精确合并。"""
    nonadditive={'hidden_auc','hidden_brier','v1_hidden_auc','v1_hidden_brier','hidden_calibration','v1_log_score'}

    def __init__(self):
        self.totals={};self.histograms={};self.calibration={};self.probabilities=[];self.truth=[]
        self.brier_sum=0.;self.zero_log_score=True

    def add(self,frame,model):
        metrics=score_estimates(frame,model)
        for name,value in metrics.items():
            if name in self.nonadditive:continue
            if isinstance(value,dict):self.histograms.setdefault(name,Counter()).update(value)
            else:self.totals[name]=self.totals.get(name,0)+value
        self.zero_log_score &= metrics['v1_log_score']!='-inf'
        if metrics['hidden_brier'] is not None:self.brier_sum+=metrics['hidden_brier']*metrics['hidden_scored_orders']
        for row in metrics['hidden_calibration']:
            total=self.calibration.setdefault(row['bin'],[0,0.,0])
            total[0]+=row['orders'];total[1]+=row['mean_probability']*row['orders']
            total[2]+=round(row['observed_rate']*row['orders'])
        selected=(frame.true_type.ne('')&~frame.estimate_unavailable&frame.v1_computable&frame.active&
                  frame.residual_qty.eq(0)&frame.proof_qty.lt(0)&np.isfinite(frame.hidden_remainder_probability))
        if selected.any():
            self.probabilities.append(frame.hidden_remainder_probability.loc[selected].to_numpy(float))
            self.truth.append((frame.true_qty>frame.executed+frame.residual_qty).loc[selected].to_numpy(bool))

    def finish(self):
        result=dict(self.totals)
        result.update({name:{str(k):int(counts[k]) for k in sorted(counts,key=int)} for name,counts in self.histograms.items()})
        p=np.concatenate(self.probabilities) if self.probabilities else np.empty(0)
        y=np.concatenate(self.truth) if self.truth else np.empty(0,bool)
        count=len(y);positive=int(y.sum())
        result.update(hidden_auc=auc(y,p),hidden_brier=self.brier_sum/count if count else None,
                      v1_hidden_auc=.5 if 0<positive<count else None,v1_hidden_brier=positive/count if count else None,
                      v1_log_score=0. if self.zero_log_score else '-inf',
                      hidden_calibration=[dict(bin=k,orders=v[0],mean_probability=v[1]/v[0],observed_rate=v[2]/v[0])
                                          for k,v in sorted(self.calibration.items())])
        return result


def forward_scenarios(record,prices,depth,actual_consumed):
    """Match all still-feasible types for each of the twenty attribute draws.

    Type subdivisions without an identified probability remain a set. This
    yields observable-statistic bounds without adding an arbitrary type prior.
    """
    actual=(int(record.executed),int(record.residual_qty),
            int(record.residual_price) if record.residual_qty else None,tuple(actual_consumed))
    outcomes=[];cache={};outcome_cache={};prepared=None
    protection=max(record.worst_price,record.residual_price) if record.side=='B' else min(
        v for v in (record.worst_price,record.residual_price) if v>=0) if max(record.worst_price,record.residual_price)>=0 else None
    if protection is not None and protection<0:protection=None
    for q,p,mask in zip(record.sample_quantity,record.sample_limit_conditional_L,record.sample_type_feasible):
        scenario=(int(q),int(p),int(mask))
        if scenario in outcome_cache:
            outcomes.append(outcome_cache[scenario]);continue
        candidates=[]
        if int(q)<=0:outcomes.append(dict(available=False));continue
        for kind in decode_types(mask):
            if kind=='L' and int(p)<0:continue
            key=(kind,int(q),int(p),protection)
            if key not in cache:
                if prepared is None:prepared=PreparedMatchingDepth(record.side,prices,depth)
                cache[key]=prepared.match(kind,int(q),limit=int(p) if kind=='L' else None,
                    protection=protection,own_best=int(record.own_best) if record.own_best>=0 else None)
            candidates.append(cache[key])
        exact=[(m.executed,m.residual,m.residual_price,m.consumed)==actual for m in candidates]
        if not candidates:outcomes.append(dict(available=False));continue
        statistics=[]
        for m in candidates:
            statistics.append(np.r_[m.residual>0,record.active and m.residual>0 and m.residual_price==record.worst_price,
                record.active and m.residual>0 and m.residual_price!=record.worst_price,m.exhausted_levels,
                [v[1] for v in m.consumed[:10]]+[0]*max(0,10-len(m.consumed))])
        matrix=np.asarray(statistics,np.int64)
        outcome=dict(available=True,exact_any=any(exact),exact_all=all(exact),
            statistics_lower=matrix.min(0).tolist(),statistics_upper=matrix.max(0).tolist(),
            exhausted_possible=sorted({m.exhausted_levels for m in candidates}))
        outcome_cache[scenario]=outcome;outcomes.append(outcome)
    return outcomes


def score_estimates(frame,model):
    f=frame
    verified=f.true_type.ne('')&~f.estimate_unavailable&f.v1_computable
    limit=verified&f.true_type.eq('L')&f.limit_point_conditional_L.ge(0)
    p_error=(f.limit_point_conditional_L-f.true_price).loc[limit]
    v1_error=(f.v1_price-f.true_price).loc[limit]
    quantity=verified&f.quantity_point.ge(0)
    q_error=(f.quantity_point-f.true_qty).loc[quantity]
    q1_error=(f.v1_qty-f.true_qty).loc[quantity]
    coverage=(f.true_price.ge(f.limit_q10_conditional_L)&f.true_price.le(f.limit_q90_conditional_L)).loc[limit]
    score=np.zeros(int(limit.sum()))
    part=f.loc[limit]
    active=part.active & part.lower_k.ge(0)
    if active.any():
        a=part.loc[active];x=a[list(FEATURES)].to_numpy(float)
        k=np.where(a.side.eq('B'),1,-1)*(a.true_price-a.opposite_best).to_numpy()
        indices=np.flatnonzero(active.to_numpy())
        score[indices]=model.limit.interval_log_probability(k,k,x)-model.limit.interval_log_probability(a.lower_k,a.upper_k,x)
    ambiguous=verified&f.active&f.residual_qty.eq(0)&f.proof_qty.lt(0)
    available=ambiguous&np.isfinite(f.hidden_remainder_probability)
    y=(f.true_qty>f.executed+f.residual_qty).loc[available].to_numpy(bool)
    p=f.hidden_remainder_probability.loc[available].to_numpy(float)
    calibration=[]
    for bin_index in range(10):
        selected=(p>=bin_index/10)&(p<(bin_index+1)/10 if bin_index<9 else p<=1)
        if selected.any():calibration.append(dict(bin=bin_index,orders=int(selected.sum()),mean_probability=float(p[selected].mean()),observed_rate=float(y[selected].mean())))
    # Vendor truth distinguishes L/M/U, but not individual M subtypes. Score
    # the entire feasible probability set rather than a selected uniform prior.
    masks=f.types.loc[verified].to_numpy(np.int64)
    classes=((masks&1)>0).astype(np.int8)+((masks&(1<<TYPES.index('own_best')))>0).astype(np.int8)
    market_mask=((1<<len(TYPES))-1)^1^(1<<TYPES.index('own_best'))
    classes+=((masks&market_mask)>0)
    identified=classes==1
    truth=f.true_type.loc[verified].to_numpy()
    predicted=np.where((masks&1)>0,'L',np.where((masks&(1<<TYPES.index('own_best')))>0,'U','M'))
    matched=predicted==truth
    hidden_min=f.hidden_remainder_probability.loc[verified].to_numpy(float)
    hidden_min=np.where(np.isfinite(hidden_min),hidden_min,0.)
    brier_lower=np.where(identified,np.where(matched,0.,2.),np.where(truth!='M',2*hidden_min**2,0.))
    brier_upper=np.where(identified,np.where(matched,0.,2.),np.where(truth=='M',2*(1-hidden_min)**2,2.))
    type_identified=int(identified.sum());type_hits=int((identified&matched).sum())
    return dict(orders=len(f),observed_truth_orders=int(f.true_type.ne('').sum()),
                v1_computable_truth_orders=int((f.true_type.ne('')&f.v1_computable).sum()),
                v2_unavailable_truth_orders=int((f.true_type.ne('')&f.estimate_unavailable).sum()),
                observed_limit_truth_orders=int(f.true_type.eq('L').sum()),
                unavailable_limit_truth_orders=int((f.true_type.eq('L')&~limit).sum()),
                unavailable_quantity_truth_orders=int((f.true_type.ne('')&~quantity).sum()),
                verified_truth_orders=int(verified.sum()),limit_orders=int(limit.sum()),
                v1_exact_price_hits=int(v1_error.eq(0).sum()),v2_exact_price_hits=int(p_error.eq(0).sum()),
                v1_price_absolute_error_sum=int(v1_error.abs().sum()),v2_price_absolute_error_sum=int(p_error.abs().sum()),
                v1_price_error_histogram={str(k):int(v) for k,v in v1_error.value_counts().sort_index().items()},
                v2_price_error_histogram={str(k):int(v) for k,v in p_error.value_counts().sort_index().items()},
                interval80_hits=int(coverage.sum()),v2_log_score_sum=float(score.sum()),
                v1_log_score='-inf' if v1_error.ne(0).any() else 0.,v1_zero_probability_truth=int(v1_error.ne(0).sum()),
                type_orders=int(verified.sum()),type_probability_identified=type_identified,type_identified_hits=type_hits,
                v1_type_brier_sum=float(2*f.loc[verified,'true_type'].ne('L').sum()),
                v2_type_brier_lower_sum=float(brier_lower.sum()),v2_type_brier_upper_sum=float(brier_upper.sum()),
                hidden_ambiguous_orders=int(ambiguous.sum()),hidden_scored_orders=int(available.sum()),
                hidden_true_positive=int(y.sum()),hidden_auc=auc(y,p),hidden_brier=float(np.mean((p-y)**2)) if len(y) else None,
                v1_hidden_auc=.5 if len(y) and 0<y.sum()<len(y) else None,
                v1_hidden_brier=float(y.mean()) if len(y) else None,hidden_calibration=calibration,
                quantity_orders=int(quantity.sum()),v1_quantity_absolute_error_sum=int(q1_error.abs().sum()),
                v2_quantity_absolute_error_sum=int(q_error.abs().sum()),v1_quantity_signed_error_sum=int(q1_error.sum()),
                v2_quantity_signed_error_sum=int(q_error.sum()),quantity_exact_hits=int(q_error.eq(0).sum()))
