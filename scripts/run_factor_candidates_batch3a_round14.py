"""Bounded page scheduling and exact regression for the frozen batch 3a."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import gc
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import queue
import time
import traceback
from contextlib import ExitStack

import run_factor_candidates_batch3a as old
import factor_candidates_round14_support as support
import check_factor_candidates_round14 as clocks
from algobench.durable_control import durable_json
from algobench.formal_exactness import frame_exactness_identity
from sirui_trading_window import BEIJING
import numpy as np
import pandas as pd
import pyarrow as pa

math3,base,gap = old.math3,old.base,old.gap
REGRESSION_DAYS = ('2024-08-13','2025-03-18','2025-08-26','2026-01-14')
OLD_ROOT = support.guard.ROOT/'batch3a/fc-batch3a-20261104-r01/runs/r01'
_REFS = _CLOCK = _ROOT = _QUEUE = _SLOTS = _STOP = None


def exact_frame(left,right):
    if list(left.columns)!=list(right.columns): raise ValueError('primitive column order differs')
    if not left.dtypes.equals(right.dtypes): raise ValueError('primitive dtypes differ')
    if len(left)!=len(right): raise ValueError('primitive row count differs')
    for c in left:
        a,b=left[c].to_numpy(),right[c].to_numpy()
        if pd.api.types.is_float_dtype(left[c]):
            if not np.array_equal(a.view(np.uint64),b.view(np.uint64)):
                ix=np.flatnonzero(a.view(np.uint64)!=b.view(np.uint64))[:10]
                raise ValueError('primitive float bits differ: '+c+' '+str(ix.tolist()))
        elif not np.array_equal(a,b): raise ValueError('primitive values differ: '+c)


def exact_rows(left,right):
    a=pd.DataFrame([r[0] for r in left]);b=pd.DataFrame([r[0] for r in right])
    exact_frame(a,b)
    for x,y in zip(left,right):
        for key in x[1]:
            if not np.array_equal(x[1][key],y[1][key]): raise ValueError('breadth count differs: '+key)


def reduce_page(job):
    day,market,page,frame,mode = job[:5]
    cpu,wall=time.process_time(),time.perf_counter()
    refs=job[5] if len(job)>5 else _REFS[(day,market)]
    if mode=='numpy':
        result=math3.opening_page(frame,day,refs)
        future=frame.groupby('code',sort=False).tail(1).copy()
        future['source_event_time']=pd.Timestamp(day+' 09:35:00')
        future.loc[:,list(math3.NUMERIC)]=987654321.
        altered=math3.opening_page(pd.concat([frame,future],ignore_index=True),day,refs)
        exact_rows(result,altered)
    else:
        result=[]
        for code,f in frame.groupby('code',sort=False):
            if code not in refs: raise ValueError('source code outside frozen pool')
            ref=refs[code]
            row,arrays=math3.opening(f,day,ref['limit_down'],ref['limit_up'])
            future=f.tail(1).copy();future['source_event_time']=pd.Timestamp(day+' 09:35:00')
            future.loc[:,list(math3.NUMERIC)]=987654321.
            changed,other=math3.opening(pd.concat([f,future],ignore_index=True),day,ref['limit_down'],ref['limit_up'])
            exact_rows([(row,arrays)],[(changed,other)])
            row.update(date=day,code=str(code));result.append((row,arrays))
    for row,_ in result:
        if np.isfinite(row['auction_open']) and row['auction_open']!=refs[row['code']]['open']:
            raise ValueError('actual opening match differs from signed L1 '+day+'/'+row['code'])
    for row,arrays in result:
        if refs[row['code']].get('is_suspended',False):
            for key,value in arrays.items():
                arrays[key]=np.zeros_like(value) if isinstance(value,np.ndarray) else 0
    return dict(day=day,market=market,page=page,rows=result,cpu_seconds=time.process_time()-cpu,
                wall_seconds=time.perf_counter()-wall)


def reduce_close_page(job):
    day,market,page,frame,mode,refs = job
    cpu,wall=time.process_time(),time.perf_counter()
    result=[]
    for code,f in frame.groupby('code',sort=False):
        ref=refs[str(code)]
        row=math3.closing(f,day,ref['close'],ref['minute_volume'],ref['auction_volume'])
        later=f.tail(1).copy();later['source_event_time']=pd.Timestamp(day+' 15:05:00')
        later.loc[:,list(math3.NUMERIC)]=987654321.
        changed=math3.closing(pd.concat([f,later],ignore_index=True),day,ref['close'],ref['minute_volume'],ref['auction_volume'])
        if any(not (row[k]==changed[k] or (pd.isna(row[k]) and pd.isna(changed[k]))) for k in row):
            raise ValueError('post-window close frame changed the causal reduction')
        row.update(date=day,code=str(code));result.append((row,{}))
    return dict(day=day,market=market,page=page,rows=result,cpu_seconds=time.process_time()-cpu,
                wall_seconds=time.perf_counter()-wall,kind='closing')


def compute_init():
    pa.set_cpu_count(1);pa.set_io_thread_count(1)


def fetch_init(clock,root,messages,slots,stop):
    global _CLOCK,_ROOT,_QUEUE,_SLOTS,_STOP
    _CLOCK,_ROOT,_QUEUE,_SLOTS,_STOP=clock,Path(root),messages,slots,stop
    compute_init()
    gap._CLOCK_OFFSETS=dict(_CLOCK['base_rules'])
    gap._CLOCK_DAY_RULES={}
    gap._ROOT=gap._PROGRESS_ROOT=_ROOT/'clock-runtime'
    old._OUT=_ROOT


def put_message(value):
    while True:
        try: _QUEUE.put(value,timeout=1);return
        except queue.Full: continue


def slot():
    while not _STOP.is_set():
        if _SLOTS.acquire(timeout=1): return
    raise RuntimeError('page dispatch cancelled after the first failure')


def current_rules(day):
    result=dict(_CLOCK['base_rules']);result.update(_CLOCK['by_date'].get(day,{}))
    return result


def refresh_empty_market(day,market):
    from algobench.audits.server_inputs import Budget
    # The census and a runtime recovery have independent, explicit receipts.
    # A market job owns this path; no second producer can refresh it concurrently.
    root=_ROOT/'clock-runtime'/(day+'-'+market)
    if (root/'empty-window-refresh.json').exists(): raise ValueError('one empty-window refresh already attempted')
    probes=[p for p in _CLOCK['probes'] if p['date']==day and p['market']==market and p['status']=='verified']
    if not probes:
        source=_CLOCK['source']
        if base._sha256_file(source['path'])!=source['sha256']:
            raise ValueError('original clock evidence changed before empty-window refresh')
        original=json.loads(Path(source['path']).read_text())
        samples=[s for p in original['probes'] if p['date']==day and p['market']==market for s in p['samples']]
        identities=sorted({(s['source_time_basis'],s['run_id']) for s in samples})
        probes=[dict(date=day,market=market,code=clocks.CODES[market],source_time_basis=basis,run_id=run,
                     old_offset=original['rules'][basis+'|'+run],current_offset=current_rules(day)[basis+'|'+run],status='verified')
                for basis,run in identities]
    if not probes: raise ValueError('empty window has no signed date/market identity')
    budget=Budget(root/'budget');budget.value['XSHG'].update(max_queries=len(probes),max_bytes=(len(probes)+1)*(64 << 20))
    changed=False;rows=[]
    for p in probes:
        row=clocks.refresh_identity(p,budget)
        changed |= row['current_offset']!=p['current_offset']
        rows.append(row)
    support.immutable_json(root/'empty-window-refresh.json',dict(date=day,market=market,changed=changed,probes=rows))
    if not changed: raise ValueError('current clock is unchanged and the complete source window is empty '+day+'/'+market)
    return {r['source_time_basis']+'|'+r['run_id']:r['current_offset'] for r in rows}


def fetch_job(job):
    day,market,capture,inline,refs = job[:5]
    kind=job[5] if len(job)>5 else 'opening'
    inline_mode=job[6] if len(job)>6 else 'old'
    start,end=('09:15:00','09:35:00') if kind=='opening' else ('15:00:00','15:05:00')
    reducer=reduce_page if kind=='opening' else reduce_close_page
    cpu,wall=time.process_time(),time.perf_counter();page=0
    rules=current_rules(day);gap._CLOCK_OFFSETS=dict(rules)
    codes=sorted(refs)
    def consume(frame):
        nonlocal page
        if _STOP.is_set(): raise RuntimeError('cancelled source consumer')
        size=int(frame.memory_usage(index=True,deep=True).sum())
        if size>512 << 20: raise ValueError('decoded page exceeds the 512MiB admission envelope')
        page_refs={str(c):refs[str(c)] for c in frame.code.unique()}
        result=reducer((day,market,page,frame,inline_mode,page_refs)) if inline else None
        put_message(dict(kind='page',day=day,market=market,page=page,frame=frame if capture or not inline else None,
                         result=result,decoded_bytes=size,refs=page_refs,reduction_kind=kind))
        page+=1
    try:
        if not codes: raise ValueError('empty frozen day/market pool')
        _,events=old.acquire(day,codes,start,end,None,clock_rules=rules,page_consumer=consume,
            before_page=slot,page_failure=_SLOTS.release,arrow_threads=1,progress=False)
        if not sum(e['read_rows'] for e in events):
            rules.update(refresh_empty_market(day,market));gap._CLOCK_OFFSETS=dict(rules)
            _,extra=old.acquire(day,codes,start,end,None,clock_rules=rules,page_consumer=consume,
                before_page=slot,page_failure=_SLOTS.release,arrow_threads=1,progress=False)
            events.extend(extra)
            if not sum(e['read_rows'] for e in extra): raise ValueError('complete market window remains empty after clock refresh')
        put_message(dict(kind='done',day=day,market=market,events=events,page_count=page,
            cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall))
    except BaseException as e:
        put_message(dict(kind='error',day=day,market=market,error=type(e).__name__+': '+str(e),traceback=traceback.format_exc()))
        put_message(dict(kind='done',day=day,market=market,events=[],page_count=page,
            cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall,failed=True))


def pipeline(days,*,capture=False,inline=False,mode='numpy',jobs=None):
    global _QUEUE,_SLOTS,_STOP
    ctx=mp.get_context('spawn');_QUEUE=ctx.Queue(maxsize=4);_SLOTS=ctx.BoundedSemaphore(11);_STOP=ctx.Event()
    jobs=jobs if jobs is not None else [(d,m,capture,inline,_REFS[(d,m)]) for d in days for m in ('szse','sse')]
    cache=[];results=[];sources=[];pending={};done=0;first=None;cache_bytes=0
    wall=time.perf_counter();last=time.monotonic()
    with ExitStack() as stack:
        reducers=None if inline else stack.enter_context(ProcessPoolExecutor(max_workers=11,mp_context=ctx,initializer=compute_init))
        fetchers=stack.enter_context(ProcessPoolExecutor(max_workers=2,mp_context=ctx,initializer=fetch_init,
            initargs=(_CLOCK,str(_ROOT),_QUEUE,_SLOTS,_STOP)))
        dispatched=[fetchers.submit(fetch_job,job) for job in jobs]
        while done<len(jobs) or pending:
            try:
                message=_QUEUE.get(timeout=.1);last=time.monotonic()
            except queue.Empty: message=None
            if message:
                kind=message['kind']
                if kind=='page':
                    if first: _SLOTS.release()
                    elif inline:
                        if capture:
                            cache.append((message['day'],message['market'],message['page'],message['frame']))
                            cache_bytes+=message['decoded_bytes']
                            if cache_bytes>8 << 30:
                                first=dict(stage='cache',error='four-day raw RAM cache exceeds 8GiB');_STOP.set()
                        results.append(message['result']);_SLOTS.release()
                    else:
                        reducer=reduce_page if message['reduction_kind']=='opening' else reduce_close_page
                        future=reducers.submit(reducer,(message['day'],message['market'],message['page'],message['frame'],mode,message['refs']))
                        pending[future]=dict(day=message['day'],market=message['market'],page=message['page'])
                elif kind=='error':
                    if first is None: first=message;_STOP.set()
                elif kind=='done': sources.append(message);done+=1
            for future in list(pending):
                if not future.done(): continue
                identity=pending.pop(future)
                try: results.append(future.result())
                except BaseException as e:
                    if first is None:
                        first=dict(stage='reduce',**identity,error=type(e).__name__+': '+str(e),traceback=traceback.format_exc());_STOP.set()
                finally: _SLOTS.release()
            broken=[f for f in dispatched if f.done() and f.exception() is not None]
            if broken:
                first=first or dict(stage='producer',error=str(broken[0].exception()));_STOP.set()
                if all(f.done() for f in dispatched) and not pending and time.monotonic()-last>2: break
            if time.monotonic()-last>180 and not pending:
                first=first or dict(stage='producer',error='no source/control message for 180 seconds');_STOP.set()
    _QUEUE.close();_QUEUE.join_thread()
    if first:
        support.immutable_json(_ROOT/'pipeline-failure.json',first)
        raise ValueError('bounded pipeline failed: '+first['error'])
    return results,sources,cache,dict(wall_seconds=time.perf_counter()-wall,cache_decoded_bytes=cache_bytes,
        reduce_cpu_seconds=sum(r['cpu_seconds'] for r in results),source_cpu_seconds=sum(r['cpu_seconds'] for r in sources))


def cached_reduce(cache,mode,workers):
    wall=time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('spawn'),initializer=compute_init) as executor:
        pending=deque();result=[]
        for d,m,p,f in cache:
            refs={str(c):_REFS[(d,m)][str(c)] for c in f.code.unique()}
            pending.append(executor.submit(reduce_page,(d,m,p,f,mode,refs)))
            if len(pending)==11:result.append(pending.popleft().result())
        result.extend(f.result() for f in pending)
    dates=len({r[0] for r in cache})
    return result,dict(wall_seconds=time.perf_counter()-wall,cpu_seconds=sum(r['cpu_seconds'] for r in result),workers=workers,
        effective_cores=sum(r['cpu_seconds'] for r in result)/(time.perf_counter()-wall),date_count=dates,
        mean_date_wall_seconds=(time.perf_counter()-wall)/dates,
        mean_date_cpu_seconds=sum(r['cpu_seconds'] for r in result)/dates,
        scope='cached same four-day raw pages; source fetch excluded')


def daily_frames(results,days):
    out={};bounds={}
    for day in days:
        rows=[row for page in results if page['day']==day for row in page['rows']]
        f=pd.DataFrame([r[0] for r in rows]).sort_values('code',kind='stable').reset_index(drop=True)
        if f.code.duplicated().any(): raise ValueError('overlapping stock pages')
        out[day]=f
        a=[r[1] for r in rows]
        bounds[day]={side:dict(eligible=sum(x[side+'_eligible'] for x in a),
            valid=np.sum([x['visible']*x[side+'_eligible'] for x in a],axis=0).tolist(),
            blocked=np.sum([x[side] for x in a],axis=0).tolist()) for side in ('lower','upper')}
    return out,bounds


def initialize(args,days):
    global _REFS,_CLOCK,_ROOT
    _ROOT=args.root/'runs'/args.attempt
    _CLOCK=json.loads((args.root/getattr(args,'clock_name','clock-map-r14.json')).read_text())
    raw,calendar,pool=old.inputs()
    _REFS={(d,m):g.set_index('code')[['open','limit_down','limit_up']].to_dict('index')
           for (d,m),g in pool.loc[pool.date.isin(days)].groupby(['date','market'],sort=False)}
    return raw,calendar,pool


def benchmark(args):
    support.require(args,'batch3a-benchmark')
    start=datetime.now(BEIJING).isoformat();wall=time.perf_counter()
    old.frozen_registry()
    initialize(args,REGRESSION_DAYS)
    baseline,sources,cache,base_time=pipeline(REGRESSION_DAYS,capture=True,inline=True)
    reference={}
    for d in REGRESSION_DAYS:
        receipt=json.loads((OLD_ROOT/'primitives'/('open-'+d+'.json')).read_text())
        reference[d]=base.read_checked(receipt['file'])
    base_frames,base_bounds=daily_frames(baseline,REGRESSION_DAYS)
    for d in REGRESSION_DAYS: exact_frame(base_frames[d],reference[d])
    cached_baseline,t0=cached_reduce(cache,'old',2)
    p0,b0=daily_frames(cached_baseline,REGRESSION_DAYS)
    for d in REGRESSION_DAYS:
        exact_frame(p0[d],reference[d])
        if b0[d]!=base_bounds[d]:raise ValueError('cached baseline bounds differ')
    old_parallel,t1=cached_reduce(cache,'old',11)
    p1,b1=daily_frames(old_parallel,REGRESSION_DAYS)
    for d in REGRESSION_DAYS:
        exact_frame(p1[d],reference[d])
        if b1[d]!=base_bounds[d]:raise ValueError('parallel bounds differ')
    numpy_result,t2=cached_reduce(cache,'numpy',11)
    p2,b2=daily_frames(numpy_result,REGRESSION_DAYS)
    for d in REGRESSION_DAYS:
        exact_frame(p2[d],reference[d])
        if b2[d]!=base_bounds[d]:raise ValueError('NumPy bounds differ')
    _,states,suspension_proof=support.batch2.load_states(support.batch2.SUSPENSIONS)
    state_lookup=states.loc[states.date.isin(REGRESSION_DAYS)].set_index(['date','code']).is_suspended
    for (day,market),refs in _REFS.items():
        for code,ref in refs.items():
            state=state_lookup.get((day,code))
            if pd.isna(state):raise ValueError('regression suspension identity missing')
            ref['is_suspended']=bool(state)
    active_result,active_timing=cached_reduce(cache,'numpy',11)
    active_frames,active_bounds=daily_frames(active_result,REGRESSION_DAYS)
    for d in REGRESSION_DAYS:exact_frame(active_frames[d],reference[d])
    core_trials=[]
    for cores,workers in ((4,2),(8,5),(16,11)):
        _,t=cached_reduce(cache[:4],'numpy',workers);core_trials.append(dict(core_budget=cores,**t))
    cache.clear();gc.collect()
    def publish_batch(batched):
        started=time.perf_counter();cpu=time.process_time();files=[]
        if batched:
            frame=pd.concat([p2[d] for d in REGRESSION_DAYS],ignore_index=True)
            files.append(base.write_frame(frame,args.root/'regression'/('batch-'+args.attempt+'.parquet')))
        else:
            for d in REGRESSION_DAYS:
                files.append(base.write_frame(p2[d],args.root/'regression'/(d+'-'+args.attempt+'.parquet')))
        support.batch2.native_readback(args.root,files)
        return dict(files=files,wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu,
                    seconds_per_date=(time.perf_counter()-started)/len(REGRESSION_DAYS))
    daily=publish_batch(False);batch=publish_batch(True)
    per_day=[]
    for d in REGRESSION_DAYS:
        def stats(r):
            pages=[p for p in r if p['day']==d]
            return dict(cpu_seconds=sum(p['cpu_seconds'] for p in pages),worker_wall_seconds=sum(p['wall_seconds'] for p in pages))
        per_day.append(dict(date=d,rows=len(p2[d]),bitwise_equal=True,baseline=stats(baseline),pool=stats(old_parallel),numpy=stats(numpy_result)))
    proof=dict(status='verified',revision=args.revision,start=start,end=datetime.now(BEIJING).isoformat(),wall_seconds=time.perf_counter()-wall,
        source_clock=dict(path=str(args.root/getattr(args,'clock_name','clock-map-r14.json')),
                          sha256=base._sha256_file(args.root/getattr(args,'clock_name','clock-map-r14.json'))),
        baseline=dict(**base_time,source_cpu_includes_inline_reduction=True),cached_baseline=t0,parallel_old=t1,numpy=t2,core_trials=core_trials,per_day=per_day,
        daily_publication=daily,batch_publication=batch,raw_snapshots_persisted=False,
        selected=dict(fetch_processes=2,arrow_threads=1,
            compute_processes=11 if t1['wall_seconds']<t0['wall_seconds'] else 0,multiprocessing='spawn',
            kernel='numpy' if t2['wall_seconds']<t1['wall_seconds'] else 'old',
            batch_publication=batch['wall_seconds']<daily['wall_seconds']),
        regression_dates=list(REGRESSION_DAYS),regression_bounds=base_bounds,source_events=sources,
        regression_active_bounds=active_bounds,active_bounds_timing=active_timing,suspension_proof=suspension_proof,
        scientific_identity=dict(preregister_sha256=base._sha256_file(old.PRE),kernel_sha256=base._sha256_file(Path(math3.__file__)),
                                 pipeline_sha256=base._sha256_file(Path(__file__))))
    support.immutable_json(args.root/'benchmark.json',proof)
    print(json.dumps(dict(stage='benchmark',status='verified',baseline=base_time,cached_baseline=t0,pool=t1,numpy=t2,
        daily_publish_seconds=daily['wall_seconds'],batch_publish_seconds=batch['wall_seconds'])),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','benchmark'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--attempt',default='benchmark-r01')
    p.add_argument('--clock-name',default='clock-map-r14.json')
    args=p.parse_args()
    if args.stage=='preflight':
        old.frozen_registry()
        clock=args.root/args.clock_name;proof=json.loads(clock.read_text())
        if not proof['base_rules']:raise ValueError('clock source rules absent')
        support.batch2.native_readback(args.root,[dict(path=str(clock),sha256=base._sha256_file(clock))])
        support.preflight(args,'batch3a-benchmark',evidence=dict(clock_path=str(clock),clock_sha256=base._sha256_file(clock),
            clock_complete=proof['complete'],preregister_sha256=base._sha256_file(old.PRE),
            kernel_sha256=base._sha256_file(Path(math3.__file__)),dates=list(REGRESSION_DAYS)))
    else: benchmark(args)


if __name__=='__main__':main()
