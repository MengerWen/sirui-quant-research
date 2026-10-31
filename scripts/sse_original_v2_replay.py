"""Recoverable order-only replay, feasible-set falsification and v1 scorecards."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
from collections import deque
import shutil
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pathlib import Path as _Path
import runpy as _runpy
_runpy.run_path(str(_Path(__file__).resolve().with_name("_bootstrap.py")))
from algobench.audits.server_inputs import sha, write, cfg, universe, load_raw
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,DATES,FIT_DATES,HOLDOUT_DATES,save_payload
from algobench.sse_order_research import project_stock_day

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/replay')


def metadata_for(dates,market):
    from algobench.formal_reference import load_formal_dates,_read_l1_dataset
    calendar=load_formal_dates(cfg(),start_date='2024-01-02',end_date='2026-06-30')
    prior={day:(calendar[calendar.index(day)-1] if day in calendar and calendar.index(day)>0 else None) for day in dates}
    result={}
    if market=='XSHG':
        from algobench.anchors.sse_reference import load_reference,reference_root
        frame=load_reference(reference_root(cfg()),sorted(set(dates)|{d for d in prior.values() if d is not None}))
        for day in dates:
            now=frame.loc[frame.date.eq(day)].copy()
            old=frame.loc[frame.date.eq(prior[day])].set_index('code') if prior[day] else pd.DataFrame()
            for r in now.to_dict('records'):
                r={k:None if pd.isna(v) else v for k,v in r.items()}
                activity=old.loc[r['code'],'num_trades'] if len(old) and r['code'] in old.index and 'num_trades' in old else None
                r['previous_activity']=float(activity) if activity is not None and pd.notna(activity) else None
                result[(day,r['code'])]=r
    else:
        previous_days=[d for d in prior.values() if d is not None]
        old=_read_l1_dataset(cfg(),'daily_price',required_columns=('date','code','num_trades'),
                             start_date=min(previous_days),end_date=max(previous_days)) if previous_days else pd.DataFrame()
        old=old.set_index(['date','code']) if len(old) else old
        for day in dates:
            for r in universe(day,market).to_dict('records'):
                r={k:None if pd.isna(v) else v for k,v in r.items()}
                key=(prior[day],r['code'])
                activity=old.loc[key,'num_trades'] if len(old) and key in old.index else None
                r['previous_activity']=float(activity) if activity is not None and pd.notna(activity) else None
                result[(day,r['code'])]=r
    return result


def _work(payload):
    market,day,code,tables,metadata,out=payload
    target=Path(out)/f'{code}.parquet'
    receipt=target.with_suffix('.json')
    if receipt.exists():
        prior=json.loads(receipt.read_text())
        if prior['input_sha256']!=metadata['input_sha256']:raise ValueError('stock replay identity differs')
        if target.exists() and sha(target)==prior['sha256']:return prior
    try:frame,diagnostics=project_stock_day(*tables,market=market,date=day,code=code,metadata=metadata)
    except Exception as error:raise RuntimeError(f'{market} {day} {code}: {type(error).__name__}: {error}') from error
    diagnostics['input_sha256']=metadata['input_sha256']
    if len(frame):
        frame.to_parquet(target,index=False,compression='zstd')
        diagnostics.update(path=str(target),sha256=sha(target),bytes=target.stat().st_size)
    else:diagnostics.update(path=None,sha256=None,bytes=0)
    write(receipt,diagnostics)
    return diagnostics


def stage_inputs(entry,out):
    local=Path(out)/'input';local.mkdir(parents=True,exist_ok=True)
    manifests={};codes=set()
    for table in ('order','trade','cancel'):
        manifest=json.loads((Path(entry['root'])/f'{table}-complete.json').read_text())
        items=[]
        for number,item in enumerate(manifest['files']):
            from algobench.formal_artifact_retirement import require_historical_artifact
            require_historical_artifact(item['path'])
            target=local/f'{table}-{number:04}.parquet'
            if not target.exists() or sha(target)!=item['sha256']:
                shutil.copyfile(item['path'],target)
                if sha(target)!=item['sha256']:raise ValueError('local source page checksum differs')
            from sse_original_v2_pages import normalized
            values=pd.read_parquet(target,columns=['code']).code.unique()
            codes.update(normalized(value) for value in values)
            items.append(dict(item,path=str(target)))
        manifests[table]=dict(manifest,files=items)
    return manifests,sorted(codes)


def stock_group(manifests,codes):
    selected=set(codes);tables=[]
    for table in ('order','trade','cancel'):
        pieces=[]
        manifest=manifests[table]
        for item in manifest['files']:
            if not any(item['code_range'][0]<=c<=item['code_range'][1] for c in codes):continue
            part=pd.read_parquet(item['path'])
            part['code']=part.code.map(lambda c:(c.decode() if isinstance(c,bytes) else str(c)).split('.')[0])
            pieces.append(part.loc[part.code.isin(selected)].copy())
        tables.append(pd.concat(pieces,ignore_index=True) if pieces else pd.DataFrame(columns=manifest['fields']))
    source_bytes=sum(int(f.memory_usage(index=True,deep=True).sum()) for f in tables)
    if source_bytes>2*(1<<30) and len(codes)>1:
        middle=len(codes)//2
        yield from stock_group(manifests,codes[:middle]);yield from stock_group(manifests,codes[middle:])
    else:yield tables,source_bytes


def strata(frame):
    f=frame.copy(deep=False)
    price=np.maximum(f.opposite_best.to_numpy(),f.v1_price.to_numpy())/100
    f['price_bin']=pd.cut(price,[-np.inf,5,10,20,50,np.inf],labels=['<5','5-10','10-20','20-50','>=50'],right=False).astype(str)
    f.loc[price<=0,'price_bin']='unknown'
    f['time_bin']=pd.cut(f.seconds,[0,30,60,120,300],labels=['0-30','30-60','60-120','120-300'],right=False).astype(str)
    yield {'scope':'all'},f
    for columns in [('date',),('board',),('price_bin',),('time_bin',),('date','board','price_bin','time_bin')]:
        for values,part in f.groupby(list(columns),observed=True,sort=True):
            if len(columns)==1 and not isinstance(values,tuple):values=(values,)
            yield dict(zip(columns,values)),part


def score_v1(f):
    total_truth=int(f.true_type.ne('').sum())
    true=f.true_type.ne('') & f.v1_computable if 'v1_computable' in f else f.true_type.ne('')
    limit=true & f.true_type.eq('L')
    error=(f.v1_price-f.true_price).loc[limit]
    qty_error=(f.v1_qty-f.true_qty).loc[true]
    hidden=true & f.true_qty.gt(f.executed+f.residual_qty) & f.active & f.residual_qty.eq(0)
    result=dict(orders=len(f),truth_orders=int(true.sum()),total_observed_truth_orders=total_truth,
                unavailable_truth_orders=total_truth-int(true.sum()),limit_orders=int(limit.sum()),
                exact_limit_hits=int(error.eq(0).sum()),type_hits=int(f.loc[true,'true_type'].eq('L').sum()),
                hidden_remainder_orders=int(hidden.sum()),hidden_identified_v1=0,
                quantity_absolute_error_sum=int(qty_error.abs().sum()),quantity_signed_error_sum=int(qty_error.sum()),
                quantity_exact_hits=int(qty_error.eq(0).sum()),
                price_absolute_error_sum=int(error.abs().sum()),price_signed_error_sum=int(error.sum()),
                tick_error_histogram={str(k):int(v) for k,v in error.value_counts().sort_index().items()})
    return result


def feasible_summary(f):
    pure=f.active & f.residual_qty.eq(0)
    finite=pure & f.limit_lower.ge(0) & f.limit_upper.ge(f.limit_lower)
    width=(f.limit_upper-f.limit_lower).loc[finite]
    unique=f.types.map(lambda m:int(m).bit_count()==1)
    quantiles=width.quantile([.0,.1,.25,.5,.75,.9,.95,.99,1]) if len(width) else {}
    return dict(orders=len(f),pure_t=int(pure.sum()),finite_pure_t=int(finite.sum()),
                interval_width_quantiles={str(q):float(v) for q,v in quantiles.items()} if len(width) else {},
                cannot_reach_next=int((pure & f.cannot_reach_next).sum()),unique_types=int(unique.sum()),
                counterexamples=int(f.rule_violation.sum()))


def run_replay(markets,dates,*,root=ROOT,work=WORK,workers=8,maximum_codes=None,persist=False,filtered_local_pages=False):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('research execution requires wenjie')
    root,work=Path(root),Path(work)
    catalog=json.loads((root/'inputs.json').read_text())
    reader=stock_group
    if filtered_local_pages:
        from sse_original_v2_pages import stock_group as reader
    summary=dict(schema='original-order-replay-v2',days=[],metadata_seconds={})
    for market in markets:
        available=[e for e in catalog['days'] if e['market']==market and e['date'] in dates]
        if set(dates)-{e['date'] for e in available}:raise ValueError('required input dates incomplete')
        metadata_started=active_monotonic();metadata=metadata_for(dates,market)
        summary['metadata_seconds'][market]=active_monotonic()-metadata_started
        for entry in sorted(available,key=lambda e:e['date']):
            day=entry['date'];started=active_monotonic()
            out=work/market/day;out.mkdir(parents=True,exist_ok=True)
            identity=__import__('hashlib').sha256(json.dumps(dict(entry=entry,replay=sha(Path(__file__)),local_reader=sha(Path(reader.__code__.co_filename)),
                modules={name:sha(Path(project_stock_day.__code__.co_filename).with_name(name+'.py'))
                         for name in ('sse_order_research','sse_original_order_rules','sse_truth_mask')}),sort_keys=True).encode()).hexdigest()
            manifests,codes=stage_inputs(entry,out)
            staging_seconds=active_monotonic()-started
            if maximum_codes is not None:
                if maximum_codes<1:raise ValueError('positive pilot stock count required')
                indices=np.linspace(0,len(codes)-1,min(maximum_codes,len(codes)),dtype=int)
                codes=[codes[i] for i in indices]
            diagnostics=[]
            peak_source_bytes=peak_ipc_admitted_bytes=0
            stock_started=active_monotonic()
            with ProcessPoolExecutor(max_workers=workers) as pool:
                for start in range(0,len(codes),64):
                    group_codes=codes[start:start+64]
                    for tables,source_bytes in reader(manifests,group_codes):
                        peak_source_bytes=max(peak_source_bytes,source_bytes)
                        grouped=[{str(c):f for c,f in t.groupby('code',sort=False)} for t in tables]
                        pending=deque();admitted=0
                        def consume():
                            nonlocal admitted
                            future,size=pending.popleft();diagnostics.append(future.result());admitted-=size
                            if len(diagnostics)%100==0:print(json.dumps(dict(market=market,date=day,stocks=len(diagnostics))),flush=True)
                        for code in sorted(set().union(*(g.keys() for g in grouped))):
                            parts=tuple(g.get(code,t.iloc[:0].copy()) for g,t in zip(grouped,tables))
                            size=2*sum(int(f.memory_usage(index=True,deep=True).sum()) for f in parts)
                            while pending and (len(pending)>=2*workers or admitted+size>(1<<30)):consume()
                            payload=(market,day,code,parts,dict(metadata.get((day,code),{}),input_sha256=identity),str(out))
                            pending.append((pool.submit(_work,payload),size));admitted+=size
                            peak_ipc_admitted_bytes=max(peak_ipc_admitted_bytes,admitted)
                        while pending:consume()
                        del grouped,tables
            stock_work_seconds=active_monotonic()-stock_started
            concat_started=active_monotonic()
            frames=[pd.read_parquet(d['path']) for d in diagnostics if d['path']]
            frame=pd.concat(frames,ignore_index=True) if frames else pd.DataFrame()
            concat_seconds=active_monotonic()-concat_started;score_started=active_monotonic()
            record=dict(market=market,date=day,input=entry,stock_days=len(codes),input_sha256=identity,
                        complete_stock_days=sum(d['status']=='complete' for d in diagnostics),
                        failures=[d for d in diagnostics if d['status']!='complete'],
                        rule_errors=sum(d.get('rule_errors',0) for d in diagnostics),counterexamples=sum(d.get('counterexamples',0) for d in diagnostics),
                        counterexample_samples=[x for d in diagnostics for x in d.get('counterexample_samples',[])][:30],
                        rule_error_samples=[x for d in diagnostics for x in d.get('rule_error_samples',[])][:30],
                        mask={k:sum(d.get('mask',{}).get(k,0) for d in diagnostics) for k in ('orders','zero_fill_market','hidden_remainders','own_best')},
                        strata=[dict(stratum=s,feasible=feasible_summary(f),v1=score_v1(f)) for s,f in strata(frame)] if len(frame) else [],
                        seconds=active_monotonic()-started,order_rows=len(frame),payloads=[],
                        peak_source_bytes=peak_source_bytes,peak_ipc_admitted_bytes=peak_ipc_admitted_bytes,
                        workers=workers)
            score_seconds=active_monotonic()-score_started;persist_started=active_monotonic()
            if persist:
                for page,start in enumerate(range(0,len(frame),500000)):
                    local=out/f'orders-{page:04}.parquet'
                    frame.iloc[start:start+500000].to_parquet(local,index=False,compression='zstd')
                    record['payloads'].append(save_payload(local,root/'orders'/market/day/identity[:16]/local.name,root))
            record['seconds']=active_monotonic()-started
            record['phase_seconds']=dict(staging=staging_seconds,stock_group_and_parallel_work=stock_work_seconds,
                local_order_read_and_concat=concat_seconds,score_aggregation=score_seconds,persistence=active_monotonic()-persist_started)
            record['clock']='guard active clock; excludes confirmed trading freezes'
            write(out/'summary.json',record)
            summary['days'].append(record)
            write(work/'summary.json',summary)
            print(json.dumps({k:record[k] for k in ('market','date','stock_days','complete_stock_days','rule_errors','counterexamples','seconds','order_rows')}),flush=True)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--markets',nargs='+',choices=('XSHG','XSHE'),default=['XSHG','XSHE'])
    p.add_argument('--dates',nargs='+',choices=DATES,default=list(DATES))
    p.add_argument('--workers',type=int,default=8)
    p.add_argument('--maximum-codes',type=int)
    p.add_argument('--persist',action='store_true')
    p.add_argument('--filtered-local-pages',action='store_true')
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--work',type=Path,default=WORK)
    a=p.parse_args();run_replay(a.markets,a.dates,root=a.root,work=a.work,workers=a.workers,
                              maximum_codes=a.maximum_codes,persist=a.persist,filtered_local_pages=a.filtered_local_pages)
