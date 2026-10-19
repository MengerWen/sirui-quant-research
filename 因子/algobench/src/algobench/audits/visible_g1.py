"""在已认证深市单日输入上分阶段计时270列的v1、v2执行。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

from algobench.audits.server_inputs import ROOT, OLD, load_raw, sha
from algobench.audits.visible_factors import read_receipt, save_receipt, reference_values
from algobench.audits.visibility_reuse import DAY, LEGACY, PARAMETERS
from algobench.config import BenchConfig
from algobench.data import events_from_tables
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import _cached_engine
from algobench.historical_baselines import load_hist_baseline_bundle
from algobench.visible_candidate_policy import VisibleCandidatePolicy
from algobench.visible_depth_match import visible_depth_values
from algobench.visible_order_flow import szse_visible_tables

TABLES, INDICES, METADATA = {}, {}, {}
ENGINE = CONFIG = COLUMNS = None
CHECKPOINT_ROOT = None
VERSIONS = (1,2)
PAIR_EXECUTION = 'memory'


def worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    raw = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
    begin = time.perf_counter()
    visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
    transform_seconds = time.perf_counter()-begin
    print(json.dumps(dict(code=code, stage='visible_transform', seconds=transform_seconds)), flush=True)
    begin = time.perf_counter()
    baselines = load_hist_baseline_bundle(ENGINE.config.output_root, date=DAY, code=code,
        window_spec=ENGINE.config.window_spec, required_kinds=ENGINE.historical_baseline_kinds)
    baseline_seconds = time.perf_counter()-begin
    versions = {}
    for version in VERSIONS:
        begin = time.perf_counter()
        policy = VisibleCandidatePolicy(visible, day=DAY, code=code, metadata=METADATA[code], version=version)
        policy.pair_execution = PAIR_EXECUTION
        policy_seconds = time.perf_counter()-begin
        print(json.dumps(dict(code=code, version=version, stage='policy_construction', seconds=policy_seconds)), flush=True)
        begin = time.perf_counter()
        events = events_from_tables(policy.replay_order(visible.order), visible.trade, visible.cancel,
            CONFIG, continuous_only=False, passthrough_vendor_side=True)
        event_seconds = time.perf_counter()-begin
        begin = time.perf_counter()
        with policy.activate():
            result = ENGINE.run_stock_day(events, date=DAY, code=code, historical_baselines=baselines)
        engine_seconds = time.perf_counter()-begin
        values = result.row.iloc[0].to_dict()
        phases = dict(result.phase_seconds)
        scorer_phases = dict(result.scorer_phase_seconds)
        if result.pair_candidates is not None:
            result.pair_candidates.close()
        begin = time.perf_counter()
        depth, depth_diagnostics = visible_depth_values(events, visible, version=version)
        depth_seconds = time.perf_counter()-begin
        values.update(depth)
        if set(COLUMNS)-set(values):
            raise ValueError('G1 output inventory incomplete: '+str(sorted(set(COLUMNS)-set(values))))
        versions[str(version)] = dict(policy_seconds=policy_seconds, event_seconds=event_seconds,
            engine_seconds=engine_seconds, depth_seconds=depth_seconds, phases=phases,
            scorer_phases=scorer_phases, depth_diagnostics=depth_diagnostics,
            values=[float(values[c]) for c in COLUMNS])
        print(json.dumps(dict(code=code, version=version, stage='scoring_complete',
            engine_seconds=engine_seconds, depth_seconds=depth_seconds)), flush=True)
    output = dict(code=code, status='complete', input_rows=[len(f) for f in raw],
        pure_orders=len(policy.pure_ids), transform_seconds=transform_seconds,
        baseline_seconds=baseline_seconds, versions=versions,
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
    if CHECKPOINT_ROOT is not None:
        save_receipt(CHECKPOINT_ROOT/f'{code}.json.gz', output)
    return output


def main():
    global ENGINE, CONFIG, COLUMNS, METADATA, CHECKPOINT_ROOT, VERSIONS, PAIR_EXECUTION
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--price-reference', type=Path, required=True)
    p.add_argument('--sample', type=Path, required=True)
    p.add_argument('--runtime-cache', type=Path, required=True)
    p.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    p.add_argument('--versions',type=int,nargs='+',choices=(1,2),default=[1,2])
    p.add_argument('--execution',choices=('memory','stream'),default='memory')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if 2 not in args.versions:
        p.error('v2 timing is required')
    VERSIONS,PAIR_EXECUTION = tuple(dict.fromkeys(args.versions)),args.execution
    CHECKPOINT_ROOT = args.output.parent/(args.output.name.removesuffix('.json.gz')+'-stocks')
    revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('requires wenjie')
    import importlib.metadata as packages
    import pyarrow as pa
    from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE
    registered = json.loads(args.runtime_cache.read_text())
    wanted = {v['package']: v['version'] for v in registered['packages']}
    versions = {n: packages.version(n) for n in ('numpy', 'pandas', 'pyarrow', 'numba', 'llvmlite')}
    if not NUMBA_EVENT_PRESTATE_AVAILABLE or any(wanted[n] != v for n,v in versions.items()):
        raise ValueError('requires certified compiled runtime')
    sample = read_receipt(args.sample)
    if sample['status'] != 'passed' or sample['complete_stock_days'] != 50:
        raise ValueError('requires certified 50-stock input receipt')
    ref = json.loads(args.price_reference.read_text())
    source = ref['reference']
    if ref['status'] != 'passed' or ref['date'] != DAY or sha(source['path']) != source['sha256']:
        raise ValueError('price reference identity differs')
    price = pd.read_parquet(source['path']).set_index('code')
    METADATA = price.to_dict('index')
    COLUMNS = tuple(pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv').column)
    if len(COLUMNS) != 270:
        raise ValueError('expected 270 active G1 columns')
    activity = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv', dtype={'code':str})
    reference, reference_sources = reference_values(COLUMNS)
    available = sorted((set(activity.code) & set(price.index[price.band_status.eq('known')])
        & set(reference.index))-{'302132'})
    ranked = activity.loc[activity.code.isin(available)].sort_values(['N','code'])
    strata = []
    for group in np.array_split(np.arange(len(ranked)), 16):
        rows = ranked.iloc[group]
        representative = rows.iloc[len(rows)//2].code
        if '000725' in set(rows.code):
            representative = '000725'
        strata.append(dict(code=representative, stocks=len(rows),
            minimum_orders=int(rows.N.min()), maximum_orders=int(rows.N.max())))
    codes = [s['code'] for s in strata]
    pa.set_cpu_count(1)
    started = time.perf_counter()
    sources = {}
    for table in ('order', 'trade', 'cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        if sha(manifest) != sample['sources'][table]['sha256']:
            raise ValueError('certified input manifest differs')
        sources[table] = dict(path=str(manifest), sha256=sha(manifest))
        TABLES[table] = load_raw(manifest.parent, table, codes=set(codes))
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    read_seconds = time.perf_counter()-started
    CONFIG = BenchConfig(raw={'runtime':{'price_scale':10000}}, path=Path(__file__),
        output_root=LEGACY/f'orig-{DAY}', lowlat_src=ROOT/'因子/lowlat/src',
        snapshot_src=ROOT/'lv2_snapshot_workspace/src', config_hash='visible-g1-benchmark')
    window = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    gate = load_frozen_gate_bundle(PARAMETERS, window_spec=window)
    ENGINE = _cached_engine(str(CONFIG.output_root), str(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
        str(PARAMETERS), 'evaluation', 'sufficient', 'stream', 'fused', 'optimized', window, False,
        gate.gate.pair_horizon_seconds, gate.gate.event_horizon, gate.gate.quantity_gate_fraction,
        gate.gate.limit_price_gate_ticks, gate.gate.response_lookback_seconds, gate.bundle_sha256)
    begin = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    compute_seconds = time.perf_counter()-begin
    weights = {s['code']:s['stocks'] for s in strata}
    # 每层一只中位活跃度股票，尾层显式使用重股票000725。
    estimate = read_seconds + sum(r['wall_seconds']*weights[r['code']] for r in records)/16
    single_estimates = {str(v): read_seconds+sum((r['transform_seconds']+r['baseline_seconds']+
        sum(r['versions'][str(v)][name] for name in ('policy_seconds','event_seconds','engine_seconds','depth_seconds')))
        *weights[r['code']] for r in records)/16 for v in VERSIONS}
    output = dict(schema='visible-g1-staged-benchmark-v1', date=DAY,
        status='passed_timing_only' if single_estimates['2'] <= 3600 else 'use_authorized_timing_fallback',
        code_revision=revision,
        script_sha256=sha(__file__), parameters_sha256=sha(PARAMETERS),
        sources=sources, reference_sources=reference_sources,
        price_reference_sha256=sha(args.price_reference), runtime_cache_sha256=sha(args.runtime_cache),
        packages=versions, full_day_stocks=len(available), strata=strata, columns=COLUMNS,
        records=records, workers=args.workers, read_seconds=read_seconds,
        versions=VERSIONS,pair_execution=PAIR_EXECUTION,
        compute_seconds=compute_seconds, cpu_seconds=sum(r['cpu_seconds'] for r in records),
        average_compute_cores=sum(r['cpu_seconds'] for r in records)/compute_seconds,
        full_day_estimated_seconds=estimate, estimate_cpu_budget=16,
        single_version_estimated_seconds=single_estimates,
        speed_target='v2单日16核外推<=3600秒；超出时按过夜任务退路继续',
        estimate_formula='read_seconds + sum(stock_v1_v2_wall_seconds * stratum_stock_count) / 16',
        new_queries=0, persisted_detail_rows=0, member_truth_acceptance=False,
        perturbation_acceptance=False)
    save_receipt(args.output, output)
    print(json.dumps({k:output[k] for k in ('status','full_day_stocks','compute_seconds',
        'average_compute_cores','full_day_estimated_seconds')}),flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
