"""Check native queue field interpretation before the full queue comparison."""
from concurrent.futures import ProcessPoolExecutor,as_completed
import json
import multiprocessing
import os
from pathlib import Path
import runpy

for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','ARROW_NUM_THREADS'):
    os.environ[name]='1'
os.environ['PYTHONDONTWRITEBYTECODE']='1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from collections import Counter
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import write
from snapshot.sse_orderbook import SSEOrderBook
from sse_certification_r2_external import aligned_external
from sse_certification_r3_external import OrderedExternalAudit,QUEUE_FIELDS
from scan_sse_matching_timestamps_r3 import ROOT,HOT,REPO,canonical_tables
from fetch_sse_certification_r3_snapshots import QUEUE_DAYS
import certify_sse_native_replay_r2 as r2
import certify_sse_native_replay_r3 as r3
from run_sse_certification_r3_power import signature

QUEUES={}


def stock(code):
    frames=tuple(r2.TABLES[t].iloc[r2.INDICES[t].get(code,[])].copy() for t in ('order','trade','cancel'))
    events=canonical_tables(frames,r2.DAY)
    cached,alignment=r3.merge_projection(r2.SNAPSHOTS[code].drop_duplicates(),QUEUES.get(code,pd.DataFrame()),r2.DAY)
    rows,_=aligned_external(cached,r2.SUPPLEMENTS.get(code,pd.DataFrame()),r2.DAY)
    audit=OrderedExternalAudit(events,rows,pd.DataFrame(),r2.DAY,forensics=False)
    book=SSEOrderBook()
    audit.bind_book(book)
    audit.consume(-1,signature(book))
    for pos,event in enumerate(events.itertuples(index=False)):
        book.apply_source_event(event)
        if audit.needs_signature(pos):
            audit.consume(pos,signature(book))
    value=audit.result(processed=len(events))
    samples=[{k:row[k] for k in ('mdtime',*QUEUE_FIELDS)} for row in rows
        if all(k in row and row[k] is not None for k in QUEUE_FIELDS)][:1]
    return dict(date=r2.DAY,code=code,alignment=alignment,semantic=value['queue_semantic_evidence'],
        candidates=value['queue_candidate_matches'],mismatch_samples=value['queue_samples'][:1],raw_samples=samples)


def main():
    global QUEUES
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('queue semantic validation requires wenjie')
    survey=[]
    for day in QUEUE_DAYS:
        frame,errors=r3.read_projection(ROOT,'q2',day)
        joint=pd.Series(True,index=frame.index)
        counts={}
        for field in QUEUE_FIELDS:
            valid=(frame[field].notna() & ~frame[field].astype('string').str.upper().isin(
                ('NULL','\\N','NAN','NONE','<NA>'))) if field in frame else pd.Series(False,index=frame.index)
            counts[field]=int(valid.sum())
            joint &= valid
        survey.append(dict(date=day,rows=len(frame),nonnull_by_field=counts,joint_nonnull_rows=int(joint.sum()),errors=errors))
    if not sum(r['joint_nonnull_rows'] for r in survey):
        write(ROOT/'queue-semantics.json',dict(confirmed=False,status='blocked_no_joint_queue_input',survey=survey,
            reason='No frame has all four non-NULL queue fields; no queue replay comparison was run'))
        print(json.dumps(dict(confirmed=False,status='blocked_no_joint_queue_input',survey=survey)),flush=True)
        return
    audit=json.loads((REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json').read_text())
    HOT.mkdir(exist_ok=True)
    all_rows=[]
    available_days=[r['date'] for r in survey if r['joint_nonnull_rows']]
    for day in available_days:
        paths=r2.stage_day(day,audit,HOT)
        r2.load_day(day,paths,r3.R2)
        queue,errors=r3.read_projection(ROOT,'q2',day)
        QUEUES={c:f for c,f in queue.groupby('code',sort=False)} if len(queue) else {}
        old=[r for r in r3.old_receipts(day).values() if r['canonical_events']>0 and r['code'] in QUEUES]
        ranked=sorted(old,key=lambda r:(r['canonical_events'],r['code']))
        if not ranked:
            write(ROOT/'queue-semantics.json',dict(confirmed=False,status='blocked_queue_inputs',date=day,errors=errors))
            return
        chosen={group[len(group)//2]['code'] for group in np.array_split(ranked,4)}
        chosen.update(c for c in ('600000','601318','688981') if c in QUEUES)
        chosen.add(ranked[-1]['code'])
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            rows=[f.result() for f in as_completed([pool.submit(stock,c) for c in sorted(chosen)])]
        all_rows.extend(rows)
        write(ROOT/'queue-semantics'/f'{day}.json',dict(rows=rows))
        r2.remove_day(HOT/day,paths,ROOT/'queue-semantics')
    counts=sum((Counter(r['candidates']) for r in all_rows),Counter())
    semantic=sum((Counter(r['semantic']) for r in all_rows),Counter())
    frames=counts['frames']
    by_day={day:sum(r['candidates'].get('frames',0) for r in all_rows if r['date']==day) for day in QUEUE_DAYS}
    shape=(all(n>=100 for n in by_day.values()) and semantic['parse_failures']==0 and
        all(semantic[side+'_sum_le_best_qty']==frames and semantic[side+'_best_order_count_ge_published_length']==frames
            and semantic[side+'_num_level_entries_10']==frames for side in ('buy','sell')))
    confirmed=shape and counts['equal']>=.99*frames
    available_shape=(frames>0 and semantic['parse_failures']==0 and
        all(by_day[day]>=100 for day in available_days) and
        all(semantic[side+'_sum_le_best_qty']==frames and semantic[side+'_best_order_count_ge_published_length']==frames
            and semantic[side+'_num_level_entries_10']==frames for side in ('buy','sell')))
    available_confirmed=available_shape and counts['equal']>=.99*frames
    write(ROOT/'queue-semantics.json',dict(confirmed=confirmed,shape_checks_passed=shape,
        available_dates_confirmed=available_confirmed,comparable_dates=available_days if available_confirmed else [],
        blocked_dates=[day for day in QUEUE_DAYS if day not in available_days],
        frames=frames,matching_native_ordered_prefix_and_ten_level_counts=counts['equal'],semantic=dict(semantic),
        stock_days=len(all_rows),frames_by_date=by_day,
        survey=survey,
        preregistered_acceptance='all parsed shapes, sums <= best volume, order counts >= prefix length, ten levels; >=99% joint native-state witnesses',
        interpretation='best-price positive quantity prefix, fifty zero-padded slots, in priority order; ten-level order counts' if available_confirmed else 'unconfirmed',
        available_date_rule='same shape and witness thresholds on source-available dates; absent dates remain blocked',
        sample_files=[str(ROOT/'queue-semantics'/f'{day}.json') for day in available_days]))
    print(json.dumps(dict(confirmed=confirmed,available_dates_confirmed=available_confirmed,frames=frames,
        equal=counts['equal'],shape_checks_passed=shape)),flush=True)


if __name__=='__main__':
    main()
