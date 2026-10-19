"""Independent official snapshot cuts from native published resting quantities."""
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
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,SNAPSHOT_DATES,save_payload
from sse_original_v2_replay import stage_inputs,stock_group
from algobench.paths import ensure_reuse_paths
from algobench.sse_snapshot_cut_audit import SnapshotCutAudit
from algobench.sse_publication_book import SSEPublicationBook

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/snapshot-publication-audit')


def audit_stock(payload):
    day,code,tables,snapshots,identity,out=payload
    receipt=Path(out)/f'{code}.json'
    if receipt.exists():
        result=json.loads(receipt.read_text())
        if result['input_sha256']==identity:return compact(result)
        raise ValueError('snapshot audit checkpoint identity differs')
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    started=active_monotonic();audit=SnapshotCutAudit(snapshots,day)
    tables=[f.copy() for f in tables]
    for f in tables:
        if 'received_time' not in f:f['received_time']=f.data_time
    events=build_event_stream(*tables).rename(columns={'evtype':'etype','price_i':'price_tick'})
    events=events.loc[events.ts.lt(day+' 09:35:00')]
    source=[c for c in events if c!='received_ts']
    events=events.sort_values('received_ts',kind='stable').drop_duplicates(source).sort_values('seq',kind='stable')
    book=SSEPublicationBook();failure=None;replayed=0
    from types import SimpleNamespace
    audit(SimpleNamespace(etype='order',qty=0,seq=-1,ts=pd.Timestamp(day)),book)
    if events.seq.duplicated().any():failure=dict(kind='duplicate_sequence',count=int(events.seq.duplicated().sum()))
    elif not len(events):failure=dict(kind='native_context_unavailable')
    else:
        for row in events.itertuples(index=False):
            try:book.apply_source_event(row)
            except Exception as error:
                failure=dict(seq=int(row.seq),time=str(row.ts),error=f'{type(error).__name__}: {error}');break
            audit(row,book);replayed+=1
    result=dict(audit.result(native_failure=failure),code=code,board='star' if code.startswith(('688','689')) else 'main',
                input_sha256=identity,source_events=len(events),replayed_events=replayed,seconds=active_monotonic()-started)
    write(receipt,result)
    return compact(result)


def compact(result):
    classifications=Counter();differences=Counter();time_bins=Counter()
    for f in result['mismatches']:
        classifications[f['classification']]+=f['multiplicity']
        for d in (f['closest'] or {}).get('differences',[]):differences[d['side']+'|'+str(d['level'])]+=f['multiplicity']
        seconds=(pd.Timestamp(f['time'])-pd.Timestamp(result['date']+' 09:30:00')).total_seconds()
        time_bins[str(int(np.searchsorted([30,60,120],seconds,side='right')))]+=f['multiplicity']
    return {k:result[k] for k in ('date','code','board','snapshots','unique_frames','matched','matched_unique',
                                 'no_cumulative_interval','seconds','source_events','replayed_events')} | dict(
            native_failure=result['native_failure'] is not None,classifications=dict(classifications),
            mismatch_side_levels=dict(differences),mismatch_time_bins=dict(time_bins),
            sustained_runs=sum(r['missing_message_evidence'] for r in result['sustained']),
            sustained_max_seconds=max((r['seconds'] for r in result['sustained']),default=0))


def run_audit(dates=SNAPSHOT_DATES,*,root=ROOT,work=WORK,workers=8,filtered_local_pages=False):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('snapshot audit requires wenjie')
    root,work=Path(root),Path(work);work.mkdir(parents=True,exist_ok=True)
    reader=stock_group
    if filtered_local_pages:
        from sse_original_v2_pages import stock_group as reader
    inputs=json.loads((root/'inputs.json').read_text())['days']
    coverage=json.loads((root/'snapshot-coverage.json').read_text())['days'];summary=dict(days=[])
    for day in dates:
        started=active_monotonic();entry=next(e for e in inputs if e['market']=='XSHG' and e['date']==day)
        official=next(e for e in coverage if e['date']==day);out=work/day;out.mkdir(parents=True,exist_ok=True)
        manifests,native_codes=stage_inputs(entry,out)
        parts=[]
        for page,item in enumerate(official['pages']):
            local=out/'input'/f'snapshot-{page:04}.parquet'
            if not local.exists() or sha(local)!=item['sha256']:
                __import__('shutil').copyfile(item['path'],local)
                if sha(local)!=item['sha256']:raise ValueError('official snapshot page checksum differs')
            parts.append(pd.read_parquet(local))
        snapshots=pd.concat(parts,ignore_index=True)
        snapshots['code']=snapshots.nescsecurityid.str.split('.').str[0]
        snapshots_by_code={c:f.drop(columns='code') for c,f in snapshots.groupby('code',sort=False)}
        codes=sorted(snapshots_by_code);results=[]
        identity=__import__('hashlib').sha256(json.dumps(dict(entry=entry,official=official,
            runner=sha(Path(__file__)),local_reader=sha(Path(reader.__code__.co_filename)),audit=sha(Path(SnapshotCutAudit.__call__.__code__.co_filename)),
            publication_book=sha(Path(SSEPublicationBook.apply_source_event.__code__.co_filename)),
            quantity_book=sha(Path(SSEPublicationBook.apply_order.__code__.co_filename))),sort_keys=True).encode()).hexdigest()
        with ProcessPoolExecutor(max_workers=workers) as pool:
            missing=set(codes)-set(native_codes)
            for code in sorted(missing):
                empty=tuple(pd.DataFrame(columns=manifests[t]['fields']) for t in ('order','trade','cancel'))
                results.append(pool.submit(audit_stock,(day,code,empty,snapshots_by_code[code],identity,str(out))).result())
            for start in range(0,len(codes),64):
                for tables,_ in reader(manifests,codes[start:start+64]):
                    grouped=[{str(c):f for c,f in t.groupby('code',sort=False)} for t in tables]
                    pending=deque();admitted=0
                    for code in sorted(set().union(*(g.keys() for g in grouped))&set(codes[start:start+64])):
                        parts=tuple(g.get(code,t.iloc[:0].copy()) for g,t in zip(grouped,tables))
                        size=2*sum(int(f.memory_usage(index=True,deep=True).sum()) for f in parts)
                        while pending and (len(pending)>=2*workers or admitted+size>(1<<30)):
                            future,n=pending.popleft();results.append(future.result());admitted-=n
                        pending.append((pool.submit(audit_stock,(day,code,parts,snapshots_by_code[code],identity,str(out))),size));admitted+=size
                    while pending:future,_=pending.popleft();results.append(future.result())
                    if len(results)%100<64:print(json.dumps(dict(date=day,stocks=len(results))),flush=True)
        record=dict(date=day,stocks=len(results),coverage_rows=official['rows'],seconds=active_monotonic()-started,
                    snapshots=sum(r['snapshots'] for r in results),matched=sum(r['matched'] for r in results),
                    native_failure_stocks=sum(r['native_failure'] for r in results),by_stock=results)
        local=out/'details.jsonl.gz'
        with gzip.open(local,'wt',encoding='utf-8') as stream:
            for code in codes:stream.write((out/f'{code}.json').read_text().replace('\n','')+'\n')
        record['private_details']=save_payload(local,root/'snapshot-publication-audit'/day/identity[:16]/local.name,root)
        record['seconds']=active_monotonic()-started
        record['clock']='guard active clock; includes audit and persistence'
        write(out/'summary.json',record);summary['days'].append(record);write(work/'summary.json',summary)
        print(json.dumps({k:v for k,v in record.items() if k not in ('by_stock','private_details')}),flush=True)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--dates',nargs='+',choices=SNAPSHOT_DATES,default=list(SNAPSHOT_DATES))
    p.add_argument('--workers',type=int,default=8);p.add_argument('--filtered-local-pages',action='store_true')
    a=p.parse_args();run_audit(a.dates,workers=a.workers,filtered_local_pages=a.filtered_local_pages)
