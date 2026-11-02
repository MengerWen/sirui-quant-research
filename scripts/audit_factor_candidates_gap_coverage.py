#!/usr/bin/env python3
"""Small, date-bounded source coverage probes authorized by PLAN round5 E."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'scripts'),str(REPO/'因子/algobench/src'),str(REPO/'因子/lowlat/src'),str(REPO/'lv2_snapshot_workspace/src')]
import pandas as pd
import pyarrow as pa
from algobench.audits.server_inputs import Budget,bounded_snapshot_sql
from algobench.durable_control import durable_json
from snapshot.account_sql import account_sql_limit

SMALL={'szse':('000000','000010'),'sse':('600000','600010')}
RANGES={'szse':[('000000','099999'),('300000','399999')],'sse':[('600000','605999'),('688000','688999')]}


def probe_sql(day,market,table='snapshot',bounds=None):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day):raise ValueError('single date required')
    if market not in SMALL or table not in ('snapshot','trade'):raise ValueError('unsupported source/market')
    lo,hi=bounds or SMALL[market]
    if not all(re.fullmatch(r'\d{6}',x) for x in [lo,hi]) or lo>hi:raise ValueError('invalid code range')
    projection='code,date,source_event_time' if table=='snapshot' else 'code,data_time,price,qty'
    return f"SELECT {projection} FROM l2.{table} WHERE date = '{day}' AND code >= '{lo}' AND code <= '{hi}' LIMIT 5"


def intervals(calendar,selected):
    selected=set(selected);result=[];current=[]
    for day in calendar:
        if day in selected:current.append(day)
        elif current:result.append(dict(start=current[0],end=current[-1],days=len(current)));current=[]
    if current:result.append(dict(start=current[0],end=current[-1],days=len(current)))
    return result


def clock_offset(row,day):
    basis=row['source_time_basis']
    if basis=='OFFICIAL_MDDATE_MDTIME':return 0,None
    if basis=='xtp_data_time;receiver_unavailable':
        event=pd.to_datetime(str(json.loads(row['decoded_json'])['sdk']['data_time']),format='%Y%m%d%H%M%S%f')
    else:
        raw=json.loads(row['raw_fields_json'])
        event=None
    if event is not None:pass
    elif basis=='DISK_SZ_ORIGTIME_MILLISECONDS':event=pd.to_datetime(raw['hq'][1],format='%Y%m%d%H%M%S%f')
    elif basis=='DISK_SSE_BUSINESS_DATETIME_SECONDS':event=pd.to_datetime(raw[1],format='%Y%m%d%H%M%S')
    elif basis in ('SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP','SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS'):
        fields={x['name']:x['value'] for x in raw['fields']};stamp=fields['timeStamp']
        if basis.startswith('SZ_'):event=pd.to_datetime(stamp,format='%Y%m%d%H%M%S%f')
        else:event=pd.to_datetime(day+' '+str(stamp).zfill(6),format='%Y-%m-%d %H%M%S')
    else:raise ValueError('unknown source time basis '+str(basis))
    hours=(pd.Timestamp(row['source_event_time'])-event).total_seconds()/3600
    if hours not in (0.,8.):raise ValueError('unconfirmed event clock offset '+str(hours))
    return int(hours),str(event)


def clock_census(a,calendar,budget):
    path=a.root/'clock-map.json';state=json.loads(path.read_text()) if path.exists() else dict(complete=False,probes=[],rules={},revision=a.revision)
    seen={(r['date'],r['market']) for r in state['probes']}
    cols=['code','source_event_time','source_time_basis','run_id','raw_fields_json','decoded_json']
    def probe(task):
        day,market=task;lo,hi=SMALL[market]
        sql=f"SELECT {','.join(cols)} FROM l2.snapshot WHERE date = '{day}' AND code >= '{lo}' AND code <= '{hi}' LIMIT 5"
        f=bounded_snapshot_sql(sql,cols,budget,stage='snapshot-event-clock-census',day=day);samples=[]
        for row in f.to_dict('records'):
            try:hours,event=clock_offset(row,day)
            except Exception as error:raise ValueError(day+' '+market+' '+str(error)) from error
            row.pop('raw_fields_json');row.pop('decoded_json');row.update(offset_hours=hours,raw_event_clock=event);samples.append(row)
        if not samples:raise ValueError('clock probe unexpectedly empty '+day+' '+market)
        return dict(date=day,market=market,samples=samples,sql_sha256=hashlib.sha256(sql.encode()).hexdigest())
    with ThreadPoolExecutor(max_workers=min(2,account_sql_limit())) as pool:
        for row in pool.map(probe,[(d,m) for d in calendar for m in SMALL if (d,m) not in seen]):
            for sample in row['samples']:
                key=sample['source_time_basis']+'|'+sample['run_id'];hours=sample['offset_hours']
                if key in state['rules'] and state['rules'][key]!=hours:raise ValueError('conflicting event clocks within ingestion batch '+key)
                state['rules'][key]=hours
            state['probes'].append(row)
            if len(state['probes'])%40==0:durable_json(path,state);print(json.dumps(dict(stage='clock_census',completed=len(state['probes']),rules=len(state['rules']))),flush=True)
    state['complete']=len(state['probes'])==len(calendar)*2;state['completion_revision']=a.revision;durable_json(path,state);print(json.dumps(dict(stage='clock_census_complete',probes=len(state['probes']),rules=len(state['rules']))),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True);p.add_argument('--control',type=Path,required=True)
    p.add_argument('--r01',type=Path,required=True);p.add_argument('--revision',required=True)
    p.add_argument('--clock-map',action='store_true')
    a=p.parse_args()
    if os.environ.get('USER')!='wangly':raise ValueError('coverage runs on wangly')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=a.revision:raise ValueError('execution SHA differs')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    r01=a.r01/'values/manifest.json';source=json.loads(r01.read_text());calendar=source['calendar']
    assert len(calendar)==764 and max(calendar)=='2026-10-30'
    a.root.mkdir(parents=True,exist_ok=True);a.control.mkdir(parents=True,exist_ok=True)
    budget=Budget(a.control/'query-budget')
    # This is a total probe budget, independent of the unchanged shared SQL slots.
    budget.value['XSHG'].update(max_queries=5000,max_bytes=256<<20)
    if a.clock_map:return clock_census(a,calendar,budget)
    path=a.root/'coverage-census.json';state=json.loads(path.read_text()) if path.exists() else dict(complete=False,probes=[],confirmations=[],started_at=datetime.now(timezone.utc).isoformat(),
        r01_manifest_sha256=hashlib.sha256(r01.read_bytes()).hexdigest(),revision=a.revision)
    assert state['r01_manifest_sha256']==hashlib.sha256(r01.read_bytes()).hexdigest()
    seen={(r['date'],r['market']) for r in state['probes']}
    started=time.perf_counter()
    def probe(task):
        day,market=task;sql=probe_sql(day,market)
        f=bounded_snapshot_sql(sql,['code','date','source_event_time'],budget,stage='fc-gap-snapshot-date-probe',day=day)
        values=f.source_event_time.replace({'NULL':None,'':None})
        timestamps=pd.to_datetime(values,errors='coerce')
        return dict(date=day,market=market,rows=len(f),samples=f.to_dict('records'),
            null_event_times=int(values.isna().sum()),unparseable_nonnull_times=int((values.notna()&timestamps.isna()).sum()),
            decoded_dates=sorted(set(str(t.date()) for t in timestamps.dropna())),sql_sha256=hashlib.sha256(sql.encode()).hexdigest())
    # Compare latest and established source dates before the complete census.
    priority=[(d,m) for d in ['2026-10-30','2026-06-30'] for m in SMALL]
    tasks=priority+[(d,m) for d in calendar for m in SMALL if (d,m) not in priority]
    with ThreadPoolExecutor(max_workers=min(2,account_sql_limit())) as pool:
        for row in pool.map(probe,[t for t in tasks if t not in seen]):
            state['probes'].append(row)
            if len(state['probes'])<=4 or len(state['probes'])%40==0:
                durable_json(path,state);print(json.dumps(dict(stage='snapshot_census',completed=len(state['probes']),last=row,elapsed_seconds=time.perf_counter()-started)),flush=True)
    durable_json(path,state)
    # Empty small intervals are only candidates: confirm over every ordinary-A-share board.
    confirmed={(r['date'],r['market']) for r in state['confirmations']}
    for r in state['probes']:
        if r['rows'] or (r['date'],r['market']) in confirmed:continue
        checks=[]
        for bounds in RANGES[r['market']]:
            sql=probe_sql(r['date'],r['market'],bounds=bounds)
            f=bounded_snapshot_sql(sql,['code','date','source_event_time'],budget,stage='fc-gap-snapshot-empty-confirm',day=r['date'])
            checks.append(dict(bounds=bounds,rows=len(f),samples=f.to_dict('records'),sql_sha256=hashlib.sha256(sql.encode()).hexdigest()))
        state['confirmations'].append(dict(date=r['date'],market=r['market'],absent=all(x['rows']==0 for x in checks),checks=checks))
        if len(state['confirmations'])%20==0:durable_json(path,state);print(json.dumps(dict(stage='snapshot_empty_confirm',completed=len(state['confirmations']))),flush=True)
    presence={(r['date'],r['market']):bool(r['rows']) for r in state['probes']}
    for r in state['confirmations']:presence[(r['date'],r['market'])]=not r['absent']
    state['summary']={}
    for m in SMALL:
        have=[d for d in calendar if presence[(d,m)]];missing=[d for d in calendar if not presence[(d,m)]]
        state['summary'][m]=dict(present_dates=have,absent_dates=missing,present_ranges=intervals(calendar,have),absent_ranges=intervals(calendar,missing))
    state.update(complete=True,completed_at=datetime.now(timezone.utc).isoformat(),wall_seconds=time.perf_counter()-started,budget=budget.value)
    durable_json(path,state);print(json.dumps(dict(stage='snapshot_census_complete',summary={m:{'present':len(v['present_dates']),'absent':len(v['absent_dates']),'present_ranges':v['present_ranges'],'absent_ranges':v['absent_ranges']} for m,v in state['summary'].items()},wall_seconds=state['wall_seconds'])),flush=True)


if __name__=='__main__':main()
