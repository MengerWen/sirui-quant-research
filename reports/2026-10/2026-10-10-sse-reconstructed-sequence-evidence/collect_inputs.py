"""Collect complete numeric code ranges through the bounded research gateway.

Reference members seed the first 80-code page and adaptive width. Every numeric
code between consecutive page boundaries is retained, so actual channel members
are determined from the returned data rather than the reference stock pool.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.paths import ensure_reuse_paths
ensure_reuse_paths()
import pandas as pd
from algobench.config import load_config
from algobench.formal_reference import load_formal_universe
from snapshot.io import TABLE_COLUMNS, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
from snapshot import bounded_page_io as bounded

NARROW={'trade':('seq','channel_no','code','side','bid_id','ask_id','data_time'),
        'order':('seq','channel_no','code','order_id','data_time'),
        'cancel':('seq','channel_no','code','data_time')}
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def write(p,x):p.write_text(json.dumps(x,indent=2,allow_nan=False)+'\n',encoding='utf-8')

def collect(day,market,out,budget_path,*,seed_market=None,fields_mode='flow',bounds=None,codes_file=None):
    out.mkdir(parents=True,exist_ok=True)
    fields=({t:('code','channel_no') for t in NARROW} if fields_mode=='membership'
        else TABLE_COLUMNS if market=='XSHE' else NARROW)
    bounds=bounds or ((0,399999) if market=='XSHE' else (400000,999999))
    cfg=load_config(ROOT/'因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml')
    pool=load_formal_universe(cfg,[day],exchanges=(seed_market or market,))
    seed=sorted(pool.code.astype(str).unique().tolist())
    if codes_file:seed=sorted(json.loads(codes_file.read_text()))
    seed=[c for c in seed if bounds[0]<=int(c)<=bounds[1]]
    if not seed:raise ValueError('range has no pagination seed codes')
    plan=QueryPlan.for_research(day,seed,tables=('order','trade','cancel'),
        columns_by_table=fields,data_time_upper_bound=f'{day} 09:35:00')
    budget=json.loads(budget_path.read_text()) if budget_path.exists() else dict(
        market=market,query_count=0,bytes_read=0,read_rows=0,retained_rows=0,
        discarded_rows=0,max_queries=300 if market=='XSHE' else 150,
        max_bytes=9_000_000_000 if market=='XSHE' else 4_000_000_000)
    assert budget['market']==market
    real_read=bounded._read_one
    def accounted(spec,**kw):
        if budget['query_count']>=budget['max_queries'] or budget['bytes_read']+(64<<20)+1>budget['max_bytes']:
            raise RuntimeError('AUTHORIZED_QUERY_BUDGET_EXHAUSTED '+json.dumps(budget))
        metrics=kw['metrics'];before=asdict(metrics);start=time.perf_counter()
        try:return real_read(spec,**kw)
        finally:
            delta={k:getattr(metrics,k)-before[k] for k in ('query_count','bytes_read','read_rows','retained_rows')}
            for k,v in delta.items():budget[k]+=v
            budget['discarded_rows']=budget['read_rows']-budget['retained_rows']
            row=dict(date=day,market=market,table=spec.table,code_range=spec.code_range,
                elapsed_seconds=time.perf_counter()-start,**delta)
            with (out/'queries.jsonl').open('a') as f:f.write(json.dumps(row)+'\n')
            write(budget_path,budget)
            print(json.dumps(row),flush=True)
    bounded._read_one=accounted
    start=time.perf_counter();files=[]
    for table in plan.tables:
        manifest=out/f'{table}-complete.json'
        if manifest.exists():
            m=json.loads(manifest.read_text());assert m['date']==day and m['fields']==list(fields[table])
            for item in m['files']:assert sha(Path(item['path']))==item['sha256']
            files+=m['files'];continue
        position=0;left=bounds[0];width=80;page_no=0;items=[]
        while position<len(seed):
            selected=seed[position:position+width];position+=len(selected)
            right=bounds[1] if position==len(seed) else (int(selected[-1])+int(seed[position]))//2
            codes=tuple(f'{n:06}' for n in range(left,right+1))
            spec=replace(plan.code_range_spec(table,selected),codes=codes,
                code_range=(f'{left:06}',f'{right:06}'),data_time_intervals=())
            path=out/f'{table}-page-{page_no:04}.parquet';receipt=path.with_suffix('.json')
            if receipt.exists():
                r=json.loads(receipt.read_text());assert r['code_range']==list(spec.code_range) and sha(path)==r['sha256']
            else:
                metrics=StreamMetrics();frames=load_table_code_range(spec,arrow_threads=4,metrics=metrics)
                frame=pd.concat(list(frames.values()),ignore_index=True) if frames else pd.DataFrame(columns=fields[table])
                if len(frame) and 'data_time' in frame and pd.to_datetime(frame.data_time).ge(f'{day} 09:35:00').any():raise ValueError('noncausal input')
                frame.to_parquet(path,index=False)
                r=dict(path=str(path),sha256=sha(path),bytes=path.stat().st_size,rows=len(frame),
                    actual_codes=int(frame.code.nunique()),code_range=list(spec.code_range),metrics=asdict(metrics),seed_count=len(selected))
                write(receipt,r)
            items.append(r)
            m=r['metrics'];limits=[512]
            if m['bytes_read']:limits.append(int((48<<20)*len(selected)/m['bytes_read']))
            if m['read_rows']:limits.append(int(800000*len(selected)/m['read_rows']))
            width=max(1,min(limits));left=right+1;page_no+=1
        write(manifest,dict(date=day,market=market,fields=list(fields[table]),files=items,numeric_bounds=bounds))
        files+=items
    write(out/'receipt.json',dict(date=day,market=market,window_end_exclusive='09:35:00',
        fields={k:list(v) for k,v in fields.items()},reference_seed_codes=seed,
        membership='all observed codes within complete nonoverlapping numeric ranges',bounds=bounds,
        files=files,wall_seconds=time.perf_counter()-start,budget=budget,
        scientific_sha256=sha(Path(__file__)),revision=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()))

def load(root,table):
    m=json.loads((Path(root)/f'{table}-complete.json').read_text())
    return pd.concat([pd.read_parquet(r['path']) for r in m['files']],ignore_index=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--date',required=True)
    p.add_argument('--market',choices=['XSHE','XSHG'],required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--budget',type=Path,required=True);p.add_argument('--seed-market',choices=['XSHE','XSHG'])
    p.add_argument('--fields',choices=['flow','membership'],default='flow');p.add_argument('--bounds',type=int,nargs=2)
    p.add_argument('--codes-file',type=Path)
    a=p.parse_args();collect(a.date,a.market,a.output,a.budget,seed_market=a.seed_market,fields_mode=a.fields,
        bounds=tuple(a.bounds) if a.bounds else None,codes_file=a.codes_file)
