"""Layered SSE r3 certification reusing the independently certified r2 kernel."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess
import time

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'ARROW_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.audits.server_inputs import sha, write
from snapshot.replay.options import ReplayOptions
from sirui_trading_window import active_monotonic
import certify_sse_native_replay_r2 as r2
from audit_sse_native_certification_inputs import DATES, A_PREFIXES, CacheIntegrityError
from fetch_sse_certification_r3_snapshots import QUEUE_DAYS
from scan_sse_matching_timestamps_r3 import ROOT, HOT, REPO, KNOWN
from sse_certification_r3_external import OrderedExternalAudit, describe_times, decode_clock

R2 = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r2-20261022')
Q1, Q2 = {}, {}
SUBSECOND = False
QUEUE_SEMANTICS = False
QUEUE_COMPARABLE_DATES = set()
VERSION = 'sse-native-resting-v2'


def read_projection(root, kind, day):
    path = root/kind/'catalog.json'
    if not path.exists():
        return pd.DataFrame(), [dict(kind=kind, reason='missing_catalog')]
    frames, errors = [], []
    for item in json.loads(path.read_text())['pages']:
        if item['date'] != day or item.get('use') == 'diagnostic_only':
            continue
        if not Path(item['path']).exists() or sha(item['path']) != item['sha256']:
            errors.append(dict(kind=kind, path=item['path'], reason='external_input_unreadable_or_hash_changed'))
            continue
        frames.append(pd.read_parquet(item['path']))
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if len(frame):
        frame['mdtime'] = pd.to_numeric(frame.mdtime, errors='raise').astype('int64')
        frame['code'] = frame.code.astype('string').str.slice(0,6)
    return frame, errors


def merge_projection(cached, extra, day, *, clock=False):
    if extra.empty:
        return cached, dict(missing_projection_rows=len(cached))
    distinct = extra.drop_duplicates()
    ambiguous = distinct.duplicated(['code', 'mdtime'], keep=False)
    unique = distinct.loc[~ambiguous].copy()
    cached = cached.copy()
    cached['mdtime'] = pd.to_numeric(cached.mdtime, errors='raise').astype('int64')
    if clock:
        decoded = decode_clock(unique.exchangetime, day)
        unique['exchange_ns'] = decoded.astype('int64').astype('Int64').where(decoded.notna())
    result = cached.merge(unique.drop(columns='code'), on='mdtime', how='left', validate='many_to_one', indicator=True)
    counts = dict(source_rows=len(extra), exact_duplicate_rows=len(extra)-len(distinct),
        duplicate_key_rows=int(ambiguous.sum()), duplicate_keys=int(distinct.loc[ambiguous, 'mdtime'].nunique()),
        cached_rows=len(cached), aligned_rows=int(result._merge.eq('both').sum()),
        missing_keys=int(result._merge.eq('left_only').sum()))
    result = result.drop(columns='_merge')
    for name in unique.columns:
        if name not in ('code', 'mdtime') and name in result:
            result[name] = result[name].astype(object).where(result[name].notna(), None)
    return result, counts


def external_factory(events, rows, auction, day):
    return OrderedExternalAudit(events, rows, auction, day,
        queue_semantics=QUEUE_SEMANTICS and day in QUEUE_COMPARABLE_DATES, subsecond=SUBSECOND)


def stock(code):
    cached = r2.SNAPSHOTS.get(code, pd.DataFrame()).copy()
    align = {}
    if code in r2.AUCTIONS and code in Q1:
        r2.AUCTIONS[code], align['q1_opening'] = merge_projection(
            r2.AUCTIONS[code].drop_duplicates(), Q1[code], r2.DAY, clock=True)
    if len(cached):
        align['snapshot_exact_duplicates_removed'] = len(cached)-len(cached.drop_duplicates())
        cached = cached.drop_duplicates()
        for kind, projection in (('q1', Q1), ('q2', Q2)):
            if code in projection:
                cached, align[kind] = merge_projection(cached, projection[code], r2.DAY, clock=kind=='q1')
            else:
                align[kind] = dict(missing_projection_rows=len(cached))
        r2.SNAPSHOTS[code] = cached
    result = r2.certify_stock(code, replay_options=ReplayOptions(VERSION, True))
    result['r3_projection_alignment'] = align
    result.pop('status', None)
    result.pop('internal_passed', None)
    result.pop('main_holdout_certified', None)
    complete = result['production_replayed_events'] == result['canonical_events']
    differences = bool(result['failures'] or any(result['w1_differences'].values()) or any(result['w3_differences'].values()))
    external_bad = complete and result['w4']['counts'].get('existence_compared',0) > result['w4']['counts'].get('existence_equal',0)
    result['unusable'] = bool(differences or external_bad)
    result['unusable_reasons'] = (['internal_implementation_error'] if differences else []) + (['external_book_mismatch'] if external_bad else [])
    return result


def old_receipts(day):
    path = R2/'receipts'/f'{day}.jsonl.gz'
    with gzip.open(path, 'rt') as stream:
        return {r['code']:r for r in (json.loads(line) for line in stream)}


def summarize(records):
    result = dict(stock_days=len(records), native_stock_days=sum(not r['snapshot_only'] for r in records),
        canonical_events=sum(r['canonical_events'] for r in records),
        unusable_stock_days=sum(r.get('unusable',False) for r in records),
        samples={}, first_monotone_breakpoints=[])
    for key in ('w1_compared','w1_differences','w2','w3_compared','w3_differences','w5_compared','w5_differences','cutoff_closure'):
        combined = Counter()
        for row in records:
            combined.update({k:v for k,v in row.get(key,{}).items() if isinstance(v,(int,float))})
        result[key] = dict(combined)
    result['external'] = dict(sum((Counter(r['w4']['counts']) for r in records), Counter()))
    result['monotone'] = dict(path_stock_days=sum(r['w4']['monotone']['path_exists'] for r in records),
        failed_stock_days=sum(not r['w4']['monotone']['path_exists'] for r in records))
    result['queue'] = dict(sum((Counter({k:v for k,v in r['w4']['queue'].items() if isinstance(v,(int,float))}) for r in records), Counter()))
    result['queue_semantic_evidence'] = dict(sum((Counter(r['w4']['queue_semantic_evidence']) for r in records), Counter()))
    result['clock_fits'] = dict(Counter(r['w4']['fixed_fit']['status'] for r in records))
    opening = Counter()
    opening_after = Counter()
    cancels = Counter()
    seconds = Counter()
    continuous_seconds = Counter()
    categories = defaultdict(list)
    for row in records:
        if row['w4']['monotone']['first_breakpoint']:
            result['first_monotone_breakpoints'].append(dict(date=row['date'],code=row['code'],
                **row['w4']['monotone']['first_breakpoint']))
        forensic = row['w4']['forensic']
        for k,v in forensic['opening'].items():
            if isinstance(v,(int,float,bool)):
                opening[k] += v
        opening['legacy_'+forensic['opening']['legacy_comparison']] += 1
        opening_after.update(forensic['opening']['after_cumulative'])
        cancels.update(forensic['cancellation_counts'])
        seconds.update(forensic['cancellation_first_minute'])
        continuous_seconds.update(forensic.get('cancellation_continuous_second',{}))
        for group, samples in forensic.get('cancellation_samples',{}).items():
            categories[group].extend(dict(date=row['date'],code=row['code'],**s) for s in samples)
        for sample in row['w4']['queue_samples']:
            categories['queue_mismatch'].append(dict(date=row['date'],code=row['code'],**sample))
    result['opening'] = dict(opening)
    result['opening_after_cumulative'] = dict(opening_after)
    result['cancellation_counts'] = dict(cancels)
    result['cancellation_first_minute'] = dict(seconds)
    result['cancellation_continuous_second'] = dict(continuous_seconds)
    for group, samples in categories.items():
        limit = 30 if group=='queue_mismatch' else 20
        result['samples'][group] = sorted(samples, key=lambda r:hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest())[:limit]
    return result


def main(args):
    global Q1,Q2,SUBSECOND,QUEUE_SEMANTICS,QUEUE_COMPARABLE_DATES,VERSION
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('r3 certification requires wenjie')
    if args.pilot:
        source_root=args.root
        args.root=source_root/f'pilot-{args.pilot}'
        for relative in ('q1/catalog.json','q2/catalog.json','time-policy.json','queue-semantics.json'):
            source=source_root/relative
            if source.exists():
                target=args.root/relative
                target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists() and sha(target)!=sha(source):
                    raise ValueError('pilot input catalog differs')
                if not target.exists():
                    target.write_bytes(source.read_bytes())
    VERSION=args.version
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('input audit receipt identity differs')
    audit=json.loads(audit_path.read_text())
    time_policy=json.loads((args.root/'time-policy.json').read_text()) if (args.root/'time-policy.json').exists() else {}
    SUBSECOND=bool(time_policy.get('has_registered_subsecond_information',False))
    QUEUE_SEMANTICS=bool(args.queue_semantics_confirmed)
    if QUEUE_SEMANTICS:
        witness=args.root/'queue-semantics.json'
        proof=json.loads(witness.read_text()) if witness.exists() else {}
        if not (proof.get('confirmed') or proof.get('available_dates_confirmed')):
            raise ValueError('queue comparison requires the completed semantic witness')
        QUEUE_COMPARABLE_DATES=set(proof.get('comparable_dates',QUEUE_DAYS))
    identity=dict(version=VERSION, options=ReplayOptions(VERSION,True).metadata(),
        audit_sha256=sha(audit_path), time_policy=time_policy,
        queue_semantics_confirmed=QUEUE_SEMANTICS,
        queue_comparable_dates=sorted(QUEUE_COMPARABLE_DATES),
        external_catalogs={kind:sha(args.root/kind/'catalog.json') if (args.root/kind/'catalog.json').exists() else None
            for kind in ('q1','q2')}, r2_supplement_catalog=sha(R2/'supplement/catalog.json'),
        source_files={name:sha(REPO/name) for name in ('scripts/certify_sse_native_replay_r3.py',
            'scripts/sse_certification_r3_external.py','scripts/sse_certification_r3_forensics.py',
            'scripts/certify_sse_native_replay_r2.py','scripts/sse_certification_r2_independent.py',
            'lv2_snapshot_workspace/src/snapshot/sse_orderbook.py','lv2_snapshot_workspace/src/snapshot/replay/options.py',
            '因子/algobench/src/algobench/sse_reconstruction.py',
            '因子/algobench/src/algobench/event_prestate.py','因子/algobench/src/algobench/event_prestate_accel.py',
            'lv2_snapshot_workspace/src/snapshot/events.py')})
    r2.IDENTITY=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    write(args.root/'identity.json',dict(identity,identity_sha256=r2.IDENTITY,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()))
    r2.ExternalAudit=external_factory
    HOT.mkdir(exist_ok=True)
    all_records=[]
    for day in args.dates:
        output=args.root/'receipts'/f'{day}.jsonl.gz'
        if output.exists():
            with gzip.open(output,'rt') as stream:
                prior=[json.loads(line) for line in stream]
            if any(r['input_identity']!=r2.IDENTITY for r in prior):
                raise ValueError('r3 day receipt identity differs')
            if not args.pilot and {r['code'] for r in prior}!=set(old_receipts(day)):
                raise ValueError('r3 receipt does not cover the full registered stock-day universe')
            all_records.extend(prior)
            continue
        start=active_monotonic()
        paths=r2.stage_day(day,audit,HOT)
        r2.load_day(day,paths,R2)
        projections=[]
        for kind in ('q1','q2'):
            frame,errors=read_projection(args.root,kind,day)
            projections.append({c:f for c,f in frame.groupby('code',sort=False)} if len(frame) else {})
            write(args.root/'projection-inputs'/f'{day}-{kind}.json',dict(date=day,kind=kind,rows=len(frame),errors=errors))
            if kind=='q1' and len(frame):
                phase=frame.groupby('tradingphasecode',dropna=False).mdtime.agg(['min','max','size']).reset_index()
                write(args.root/'phases'/f'{day}.json',phase.to_dict('records'))
        Q1,Q2=projections
        old=old_receipts(day)
        codes=set(r2.SNAPSHOTS)|set().union(*(set(x) for x in r2.INDICES.values()))
        codes=sorted((c for c in codes if c[:3] in A_PREFIXES),key=lambda c:(-old.get(c,{}).get('wall_seconds',0),c))
        if args.pilot:
            codes=list(dict.fromkeys(codes[:args.pilot]+[c for c in ('600421','600599','600696') if c in codes]))
        checkpoint=args.root/'checkpoints'/f'{day}.jsonl.gz'
        records=[]
        if checkpoint.exists():
            with gzip.open(checkpoint,'rt') as stream:
                records=[json.loads(line) for line in stream]
            if any(r['input_identity']!=r2.IDENTITY for r in records):
                raise ValueError('r3 checkpoint scientific identity differs')
        completed={r['code'] for r in records}
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
            for future in as_completed([pool.submit(stock,c) for c in codes if c not in completed]):
                try:
                    records.append(future.result())
                except BaseException:
                    r2.save_day(checkpoint,records)
                    raise
                if len(records)%100==0 or len(records)==len(codes):
                    print(json.dumps(dict(event='r3_certified',date=day,stocks=len(records),total=len(codes))),flush=True)
                    r2.save_day(checkpoint,records)
        result=summarize(records)
        result.update(date=day,wall_seconds=active_monotonic()-start,
            stock_cpu_seconds=sum(r['cpu_seconds'] for r in records))
        write(args.root/'days'/f'{day}.json',result)
        for row in records:
            row['w4']['forensic']['cancellation_samples']={}
            row['w4']['queue_samples']=[]
        r2.save_day(output,records)
        all_records.extend(records)
        r2.remove_day(HOT/day,paths,args.root)
        print(json.dumps(dict(event='r3_day_complete',date=day,stocks=len(records),seconds=result['wall_seconds'])),flush=True)
    write(args.root/'summary.json',dict(summarize(all_records),identity=identity,identity_sha256=r2.IDENTITY))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--dates',nargs='+',choices=DATES,default=DATES)
    parser.add_argument('--version',choices=('sse-native-resting-v1','sse-native-resting-v2'),default='sse-native-resting-v2')
    parser.add_argument('--queue-semantics-confirmed',action='store_true')
    parser.add_argument('--pilot',type=int,default=0)
    main(parser.parse_args())
