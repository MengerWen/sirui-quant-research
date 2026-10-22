"""Bounded raw-source witnesses for closure differences and sample prices."""
from __future__ import annotations
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import hashlib
import multiprocessing
from pathlib import Path
import json
import os
import runpy
import subprocess
from types import SimpleNamespace

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
import certify_sse_native_replay_r2 as core
from sse_certification_r2_independent import ReferenceBook,canonical_raw,stamp
from snapshot.sse_orderbook import SSEOrderBook
from algobench.audits.server_inputs import write

TARGETS={}
LAST_MESSAGES={}
KNOWN_CASES=(('2024-10-08','688615'),('2026-06-01','600696'),('2026-06-01','600421'),('2026-06-01','600599'))


def check_source_stock(root,day,code):
    from snapshot.io import StreamMetrics,load_table_code_range,DorisQueryError
    from snapshot.query_plan import QueryPlan
    tables=('order','trade','cancel')
    cached=[core.TABLES[t].iloc[core.INDICES[t].get(code,[])].copy() for t in tables]
    limit=stamp(day+' 09:35:00')
    old,old_duplicate=canonical_raw([f.to_dict('records') for f in cached],limit)
    def digest(events):
        return hashlib.sha256(json.dumps([asdict(e) for e in events],sort_keys=True).encode()).hexdigest()
    old_sha=digest(old)
    receipt=root/'source-check'/f'{day}-{code}.json'
    if receipt.exists():
        prior=json.loads(receipt.read_text())
        if prior['cached_canonical_sha256']!=old_sha:
            raise ValueError('source verification receipt belongs to a different cached input')
        return prior
    fields={t:tuple(core.TABLES[t].columns) for t in tables}
    scope=dict(source_tables=['l2.'+t for t in tables],columns_by_table=fields,
        interval=[None,day+' 09:35:00'],code_range=[code,code],
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    plan=QueryPlan.for_research(day,[code],tables=tables,columns_by_table=fields,
        data_time_upper_bound=day+' 09:35:00')
    source=[];metrics=[]
    try:
        for table in tables:
            measured=StreamMetrics()
            found=load_table_code_range(plan.code_range_spec(table,[code]),arrow_threads=4,metrics=measured)
            source.append(found.get(code,pd.DataFrame(columns=fields[table])))
            metrics.append(dict(table=table,**asdict(measured)))
    except DorisQueryError as error:
        result=dict(date=day,code=code,status='blocked',error=str(error),completed_tables=len(source),metrics=metrics,
            cached_canonical_sha256=old_sha,**scope)
        write(receipt,result)
        return result
    fresh,fresh_duplicate=canonical_raw([f.to_dict('records') for f in source],limit)
    old_set,fresh_set=set(old),set(fresh)
    missing=sorted(fresh_set-old_set,key=lambda e:(e.channel,e.seq))
    absent=sorted(old_set-fresh_set,key=lambda e:(e.channel,e.seq))
    result=dict(date=day,code=code,status='equal' if old==fresh else 'different',
        **scope,
        cached_rows={t:len(f) for t,f in zip(tables,cached)},doris_rows={t:len(f) for t,f in zip(tables,source)},
        cached_canonical_events=len(old),doris_canonical_events=len(fresh),
        cached_duplicate_receipts=old_duplicate,doris_duplicate_receipts=fresh_duplicate,
        cached_canonical_sha256=old_sha,doris_canonical_sha256=digest(fresh),
        events_missing_from_cache=len(missing),cached_events_absent_from_doris=len(absent),
        difference_samples=[dict(origin='doris_only',**asdict(e)) for e in missing[:3]]+
                          [dict(origin='cache_only',**asdict(e)) for e in absent[:3]],metrics=metrics)
    write(receipt,result)
    return result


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
    if core.isolation_certificate()['sha256']!=summary['identity']['independent'] or core.sha(core.__file__)!=summary['identity']['driver']:
        raise ValueError('bounded witnesses require the same certified scientific source')
    if core.protected_identity()!=summary['protected_end']:
        raise ValueError('protected replay source differs before bounded source witnesses')
    tasks=defaultdict(lambda:defaultdict(list))
    for row in summary['samples']['w5']:
        if row['field']=='complete':
            tasks[row['date']][row['code']].append(dict(category='w5',order_id=row['order_id']))
    for category in ('immediate_full_cancel','cancel_only_order'):
        for row in summary['samples']['w6'][category]:
            tasks[row['date']][row['code']].append(dict(category=category,order_id=row['order_id']))
    for day,code in KNOWN_CASES:
        tasks[day].setdefault(code,[])
    audit=json.loads((core.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    hot=Path('/tmp/wenjie-sse-cert-r2-samples-20261022')
    hot.mkdir(exist_ok=True)
    all_results=[]
    source_checks=[]
    from algobench.audits.server_inputs import Budget
    budget=Budget(root/'source-check/query-budget')
    budget.value['XSHG'].update(max_queries=16,max_bytes=1024**3)
    budget.install('sse-r2-known-case-source-check')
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
        for code in sorted(targets):
            if (day,code) in KNOWN_CASES:
                source_checks.append(check_source_stock(root,day,code))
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
    summary['known_case_source_checks']=source_checks
    write(root/'source-check/summary.json',source_checks)
    write(root/'sample-evidence/closure-witnesses.json',summary['closure_witnesses'])
    write(root/'sample-evidence/sequence-gap-witnesses.json',summary['residual_sequence_gap_samples'])
    write(root/'sample-evidence/input-identity.json',dict(prior_admission_sha256=core.sha(core.REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'),
        independent_sha256=core.isolation_certificate()['sha256'],stocks=sum(len(x) for x in tasks.values()),
        hot_root_absent=not hot.exists()))
    return summary
