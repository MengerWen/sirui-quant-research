"""Time-held-out SSE conditional forward matching in real pre-arrival books."""
from __future__ import annotations
import argparse
from collections import Counter,deque
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
import pyarrow as pa
from sse_stage1_common import sha,write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,HOLDOUT_DATES,save_payload
from sse_original_v2_replay import stage_inputs,stock_group
from sse_original_v2_models import admitted_workers
from algobench.paths import ensure_reuse_paths
from algobench.sse_order_validation import forward_scenarios
from algobench.sse_order_research import TYPES

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/forward')
MODEL_WORK=Path('/tmp/wenjie-sse-original-v2-20261013/models')
FIELDS=('order_id','side','seconds','board','active','executed','residual_qty','residual_price','worst_price',
        'levels','exhausted','own_best','episode_complete','estimate_unavailable','quantity_estimate_unavailable','stock_complete',
        'sample_quantity','sample_limit_conditional_L','sample_type_feasible')


def empty_stat():
    return dict(orders=0,scenario_slots=0,available_scenarios=0,exact_any=0,exact_all=0,
                actual=np.zeros(14,np.int64),lower=np.zeros(14,np.int64),upper=np.zeros(14,np.int64),
                actual_exhausted=Counter(),possible_exhausted=Counter())


def forward_stock(payload):
    day,code,tables,estimates,identity,out=payload;receipt=Path(out)/f'{code}.json'
    if receipt.exists():
        result=json.loads(receipt.read_text())
        if result['input_sha256']==identity:return result
        raise ValueError('forward matching checkpoint identity differs')
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    from snapshot.sse_orderbook import SSEOrderBook
    started=active_monotonic();tables=[f.copy() for f in tables]
    for f in tables:
        if 'received_time' not in f:f['received_time']=f.data_time
    events=build_event_stream(*tables).rename(columns={'evtype':'etype','price_i':'price_tick'})
    events=events.loc[events.ts.lt(day+' 09:35:00')]
    source=[c for c in events if c!='received_ts']
    events=events.sort_values('received_ts',kind='stable').drop_duplicates(source).sort_values('seq',kind='stable')
    records={a:{int(r.order_id):r for r in f.itertuples(index=False)} for a,f in estimates.items()}
    expected={a:len(f) for a,f in estimates.items()}
    trades=events.loc[events.etype.eq('trade')&events.side.isin(['B','S'])].copy()
    trades['active_id']=np.where(trades.side.eq('B'),trades.bid_id,trades.ask_id)
    consumption={int(k):tuple((int(p)//100,int(q)) for p,q in part.groupby('price_tick',sort=False).qty.sum().items())
                 for k,part in trades.groupby('active_id',sort=False)}
    book=SSEOrderBook();stats={};unavailable=Counter();failure=None
    for row in events.itertuples(index=False):
        oid=int(row.order_id) if row.etype=='order' else int(row.bid_id if row.side=='B' else row.ask_id) if row.etype=='trade' and row.side in ('B','S') else None
        if oid is not None and oid not in book.observed_orders:
            for alternative,lookup in records.items():
                r=lookup.get(oid)
                if r is None:continue
                if r.estimate_unavailable or r.quantity_estimate_unavailable or not r.stock_complete or not r.episode_complete:
                    unavailable[alternative]+=1;continue
                prices,depth=book.depth('S' if r.side=='B' else 'B')
                prices=[p//100 for p in prices]
                outcomes=forward_scenarios(r,prices,depth,consumption.get(oid,()))
                repetitions=Counter(id(o) for o in outcomes)
                distinct={id(o):o for o in outcomes}
                time_bin=int(np.searchsorted([30,60,120],r.seconds,side='right'))
                for group in ('all',f'{r.board}|{time_bin}|'+('active' if r.active else 'resting')):
                    s=stats.setdefault(alternative+'|'+group,empty_stat());s['orders']+=1
                    s['scenario_slots']+=len(outcomes)
                    exhausted=max(int(r.levels)-1,0)+int(r.exhausted) if r.active else 0
                    amounts=[v[1] for v in consumption.get(oid,())[:10]]
                    actual=np.r_[r.residual_qty>0,r.active and r.residual_qty>0 and r.residual_price==r.worst_price,
                        r.active and r.residual_qty>0 and r.residual_price!=r.worst_price,exhausted,amounts+[0]*max(0,10-len(amounts))]
                    s['actual']+=actual*len(outcomes);s['actual_exhausted'][str(exhausted)]+=len(outcomes)
                    for key,o in distinct.items():
                        if not o['available']:continue
                        weight=repetitions[key]
                        s['available_scenarios']+=weight;s['exact_any']+=weight*int(o['exact_any']);s['exact_all']+=weight*int(o['exact_all'])
                        s['lower']+=np.array(o['statistics_lower'],np.int64)*weight;s['upper']+=np.array(o['statistics_upper'],np.int64)*weight
                        for level in o['exhausted_possible']:s['possible_exhausted'][str(level)]+=weight
        try:book.apply_source_event(row)
        except Exception as error:failure=dict(seq=int(row.seq),error=f'{type(error).__name__}: {error}');break
    for s in stats.values():
        for k in ('actual','lower','upper'):s[k]=s[k].tolist()
        for k in ('actual_exhausted','possible_exhausted'):s[k]=dict(s[k])
    unencountered={a:expected[a]-stats.get(a+'|all',{}).get('orders',0)-unavailable[a] for a in records}
    if any(n<0 for n in unencountered.values()):raise ValueError('forward denominator exceeds source orders')
    unavailable.update(unencountered)
    result=dict(date=day,code=code,input_sha256=identity,stats=stats,expected_orders=expected,
                unavailable=dict(unavailable),unencountered_orders=unencountered,
                native_failure=failure,seconds=active_monotonic()-started)
    write(receipt,result);return result


def run_forward(dates=HOLDOUT_DATES,*,root=ROOT,work=WORK,workers=16,model_work=MODEL_WORK,filtered_local_pages=True):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('forward validation requires wenjie')
    root,work,model_work=Path(root),Path(work),Path(model_work);work.mkdir(parents=True,exist_ok=True)
    pa.set_cpu_count(1)
    reader=stock_group
    if filtered_local_pages:
        from sse_original_v2_pages import stock_group as reader
    inputs=json.loads((root/'inputs.json').read_text())['days'];estimated=json.loads((model_work/'estimates.json').read_text())['days']
    summary=dict(schema='original-order-v2-conditional-forward-v1',statistics=['residual','residual_at_last','residual_beyond_last','exhausted_levels']+[f'consumed_rank_{j}' for j in range(1,11)],days=[],
                 interpretation='conditions on observed initial trades; checks matching compatibility, not independent validation of hidden attributes; unidentified types retain statistic bounds')
    for day in dates:
        started=active_monotonic();entry=next(e for e in inputs if e['market']=='XSHG' and e['date']==day)
        models=[e for e in estimated if e['market']=='XSHG' and e['date']==day]
        if {e['alternative'] for e in models}!={'sse_only','szse_tail_reference'}:raise ValueError('both explicit SSE tail alternatives required')
        out=work/day;out.mkdir(parents=True,exist_ok=True);manifests,codes=stage_inputs(entry,out)
        identity=__import__('hashlib').sha256(json.dumps(dict(input=entry,estimates=models,
            runner=sha(Path(__file__)),local_reader=sha(Path(reader.__code__.co_filename)),matcher=sha(Path(forward_scenarios.__code__.co_filename))),sort_keys=True).encode()).hexdigest()
        files={m['alternative']:sorted((model_work/'XSHG'/day/m['alternative']).glob('orders-*.parquet')) for m in models}
        results=[]
        compute_workers,resource_events=admitted_workers(max(1,workers-1),per_worker_bytes=1<<30,fixed_bytes=2<<30)
        with ProcessPoolExecutor(max_workers=compute_workers) as pool:
            for start in range(0,len(codes),32):
                for tables,_ in reader(manifests,codes[start:start+32]):
                    grouped=[{str(c):f for c,f in t.groupby('code',sort=False)} for t in tables]
                    present=sorted(set().union(*(g.keys() for g in grouped)))
                    estimates={}
                    for alternative,pages in files.items():
                        parts=[pd.read_parquet(p,columns=['code',*FIELDS],filters=[('code','in',present)]) for p in pages]
                        frame=pd.concat(parts,ignore_index=True)
                        estimates[alternative]={str(c):f.drop(columns='code') for c,f in frame.groupby('code',sort=False)}
                    pending=deque();admitted=0
                    for code in present:
                        parts=tuple(g.get(code,t.iloc[:0].copy()) for g,t in zip(grouped,tables))
                        selected={a:g.get(code,pd.DataFrame(columns=FIELDS)) for a,g in estimates.items()}
                        size=2*(sum(int(f.memory_usage(index=True,deep=True).sum()) for f in parts)+
                                sum(int(f.memory_usage(index=True,deep=True).sum()) for f in selected.values()))
                        while pending and (len(pending)>=2*compute_workers or admitted+size>(1<<30)):
                            future,n=pending.popleft();results.append(future.result());admitted-=n
                        pending.append((pool.submit(forward_stock,(day,code,parts,selected,identity,str(out))),size));admitted+=size
                    while pending:future,_=pending.popleft();results.append(future.result())
                    if len(results)%100<32:print(json.dumps(dict(date=day,stocks=len(results))),flush=True)
        totals={}
        for r in results:
            for key,s in r['stats'].items():
                t=totals.setdefault(key,empty_stat())
                for k in ('orders','scenario_slots','available_scenarios','exact_any','exact_all'):t[k]+=s[k]
                for k in ('actual','lower','upper'):t[k]+=s[k]
                for k in ('actual_exhausted','possible_exhausted'):t[k].update(s[k])
        for t in totals.values():
            for k in ('actual','lower','upper'):t[k]=t[k].tolist()
            for k in ('actual_exhausted','possible_exhausted'):t[k]=dict(t[k])
        record=dict(date=day,stocks=len(results),seconds=active_monotonic()-started,stats=totals,
                    expected_orders={a:sum(r['expected_orders'].get(a,0) for r in results) for a in files},
                    unavailable_orders={a:sum(r['unavailable'].get(a,0) for r in results) for a in files},
                    unencountered_orders={a:sum(r['unencountered_orders'].get(a,0) for r in results) for a in files},
                    native_failure_stocks=sum(r['native_failure'] is not None for r in results))
        record['compute_workers']=compute_workers;record['resource_admission']=resource_events
        detail=out/'details.jsonl.gz'
        with gzip.open(detail,'wt',encoding='utf-8') as stream:
            for r in results:stream.write(json.dumps(r)+'\n')
        record['private_details']=save_payload(detail,root/'forward'/day/detail.name,root)
        record['seconds']=active_monotonic()-started
        record['clock']='guard active clock; includes matching and persistence'
        summary['days'].append(record);write(work/'summary.json',summary)
        print(json.dumps(dict(date=day,stocks=len(results),seconds=record['seconds'])),flush=True)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--dates',nargs='+',choices=HOLDOUT_DATES,default=list(HOLDOUT_DATES))
    p.add_argument('--workers',type=int,default=16);p.add_argument('--filtered-local-pages',action=argparse.BooleanOptionalAction,default=True)
    a=p.parse_args();run_forward(a.dates,workers=a.workers,filtered_local_pages=a.filtered_local_pages)
