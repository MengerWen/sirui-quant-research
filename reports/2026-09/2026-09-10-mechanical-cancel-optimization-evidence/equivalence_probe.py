"""固定合成输入的完整日包与历史模型对照，不访问真实数据源。"""
from pathlib import Path
import argparse
import os
import sys
import json
import time

parser=argparse.ArgumentParser()
parser.add_argument('--code-root',type=Path,required=True)
parser.add_argument('--repo-root',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
os.environ['SIRUI_REPO_ROOT']=str(args.repo_root)
for name in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):os.environ[name]='1'
sys.path[:0]=[str(args.code_root/'scripts'),str(args.code_root/'因子/algobench/src')]
import numpy as np
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from algobench.cancel_phase_prescreen import Orders,measure_orders,descriptor_names
from run_cancel_phase_prescreen import materialize_day,load_contract
from evaluate_cancel_phase_prescreen import LABEL,summarize_history
from cancel_phase_prescreen_history import diagnostic_models,model_period_summary

rng=np.random.default_rng(20260910);results=[];day='2026-06-30';args.output.mkdir(parents=True,exist_ok=False)
started=time.perf_counter()
for i in range(80):
    n=int(rng.integers(40,180));events=int(rng.integers(0,400))
    orders=Orders(rng.integers(0,280000,n),rng.integers(0,2,n),rng.integers(100,1000,events)*10,rng.integers(0,n,events))
    result=measure_orders(orders,code=f'{i:06}')
    market=dict(price=float(rng.uniform(1,50)),rv=float(rng.random()/100),trade_amount=float(rng.uniform(1,10000)),
                spread_relative=float(rng.random()/100),best_depth=float(rng.uniform(1,5000)),
                price_direction=float(rng.choice([-1,0,1])),volume_imbalance=float(rng.uniform(-1,1)),return_5m=float(rng.normal()/100))
    if i%11==0:market['rv']=np.nan
    result.update(code=f'{i:06}',date=day,market=market,status='observed',quote_mid=np.full(300,market['price']),quote_valid=np.ones(300,bool))
    results.append(result)
measurement_seconds=time.perf_counter()-started
labels=pd.DataFrame(dict(date=day,code=[r['code'] for r in results],**{LABEL:rng.normal(size=len(results))/100}))
contract=load_contract(args.repo_root/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
started=time.perf_counter()
with ThreadPoolExecutor(max_workers=1) as executor:
    factors,markets,diagnostics=materialize_day(results,labels,args.output/'day',contract,executor=executor)
daily_seconds=time.perf_counter()-started
parts=[]
for date in ('2024-01-02','2024-04-01','2025-01-02','2025-04-01','2026-01-05','2026-04-01'):
    f=factors.drop(columns=['age_histogram']).copy();m=markets.drop(columns=['quote_mid_grid','quote_valid_grid']).copy();l=labels.copy();d=diagnostics.copy()
    for frame in (f,m,l,d):frame['date']=date
    if date=='2025-04-01':f[descriptor_names()[2]]=np.nan
    parts.append((f,m,l,d))
f,m,l,d=(pd.concat([part[k] for part in parts],ignore_index=True) for k in range(4))
started=time.perf_counter()
models,fits=diagnostic_models(f,m,l,contract,names=descriptor_names()[:6])
models.to_parquet(args.output/'models.parquet',index=False)
model_period_summary(models).to_parquet(args.output/'model_summary.parquet',index=False)
summarize_history(d.loc[d.descriptor.isin(descriptor_names()[:6])]).to_parquet(args.output/'history_summary.parquet',index=False)
(args.output/'fits.json').write_text(json.dumps(fits,ensure_ascii=False,default=lambda v:v.item()),encoding='utf-8')
(args.output/'timing.json').write_text(json.dumps(dict(measurement_seconds=measurement_seconds,daily_seconds=daily_seconds,
                                                     history_seconds=time.perf_counter()-started)),encoding='utf-8')
print((args.output/'timing.json').read_text())
