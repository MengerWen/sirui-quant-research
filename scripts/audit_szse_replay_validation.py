"""原始、A、A+C三簿同流核验；仅保存股票日汇总及有界违例。"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

import audit_szse_replay_rules as common
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import save_receipt
from algobench.audits.server_inputs import OLD, load_raw, sha
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream

SNAPSHOTS={}


def quantiles(values):
    return {str(q):float(np.quantile(values,q)) for q in (0,.5,.9,.99,1)} if len(values) else {}


def audit_stock(source, *, code):
    plan = ReplayPlan.from_tables(*source, day=common.DAY)
    books = {name:SZSEReplayBook(plan, fix_a=a, fix_c=c)
             for name,a,c in [('original',False,False),('A',True,False),('AC',True,True)]}
    events = build_event_stream(*source).rename(columns={'evtype':'etype','price_i':'price_tick'})
    from szse_quiet_snapshots import quiet_frames
    quiet=quiet_frames(SNAPSHOTS.get(code),pd.to_datetime(events.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64))
    snapshot_counts=Counter(quiet_snapshots=len(quiet))
    cursor=0
    comparison, published = Counter(), Counter()
    for event in events.itertuples(index=False):
        while cursor<len(quiet) and quiet[cursor][0]<pd.Timestamp(event.ts).value:
            for name,book in books.items():
                levels=[book.depth(side,10) for side in ('B','S')]
                snapshot_counts[name+'_all_levels_equal'] += levels==quiet[cursor][1]
                for side,actual,expected in zip(('bid','ask'),levels,quiet[cursor][1]):
                    snapshot_counts[name+'_'+side+'_equal'] += actual==expected
            cursor+=1
        continuous = event.ts >= pd.Timestamp(common.DAY+' 09:30:00')
        if continuous:
            kind = event.etype
            comparison[kind+'_rows'] += 1
            left,right = books['original'],books['A']
            if left.bid_book != right.bid_book or left.ask_book != right.ask_book:
                comparison[kind+'_A_book_differences'] += 1
            if kind == 'order' and event.ord_type in ('U','M') and event.price_tick > 0:
                own = event.ord_type == 'U'
                side = event.side if own else ('S' if event.side == 'B' else 'B')
                expected = {name:book.best_price(side) for name,book in books.items()}
                token = event.ord_type
                published[token+'_nonzero'] += 1
                equal = event.price_tick == expected['original']
                published[token+('_equal' if equal else '_different')] += 1
                if not equal and expected['AC'] == event.price_tick and expected['A'] != event.price_tick:
                    published[token+'_explained_C'] += 1
        for book in books.values():
            book.begin_event(event)
            if event.etype == 'order':
                book.apply_order(event.order_id,event.side,event.price_tick,event.qty,event.ord_type)
            elif event.etype == 'trade':
                book.apply_trade(event.bid_id,event.ask_id,event.qty)
            else:
                book.apply_cancel(event.order_id,event.qty)
            book.finish_event()
    while cursor<len(quiet):
        for name,book in books.items():
            levels=[book.depth(side,10) for side in ('B','S')]
            snapshot_counts[name+'_all_levels_equal'] += levels==quiet[cursor][1]
            for side,actual,expected in zip(('bid','ask'),levels,quiet[cursor][1]):
                snapshot_counts[name+'_'+side+'_equal'] += actual==expected
        cursor+=1
    final = {name:book.finalize(end=common.DAY+' 09:35:00') for name,book in books.items()}
    market, labels = Counter(),Counter()
    durations=[]
    fixed = books['AC']
    for oid,meta in plan.orders.items():
        if meta.ord_type != 'M' or pd.Timestamp(meta.data_time) < pd.Timestamp(common.DAY+' 09:30:00'):
            continue
        classification = plan.classifications.get(oid)
        if classification is None:
            market['ambiguous'] += 1
            continue
        labels[classification.label] += 1
        remaining = int(meta.qty-meta.initial_quantity)
        if classification.ambiguous or classification.uncertain or classification.terminal_incomplete:
            market['ambiguous'] += 1
        elif not remaining:
            market['fully_filled'] += 1
        elif classification.automatic:
            market['automatic_remainder'] += 1
        elif classification.has_visible_add:
            market['resting_remainder'] += 1
            market['resting_remainder_quantity'] += remaining
            market['resting_later_passive_fill'] += fixed.executed[oid] > meta.initial_quantity
            market['resting_later_cancel'] += fixed.cancelled[oid] > 0
            market['resting_multilevel_contradiction'] += meta.initial_levels > 1
            durations.append(fixed.market_best_seconds[oid])
        else:
            market['ambiguous'] += 1
    for result in final.values():
        result.pop('market_best_seconds')
    return dict(code=code,status='known_reference_gap' if plan.diagnostics.get('unknown_trade_references') else 'complete',
        source_events=len(events),comparison=dict(comparison),published_price=dict(published),
        market=dict(market),market_labels=dict(labels),market_best_seconds_quantiles=quantiles(durations),
        market_best_seconds_sum=sum(durations),validation=final,snapshots=dict(snapshot_counts))


def worker(code):
    start,cpu=time.perf_counter(),time.process_time()
    source=[common.TABLES[t].iloc[common.INDICES[t].get(code,[])] for t in ('order','trade','cancel')]
    result=audit_stock(source,code=code)
    return dict(result,wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)


def main():
    global SNAPSHOTS
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('pilot','full'),required=True)
    p.add_argument('--continuity',type=Path,required=True)
    p.add_argument('--pilot',type=Path)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--snapshot-query',action='store_true')
    a=p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('requires wenjie')
    gate=json.loads(gzip.decompress(a.continuity.read_bytes()))
    if gate['mode'] != 'full' or gate['gate'] != 'passed':
        raise ValueError('requires passed full initial-block audit')
    import pyarrow as pa
    pa.set_cpu_count(1)
    start=time.perf_counter()
    for table in ('order','trade','cancel'):
        manifest=OLD/'szse-input'/f'{table}-complete.json'
        if sha(manifest) != gate['sources'][table]['sha256']:
            raise ValueError('continuity input identity differs')
        common.TABLES[table]=load_raw(manifest.parent,table)
        common.INDICES[table]=common.TABLES[table].groupby('code',sort=False).indices
    read_seconds=time.perf_counter()-start
    codes=gate['activity_sample'] if a.mode=='pilot' else [r['code'] for r in gate['records']]
    snapshot_telemetry=[]
    if a.snapshot_query:
        if a.mode!='full':p.error('snapshot query is reserved for the full single-day audit')
        from szse_quiet_snapshots import read_snapshots
        SNAPSHOTS,snapshot_telemetry=read_snapshots(codes)
    calibration=[]
    if a.mode=='full':
        if not a.pilot:
            p.error('requires 30-stock pilot')
        pilot=json.loads(gzip.decompress(a.pilot.read_bytes()))
        if pilot['mode']!='pilot' or pilot['sources']!=gate['sources']:
            raise ValueError('speed-gate identity differs')
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    reference=None
    for workers in ((4,8,16) if a.mode=='pilot' else (16,)):
        begin=time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('fork')) as pool:
            records=list(pool.map(worker,codes,chunksize=1))
        seconds=time.perf_counter()-begin
        payload=[{k:v for k,v in r.items() if k not in ('wall_seconds','cpu_seconds')} for r in records]
        identity=__import__('hashlib').sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()
        if reference is not None and reference!=identity:
            raise ValueError('parallelism changed audit results')
        reference=identity
        cpu=sum(r['cpu_seconds'] for r in records)
        performance=dict(workers=workers,wall_seconds=seconds,cpu_seconds=cpu,
            average_worker_cores=cpu/seconds,throughput=len(codes)/seconds,identity_sha256=identity)
        calibration.append(performance)
        print(json.dumps(dict(performance=performance)),flush=True)
    totals={}
    for name in ('comparison','published_price','market','market_labels','snapshots'):
        counter=Counter()
        for r in records:counter.update(r[name])
        totals[name]=dict(counter)
    validations={}
    for variant in ('original','A','AC'):
        counts=Counter()
        for r in records:counts.update(r['validation'][variant]['counts'])
        validations[variant]=dict(counts=counts,
            conservation_violations=sum(r['validation'][variant]['conservation_violations'] for r in records),
            missing_refs=sum(r['validation'][variant]['missing_refs'] for r in records))
    result=dict(schema='szse-replay-rule-validation-v1',date=common.DAY,mode=a.mode,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        sources=gate['sources'],stocks=len(codes),read_seconds=read_seconds,calibration=calibration,
        totals=totals,validation=validations,records=records,
        snapshot_telemetry=snapshot_telemetry,new_queries=sum(r['query_count'] for r in snapshot_telemetry),persisted_detail_rows=0,
        extrapolated_full_compute_seconds=performance['wall_seconds']*gate['stocks']/len(codes),
        event_weighted_full_cpu_seconds=sum(r['cpu_seconds'] for r in records)*sum(len(t) for t in common.TABLES.values())/sum(r['source_events'] for r in records),
        wall_seconds=time.perf_counter()-start)
    save_receipt(a.output,result)
    print(json.dumps({k:result[k] for k in ('stocks','totals','validation','extrapolated_full_compute_seconds')},default=str),flush=True)


if __name__=='__main__':main()
