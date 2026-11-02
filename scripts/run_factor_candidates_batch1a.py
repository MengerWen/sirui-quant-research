#!/usr/bin/env python3
"""Fetch, compute and verify the frozen 33 daily candidate variants on wangly."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time

REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'因子/algobench/src'),str(REPO/'lv2_snapshot_workspace/src')]

import numpy as np
import pandas as pd
import pyarrow as pa
import yaml

from algobench.anchors.l1_io import fetch_l1_day
from algobench.anchors.rqdata_fetch import _atomic_write_parquet, _sha256_file
from algobench.durable_control import durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.factor_candidates_batch1a import stock_features,cross_stock_features,lifecycle_grid
from snapshot.account_sql import account_sql_limit

TABLES=('instrument_daily','daily_bar','st_status','share_structure','adjustment_factor')
MARKETS={'szse':('XSHE',(('000000','099999'),('300000','399999')),r'[03]\d{5}'),
         'sse':('XSHG',(('600000','605999'),('688000','689999')),r'(?:60[0135]|688)\d{3}')}
_RAW=None
_CALENDAR=None


def emit(stage,**values):
    print(json.dumps(dict(stage=stage,**values),default=str),flush=True)


def write_frame(frame,path):
    _atomic_write_parquet(frame,path,compression='zstd')
    pd.testing.assert_frame_equal(frame,pd.read_parquet(path))
    return dict(path=str(path),sha256=_sha256_file(path),bytes=path.stat().st_size,rows=len(frame))


def read_checked(row):
    if _sha256_file(row['path'])!=row['sha256']:
        raise ValueError('signed candidate stage content differs: '+row['path'])
    return pd.read_parquet(row['path'])


def fetch_day(task):
    day,market=task;exchange,ranges,pattern=MARKETS[market]
    telemetry=[];cpu=time.process_time()
    frames={table:fetch_l1_day(table,day=day,exchange=exchange,ranges=ranges,telemetry=telemetry.append) for table in TABLES}
    if frames['daily_bar'].empty or frames['instrument_daily'].empty:
        raise ValueError('L1 day is not complete: '+day+'/'+market)
    inst=frames['instrument_daily'].copy()
    inst['code']=inst.order_book_id.astype(str).str[:6]
    inst=inst.loc[inst.code.str.fullmatch(pattern)].set_index('order_book_id')
    f=inst[['code','listed_date','de_listed_date']].copy()
    f['de_listed_date']=f.de_listed_date.fillna('').replace({'0000-00-00':'','None':''})
    for table in TABLES[1:]:
        work=frames[table].set_index('order_book_id').drop(columns='date')
        for col in work:work[col]=pd.to_numeric(work[col],errors='coerce').astype('float64')
        f=f.join(work,how='left',validate='one_to_one')
    f['date']=day;f['market']=market
    return f.reset_index(drop=True),telemetry,time.process_time()-cpu


def reference_manifest(root):
    manifest=json.loads((root/'manifest.json').read_text())
    if not manifest['complete'] or manifest['cutoff']!='2026-10-30':
        raise ValueError('reference completion/cutoff differs')
    for row in manifest['files']:
        if _sha256_file(root/row['path'])!=row['sha256']:raise ValueError('reference content differs')
    return manifest


def fetch(args):
    ref=reference_manifest(args.reference)
    calendar=json.loads((args.reference/'calendar.json').read_text())['dates']
    days=[d for d in calendar if ref['warmup_start']<=d<='2026-10-30']
    root=args.root/'inputs';root.mkdir(parents=True,exist_ok=True)
    path=root/'manifest.json'
    manifest=json.loads(path.read_text()) if path.exists() else dict(complete=False,files=[],days=days,
        provider='DorisL1',tables=TABLES,sql_limit=account_sql_limit(),
        fetched_at=datetime.now(timezone.utc).isoformat(),code_sha=args.revision,
        reference_manifest_sha256=_sha256_file(args.reference/'manifest.json'))
    if manifest['days']!=days:raise ValueError('candidate input calendar changed')
    total_queries=manifest.get('query_count',0);total_bytes=manifest.get('query_bytes',0)
    with ProcessPoolExecutor(max_workers=min(2,account_sql_limit())) as pool:
        for month in sorted({d[:7] for d in days}):
            previous=[r for r in manifest['files'] if r['month']==month]
            if previous:
                for r in previous:read_checked(r)
                continue
            batch=[d for d in days if d.startswith(month)]
            pieces=[];telemetry=[];cpu=0.;started=time.perf_counter()
            for frame,events,seconds in pool.map(fetch_day,[(day,market) for day in batch for market in MARKETS]):
                pieces.append(frame);telemetry.extend(events);cpu+=seconds
            combined=pd.concat(pieces,ignore_index=True)
            row=write_frame(combined,root/(month+'.parquet'));row['month']=month
            manifest['files'].append(row)
            total_queries+=sum(r['query_count'] for r in telemetry);total_bytes+=sum(r['bytes_read'] for r in telemetry)
            manifest.update(query_count=total_queries,query_bytes=total_bytes)
            manifest.setdefault('telemetry_months',[]).append(dict(month=month,queries=len(telemetry),
                max_rows=max(r['read_rows'] for r in telemetry),max_bytes=max(r['bytes_read'] for r in telemetry),
                cpu_seconds=cpu,wall_seconds=time.perf_counter()-started))
            durable_json(path,manifest)
            if sum(r['bytes'] for r in manifest['files'])>2*1024**3:raise ValueError('candidate input budget exceeded')
            emit('input_month',month=month,rows=len(combined),queries=len(telemetry))
    manifest['complete']=True;durable_json(path,manifest)


def worker(codes):
    started=time.process_time();parts=[]
    for code in codes:
        f=_RAW.loc[code].set_index('date').reindex(_CALENDAR)
        values=stock_features(f)
        values['date']=_CALENDAR;values['code']=code
        values['pool']=f['pool'].fillna(False).to_numpy()
        parts.append(values.loc[values.pool].drop(columns='pool'))
    return pd.concat(parts,ignore_index=True),time.process_time()-started


def load_inputs(args):
    m=json.loads((args.root/'inputs/manifest.json').read_text())
    if not m['complete']:raise ValueError('input stage incomplete')
    raw=pd.concat([read_checked(r) for r in m['files']],ignore_index=True)
    return raw,m['days']


def attach_industry(frame,refroot):
    frames=[];m=reference_manifest(refroot)
    for row in m['files']:
        if row['kind']=='industry':
            f=pd.read_parquet(refroot/row['path'],columns=['code','industry'])
            f['snapshot']=row['snapshot_date'];frames.append(f)
    industries=pd.concat(frames,ignore_index=True)
    snapshots=sorted(industries.snapshot.unique())
    mapping={d:max((s for s in snapshots if s<(pd.Timestamp(d)-pd.Timedelta(days=1)).date().isoformat()),default=None) for d in frame.date.unique()}
    frame=frame.assign(snapshot=frame.date.map(mapping))
    return frame.merge(industries,on=['snapshot','code'],how='left',validate='many_to_one').drop(columns='snapshot')


def calculate(raw,calendar,refroot,workers=16):
    global _RAW,_CALENDAR
    _RAW=lifecycle_grid(raw,calendar).set_index('code',drop=False);_CALENDAR=calendar
    codes=sorted(_RAW.code.unique());chunks=[list(c) for c in np.array_split(codes,min(len(codes),workers*4)) if len(c)]
    cpu=0.;parts=[];stock_started=time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as pool:
        for part,seconds in pool.map(worker,chunks):parts.append(part);cpu+=seconds
    stock_wall=time.perf_counter()-stock_started
    f=pd.concat(parts,ignore_index=True)
    f=attach_industry(f,refroot)
    index=pd.read_parquet(refroot/'index-000300.parquet')
    cross_started=time.perf_counter();cross_cpu=time.process_time()
    f,market=cross_stock_features(f,index)
    f.attrs.update(stock_wall_seconds=stock_wall,cross_wall_seconds=time.perf_counter()-cross_started,
        cross_cpu_seconds=time.process_time()-cross_cpu)
    return f.sort_values(['date','code']).reset_index(drop=True),market,cpu


def compute(args):
    raw,calendar=load_inputs(args);started=time.perf_counter()
    if args.month:
        end=max(d for d in calendar if d.startswith(args.month))
        calendar=[d for d in calendar if d<=end];raw=raw.loc[raw.date.le(end)]
    f,market,cpu=calculate(raw,calendar,args.reference)
    if args.month:
        f=f.loc[f.date.str.startswith(args.month)];market=market.loc[market.date.str.startswith(args.month)]
    pre=yaml.safe_load((REPO/'PLAN/factor_preregister_candidates_batch1_v1.yaml').read_text())
    records=[r for r in pre['records'] if r['batch']=='1a']
    assert len(records)==33 and sum(r['scope']=='market' for r in records)==3
    root=args.root/('pilot' if args.month else 'values');root.mkdir(parents=True,exist_ok=True)
    stockrecords=[r for r in records if r['scope']!='market']
    files=[]
    for marketname in MARKETS:
        part=f.loc[f.code.str.startswith(('0','3') if marketname=='szse' else ('6',)),['date','code']+[r['variant_id'] for r in stockrecords]].copy()
        part=part.rename(columns={r['variant_id']:r['market_columns'][marketname] for r in stockrecords})
        for year,g in part.groupby(part.date.str[:4],sort=True):files.append(write_frame(g.reset_index(drop=True),root/(marketname+'-'+year+'.parquet')))
    mrecords=[r for r in records if r['scope']=='market']
    market=market.rename(columns={r['variant_id']:r['shared_market_column'] for r in mrecords})
    files.append(write_frame(market.reset_index(drop=True),root/'market.parquet'))
    manifest=dict(complete=True,files=files,records=records,rows=len(f),calendar=calendar,
        cutoff=max(calendar),pilot_month=args.month,code_sha=args.revision,
        calendar_sha256=content_hash(calendar),
        stock_keys_sha256={str(d):content_hash(sorted(g.code)) for d,g in f.groupby('date',sort=True)},
        stock_keys_sha256_by_market={name:{str(d):content_hash(sorted(g.code)) for d,g in f.loc[f.code.str.startswith(('0','3') if name=='szse' else ('6',))].groupby('date',sort=True)} for name in MARKETS},
        preregister_sha256=_sha256_file(REPO/'PLAN/factor_preregister_candidates_batch1_v1.yaml'),
        reference_manifest_sha256=_sha256_file(args.reference/'manifest.json'),input_manifest_sha256=_sha256_file(args.root/'inputs/manifest.json'),
        universe_rule='formal inclusive listing/de-listing intervals; SSE requires same-day instrument membership; SZSE uses interval membership; ST/new listing/suspension annotations',
        stock_cpu_seconds=cpu,wall_seconds=time.perf_counter()-started)
    manifest.update(f.attrs)
    durable_json(root/'manifest.json',manifest)
    missing={r['variant_id']:int(f[r['variant_id']].isna().sum()) for r in stockrecords}
    emit('computed',root=str(root),rows=len(f),columns=len(records),missing=missing,wall_seconds=manifest['wall_seconds'])


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['fetch','compute'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--month')
    a=p.parse_args(argv)
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=a.revision:raise ValueError('execution revision differs')
    if os.environ.get('USER')!='wangly':raise ValueError('1a runs on wangly only')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    a.root.mkdir(parents=True,exist_ok=True)
    (fetch if a.stage=='fetch' else compute)(a)


if __name__=='__main__':main()
