"""Bounded raw-source witnesses for closure differences and sample prices."""
from __future__ import annotations
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
from pathlib import Path
import json
import os
import runpy
from types import SimpleNamespace

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
import certify_sse_native_replay_r2 as core
from sse_certification_r2_independent import ReferenceBook,canonical_raw,stamp
from snapshot.sse_orderbook import SSEOrderBook
from algobench.audits.server_inputs import write

TARGETS={}
LAST_MESSAGES={}


def inspect_stock(code):
    selected=TARGETS[code]
    sources=tuple(core.TABLES[t].iloc[core.INDICES[t].get(code,[])].copy() for t in ('order','trade','cancel'))
    events,_=canonical_raw([f.to_dict('records') for f in sources],stamp(core.DAY+' 09:35:00'))
    book=ReferenceBook(evidence_start=stamp(core.DAY+' 09:30:00'))
    production=SSEOrderBook()
    failed=False
    for event in events:
        book.apply(event)
        if not failed:
            try:
                production.apply_source_event(SimpleNamespace(etype=event.kind,seq=event.seq,
                    ts=pd.Timestamp(event.ts,unit='ns'),qty=event.qty,price_tick=event.price,
                    side=event.side,order_id=event.oid,bid_id=event.bid,ask_id=event.ask,ord_type=event.order_type))
            except (ValueError,KeyError):
                failed=True
    channel=events[0].channel if events else None
    for fact in book.facts.values():
        if fact.last_initial_seq is not None and core.CHANNEL_LAST.get(channel,0)>fact.last_initial_seq:
            fact.successor=True
    result=dict(date=core.DAY,code=code,closures=[],sample_prices=[],sequence_gap_samples=[])
    positions={e.seq:i for i,e in enumerate(events)}
    for requested in selected:
        oid=requested['order_id']
        fact=book.facts.get(oid)
        if fact is None:
            raise ValueError('bounded witness identity absent from the signed input')
        if requested['category']=='w5':
            observed=production.observed_orders[oid]
            actual=observed.initial_episode_end_seq is not None
            if failed or fact.complete==actual:
                raise ValueError('closure witness does not reproduce its signed field difference')
            position=positions[fact.last_initial_seq]
            result['closures'].append(dict(label='【事实】',date=core.DAY,code=code,channel_no=channel,
                order_id=oid,side=fact.side,quantity=fact.visible,initial_quantity=fact.initial_qty,
                last_initial_seq=fact.last_initial_seq,last_initial_time_ns=fact.last_initial_ts,
                last_execution_exhausted_level=fact.exhausted,has_add=fact.add_seq is not None,
                same_channel_later_message=LAST_MESSAGES.get(channel),
                before_last_trade_bbo=fact.before_last,after_last_trade_bbo=fact.after_last,
                independent_complete=fact.complete,production_episode_closed_seq=observed.initial_episode_end_seq,
                production_complete=actual,
                minimal_events=[core.event_record(e) for e in events[max(0,position-1):position+2]]))
        else:
            result['sample_prices'].append(dict(category=requested['category'],order_id=oid,
                resting_price_tick=fact.price,price_known=fact.price is not None,
                source='native A' if fact.price is not None else 'no native A in the authorized source context'))
    for fact in book.facts.values():
        if fact.initial_qty and fact.add_seq is not None and fact.add_seq!=fact.last_initial_seq+1:
            position=positions[fact.add_seq]
            result['sequence_gap_samples'].append(dict(label='【事实】',date=core.DAY,code=code,
                order_id=fact.oid,last_trade_seq=fact.last_initial_seq,add_seq=fact.add_seq,
                adjacent_stock_events=position>0 and events[position-1].seq==fact.last_initial_seq,
                minimal_events=[core.event_record(e) for e in events[max(0,position-1):position+1]]))
            if len(result['sequence_gap_samples'])==2:
                break
    return result


def enrich_samples(root,summary):
    global TARGETS,LAST_MESSAGES
    tasks=defaultdict(lambda:defaultdict(list))
    for row in summary['samples']['w5']:
        if row['field']=='complete':
            tasks[row['date']][row['code']].append(dict(category='w5',order_id=row['order_id']))
    for category in ('immediate_full_cancel','cancel_only_order'):
        for row in summary['samples']['w6'][category]:
            tasks[row['date']][row['code']].append(dict(category=category,order_id=row['order_id']))
    audit=json.loads((core.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    hot=Path('/tmp/wenjie-sse-cert-r2-samples-20261022')
    hot.mkdir(exist_ok=True)
    all_results=[]
    for day,targets in sorted(tasks.items()):
        paths=core.stage_day(day,audit,hot)
        core.load_day(day,paths,root)
        TARGETS=dict(targets)
        LAST_MESSAGES={}
        for kind,frame in core.TABLES.items():
            for channel,part in frame.groupby('channel_no',sort=False):
                row=part.loc[part.seq.idxmax()]
                candidate=dict(source_table=kind,channel_no=int(channel),seq=int(row.seq),code=str(row.code),
                    data_time=str(row.data_time),before_cutoff=stamp(row.data_time)<stamp(day+' 09:35:00'))
                if candidate['seq']>LAST_MESSAGES.get(int(channel),{}).get('seq',0):
                    LAST_MESSAGES[int(channel)]=candidate
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            all_results.extend(pool.map(inspect_stock,sorted(targets)))
        core.remove_day(hot/day,paths,root/'sample-evidence')
    if not any(hot.iterdir()):
        from audit_sse_native_certification_inputs import hot_references
        refs=hot_references(hot)
        hot.rmdir()
        write(root/'sample-evidence/cleanup/hot-root.json',dict(path=str(hot),root_absent=not hot.exists(),references=refs))
    lookup={(r['date'],r['code'],s['category'],s['order_id']):s for r in all_results for s in r['sample_prices']}
    for category in ('immediate_full_cancel','cancel_only_order'):
        for row in summary['samples']['w6'][category]:
            row.update(lookup[(row['date'],row['code'],category,row['order_id'])])
    summary['closure_witnesses']=[s for r in all_results for s in r['closures']][:20]
    summary['residual_sequence_gap_samples']=[s for r in all_results for s in r['sequence_gap_samples']][:20]
    write(root/'sample-evidence/closure-witnesses.json',summary['closure_witnesses'])
    write(root/'sample-evidence/sequence-gap-witnesses.json',summary['residual_sequence_gap_samples'])
    write(root/'sample-evidence/input-identity.json',dict(prior_admission_sha256=core.sha(core.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'),
        independent_sha256=core.isolation_certificate()['sha256'],stocks=sum(len(x) for x in tasks.values()),
        hot_root_absent=not hot.exists()))
    return summary
