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

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
import algobench.audits.visible_g1 as B
from visible_g1_audit_common import prepare
from algobench.audits.server_inputs import ROOT, sha
from algobench.audits.visible_factors import read_receipt, save_receipt, reference_values
from algobench.audits.visibility_reuse import DAY, LEGACY, matching_resources
from algobench.formal_f40_execution import f40_execution
from algobench.formal_pair_batch_execution import PairBatchExecution,pair_batch_execution
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from algobench.formal_exactness import frame_exactness_identity
from algobench.szse_replay import ReplayPlan,replay_context,SZSEReplayBook,TEMPORAL_STATE_CONTRACT,original_accelerator_frame
from szse_factor_reuse import matching_reuse
from retire_szse_replay_checkpoints import read_checkpoint

COLUMNS=()
FROZEN=()
REFERENCE=None
MODE='baseline'
PILOT=False
VARIANTS=('A','AC','ACB','B')
CHECKPOINT_ROOT=None
RUN_IDENTITY=None
PAIR_SETTINGS=PairBatchExecution()
INPUT_STATUS={}


def merge_stock_records(records):
    """合并同身份股票日的已验收组合，重叠组合必须逐值相同。"""
    merged={}
    for row in records:
        code=row['code']
        if code not in merged:
            merged[code]={**row,'values':dict(row['values']),'phases':dict(row['phases'])}
            continue
        prior=merged[code]
        for key in ('replay_plan_checks','baseline_comparison'):
            if prior.get(key)!=row.get(key):raise ValueError('resume stock identity differs: '+key)
        certificate=prior.get('original_accelerator_parity') or row.get('original_accelerator_parity')
        if prior.get('original_accelerator_parity') is not None and row.get('original_accelerator_parity') is not None and prior['original_accelerator_parity']!=row['original_accelerator_parity']:
            raise ValueError('resume stock identity differs: original_accelerator_parity')
        if certificate is not None:prior['original_accelerator_parity']=certificate
        prior_names=set(prior['values']);added=False
        for name,values in row['values'].items():
            if name in prior['values']:
                if not np.array_equal(np.asarray(prior['values'][name],float),np.asarray(values,float),equal_nan=True):
                    raise ValueError('overlapping resume values differ')
            else:
                prior['values'][name]=values;prior['phases'][name]=row['phases'][name];added=True
        if added:
            if row.get('metrics_include_prior') and prior_names<=set(row['values']) and all(
                prior['phases'][name]==row['phases'][name] for name in prior_names):
                merged[code]={**row,'values':dict(row['values']),'phases':dict(row['phases'])}
                if certificate is not None:merged[code]['original_accelerator_parity']=certificate
                expected={**prior.get('prior_temporal_values',{}),**row.get('prior_temporal_values',{})}
                merged[code]['prior_temporal_values']={name:value for name,value in expected.items() if name not in row['values']}
                continue
            for key in ('cpu_seconds','wall_seconds'):
                prior[key]=prior.get(key,0)+row.get(key,0)
            for key,value in row.get('f40_reuse',{}).items():
                block=prior.setdefault('f40_reuse',{})
                block[key]=max(block.get(key,0),value) if key in ('retained_bytes','max_bytes') else block.get(key,0)+value
    return merged


def contract_prior(row, *, temporal_contract_matches):
    """按时间状态合同选择可以直接复用的组合。"""
    output={**row,'values':dict(row['values']),'phases':dict(row['phases'])}
    if not temporal_contract_matches:
        expected=dict(row.get('prior_temporal_values',{}))
        for name in ('ACB','B'):
            if name in output['values']:
                expected[name]=output['values'].pop(name);output['phases'].pop(name,None)
        output['prior_temporal_values']=expected
    return output


def temporal_compatibility(outputs, prior):
    """250ms终点改用事件后状态时，其余列仍须保持同值。"""
    protected=np.asarray([not column.startswith(('f121_','f122_')) for column in COLUMNS])
    checks={}
    for name,expected in (prior or {}).get('prior_temporal_values',{}).items():
        if name not in outputs:continue
        old,new=np.asarray(expected,float),np.asarray(outputs[name],float)
        equal=(np.isnan(old)&np.isnan(new))|np.isclose(old,new,rtol=1e-10,atol=1e-12,equal_nan=True)
        unexpected=[column for column,ok,keep in zip(COLUMNS,equal,protected) if keep and not ok]
        if unexpected:raise ValueError('temporal state contract changed other columns: '+str(unexpected))
        checks[name]=dict(passed=True,protected_columns=int(protected.sum()),unexpected_columns=unexpected)
    return checks


def reusable_parts(candidates, complete_codes, variants):
    """直接引用已经签收的完整股票日分片，避免重写大块重复结果。"""
    parts=[];covered=set()
    for part,rows in candidates:
        codes={row['code'] for row in rows}
        if codes<=complete_codes and not codes&covered and all(set(variants)<=set(row['values']) for row in rows):
            parts.append(dict(part));covered.update(codes)
    return parts,covered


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


def worker(code, prior=None):
    from algobench import depth_match_panel
    from algobench.depth_match_factors import aggregate_depth_match
    start,cpu=time.perf_counter(),time.process_time()
    raw=[B.TABLES[t].iloc[B.INDICES[t].get(code,[])] for t in ('order','trade','cancel')]
    events=B.events_from_tables(*raw,B.CONFIG,continuous_only=False,passthrough_vendor_side=True)
    if not any(len(frame) for frame in raw):
        empty=events
        result=B.ENGINE.empty_stock_day_result(code=code,date=DAY)
        values=result.row.iloc[0].to_dict()
        if result.pair_candidates is not None:result.pair_candidates.close()
        phase=compute_cancel_phase_directions_stock_day(empty,day=DAY,code=code)
        for side in ('buy','sell'):
            values.update({name+f'__side_{side}':value for name,value in phase[side][0].items() if name.startswith('cph')})
        depth=aggregate_depth_match(depth_match_panel.project_depth_match_events(empty))
        values.update(depth[0] if isinstance(depth,tuple) else depth)
        outputs={name:[float(values[c]) for c in COLUMNS] for name in VARIANTS}
        return dict(code=code,values=outputs,empty_input=True,quality_status='no_cached_events',
            temporal_compatibility=temporal_compatibility(outputs,prior),metrics_include_prior=False,
            baseline_comparison=mismatch(outputs['original'],REFERENCE.loc[code,list(COLUMNS)].to_numpy(float)) if MODE=='baseline' else None,
            phases={name:dict(wall_seconds=0.,engine_phases={}) for name in VARIANTS},f40_reuse={},
            replay_plan_checks={k:0 for k in ('resting_market_price_inference_mismatches','terminal_incomplete','cutoff_unpublished_quantity')} if MODE=='impact' else {},
            original_accelerator_parity=None,baseline_load_seconds=0.,
            wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
    parity=(prior or {}).get('original_accelerator_parity')
    if PILOT and MODE=='baseline':
        from algobench.event_windows import canonicalize_event_block,split_event_windows
        from algobench.event_prestate import build_event_prestate,EVENT_PRESTATE_COLUMNS
        windows=split_event_windows(canonicalize_event_block(events,window_spec=B.ENGINE.config.window_spec))
        py=build_event_prestate(windows,accelerated=False,
            _replay_book=SZSEReplayBook(ReplayPlan.from_tables(*raw,day=DAY),fix_a=False,fix_c=False,validate=False))
        accelerated,parity=original_accelerator_frame(windows,py)
        parity['identity']=frame_exactness_identity(py)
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
    variants=[(name,settings) for name,settings in variants if name in VARIANTS]
    outputs=dict(prior['values']) if prior is not None else {}
    phases=dict(prior['phases']) if prior is not None else {}
    resources,_=matching_resources(LEGACY/f'orig-{DAY}',code)
    if MODE!='baseline':resources=replace(resources,cache_entries=dict(resources.cache_entries))
    prior_reuse=(prior or {}).get('f40_reuse',{})
    def reuse_summary(stats):return {key:max(prior_reuse.get(key,0),value) if key in ('retained_bytes','max_bytes')
        else prior_reuse.get(key,0)+value for key,value in stats.items()}
    with matching_reuse() as reuse:
        for name,settings in variants:
            if name in outputs:continue
            begin=time.perf_counter()
            with ExitStack() as stack:
                stack.enter_context(f40_execution(resources))
                stack.enter_context(pair_batch_execution(PAIR_SETTINGS))
                replay_books=[]
                if settings is not None:
                    replay_books=stack.enter_context(replay_context(plan,fix_a=settings[0],fix_c=settings[1],post_state=settings[2],
                        certify_original=name=='B'))
                result=B.ENGINE.run_stock_day(events,date=DAY,code=code,historical_baselines=baselines)
                values=result.row.iloc[0].to_dict()
                if result.pair_candidates is not None:result.pair_candidates.close()
                depth=aggregate_depth_match(depth_match_panel.project_depth_match_events(events))
                if isinstance(depth,tuple):depth=depth[0]
                values.update(depth)
                if name=='B':
                    certificates=[book.original_accelerator_parity for book in replay_books if hasattr(book,'original_accelerator_parity')]
                    if certificates:parity=dict(passed=all(c['passed'] for c in certificates),
                        rows=sum(c['rows'] for c in certificates),column_count=max(c['column_count'] for c in certificates))
            values.update(cancellation)
            absent=set(COLUMNS)-set(values)
            if absent:raise ValueError('factor output inventory missing: '+str(sorted(absent)))
            outputs[name]=[float(values[c]) for c in COLUMNS]
            phases[name]=dict(wall_seconds=time.perf_counter()-begin,engine_phases=dict(result.phase_seconds))
            print(json.dumps(dict(code=code,variant=name,seconds=phases[name]['wall_seconds'])),flush=True)
            if CHECKPOINT_ROOT is not None:
                save_receipt(CHECKPOINT_ROOT/f'{code}.json.gz',dict(mode=MODE,columns=COLUMNS,identity=RUN_IDENTITY,
                    temporal_state_contract=TEMPORAL_STATE_CONTRACT,
                    record=dict(code=code,values=outputs,phases=phases,baseline_comparison=None,
                        metrics_include_prior=prior is not None,temporal_compatibility=temporal_compatibility(outputs,prior),
                        prior_temporal_values={key:value for key,value in (prior or {}).get('prior_temporal_values',{}).items() if key not in outputs},
                        original_accelerator_parity=parity,f40_reuse=reuse_summary(reuse),
                        replay_plan_checks={k:plan.diagnostics.get(k,0) for k in (
                            'resting_market_price_inference_mismatches','terminal_incomplete','cutoff_unpublished_quantity')},
                        cpu_seconds=time.process_time()-cpu+(prior or {}).get('cpu_seconds',0),
                        wall_seconds=time.perf_counter()-start+(prior or {}).get('wall_seconds',0))))
    comparison=mismatch(outputs['original'],REFERENCE.loc[code,list(COLUMNS)].to_numpy(float)) if MODE=='baseline' else None
    return dict(code=code,values=outputs,baseline_comparison=comparison,phases=phases,
        quality_status=INPUT_STATUS.get(code,'complete'),
        metrics_include_prior=prior is not None,temporal_compatibility=temporal_compatibility(outputs,prior),
        prior_temporal_values={key:value for key,value in (prior or {}).get('prior_temporal_values',{}).items() if key not in outputs},
        f40_reuse=reuse_summary(reuse),
        replay_plan_checks={k:plan.diagnostics.get(k,0) for k in (
            'resting_market_price_inference_mismatches','terminal_incomplete',
            'cutoff_unpublished_quantity')} if plan is not None else {},
        original_accelerator_parity=parity,baseline_load_seconds=baseline_seconds,
        wall_seconds=time.perf_counter()-start+(prior or {}).get('wall_seconds',0),
        cpu_seconds=time.process_time()-cpu+(prior or {}).get('cpu_seconds',0),
        attempt_cpu_seconds=time.process_time()-cpu)


def main():
    global COLUMNS,FROZEN,REFERENCE,MODE,PILOT,VARIANTS,CHECKPOINT_ROOT,RUN_IDENTITY,PAIR_SETTINGS,INPUT_STATUS
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('baseline','impact'),required=True)
    p.add_argument('--scope',choices=('pilot','full'),required=True)
    p.add_argument('--validation',type=Path,required=True)
    p.add_argument('--baseline',type=Path)
    p.add_argument('--pilot',type=Path,action='append',help='可重复指定同身份股票日收据，按组合续跑')
    p.add_argument('--checkpoint',type=Path,action='append',help='已签收的pilot股票日组合检查点')
    p.add_argument('--select-code',action='append',help='仅pilot可限定既有样本内的股票')
    p.add_argument('--include-reference-gaps',action='store_true',help='pilot额外覆盖已知引用缺口边界股票')
    p.add_argument('--variants',nargs='+',choices=('A','AC','ACB','B'),help='impact组合子集，用于有界续跑')
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();MODE=a.mode;PILOT=a.scope=='pilot'
    checkpoints=[read_checkpoint(path) for path in a.checkpoint or []]
    if a.variants and MODE!='impact':raise ValueError('variant selection requires impact')
    VARIANTS=('original',) if MODE=='baseline' else tuple(a.variants or ('A','AC','ACB','B'))
    validation=read_receipt(a.validation)
    if validation['mode']!='full':raise ValueError('factor work requires completed full replay validation')
    if MODE=='impact':
        if not a.baseline:raise ValueError('impact requires complete baseline receipt')
        base=read_receipt(a.baseline)
        if base['scope']!='full' or not base['baseline_passed']:
            raise ValueError('baseline mismatch stop condition; factor impact cannot run')
    COLUMNS,FROZEN,mapping=column_inventory()
    REFERENCE,sources=reference_values(COLUMNS,primary_universe=True)
    source_status={r['code']:r['status'] for r in validation['records']}
    INPUT_STATUS=source_status
    codes=sorted(REFERENCE.index)
    reference_scope=dict(primary_stocks=len(REFERENCE),cached_stocks_in_primary=sum(c in source_status for c in REFERENCE.index),
        no_cached_events=[code for code in REFERENCE.index if code not in source_status],
        known_reference_gaps=[dict(code=code,finite_frozen_values=int(np.isfinite(REFERENCE.loc[code,list(FROZEN)].to_numpy(float)).sum()))
            for code in REFERENCE.index if source_status.get(code)=='known_reference_gap'])
    if a.scope=='pilot':
        continuity=read_receipt(a.validation.parent/'continuity-full.json.gz')
        codes=[c for c in continuity['activity_sample'] if c in codes]
    if a.include_reference_gaps:
        if not PILOT or MODE!='impact':raise ValueError('reference-gap boundary cases require impact pilot')
        codes+=sorted({r['code'] for r in reference_scope['known_reference_gaps']}-set(codes))
    if a.select_code:
        if not PILOT or not set(a.select_code)<=set(codes):raise ValueError('selected code is outside the pilot cohort')
        codes=[c for c in codes if c in set(a.select_code)]
    identity=prepare(None,price_reference=Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/price-reference.json'),
        sample=Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-factor-contract-20261016/G0-sample.json.gz'),
        runtime_cache=Path('/tmp/wenjie-sse-sequence-audit-deps/runtime_cache.json'))
    identity.update(mapping=mapping,reference_sources=sources)
    RUN_IDENTITY=identity
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.depth_match_panel import prepare_depth_match_kernels
    prepare_event_prestate_kernel();prepare_depth_match_kernels()
    prior=[];prior_parts=[]
    def verify_prior(value):
        keys=('sources','packages','parameters_sha256','price_reference_sha256','mapping','reference_sources')
        if value['mode']!=MODE or value['columns']!=list(COLUMNS) or any(
            value['identity'][key]!=identity[key] for key in keys):
            raise ValueError('resume scientific identity differs')
    for prior_path in a.pilot or []:
        pilot=read_receipt(prior_path)
        verify_prior(pilot)
        for part in pilot['parts']:
            if sha(part['path'])!=part['sha256']:raise ValueError('pilot shard checksum differs')
            part_rows=[contract_prior(row,temporal_contract_matches=MODE!='impact' or
                pilot.get('temporal_state_contract')==TEMPORAL_STATE_CONTRACT)
                for row in read_receipt(Path(part['path']))['records']]
            prior.extend(part_rows);prior_parts.append((part,part_rows))
    for checkpoint in checkpoints:
        verify_prior(checkpoint)
        prior.append(contract_prior(checkpoint['record'],temporal_contract_matches=MODE!='impact' or
            checkpoint.get('temporal_state_contract')==TEMPORAL_STATE_CONTRACT))
    previous=merge_stock_records(prior)
    if set(previous)-set(codes):raise ValueError('resume contains stocks outside requested cohort')
    prior_codes={code for code,row in previous.items() if set(VARIANTS)<=set(row['values'])}
    remaining=[c for c in codes if c not in prior_codes]
    if PILOT and len(remaining)==1:
        PAIR_SETTINGS=PairBatchExecution(3,'/tmp/wenjie-szse-replay-pair-20261017.lock')
    started=time.perf_counter();records=[previous[c] for c in codes if c in prior_codes]
    parts,covered=reusable_parts(prior_parts,prior_codes,VARIANTS)
    if PILOT and MODE=='impact':
        CHECKPOINT_ROOT=a.output.parent/(a.output.name.removesuffix('.json.gz')+'-checkpoints')
        CHECKPOINT_ROOT.mkdir(exist_ok=True)
    shard_size=128
    def publish(rows,index):
        path=a.output.parent/(a.output.name.removesuffix('.json.gz')+f'-part-{index:03}.json.gz')
        save_receipt(path,dict(records=rows,columns=COLUMNS))
        parts.append(dict(path=str(path),sha256=sha(path),stocks=len(rows)))
    unsigned=[row for row in records if row['code'] not in covered]
    for offset in range(0,len(unsigned),shard_size):publish(unsigned[offset:offset+shard_size],len(parts))
    errors=[]
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        batch=[]
        futures={pool.submit(worker,code,previous.get(code)):code for code in remaining}
        for future in as_completed(futures):
            try:result=future.result()
            except Exception as error:
                errors.append(dict(code=futures[future],error_type=type(error).__name__,error=str(error)[:1000],
                    worker_exits={str(pid):process.exitcode for pid,process in (pool._processes or {}).items()
                        if process.exitcode is not None}))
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
        errors=errors,complete=not errors,variants=VARIANTS,
        identity=identity,code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        reference_scope=reference_scope,
        temporal_state_contract=TEMPORAL_STATE_CONTRACT if MODE=='impact' else None,
        compute_seconds=elapsed,worker_cpu_seconds=sum(r.get('attempt_cpu_seconds',r['cpu_seconds']) for r in records if r['code'] not in prior_codes),
        reused_stock_days=len(prior_codes),computed_stock_days=len(remaining),
        resumed_partial_stock_days=sum(c in previous for c in remaining),
        pair_batch_workers=PAIR_SETTINGS.workers,
        baseline_receipt=str(a.baseline) if a.baseline else None,new_queries=0)
    save_receipt(a.output,result)
    print(json.dumps(dict(stocks=len(records),baseline_passed=result['baseline_passed'],failures=len(failures),seconds=elapsed)),flush=True)
    if errors:raise RuntimeError('stock computations failed; successful stock-day shards retained')


if __name__=='__main__':main()
