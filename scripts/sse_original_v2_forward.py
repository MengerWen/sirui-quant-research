"""Time-held-out SSE conditional forward matching in real pre-arrival books."""
from __future__ import annotations
import argparse
import ast
from collections import Counter
import gzip
import io
import json
import os
import hashlib
import inspect
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,HOLDOUT_DATES,save_payload
from sse_original_v2_replay import stage_inputs
from algobench.paths import ensure_reuse_paths
from algobench.sse_order_validation import forward_scenarios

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
            cached_depth={};scenario_cache={}
            for alternative,lookup in records.items():
                r=lookup.get(oid)
                if r is None:continue
                if r.estimate_unavailable or r.quantity_estimate_unavailable or not r.stock_complete or not r.episode_complete:
                    unavailable[alternative]+=1;continue
                if r.side not in cached_depth:
                    prices,depth=book.depth('S' if r.side=='B' else 'B')
                    cached_depth[r.side]=([p//100 for p in prices],depth)
                prices,depth=cached_depth[r.side]
                key=(r.side,r.active,r.executed,r.residual_qty,r.residual_price,r.worst_price,r.own_best,
                     tuple(r.sample_quantity),tuple(r.sample_limit_conditional_L),tuple(r.sample_type_feasible))
                if key not in scenario_cache:scenario_cache[key]=forward_scenarios(r,prices,depth,consumption.get(oid,()))
                outcomes=scenario_cache[key]
                repetitions=Counter(id(o) for o in outcomes)
                distinct={id(o):o for o in outcomes}
                time_bin=int(np.searchsorted([30,60,120],r.seconds,side='right'))
                exhausted=max(int(r.levels)-1,0)+int(r.exhausted) if r.active else 0
                amounts=[v[1] for v in consumption.get(oid,())[:10]]
                actual=np.array([r.residual_qty>0,r.active and r.residual_qty>0 and r.residual_price==r.worst_price,
                    r.active and r.residual_qty>0 and r.residual_price!=r.worst_price,exhausted,
                    *amounts,*([0]*max(0,10-len(amounts)))],np.int64)
                for group in ('all',f'{r.board}|{time_bin}|'+('active' if r.active else 'resting')):
                    s=stats.setdefault(alternative+'|'+group,empty_stat());s['orders']+=1
                    s['scenario_slots']+=len(outcomes)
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


def run_forward(dates=HOLDOUT_DATES,*,root=ROOT,work=WORK,workers=16,model_work=MODEL_WORK):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('forward validation requires wenjie')
    root,work,model_work=Path(root),Path(work),Path(model_work);work.mkdir(parents=True,exist_ok=True)
    pa.set_cpu_count(1)
    from sse_original_v2_forward_arrow import prepare_inputs,run_stocks
    inputs=json.loads((root/'inputs.json').read_text())['days'];estimated=json.loads((model_work/'estimates.json').read_text())['days']
    summary=dict(schema='original-order-v2-conditional-forward-v1',statistics=['residual','residual_at_last','residual_beyond_last','exhausted_levels']+[f'consumed_rank_{j}' for j in range(1,11)],days=[],
                 interpretation='conditions on observed initial trades; checks matching compatibility, not independent validation of hidden attributes; unidentified types retain statistic bounds')
    prior_summary=json.loads((work/'summary.json').read_text()) if (work/'summary.json').exists() else summary
    summary['days']=list(prior_summary['days'])
    for day in dates:
        started=active_monotonic();entry=next(e for e in inputs if e['market']=='XSHG' and e['date']==day)
        models=[e for e in estimated if e['market']=='XSHG' and e['date']==day]
        if {e['alternative'] for e in models}!={'sse_only','szse_tail_reference'}:raise ValueError('both explicit SSE tail alternatives required')
        out=work/day;out.mkdir(parents=True,exist_ok=True);manifests,codes=stage_inputs(entry,out)
        identity,compatible=forward_identities(entry,models)
        results=[]
        for code in codes:
            receipt=out/f'{code}.json'
            if receipt.exists():
                r=json.loads(receipt.read_text())
                if r['input_sha256'] not in compatible or r['code']!=code or r['date']!=day:
                    raise ValueError('forward matching checkpoint identity differs')
                results.append(r)
        closed={r['code'] for r in results}
        previous=next((r for r in summary['days'] if r['date']==day),None)
        if previous and closed==set(codes):
            detail=out/'details.jsonl.gz'
            saved=previous['private_details']
            if not detail.exists() or sha(detail)!=saved['sha256'] or sha(Path(saved['path']))!=saved['sha256']:
                raise ValueError('complete forward day detail checksum differs')
            print(json.dumps(dict(date=day,reused_stocks=len(results),complete_day=True)),flush=True)
            continue
        files={m['alternative']:sorted((model_work/'XSHG'/day/m['alternative']).glob('orders-*.parquet')) for m in models}
        reused=len(results)
        remaining=[c for c in codes if c not in closed]
        stocks,schemas,preparation=prepare_inputs(manifests,models,model_work,out/'shared-arrow',FIELDS,
                                                workers=min(workers,8),selected_codes=remaining)
        new,computation=run_stocks(day,remaining,stocks,schemas,identity,out,workers=workers)
        results.extend(new)
        results.sort(key=lambda r:r['code'])
        compute_workers,resource_events=computation['workers'],computation['resource_admission']
        write(out/'execution.json',dict(scientific_identity=identity,compatible_identities=sorted(compatible),
            reused_stocks=reused,computed_stocks=len(new),preparation=preparation,computation=computation))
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
        write_forward_details(detail,results)
        record['private_details']=save_payload(detail,root/'forward'/day/detail.name,root)
        record['seconds']=active_monotonic()-started
        record['clock']='guard active clock; includes matching and persistence'
        record['reused_stocks']=reused;record['computed_stocks']=len(new)
        record['preparation_seconds']=preparation['seconds'];record['compute_seconds']=computation['seconds']
        summary['days']=[r for r in summary['days'] if r['date']!=day]+[record]
        summary['days'].sort(key=lambda r:r['date']);write(work/'summary.json',summary)
        print(json.dumps(dict(date=day,stocks=len(results),seconds=record['seconds'])),flush=True)
    return summary


def write_forward_details(path,results):
    path=Path(path);temporary=path.with_suffix(path.suffix+'.partial')
    with temporary.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as zipped:
            with io.TextIOWrapper(zipped,encoding='utf-8',newline='\n') as stream:
                for result in sorted(results,key=lambda r:r['code']):stream.write(json.dumps(result,sort_keys=True)+'\n')
    temporary.replace(path)


def scientific_contract():
    ensure_reuse_paths()
    import snapshot.events
    import snapshot.sse_orderbook
    import snapshot.orderbook
    import algobench.sse_order_research
    bodies={f.__name__:canonical_ast(ast.parse(inspect.getsource(f)))
            for f in (empty_stat,forward_stock)}
    bodies['fields']=FIELDS
    return dict(kernel_sha256=hashlib.sha256(json.dumps(bodies,sort_keys=True).encode()).hexdigest(),
        matcher_sha256=sha(Path(forward_scenarios.__code__.co_filename)),
        events_sha256=sha(Path(snapshot.events.__file__)),book_sha256=sha(Path(snapshot.sse_orderbook.__file__)),
        base_book_sha256=sha(Path(snapshot.orderbook.__file__)),types_sha256=sha(Path(algobench.sse_order_research.__file__)))


def canonical_ast(node):
    """Serialize meaningful AST fields identically across supported Python versions."""
    if isinstance(node,ast.AST):
        return [type(node).__name__,{name:canonical_ast(value) for name,value in ast.iter_fields(node)
            if value is not None and value!=[]}]
    if isinstance(node,list):return [canonical_ast(value) for value in node]
    return node


def forward_identities(entry,models):
    contract=scientific_contract()
    identity=hashlib.sha256(json.dumps(dict(input=entry,estimates=models,contract=contract),sort_keys=True).encode()).hexdigest()
    compatible={identity}
    receipt=Path(__file__).resolve().parents[1]/'docs/sse-original-order-v2/forward-implementation-compatibility.json'
    if receipt.exists():
        proof=json.loads(receipt.read_text())
        if proof['schema']!='sse-forward-execution-compatibility-v1':raise ValueError('forward compatibility schema differs')
        for previous in proof['equivalences']:
            if previous['contract']!=contract:continue
            compatible.add(hashlib.sha256(json.dumps(dict(input=entry,estimates=models,
                runner=previous['runner_sha256'],local_reader=previous['reader_sha256'],
                matcher=previous.get('legacy_matcher_sha256',previous['contract']['matcher_sha256'])),sort_keys=True).encode()).hexdigest())
    return identity,compatible


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--dates',nargs='+',choices=HOLDOUT_DATES,default=list(HOLDOUT_DATES))
    p.add_argument('--workers',type=int,default=16)
    a=p.parse_args();run_forward(a.dates,workers=a.workers)
