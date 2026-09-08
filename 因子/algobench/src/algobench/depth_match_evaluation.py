"""Daily cross-sectional evaluation and independent numerical audits for DM."""
from __future__ import annotations

from collections import Counter
from itertools import combinations
import math
import json

import numpy as np
import pandas as pd

from .depth_match_registry import depth_match_columns
from .interday_count_comparison import daily_cross_sectional_ics

LABEL='ret_intraday_vwap_0944_0945_from_d1_0935_last'
QUANTILES=(0,.005,.01,.25,.5,.75,.99,.995,1)


def average_ranks(values):
    values=np.asarray(values,float); order=np.argsort(values,kind='stable')
    result=np.empty(len(values),float); i=0
    while i<len(order):
        j=i+1
        while j<len(order) and values[order[j]]==values[order[i]]: j+=1
        result[order[i:j]]=(i+1+j)/2
        i=j
    return result


def centered_corr(x,y):
    x=np.asarray(x,float);y=np.asarray(y,float)
    if len(x)<2: return np.nan
    a=x-x.mean();b=y-y.mean(); denominator=float(a@a)*float(b@b)
    return float(a@b)/math.sqrt(denominator) if denominator>0 else np.nan


def nw_summary(values):
    x=np.asarray(values,float);x=x[np.isfinite(x)];n=len(x)
    mean=float(x.mean()) if n else np.nan
    std=float(x.std(ddof=1)) if n>1 else np.nan
    se=np.nan
    if n>=3:
        u=x-mean;variance=float(u@u+u[1:]@u[:-1])/n
        if variance>0:se=math.sqrt(variance/n)
    return dict(mean=mean,std=std,icir=mean/std if std>0 else np.nan,
        ordinary_t=mean/(std/math.sqrt(n)) if std>0 else np.nan,nw_se=se,
        nw_t=mean/se if se>0 else np.nan,ci_low=mean-1.96*se,ci_high=mean+1.96*se,
        positive_fraction=float(np.mean(x>0)) if n else np.nan,valid_days=n)


def deciles(x):
    x=np.asarray(x,float)
    return np.ceil(average_ranks(x)/len(x)*10).astype(int) if len(x) else np.empty(0,int)


def ols(x,y):
    x=np.asarray(x,float);y=np.asarray(y,float);valid=np.isfinite(x)&np.isfinite(y);x=x[valid];y=y[valid]
    result=dict(n=len(x),alpha=np.nan,beta=np.nan,pooled_r=np.nan,r_squared=np.nan,rmse=np.nan,status='not_identifiable')
    if len(x)<2 or np.all(x==x[0]):return result
    dx=x-x.mean();dy=y-y.mean();beta=float(dx@dy/(dx@dx));alpha=float(y.mean()-beta*x.mean())
    residual=y-alpha-beta*x;r=centered_corr(x,y)
    return dict(n=len(x),alpha=alpha,beta=beta,pooled_r=r,r_squared=r*r,
                rmse=float(np.sqrt(np.mean(residual**2))),status='complete')


def periods():
    result=[('full','2024-01-01','2026-06-30'),('2024','2024-01-01','2024-12-31'),
            ('2025','2025-01-01','2025-12-31'),('2026H1','2026-01-01','2026-06-30')]
    for p in pd.period_range('2024Q1','2026Q2',freq='Q'):
        result.append((str(p),str(p.start_time.date()),str(p.end_time.date())))
    for p in pd.period_range('2024-01','2026-06',freq='M'):
        result.append((str(p),str(p.start_time.date()),str(p.end_time.date())))
    return result


def align(panel,labels):
    keys=['date','code']
    if panel.duplicated(keys).any() or labels.duplicated(keys).any():raise ValueError('duplicate stock-day key')
    target=pd.MultiIndex.from_frame(panel[keys]); source=pd.MultiIndex.from_frame(labels[keys])
    if len(target)!=len(source) or set(target)!=set(source):raise ValueError('label stock-day keys differ')
    return panel.merge(labels[keys+[LABEL]],on=keys,how='left',validate='one_to_one')


def evaluate_frames(panel,labels,diagnostics=None):
    columns=depth_match_columns();merged=align(panel,labels)
    if tuple(panel.columns)!=('date','code',*columns):raise ValueError('24-column panel schema differs')
    metadata=pd.DataFrame([dict(formal_column=c,record_id=c,short_alias=c,aggregation=c.rsplit('_',1)[1]) for c in columns])
    daily=[];groups=[];spreads=[];alignment=[];stability=[];audit_rows=[];variance_audits=[];cross=[]
    for day,frame in merged.groupby('date',sort=True):
        label_day=frame[['date','code',LABEL]]
        official=daily_cross_sectional_ics(frame,label_day,metadata,min_names=30,label_columns=[LABEL])
        daily.append(official)
        alignment.append(dict(date=day,target_keys=len(frame),matched_keys=len(frame),
                              valid_labels=int(np.isfinite(frame[LABEL]).sum()),empty_labels=int((~np.isfinite(frame[LABEL])).sum())))
        for row in official.itertuples(index=False):
            c=row.formal_column;x=frame[c].to_numpy(float);y=frame[LABEL].to_numpy(float)
            finite=np.isfinite(x)&np.isfinite(y);x=x[finite];y=y[finite];n=len(x)
            status='missing' if n==0 else 'insufficient' if n<30 else 'constant' if np.ptp(x)==0 or np.ptp(y)==0 else 'evaluable'
            pearson=centered_corr(x,y) if n>=30 else np.nan
            ranks=average_ranks(x); yrank=average_ranks(y)
            rank=centered_corr(ranks,yrank) if n>=30 else np.nan
            v1=np.array([row.pearson_ic,row.rank_ic]);v2=np.array([pearson,rank])
            ok=bool(np.array_equal(np.isnan(v1),np.isnan(v2)) and np.allclose(v1,v2,atol=1e-12,rtol=1e-10,equal_nan=True))
            diff=np.abs(v1-v2);finite_diff=diff[np.isfinite(diff)]
            audit_rows.append(dict(date=day,formal_column=c,n=n,status=status,passed=ok,max_difference=float(finite_diff.max()) if len(finite_diff) else None))
            all_x=frame[c].to_numpy(float);xf=all_x[np.isfinite(all_x)]
            stability.append(dict(date=day,formal_column=c,finite_count=len(xf),zero_count=int(np.sum(xf==0)),
                nonzero_count=int(np.sum(xf!=0)),cross_sectional_std=float(xf.std(ddof=1)) if len(xf)>1 else np.nan,
                constant=bool(len(xf)>0 and np.ptp(xf)==0),paired_count=n))
            official_groups=np.ceil(pd.Series(x).rank(method='average').to_numpy()/n*10).astype(int) if n else np.empty(0,int)
            independent_groups=np.ceil(ranks/n*10).astype(int) if n else np.empty(0,int)
            if not np.array_equal(official_groups,independent_groups):raise ValueError('independent decile assignment differs')
            group_ids=official_groups
            lo,hi=np.quantile(y,[.01,.99]) if n else (np.nan,np.nan)
            winsor=np.clip(y,lo,hi);day_groups=[]
            for g in range(1,11):
                chosen=group_ids==g;yy=y[chosen];count=len(yy)
                # Days below the cross-sectional requirement do not enter return averages.
                eligible=n>=30 and count>0
                entry=dict(date=day,formal_column=c,group=g,n=count,eligible=eligible,
                    mean_return=float(yy.mean()) if eligible else np.nan,
                    var_ddof0=float(yy.var(ddof=0)) if eligible else np.nan,
                    return_percentile=float(np.mean(yrank[chosen]/n)) if eligible else np.nan,
                    median_return=float(np.median(yy)) if eligible else np.nan,
                    winsorized_mean=float(winsor[chosen].mean()) if eligible else np.nan,
                    positive_fraction=float(np.mean(yy>0)) if eligible else np.nan)
                entry['tail_contribution']=entry['mean_return']-entry['winsorized_mean']
                day_groups.append(entry)
            groups.extend(day_groups)
            spread=day_groups[-1]['mean_return']-day_groups[0]['mean_return']
            spreads.append(dict(date=day,formal_column=c,spread=spread,n=n))
            counts=sum(g['n'] for g in day_groups)
            if counts!=n:raise ValueError('group stock count conservation failure')
            if n>=30:
                within=sum(g['n']*g['var_ddof0'] for g in day_groups if g['n'])/n
                between=sum(g['n']*(g['mean_return']-y.mean())**2 for g in day_groups if g['n'])/n
                error=abs(float(y.var())-within-between)
                if not np.isclose(y.var(),within+between,atol=1e-12,rtol=1e-10):raise ValueError('variance decomposition failure')
                endpoints=[y[group_ids==g] for g in (1,10)]
                independent_spread=endpoints[1].mean()-endpoints[0].mean() if all(len(v) for v in endpoints) else np.nan
                if not np.isclose(spread,independent_spread,atol=1e-12,rtol=1e-10,equal_nan=True):raise ValueError('independent spread differs')
                variance_audits.append(dict(date=day,formal_column=c,error=error))
        matrix=frame[list(columns)].replace([np.inf,-np.inf],np.nan).corr(method='spearman')
        for a,b in combinations(columns,2):cross.append(dict(date=day,column_a=a,column_b=b,spearman=matrix.loc[a,b]))
    daily=pd.concat(daily,ignore_index=True)
    for metric in ('pearson_ic','rank_ic'):
        daily[metric+'_rolling20']=daily.groupby('formal_column',sort=False)[metric].transform(lambda s:s.rolling(20,min_periods=10).mean())
        daily[metric+'_cumulative']=daily.groupby('formal_column',sort=False)[metric].cumsum()
    gd=pd.DataFrame(groups);sd=pd.DataFrame(spreads);summary=[];gs=[];ss=[];diag=[];disp=[]
    for name,start,end in periods():
        for c in columns:
            rows=daily.loc[daily.date.between(start,end)&daily.formal_column.eq(c)]
            for metric in ('pearson_ic','rank_ic'):
                summary.append(dict(period=name,start=start,end=end,formal_column=c,metric=metric,
                    effective_stock_days=int(rows.loc[np.isfinite(rows[metric]),'n'].sum()),**nw_summary(rows[metric])))
            returns=sd.loc[sd.date.between(start,end)&sd.formal_column.eq(c)]
            ss.append(dict(period=name,formal_column=c,**nw_summary(returns.spread)))
        selected=gd.loc[gd.date.between(start,end)]
        for (c,g),rows in selected.groupby(['formal_column','group'],sort=False):
            eligible=rows.loc[rows.eligible]
            stats=nw_summary(rows.mean_return)
            base=dict(period=name,formal_column=c,group=int(g))
            gs.append(dict(**base,**stats,stock_days=int(eligible.n.sum()),all_stock_days=int(rows.n.sum()),
                daily_mean_n=float(eligible.n.mean()) if len(eligible) else np.nan))
            disp.append(dict(**base,typical_within_std=float(np.sqrt(eligible.var_ddof0.mean())),mean_return=stats['mean']))
            diag.append(dict(**base,**{field:float(eligible[field].mean()) for field in
                ('return_percentile','median_return','winsorized_mean','tail_contribution','positive_fraction')}))
    distributions={};fits={};coverage=[]
    for c in columns:
        x=merged[c].to_numpy(float);finite=x[np.isfinite(x)]
        distributions[c]=dict(finite_count=len(finite),nan_count=int(np.isnan(x).sum()),zero_count=int(np.sum(finite==0)),
            mean=float(finite.mean()) if len(finite) else np.nan,std=float(finite.std(ddof=1)) if len(finite)>1 else np.nan,
            quantiles={str(q):float(np.quantile(finite,q)) if len(finite) else np.nan for q in QUANTILES})
        fits[c]=ols(x,merged[LABEL].to_numpy(float))
        record=dict(formal_column=c,stock_days=len(x),finite_rate=len(finite)/len(x),nonzero_rate=np.sum(finite!=0)/len(x))
        if diagnostics is not None:
            for key in ('N',c+'__numerator',c+'__observable',c+'__unknown'):
                record[key]=float(diagnostics[key].sum())
            record['unknown_reasons_json']=json.dumps({key.split('__reason__')[-1]:int(diagnostics[key].sum()) for key in diagnostics if key.startswith(c+'__reason__')},sort_keys=True)
        coverage.append(record)
    all_values=merged[list(columns)].replace([np.inf,-np.inf],np.nan)
    correlation=all_values.corr().rename_axis('formal_column').reset_index()
    complete=all_values.dropna().to_numpy(float);effective_rank=np.nan
    if len(complete)>1:
        singular=np.linalg.svd(complete-complete.mean(axis=0),compute_uv=False);energy=singular**2
        if energy.sum()>0:
            prob=energy[energy>0]/energy.sum();effective_rank=float(np.exp(-np.sum(prob*np.log(prob))))
    comparisons=[]
    for a,b in combinations(columns,2):
        subset=all_values[[a,b]].dropna();delta=np.abs(subset[a].to_numpy()-subset[b].to_numpy())
        comparisons.append(dict(column_a=a,column_b=b,common_n=len(delta),equality_rate=float(np.mean(delta==0)) if len(delta) else np.nan,
            mean_absolute_difference=float(delta.mean()) if len(delta) else np.nan,max_absolute_difference=float(delta.max()) if len(delta) else np.nan))
    cs=pd.DataFrame(cross).groupby(['column_a','column_b'],sort=False).spearman.agg(['mean','std','count']).reset_index()
    failures=[r for r in audit_rows if not r['passed']]
    audit=dict(attempts=len(audit_rows),passed=not failures,status_counts=dict(Counter(r['status'] for r in audit_rows)),
        max_difference=max((r['max_difference'] or 0 for r in audit_rows),default=None),failures=failures,rows=audit_rows,
        variance_max_error=max((r['error'] for r in variance_audits),default=None),count_and_group_assignments_exact=True,
        atol=1e-12,rtol=1e-10,rank_algorithm='stable equal-value intervals; centered dot products',
        nw_contract='Bartlett lag=1; finite daily observations concatenated; n<3 or nonpositive variance gives NaN')
    return dict(daily_ic=daily,period_summary=pd.DataFrame(summary),coverage=pd.DataFrame(coverage),
        label_alignment=pd.DataFrame(alignment),stability=pd.DataFrame(stability),decile_daily=gd,
        decile_summary=pd.DataFrame(gs),decile_spread=sd,decile_spread_summary=pd.DataFrame(ss),
        group_diagnostics=pd.DataFrame(diag),group_dispersion=pd.DataFrame(disp),correlation=correlation,
        cross_sectional_correlation=cs,redundancy=dict(complete_stock_days=len(complete),effective_rank=effective_rank,
            method='entropy effective rank of centered common-complete covariance spectrum'),
        definition_pair_comparison=pd.DataFrame(comparisons),ols=fits,distribution=distributions,independent_ic_audit=audit)
