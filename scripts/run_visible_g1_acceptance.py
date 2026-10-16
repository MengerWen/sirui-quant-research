"""在认证缓存上逐股票保存G1验收与定义差；不保存订单或候选明细。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

import benchmark_visible_g1 as B
from visible_g1_audit_common import prepare, evaluate, MEMBERS
from audit_visible_factor_dependencies import read_receipt, save_receipt, reference_values
from run_sse_visibility_z_probe import error_summary
from sse_stage1_common import ROOT

OUTPUT = None
IDENTITY = None
MODE = None
EXECUTION = 'stream'


def compare(left, right):
    checks = {name: left[name] == right[name] for name in
              ('member_fingerprints', 'column_sha256', 'counts')}
    return dict(checks=checks, passed=all(checks.values()))


def worker(code):
    start, cpu = time.perf_counter(), time.process_time()
    if MODE == 'perturbation':
        left = evaluate(code, 'v2', scenario=0,execution=EXECUTION)
        right = evaluate(code, 'v2', scenario=1,execution=EXECUTION)
        equality = compare(left, right)
        result = dict(code=code, status='passed' if equality['passed'] else 'stopped_perturbation',
                      comparison=equality, endpoints=left['endpoints'],
                      scenarios=[left, right])
    else:
        result = evaluate(code, MODE, audit_truth=MODE == 'v2',execution=EXECUTION)
    result.update(identity_sha256=IDENTITY, wall_seconds=time.perf_counter()-start,
                  cpu_seconds=time.process_time()-cpu)
    save_receipt(OUTPUT/f'{code}.json.gz', result)
    print(json.dumps(dict(code=code, status=result['status'], seconds=result['wall_seconds'])), flush=True)
    return dict(code=code, status=result['status'], seconds=result['wall_seconds'], cpu_seconds=result['cpu_seconds'])


def difference_summary(codes, reference):
    records = [read_receipt(OUTPUT/f'{code}.json.gz') for code in codes]
    matrix = np.array([r['values'] for r in records], dtype=float)
    summaries = []
    for i, column in enumerate(B.COLUMNS):
        original = reference.loc[codes, column].to_numpy(float)
        summary = error_summary(original, matrix[:, i], scale_reference=reference[column])
        position = summary.pop('maximum_position')
        summaries.append(dict(column=column, affected_fraction=1-summary['equal_fraction'],
                              maximum_code=None if position is None else codes[position], **summary))
    return summaries


def main():
    global OUTPUT, IDENTITY, MODE, EXECUTION
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=('perturbation', 'v1', 'v2'), required=True)
    p.add_argument('--universe', choices=('sample50', 'full', 'stratified300'), default='sample50')
    p.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    p.add_argument('--execution',choices=('memory','stream'),default='stream')
    p.add_argument('--price-reference', type=Path, required=True)
    p.add_argument('--sample', type=Path, required=True)
    p.add_argument('--runtime-cache', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('requires wenjie')
    if args.mode in ('perturbation', 'v1') and args.universe != 'sample50':
        p.error('v1 and perturbation use the certified 50-stock sample')
    MODE, OUTPUT = args.mode, args.output
    EXECUTION = args.execution
    OUTPUT.mkdir(parents=True, exist_ok=True)
    definitions = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv')
    reference, reference_sources = reference_values(tuple(definitions.column))
    ref = json.loads(args.price_reference.read_text())
    price = pd.read_parquet(ref['reference']['path']).set_index('code')
    activity = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv', dtype={'code': str})
    available = sorted((set(activity.code) & set(price.index[price.band_status.eq('known')]) & set(reference.index))-{'302132'})
    strata = []
    if args.universe == 'sample50':
        codes = [r['code'] for r in read_receipt(args.sample)['records']]
    elif args.universe == 'full':
        codes = available
    else:
        ranked = activity.loc[activity.code.isin(available)].sort_values(['N', 'code'])
        codes = []
        for positions in np.array_split(np.arange(len(ranked)), 16):
            rows = ranked.iloc[positions]
            selected = rows.iloc[np.linspace(0, len(rows)-1, 19).round().astype(int)].code.tolist()
            for required in ('300005', '000756', '000725'):
                if required in set(rows.code) and required not in selected:
                    selected[-1] = required
            selected = list(dict.fromkeys(selected))
            if len(selected) < 18:
                raise ValueError('each fallback stratum requires at least 18 stocks')
            strata.append(dict(stocks=len(rows), selected=selected, minimum_orders=int(rows.N.min()), maximum_orders=int(rows.N.max())))
            codes.extend(selected)
    if not set(codes).issubset(available):
        raise ValueError('selected codes lack certified inputs, price bands or reference values')
    start = time.perf_counter()
    identity = prepare(codes, price_reference=args.price_reference, sample=args.sample, runtime_cache=args.runtime_cache)
    identity.update(mode=MODE, execution=EXECUTION, universe=args.universe, codes=sorted(codes), columns=list(B.COLUMNS), reference_sources=reference_sources)
    identity['algorithm_tree_sha256'] = subprocess.check_output(['git','rev-parse','HEAD:因子/algobench/src/algobench'], text=True).strip()
    identity['audit_sources'] = {name:hashlib.sha256((ROOT/'scripts'/name).read_bytes()).hexdigest() for name in
                                ('run_visible_g1_acceptance.py','visible_g1_audit_common.py','visible_g1_truth_audit.py')}
    # 墙钟计时不属于科学身份；重启仍核对版本、输入、参数、列和股票集合。
    stable = {k:v for k,v in identity.items() if k not in ('read_seconds','code_revision')}
    IDENTITY = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    save_receipt(OUTPUT/'inputs.json.gz', dict(identity_sha256=IDENTITY, **identity))
    pending = []
    for code in codes:
        path = OUTPUT/f'{code}.json.gz'
        if path.exists():
            prior = read_receipt(path)
            if prior.get('identity_sha256') != IDENTITY:
                raise ValueError('resume identity differs: '+code)
            if prior['status'].startswith('stopped_'):
                raise ValueError('prior completed acceptance reported a substantive mismatch: '+code)
        else:
            pending.append(code)
    counts = activity.set_index('code').N
    pending.sort(key=lambda c: int(counts[c]), reverse=True)
    begin = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(worker, code) for code in pending]
        for future in as_completed(futures):
            result = future.result()
            if result['status'].startswith('stopped_'):
                for task in futures:
                    task.cancel()
                raise RuntimeError(result['status']+': '+result['code'])
    records = [read_receipt(OUTPUT/f'{code}.json.gz') for code in codes]
    summaries = [] if MODE == 'perturbation' else difference_summary(codes, reference)
    truth = None
    if MODE == 'v2':
        from visible_g1_truth_audit import aggregate_truth
        truth = aggregate_truth(records)
    complete = dict(status='passed', mode=MODE, identity=identity, identity_sha256=IDENTITY,
                    stock_days=len(codes), member_count=len(MEMBERS), column_count=len(B.COLUMNS),
                    strata=strata, differences=summaries, truth=truth, compute_seconds=time.perf_counter()-begin,
                    wall_seconds=time.perf_counter()-start, cpu_seconds=sum(r['cpu_seconds'] for r in records),
                    new_queries=0, persisted_detail_rows=0)
    save_receipt(OUTPUT/'complete.json.gz', complete)
    print(json.dumps({k:complete[k] for k in ('status','mode','stock_days','column_count','compute_seconds','cpu_seconds')}), flush=True)


if __name__ == '__main__':
    main()
