"""认证单日输入、正式引擎及股票日审计摘要的共用入口。"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
import cProfile
import hashlib
import json
from pathlib import Path
import pstats
import subprocess
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
import algobench.audits.visible_g1 as B
from algobench.sse_visible_definitions import visible_union_inventory
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import _cached_engine
from algobench.config import BenchConfig
from algobench.audits.server_inputs import ROOT, OLD, load_raw, sha
from algobench.audits.visibility_reuse import DAY, LEGACY, PARAMETERS
from algobench.audits.visible_factors import read_receipt

MEMBERS = tuple(m for g in visible_union_inventory().values() for m in g['G1_visible'])


def prepare(codes, *, price_reference, sample, runtime_cache):
    import importlib.metadata as packages
    import pyarrow as pa
    from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE
    import snapshot.bounded_page_io as bounded
    def forbidden_query(*args, **kwargs):
        raise RuntimeError('本任务禁止新增Doris查询')
    bounded._read_one = forbidden_query
    wanted = {r['package']:r['version'] for r in json.loads(runtime_cache.read_text())['packages']}
    versions = {n:packages.version(n) for n in ('numpy','pandas','pyarrow','numba','llvmlite')}
    if not NUMBA_EVENT_PRESTATE_AVAILABLE or any(wanted[n] != v for n,v in versions.items()):
        raise ValueError('requires certified compiled runtime')
    certified = read_receipt(sample)
    if certified['status'] != 'passed' or certified['complete_stock_days'] != 50:
        raise ValueError('requires certified G0 input receipt')
    ref = json.loads(price_reference.read_text())
    source = ref['reference']
    if ref['status'] != 'passed' or ref['date'] != DAY or sha(source['path']) != source['sha256']:
        raise ValueError('price reference identity differs')
    B.METADATA = pd.read_parquet(source['path']).set_index('code').to_dict('index')
    B.COLUMNS = tuple(pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv').column)
    pa.set_cpu_count(1)
    started = time.perf_counter()
    sources = {}
    for table in ('order','trade','cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        if sha(manifest) != certified['sources'][table]['sha256']:
            raise ValueError('certified input manifest differs')
        sources[table] = dict(path=str(manifest),sha256=sha(manifest))
        B.TABLES[table] = load_raw(manifest.parent,table,codes=None if codes is None else set(codes))
        B.INDICES[table] = B.TABLES[table].groupby('code',sort=False).indices
    B.CONFIG = BenchConfig(raw={'runtime':{'price_scale':10000}},path=Path(__file__),
        output_root=LEGACY/f'orig-{DAY}',lowlat_src=ROOT/'因子/lowlat/src',
        snapshot_src=ROOT/'lv2_snapshot_workspace/src',config_hash='visible-g1-certified-audit')
    window = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    gate = load_frozen_gate_bundle(PARAMETERS,window_spec=window)
    B.ENGINE = _cached_engine(str(B.CONFIG.output_root),str(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
        str(PARAMETERS),'evaluation','sufficient','stream','fused','optimized',window,False,
        gate.gate.pair_horizon_seconds,gate.gate.event_horizon,gate.gate.quantity_gate_fraction,
        gate.gate.limit_price_gate_ticks,gate.gate.response_lookback_seconds,gate.bundle_sha256)
    return dict(read_seconds=time.perf_counter()-started,sources=sources,packages=versions,
        parameters_sha256=sha(PARAMETERS),price_reference_sha256=sha(price_reference),
        runtime_cache_sha256=sha(runtime_cache),code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())


def vector_hash(values, dtype='<f8'):
    a=np.asarray(values,dtype=dtype).copy()
    if a.dtype.kind == 'f':
        a[np.isnan(a)]=np.nan
    return hashlib.sha256(a.tobytes()).hexdigest()


def evaluate(code, variant, *, profile=False, scenario=None, audit_truth=False, tables_override=None, execution='memory'):
    """只持久化逐订单数组的SHA；完整正式归约仍由原函数执行。"""
    import algobench.formal_engine as module
    started,cpu=time.perf_counter(),time.process_time()
    raw=([B.TABLES[t].iloc[B.INDICES[t].get(code,[])] for t in ('order','trade','cancel')]
         if tables_override is None else tables_override)
    phases={}
    policy=None
    endpoints=None
    auditor=None
    begin=time.perf_counter()
    if variant != 'original':
        visible=B.szse_visible_tables(*raw,day=DAY,capture_price_context=True)
        if scenario is not None:
            from algobench.visible_factor_contract import legal_price_scenarios
            variants,endpoints=legal_price_scenarios(visible,day=DAY,code=code,metadata=B.METADATA[code])
            visible=replace(visible,order=variants[scenario])
        phases['visible_transform']=time.perf_counter()-begin
        begin=time.perf_counter()
        policy=B.VisibleCandidatePolicy(visible,day=DAY,code=code,metadata=B.METADATA[code],version=int(variant[-1]))
        policy.pair_execution=execution
        phases['policy_construction']=time.perf_counter()-begin
        if audit_truth:
            from visible_g1_truth_audit import MemberTruthAudit
            begin=time.perf_counter()
            logics={B.ENGINE._count_proxy_alias_by_specification[s.specification_id]:s.base_logic
                    for s in B.ENGINE.specifications
                    if s.specification_id in B.ENGINE._count_proxy_alias_by_specification}
            auditor=MemberTruthAudit(policy,visible,raw[0],MEMBERS,logics)
            phases['truth_setup']=time.perf_counter()-begin
        tables=(policy.replay_order(visible.order),visible.trade,visible.cancel)
    else:
        tables=raw
    begin=time.perf_counter()
    events=B.events_from_tables(*tables,B.CONFIG,continuous_only=False,passthrough_vendor_side=True)
    phases['event_conversion']=time.perf_counter()-begin
    begin=time.perf_counter()
    baselines=B.load_hist_baseline_bundle(B.ENGINE.config.output_root,date=DAY,code=code,
        window_spec=B.ENGINE.config.window_spec,required_kinds=B.ENGINE.historical_baseline_kinds)
    phases['baseline_load']=time.perf_counter()-begin
    capture={}
    public_scores={}
    original_reduce=module.build_formal_proxy_bank
    def capture_reduce(**kwargs):
        ids=kwargs['aggregation_context'].order_id
        capture['order_axis_sha256']=vector_hash(ids,'<i8')
        capture['orders']=len(ids)
        capture['members']={m:dict(scores=vector_hash(kwargs['scorer_scores'][m]),
            observable=vector_hash(kwargs['scorer_observable'][m],'u1')) for m in MEMBERS}
        if policy is not None:
            pure=np.isin(ids,tuple(policy.pure_ids))
            public_scores['pure_orders_on_axis']=int(pure.sum())
            public_scores['members']={m:dict(
                pure_positive_orders=int(np.count_nonzero(pure & (np.asarray(kwargs['scorer_scores'][m]) > 0))),
                pure_score_sum=float(np.sum(np.asarray(kwargs['scorer_scores'][m])[pure])),
                pure_observable_orders=int(np.count_nonzero(pure & np.asarray(kwargs['scorer_observable'][m],dtype=bool))),
                published_positive_orders=int(np.count_nonzero(~pure & (np.asarray(kwargs['scorer_scores'][m]) > 0))))
                for m in MEMBERS}
        return original_reduce(**kwargs)
    original_emit=module._emit_formal_progress
    def emit(**kwargs):
        if profile and kwargs.get('phase') == 'formal_scorer_complete':
            print(json.dumps(dict(code=code,variant=variant,**kwargs),default=str),flush=True)
        return original_emit(**kwargs)
    profiler=cProfile.Profile() if profile else None
    begin=time.perf_counter()
    with ExitStack() as stack:
        stack.enter_context(patch.object(module,'build_formal_proxy_bank',capture_reduce))
        stack.enter_context(patch.object(module,'_emit_formal_progress',emit))
        if policy is not None:
            stack.enter_context(policy.activate())
        if auditor is not None:
            stack.enter_context(auditor.activate())
        if profiler is not None:
            profiler.enable()
        try:
            result=B.ENGINE.run_stock_day(events,date=DAY,code=code,historical_baselines=baselines)
        finally:
            if profiler is not None:
                profiler.disable()
    phases['engine']=time.perf_counter()-begin
    values=result.row.iloc[0].to_dict()
    candidates=result.pair_candidates
    candidate_counts=dict(rows=int(candidates.stats.candidate_row_count),
        memory_bytes=sum(b.nbytes for b in getattr(candidates,'batches',()))) if candidates is not None else {}
    if candidates is not None:
        candidates.close()
    begin=time.perf_counter()
    with ExitStack() as stack:
        if auditor is not None:
            import algobench.visible_depth_match as depth_module
            original_depth_reduce=depth_module.aggregate_depth_match
            def depth_reduce(projected):
                auditor.audit_depth(projected)
                return original_depth_reduce(projected)
            stack.enter_context(patch.object(depth_module,'aggregate_depth_match',depth_reduce))
        depth,_=(B.visible_depth_values(events,visible,version=int(variant[-1])) if policy is not None
                 else aggregate_depth_match(project_depth_match_events(events)))
    values.update(depth)
    phases['depth']=time.perf_counter()-begin
    numbers=np.asarray([float(values[c]) for c in B.COLUMNS],dtype='<f8')
    telemetry=result.proxy_bank_telemetry
    f40=[{k:v for k,v in entry.items() if k in ('candidates','retained_candidates','matched_edge_count','episode_count','phase_seconds')}
         for entry in telemetry.get('f40_matching',())]
    stats=[]
    if profiler is not None:
        for (file,line,name),(cc,nc,tt,ct,callers) in sorted(pstats.Stats(profiler).stats.items(),key=lambda x:x[1][3],reverse=True)[:100]:
            stats.append(dict(file=file,line=line,function=name,primitive_calls=cc,calls=nc,self_seconds=tt,cumulative_seconds=ct))
    truth=auditor.summary() if auditor else None
    return dict(code=code,variant=variant,scenario=scenario,endpoints=endpoints,pair_execution=execution if policy else 'native',
        status='stopped_truth_conflict' if truth and truth['contradictions'] else 'complete',
        truth=truth,profiled=profile,phases=phases,
        engine_phases=dict(result.phase_seconds),scorer_phases=dict(result.scorer_phase_seconds),
        member_seconds=dict(telemetry.get('scorer_execution_seconds',{})),f40=f40,
        candidates=candidate_counts,counts=policy.summaries(MEMBERS) if policy else {},
        visible_diagnostics=visible.diagnostics if policy else {},
        pair_reduction_telemetry=dict(result.pair_reduction_telemetry) if profile else {},
        member_fingerprints=capture,column_sha256=vector_hash(numbers),values=numbers.tolist(),
        member_public_statistics=public_scores,
        profile=stats,wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu,
        new_queries=0,persisted_detail_rows=0)
