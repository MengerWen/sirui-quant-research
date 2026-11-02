#!/usr/bin/env python3
"""Bounded snapshot acquisition and stage checkpoints for PLAN round5 E."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import datetime,timezone
import hashlib
import inspect
import json
import multiprocessing as mp
import os
import re
from pathlib import Path
import subprocess
import sys
import time
from contextlib import contextmanager
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'scripts'),str(REPO/'因子/algobench/src'),str(REPO/'因子/lowlat/src'),str(REPO/'lv2_snapshot_workspace/src')]
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.durable_control import durable_json
from algobench.factor_candidates_gap import SNAPSHOT_COLUMNS,SNAPSHOT_SOURCE_COLUMNS,TIME_BASES,normalized_snapshots,last_snapshots,opening_table
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_model328_manifest import content_hash
from snapshot.account_sql import account_sql_limit
from snapshot.external_snapshot import external_gateway
from snapshot.query_plan import QueryPlan
from snapshot.io import DataTimeInterval,StreamMetrics,load_table_code_range
import run_factor_candidates_batch1a as base

R01_SHA='480988fbf42ebdc55ab908060d4132a37afcc33e61bcb9ed0f93ccec9fc93d45'
_POOL=None
_ROOT=None
_METHOD=None
_PROGRESS_ROOT=None
_CLOCK_OFFSETS={}
_CLOCK_DAY_RULES={}
_CLOCK_MAP_SHA=None


def emit(stage,**kw):print(json.dumps(dict(stage=stage,**kw),default=str),flush=True)


def sources(args):
    m=json.loads((args.r01/'values/manifest.json').read_text())
    if base._sha256_file(args.r01/'values/manifest.json')!=R01_SHA:raise ValueError('frozen r01 manifest identity differs')
    raw,calendar=base.load_inputs(argparse.Namespace(root=args.r01))
    keys=[]
    for row in m['files']:
        if Path(row['path']).name=='market.parquet':continue
        if base._sha256_file(row['path'])!=row['sha256']:raise ValueError('r01 numeric identity differs')
        f=pd.read_parquet(row['path'],columns=['date','code']);f['market']=Path(row['path']).name.split('-')[0];keys.append(f)
    pool=pd.concat(keys,ignore_index=True).merge(raw[['date','code','open','prev_close','volume']],on=['date','code'],how='left',validate='one_to_one')
    pool=pool.rename(columns=dict(open='l1_open',volume='l1_volume')).sort_values(['date','code']).reset_index(drop=True)
    return pool,calendar,m


@contextmanager
def event_time_gateway(day,rules=None):
    """Push down separate native clock ranges without SQL timestamp conversion."""
    from snapshot import io as gateway
    def sql(spec):
        if spec.table!='snapshot' or spec.date!=day or spec.code_range is None:raise ValueError('single-day snapshot range required')
        lo,hi=spec.code_range;branches=[];known=[]
        for key,hours in (rules or _CLOCK_DAY_RULES[day]).items():
            basis,run_id=key.split('|',1)
            if basis not in TIME_BASES or not re.fullmatch(r'[A-Za-z0-9_-]+',run_id) or hours not in (0,8):raise ValueError('unverified native clock mapping')
            identity=f"(source_time_basis = '{basis}' AND run_id = '{run_id}')";known.append(identity)
            ranges=[]
            for interval in spec.data_time_intervals:
                start=str(pd.Timestamp(interval.start_inclusive)+pd.Timedelta(hours=hours))
                end=str(pd.Timestamp(interval.end_exclusive)+pd.Timedelta(hours=hours))
                ranges.append(f"(source_event_time >= '{start}' AND source_event_time < '{end}')")
            branches.append(f"({identity} AND ({' OR '.join(ranges)}))")
        # Unknown mappings are returned for explicit rejection, never silently dropped.
        branches.append(f"(source_time_basis IS NULL OR run_id IS NULL OR NOT ({' OR '.join(known)}))")
        return f"SELECT {','.join(spec.columns)} FROM l2.snapshot WHERE date = '{day}' AND code >= '{lo}' AND code <= '{hi}' AND ({' OR '.join(branches)})"
    with external_gateway(day,SNAPSHOT_SOURCE_COLUMNS,history=False,date_column='date',physical={}):
        with patch.object(gateway,'build_select_sql',sql):yield


def input_contract(calendar):
    from audit_factor_candidates_gap_coverage import clock_offset
    return dict(r01_manifest_sha256=R01_SHA,calendar_sha256=content_hash(calendar),
        reducer_sha256=hashlib.sha256(inspect.getsource(last_snapshots).encode()).hexdigest(),
        normalizer_sha256=hashlib.sha256(inspect.getsource(normalized_snapshots).encode()).hexdigest(),
        clock_map_sha256=_CLOCK_MAP_SHA,projection=SNAPSHOT_SOURCE_COLUMNS,
        batch_probe_sha256=hashlib.sha256(inspect.getsource(verify_page_clocks).encode()).hexdigest(),
        raw_clock_parser_sha256=hashlib.sha256(inspect.getsource(clock_offset).encode()).hexdigest())


def verify_page_clocks(frame,day):
    """Verify an extra ingestion batch with a code-bounded raw-clock probe."""
    from audit_factor_candidates_gap_coverage import clock_offset
    from algobench.audits.server_inputs import Budget,bounded_snapshot_sql
    probes=[]
    for (basis,run_id),group in frame.groupby(['source_time_basis','run_id'],dropna=False,sort=False):
        key=str(basis)+'|'+str(run_id)
        if key in _CLOCK_OFFSETS:
            _CLOCK_DAY_RULES.setdefault(day,{})[key]=_CLOCK_OFFSETS[key];continue
        if basis not in TIME_BASES or not re.fullmatch(r'[A-Za-z0-9_-]+',str(run_id)):raise ValueError('unverified event clock identity '+key)
        code=str(group.code.iloc[0]);cols=['code','source_event_time','source_time_basis','run_id','raw_fields_json','decoded_json']
        sql=f"SELECT {','.join(cols)} FROM l2.snapshot WHERE date = '{day}' AND code >= '{code}' AND code <= '{code}' AND source_time_basis = '{basis}' AND run_id = '{run_id}' LIMIT 5"
        budget=Budget((_PROGRESS_ROOT or _ROOT)/('clock-budget-'+str(os.getpid())))
        before_bytes=budget.value['XSHG']['bytes_read']
        raw=bounded_snapshot_sql(sql,cols,budget,stage='snapshot-extra-batch-clock',day=day);samples=[];offsets=set()
        for row in raw.to_dict('records'):
            hours,event=clock_offset(row,day);offsets.add(hours)
            row['payload_sha256']=hashlib.sha256((row.pop('raw_fields_json')+row.pop('decoded_json')).encode()).hexdigest()
            row.update(raw_event_clock=event,offset_hours=hours);samples.append(row)
        if len(offsets)!=1:raise ValueError('ambiguous/empty extra batch clock '+key)
        hours=offsets.pop();_CLOCK_OFFSETS[key]=hours;_CLOCK_DAY_RULES.setdefault(day,{})[key]=hours
        probes.append(dict(identity=key,offset_hours=hours,samples=samples,sql_sha256=hashlib.sha256(sql.encode()).hexdigest(),query_count=1,read_rows=len(raw),bytes_read=budget.value['XSHG']['bytes_read']-before_bytes))
    return probes


def fetch_window(day,codes,start,end,*,initial_width=128):
    reduced=[];telemetry=[];page_identities=[];started=time.perf_counter()
    with event_time_gateway(day):
        plan=QueryPlan.for_research(day,codes,tables=('snapshot',),columns_by_table={'snapshot':SNAPSHOT_SOURCE_COLUMNS},
            data_time_intervals_by_table={'snapshot':(DataTimeInterval(day+' '+start,day+' '+end),)})
        for block in plan.code_range_blocks():
            offset,width=0,initial_width
            while offset<len(block):
                selected=block[offset:offset+width];offset+=len(selected)
                spec=plan.code_range_spec('snapshot',selected);metrics=StreamMetrics()
                frames=load_table_code_range(spec,arrow_threads=4,metrics=metrics)
                f=pd.concat(list(frames.values()),ignore_index=True) if frames else pd.DataFrame(columns=SNAPSHOT_SOURCE_COLUMNS)
                clock_probes=verify_page_clocks(f,day)
                reduced.append(last_snapshots(normalized_snapshots(f,_CLOCK_OFFSETS),day))
                page_identities.append(dict(code_range=spec.code_range,identity=frame_exactness_identity(f)))
                row=asdict(metrics);row['code_range']=spec.code_range;row['time_basis_counts']=f.source_time_basis.value_counts().to_dict();row['clock_probes']=clock_probes
                row['clock_offsets_used']={basis+'|'+run:_CLOCK_OFFSETS[basis+'|'+run] for basis,run in f[['source_time_basis','run_id']].drop_duplicates().itertuples(index=False,name=None)};telemetry.append(row)
                if _ROOT is not None:
                    durable_json((_PROGRESS_ROOT or _ROOT)/('query-progress-'+str(os.getpid())+'.json'),dict(date=day,start=start,end=end,pages=telemetry,
                        query_count=sum(r['query_count'] for r in telemetry),read_rows=sum(r['read_rows'] for r in telemetry),
                        bytes_read=sum(r['bytes_read'] for r in telemetry),wall_seconds=time.perf_counter()-started))
                emit('snapshot_page',date=day,code_range=spec.code_range,rows=metrics.read_rows,bytes=metrics.bytes_read)
                limits=[4096 if start>='09:34:00' else 512,width*2]
                if metrics.bytes_read:limits.append(int((48<<20)*len(selected)/metrics.bytes_read))
                if metrics.read_rows:limits.append(int(800000*len(selected)/metrics.read_rows))
                width=max(1,min(limits))
    last=pd.concat(reduced,ignore_index=True) if reduced else last_snapshots(pd.DataFrame(),day)
    return last,dict(start=start,end=end,pages=telemetry,page_identities=page_identities,
        query_count=sum(r['query_count'] for r in telemetry),read_rows=sum(r['read_rows'] for r in telemetry),
        bytes_read=sum(r['bytes_read'] for r in telemetry),wall_seconds=time.perf_counter()-started)


def fetch_day(day,method=None):
    method=method or _METHOD or 'full'
    started=time.perf_counter();cpu=time.process_time();pool=_POOL.loc[day:day].reset_index(drop=True)
    codes=sorted(pool.code);events=[]
    if method=='full':last,row=fetch_window(day,codes,'00:00:00','09:35:00');events.append(row)
    else:
        start='09:34:00' if method=='minute' else '09:34:55'
        last,row=fetch_window(day,codes,start,'09:35:00',initial_width=2048 if method=='minute' else 128);events.append(row)
        absent=sorted(set(codes)-set(last.code))
        if absent:
            extra,row=fetch_window(day,absent,'00:00:00',start);events.append(row)
            last=pd.concat([last,extra],ignore_index=True)
    if last.empty:
        if _ROOT is not None:durable_json(_ROOT/'snapshot-coverage-blocker.json',dict(date=day,events=events,reason='no pre-09:35 snapshot frames for the full frozen stock pool'))
        raise ValueError('unexpected empty full-market snapshot day '+day)
    result=opening_table(pool,last)
    result['gate_source']='snapshot'
    return result,dict(date=day,method=method,events=events,raw_rows=sum(r['read_rows'] for r in events),
        bytes_read=sum(r['bytes_read'] for r in events),query_count=sum(r['query_count'] for r in events),
        cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-started)


def pilot(args):
    global _POOL,_ROOT
    pool,calendar,m=sources(args);_POOL=pool.set_index('date',drop=False);_ROOT=args.root
    day=args.day or calendar[-1];results=[]
    for method in ['full','narrow']:
        frame,stats=fetch_day(day,method);row=base.write_frame(frame,args.root/'checkpoints'/('pilot-'+method+'.parquet'))
        results.append(dict(file=row,stats=stats));emit('pilot_method',method=method,**{k:stats[k] for k in ['query_count','raw_rows','bytes_read','wall_seconds']})
    pd.testing.assert_frame_equal(base.read_checked(results[0]['file']),base.read_checked(results[1]['file']),check_exact=True)
    identity=dict(r01_manifest_sha256=R01_SHA,calendar_sha256=content_hash(calendar),reducer_sha256=hashlib.sha256(inspect.getsource(last_snapshots).encode()).hexdigest(),projection=SNAPSHOT_COLUMNS)
    best=min(results,key=lambda r:r['stats']['wall_seconds'])['stats']
    durable_json(args.root/'pilot.json',dict(date=day,equivalent=True,methods=results,identity=identity,revision=args.revision,
        chosen_method=best['method'],estimated_serial_seconds=best['wall_seconds']*len(calendar)))
    emit('pilot_passed',date=day,chosen_method=best['method'],estimated_serial_seconds=best['wall_seconds']*len(calendar))


def coverage_probe(args):
    global _POOL,_ROOT
    pool,calendar,m=sources(args);_POOL=pool.set_index('date',drop=False);_ROOT=args.root
    day=args.day or calendar[-1];last,stats=fetch_window(day,sorted(_POOL.loc[day:day].code),'00:00:00','09:35:00')
    durable_json(args.root/'coverage-probe.json',dict(date=day,pool_size=len(_POOL.loc[day:day]),snapshot_stocks=len(last),stats=stats,revision=args.revision))
    emit('coverage_probe',date=day,snapshot_stocks=len(last),queries=stats['query_count'],rows=stats['read_rows'],bytes=stats['bytes_read'],wall_seconds=stats['wall_seconds'])


def collect(args):
    global _POOL,_ROOT,_METHOD
    pool,calendar,m=sources(args);_POOL=pool.set_index('date',drop=False);_ROOT=args.root
    pilot=json.loads((args.root/'time-check.json').read_text());assert pilot['passed']
    _METHOD=pilot['chosen_method']
    contract=pilot['identity'];assert contract==json.loads(json.dumps(input_contract(calendar)))
    path=args.root/'snapshot-inputs.json';manifest=json.loads(path.read_text()) if path.exists() else dict(complete=False,contract=contract,files=[],months=[],started_at=datetime.now(timezone.utc).isoformat())
    if manifest['contract']!=contract:raise ValueError('snapshot checkpoint science identity differs')
    with ProcessPoolExecutor(max_workers=min(2,account_sql_limit()),mp_context=mp.get_context('fork')) as executor:
        for month in sorted({d[:7] for d in calendar}):
            if args.month and month!=args.month:continue
            prior=[r for r in manifest['files'] if r['month']==month]
            if prior:
                for r in prior:base.read_checked(r)
                continue
            days=[d for d in calendar if d.startswith(month)];parts=[];stats=[]
            signed={r['date']:r for r in pilot['days']}
            pending=[d for d in days if d not in signed]
            for frame,row in executor.map(fetch_day,pending):parts.append(frame);stats.append(row)
            for day in days:
                if day in signed:
                    parts.append(base.read_checked(signed[day]['file']));stats.append(dict(date=day,reused_pilot=True,query_count=0,raw_rows=0,bytes_read=0,cpu_seconds=0,wall_seconds=0,events=[]))
            combined=pd.concat(parts,ignore_index=True).sort_values(['date','code']).reset_index(drop=True)
            row=base.write_frame(combined,args.root/'checkpoints'/(month+'.parquet'));row['month']=month
            manifest['files'].append(row);manifest['months'].append(dict(month=month,days=days,stats=stats,revision=args.revision))
            durable_json(path,manifest)
            if sum(r['bytes'] for r in manifest['files'])>2*1024**3:raise ValueError('snapshot reduced-stage storage budget exceeded')
            emit('snapshot_month',month=month,stock_days=len(combined),queries=sum(r['query_count'] for r in stats),rows=sum(r['raw_rows'] for r in stats),bytes=sum(r['bytes_read'] for r in stats))
    manifest['complete']=len(manifest['files'])==len({d[:7] for d in calendar});manifest['completed_at']=datetime.now(timezone.utc).isoformat();durable_json(path,manifest)


def time_check(args):
    global _POOL,_ROOT
    pool,calendar,m=sources(args);_POOL=pool.set_index('date',drop=False);_ROOT=args.root
    evidence=dict(passed=False,identity=input_contract(calendar),days=[],revision=args.revision)
    for day in ['2026-06-30','2026-10-30']:
        frame,stats=fetch_day(day,'full')
        if day=='2026-06-30':
            old=json.loads((args.root/'pilot.json').read_text());expected=base.read_checked(old['methods'][0]['file'])
            pd.testing.assert_frame_equal(expected,frame[expected.columns],check_exact=True)
        valid=frame.open_valid
        mismatch=frame.loc[valid & ~np.isclose(frame.snapshot_open,frame.l1_open,rtol=0,atol=1e-9)].copy()
        row=dict(date=day,file=base.write_frame(frame,args.root/'checkpoints'/('time-'+day+'.parquet')),stats=stats,
            cross_counts={market:dict(pool_size=len(f),valid=int(f.open_valid.sum()),zero_invalid=int((f.l1_volume.eq(0)&~f.open_valid).sum()),positive_invalid=int((f.l1_volume.gt(0)&~f.open_valid).sum()),zero_valid=int((f.l1_volume.eq(0)&f.open_valid).sum())) for market,f in frame.groupby('market')},
            mismatches=mismatch.to_dict('records'))
        evidence['days'].append(row);durable_json(args.root/'time-check.json',evidence)
        emit('time_check_day',date=day,stats=stats,cross_counts=row['cross_counts'],mismatches=len(mismatch))
        if len(mismatch):raise ValueError('unexplained snapshot/L1 opening price differences '+day)
    evidence['passed']=True;durable_json(args.root/'time-check.json',evidence)


def method_check(args):
    global _POOL,_ROOT
    pool,calendar,m=sources(args);_POOL=pool.set_index('date',drop=False);_ROOT=args.root
    evidence=json.loads((args.root/'time-check.json').read_text());assert evidence['passed']
    checks=[]
    for row in evidence['days']:
        frame,stats=fetch_day(row['date'],'minute')
        pd.testing.assert_frame_equal(base.read_checked(row['file']),frame,check_exact=True)
        checks.append(dict(date=row['date'],equivalent=True,stats=stats))
        emit('method_check_day',date=row['date'],method='minute',equivalent=True,wall_seconds=stats['wall_seconds'],queries=stats['query_count'],rows=stats['raw_rows'],bytes=stats['bytes_read'])
    evidence['method_checks']=checks
    evidence['identity']=input_contract(calendar)
    evidence['chosen_method']='minute' if sum(r['stats']['wall_seconds'] for r in checks)<sum(r['stats']['wall_seconds'] for r in evidence['days']) else 'full'
    evidence['method_revision']=args.revision;durable_json(args.root/'time-check.json',evidence)


def schema(args):
    from algobench.audits.server_inputs import Budget,bounded_snapshot_sql
    b=Budget(args.root/'schema-query');f=bounded_snapshot_sql('DESCRIBE l2.snapshot',('Field','Type','Null','Key','Default','Extra'),b,stage='fc-gap-schema')
    names=set(f.Field);missing=set(SNAPSHOT_COLUMNS)-names
    durable_json(args.root/'schema.json',dict(fields=f.to_dict('records'),required=SNAPSHOT_COLUMNS,missing=sorted(missing),revision=args.revision))
    if missing:raise ValueError('snapshot columns unavailable '+str(missing))
    emit('schema',required=SNAPSHOT_COLUMNS,missing=sorted(missing))


def initialize_clocks(root):
    global _CLOCK_OFFSETS,_CLOCK_DAY_RULES,_CLOCK_MAP_SHA
    cp=root/'coverage/clock-map.json';cm=json.loads(cp.read_text());assert cm['complete']
    _CLOCK_MAP_SHA=base._sha256_file(cp);_CLOCK_OFFSETS=dict(cm['rules']);_CLOCK_DAY_RULES={}
    for row in cm['probes']:
        rules=_CLOCK_DAY_RULES.setdefault(row['date'],{})
        for sample in row['samples']:
            key=sample['source_time_basis']+'|'+sample['run_id'];rules[key]=_CLOCK_OFFSETS[key]


def main():
    global _PROGRESS_ROOT,_CLOCK_OFFSETS,_CLOCK_DAY_RULES,_CLOCK_MAP_SHA
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('stage',choices=['schema','pilot','collect','coverage-probe','time-check','method-check']);p.add_argument('--root',type=Path,required=True)
    p.add_argument('--r01',type=Path,required=True);p.add_argument('--revision',required=True);p.add_argument('--day');p.add_argument('--month');p.add_argument('--control',type=Path);args=p.parse_args()
    if os.environ.get('USER')!='wangly':raise ValueError('E runs on wangly only')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.revision:raise ValueError('checkout revision differs')
    pa.set_cpu_count(1);pa.set_io_thread_count(1);args.root.mkdir(parents=True,exist_ok=True);(args.root/'checkpoints').mkdir(exist_ok=True)
    _PROGRESS_ROOT=args.control
    if _PROGRESS_ROOT is not None:_PROGRESS_ROOT.mkdir(parents=True,exist_ok=True)
    if args.stage!='schema':
        initialize_clocks(args.root)
    dict(schema=schema,pilot=pilot,collect=collect,**{'coverage-probe':coverage_probe,'time-check':time_check,'method-check':method_check})[args.stage](args)


if __name__=='__main__':main()
