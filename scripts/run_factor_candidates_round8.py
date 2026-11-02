#!/usr/bin/env python3
"""Run the approved round8 correction and bounded reference checks."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import time
import run_factor_candidates_batch1a as base
import numpy as np
import pandas as pd
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.factor_candidates_round8 import corrected_limit_band,RULESET,AGE
from sirui_trading_window import BEIJING,seconds_until_allowed
REPO=base.REPO
PRE=REPO/'PLAN/factor_preregister_candidates_batch1c_v1.yaml'
R7=REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-acceptance.json'
CHECKS=REPO/'research/factor-candidates/reviews/2026-11-02-round7-checks.json'

def source_manifest(root):
    path=root/'values/manifest.json';signed=json.loads(R7.read_text())
    expected=next(r['sha256'] for r in signed['native_control_readback'] if r['path']==str(path))
    if _sha256_file(path)!=expected:raise ValueError('frozen r01 manifest differs')
    m=json.loads(path.read_text())
    if not m['complete'] or m['preregister_sha256']!=_sha256_file(PRE):raise ValueError('frozen preregistration differs')
    return m

def read_part(row,records):
    market=Path(row['path']).name.split('-')[0];f=base.read_checked(row)
    f=f.rename(columns={r['market_columns'][market]:r['variant_id'] for r in records});f['market']=market
    return f

def describe_band(f,column):
    result=[]
    for (year,market),g in f.groupby([f.date.str[:4],f.market],observed=True):
        result.append(dict(year=year,market=market,rows=len(g),
            categories={str(k):int(v) for k,v in g[column].value_counts(dropna=False).items()},
            missing=int(g[column].isna().sum()+g[column].eq('缺失').sum()),unknown=int(g[column].eq('未知').sum())))
    return result

def ruleset_worker(task):
    row,records,root=task;cpu=time.process_time();wall=time.perf_counter()
    f=read_part(row,records);old=f[RULESET].copy();mask=f[AGE].between(1,5)
    f[RULESET]=corrected_limit_band(old,f[AGE])
    pd.testing.assert_series_equal(old.loc[~mask],f.loc[~mask,RULESET])
    assert f.loc[mask,RULESET].eq('无涨跌幅限制').all()
    exceptions=f.loc[mask & ~old.eq('未知'),['date','code',AGE]].copy()
    exceptions['old']=old.loc[exceptions.index].astype('string');exceptions['new']='无涨跌幅限制'
    record=next(r for r in records if r['variant_id']==RULESET)
    output=f[['date','code',RULESET]].rename(columns={RULESET:record['market_columns'][f.market.iloc[0]]})
    saved=base.write_frame(output,Path(root)/Path(row['path']).name);counts=[]
    for label,start,end in [('before','2024-01-02','2026-07-03'),('after','2026-07-06','2026-10-30')]:
        g=f.loc[f.date.between(start,end)];selected=g[RULESET].eq('5%');st=g['VAR-REGIME-RULESET-001-03'].eq('ST或风险警示')
        counts.append(dict(period=label,market=f.market.iloc[0],rows=len(g),five_percent=int(selected.sum()),
            risk_warning=int(st.sum()),risk_warning_in_five_percent=int((selected&st).sum())))
    return dict(file=saved,rows=len(f),first_five=int(mask.sum()),changed=int((~old.eq(f[RULESET])).sum()),
        outside_changed=0,first_five_old_unknown=int((mask&old.eq('未知')).sum()),exceptions=exceptions.to_dict('records'),
        distribution=describe_band(f,RULESET),five_percent=counts,cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall)

def native_readback(root,rows):
    publication=ObjectPublication.for_path(root)
    if publication is None:raise ValueError('native server object verification required')
    checked=[]
    for r in rows:
        actual=publication.readback_sha256(r['path'])
        if actual!=r['sha256']:raise ValueError('native object checksum differs: '+r['path'])
        checked.append(dict(path=r['path'],sha256=actual,bytes=r.get('bytes',Path(r['path']).stat().st_size)))
    return checked

def ruleset(args):
    start=datetime.now(BEIJING).isoformat();wall=time.perf_counter();m=source_manifest(args.source);root=args.root/'values'
    if root.exists():raise ValueError('new RUN_ID must not contain output')
    root.mkdir(parents=True)
    with ProcessPoolExecutor(max_workers=min(args.workers,len(m['files']))) as pool:
        results=list(pool.map(ruleset_worker,[(r,m['records'],str(root)) for r in m['files']]))
    record=next(r for r in m['records'] if r['variant_id']==RULESET);files=[r['file'] for r in results]
    if sum(r['bytes'] for r in files)>128<<20:raise ValueError('RULESET output budget exceeded')
    if source_manifest(args.source)!=m:raise ValueError('r01 input changed during correction')
    for row in m['files']:
        if _sha256_file(row['path'])!=row['sha256']:raise ValueError('r01 values changed')
    manifest=dict(complete=True,code_sha=args.revision,preregister_sha256=_sha256_file(PRE),
        source_manifest_sha256=_sha256_file(args.source/'values/manifest.json'),records=[record],files=files,
        stock_keys_sha256_by_market=m['stock_keys_sha256_by_market'],calendar=m['calendar'],rows=sum(r['rows'] for r in results),
        rule='沪3.3.13第1项、6.6第1项；深3.3.15第1项；2023/2026版相同',frozen_r01_unchanged=True,only_first_five_listing_days_changed=True)
    durable_json(root/'manifest.json',manifest)
    receipt=dict(status='verified',account='wangly',start=start,end=datetime.now(BEIJING).isoformat(),revision=args.revision,
        manifest=manifest,partitions=results,workers=min(args.workers,len(m['files'])),native_threads=1,
        wall_seconds=time.perf_counter()-wall,cpu_seconds=sum(r['cpu_seconds'] for r in results),native_readback=native_readback(args.root,files))
    receipt['native_manifest_readback']=native_readback(args.root,[dict(path=str(root/'manifest.json'),sha256=_sha256_file(root/'manifest.json'))])
    durable_json(args.root/'acceptance.json',receipt)
    base.emit('ruleset_verified',rows=manifest['rows'],first_five=sum(r['first_five'] for r in results),changed=sum(r['changed'] for r in results),seconds=receipt['wall_seconds'])

def inspect_suspensions(args):
    from algobench.anchors.l1_io import read_l1_day_page
    rows=[]
    for table in ['instrument_daily','daily_bar']:
        telemetry=[]
        f=read_l1_day_page(table,day='2025-09-05',lower='000711',upper='000711',exchange='XSHE',inspect_all=True,
            telemetry=telemetry.append,max_rows=10,max_bytes=1<<20)
        candidates=[c for c in f if any(w in c.lower() for w in ['suspend','halt','pause'])]
        rows.append(dict(table=table,date='2025-09-05',code='000711',columns=list(f),
            rows=f.astype(object).where(f.notna(),None).to_dict('records'),suspension_candidates=candidates,telemetry=telemetry))
    result=dict(status='checked',account='wangly',revision=args.revision,at=datetime.now(BEIJING).isoformat(),
        known_suspended_sample='000711/2025-09-05',tables=rows,explicit_suspension_field_found=any(r['suspension_candidates'] for r in rows))
    durable_json(args.root/'suspension-probe.json',result);base.emit('suspension_probe',field_found=result['explicit_suspension_field_found'])

def postclose(args):
    from snapshot.query_plan import QueryPlan
    from snapshot.io import DataTimeInterval,load_table_code_range,StreamMetrics
    signed=json.loads(CHECKS.read_text());results=[]
    for code,day in [('688041','2026-07-03'),('600000','2026-07-07')]:
        telemetry=StreamMetrics();wall=time.perf_counter()
        plan=QueryPlan.for_research(day,[code],tables=('trade',),columns_by_table={'trade':('code','data_time','price','qty')},
            data_time_intervals_by_table={'trade':(DataTimeInterval(day+' 15:00:00',day+' 15:35:00'),)})
        frames=load_table_code_range(plan.code_range_spec('trade',[code]),arrow_threads=4,metrics=telemetry)
        f=pd.concat(list(frames.values()),ignore_index=True) if frames else pd.DataFrame(columns=['code','data_time','price','qty'])
        f['data_time']=pd.to_datetime(f.data_time)
        comparison=next(r for r in signed['B2']['comparisons'] if r['date']==day and r['code']==code)
        late=f.loc[f.data_time.between(pd.Timestamp(day+' 15:05:00'),pd.Timestamp(day+' 15:30:00'))]
        at_close=np.isclose(late.price.astype(float),float(comparison['close']),rtol=0,atol=1e-6)
        results.append(dict(code=code,date=day,rows=len(f),postclose_rows=len(late),postclose_qty=int(late.qty.sum()),
            postclose_at_close_rows=int(at_close.sum()),all_postclose_at_close=bool(len(late) and at_close.all()),
            min_time=str(f.data_time.min()) if len(f) else None,max_time=str(f.data_time.max()) if len(f) else None,
            raw_prices=sorted(f.price.unique().tolist())[:20],
            samples=[{k:str(v) if isinstance(v,pd.Timestamp) else v for k,v in r.items()} for r in f.head(5).to_dict('records')],
            daily_minutes=comparison,volume_difference_equals_postclose=bool(comparison['delta_volume']==int(late.qty.sum())),
            metrics=vars(telemetry),wall_seconds=time.perf_counter()-wall))
    durable_json(args.root/'postclose.json',dict(status='checked',account='wangly',revision=args.revision,
        at=datetime.now(BEIJING).isoformat(),query_count=2,samples=results,daily_minutes_source_sha256=_sha256_file(CHECKS),
        scope='仅两股票日的逐笔成交记录；不据此推断全表覆盖；不补TPLUSONE、不改计算'))
    base.emit('postclose_checked',queries=2,postclose_rows=[r['postclose_rows'] for r in results])

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('stage',choices=['ruleset','inspect-suspensions','postclose'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--source',type=Path);p.add_argument('--revision',required=True)
    p.add_argument('--workers',type=int,default=16);a=p.parse_args()
    if os.environ.get('USER')!='wangly':raise ValueError('expected wangly')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=a.revision:raise ValueError('execution SHA differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('protected trading window')
    if not 1<=a.workers<=16:raise ValueError('account CPU budget')
    a.root.mkdir(parents=True,exist_ok=True)
    {'ruleset':ruleset,'inspect-suspensions':inspect_suspensions,'postclose':postclose}[a.stage](a)
if __name__=='__main__':main()
