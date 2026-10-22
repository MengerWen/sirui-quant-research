"""Certify opening snapshots against explicit causal source cutoffs on wenjie."""
from __future__ import annotations
from collections import Counter
from concurrent.futures import ProcessPoolExecutor,as_completed
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import certify_sse_native_replay_r2 as core
import pandas as pd
from algobench.audits.server_inputs import write
from sse_certification_r2_independent import canonical_raw,stamp
from sse_certification_r2_external import snapshot_ns,snapshot_signature
from snapshot.sse_orderbook import SSEOrderBook


def book_signature(book):
    result=[]
    for side in ('B','S'):
        prices,qty=book.depth(side,10)
        result.extend((tuple((prices+[0]*10)[:10]),tuple((qty+[0]*10)[:10])))
    return tuple(result)


def opening_stock(code):
    day=core.DAY
    frames=[]
    for table in ('order','trade','cancel'):
        frame=core.TABLES[table].iloc[core.INDICES[table].get(code,[])].copy()
        frame=frame.loc[pd.to_datetime(frame.data_time,format='mixed').lt(day+' 09:30:00')]
        frames.append(frame.to_dict('records'))
    events,_=canonical_raw(frames,stamp(day+' 09:30:00'))
    rows=core.AUCTIONS.get(code,pd.DataFrame()).to_dict('records')
    at925=[r for r in rows if int(r['mdtime'])==92500000]
    later=[r for r in rows if int(r['mdtime'])>92500000]
    first=min((int(r['mdtime']) for r in later),default=None)
    first_rows=[r for r in later if int(r['mdtime'])==first]
    trades=[e for e in events if e.kind=='trade']
    expected=(len(trades),sum(e.qty for e in trades),trades[-1].price if trades else 0)
    counts=Counter(stock_days=1,source_pre0930_events=len(events),auction_trade_count=len(trades),
        stock_days_with_auction_trade_after_0925=any(e.ts>stamp(day+' 09:25:00') for e in trades),
        exact_0925_rows=len(at925),stock_days_with_exact_0925=bool(at925),
        stock_days_without_exact_0925=not at925,stock_days_without_first_after_0925=not first_rows)
    samples=[]
    variants={(int(r['numtrades']),int(r['totalvolumetrade']),int(r['lastpx'])) for r in at925}
    for observed in variants:
        counts['exact_0925_statistics_compared']+=1
        for key,a,b in zip(('count','volume','last_price'),observed,expected):
            counts['exact_0925_'+key+'_mismatch']+=a!=b
    if any(a.ts>b.ts for a,b in zip(events,events[1:])):
        counts['nonmonotonic_source_stock_days']+=1
        return dict(date=day,code=code,counts=dict(counts),samples=samples)
    targets={stamp(day+' 09:25:00'):'source_0925'}
    if first is not None:targets.setdefault(snapshot_ns(day,first),'first_label')
    book=SSEOrderBook();pos=0;failed=False;auction_signature=None
    last_trade_pos=max((i for i,e in enumerate(events) if e.kind=='trade'),default=-1)
    for boundary,name in sorted(targets.items()):
        if failed:
            counts[name+'_unavailable_stock_days']+=1
            continue
        while pos<len(events) and events[pos].ts<=boundary:
            event=events[pos]
            try:
                book.apply_source_event(SimpleNamespace(etype=event.kind,seq=event.seq,
                    ts=pd.Timestamp(event.ts,unit='ns'),qty=event.qty,price_tick=event.price,
                    side=event.side,order_id=event.oid,bid_id=event.bid,ask_id=event.ask,ord_type=event.order_type))
            except (ValueError,KeyError) as error:
                failed=True
                if len(samples)<2:samples.append(dict(label='【事实】',kind='opening_replay_failure',
                    seq=event.seq,time_ns=event.ts,error=str(error)))
                break
            if pos==last_trade_pos:auction_signature=book_signature(book)
            pos+=1
        if failed:
            counts[name+'_unavailable_stock_days']+=1
            continue
        signature=book_signature(book)
        if name=='source_0925':
            if last_trade_pos<0:auction_signature=signature
            for expected_signature in {snapshot_signature(r) for r in first_rows}:
                counts['source_0925_to_first_after_book_compared']+=1
                counts['source_0925_to_first_after_book_equal']+=signature==expected_signature
        compare=at925 if name=='source_0925' else first_rows
        for expected_signature in {snapshot_signature(r) for r in compare}:
            counts[name+'_book_compared']+=1
            equal=signature==expected_signature
            counts[name+'_book_equal']+=equal
            if not equal and len(samples)<2:
                samples.append(dict(label='【事实】',kind=name+'_book_mismatch',
                    cutoff_ns=boundary,last_source_ns=events[pos-1].ts if pos else None,
                    last_source_seq=events[pos-1].seq if pos else None,
                    source_bbo=[v[0] for v in signature],snapshot_bbo=[v[0] for v in expected_signature]))
        counts[name+'_future_source_used']+=int(pos>0 and events[pos-1].ts>boundary)
    while not failed and auction_signature is None and pos<=last_trade_pos:
        event=events[pos]
        try:
            book.apply_source_event(SimpleNamespace(etype=event.kind,seq=event.seq,
                ts=pd.Timestamp(event.ts,unit='ns'),qty=event.qty,price_tick=event.price,
                side=event.side,order_id=event.oid,bid_id=event.bid,ask_id=event.ask,ord_type=event.order_type))
        except (ValueError,KeyError):
            failed=True
            break
        if pos==last_trade_pos:auction_signature=book_signature(book)
        pos+=1
    if auction_signature is not None:
        for expected_signature in {snapshot_signature(r) for r in first_rows}:
            counts['auction_result_book_compared']+=1
            counts['auction_result_book_equal']+=auction_signature==expected_signature
        if last_trade_pos>=0 and first is not None:
            counts['auction_result_source_after_first_label_stock_days']+=events[last_trade_pos].ts>snapshot_ns(day,first)
    else:counts['auction_result_unavailable_stock_days']+=1
    return dict(date=day,code=code,counts=dict(counts),samples=samples)


def run():
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('wenjie only')
    root=core.ROOT;target=root/'opening-causal';hot=Path('/tmp/wenjie-sse-cert-r2-opening-20261022')
    hot.mkdir(exist_ok=True)
    audit_path=core.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if core.sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise core.CacheIntegrityError('prior input receipt differs')
    audit=json.loads(audit_path.read_text());protected=core.protected_identity()
    identity=dict(admission=core.sha(audit_path),script=core.sha(__file__),
        supplement=core.sha(root/'supplement/catalog.json'),protected=protected)
    identity_sha=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    write(target/'identity.json',dict(identity,input_identity=identity_sha))
    costs,_=core.historical_costs(root);records=[]
    for day in core.DATES:
        receipt=target/'receipts'/f'{day}.jsonl.gz'
        if receipt.exists():
            with gzip.open(receipt,'rt') as stream:previous=[json.loads(s) for s in stream]
            if any(r.get('input_identity')!=identity_sha for r in previous):raise ValueError('opening receipt identity differs')
            records.extend(previous)
            continue
        paths=core.stage_day(day,audit,hot);core.load_day(day,paths,root)
        codes=sorted((c for c in core.AUCTIONS if c[:3] in core.A_PREFIXES),key=lambda c:(-costs.get((day,c),0),c))
        day_records=[]
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            futures=[pool.submit(opening_stock,c) for c in codes]
            for result in as_completed(futures):day_records.append(dict(result.result(),input_identity=identity_sha))
        core.save_day(receipt,day_records);records.extend(day_records)
        core.remove_day(hot/day,paths,target)
        print(json.dumps(dict(event='opening_day_complete',date=day,stock_days=len(day_records))),flush=True)
    counts=Counter();samples=[]
    for row in sorted(records,key=lambda r:(r['date'],r['code'])):
        counts.update(row['counts'])
        for sample in row['samples']:
            if len(samples)<20:samples.append(dict(date=row['date'],code=row['code'],**sample))
    from audit_sse_native_certification_inputs import hot_references
    references=hot_references(hot)
    if any(hot.iterdir()):raise ValueError('opening hot root is not empty')
    hot.rmdir()
    write(target/'cleanup/hot-root.json',dict(path=str(hot),root_absent=not hot.exists(),references=references))
    value=dict(counts=dict(counts),samples=samples,protected_start=protected,protected_end=core.protected_identity(),
        input_identity=identity_sha,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        method='exact 09:25 source prefix and first strictly later snapshot-label source prefix; no source time later than cutoff',
        row_policy='identical snapshot variants deduplicated within each selected timestamp; absent exact 09:25 snapshot remains unavailable',
        auction_result_policy='state immediately after the last pre-09:30 native trade; for zero-trade stocks use the 09:25 source cutoff',
        hot_root_absent=not hot.exists(),new_doris_queries=0)
    write(root/'delivery/opening-causal.json',value)
    print(json.dumps(dict(event='opening_complete',counts=dict(counts))),flush=True)


if __name__=='__main__':run()
