#!/usr/bin/env python3
"""Compute and independently verify only four approved REOPEN controls."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
import run_factor_candidates_batch1a as base
from run_factor_candidates_round8 import source_manifest,read_part,native_readback,PRE,R7
from fetch_factor_candidates_round8_suspensions import validate_states
from result_transfer_contract import verify
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from algobench.factor_candidates_round8 import reopen_features,REOPEN
from algobench.formal.preregister import load_preregister_document
from verify_factor_candidates_batch1c import equal,json_value
from verify_factor_candidates_batch1a import verify_formal_pool
from sirui_trading_window import BEIJING,seconds_until_allowed
_GROUPS=None
_INSTRUMENTS=None
_START=None
_LOOKBACK=None


def scalar_prefix(frame,i,origin_complete,lookback=None):
    flags=[bool(x) for x in frame.is_suspended.iloc[:i+1]]
    if flags[-1]:return [np.nan,np.nan,'缺失','缺失']
    if lookback is not None:
        if not origin_complete and i<lookback:return [np.nan,np.nan,'未知','未知']
        left=max(0,i-lookback)
        hist='有' if any(flags[left:i]) else '无'
        events=[j for j in range(1,i+1) if flags[j-1] and not flags[j] and j>=left]
        if not events:return [np.nan,np.nan,hist,'窗口内无复牌']
        last=events[-1];j=last-1;count=0
        while j>=0 and flags[j]:count+=1;j-=1
        duration=float(count) if j>=0 or origin_complete else np.nan;age=float(i-last+1)
        return [duration,age,hist,'首个复牌交易日' if age==1 else '复牌第2–5个交易日' if age<=5 else '其他复牌阶段']
    past=flags[:-1];events=[]
    for j in range(1,len(flags)):
        if flags[j-1] and not flags[j]:events.append(j)
    hist='有历史停牌' if any(past) else '无历史停牌' if origin_complete else '未知'
    if not events:return [np.nan,np.nan,hist,'无复牌事件' if origin_complete else '未知']
    last=events[-1];j=last-1;count=0
    while j>=0 and flags[j]:count+=1;j-=1
    duration=float(count) if j>=0 or origin_complete else np.nan
    age=float(len(flags)-last)
    return [duration,age,hist,'首个复牌交易日' if age==1 else '复牌第2–5个交易日' if age<=5 else '其他复牌阶段']


def worker(codes):
    cpu=time.process_time();parts=[]
    for code in codes:
        g=_GROUPS[code]
        origin=_INSTRUMENTS[code]['listed_date']>=_START
        f=reopen_features(g,origin_complete=origin,lookback=_LOOKBACK)
        if _LOOKBACK is not None:f['__young']=origin & (np.arange(len(g))<_LOOKBACK)
        f['date']=g.date.to_numpy();f['code']=code;parts.append(f)
    return pd.concat(parts,ignore_index=True),time.process_time()-cpu


def load_states(root):
    if not (root/'_IMPORT_VERIFIED').exists():raise ValueError('suspension import is not signed')
    proof=verify(root,expected_producer='wenjie',write_marker=False)
    m=json.loads((root/'manifest.json').read_text())
    if not m['complete']:raise ValueError('suspension source incomplete')
    parts=[]
    for r in m['files']:
        path=root/r['path']
        if _sha256_file(path)!=r['sha256']:raise ValueError('signed suspension input differs')
        f=pd.read_parquet(path,columns=['rq_code','date','is_suspended']);f['code']=f.rq_code.str[:6]
        parts.append(f[['code','date','is_suspended']])
    scope=dict(calendar=m['calendar'],instruments=m['instruments'])
    f=validate_states(pd.concat(parts,ignore_index=True),scope,m['codes'])
    return m,f,proof


def manual_audit(panel,lookback=None):
    selected=[];coverage={}
    conditions={'刚复牌':panel[REOPEN[3]].eq('首个复牌交易日'),
        '长期停牌后复牌':panel[REOPEN[3]].eq('首个复牌交易日')&panel[REOPEN[0]].ge(20),
        '从未停牌':panel[REOPEN[2]].eq('无历史停牌'),
        '观察起点前未知':panel[REOPEN[2]].eq('未知'),
        '当日全天停牌':panel.is_suspended}
    if lookback is not None:
        conditions={'窗口内刚复牌':panel[REOPEN[3]].eq('首个复牌交易日'),
            '窗口左边界复牌':panel.__old_age.eq(lookback+1)&panel[REOPEN[1]].notna(),
            '窗口外相邻复牌':panel.__old_age.eq(lookback+2)&panel[REOPEN[2]].ne('未知')&~panel.is_suspended,
            '窗口内无停牌':panel[REOPEN[2]].eq('无')&~panel.__young,
            '上市不足120日':panel.__young&~panel.is_suspended,
            '热身窗口不足':panel[REOPEN[2]].eq('未知'),
            '当日全天停牌':panel.is_suspended}
    for name,mask in conditions.items():
        candidates=panel.loc[mask]
        if candidates.empty:raise ValueError('manual coverage unavailable: '+name)
        row=candidates.iloc[len(candidates)//2];key=(row.code,row.date)
        coverage[name]=dict(code=key[0],date=key[1])
        if key not in selected:selected.append(key)
    for (year,market),g in panel.groupby([panel.date.str[:4],panel.market],observed=True):
        candidates=g.loc[g[REOPEN[0]].notna() & g[REOPEN[1]].notna()]
        if len(candidates):
            row=candidates.iloc[len(candidates)//2];key=(row.code,row.date)
            if key not in selected:selected.append(key)
        if len(selected)>=10:break
    if len(selected)!=10:raise ValueError('manual sample requires ten distinct stock-days')
    rows=[];future=[]
    for code,day in selected:
        g=_GROUPS[code];i=g.index[g.date.eq(day)][0];origin=_INSTRUMENTS[code]['listed_date']>=_START
        expected=scalar_prefix(g,i,origin,lookback);actual=panel.loc[panel.code.eq(code)&panel.date.eq(day)].iloc[0]
        for c,v in zip(REOPEN,expected):
            if not equal(v,actual[c]):raise ValueError('manual prefix mismatch: '+str((code,day,c,v,actual[c])))
            rows.append(dict(code=code,date=day,variant=c,expected=json_value(v),actual=json_value(actual[c]),passed=True))
        changed=g.copy()
        changed.loc[changed.index>i,'is_suspended']=~changed.loc[changed.index>i,'is_suspended']
        for j,c in enumerate(['close','open','volume','high','low','total_turnover','num_trades','is_st','board_type','limit_up','limit_down']):
            changed[c]=0.;changed.loc[i,c]=1234567.+j
        perturbed=reopen_features(changed,origin_complete=origin,lookback=lookback).iloc[i]
        if not all(equal(actual[c],perturbed[c]) for c in REOPEN):raise ValueError('T fields changed a feature')
        future.append(dict(code=code,date=day,unchanged_columns=REOPEN,mutated_fields=list(changed.columns.difference(g.columns)),passed=True))
    return dict(samples=[dict(code=c,date=d) for c,d in selected],coverage=coverage,comparisons=rows,
        future_information=future,sample_count_by_variant={c:10 for c in REOPEN},
        long_suspension_sample_rule='20 days only for old audit selection; fixed-window audit uses 120-day boundary; no new feature threshold')


def previous_values(root):
    signed=json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-reopen-acceptance.json').read_text())
    if _sha256_file(root/'acceptance.json')!=signed['native_acceptance']['sha256']:raise ValueError('signed r02 acceptance differs')
    m=json.loads((root/'values/manifest.json').read_text())
    if m!=signed['acceptance']['manifest']:raise ValueError('signed r02 manifest differs')
    f=pd.concat([read_part(r,m['records'])[['date','code',*REOPEN[:2]]] for r in m['files']],ignore_index=True)
    return m,f.rename(columns={REOPEN[0]:'__old_duration',REOPEN[1]:'__old_age'})


def run(args):
    global _GROUPS,_INSTRUMENTS,_START,_LOOKBACK
    start=datetime.now(BEIJING).isoformat();wall=time.perf_counter();pa.set_cpu_count(1);pa.set_io_thread_count(1)
    old=source_manifest(args.source);sm,states,import_proof=load_states(args.suspensions)
    _LOOKBACK=getattr(args,'lookback',None)
    _INSTRUMENTS=sm['instruments'];_START='2023-07-01'
    _GROUPS={c:g[['date','is_suspended']].reset_index(drop=True) for c,g in states.groupby('code',sort=True)}
    pool=pd.concat([read_part(r,old['records'])[['date','code','market']] for r in old['files']],ignore_index=True)
    if pool.duplicated(['date','code']).any():raise ValueError('r01 pool duplicate')
    codes=sorted(_GROUPS);parts=[];cpu=0.;compute_start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=mp.get_context('fork')) as executor:
        tasks=[list(x) for x in np.array_split(codes,args.workers*4) if len(x)]
        for f,c in executor.map(worker,tasks):parts.append(f);cpu+=c
    f=pd.concat(parts,ignore_index=True)
    f=pool.merge(f,on=['date','code'],how='left',validate='one_to_one')
    f=f.merge(states,on=['date','code'],how='left',validate='one_to_one')
    if f.is_suspended.isna().any() or f[REOPEN[2:]].isna().any().any():raise ValueError('pool daily state coverage incomplete')
    effective=args.revision_document if _LOOKBACK is not None else PRE
    records=[r for r in load_preregister_document(effective)['records'] if r['variant_id'] in REOPEN]
    assert len(records)==4
    for r in records:
        c=r['variant_id']
        if 'categorical' in r:
            if set(f[c])-set(r['categorical']['values']):raise ValueError('native category contract differs')
            f[c]=pd.Categorical(f[c],categories=r['categorical']['values'],ordered=False)
        elif not f[c].notna().any():raise ValueError('numeric variant unexpectedly empty')
    f=f.sort_values(['date','code']).reset_index(drop=True)
    compute_wall=time.perf_counter()-compute_start
    keys={market:{d:base.content_hash(sorted(g.code)) for d,g in f.loc[f.market.eq(market)].groupby('date')} for market in base.MARKETS}
    if keys!=old['stock_keys_sha256_by_market']:raise ValueError('frozen pool keys changed')
    comparison=None
    if _LOOKBACK is not None:
        previous,previous_frame=previous_values(args.previous)
        f=f.merge(previous_frame,on=['date','code'],how='left',validate='one_to_one')
        eligible=~f.is_suspended & f[REOPEN[2]].ne('未知') & f.__old_age.between(1,_LOOKBACK+1)
        differences=[]
        for c,oldcol in [(REOPEN[0],'__old_duration'),(REOPEN[1],'__old_age')]:
            different=eligible & ~(f[c].eq(f[oldcol])|(f[c].isna()&f[oldcol].isna()))
            differences.extend(f.loc[different,['date','code',c,oldcol]].head(20).to_dict('records'))
        unknown={c:int(f.loc[f.date.ge('2024-01-02'),c].eq('未知').sum()) for c in REOPEN[2:]}
        comparison=dict(eligible_stock_days=int(eligible.sum()),numeric_differences=differences,formal_unknown=unknown,
            unknown_warmup_excluded=int(f[REOPEN[2]].eq('未知').sum()),
            first_resume_day=int((eligible&f.__old_age.eq(1)).sum()),
            boundary_inside=int((eligible&f.__old_age.eq(_LOOKBACK+1)).sum()),
            boundary_outside=int((~f.is_suspended&f[REOPEN[2]].ne('未知')&f.__old_age.eq(_LOOKBACK+2)).sum()),
            r02_manifest_sha256=_sha256_file(args.previous/'values/manifest.json'))
        if differences or any(unknown.values()):
            durable_json(args.root/'comparison-failure.json',comparison)
            raise ValueError('fixed-window acceptance stop: numeric differences or formal unknown')
    audit=manual_audit(f,_LOOKBACK);descriptions=[]
    for (year,market),g in f.groupby([f.date.str[:4],f.market],observed=True):
        for c in REOPEN:
            numeric=c in REOPEN[:2]
            descriptions.append(dict(year=year,market=market,variant=c,rows=len(g),
                missing=int(g[c].isna().sum()+(g[c].eq('缺失').sum() if not numeric else 0)),
                unknown=int(g[c].eq('未知').sum()) if not numeric else None,
                categories={str(k):int(v) for k,v in g[c].value_counts(dropna=False).items()} if not numeric else None,
                quantiles={str(k):float(v) for k,v in g[c].quantile([0,.25,.5,.75,1]).items()} if numeric else None))
    raw,days=base.load_inputs(SimpleNamespace(root=args.input_source))
    volume_frame=states.merge(raw[['date','code','volume']],on=['date','code'],how='left',validate='one_to_one')
    zero=volume_frame.volume.eq(0);positive=volume_frame.volume.gt(0)
    volume=dict(raw_rows=len(raw),state_rows=len(states),missing_volume=int(volume_frame.volume.isna().sum()),
        suspended_zero=int((volume_frame.is_suspended&zero).sum()),suspended_positive=int((volume_frame.is_suspended&positive).sum()),
        not_suspended_zero=int((~volume_frame.is_suspended&zero).sum()),not_suspended_positive=int((~volume_frame.is_suspended&positive).sum()),
        zero_not_suspended_samples=volume_frame.loc[(~volume_frame.is_suspended)&zero,['date','code','volume']].head(10).to_dict('records'))
    root=args.root/'values'
    if root.exists():raise ValueError('new REOPEN RUN_ID must not contain values')
    root.mkdir(parents=True);files=[]
    for market in base.MARKETS:
        part=f.loc[f.market.eq(market),['date','code',*REOPEN]].rename(columns={r['variant_id']:r['market_columns'][market] for r in records})
        for year,g in part.groupby(part.date.str[:4]):files.append(base.write_frame(g.reset_index(drop=True),root/(market+'-'+year+'.parquet')))
    if sum(r['bytes'] for r in files)>256<<20:raise ValueError('REOPEN output budget exceeded')
    manifest=dict(complete=True,code_sha=args.revision,records=records,files=files,calendar=old['calendar'],pilot_month=None,
        rows=len(f),stock_keys_sha256_by_market=keys,preregister_sha256=_sha256_file(PRE),
        source_manifest_sha256=_sha256_file(args.source/'values/manifest.json'),
        suspension_manifest_sha256=_sha256_file(args.suspensions/'manifest.json'),suspension_import_proof=import_proof,
        execution_contract='round8 PLAN/user2026-11-02: T whole-day flag only masks output; feature history through T-1; no inference of intraday tradability',
        observations='2023-07-01 through 2026-10-30; no-event durations null',
        scope='REOPEN 01-04 only; no 1c-2, no model')
    if _LOOKBACK is not None:
        manifest.update(lookback=_LOOKBACK,revision_document=str(effective.relative_to(base.REPO)),revision_document_sha256=_sha256_file(effective),
            observations='T-120 through T-1 daily suspension history; include T resume event; warmup unknown if incomplete; full listing history for young stocks',
            execution_contract='round10 approved review: T resume has age 1; T whole-day flag only gates offline output; history uses T-1 and earlier',previous_comparison=comparison)
    durable_json(root/'manifest.json',manifest)
    r=f.loc[f[REOPEN[:2]].notna().all(axis=1),REOPEN[:2]]
    correlation=float(r.corr().iloc[0,1]);high=[dict(left=REOPEN[0],right=REOPEN[1],correlation=correlation,rows=len(r))] if abs(correlation)>.95 else []
    proof=json.loads(R7.read_text())['acceptance']['audit']['coverage']['suspension']['proof']
    signed_samples=[]
    for sample in proof['rows']:
        code=sample['rq_code'][:6];day=sample['date']
        found=states.loc[states.code.eq(code)&states.date.eq(day)]
        if len(found)!=1 or bool(found.is_suspended.iloc[0])!=sample['is_suspended']:
            raise ValueError('signed historical suspension sample differs: '+str((code,day)))
        signed_samples.append(dict(code=code,date=day,expected=sample['is_suspended'],actual=bool(found.is_suspended.iloc[0]),passed=True))
    receipt=dict(status='verified',account='wangly',revision=args.revision,start=start,end=datetime.now(BEIJING).isoformat(),
        manifest=manifest,source_suspension_manifest=sm,signed_historical_samples=signed_samples,manual=audit,distributions=descriptions,volume_comparison=volume,
        numeric_pair_correlation=dict(value=correlation,rows=len(r)),high_correlation=high,pool=verify_formal_pool(manifest,f),
        native_readback=native_readback(args.root,files),workers=args.workers,native_threads=1,
        stock_cpu_seconds=cpu,compute_wall_seconds=compute_wall,wall_seconds=time.perf_counter()-wall,previous_comparison=comparison,
        T_suspended_masked=int(f.is_suspended.sum()),frozen_r01_unchanged=source_manifest(args.source)==old)
    for row in old['files']:
        if _sha256_file(row['path'])!=row['sha256']:raise ValueError('frozen r01 data changed')
    native_readback(args.root,[dict(path=str(root/'manifest.json'),sha256=_sha256_file(root/'manifest.json'))])
    durable_json(args.root/'acceptance.json',receipt)
    base.emit('reopen_verified',rows=len(f),columns=4,masked=receipt['T_suspended_masked'],seconds=receipt['wall_seconds'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['root','source','input-source','suspensions']:p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--workers',type=int,default=16)
    p.add_argument('--lookback',type=int,choices=[120]);p.add_argument('--revision-document',type=Path);p.add_argument('--previous',type=Path);a=p.parse_args()
    if os.environ.get('USER')!='wangly' or subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()!=a.revision:raise ValueError('execution identity differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('protected trading window')
    if not 1<=a.workers<=16:raise ValueError('account CPU budget')
    if a.lookback is not None:
        if a.revision_document is None or a.previous is None:raise ValueError('window revision and signed r02 required')
        from factor_candidates_round10_support import require_admission
        require_admission(a.root,a.revision,a.workers)
    run(a)
if __name__=='__main__':main()
