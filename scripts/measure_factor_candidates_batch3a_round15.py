"""Bounded, synthetic workload measurements; produces no research factor panel."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import multiprocessing as mp
from pathlib import Path
import time

import numpy as np
import pandas as pd

import run_factor_candidates_batch3a_round15 as runner
import verify_factor_candidates_batch3a_round15 as oracle


def finite_cycle(values, count):
    values=pd.to_numeric(values,errors='coerce').to_numpy(float)
    values=values[np.isfinite(values)]
    synthetic=not len(values) or len(np.unique(values))<2
    if synthetic:values=np.asarray([1.,2.,3.,5.])
    return values[np.arange(count)%len(values)],synthetic


def dense_history(raw,calendar,pool,opened,closed):
    codes=sorted(pool.code.unique())
    positions=np.linspace(0,len(codes)-1,min(64,len(codes)),dtype=int)
    selected=[codes[i] for i in positions]
    grid=runner.base.lifecycle_grid(raw.loc[raw.code.isin(selected)],calendar)
    synthetic=[]
    for c in runner.STOCK_RAW:
        grid[c],fallback=finite_cycle(opened[c],len(grid))
        if fallback:synthetic.append(c)
    for c in ['close_U','close_auction_volume']:
        grid[c],fallback=finite_cycle(closed[c],len(grid))
        if fallback:synthetic.append(c)
    runner._GROUPS={c:g for c,g in grid.groupby('code',sort=False)}
    runner._CALENDAR=calendar
    wall=time.perf_counter()
    try:
        chunks=[list(x) for x in np.array_split(selected,60) if len(x)]
        with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
            parts=list(executor.map(runner.stock_chunk,chunks,chunksize=1,buffersize=30))
    finally:runner._GROUPS=None
    elapsed=time.perf_counter()-wall
    values=pd.concat([p[0] for p in parts],ignore_index=True)
    cpu=sum(p[1] for p in parts)
    return values,dict(sample_codes=len(selected),sample_rows=len(grid),calendar_days=len(calendar),
        wall_seconds=elapsed,cpu_seconds=cpu,effective_cores=cpu/elapsed,
        full_stock_wall_scenario_seconds=elapsed*len(codes)/len(selected),
        full_stock_cpu_scenario_seconds=cpu*len(codes)/len(selected),
        synthetic_fallback_columns=synthetic,
        role='timing only; finite daily values recycled across the complete calendar; all outputs discarded')


def dense_cross(joined,days,bounds,history):
    frames={};synthetic=[]
    for day in days:
        frame=joined.loc[joined.date.eq(day)].copy()
        for c in history:
            if c in ('date','code'):continue
            frame[c],fallback=finite_cycle(history[c],len(frame))
            if fallback:synthetic.append(c)
        frames[day]=frame
    runner._CROSS=frames;runner._BOUNDS=bounds
    wall=time.perf_counter()
    try:
        with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
            results=list(executor.map(runner.day_cross,days,chunksize=1,buffersize=30))
    finally:runner._CROSS=runner._BOUNDS=None
    elapsed=time.perf_counter()-wall
    cpu=sum(r[3] for r in results)
    return dict(dates=days,rows=sum(len(f) for f in frames.values()),wall_seconds=elapsed,cpu_seconds=cpu,
        effective_cores=cpu/elapsed,full_cross_wall_scenario_seconds=elapsed*683/len(days),
        full_cross_cpu_scenario_seconds=cpu*683/len(days),synthetic_fallback_columns=sorted(set(synthetic)),
        role='timing only; real date/industry/suspension membership, dense synthetic history fields; outputs discarded')


def correlation_probe(_):
    cpu,wall=time.process_time(),time.perf_counter()
    oracle.pair_job(('timing_a','timing_b'))
    return dict(wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu)


def dense_correlations(rows,pairs):
    rng=np.random.default_rng(15)
    previous=oracle._STOCK,oracle._SCOPES
    oracle._STOCK=pd.DataFrame(dict(timing_a=rng.standard_normal(rows),timing_b=rng.standard_normal(rows)))
    oracle._SCOPES=dict(timing_a='stock',timing_b='stock')
    wall=time.perf_counter()
    try:
        with ProcessPoolExecutor(max_workers=4,mp_context=mp.get_context('fork')) as executor:
            trials=list(executor.map(correlation_probe,range(4)))
    finally:oracle._STOCK,oracle._SCOPES=previous
    elapsed=time.perf_counter()-wall
    serial=max(r['wall_seconds'] for r in trials)*pairs
    return dict(rows_per_pair=rows,measured_pairs=4,formal_pairs=pairs,trials=trials,wall_seconds=elapsed,
        serial_full_pair_scenario_seconds=serial+max(0.,elapsed-max(r['wall_seconds'] for r in trials)),
        role='timing only; two seeded dense numeric vectors; no prices, returns or factor results')


def publication(args,columns=23,rows=50000):
    from cleanup_s3_retired_trials import client,filesystem_check
    rng=np.random.default_rng(15)
    sample=pd.DataFrame(rng.standard_normal((rows,columns)),columns=['timing_probe_'+str(i) for i in range(columns)])
    sample['timing_row']=np.arange(rows,dtype=np.int64)
    path=args.root/'performance'/('publication-'+args.attempt+'.parquet')
    if path.exists():raise ValueError('timing publication probe already exists')
    started=time.perf_counter()
    record=runner.base.write_frame(sample,path)
    runner.batch2.native_readback(args.root,[record])
    elapsed=time.perf_counter()-started
    objects=client('wangly')
    key=path.relative_to('/home/wangly/hdd-store').as_posix()
    meta_started=time.perf_counter()
    target=objects.head(key)
    filesystem_check('wangly',target,objects)
    metadata_seconds=time.perf_counter()-meta_started
    hash_started=time.perf_counter()
    if objects.hash(target)!=record['sha256']:raise ValueError('timing probe bytes changed')
    hash_seconds=time.perf_counter()-hash_started
    return dict(record=record,logical_numeric_bytes=int(sample.memory_usage(index=False,deep=True).sum()),
        publication_and_native_readback_seconds=elapsed,metadata_seconds=metadata_seconds,
        native_hash_seconds=hash_seconds,removed=False,review_date='2026-11-12',
        consumer='round15 publication-cost review; isolated unregistered seeded numeric sample',
        role='timing only; retained within the control envelope; no factor ID or research-result manifest')


def measure(args,raw,calendar,pool,receipts,joined,pair_count):
    opened,closed,bounds=runner.materialize(receipts)
    days=[d for r in receipts for d in r['days']]
    history,hist=dense_history(raw,calendar,pool,opened,closed)
    cross=dense_cross(joined,days,bounds,history)
    corr=dense_correlations(int(pool.date.ge('2024-01-02').sum()),pair_count)
    pub=publication(args)
    return dict(history=hist,cross=cross,correlations=corr,publication=pub,
        scientific_outputs_persisted=False,raw_snapshots_persisted=False,
        memory_envelope_bytes=2<<30,scope='bounded CPU/IO cost evidence; not an additional factor definition or historical run')


def budget(cost,timing,validation,receipts,pool,industry,calendar,selection,
           setup_seconds,acceptance_seconds,preview_seconds,recovery_seconds,redeployment_seconds):
    """Use measured rates and explicit scope sizes, with no assumed concurrency gain."""
    acquired=sum(len(r['days']) for r in receipts)
    n_batches=len(receipts)+(len(calendar)-acquired+3)//4
    source_bytes=sum(Path(f['path']).stat().st_size for r in receipts for f in r['files'])
    recovery=recovery_seconds*max(n_batches/len(receipts),(1<<30)/max(1,source_bytes))
    forms=timing['wall_seconds']+max(0.,cost['history']['full_stock_wall_scenario_seconds']-timing['stock_wall_seconds'])
    forms+=max(0.,cost['cross']['full_cross_wall_scenario_seconds']-timing['cross_wall_seconds'])
    forms+=max(0.,recovery-timing['primitive_read_seconds'])
    actual_per_code=timing['stock_worker_cpu_seconds']/max(1,pool.code.nunique())
    dense_per_code=cost['history']['cpu_seconds']/max(1,cost['history']['sample_codes'])
    density=max(1.,dense_per_code/max(1e-9,actual_per_code))
    acceptance=acceptance_seconds+validation['shared_prefix_wave_seconds']*(density-1.)
    acceptance+=max(0.,cost['correlations']['serial_full_pair_scenario_seconds']-validation['correlation_wall_seconds'])
    full_rows=int(pool.date.ge('2024-01-02').sum())
    industry_rows=len(industry.loc[industry.date.ge('2024-01-02')])
    logical=full_rows*(23*8+24)+683*(14*8+16)+industry_rows*(2*8+24)
    pub=cost['publication']
    final_publish=max(preview_seconds*683/5,pub['publication_and_native_readback_seconds']*logical/pub['logical_numeric_bytes'])
    primitive_objects=n_batches*(3 if selection['batch_publication'] else 9)
    closeout=primitive_objects*2*pub['metadata_seconds']
    closeout+=2*(1<<30)*pub['native_hash_seconds']/max(1,pub['record']['bytes'])+final_publish
    failure=60+redeployment_seconds+setup_seconds+recovery+max(r['wall_seconds'] for r in receipts)
    return dict(setup_seconds=setup_seconds,full_calendar_forms_seconds=forms,
        estimated_final_publish_seconds=final_publish,acceptance_and_closeout_scenario_seconds=acceptance+closeout+failure,
        acceptance_scenario_seconds=acceptance,cleanup_scenario_seconds=closeout,
        checkpoint_revalidation_scenario_seconds=recovery,checkpoint_revalidation_observed_seconds=recovery_seconds,
        full_logical_bytes=logical,primitive_objects_scenario=primitive_objects,
        one_failure_scenario_seconds=failure,redeployment_observed_seconds=redeployment_seconds,
        scope_primitive_byte_cap=1<<30,dense_history_cpu_ratio=density,
        method='maximum measured dense rates; serial correlation scenario; native metadata/hash rates; no arbitrary speed factor')
