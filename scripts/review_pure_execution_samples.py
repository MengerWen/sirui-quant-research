"""Read-only, bounded pure-execution diagnostics on wenjie's certified v6 input."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import replace
import multiprocessing
import json
import os
from pathlib import Path
import subprocess
import time
import threading
import traceback
from unittest.mock import patch

import run_sse_visible_substitution_acceptance as prior
from algobench.audits.server_inputs import sha, write
from algobench.audits.visible_factors import read_receipt, save_receipt

common = prior.common
REFERENCE = Path('/home/wenjie/hdd-store/outputs/sirui/open5m-queue-f16-dm-20261021/market/full.json.gz')
MEMBERS = ('f40_iceberg_c', 'f13_refresh_c', 'f33_bbofollow_c',
    'f42_bq_own_targetrepair_c', 'f42_bq_opp_targetrepair_c',
    'f16_priorityworse_c', 'f16_queueimp_same_c', 'f36_escalate_c',
    'f42_bq_own_c', 'f45_spread_wid_c', 'f47_voljump_c')
EXPECTED = {}
OUTPUT = None
DIAGNOSTIC_SHA = None
COMPATIBLE_DIAGNOSTIC_SHA = 'a428432388d4a49ac00649536ae899d2be559296cff1f377143f426215fb95c0'
RESUME_TARGET_SHA = '3392022ec4651d799671115f4d1339366a24ebc47d3c1b66a3ebe92e252c8252'


def inspect(output):
    import numpy as np
    import pandas as pd
    from algobench.audits.server_inputs import OLD
    started = time.perf_counter()
    certified = read_receipt(Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'))
    if certified['status'] != 'passed':
        raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_NOT_PASSED')
    manifests = {}
    for table in ('order', 'trade', 'cancel'):
        path = OLD/'szse-input'/(table+'-complete.json')
        if sha(path) != certified['sources'][table]['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_MANIFEST_HASH_MISMATCH: '+str(path))
        manifests[table] = json.loads(path.read_text())
    items = [item for manifest in manifests.values() for item in manifest['files']]
    def verify(item):
        if sha(item['path']) != item['sha256']:
            raise ValueError('STOP_CERTIFIED_CACHE_SHARD_HASH_MISMATCH: '+item['path'])
        return dict(path=item['path'], sha256=item['sha256'], bytes=Path(item['path']).stat().st_size)
    with ThreadPoolExecutor(max_workers=16) as pool:
        checked = list(pool.map(verify, items))
    reference = prior.read_acceptance_receipt(REFERENCE)
    columns = reference['identity']['columns']
    rows = [r for r in reference['records'] if r['status']=='completed' and r['code']!='000725']
    values = {v: np.array([r['values'][v] for r in rows], float) for v in ('native','px','act')}
    codes = np.array([r['code'] for r in rows])
    reasons = {code:['fixed'] for code in ('000001','300750','002407','300577')}
    ranks = []
    for member in MEMBERS:
        for side in ('buy','sell'):
            column = next(c for c in columns if c.startswith(member+'__side_'+side+'__'))
            j = columns.index(column)
            native, public = values['native'][:,j], values['px'][:,j]
            finite = np.isfinite(native) & np.isfinite(public)
            scale = np.median(np.abs(native[finite]))
            if not scale:
                positive = np.abs(native[finite & (native!=0)])
                scale = np.median(positive) if len(positive) else 1.
            relative = np.where(finite, np.abs(public-native)/np.maximum(np.abs(native),scale), -1.)
            order = np.lexsort((codes,-relative))
            candidates = [dict(code=str(codes[k]),relative=float(relative[k])) for k in order[:20]]
            code = candidates[0]['code']
            reasons.setdefault(code,[]).append(column+': maximum relative difference')
            ranks.append(dict(column=column,candidates=candidates))
    activity = pd.read_csv(common.ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str}).set_index('code').N
    for member in ('f40_iceberg_c','f45_spread_wid_c','f47_voljump_c'):
        js = [columns.index(c) for c in columns if c.startswith(member+'__side_')]
        diffs = []
        for j in js:
            native, public = values['native'][:,j],values['px'][:,j]
            scale = np.nanmedian(np.abs(native))
            if not scale:
                positive = np.abs(native[np.isfinite(native)&(native!=0)])
                scale = np.median(positive) if len(positive) else 1.
            diffs.append(np.abs(public-native)/np.maximum(np.abs(native),scale))
        diff = np.nanmean(diffs,axis=0)
        n = activity.reindex(codes).to_numpy(float)
        eligible = np.isfinite(diff)&np.isfinite(n)&(n>=np.nanquantile(n,.75))&~np.isin(codes,list(reasons))
        center = np.nanmedian(diff[eligible])
        k = min(np.flatnonzero(eligible),key=lambda k:(abs(diff[k]-center),str(codes[k])))
        reasons[str(codes[k])] = [member+': activity >= market P75; nearest median difference among eligible stocks']
    selected = [dict(code=code,reasons=why,orders=int(activity.loc[code])) for code,why in sorted(reasons.items())]
    result = dict(reference=str(REFERENCE),reference_sha256=sha(REFERENCE),columns=columns,
        selected=selected,replacement_ranks=ranks,certified_shards=checked,
        fields={k:v.get('fields') for k,v in manifests.items()},
        inspection_seconds=time.perf_counter()-started,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    write(output/'selection.json',result)
    print(json.dumps(dict(selected=selected,shards=len(checked),bytes=sum(r['bytes'] for r in checked)),ensure_ascii=False),flush=True)


def review_stock(code):
    import numpy as np
    from types import SimpleNamespace
    import algobench.formal_engine as engine
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.event_windows import canonicalize_event_block,split_event_windows
    from algobench.sse_visible_input import substitute_public_input
    from _pure_execution_evidence import (Observer,BookFacts,summarize_stock,retreat_review,
        passivity_review,queue_review)
    from summarize_sse_substitution_acceptance_r2 import exact_equal
    start,cpu = time.perf_counter(),time.process_time()
    try:
        raw,events,plan,facts,baselines = prior.source.stock_inputs(code)
        prior.validate_stock_day(raw,events,plan,prior.source.REPLAY,common.DAY)
        windows = split_event_windows(canonicalize_event_block(events,window_spec=common.WINDOW))
        replay = build_formal_event_replay(windows,mode='fused',replay_options=prior.source.REPLAY,replay_plan=plan)
        public = {v:substitute_public_input(events,replay,facts,variant=v) for v in ('px','act')}
        native_dm,public_dm,depth = common.depth_projection(events,facts,plan)
        observers,captures,vectors,timings,checks = {},{},{},{},[]
        market_ids = set(raw[0].loc[raw[0].ord_type.ne('L'),'order_id']) & set(facts.index[(facts.initial_quantity>0)&~facts.has_add])
        for variant in ('native','px','act'):
            observer = Observer(facts,variant)
            observer.native_market_ids = market_ids
            observer.native_types = raw[0].set_index('order_id').ord_type
            observer.full_lifecycle = replay.lifecycle if variant=='native' else public[variant].lifecycle
            with ExitStack() as stack:
                stack.enter_context(observer.activate())
                if variant=='native':
                    stack.enter_context(patch.object(engine,'build_formal_event_replay',lambda *a,**k:replay))
                values,capture,timing = common.evaluate(events if variant=='native' else public[variant].events,
                    baselines,plan if variant=='native' else None,
                    factor_input=None if variant=='native' else public[variant])
            vectors[variant] = common.aligned_values({**values,**(native_dm if variant=='native' else public_dm)}).tolist()
            equal = exact_equal(vectors[variant],EXPECTED[code]['values'][variant])
            checks.append(dict(variant=variant,columns=len(equal),bitwise_equal=bool(equal.all()),
                mismatches=[column for column,same in zip(common.COLUMNS,equal) if not same]))
            if not equal.all():
                raise AssertionError('DIAGNOSTIC_VECTOR_MISMATCH: '+code+'/'+variant+' '+str(checks[-1]))
            observers[variant],captures[variant],timings[variant] = observer,capture,timing
        book = BookFacts(raw,events,plan,facts,replay)
        summary = summarize_stock(code,book,captures,observers,vectors)
        retreat_review(summary,book,captures,observers)
        passivity_review(summary,book,captures,observers)
        queue_review(summary,book)
        summary['market_hypothesis'] = observers['px'].market_hypothesis(captures['px'])
        summary.update(status='completed',checks=checks,timings=timings,depth=depth,
            native_market_pure_orders=len(market_ids),offline_batches={v:o.offline_batches for v,o in observers.items()},
            potential_market=[dict(signature=k,orders=len(v),types=observers['px'].native_types.reindex(list(v)).value_counts().to_dict())
                for k,v in observers['px'].potential_market.items()],f40_market_hypothesis=observers['px'].f40_market_hypothesis)
    except prior.UnavailableStockDay as error:
        summary = dict(code=code,status='unavailable',reason=str(error),evidence=error.evidence)
    except Exception as error:
        summary = dict(code=code,status='error',reason=str(error),traceback=traceback.format_exc(),
            checks=locals().get('checks',[]),timings=locals().get('timings',{}))
    summary.update(wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
    summary['diagnostic_sha256'] = DIAGNOSTIC_SHA
    save_receipt(OUTPUT/'stocks'/(code+'.json.gz'),summary)
    if summary['status']=='error':
        revision = subprocess.check_output(['git','rev-parse','--short','HEAD'],text=True).strip()
        save_receipt(OUTPUT/'errors'/(code+'-'+revision+'.json.gz'),summary)
    print(json.dumps(dict(code=code,status=summary['status'],wall_seconds=summary['wall_seconds'],
        reason=summary.get('reason')),ensure_ascii=False),flush=True)
    return dict(code=code,status=summary['status'],wall_seconds=summary['wall_seconds'])


def select_trade_active(selection,reference,output):
    import numpy as np
    import pandas as pd
    trade = common.TABLES['trade']
    stamps = pd.to_datetime(trade.data_time,format='mixed')
    inside = stamps.ge(common.DAY+' 09:30:00')&stamps.lt(common.DAY+' 09:35:00')
    trades = trade.loc[inside,['code','qty','price']]
    activity = trades.groupby('code',sort=False).agg(trade_count=('qty','size'),trade_quantity=('qty','sum'))
    rows = [r for r in reference['records'] if r['status']=='completed' and r['code']!='000725']
    codes = np.array([r['code'] for r in rows])
    count = activity.trade_count.reindex(codes).fillna(0).to_numpy(float)
    threshold = float(np.quantile(count,.75))
    reasons = {row['code']:row['reasons'] for row in selection['selected']
        if not any('activity >=' in reason or 'trade activity >=' in reason for reason in row['reasons'])}
    columns = selection['columns']
    values = {v:np.array([r['values'][v] for r in rows],float) for v in ('native','px')}
    for member in ('f40_iceberg_c','f45_spread_wid_c','f47_voljump_c'):
        differences = []
        for j,c in enumerate(columns):
            if not c.startswith(member+'__side_'):
                continue
            native,public = values['native'][:,j],values['px'][:,j]
            scale = np.nanmedian(np.abs(native))
            positive = abs(native[np.isfinite(native)&(native!=0)])
            if not scale:
                scale = np.median(positive) if len(positive) else 1.
            differences.append(abs(public-native)/np.maximum(abs(native),scale))
        difference = np.nanmean(differences,axis=0)
        eligible = np.isfinite(difference)&(count>=threshold)&~np.isin(codes,list(reasons))
        center = float(np.median(difference[eligible]))
        chosen = min(np.flatnonzero(eligible),key=lambda k:(abs(difference[k]-center),str(codes[k])))
        reasons[str(codes[chosen])] = [member+': trade activity >= market P75; nearest median difference among eligible stocks']
    n = pd.read_csv(common.ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv',dtype={'code':str}).set_index('code').N
    selection['selected'] = [dict(code=code,reasons=why,orders=int(n.loc[code]),
        trade_count=int(activity.trade_count.get(code,0)),trade_quantity=float(activity.trade_quantity.get(code,0)))
        for code,why in sorted(reasons.items())]
    selection['trade_activity'] = dict(window='[09:30:00,09:35:00)',metric='certified execution row count',
        market_p75=threshold,reference_stocks=len(codes))
    activity.to_csv(output/'trade-activity.csv')
    write(output/'selection.json',selection)
    return [r['code'] for r in selection['selected']]


def run_review(args):
    global OUTPUT,EXPECTED,DIAGNOSTIC_SHA
    started,cpu = time.perf_counter(),time.process_time()
    selection = json.loads((args.output/'selection.json').read_text())
    if sha(REFERENCE)!=selection['reference_sha256']:
        raise ValueError('reference header identity changed')
    reference = prior.read_acceptance_receipt(REFERENCE)
    EXPECTED = {r['code']:r for r in reference['records'] if r['status']=='completed'}
    codes = args.codes or [r['code'] for r in selection['selected']]
    if '000725' in codes or not set(codes).issubset({r['code'] for r in selection['selected']}):
        raise ValueError('stock scope differs from saved selection')
    print('Preparing certified inputs and complete channel closure evidence',flush=True)
    identity = common.prepare()
    if not args.codes:
        codes = select_trade_active(selection,reference,args.output)
    common.ENGINE.config = replace(common.ENGINE.config,replay_options=prior.source.REPLAY)
    if prior.source.REPLAY.version!='szse-matching-episodes-v6':
        raise ValueError('fixed v6 replay is required')
    identity.update(replay=prior.source.REPLAY.metadata(),reference=str(REFERENCE),
        reference_sha256=sha(REFERENCE),codes=codes,raw_queries=0)
    # Global channel closure evidence is already built; retain only sampled rows for fork.
    for table in common.TABLES:
        common.TABLES[table] = common.TABLES[table].loc[common.TABLES[table].code.astype(str).isin(codes)].copy()
        common.INDICES[table] = common.TABLES[table].groupby('code',sort=False).indices
    OUTPUT = args.output
    DIAGNOSTIC_SHA = sha(Path(__file__).with_name('_pure_execution_evidence.py'))
    import ast
    old_source = subprocess.check_output(['git','show','9f060b7d:scripts/_pure_execution_evidence.py'],text=True)
    import hashlib
    if hashlib.sha256(old_source.encode()).hexdigest()!=COMPATIBLE_DIAGNOSTIC_SHA or DIAGNOSTIC_SHA!=RESUME_TARGET_SHA:
        raise ValueError('Resume diagnostic source identity differs from its reviewed pair')
    current_source = Path(__file__).with_name('_pure_execution_evidence.py').read_text()
    def scientific_observer_ast(source):
        tree = ast.parse(source)
        tree.body = [node for node in tree.body if not (isinstance(node,(ast.ClassDef,ast.FunctionDef))
            and node.name in ('BookFacts','summarize_stock'))]
        return ast.dump(tree,include_attributes=False)
    if scientific_observer_ast(old_source)!=scientific_observer_ast(current_source):
        raise ValueError('Resume observer scoring AST differs from the reviewed source')
    write(OUTPUT/'resume-equivalence.json',dict(previous_revision='9f060b7d35de92c0794e6a1fd8c86ac567430116',
        previous_diagnostic_sha256=COMPATIBLE_DIAGNOSTIC_SHA,current_diagnostic_sha256=DIAGNOSTIC_SHA,
        changed_helpers=['BookFacts','summarize_stock'],scoring_observer_ast_equal=True,
        reason='Successful completed receipts traversed all positive-order book stories; nullable BBO conversion would have raised there. Finite quote values, Boolean display flags and integer identity membership retain identical semantics. Missing post-window BBO remains JSON null.'))
    (OUTPUT/'stocks').mkdir(exist_ok=True)
    save_receipt(OUTPUT/'run-identity.json.gz',identity)
    pending = []
    results = []
    for code in codes:
        path = OUTPUT/'stocks'/(code+'.json.gz')
        cached = read_receipt(path) if path.exists() else None
        valid = (cached and cached.get('status')=='completed' and all(c['bitwise_equal'] and c['columns']==352 for c in cached.get('checks',[]))
            and len(cached.get('checks',[]))==3)
        if valid and cached.get('diagnostic_sha256')==COMPATIBLE_DIAGNOSTIC_SHA:
            import math
            stories = cached.get('samples',[])+cached.get('retreat_samples',[])
            valid = all(all(value is not None and math.isfinite(value) for value in row['new_pre_bbo']) for row in stories)
        if valid and cached.get('diagnostic_sha256') in (DIAGNOSTIC_SHA,COMPATIBLE_DIAGNOSTIC_SHA):
            results.append(dict(code=code,status='completed',wall_seconds=cached['wall_seconds'],reused=True))
        else:
            pending.append(code)
    workers = min(16,max(len(pending),1))
    samples,stop = [],threading.Event()
    from run_open5m_queue_decisions import cpu_sample
    def monitor():
        while not stop.is_set():
            samples.append(dict(at=time.perf_counter()-started,cpu_seconds=cpu_sample()['cpu_seconds']))
            stop.wait(2.)
    sampler = threading.Thread(target=monitor,daemon=True)
    sampler.start()
    pool_started = time.perf_counter()
    print('Starting independent stock tasks: '+str(len(pending)),flush=True)
    with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('fork')) as pool:
        futures = {pool.submit(review_stock,code):code for code in sorted(pending,key=lambda c:-max(EXPECTED[c]['timing'][v]['cpu_seconds'] for v in ('native','px','act')))}
        results.extend(future.result() for future in as_completed(futures))
    pool_seconds = time.perf_counter()-pool_started
    stop.set()
    sampler.join(timeout=3.)
    write(OUTPUT/'run-summary.json',dict(stocks=results,workers=workers,
        parent_cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-started,
        pool_seconds=pool_seconds,resource_samples=samples,diagnostic_sha256=DIAGNOSTIC_SHA,
        successful_stock_cpu_seconds=sum(read_receipt(OUTPUT/'stocks'/(r['code']+'.json.gz'))['cpu_seconds'] for r in results)))
    if any(r['status']!='completed' for r in results):
        raise RuntimeError('Review contains unavailable or failed stocks; inspect bounded receipts')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--mode',choices=('inspect','run'),default='inspect')
    parser.add_argument('--codes',nargs='+')
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('Only the wenjie account is authorized')
    args.output.mkdir(parents=True,exist_ok=True)
    if args.mode=='inspect':
        inspect(args.output)
    else:
        run_review(args)


if __name__=='__main__':
    main()
