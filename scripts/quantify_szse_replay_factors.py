"""单日冻结列基线与独立回放版本；仅保留股票日数值和有界诊断。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import replace
from concurrent.futures import ProcessPoolExecutor,as_completed
import gzip
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

import benchmark_visible_g1 as B
from visible_g1_audit_common import prepare
from sse_stage1_common import ROOT,sha
from audit_visible_factor_dependencies import read_receipt,save_receipt,reference_values
from probe_sse_visibility_reuse import DAY,LEGACY,matching_resources
from algobench.formal_f40_execution import f40_execution
from algobench.formal_pair_batch_execution import PairBatchExecution,pair_batch_execution
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from algobench.formal_exactness import frame_exactness_identity
from algobench.szse_replay import ReplayPlan,replay_context,SZSEReplayBook
from szse_factor_reuse import matching_reuse

COLUMNS=()
FROZEN=()
REFERENCE=None
MODE='baseline'
PILOT=False


def column_inventory():
    manifest=ROOT/'因子/algobench/configs/szse_model328_feature_manifest_v1.json'
    features=json.loads(manifest.read_text(encoding='utf-8'))['features']
    frozen=[r['original_column']+(f"__side_{r['direction']}" if r['source'].startswith('cancel_') else '') for r in features]
    static=pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv')
    requested={f'f{i}' for i in range(87,97)}|{'f129','f130','f135'}
    extra=static.loc[static.logical_factor.str.split('_').str[0].isin(requested),'column'].tolist()
    return tuple(dict.fromkeys(frozen+extra)),tuple(frozen),dict(path=str(manifest),sha256=sha(manifest))


def mismatch(values,reference):
    a,b=np.asarray(values,float),np.asarray(reference,float)
    finite=np.isfinite(a)&np.isfinite(b)
    good=(np.isnan(a)&np.isnan(b))|(finite&np.isclose(a,b,rtol=1e-10,atol=1e-12))
    frozen=np.asarray([c in FROZEN for c in COLUMNS])
    return dict(passed=bool(good[frozen].all()),missing_changes=int(np.count_nonzero(np.isfinite(a)!=np.isfinite(b))),
        columns=[c for c,ok in zip(COLUMNS,good) if not ok],
        max_absolute_error=float(np.max(np.abs(a[finite]-b[finite]))) if finite.any() else None)


def worker(code):
    from algobench import depth_match_panel
    from algobench.depth_match_factors import aggregate_depth_match
    start,cpu=time.perf_counter(),time.process_time()
    raw=[B.TABLES[t].iloc[B.INDICES[t].get(code,[])] for t in ('order','trade','cancel')]
    events=B.events_from_tables(*raw,B.CONFIG,continuous_only=False,passthrough_vendor_side=True)
    parity=None
    if PILOT and MODE=='baseline':
        from algobench.event_windows import canonicalize_event_block,split_event_windows
        from algobench.event_prestate import build_event_prestate,EVENT_PRESTATE_COLUMNS
        from algobench.event_prestate_accel import build_event_prestate_accelerated
        windows=split_event_windows(canonicalize_event_block(events,window_spec=B.ENGINE.config.window_spec))
        replay_events=windows.canonical_block.frame.iloc[windows.canonical_block.replay_positions]
        accelerated=build_event_prestate_accelerated(windows,replay_events,top_n=5,trade_lookback_ms=1000,
            event_prestate_columns=EVENT_PRESTATE_COLUMNS,emitted_event_legs=('order','trade_bid','trade_ask','cancel'))
        if accelerated is None:raise ValueError('pilot cannot certify the original accelerator')
        py=build_event_prestate(windows,accelerated=False,
            _replay_book=SZSEReplayBook(ReplayPlan.from_tables(*raw,day=DAY),fix_a=False,fix_c=False,validate=False))
        try:
            pd.testing.assert_frame_equal(accelerated,py,check_exact=True)
        except AssertionError:
            differences=[c for c in accelerated if not accelerated[c].equals(py[c])]
            raise ValueError(f'original accelerator parity failed: code={code}, columns={differences}') from None
        parity=dict(passed=True,rows=len(py),identity=frame_exactness_identity(py))
        del py,accelerated
    begin=time.perf_counter()
    baselines=B.load_hist_baseline_bundle(B.ENGINE.config.output_root,date=DAY,code=code,
        window_spec=B.ENGINE.config.window_spec,required_kinds=B.ENGINE.historical_baseline_kinds)
    baseline_seconds=time.perf_counter()-begin
    phase=compute_cancel_phase_directions_stock_day(events,day=DAY,code=code)
    cancellation={name+f'__side_{side}':value for side in ('buy','sell')
                  for name,value in phase[side][0].items() if name.startswith('cph')}
    plan=ReplayPlan.from_tables(*raw,day=DAY) if MODE!='baseline' else None
    variants=[('original',None)] if MODE=='baseline' else [
        ('A',(True,False,False)),('AC',(True,True,False)),
        ('ACB',(True,True,True)),('B',(False,False,True))]
    outputs,phases={},{}
    resources,_=matching_resources(LEGACY/f'orig-{DAY}',code)
    if MODE!='baseline':resources=replace(resources,cache_entries=dict(resources.cache_entries))
    with matching_reuse() as reuse:
        for name,settings in variants:
            begin=time.perf_counter()
            with ExitStack() as stack:
                stack.enter_context(f40_execution(resources))
                stack.enter_context(pair_batch_execution(PairBatchExecution()))
                if settings is not None:
                    stack.enter_context(replay_context(plan,fix_a=settings[0],fix_c=settings[1],post_state=settings[2]))
                result=B.ENGINE.run_stock_day(events,date=DAY,code=code,historical_baselines=baselines)
                values=result.row.iloc[0].to_dict()
                if result.pair_candidates is not None:result.pair_candidates.close()
                depth=aggregate_depth_match(depth_match_panel.project_depth_match_events(events))
                if isinstance(depth,tuple):depth=depth[0]
                values.update(depth)
            values.update(cancellation)
            absent=set(COLUMNS)-set(values)
            if absent:raise ValueError('factor output inventory missing: '+str(sorted(absent)))
            outputs[name]=[float(values[c]) for c in COLUMNS]
            phases[name]=dict(wall_seconds=time.perf_counter()-begin,engine_phases=dict(result.phase_seconds))
            print(json.dumps(dict(code=code,variant=name,seconds=phases[name]['wall_seconds'])),flush=True)
    comparison=mismatch(outputs['original'],REFERENCE.loc[code,list(COLUMNS)].to_numpy(float)) if MODE=='baseline' else None
    return dict(code=code,values=outputs,baseline_comparison=comparison,phases=phases,
        f40_reuse=dict(reuse),
        replay_plan_checks={k:plan.diagnostics.get(k,0) for k in (
            'resting_market_price_inference_mismatches','terminal_incomplete',
            'cutoff_unpublished_quantity')} if plan is not None else {},
        original_accelerator_parity=parity,baseline_load_seconds=baseline_seconds,
        wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)


def main():
    global COLUMNS,FROZEN,REFERENCE,MODE,PILOT
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('baseline','impact'),required=True)
    p.add_argument('--scope',choices=('pilot','full'),required=True)
    p.add_argument('--validation',type=Path,required=True)
    p.add_argument('--baseline',type=Path)
    p.add_argument('--pilot',type=Path)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();MODE=a.mode;PILOT=a.scope=='pilot'
    validation=read_receipt(a.validation)
    if validation['mode']!='full':raise ValueError('factor work requires completed full replay validation')
    if MODE=='impact':
        if not a.baseline:raise ValueError('impact requires complete baseline receipt')
        base=read_receipt(a.baseline)
        if base['scope']!='full' or not base['baseline_passed']:
            raise ValueError('baseline mismatch stop condition; factor impact cannot run')
    COLUMNS,FROZEN,mapping=column_inventory()
    REFERENCE,sources=reference_values(COLUMNS)
    codes=[r['code'] for r in validation['records'] if r['code'] in REFERENCE.index and r['status']=='complete']
    if a.scope=='pilot':
        continuity=read_receipt(a.validation.parent/'continuity-full.json.gz')
        codes=[c for c in continuity['activity_sample'] if c in codes]
    identity=prepare(None,price_reference=Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/price-reference.json'),
        sample=Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'),
        runtime_cache=Path('/tmp/wenjie-sse-sequence-audit-deps/runtime_cache.json'))
    identity.update(mapping=mapping,reference_sources=sources)
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.depth_match_panel import prepare_depth_match_kernels
    prepare_event_prestate_kernel();prepare_depth_match_kernels()
    prior=[]
    if a.scope=='full' and a.pilot:
        pilot=read_receipt(a.pilot)
        if pilot['mode']!=MODE or pilot['columns']!=list(COLUMNS) or pilot['identity']['sources']!=identity['sources']:
            raise ValueError('pilot scientific identity differs')
        for part in pilot['parts']:
            if sha(part['path'])!=part['sha256']:raise ValueError('pilot shard checksum differs')
            prior.extend(read_receipt(Path(part['path']))['records'])
    prior_codes={r['code'] for r in prior}
    remaining=[c for c in codes if c not in prior_codes]
    started=time.perf_counter();records=list(prior);parts=[]
    shard_size=128
    def publish(rows,index):
        path=a.output.parent/(a.output.name.removesuffix('.json.gz')+f'-part-{index:03}.json.gz')
        save_receipt(path,dict(records=rows,columns=COLUMNS))
        parts.append(dict(path=str(path),sha256=sha(path),stocks=len(rows)))
    if prior:publish(prior,0)
    errors=[]
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        batch=[]
        futures={pool.submit(worker,code):code for code in remaining}
        for future in as_completed(futures):
            try:result=future.result()
            except Exception as error:
                errors.append(dict(code=futures[future],error_type=type(error).__name__,error=str(error)[:1000]))
                print(json.dumps(dict(stock_error=errors[-1])),flush=True)
                continue
            records.append(result);batch.append(result)
            if len(batch)>=shard_size:publish(batch,len(parts));batch=[]
        if batch:publish(batch,len(parts))
    elapsed=time.perf_counter()-started
    failures=[dict(code=r['code'],**r['baseline_comparison']) for r in records
              if r['baseline_comparison'] is not None and not r['baseline_comparison']['passed']]
    result=dict(schema='szse-replay-factor-impact-v1',date=DAY,mode=MODE,scope=a.scope,
        columns=COLUMNS,frozen_columns=FROZEN,stocks=len(records),parts=parts,
        baseline_passed=not failures and not errors if MODE=='baseline' else None,baseline_failures=failures,
        errors=errors,complete=not errors,
        identity=identity,code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        compute_seconds=elapsed,worker_cpu_seconds=sum(r['cpu_seconds'] for r in records if r['code'] not in prior_codes),
        reused_stock_days=len(prior),computed_stock_days=len(remaining),
        baseline_receipt=str(a.baseline) if a.baseline else None,new_queries=0)
    save_receipt(a.output,result)
    print(json.dumps(dict(stocks=len(records),baseline_passed=result['baseline_passed'],failures=len(failures),seconds=elapsed)),flush=True)
    if errors:raise RuntimeError('stock computations failed; successful stock-day shards retained')


if __name__=='__main__':main()
