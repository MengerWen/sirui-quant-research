"""Deterministic four-quartile single-error power checks using production v1."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess
import time

for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','ARROW_NUM_THREADS'):
    os.environ[name]='1'
os.environ['PYTHONDONTWRITEBYTECODE']='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import sha,write
from snapshot.sse_orderbook import SSEOrderBook
from sse_certification_r2_external import aligned_external
from sse_certification_r3_external import OrderedExternalAudit
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO,canonical_tables
import certify_sse_native_replay_r2 as r2
import certify_sse_native_replay_r3 as r3

QUEUES={}
SEMANTICS=False


def signature(book, *, identities=False):
    depth=[]
    queues=[]
    for side in ('B','S'):
        prices,qty=book.depth(side,10)
        depth.extend((tuple((prices+[0]*10)[:10]),tuple((qty+[0]*10)[:10])))
        if identities:
            queues.append(tuple((p,tuple((oid,book.orders[oid].remaining) for oid in book.queues.get((side,p),())
                if book.orders[oid].remaining>0)) for p in prices))
    return (tuple(depth),tuple(queues)) if identities else tuple(depth)


def checks(value):
    c=value['counts']
    return dict(existence=c.get('existence_equal',0)==c.get('existence_compared',0),
        monotone=value['monotone']['path_exists'],
        second_window=(c.get('window_unique_equal',0)==c.get('window_unique_compared',0)
                       if c.get('window_unique_compared',0) else None),
        second_window_any=(c.get('window_unique_equal',0)+c.get('window_multiple_exists',0)
                           ==c.get('window_unique_compared',0)+c.get('window_multiple_compared',0)
                           if c.get('window_compared',0) else None),
        queue=(value['queue'].get('equal',0)==value['queue'].get('frames',0)
               if SEMANTICS and value['queue'].get('frames',0) else None))


def replay(events,rows,day,*,anchors=None):
    book=SSEOrderBook()
    audit=OrderedExternalAudit(events,rows,pd.DataFrame(),day,queue_semantics=SEMANTICS,forensics=False)
    audit.bind_book(book)
    audit.consume(-1,signature(book))
    collected={}
    anchor_keys=sorted(anchors or {})
    cursor=0
    changed_depth=changed_queue=False
    observed_anchor_count=0
    failure=None
    processed=0
    def compare(key):
        nonlocal changed_depth,changed_queue,observed_anchor_count
        current=signature(book,identities=True)
        changed_depth|=current[0]!=anchors[key][0]
        changed_queue|=current[1]!=anchors[key][1]
        observed_anchor_count+=1
    for pos,row in enumerate(events.itertuples(index=False)):
        while cursor<len(anchor_keys) and anchor_keys[cursor]<int(row.seq):
            compare(anchor_keys[cursor]);cursor+=1
        try:
            book.apply_source_event(row)
        except (ValueError,KeyError) as error:
            failure=f'{type(error).__name__}: {error}'
            break
        processed+=1
        if audit.needs_signature(pos):
            previous=audit.cursor
            audit.consume(pos,signature(book))
            if anchors is None and audit.cursor>previous:
                collected[int(row.seq)]=signature(book,identities=True)
        while cursor<len(anchor_keys) and anchor_keys[cursor]==int(row.seq):
            compare(anchor_keys[cursor]);cursor+=1
    if failure is None:
        while cursor<len(anchor_keys):
            compare(anchor_keys[cursor]);cursor+=1
    value=audit.result(processed=processed)
    return dict(checks=checks(value),internal_error=failure,anchors=collected,
        top10_depth_changed=changed_depth,top10_queue_identity_or_order_changed=changed_queue,
        exposure_known=failure is None or changed_depth or changed_queue,
        observed_anchors=observed_anchor_count,queue_frames=value['queue'].get('frames',0))


def mutate(events,kind,seed):
    rng=np.random.default_rng(seed)
    result=events.copy()
    window=events.ts.ge(r2.DAY+' 09:30:00') & events.ts.lt(r2.DAY+' 09:35:00')
    if kind=='M1':
        candidates=np.flatnonzero((events.etype.eq('cancel') & window).to_numpy())
    elif kind in ('M2','M4'):
        candidates=np.flatnonzero((events.etype.eq('order') & window).to_numpy())
    else:
        trades=events.loc[events.etype.eq('trade') & window]
        passive=set(trades.loc[trades.side.eq('B'),'ask_id'])|set(trades.loc[trades.side.eq('S'),'bid_id'])
        passive|=set(trades.loc[~trades.side.isin(('B','S')),'bid_id'])|set(trades.loc[~trades.side.isin(('B','S')),'ask_id'])
        all_trades=events.loc[events.etype.eq('trade') & events.side.isin(('B','S'))]
        active=set(np.where(all_trades.side.eq('B'),all_trades.bid_id,all_trades.ask_id))
        orders=events.loc[events.etype.eq('order')].copy()
        orders['source_index']=orders.index
        orders['next_index']=orders.groupby(['side','price_tick'],sort=False).source_index.shift(-1)
        first_cancel=events.loc[events.etype.eq('cancel')].groupby('order_id').seq.min()
        later_seq=events.seq.reindex(orders.next_index.dropna().astype(int))
        later_seq.index=orders.index[orders.next_index.notna()]
        next_ids=events.order_id.reindex(orders.next_index.dropna().astype(int))
        next_ids.index=orders.index[orders.next_index.notna()]
        next_ids=next_ids.reindex(orders.index)
        later_seq=later_seq.reindex(orders.index)
        valid=(orders.next_index.notna() & ~orders.order_id.isin(passive|active) & ~next_ids.isin(passive|active)
               & (orders.order_id.map(first_cancel).fillna(np.inf)>later_seq))
        candidates=orders.loc[valid,['next_index']].reset_index().to_numpy()
    if len(candidates)==0:
        return None,dict(status='no_eligible_event',kind=kind)
    selected=candidates[int(rng.integers(len(candidates)))]
    if kind=='M3':
        left,right=map(int,selected)
        fields=['order_id','qty','ord_type']
        result.loc[[left,right],fields]=result.loc[[right,left],fields].to_numpy()
        detail=dict(kind=kind,source_sequences=[int(events.seq.iloc[left]),int(events.seq.iloc[right])],
            source_order_ids=[int(events.order_id.iloc[left]),int(events.order_id.iloc[right])],
            source_quantities=[int(events.qty.iloc[left]),int(events.qty.iloc[right])])
    else:
        index=int(selected)
        detail=dict(kind=kind,source_seq=int(events.seq.iloc[index]),order_id=int(events.order_id.iloc[index]))
        if kind=='M1':
            result=result.drop(index)
        elif kind=='M2':
            delta=100 if rng.integers(2) else -100
            if int(result.price_tick.iloc[index])+delta<=0:
                delta=100
            result.loc[index,'price_tick']+=delta
            detail['price_delta_tick']=delta
        else:
            result.loc[index,'qty']+=100
            detail['quantity_delta']=100
    result=result.reset_index(drop=True)
    result['event_pos']=np.arange(len(result),dtype=np.int64)
    return result,dict(status='injected',**detail)


def stock(code):
    start=time.process_time()
    frames=tuple(r2.TABLES[t].iloc[r2.INDICES[t].get(code,[])].copy() for t in ('order','trade','cancel'))
    events=canonical_tables(frames,r2.DAY)
    cached,_=r3.merge_projection(r2.SNAPSHOTS[code].drop_duplicates(),QUEUES.get(code,pd.DataFrame()),r2.DAY)
    rows,_=aligned_external(cached,r2.SUPPLEMENTS.get(code,pd.DataFrame()),r2.DAY)
    baseline=replay(events,rows,r2.DAY)
    anchors=baseline.pop('anchors')
    injections=[]
    for kind in ('M1','M2','M3','M4'):
        seed=int.from_bytes(hashlib.sha256((r2.DAY+'|'+code+'|'+kind).encode()).digest()[:8],'big')
        changed,detail=mutate(events,kind,seed)
        if changed is None:
            injections.append(detail)
            continue
        measured=replay(changed,rows,r2.DAY,anchors=anchors)
        measured.pop('anchors')
        detected={k:(not v if v is not None and baseline['checks'][k] is True and measured['internal_error'] is None else None)
                  for k,v in measured['checks'].items()}
        injections.append(dict(detail,**measured,detected=detected,seed=seed))
    return dict(date=r2.DAY,code=code,events=len(events),baseline=baseline,injections=injections,
        cpu_seconds=time.process_time()-start)


def main(args):
    global QUEUES,SEMANTICS
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('power checks require wenjie')
    SEMANTICS=args.queue_semantics_confirmed
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        from audit_sse_native_certification_inputs import CacheIntegrityError
        raise CacheIntegrityError('input admission identity differs')
    audit=json.loads(audit_path.read_text())
    identity=dict(replay_version='sse-native-resting-v1',audit_sha256=sha(audit_path),
        q2_catalog_sha256=sha(args.root/'q2/catalog.json'),
        r2_supplement_catalog_sha256=sha(r3.R2/'supplement/catalog.json'),
        source_files={name:sha(REPO/name) for name in ('scripts/run_sse_certification_r3_power.py',
            'scripts/sse_certification_r3_external.py','lv2_snapshot_workspace/src/snapshot/sse_orderbook.py')},
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    identity_path=args.root/'power/identity.json'
    if identity_path.exists() and json.loads(identity_path.read_text())!=identity:
        raise ValueError('power resume identity differs')
    write(identity_path,identity)
    HOT.mkdir(exist_ok=True)
    for day in ('2024-01-02','2026-06-30'):
        receipt=args.root/'power'/f'{day}.jsonl.gz'
        if receipt.exists():
            with gzip.open(receipt,'rt') as stream:
                saved=[json.loads(line) for line in stream]
            if len(saved)!=200 or any(r['date']!=day for r in saved):
                raise ValueError('power receipt coverage differs')
            print(json.dumps(dict(event='power_day_reused',date=day,stocks=len(saved))),flush=True)
            continue
        paths=r2.stage_day(day,audit,HOT)
        r2.load_day(day,paths,r3.R2)
        queue,errors=r3.read_projection(args.root,'q2',day)
        QUEUES={c:f for c,f in queue.groupby('code',sort=False)} if len(queue) else {}
        old=[r for r in r3.old_receipts(day).values() if r['canonical_events']>0]
        ordered=sorted(old,key=lambda r:(r['canonical_events'],r['code']))
        strata=np.array_split(ordered,4)
        selected=[]
        for quartile,group in enumerate(strata,1):
            chosen=sorted(group,key=lambda r:hashlib.sha256((day+'|'+r['code']+'|selection').encode()).hexdigest())[:50]
            selected.extend(dict(code=r['code'],quartile=quartile,events=r['canonical_events']) for r in chosen)
        write(args.root/'power'/f'{day}-selection.json',dict(date=day,stocks=selected,queue_input_errors=errors,
            selection='rank by canonical events/code; four equal rank bins; lowest SHA256(date|code|selection) fifty per bin'))
        rows=[]
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            for future in as_completed([pool.submit(stock,r['code']) for r in sorted(selected,key=lambda r:-r['events'])]):
                rows.append(future.result())
        r2.save_day(receipt,rows)
        r2.remove_day(HOT/day,paths,args.root/'power')
        print(json.dumps(dict(event='power_day_complete',date=day,stocks=len(rows))),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--queue-semantics-confirmed',action='store_true')
    main(parser.parse_args())
