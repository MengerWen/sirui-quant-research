#!/usr/bin/env python3
"""Fetch bounded extra L1 fields and compute frozen offline 1c-1 controls."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import run_factor_candidates_batch1a as base
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.anchors.l1_io import fetch_l1_day
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1c import stock_features,cross_features
from algobench.formal.preregister import load_preregister_document
from sirui_trading_window import BEIJING,seconds_until_allowed

REPO=base.REPO
PRE=REPO/'PLAN/factor_preregister_candidates_batch1c_v1.yaml'
CHECKS=REPO/'research/factor-candidates/reviews/2026-11-02-round7-checks.json'
_RAW=None
_DAYS=None
_FULL_DAYS=None


def preregister():
    pre=load_preregister_document(PRE)
    assert pre['counts']==dict(total=29,market=13,categorical=7,batch_1c_1=16,batch_1c_2=13)
    for r in pre['records']:
        if _sha256_file(REPO/r['source_family']['path'])!=r['source_family']['sha256']:
            raise ValueError('frozen source-family identity differs')
    return pre


def fetch_day(task):
    day,market,total=task
    exchange,ranges,pattern=base.MARKETS[market]
    telemetry=[]
    f=fetch_l1_day('instrument_daily',day=day,exchange=exchange,ranges=ranges,telemetry=telemetry.append)
    if f.empty:raise ValueError('instrument daily source absent: '+day+'/'+market)
    f['code']=f.order_book_id.astype(str).str[:6]
    f=f.loc[f.code.str.fullmatch(pattern),['date','code','board_type','special_type','status']].copy()
    f['instrument_present']=True
    if total:
        s=fetch_l1_day('share_structure',day=day,exchange=exchange,ranges=ranges,telemetry=telemetry.append,
                       columns=('order_book_id','date','circulation_a','total_a'))
        s['code']=s.order_book_id.astype(str).str[:6]
        s=s.rename(columns={'circulation_a':'ratio_circulation_a'}).drop(columns='order_book_id')
        for c in ['ratio_circulation_a','total_a']:s[c]=pd.to_numeric(s[c],errors='coerce').astype(float)
        s['share_present']=True
        f=f.merge(s,on=['date','code'],how='left',validate='one_to_one')
    return f,telemetry


def fetch(args):
    source=json.loads((args.source/'inputs/manifest.json').read_text())
    assert source['complete'] and source['provider']=='DorisL1'
    root=args.root/'inputs';root.mkdir(parents=True,exist_ok=True)
    path=root/'manifest.json'
    contract=dict(days=source['days'],total_a=args.with_total,source_manifest_sha256=_sha256_file(args.source/'inputs/manifest.json'))
    m=json.loads(path.read_text()) if path.exists() else dict(complete=False,files=[],code_sha=args.revision,**contract)
    for k,v in contract.items():
        if m[k]!=v:raise ValueError('extra-input identity changed')
    with ProcessPoolExecutor(max_workers=2) as pool:
        for month in sorted({d[:7] for d in m['days']}):
            old=[r for r in m['files'] if r['month']==month]
            if old:
                for r in old:base.read_checked(r)
                continue
            started=time.perf_counter();parts=[];events=[]
            tasks=[(d,market,args.with_total) for d in m['days'] if d.startswith(month) for market in base.MARKETS]
            for f,e in pool.map(fetch_day,tasks):parts.append(f);events.extend(e)
            row=base.write_frame(pd.concat(parts,ignore_index=True),root/(month+'.parquet'));row['month']=month
            m['files'].append(row)
            m.setdefault('telemetry',[]).append(dict(month=month,queries=len(events),bytes=sum(x['bytes_read'] for x in events),
                max_rows=max(x['read_rows'] for x in events),max_bytes=max(x['bytes_read'] for x in events),
                wall_seconds=time.perf_counter()-started))
            if sum(x['bytes'] for x in m['files'])>1<<30:raise ValueError('1c input budget exceeded')
            durable_json(path,m);base.emit('input_month',month=month,rows=row['rows'],queries=len(events))
    m['complete']=True;durable_json(path,m)


def load_inputs(args):
    raw,days=base.load_inputs(SimpleNamespace(root=args.source))
    extra=json.loads((args.root/'inputs/manifest.json').read_text())
    assert extra['complete'] and extra['days']==days
    fields=pd.concat([base.read_checked(r) for r in extra['files']],ignore_index=True)
    raw=raw.merge(fields,on=['date','code'],how='left',validate='one_to_one')
    full=json.loads(CHECKS.read_text())['B3']
    assert base.content_hash(full['calendar'])==full['calendar_sha256']
    return raw,days,full['calendar']


def worker(codes):
    started=time.process_time();parts=[]
    for code in codes:
        f=_RAW.loc[code].set_index('date').reindex(_DAYS)
        values=stock_features(f,_FULL_DAYS)
        values['date']=_DAYS;values['code']=code
        parts.append(values.loc[f.pool.fillna(False).to_numpy()])
    return pd.concat(parts,ignore_index=True),time.process_time()-started


def compute(args):
    global _RAW,_DAYS,_FULL_DAYS
    pre=preregister();started=time.perf_counter();raw,days,full=load_inputs(args)
    if args.month:
        end=max(d for d in days if d.startswith(args.month))
        days=[d for d in days if d<=end];raw=raw.loc[raw.date.le(end)]
    _RAW=base.lifecycle_grid(raw,days).set_index('code',drop=False);_DAYS=days;_FULL_DAYS=full
    codes=sorted(_RAW.index.unique());parts=[];cpu=0.;stock_started=time.perf_counter()
    chunks=[list(c) for c in np.array_split(codes,args.workers*4) if len(c)]
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=mp.get_context('fork')) as pool:
        for f,c in pool.map(worker,chunks):parts.append(f);cpu+=c
    f=pd.concat(parts,ignore_index=True)
    stock_wall=time.perf_counter()-stock_started
    f=base.attach_industry(f,args.reference)
    f=cross_features(f)
    if args.month:f=f.loc[f.date.str.startswith(args.month)]
    records=[r for r in pre['records'] if r['batch']=='1c-1']
    blocked={r['variant_id']:'缺已签收完整停牌历史或09:35前复牌/可交易状态；不以无成交替代' for r in records if 'REOPEN' in r['variant_id']}
    blocked['VAR-REGIME-RULESET-001-04']='special_type/status未提供已核退市整理语义及事前状态证明'
    extra=json.loads((args.root/'inputs/manifest.json').read_text())
    if not extra['total_a']:blocked['VAR-FLOAT-SUPPLY-001-04']='L1 total_a字段/单位/同版本合同未通过小查询准入'
    active=[r for r in records if r['variant_id'] not in blocked]
    for r in active:
        c=r['variant_id']
        if 'categorical' in r:
            unknown=set(f[c].dropna())-set(r['categorical']['values'])
            if unknown:raise ValueError('unexpected native category: '+str(unknown))
            f[c]=pd.Categorical(f[c],categories=r['categorical']['values'],ordered=False)
        else:
            f[c]=f[c].replace([np.inf,-np.inf],np.nan)
            if not f[c].notna().any():raise ValueError('entire numeric variant absent: '+c)
    f=f.sort_values(['date','code']).reset_index(drop=True)
    root=args.root/('pilot' if args.month else 'values');root.mkdir(parents=True,exist_ok=True)
    files=[]
    for market in base.MARKETS:
        part=f.loc[f.code.str.startswith(('0','3') if market=='szse' else '6'),['date','code']+[r['variant_id'] for r in active]].copy()
        part=part.rename(columns={r['variant_id']:r['market_columns'][market] for r in active})
        for year,g in part.groupby(part.date.str[:4]):files.append(base.write_frame(g.reset_index(drop=True),root/(market+'-'+year+'.parquet')))
    m=dict(complete=True,files=files,records=active,blocked=blocked,calendar=days,cutoff=max(days),rows=len(f),
        code_sha=args.revision,preregister_sha256=_sha256_file(PRE),input_manifest_sha256=_sha256_file(args.root/'inputs/manifest.json'),
        source_manifest_sha256=_sha256_file(args.source/'inputs/manifest.json'),reference_manifest_sha256=_sha256_file(args.reference/'manifest.json'),
        full_calendar_sha256=base.content_hash(full),pilot_month=args.month,
        stock_keys_sha256_by_market={market:{d:base.content_hash(sorted(g.code)) for d,g in f.loc[f.code.str.startswith(('0','3') if market=='szse' else '6')].groupby('date')} for market in base.MARKETS},
        categorical={r['variant_id']:r['categorical'] for r in active if 'categorical' in r},
        at=datetime.now(BEIJING).isoformat(),workers=args.workers,native_threads=1,stock_cpu_seconds=cpu,
        stock_wall_seconds=stock_wall,wall_seconds=time.perf_counter()-started,
        universe_rule='1a inclusive listing intervals; SSE same-day instrument membership; SZSE intervals; missing raw rows propagate')
    if sum(r['bytes'] for r in files)>1<<30:raise ValueError('1c output budget exceeded')
    durable_json(root/'manifest.json',m)
    base.emit('computed',root=str(root),rows=len(f),columns=len(active),blocked=blocked,wall_seconds=m['wall_seconds'])


def run(args):
    fetch(args)
    args.month='2024-01'
    compute(args)
    import verify_factor_candidates_batch1c as verifier
    m,f=verifier.load_panel(args.root/'pilot')
    checks=verifier.describe(m,f)
    checks['pool']=verifier.verify_formal_pool(m,f)
    checks['rows']=len(f);checks['columns']=len(m['records'])
    assert len(m['records'])==(11 if args.with_total else 10)
    for r in m['records']:
        if 'categorical' not in r:
            assert f[r['variant_id']].notna().any(),r['variant_id']
    durable_json(args.root/'pilot-checks.json',checks)
    base.emit('pilot_checked',rows=len(f),columns=len(m['records']))
    args.month=None
    compute(args)
    command=[sys.executable,'-B',str(REPO/'scripts/verify_factor_candidates_batch1c.py'),
        '--root',str(args.root),'--source',str(args.source),'--reference',str(args.reference),
        '--revision',args.revision,'--workers',str(args.workers)]
    if args.suspension_proof:command+=['--suspension-proof',str(args.suspension_proof)]
    subprocess.run(command,check=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['fetch','compute','run'])
    for name in ['root','source','reference']:p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--month');p.add_argument('--workers',type=int,default=16)
    p.add_argument('--with-total',action='store_true');p.add_argument('--suspension-proof',type=Path)
    a=p.parse_args()
    if os.environ.get('USER')!='wangly':raise ValueError('expected wangly')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=a.revision:raise ValueError('execution revision differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('trading window closed')
    if not 1<=a.workers<=16:raise ValueError('worker budget')
    preregister();pa.set_cpu_count(1);pa.set_io_thread_count(1)
    a.root.mkdir(parents=True,exist_ok=True)
    {'fetch':fetch,'compute':compute,'run':run}[a.stage](a)
if __name__=='__main__':main()
