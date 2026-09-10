#!/usr/bin/env python3
"""独立核对日期等权与 HAC 汇总，导出全历史研究所需的可审阅附表。"""
from __future__ import annotations
import argparse
from pathlib import Path
import subprocess
import time
import warnings

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from run_cancel_phase_prescreen import ROOT,read_json,write_json,load_contract,file_hash
from verify_cancel_phase_prescreen import check_guard
from algobench.cancel_phase_prescreen import descriptor_names,DIRECTIONS

RAW_KEYS=['direction','descriptor','analysis','target','stratum','stratum_group','peak_group']
RAW_METRICS=['pearson','spearman','controlled_rank_correlation','mean_return','mean_absolute_return',
             'centered_mean_return','within_day_std','up_probability','conditional_up','conditional_down']
MODEL_KEYS=['split','direction','direction_state','descriptor','model']
MODEL_METRICS=['pearson','spearman','mean_squared_error']


def reference_statistics(values):
    """组×日期×指标；缺失观察保留位置，按实际有效日计数缩放 Bartlett 方差。"""
    valid=np.isfinite(values);n=valid.sum(axis=1)
    mean=np.divide(np.where(valid,values,0).sum(axis=1),n,out=np.full(n.shape,np.nan),where=n>0)
    residual=np.where(valid,values-mean[:,None,:],0)
    squares=(residual*residual).sum(axis=1)
    sd=np.sqrt(np.divide(squares,n-1,out=np.full(n.shape,np.nan),where=n>1))
    result={'days':n,'date_equal_mean':mean,'across_day_std':sd}
    for lag in (1,5,10):
        variance=squares.copy()
        for k in range(1,min(lag,values.shape[1]-1)+1):
            variance+=2*(1-k/(lag+1))*(residual[:,k:]*residual[:,:-k]).sum(axis=1)
        result[f'hac_se_lag_{lag}']=np.sqrt(np.divide(np.maximum(variance,0),n*n,out=np.full(n.shape,np.nan),where=n>1))
    return result


def verify_summary(daily,summary,keys,metrics):
    if daily.duplicated([*keys,'date']).any() or summary.duplicated([*keys,'period','metric']).any():
        raise ValueError('duplicate summary identity')
    codes,unique=pd.factorize(pd.MultiIndex.from_frame(daily[keys]),sort=False)
    dates=np.sort(daily.date.unique());positions=pd.Index(dates).get_indexer(daily.date)
    values=np.full((len(unique),len(dates),len(metrics)),np.nan)
    values[codes,positions]=daily[metrics].to_numpy(float)
    presence=np.zeros((len(unique),len(dates)),bool);presence[codes,positions]=True
    summary_groups=unique.get_indexer(pd.MultiIndex.from_frame(summary[keys]))
    metric_indices=pd.Index(metrics).get_indexer(summary.metric)
    if np.any(summary_groups<0) or np.any(metric_indices<0):raise ValueError('unknown summary identity')
    quarters=np.asarray([str(pd.Period(day,freq='Q')) for day in dates])
    errors={};checked=0
    for period in summary.period.unique():
        mask=np.ones(len(dates),bool) if period=='all' else np.asarray([d.startswith(period) for d in dates]) if len(period)==4 else quarters==period
        if not mask.any():raise ValueError('summary period outside calendar')
        exists=presence[:,mask];patterns,inverse=np.unique(exists,axis=0,return_inverse=True)
        expected={k:np.full((len(unique),len(metrics)),np.nan) for k in
                  ('days','date_equal_mean','across_day_std','hac_se_lag_1','hac_se_lag_5','hac_se_lag_10')}
        for pattern_index,pattern in enumerate(patterns):
            groups=np.flatnonzero(inverse==pattern_index)
            if not pattern.any():continue
            stats=reference_statistics(values[groups][:,mask][:,pattern])
            for key,array in stats.items():expected[key][groups]=array
        take=np.flatnonzero(summary.period.eq(period).to_numpy())
        if len(take)!=int(exists.any(axis=1).sum())*len(metrics):raise ValueError('incomplete period metrics')
        for key in expected:
            if key not in summary:continue
            actual=summary[key].to_numpy()[take]
            want=expected[key][summary_groups[take],metric_indices[take]]
            np.testing.assert_allclose(actual,want,atol=2e-12,rtol=2e-10,equal_nan=True,err_msg=f'{period}/{key}')
            finite=np.isfinite(actual)&np.isfinite(want)
            errors[key]=max(errors.get(key,0.),float(np.max(abs(actual[finite]-want[finite]))) if finite.any() else 0.)
        checked+=len(take)
    return dict(rows=checked,max_absolute_error=errors,passed=True)


def validate_fit_manifest(fits,model_daily,c):
    keys=['split','direction','direction_state','descriptor','model']
    frame=pd.DataFrame(fits)
    expected=pd.MultiIndex.from_product([['2024_to_2025','2024_2025_to_2026H1'],DIRECTIONS,
        ['return_5m','volume_imbalance'],descriptor_names(),c['history_models']],names=keys)
    actual=pd.MultiIndex.from_frame(frame[keys])
    if actual.has_duplicates or len(expected.difference(actual)) or len(actual)!=len(expected):raise ValueError('model family inventory incomplete')
    for row in fits:
        if row['status']!='fitted':raise ValueError('model fit needs explicit insufficient-sample review')
        boundary='2025-01-01' if row['split']=='2024_to_2025' else '2026-01-01'
        if not row['training_end']<boundary<=row['evaluation_start']:raise ValueError('model time boundary violation')
        for key in ('x_center','x_scale','s_center','s_scale','d_center','d_scale','shape_cuts'):
            if not np.isfinite(row['transform'][key]).all():raise ValueError('nonfinite fitted transform')
        if not np.isfinite(row['coefficients']).all():raise ValueError('nonfinite model coefficients')
    expected_rows=(243+116)*3*2*len(descriptor_names())*len(c['history_models'])
    if len(model_daily)!=expected_rows or model_daily.duplicated([*keys,'date']).any():raise ValueError('model daily inventory incomplete')
    joined=model_daily.merge(frame[keys+['training_count','test_count']],on=keys,validate='many_to_one',suffixes=('','_fit'))
    for key in ('training_count','test_count'):
        if not joined[key].eq(joined[key+'_fit']).all():raise ValueError('model sample metadata mismatch')
    if (joined.common_sample_loss<0).any():raise ValueError('negative model sample loss')
    return dict(passed=True,fits=len(fits),daily_rows=len(model_daily),scope='all fit identities, date boundaries, finite transforms and daily metadata')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root',type=Path,required=True);parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True);args=parser.parse_args()
    r=args.run_root;out=r/'review';out.mkdir(exist_ok=False);args.hot.mkdir(parents=True,exist_ok=True)
    if (r/'_SUCCESS').exists():raise ValueError('sealed result is immutable')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=args.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():raise ValueError('review checkout mismatch')
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    if not read_json(r/'acceptance/day_acceptance.json')['passed']:raise ValueError('day acceptance incomplete')
    check_guard(read_json(r/'acceptance/attempts/r02/guard_manifest.json'))
    completion=read_json(r/'output/history_completion.json')
    for name,digest in completion['summary_files'].items():
        if file_hash(r/'output'/name)!=digest:raise ValueError('summary source hash mismatch')
    started=time.monotonic();proofs=[];export=[];common=[]
    for direction in DIRECTIONS:
        write_json(args.hot/'progress.json',dict(stage='independent_period_summary',direction=direction))
        daily=pd.read_parquet(r/'output/daily_return_diagnostics.parquet',filters=[('direction','=',direction)])
        summary=pd.read_parquet(r/'output/period_summary.parquet',filters=[('direction','=',direction)])
        proofs.append(dict(direction=direction,**verify_summary(daily,summary,RAW_KEYS,RAW_METRICS)))
        wanted=summary.loc[summary.period.isin(['all','2024','2025','2026'])]
        export.append(wanted)
        paired=daily.loc[daily.analysis.eq('correlation')].copy();paired['year']=paired.date.str[:4]
        common.append(paired.groupby(['direction','descriptor','target','year'],dropna=False)[
            ['spearman','same_sample_raw_rank_correlation','controlled_rank_correlation','count','common_count','common_sample_loss']].mean().reset_index())
        del daily,summary
    pd.concat(export,ignore_index=True).to_parquet(out/'annual_research_tables.parquet',index=False);del export
    pd.concat(common,ignore_index=True).to_csv(out/'same_sample_annual.csv',index=False)
    write_json(args.hot/'progress.json',dict(stage='independent_model_summary'))
    daily=pd.read_parquet(r/'output/model_daily.parquet');summary=pd.read_parquet(r/'output/model_period_summary.parquet')
    model_proofs=[]
    for split in daily.split.unique():
        d=daily.loc[daily.split.eq(split)];s=summary.loc[summary.split.eq(split)]
        model_proofs.append(dict(split=split,**verify_summary(d,s,MODEL_KEYS,MODEL_METRICS)))
    fits=read_json(r/'output/model_fits.json');fit_proof=validate_fit_manifest(fits,daily,c)
    summary.loc[summary.period.eq('all')].to_csv(out/'model_comparison.csv',index=False)
    losses=daily.groupby(['split','direction','direction_state','model'])[['count','common_sample_loss']].mean().reset_index()
    losses.to_csv(out/'model_coverage.csv',index=False)
    write_json(out/'cross_day_verification.json',dict(passed=True,revision=head,contract_hash=c['contract_hash'],
        summary=proofs,model_summary=model_proofs,fit_manifest=fit_proof,seconds=time.monotonic()-started,
        outstanding='training-only numerical transform reference and research interpretation'))
    write_json(args.hot/'progress.json',dict(stage='cross_day_summary_verified'))


if __name__=='__main__':main()
