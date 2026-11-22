#!/usr/bin/env python3
"""Compute complete depth-match daily panels from fresh streamed L2 input."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, FIRST_COMPLETED, wait
from dataclasses import asdict
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
for source in ('scripts','因子/algobench/src','因子/lowlat/src','lv2_snapshot_workspace/src'):
    sys.path.insert(0,str(ROOT/source))

from algobench.depth_match_registry import depth_match_columns, depth_match_contract, load_depth_match_config, stable_hash, depth_match_registry_hash
from algobench.depth_match_run import atomic_json, file_hash, exact_checkout, require_approval, validate_dates, commit_day, validate_run, utc_now

_KERNELS_READY=False
QUERY_COLUMNS = {
    'order': ('seq','channel_no','code','qty','price','data_time','side','order_id','ord_type'),
    'trade': ('seq','channel_no','code','qty','price','data_time','bid_id','ask_id'),
    'cancel': ('seq','channel_no','code','qty','data_time','order_id'),
}


def ensure_worker_kernels():
    global _KERNELS_READY
    if _KERNELS_READY:return 0.,0.
    from algobench.depth_match_panel import prepare_depth_match_kernels
    started=time.perf_counter();cpu=time.process_time()
    cache=os.environ.get('NUMBA_CACHE_DIR')
    if os.name=='posix' and cache:
        import fcntl
        root=Path(cache);root.mkdir(parents=True,exist_ok=True)
        ready=root/'dm-signatures.ready'
        with (root/'dm-compile.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if not ready.exists():
                prepare_depth_match_kernels()
                ready.write_text('input-only signatures; no market-data warmup\n')
                _KERNELS_READY=True
            fcntl.flock(lock,fcntl.LOCK_UN)
        if not _KERNELS_READY:prepare_depth_match_kernels()
    else:prepare_depth_match_kernels()
    _KERNELS_READY=True
    return time.perf_counter()-started,time.process_time()-cpu


def compute_batch(batch, *, replay_options=None, shared_replay=None):
    import numpy as np
    from snapshot.events import build_event_stream
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    from algobench.formal_opening_depth_native import opening_depth
    if shared_replay is not None and len(batch) != 1:
        raise ValueError('shared depth replay belongs to one stock input')
    results=[]
    for raw in batch:
        started=time.perf_counter(); cpu=time.process_time()
        events=build_event_stream(raw.order,raw.trade,raw.cancel)
        normalized=time.perf_counter()
        native = opening_depth(raw, events, replay_options) if shared_replay is None else None
        prepare_seconds = prepare_cpu = 0.
        if native is None:
            prepare_seconds,prepare_cpu=ensure_worker_kernels()
            projected=project_depth_match_events(events,canonical_ordered=True,
                shared_replay=shared_replay,
                **({"replay_options": replay_options} if replay_options is not None else {}))
            replayed=time.perf_counter()
            values,diagnostics=aggregate_depth_match(projected)
            if len(projected) and not (projected.A>=0).any():
                detail=dict(reasons=projected.state_reason.value_counts().to_dict(),
                    channels=events.channel_no.unique().tolist(),order_types=events.loc[events.evtype.eq('order'),'ord_type'].value_counts().to_dict(),
                    zero_opponent_orders=int(projected.D1.eq(0).sum()),orders=len(projected))
                raise ValueError(f'{raw.date}/{raw.code}: no legal observable submission book; {json.dumps(detail,sort_keys=True)}')
            panel = dict(date=raw.date, code=raw.code, **values)
            audit = dict(date=raw.date, code=raw.code, **diagnostics)
            replay_stats = projected.attrs
        else:
            replayed = time.perf_counter()
            panel, audit = native
            replay_stats = {"native_book_replays": 1, "replay_plan_builds": 1}
        h=hashlib.sha256()
        for c in ('seq','channel_no','qty','price_i','order_id','bid_id','ask_id'):
            h.update(events[c].to_numpy(np.int64).tobytes())
        h.update(events.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64).tobytes())
        for c in ('side','ord_type','evtype'):
            h.update('\0'.join(events[c].astype(str)).encode())
        metrics=dict(code=raw.code,event_rows=len(events),input_hash=h.hexdigest(),
            shared_replay_reused=bool(replay_stats.get('shared_replay_reuses', 0)),
            native_book_replays=replay_stats.get('native_book_replays'),
            replay_plan_builds=replay_stats.get('replay_plan_builds'),
            shared_replay_array_bytes=shared_replay.retained_array_bytes if shared_replay is not None else 0,
            parse_normalize_seconds=normalized-started,sort_replay_seconds=replayed-normalized,
            score_reduce_hash_seconds=time.perf_counter()-replayed,wall_seconds=time.perf_counter()-started,
            cpu_seconds=time.process_time()-cpu,worker_pid=os.getpid(),
            kernel_prepare_seconds=prepare_seconds, kernel_prepare_cpu_seconds=prepare_cpu)
        if native is not None:
            metrics["depth_engine"] = "szse344_opening_depth"
        results.append((panel, audit, metrics))
    return results


def warm_worker():
    return os.getpid()


def compute_factor_only_day(day, codes, settings, scratch, *, scheduler_factory=None,
                            source_gap_registry=None, replay_options=None):
    """Use controller-selected dates under the model328 gate and resource contract."""
    from algobench.formal_depth_source import compute_depth_day
    return compute_depth_day(day, codes, settings, scratch, scheduler_factory=scheduler_factory,
        source_gap_registry=source_gap_registry, **({"replay_options": replay_options} if replay_options is not None else {}))


def run(args):
    import pandas as pd
    from algobench.config import load_config
    from algobench.formal_reference import load_formal_dates, load_formal_universe
    from snapshot.query_plan import QueryPlan,iter_raw_day_by_code
    exact_checkout(args.expected_revision)
    config=load_depth_match_config(args.config)
    if args.full_history:
        require_approval(args.gate,args.approval_record,revision=args.expected_revision,config=config)
    panel=args.run_root/'panel'
    if panel.exists(): raise FileExistsError('fresh panel directory required')
    panel.mkdir(parents=True)
    progress=args.scratch_root/'progress'/'heartbeat.json'
    atomic_json(progress,dict(status='initializing',completed_stocks=0,updated_at=utc_now()))
    config_hash=file_hash(args.config); runtime=config['runtime']
    atomic_json(args.run_root/'config.json',config)
    atomic_json(args.run_root/'registry.json',depth_match_contract())
    reference=load_config(ROOT/'因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml')
    calendar=load_formal_dates(reference,start_date='2026-04-01' if args.benchmark_single_day else '2024-01-01',
                               end_date='2026-04-01' if args.benchmark_single_day else '2026-06-30')
    dates=validate_dates(calendar,benchmark=args.benchmark_single_day)
    workers=int(runtime['replay_workers']); batch_size=int(runtime['replay_batch_codes'])
    if min(workers,batch_size,int(runtime['prefetch_queue_batches']))<1: raise ValueError('invalid concurrency')
    context=multiprocessing.get_context('spawn' if os.name=='nt' else 'fork')
    start=time.perf_counter(); day_manifests={}
    with ProcessPoolExecutor(max_workers=workers,mp_context=context) as executor:
        # Fork before starting query threads; imports and JIT remain inside command timing.
        warm=[executor.submit(warm_worker) for _ in range(workers)]
        for future in warm: future.result()
        for day in dates:
            day_start=time.perf_counter()
            universe=load_formal_universe(reference,[day]); codes=tuple(sorted(universe.code.astype(str).unique()))
            if not codes or any(len(c)!=6 or c[0] not in '03' for c in codes): raise ValueError('invalid point-in-time XSHE universe')
            plan=QueryPlan.for_research(day,codes,tables=('order','trade','cancel'),data_time_upper_bound=f'{day} 09:35:00',
                columns_by_table=QUERY_COLUMNS)
            identity=dict(date=day,codes=list(codes),revision=args.expected_revision,config_hash=config_hash,
                registry_hash=depth_match_registry_hash(),resource_hash=stable_hash(runtime),universe_hash=stable_hash(codes),
                input_identity=dict(database=os.environ.get('SIRUI_DB_NAME','l2'),source='Doris',cutoff=f'{day} 09:35:00',fresh=True))
            futures=set(); results=[]; batch=[]; seen=set(); telemetry=[]; max_queue=0
            def collect(block):
                if not futures: return
                done,_=wait(futures,timeout=None if block else 0,return_when=FIRST_COMPLETED)
                for future in done:
                    futures.remove(future); results.extend(future.result())
                atomic_json(progress,dict(status='running',date=day,expected_stocks=len(codes),completed_stocks=len(results),
                    in_flight_tasks=len(futures),queue_depth=len(batch),elapsed_seconds=time.perf_counter()-start,updated_at=utc_now()))
            extract_started=time.perf_counter()
            for raw in iter_raw_day_by_code(plan,backend=runtime['parser_backend'],arrow_threads=runtime['parser_threads_per_query'],
                                            telemetry_sink=lambda t:telemetry.append(asdict(t))):
                if raw.code in seen or raw.code not in codes: raise ValueError('query ownership conflict')
                seen.add(raw.code); batch.append(raw)
                if len(batch)>=batch_size:
                    futures.add(executor.submit(compute_batch,tuple(batch))); batch.clear()
                    max_queue=max(max_queue,len(futures)); collect(False)
                    if len(futures)>=workers*int(runtime['prefetch_queue_batches']): collect(True)
            if batch: futures.add(executor.submit(compute_batch,tuple(batch))); batch.clear()
            extract_wall=time.perf_counter()-extract_started
            while futures: collect(True)
            if seen!=set(codes) or len(results)!=len(codes): raise ValueError('incomplete streamed stock universe')
            results.sort(key=lambda r:r[0]['code'])
            p=pd.DataFrame([r[0] for r in results],columns=['date','code',*depth_match_columns()])
            d=pd.DataFrame([r[1] for r in results])
            reason_columns=[c for c in d if '__reason__' in c]
            d[reason_columns]=d[reason_columns].fillna(0)
            metrics=[r[2] for r in results]
            identity['input_hash']=stable_hash([(r['code'],r['input_hash']) for r in metrics])
            measured=dict(expected_stocks=len(codes),completed_stocks=len(results),failed_stocks=0,
                extract_wall_seconds=extract_wall,query=telemetry,max_in_flight=max_queue,
                stock_metrics=metrics,top_slow_stock_days=sorted(metrics,key=lambda r:r['wall_seconds'],reverse=True)[:20],
                worker_cpu_seconds=sum(r['cpu_seconds'] for r in metrics),day_wall_before_write=time.perf_counter()-day_start)
            measured['kernel_prepare_wait_seconds']=sum(r['kernel_prepare_seconds'] for r in metrics)
            measured['kernel_prepare_cpu_seconds']=sum(r['kernel_prepare_cpu_seconds'] for r in metrics)
            commit_day(panel/'days'/day,identity,p,d,measured)
            day_manifests[day]=file_hash(panel/'days'/day/'manifest.json')
            print(f'date={day} completed={len(results)}/{len(codes)} wall={time.perf_counter()-day_start:.3f}s',flush=True)
    manifest=dict(status='complete',revision=args.expected_revision,config_hash=config_hash,registry_hash=depth_match_registry_hash(),
        resource_hash=stable_hash(runtime),dates=list(dates),dates_hash=stable_hash(dates),benchmark=args.benchmark_single_day,
        full_history=args.full_history,columns=list(depth_match_columns()),day_manifests=day_manifests,
        panel_internal_wall_seconds=time.perf_counter()-start,completed_at=utc_now())
    atomic_json(panel/'run_manifest.json',manifest)
    validate_run(panel,args.expected_revision,config_hash)
    atomic_json(progress,dict(status='complete',completed_days=len(dates),updated_at=utc_now()))
    atomic_json(args.run_root/'progress_final.json',dict(status='complete',completed_days=len(dates),updated_at=utc_now()))
    return manifest


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('config','run-root','scratch-root'): p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-revision',required=True)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--benchmark-single-day',action='store_true'); mode.add_argument('--full-history',action='store_true')
    p.add_argument('--gate',type=Path);p.add_argument('--approval-record',type=Path)
    return p


if __name__=='__main__':
    run(parser().parse_args())
