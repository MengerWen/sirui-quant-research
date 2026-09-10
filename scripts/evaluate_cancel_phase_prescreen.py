#!/usr/bin/env python3
"""收益只在测量完成后联结；日级表保留所有族和所有组。"""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from scipy.stats import rankdata

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.cancel_phase_prescreen import descriptor_names

LABEL='ret_intraday_vwap_0944_0945_from_d1_0935_last'
CONTROLS=('price','rv','log_orders','cancel_relative_intensity','trade_amount','spread_relative','best_depth')


def groups(values, count):
    values=np.asarray(values,float)
    out=np.full(values.shape,-1,dtype=np.int16)
    valid=np.isfinite(values)
    if valid.any():
        ranks=rankdata(values[valid],method='average')
        out[valid]=np.minimum(count-1,np.floor((ranks-.5)*count/len(ranks))).astype(np.int16)
    return out


def corr(x,y):
    if len(x)<2 or np.ptp(x)==0 or np.ptp(y)==0: return np.nan
    a,b=x-x.mean(),y-y.mean()
    return float(a@b/np.sqrt((a@a)*(b@b)))


def decomposition(r, minimum=30):
    r=np.asarray(r,float); r=r[np.isfinite(r)]
    n=len(r); positive=r[r>0]; negative=-r[r<0]
    status='valid' if n>=minimum else 'insufficient_cell'
    result=dict(count=n,status=status,up_count=len(positive),down_count=len(negative),zero_count=int(np.count_nonzero(r==0)))
    # 小样本单元保留数量，收益统计缺失，不强行补组。
    for name in ('up_probability','down_probability','zero_probability','conditional_up','conditional_down',
                 'up_contribution','down_loss_contribution','mean_return','mean_absolute_return','within_day_std'):
        result[name]=np.nan
    if n>=minimum:
        result.update(up_probability=len(positive)/n,down_probability=len(negative)/n,zero_probability=np.count_nonzero(r==0)/n,
            conditional_up=float(positive.mean()) if len(positive) else np.nan,
            conditional_down=float(negative.mean()) if len(negative) else np.nan,
            up_contribution=float(positive.sum()/n),down_loss_contribution=float(negative.sum()/n),
            mean_return=float(r.mean()),mean_absolute_return=float(abs(r).mean()),within_day_std=float(r.std(ddof=1)))
        if not np.isclose(result['mean_return'],result['up_contribution']-result['down_loss_contribution'],atol=1e-15):
            raise ValueError('return decomposition does not conserve mean')
    return result


def rank_design(matrix):
    """固定列顺序剔除秩亏列，不按收益选择控制变量。"""
    matrix=np.asarray(matrix,float)
    q=np.ones((len(matrix),1))/np.sqrt(len(matrix))
    keep=[]
    ranked=rankdata(matrix,axis=0,method='average')
    for i in range(matrix.shape[1]):
        v=ranked[:,i]; v=v-q@(q.T@v)
        norm=np.linalg.norm(v)
        if norm>1e-10*max(1,np.linalg.norm(ranked[:,i])):
            q=np.column_stack((q,v/norm)); keep.append(i)
    return q,keep


def evaluate_day(factors, markets, labels, *, minimum=30):
    required={'date','code',LABEL}
    if not required.issubset(labels): raise ValueError('required frozen label missing')
    if labels.duplicated(['date','code']).any() or markets.duplicated(['date','code']).any():
        raise ValueError('duplicate market/label keys')
    if factors.duplicated(['date','code','direction']).any(): raise ValueError('duplicate factor keys')
    if factors.date.nunique()!=1 or set(labels.date)!=set(factors.date): raise ValueError('one matching day required')
    if set(labels.code)!=set(factors.code) or set(markets.code)!=set(factors.code): raise ValueError('universe alignment mismatch')
    merged=factors.merge(markets,on=['date','code'],validate='many_to_one').merge(labels[list(required)],on=['date','code'],validate='many_to_one')
    result=[]
    for direction, frame in merged.groupby('direction',sort=False):
        day=frame.date.iloc[0]
        r=frame[LABEL].to_numpy(float); yvalid=np.isfinite(r)
        center=float(r[yvalid].mean()) if yvalid.any() else np.nan
        frame=frame.assign(log_orders=np.log1p(frame.eligible_orders))
        controls=frame[list(CONTROLS)].to_numpy(float)
        designs={}
        strata={'all':np.zeros(len(frame),int),'rv_tercile':groups(frame.rv,3),
                'activity_tercile':groups(frame.eligible_orders,3),
                'price_direction':np.where(np.isfinite(frame.price_direction),frame.price_direction+1,-1).astype(int),
                'volume_imbalance_tercile':groups(frame.volume_imbalance,3)}
        for name in descriptor_names():
            s=frame[name].to_numpy(float)
            common=np.isfinite(s)&yvalid&np.isfinite(controls).all(axis=1)
            key=common.tobytes()
            if key not in designs:designs[key]=rank_design(controls[common]) if common.sum()>=minimum else (None,[])
            q,keep=designs[key]
            paired=np.isfinite(s)&yvalid
            paired_rank=rankdata(s[paired])
            for target,y in (('return',r),('absolute_return',abs(r)),('demeaned_absolute_return',abs(r-center))):
                raw=corr(s[paired],y[paired]) if paired.sum()>=minimum else np.nan
                spearman=corr(paired_rank,rankdata(y[paired])) if paired.sum()>=minimum else np.nan
                same,partial=np.nan,np.nan
                if q is not None:
                    sr,yr=rankdata(s[common]),rankdata(y[common])
                    same=corr(sr,yr); partial=corr(sr-q@(q.T@sr),yr-q@(q.T@yr))
                result.append(dict(date=day,direction=direction,descriptor=name,
                    analysis='correlation',target=target,stratum='all',stratum_group=-1,peak_group=-1,
                    universe_count=len(frame),count=int(paired.sum()),common_count=int(common.sum()),
                    common_sample_loss=int(paired.sum()-common.sum()),pearson=raw,spearman=spearman,
                    same_sample_raw_rank_correlation=same,controlled_rank_correlation=partial,
                    retained_controls=','.join(CONTROLS[i] for i in keep),
                    rank_deficient=len(keep)<len(CONTROLS),status='valid' if paired.sum()>=minimum else 'insufficient_sample'))
            for stratum,levels in strata.items():
                for level in range(1 if stratum=='all' else 3):
                    in_level=levels==level
                    bins=groups(np.where(in_level,s,np.nan),5)
                    for group in range(5):
                        take=(bins==group)&yvalid
                        stats=decomposition(r[take],minimum)
                        result.append(dict(date=day,direction=direction,descriptor=name,
                            analysis='conditional_groups',target='return',stratum=stratum,stratum_group=level,
                            peak_group=group+1,universe_count=int(in_level.sum()),
                            factor_valid_count=int(np.count_nonzero(in_level&np.isfinite(s))),
                            centered_mean_return=float(np.mean(r[take]-center)) if take.sum()>=minimum else np.nan,**stats))
    return pd.DataFrame(result)


def pairwise_spearman(frame,minimum=30):
    """每对列保持共同样本，按相同缺失掩码复用秩矩阵。"""
    values=frame.to_numpy(float);valid=np.isfinite(values)
    groups={}
    for j in range(values.shape[1]):groups.setdefault(valid[:,j].tobytes(),[]).append(j)
    result=np.full((values.shape[1],values.shape[1]),np.nan)
    items=list(groups.values())
    for i,left in enumerate(items):
        for right in items[i:]:
            keep=valid[:,left[0]]&valid[:,right[0]]
            if keep.sum()<minimum:continue
            a=rankdata(values[keep][:,left],axis=0,method='average');a-=a.mean(axis=0)
            b=a if right is left else rankdata(values[keep][:,right],axis=0,method='average')
            if right is not left:b-=b.mean(axis=0)
            denom=np.sqrt(np.sum(a*a,axis=0)[:,None]*np.sum(b*b,axis=0)[None,:])
            matrix=np.divide(a.T@b,denom,out=np.full(denom.shape,np.nan),where=denom>0)
            result[np.ix_(left,right)]=matrix;result[np.ix_(right,left)]=matrix.T
    return pd.DataFrame(result,index=frame.columns,columns=frame.columns)


def summarize_uncertainty(points, draws, *, estimable,names=None,as_arrow=False):
    """同一描述符的所有复制均有效的股票组成共同名次样本。"""
    draws=np.asarray(draws,float)
    nstocks,repeats,nfeatures=draws.shape
    feature_draws=np.ascontiguousarray(draws.transpose(2,0,1))
    estimable=np.asarray(estimable,bool)
    rows=[]
    names=descriptor_names() if names is None else names
    if len(names)!=nfeatures:raise ValueError('uncertainty descriptor inventory mismatch')
    for j,name in enumerate(names):
        x=feature_draws[j].copy();x[~estimable]=np.nan;point=points[:,j]
        valid_count=np.isfinite(x).sum(axis=1)
        common=np.isfinite(point)&(valid_count==repeats)
        ranks=np.full_like(x,np.nan)
        baseline=np.full(nstocks,np.nan)
        if common.any():
            ranks[common]=(rankdata(np.ascontiguousarray(x[common].T),axis=1,method='average').T-.5)/common.sum()
            baseline[common]=(rankdata(point[common])-.5)/common.sum()
        bounds=row_quantiles(x,count=valid_count)
        rbounds=row_quantiles(ranks,count=np.where(common,repeats,0))
        means=np.divide(np.nansum(x,axis=1),valid_count,out=np.full(nstocks,np.nan),where=valid_count>0)
        work=x-means[:,None];np.square(work,out=work)
        np.copyto(work,0.,where=np.isnan(work));squared=work.sum(axis=1)
        errors=np.sqrt(np.divide(squared,valid_count-1,out=np.full(nstocks,np.nan),where=valid_count>1))
        enough=valid_count>=2
        errors[~enough]=np.nan; bounds[:,~enough]=np.nan
        item=dict(stock_index=np.arange(nstocks),descriptor=name,valid_repeats=valid_count,
            rank_common_count=int(common.sum()),standard_error=errors,interval_low=bounds[0],interval_high=bounds[1],
            rank_low=rbounds[0],rank_high=rbounds[1],point_rank=baseline,
            status=(~enough).astype(np.int8) if as_arrow else np.where(enough,'estimated','insufficient_sampling_support'),
            rank_status=(~common).astype(np.int8) if as_arrow else np.where(common,'common_sample','not_in_common_sample'))
        np.multiply(ranks,5,out=ranks);np.floor(ranks,out=ranks)
        np.nan_to_num(ranks,copy=False,nan=-5);np.minimum(ranks,4,out=ranks)
        bins=ranks.astype(np.int8);membership=np.empty(bins.shape,bool)
        for group in range(5):
            np.equal(bins,group,out=membership)
            item[f'group_{group+1}_probability']=np.where(common,membership.mean(axis=1),np.nan)
        base_bins=np.minimum(4,np.floor(np.nan_to_num(baseline,nan=-1)*5)).astype(int)
        np.not_equal(bins,base_bins[:,None],out=membership)
        item['migration_probability']=np.where(common,membership.mean(axis=1),np.nan)
        rows.append(item)
    if as_arrow:
        import pyarrow as pa
        columns={}
        for key in rows[0]:
            if key=='descriptor':
                columns[key]=pa.DictionaryArray.from_arrays(pa.array(np.repeat(np.arange(nfeatures,dtype=np.int32),nstocks)),pa.array(names))
            else:
                values=np.concatenate([np.full(nstocks,r[key]) if np.isscalar(r[key]) else r[key] for r in rows])
                if key in ('status','rank_status'):
                    labels=['estimated','insufficient_sampling_support'] if key=='status' else ['common_sample','not_in_common_sample']
                    columns[key]=pa.DictionaryArray.from_arrays(pa.array(values),pa.array(labels))
                else:columns[key]=pa.array(values,from_pandas=True)
        return pa.table(columns)
    return pd.concat([pd.DataFrame(item) for item in rows],ignore_index=True)


def row_quantiles(values,quantiles=(.025,.975),*,count=None):
    """与 NumPy linear nanquantile 相同的排序和插值，避免逐行 Python 调用。"""
    values=np.asarray(values,float)
    if count is None:count=np.isfinite(values).sum(axis=1)
    ordered=np.sort(values,axis=1)
    position=np.maximum(count-1,0)[None,:]*np.asarray(quantiles)[:,None]
    lo=np.floor(position).astype(np.int64);hi=np.ceil(position).astype(np.int64)
    index=np.arange(len(values))[None,:]
    lower,upper=ordered[index,lo],ordered[index,hi]
    weight=position-lo
    # NumPy 在高权重侧从上端插值，保持末位舍入行为。
    result=np.where(weight>=.5,upper-(upper-lower)*(1-weight),lower+(upper-lower)*weight)
    result[:,count==0]=np.nan
    return result



def hac(values,lag):
    return hac_lags(values,(lag,))[lag]


def hac_lags(values,lags=(1,5,10)):
    """共享中心化和滞后积，保留每个 lag 原有累加顺序及缺失位置。"""
    values=np.asarray(values,float)
    if len(values)<2:return {lag:np.nan for lag in lags}
    finite=np.isfinite(values); n=int(finite.sum())
    if n<2:return {lag:np.nan for lag in lags}
    centered=np.where(finite,values-np.nanmean(values),0)
    base=float(centered@centered/n)
    products=[float(centered[k:]@centered[:-k]/n) for k in range(1,min(max(lags),len(values)-1)+1)]
    result={}
    for lag in lags:
        variance=base
        for k in range(1,min(lag,len(values)-1)+1):variance+=2*(1-k/(lag+1))*products[k-1]
        result[lag]=float(np.sqrt(max(0,variance)/n))
    return result


def summarize_history(daily):
    keys=['direction','descriptor','analysis','target','stratum','stratum_group','peak_group']
    measures=['pearson','spearman','controlled_rank_correlation','mean_return','mean_absolute_return',
              'centered_mean_return','within_day_std','up_probability','conditional_up','conditional_down']
    result=[]
    dates=daily.date.to_numpy();unique_dates=pd.unique(dates)
    quarter_map={d:str(pd.Period(d,freq='Q')) for d in unique_dates}
    periods=['all',*dict.fromkeys(d[:4] for d in unique_dates),*dict.fromkeys(quarter_map.values())]
    numeric=[metric for metric in measures if metric in daily]
    for identity,indices in daily.groupby(keys,dropna=False,sort=False).indices.items():
        part=daily.iloc[indices][['date',*numeric]].sort_values('date')
        group_dates=part.date.to_numpy();years=np.asarray([d[:4] for d in group_dates])
        quarters=np.asarray([quarter_map[d] for d in group_dates])
        values={metric:part[metric].to_numpy(float) for metric in numeric}
        for period in periods:
            mask=np.ones(len(part),bool) if period=='all' else years==period if len(period)==4 else quarters==period
            if not mask.any():continue
            for metric in numeric:
                v=values[metric][mask];good=np.isfinite(v)
                row=dict(zip(keys,identity));row.update(period=period,metric=metric,days=int(good.sum()),
                    date_equal_mean=float(v[good].mean()) if good.any() else np.nan,
                    across_day_std=float(v[good].std(ddof=1)) if good.sum()>1 else np.nan)
                row.update({f'hac_se_lag_{lag}':se for lag,se in hac_lags(v).items()})
                result.append(row)
    return pd.DataFrame(result)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--input',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    paths=sorted(args.input.glob('day=*/return_diagnostics.parquet'))
    if not paths: raise ValueError('no complete day diagnostics')
    args.output.mkdir(parents=True,exist_ok=False)
    summarize_history(pd.concat([pd.read_parquet(p) for p in paths],ignore_index=True)).to_parquet(args.output/'period_summary.parquet',index=False)
