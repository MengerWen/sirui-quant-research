"""Cold five-day gate and resumable production for the frozen 39-column batch."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import gc
import hashlib
import inspect
import json
import multiprocessing as mp
from pathlib import Path
import time

import numpy as np
import pandas as pd

import run_factor_candidates_batch3a_round14 as engine
import factor_candidates_batch3a_round15 as math3
import factor_candidates_round14_support as support
import factor_candidates_round15_runtime as runtime
import verify_factor_candidates_batch2 as common
from sirui_trading_window import BEIJING

old, base, batch2 = engine.old, engine.base, support.batch2
_GROUPS = _CALENDAR = _CROSS = _BOUNDS = None
STOCK_RAW = ['U','M','reference','auction_open','auction_volume','wiggle','variation','flips','tail_std',
             'revision','efficiency','tail_revision','spread','depth','depth_qty','upper_touch','lower_touch',
             'upper_unlocked','lower_unlocked','book_valid','auction_valid']
runtime.inherited()


def science(args, selection, *, source_only=False):
    identity=dict(preregister_sha256=base._sha256_file(old.PRE),
        reducer_sha256=base._sha256_file(Path(engine.math3.__file__)),
        pipeline_sha256=base._sha256_file(Path(engine.__file__)), selected=selection,
        source_collector_sha256=hashlib.sha256((inspect.getsource(source_batch)+inspect.getsource(regression_openings)+
            inspect.getsource(minute_job)+inspect.getsource(minute_init)).encode()).hexdigest(),
        benchmark_sha256=base._sha256_file(args.root/'benchmark.json'),
        clock_sha256=base._sha256_file(args.root/args.clock_name),
        input_manifest_sha256=base._sha256_file(batch2.RAW/'inputs/manifest.json'),source_batch_dates=4)
    if not source_only:
        identity.update(forms_sha256=base._sha256_file(Path(math3.__file__)),
            driver_sha256=hashlib.sha256((inspect.getsource(compute)+inspect.getsource(gate)).encode()).hexdigest(),
            verifier_sha256=base._sha256_file(Path(__file__).with_name('verify_factor_candidates_batch3a_round15.py')),
            cost_measurement_sha256=base._sha256_file(Path(__file__).with_name('measure_factor_candidates_batch3a_round15.py')))
    return identity


def setup(args):
    engine._ROOT = args.root/'runs'/args.attempt
    engine._CLOCK = json.loads((args.root/args.clock_name).read_text())
    raw, calendar, pool = old.inputs()
    _, states, suspension = batch2.load_states(batch2.SUSPENSIONS)
    pool = pool.merge(states, on=['date','code'], how='left', validate='one_to_one')
    if pool.loc[pool.date.ge('2024-01-02'), 'is_suspended'].isna().any():
        raise ValueError('signed formal suspension annotation missing')
    pool = base.attach_industry(pool, batch2.REFERENCE)
    proof = json.loads((args.root/'benchmark.json').read_text())
    if proof['status'] != 'verified' or proof['regression_dates'] != list(engine.REGRESSION_DAYS):
        raise ValueError('four-day exact regression has not passed')
    if proof['scientific_identity']['kernel_sha256'] != base._sha256_file(Path(engine.math3.__file__)):
        raise ValueError('kernel changed after bitwise regression')
    if proof['scientific_identity']['pipeline_sha256'] != base._sha256_file(Path(engine.__file__)):
        raise ValueError('page pipeline changed after bitwise regression')
    if set(proof['regression_active_bounds'])!=set(engine.REGRESSION_DAYS):
        raise ValueError('active regression coverage counts were not verified')
    return raw, calendar, pool, suspension, proof['selected']


def select_dates(amount):
    used = set(engine.REGRESSION_DAYS)|{'2026-10-23','2026-06-30','2026-07-03','2026-07-06','2026-10-30'}
    cold = amount.loc[(amount.index>='2024-01-03') & ~amount.index.isin(used)].sort_values(kind='stable')
    shifted = cold.loc[cold.index.isin(['2026-10-22','2026-10-28','2026-10-29'])]
    if shifted.empty:
        raise ValueError('no approved cold clock date remains')
    chosen = [str(cold.index[0]), str(cold.index[len(cold)//2]), str(cold.index[int((len(cold)-1)*.9)]),
              str(cold.index[-1]), str(shifted.idxmax())]
    for d in cold.index[::-1]:
        if len(set(chosen)) == 5:
            break
        if d not in chosen:
            chosen.append(str(d))
    return list(dict.fromkeys(chosen))[:5]


def minute_init(hot, root):
    old.worker_init(hot, root)
    engine.compute_init()


def minute_job(day):
    started, cpu = time.perf_counter(), time.process_time()
    table, sources = old.minute_totals(day)
    return day, table, sources, dict(date=day,wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)


def regression_openings(args,days):
    benchmark=json.loads((args.root/'benchmark.json').read_text())
    frames,bounds,records={},{},[]
    for day in sorted(set(days)&set(engine.REGRESSION_DAYS)):
        row=next(r for r in benchmark['daily_publication']['files'] if Path(r['path']).name.startswith(day+'-'))
        frame=base.read_checked(row)
        if set(frame.date.unique())!={day}:raise ValueError('regression daily payload date differs')
        batch2.native_readback(args.root,[row])
        frames[day]=frame
        bounds[day]=benchmark['regression_active_bounds'][day]
        records.append(dict(date=day,file=row,benchmark_sha256=base._sha256_file(args.root/'benchmark.json')))
    return frames,bounds,records


def source_batch(args, days, raw, calendar, pool, selection, *, label):
    root = args.root/'runs'/args.attempt
    receipt_path = root/'primitives'/(label+'.json')
    identity = science(args, selection,source_only=True)
    reuse = getattr(args,'reuse_attempt',None)
    if not receipt_path.exists() and reuse:
        previous=args.root/'runs'/reuse/'primitives'/(label+'.json')
        if previous.exists():receipt_path=previous
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        if receipt['science'] != identity or receipt['days'] != days:
            raise ValueError('daily source checkpoint identity differs')
        for row in receipt['files']:
            base.read_checked(row)
        batch2.native_readback(root,receipt['files'])
        return receipt
    wall,cpu = time.perf_counter(),time.process_time()
    engine._ROOT = root
    reused_frames,reused_bounds,reused=regression_openings(args,days)
    source_days=[d for d in days if d not in reused_frames]
    chosen = pool.loc[pool.date.isin(source_days)]
    engine._REFS = {(d,m):g.set_index('code')[['open','limit_down','limit_up']].to_dict('index')
                   for (d,m),g in chosen.groupby(['date','market'],sort=False)}
    jobs=[]
    for (day,market),refs in engine._REFS.items():
        known = chosen.loc[chosen.date.eq(day)&chosen.market.eq(market)].set_index('code').is_suspended
        for code,ref in refs.items():
            ref['is_suspended'] = bool(known[code]) if pd.notna(known[code]) else False
        jobs.append((day,market,False,selection['compute_processes']==0,refs,'opening',selection['kernel']))
    opened, source_events, _, timing = engine.pipeline(source_days,inline=selection['compute_processes']==0,
        mode=selection['kernel'],jobs=jobs) if jobs else ([],[],[],dict(wall_seconds=0.,source_cpu_seconds=0.,reduce_cpu_seconds=0.))
    frames,bounds = engine.daily_frames(opened, source_days) if source_days else ({},{})
    frames.update(reused_frames);bounds.update(reused_bounds)
    previous = {d:calendar[calendar.index(d)-1] for d in days if calendar.index(d)>0}
    close_days = sorted({d for d in previous.values() if d>='2024-01-02'})
    with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork'),initializer=minute_init,
            initargs=(str(args.hot),str(root))) as executor:
        minute_rows = list(executor.map(minute_job,close_days,chunksize=1,buffersize=30))
    minute_tables = {r[0]:r[1] for r in minute_rows}
    jobs=[]
    for (day,market),group in pool.loc[pool.date.isin(close_days)].groupby(['date','market'],sort=False):
        refs=group[['code','close']].merge(minute_tables[day],on='code',how='left',validate='one_to_one')
        refs=refs.set_index('code')[['close','minute_volume','auction_volume']].to_dict('index')
        jobs.append((day,market,False,selection['compute_processes']==0,refs,'closing','old'))
    closed, close_events, _, close_timing = engine.pipeline(close_days,inline=selection['compute_processes']==0,
        jobs=jobs) if jobs else ([],[],[],dict(wall_seconds=0.,source_cpu_seconds=0.,reduce_cpu_seconds=0.))
    close_frame=pd.DataFrame([row for page in closed for row,_ in page['rows']],
                            columns=['close_U','close_auction_volume','close_reason','date','code'])
    opening=pd.concat([frames[d] for d in days],ignore_index=True)
    files=[]
    if selection['batch_publication']:
        outputs=[('opening',opening),('closing',close_frame)]
    else:
        outputs=[('opening-'+d,f) for d,f in opening.groupby('date',sort=True)]
        outputs += [('closing-'+d,f) for d,f in close_frame.groupby('date',sort=True)]
    publish_start=time.perf_counter()
    for name,frame in outputs:
        target=root/'primitives'/(label+'-'+name+'.parquet')
        if target.exists():
            raise ValueError('unaccepted daily payload requires an explicit new attempt')
        row=base.write_frame(frame.reset_index(drop=True),target)
        row['kind']='closing' if name.startswith('closing') else 'opening'
        files.append(row)
    batch2.native_readback(root,files)
    proof=common.clean(dict(science=identity,days=days,previous=previous,close_days=close_days,files=files,bounds=bounds,
        source_events=source_events,close_events=close_events,opening_timing=timing,closing_timing=close_timing,opening_reuse=reused,
        minute_telemetry=[r[3] for r in minute_rows],minute_sources=list({x['path']:x for r in minute_rows for x in r[2]}.values()),
        opening_comparisons=int(opening.auction_open.notna().sum()),opening_mismatches=0,
        close_reasons=close_frame.close_reason.value_counts(dropna=False).to_dict(),
        publication_seconds=time.perf_counter()-publish_start,wall_seconds=time.perf_counter()-wall,
        parent_cpu_seconds=time.process_time()-cpu,raw_snapshots_persisted=False))
    support.immutable_json(receipt_path,proof)
    print(json.dumps(dict(stage='batch3a_sources',label=label,dates=days,wall_seconds=proof['wall_seconds'],
        opening_comparisons=proof['opening_comparisons'],close_reasons=proof['close_reasons'])),flush=True)
    return proof


def stock_chunk(codes):
    cpu=time.process_time()
    parts=[math3.stock_history(_GROUPS[c],_CALENDAR) for c in codes]
    return pd.concat(parts,ignore_index=True),time.process_time()-cpu


def day_cross(day):
    cpu=time.process_time()
    f=math3.cross_stock(_CROSS[day])
    market,industry=math3.market_day(f,_BOUNDS[day])
    return f,market,industry,time.process_time()-cpu


def materialize(receipts):
    opened,closed,bounds=[],[],{}
    for receipt in receipts:
        for row in receipt['files']:
            (opened if row['kind']=='opening' else closed).append(base.read_checked(row))
        bounds.update(receipt['bounds'])
    def combine(parts):
        f=pd.concat(parts,ignore_index=True) if parts else pd.DataFrame()
        if not f.empty and f.duplicated(['date','code']).any():
            duplicates=f.loc[f.duplicated(['date','code'],keep=False)]
            if duplicates.groupby(['date','code']).nunique(dropna=False).gt(1).any().any():
                raise ValueError('accepted duplicate daily sources disagree')
            f=f.drop_duplicates(['date','code'])
        return f
    return combine(opened),combine(closed),bounds


def compute(raw,calendar,pool,receipts,*,workers=15):
    global _GROUPS,_CALENDAR,_CROSS,_BOUNDS
    wall=time.perf_counter()
    opened,closed,bounds=materialize(receipts)
    primitive_read_seconds=time.perf_counter()-wall
    grid=base.lifecycle_grid(raw,calendar)
    grid=grid.merge(opened,on=['date','code'],how='left',validate='one_to_one')
    grid=grid.merge(closed,on=['date','code'],how='left',validate='one_to_one')
    for name in [*STOCK_RAW,'close_U','close_auction_volume']:
        if name not in grid:grid[name]=np.nan
        grid[name]=pd.to_numeric(grid[name],errors='coerce').astype(float)
    states=pool[['date','code','is_suspended']]
    grid=grid.merge(states,on=['date','code'],how='left',validate='one_to_one')
    grid.loc[grid.is_suspended.fillna(False).astype(bool),STOCK_RAW]=np.nan
    _GROUPS={c:g.copy() for c,g in grid.groupby('code',sort=False)}
    _CALENDAR=calendar
    codes=sorted(_GROUPS)
    chunks=[list(a) for a in np.array_split(codes,workers*4) if len(a)]
    stock_started=time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
        parts=list(executor.map(stock_chunk,chunks,chunksize=1,buffersize=30))
    stock_wall=time.perf_counter()-stock_started
    temporal=pd.concat([r[0] for r in parts],ignore_index=True)
    stock_cpu=sum(r[1] for r in parts)
    _GROUPS=None
    x=pool.merge(temporal,on=['date','code'],how='left',validate='one_to_one')
    raw_columns=['date','code',*STOCK_RAW,'close_U','close_auction_volume','close_reason']
    if 'close_reason' not in grid:grid['close_reason']='not_acquired'
    x=x.merge(grid[raw_columns],on=['date','code'],how='left',validate='one_to_one')
    del grid,temporal
    _CROSS={d:g for d,g in x.groupby('date',sort=False)}
    zero=dict(lower=dict(eligible=0,valid=[0]*20,blocked=[0]*20),upper=dict(eligible=0,valid=[0]*20,blocked=[0]*20))
    _BOUNDS={d:bounds.get(d,zero) for d in calendar}
    cross_started=time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
        cross=list(executor.map(day_cross,calendar,chunksize=1,buffersize=30))
    cross_wall=time.perf_counter()-cross_started
    stock=pd.concat([r[0] for r in cross],ignore_index=True)
    market=pd.DataFrame([r[1] for r in cross])
    industry=pd.DataFrame([i for r in cross for i in r[2]])
    market,industry=math3.shared_history(market,industry,calendar)
    _CROSS=_BOUNDS=None
    cross_cpu=sum(r[3] for r in cross)
    cpu=stock_cpu+cross_cpu
    return stock,market,industry,dict(wall_seconds=time.perf_counter()-wall,worker_cpu_seconds=cpu,
        stock_wall_seconds=stock_wall,cross_wall_seconds=cross_wall,stock_worker_cpu_seconds=stock_cpu,
        cross_worker_cpu_seconds=cross_cpu,primitive_read_seconds=primitive_read_seconds,
        effective_cores=cpu/(time.perf_counter()-wall)),x


def publish(args,pre,stock,market,industry,*,label):
    files=[]
    root=args.root/'runs'/args.attempt/label
    stock_records=[r for r in pre['records'] if r['scope']=='stock']
    def save(table,records,path,mapping):
        columns=['date']+(['code'] if 'code' in table else ['industry'] if 'industry' in table else [])
        output=table[columns+[r['variant_id'] for r in records]].sort_values(columns).reset_index(drop=True).rename(columns=mapping)
        if path.exists():raise ValueError('result payload already exists: '+str(path))
        files.append(base.write_frame(output,path))
    formal=stock.loc[stock.date.ge('2024-01-02')]
    for (name,year),g in formal.groupby(['market',formal.date.str[:4]],sort=True):
        save(g,stock_records,root/(name+'-'+year+'.parquet'),{r['variant_id']:r['market_columns'][name] for r in stock_records})
    for scope,table in [('market',market),('industry',industry)]:
        records=[r for r in pre['records'] if r['scope']==scope]
        for year,g in table.loc[table.date.ge('2024-01-02')].groupby(lambda i:table.loc[i,'date'][:4],sort=True):
            save(g,records,root/(scope+'-'+year+'.parquet'),{r['variant_id']:r['shared_market_column'] for r in records})
    manifest=dict(revision=args.revision,preregister_sha256=base._sha256_file(old.PRE),records=pre['records'],
        files=files,rows=len(formal),days=formal.date.nunique(),complete=label=='values')
    support.immutable_json(root/'manifest.json',manifest)
    batch2.native_readback(root,files)
    return manifest


def gate(args):
    support.require(args,'batch3a-round15-gate')
    pre=old.frozen_registry()
    wall,started=time.perf_counter(),datetime.now(BEIJING).isoformat()
    raw,calendar,pool,suspension,selection=setup(args)
    setup_seconds=time.perf_counter()-wall
    amount=raw.groupby('date').total_turnover.sum(min_count=1)
    days=select_dates(amount)
    receipts=[]
    for i in range(0,len(days),4):
        receipts.append(source_batch(args,days[i:i+4],raw,calendar,pool,selection,label='gate-'+str(i//4)))
    stock,market,industry,timing,joined=compute(raw,calendar,pool,receipts)
    preview_start=time.perf_counter()
    preview=publish(args,pre,stock.loc[stock.date.isin(days)],market.loc[market.date.isin(days)],
        industry.loc[industry.date.isin(days)],label='gate-preview')
    preview_seconds=time.perf_counter()-preview_start
    source_wall=sum(r['wall_seconds'] for r in receipts)
    scale=len(calendar)/len(days)
    fetch=sum(e['elapsed_seconds'] for r in receipts for p in r['source_events']+r['close_events'] for e in p['events'])
    cpu=sum(r['opening_timing']['source_cpu_seconds']+(r['opening_timing']['reduce_cpu_seconds'] if selection['compute_processes'] else 0)+
            r['closing_timing']['source_cpu_seconds']+(r['closing_timing']['reduce_cpu_seconds'] if selection['compute_processes'] else 0)+
            sum(x['cpu_seconds'] for x in r['minute_telemetry'])+r['parent_cpu_seconds'] for r in receipts)
    publication=sum(r['publication_seconds'] for r in receipts)
    from verify_factor_candidates_batch3a_round15 import verify
    validation_start=time.perf_counter()
    validation=verify(args,pre,stock,market,industry,joined,calendar,pool,receipts,gate=True)
    acceptance_seconds=time.perf_counter()-validation_start
    source_upper=max(r['wall_seconds']/len(r['days']) for r in receipts)*len(calendar)
    cost=None;components={};projected=None
    if validation['status']=='gate_preview_checked':
        from measure_factor_candidates_batch3a_round15 import measure,budget
        cost=measure(args,raw,calendar,pool,receipts,joined,len(validation['correlations']))
        recovery_started=time.perf_counter()
        for i in range(0,len(days),4):
            source_batch(args,days[i:i+4],raw,calendar,pool,selection,label='gate-'+str(i//4))
        recovery_seconds=time.perf_counter()-recovery_started
        components=budget(cost,timing,validation,receipts,pool,industry,calendar,selection,
            setup_seconds,acceptance_seconds,preview_seconds,recovery_seconds,args.redeployment_seconds)
        projected=source_upper+sum(components[k] for k in ['setup_seconds','full_calendar_forms_seconds',
            'estimated_final_publish_seconds','acceptance_and_closeout_scenario_seconds'])
    admitted=projected is not None and projected<=43200
    proof=common.clean(dict(status='passed' if admitted else 'stopped_over_12h' if projected is not None and projected>43200 else 'stopped_prefix_check',full_admission=admitted,
        revision=args.revision,start=started,end=datetime.now(BEIJING).isoformat(),wall_seconds=time.perf_counter()-wall,
        science=science(args,selection),dates=days,turnover={d:float(amount[d]) for d in days},source_receipts=receipts,
        source_wall_seconds=source_wall,source_scale=scale,full_end_to_end_seconds=projected,
        source_mean_projection_seconds=source_wall*scale,source_upper_scenario_seconds=source_upper,
        components=dict(fetch_observed_work_seconds=fetch,full_fetch_two_slot_floor=fetch*scale/2,
            source_cpu_seconds=cpu,full_compute_floor_seconds=cpu*scale/16,
            serial_publication_seconds=publication,full_serial_publication_seconds=publication*scale,
            longest_observed_batch_seconds=max(r['wall_seconds'] for r in receipts),
            slowest_batch_mean_date_seconds=max(r['wall_seconds']/len(r['days']) for r in receipts),
            **components),bounded_cost_measurements=cost,
        preview=preview,validation=validation,acceptance_observed_seconds=acceptance_seconds,
        preview_scope='five source dates on the full calendar; unfetched historical values are missing, no final columns accepted',
        timing=timing,suspension=suspension,full_period_started=False,runtime_authorization=runtime.current(),
        unverified='full-period source stability, extreme source days and final independent prefixes; first formal batch rechecks rate',
        recovery_scenario=dict(failures=1,discovery_seconds=60,redeployment_seconds=getattr(args,'redeployment_seconds',None),
            checkpoint_revalidation_seconds=components.get('checkpoint_revalidation_scenario_seconds'),unfinished_batch_dates=4),
        freeze='08:50–09:35 on trading days excluded from effective scope time and added to calendar delivery'))
    support.immutable_json(args.root/getattr(args,'gate_name','gate.json'),proof)
    print(json.dumps(dict(stage='batch3a_gate',status=proof['status'],full_seconds=projected,dates=days)),flush=True)


def compact_receipt(receipt):
    """Keep source identity, counts and costs without duplicating every page schema."""
    out={k:v for k,v in receipt.items() if k not in ('source_events','close_events','bounds')}
    out['page_summary']={}
    for name in ['source_events','close_events']:
        pages=receipt[name]
        events=[e for p in pages for e in p['events']]
        out['page_summary'][name]=dict(pages=len(events),rows=sum(e['read_rows'] for e in events),
            query_count=sum(e.get('query_count',0) for e in events),bytes_read=sum(e.get('bytes_read',0) for e in events),
            elapsed_seconds=sum(e.get('elapsed_seconds',0.) for e in events),
            sha256=hashlib.sha256(json.dumps(pages,sort_keys=True).encode()).hexdigest(),
            identities=sorted({k for e in events for k in e['clock_offsets']}),
            source_pages=[dict(date=p['day'],market=p['market'],identity=e['identity'],clock_offsets=e['clock_offsets'])
                for p in pages for e in p['events']])
    return out


def full(args):
    support.require(args,'batch3a-round15-full')
    pre=old.frozen_registry()
    wall,started=time.perf_counter(),datetime.now(BEIJING).isoformat()
    raw,calendar,pool,suspension,selection=setup(args)
    gate_proof=json.loads((args.root/getattr(args,'gate_name','gate.json')).read_text())
    if gate_proof['status']!='passed' or gate_proof['science']!=science(args,selection):
        raise ValueError('complete matching five-day speed gate required')
    receipts=list(gate_proof['source_receipts'])
    remaining=[d for d in calendar if d not in gate_proof['dates']]
    for i in range(0,len(remaining),4):
        batch=remaining[i:i+4]
        receipt=source_batch(args,batch,raw,calendar,pool,selection,label='full-'+f'{i//4:03d}')
        receipts.append(receipt)
        other_seconds=(gate_proof['components']['full_calendar_forms_seconds']+
                       gate_proof['components']['estimated_final_publish_seconds']+
                       gate_proof['components']['acceptance_and_closeout_scenario_seconds'])
        if i==0 and receipt['wall_seconds']*len(calendar)/len(batch)+other_seconds>43200:
            support.immutable_json(args.root/'runs'/args.attempt/'rate-stop.json',dict(status='stopped_over_12h',receipt=receipt))
            return
    stock,market,industry,timing,joined=compute(raw,calendar,pool,receipts)
    manifest=publish(args,pre,stock,market,industry,label='values')
    from verify_factor_candidates_batch3a_round15 import verify
    accepted=verify(args,pre,stock,market,industry,joined,calendar,pool,receipts)
    accepted.update(revision=args.revision,start=started,end=datetime.now(BEIJING).isoformat(),
        wall_seconds=time.perf_counter()-wall,manifest=manifest,timing=timing,source_receipts=[compact_receipt(r) for r in receipts],
        suspension=suspension,account='wangly',runtime_authorization=runtime.current(),
        acquisition_control_sha256=base._sha256_file(Path(old.__file__)),
        reused_source_attempt=getattr(args,'reuse_attempt',None),
        source_attempt_roots=sorted({str(Path(row['path']).parent.parent) for r in receipts for row in r['files']}))
    root=args.root/'runs'/args.attempt
    support.immutable_json(root/'acceptance.json',common.clean(accepted))
    if accepted['status']=='verified':
        support.immutable_json(root/'COMPLETE.json',dict(status='verified',accepted=accepted['accepted'],
            preregister_sha256=base._sha256_file(old.PRE),files=manifest['files']+[
                dict(path=str(root/'values/manifest.json'),sha256=base._sha256_file(root/'values/manifest.json')),
                dict(path=str(root/'acceptance.json'),sha256=base._sha256_file(root/'acceptance.json'))]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['runtime-probe','preflight-gate','gate','preflight-full','full'])
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--revision',required=True)
    p.add_argument('--attempt',required=True)
    p.add_argument('--clock-name',default='clock-map-r15.json')
    p.add_argument('--gate-name',default='gate.json')
    p.add_argument('--redeployment-seconds',type=float)
    p.add_argument('--reuse-attempt')
    p.add_argument('--opening-window-exemption',action='store_true')
    args=p.parse_args()
    if args.reuse_attempt and Path(args.reuse_attempt).name!=args.reuse_attempt:
        raise ValueError('reuse attempt must be a basename')
    if Path(args.gate_name).name!=args.gate_name or not args.gate_name.endswith('.json'):
        raise ValueError('gate name must be a JSON basename')
    if args.stage in ('gate','preflight-gate') and (args.redeployment_seconds is None or args.redeployment_seconds<=0):
        raise ValueError('gate requires measured code/environment redistribution time')
    with runtime.authorization(args):
        if args.stage=='runtime-probe':
            if runtime.current() is None:raise ValueError('runtime probe requires explicit task authorization')
            with ProcessPoolExecutor(max_workers=2,mp_context=mp.get_context('spawn')) as executor:
                checks=list(executor.map(runtime.probe_worker,range(2)))
            support.immutable_json(args.root/'runs'/args.attempt/'runtime-probe.json',
                dict(verified=True,queries=0,workers=checks,runtime_authorization=runtime.current()))
            print(json.dumps(dict(stage='runtime_probe',verified=True,queries=0,checks=checks)),flush=True)
        elif args.stage.startswith('preflight-'):
            old.frozen_registry()
            setup(args)
            if args.stage=='preflight-full':
                g=json.loads((args.root/args.gate_name).read_text())
                if not g['full_admission']:raise ValueError('five-day gate did not admit the full period')
            support.preflight(args,'batch3a-round15-'+args.stage.removeprefix('preflight-'),
                evidence=dict(runtime_authorization=runtime.current()))
        else:
            {'gate':gate,'full':full}[args.stage](args)


if __name__=='__main__':main()
