#!/usr/bin/env python3
"""由日级持久输入核对全部模型预处理，并独立重拟合预先指定的模型参考组。"""
from __future__ import annotations
import argparse
from collections import OrderedDict
from pathlib import Path
import subprocess
import time
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from scipy.stats import rankdata
from run_cancel_phase_prescreen import ROOT,read_json,write_json,load_contract
from algobench.cancel_phase_prescreen import descriptor_names,DIRECTIONS
from evaluate_cancel_phase_prescreen import CONTROLS,LABEL
from cancel_phase_prescreen_history import HistoryProjectionStore

REFERENCE_INDICES=(0,4,8,12,16,20,24,60,96,102)


def reference_transform(x,s,d,knots):
    scale=np.std(x,axis=0);scale=np.where(scale>0,scale,1.)
    return dict(x_center=np.mean(x,axis=0).tolist(),x_scale=scale.tolist(),s_center=float(np.mean(s)),
                s_scale=float(np.std(s)) or 1.,d_center=float(np.mean(d)),d_scale=float(np.std(d)) or 1.,
                shape_cuts=np.quantile(s,knots).tolist())


def design(x,s,d,t,model):
    values=[np.ones((len(s),1))]
    if model!='S':values.append((x-np.asarray(t['x_center']))/np.asarray(t['x_scale']))
    if model!='X':
        shape=np.column_stack([s-t['s_center'],*[np.maximum(0,s-cut) for cut in t['shape_cuts']]])/t['s_scale']
        values.append(shape)
        if model=='X+S+S*D':values.append(shape*((d-t['d_center'])/t['d_scale'])[:,None])
    return np.column_stack(values)


def metrics(prediction,actual,minimum=30):
    if len(actual)<minimum:return dict(pearson=np.nan,spearman=np.nan,mean_squared_error=np.nan)
    def correlation(a,b):
        a=a-a.mean();b=b-b.mean();scale=np.linalg.norm(a)*np.linalg.norm(b)
        return float(np.dot(a,b)/scale) if scale else np.nan
    return dict(pearson=correlation(prediction,actual),spearman=correlation(rankdata(prediction),rankdata(actual)),
                mean_squared_error=float(np.mean((prediction-actual)**2)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root',type=Path,required=True);parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True);args=parser.parse_args();r=args.run_root
    if (r/'_SUCCESS').exists():raise ValueError('sealed result is immutable')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=args.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():raise ValueError('model reference checkout mismatch')
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml');started=time.monotonic()
    inventory=read_json(r/'acceptance/day_inventory.json')
    if len(inventory)!=601 or not read_json(r/'review/cross_day_verification.json')['passed']:raise ValueError('prior validation incomplete')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    store=HistoryProjectionStore(args.hot/'model-projections')
    with store:
        for i,row in enumerate(inventory):
            day=r/row['artifact_root']/'output'/('day='+row['date'])
            table=pq.read_table(day/'factor_diagnostics.parquet',columns=['date','code','direction',*descriptor_names(),'eligible_orders'])
            for side in DIRECTIONS:store.append('factors_'+side,table.filter(pc.equal(table['direction'],side)))
            columns=['date','code',*[v for v in CONTROLS if v not in ('log_orders','cancel_relative_intensity')],'return_5m','volume_imbalance']
            store.append('markets',pq.read_table(day/'market_states.parquet',columns=columns))
            store.append('labels',pq.read_table(day/'evaluation_labels.parquet',columns=['date','code',LABEL]))
            if i%10==0:write_json(args.hot/'progress.json',dict(stage='prepare_model_reference',completed_days=i+1,total=601))
    market=store.read('markets');labels=store.read('labels')
    fits=read_json(r/'output/model_fits.json');lookup={}
    for row in fits:lookup.setdefault((row['direction'],row['split'],row['direction_state'],row['descriptor']),[]).append(row)
    observed=pd.read_parquet(r/'output/model_daily.parquet').set_index(['direction','split','direction_state','descriptor','model','date'])
    chosen={descriptor_names()[i] for i in REFERENCE_INDICES};records=[];transforms=0;model_count=0
    max_prediction_error=0.;max_metric_error=0.
    for side in DIRECTIONS:
        factors=store.read('factors_'+side)
        part=factors.merge(market,on=['date','code'],validate='one_to_one').merge(labels,on=['date','code'],validate='one_to_one')
        del factors
        part=part.sort_values(['date','code']);part['log_orders']=np.log1p(part.eligible_orders)
        dates=part.date.to_numpy();years=np.asarray([date[:4] for date in dates]);y=part[LABEL].to_numpy(float)
        controls=part[list(CONTROLS)].to_numpy(float)
        for split,training,testyear in [('2024_to_2025',['2024'],'2025'),('2024_2025_to_2026H1',['2024','2025'],'2026')]:
            train_year=np.isin(years,training);test_year=(years==testyear)&(dates<='2026-06-30')
            for state in ('return_5m','volume_imbalance'):
                d=part[state].to_numpy(float);x=np.column_stack([controls,d]);finite=np.isfinite(x).all(axis=1)&np.isfinite(y)
                cache=OrderedDict()
                for name in descriptor_names():
                    s=part[name].to_numpy(float);common=finite&np.isfinite(s);train=common&train_year;test=common&test_year
                    key=np.packbits(train).tobytes()
                    if key not in cache:
                        tx=x[train];td=d[train]
                        base=reference_transform(tx,np.zeros(len(tx)),td,c['model_shape_knots'])
                        cache[key]=(tx,td,base)
                        if len(cache)>4:cache.popitem(last=False)
                    tx,td,base=cache[key];cache.move_to_end(key)
                    st=s[train];t={**base,'s_center':float(st.mean()),'s_scale':float(st.std()) or 1.,'shape_cuts':np.quantile(st,c['model_shape_knots']).tolist()}
                    bundle=lookup[(side,split,state,name)]
                    for fit in bundle:
                        if fit['training_count']!=int(train.sum()) or fit['test_count']!=int(test.sum()):raise ValueError('model common sample mismatch')
                        if fit['training_end']!=str(dates[train][-1]) or fit['evaluation_start']!=str(dates[test][0]):raise ValueError('model date source mismatch')
                        for field,want in t.items():np.testing.assert_allclose(fit['transform'][field],want,rtol=2e-12,atol=2e-12,err_msg=field)
                        transforms+=1
                        if name not in chosen:continue
                        a=design(tx,st,td,t,fit['model']);beta,_,rank,_=np.linalg.lstsq(a,y[train],rcond=None);del a
                        evaluation_dates=np.unique(dates[test]);check_dates=evaluation_dates[[0,len(evaluation_dates)//2,-1]]
                        for date in check_dates:
                            take=test&(dates==date);matrix=design(x[take],s[take],d[take],t,fit['model'])
                            prediction=matrix@beta;stored_prediction=matrix@np.asarray(fit['coefficients'])
                            np.testing.assert_allclose(stored_prediction,prediction,rtol=1e-7,atol=1e-10)
                            max_prediction_error=max(max_prediction_error,float(np.max(abs(stored_prediction-prediction))))
                            want=metrics(prediction,y[take],c['minimum_cell_count']);actual=observed.loc[(side,split,state,name,fit['model'],date)]
                            if int(actual['count'])!=int(take.sum()):raise ValueError('model evaluated sample mismatch')
                            for metric,value in want.items():
                                np.testing.assert_allclose(actual[metric],value,rtol=1e-7,atol=1e-10,equal_nan=True)
                                if np.isfinite(value):max_metric_error=max(max_metric_error,float(abs(actual[metric]-value)))
                        records.append(dict(direction=side,split=split,direction_state=state,descriptor=name,model=fit['model'],rank=int(rank),dates=check_dates.tolist()))
                        model_count+=1
                    write_json(args.hot/'progress.json',dict(stage='model_reference',direction=side,split=split,state=state,transforms=transforms,reference_models=model_count))
        del part
    write_json(r/'review/model_numeric_reference.json',dict(passed=True,revision=head,contract_hash=c['contract_hash'],
        transforms_verified=transforms,reference_models=model_count,reference_dates_per_model=3,
        selected_descriptor_indices=list(REFERENCE_INDICES),selection='fixed descriptor positions, independent of returns',
        max_prediction_error=max_prediction_error,max_metric_error=max_metric_error,seconds=time.monotonic()-started,
        references=records,projection_root=str(store.root)))
    write_json(args.hot/'progress.json',dict(stage='model_numeric_reference_complete',transforms=transforms,reference_models=model_count))


if __name__=='__main__':main()
