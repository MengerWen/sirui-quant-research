"""复用认证50股，先核对三值原语及其规则可行集与深市真值。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT, OLD, load_raw, sha
from algobench.audits.visible_factors import save_receipt
from algobench.sse_original_order_rules import RuleContext, Observation, feasible_set, rule_identity
from algobench.visible_order_flow import szse_visible_tables
from algobench.visible_order_predicates import Truth, decide, marketable, types_in, price_comparison, native_truth

TABLES, INDICES, METADATA = {}, {}, {}
DAY = '2026-06-30'


def worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    counts, checks, conflicts = Counter(), Counter(), Counter()
    raw = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
    visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
    native = raw[0].set_index('order_id')
    orders = visible.order.set_index('order_id')
    m = METADATA[code]
    tick = lambda k: int(round(float(m[k]) * 100))
    for oid, context in visible.price_contexts.items():
        if oid not in orders.index or bool(orders.at[oid, 'visible_has_add']):
            continue
        row = orders.loc[oid]
        original = native.loc[oid]
        kind = original.ord_type
        kind = kind.decode('ascii') if isinstance(kind, bytes) else str(kind)
        kind = kind.upper()
        original_price = int(round(float(original.price) * 100)) if kind == 'L' else None
        c = RuleContext(DAY, 'XSHE', 'chinext' if code.startswith('3') else 'main', True,
            opposite_best=context['opposite_best'], own_best=context['own_best'],
            latest_trade=context['latest_trade'], previous_close=tick('prev_close'),
            daily_lower=tick('limit_down'), daily_upper=tick('limit_up'))
        o = Observation(context['side'], int(row.qty), tuple(context['execution_prices']),
            episode_complete=context['episode_complete'], last_level_exhausted=context['last_level_exhausted'])
        f = feasible_set(o, c, context['next_opposite_price'])
        counts['pure_orders'] += 1
        counts[f'native_{kind}'] += 1
        eligible_types = ('L',) if kind == 'L' else ('own_best',) if kind == 'U' else tuple(t for t in f.types if t != 'L')
        quantity = int(original.qty)
        if not any(t in f.types and f.quantity_by_type[t][0] <= quantity <= f.quantity_by_type[t][1]
                   for t in eligible_types):
            conflicts['native_type_or_quantity_outside_feasible_set'] += 1
        if kind == 'L' and ('L' not in f.types or original_price < f.limit_lower
                or (f.limit_upper is not None and original_price > f.limit_upper)):
            conflicts['native_limit_outside_feasible_set'] += 1
        tests = [('limit_type', types_in('L')), ('own_best_type', types_in('own_best'))]
        if c.opposite_best is not None:
            tests.append(('marketable_at_entry', marketable(o.side, c.opposite_best)))
        # Check Boolean thresholds inside and around the interval, including
        # equal-price counterexamples; persist only stock-day counters.
        extreme = max(o.execution_prices) if o.side == 'B' else min(o.execution_prices)
        for operation in ('lt', 'le', 'eq', 'ge', 'gt'):
            for delta in (-1, 0, 1):
                if extreme + delta > 0:
                    tests.append((f'limit_{operation}_{delta}', types_in('L') & price_comparison(operation, extreme + delta)))
        for name, predicate in tests:
            result = decide(predicate, f)
            actual = native_truth(predicate, kind, original_price)
            checks[f'{name}:{result.name}'] += 1
            if result != Truth.UNKNOWN:
                if actual == Truth.UNKNOWN:
                    conflicts[f'{name}:truth_unresolved'] += 1
                elif result != actual:
                    conflicts[f'{name}:contradiction'] += 1
    return dict(code=code, counts=dict(counts), checks=dict(checks), conflicts=dict(conflicts),
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)


def main():
    global TABLES, INDICES, METADATA
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sample', type=Path, required=True)
    p.add_argument('--price-reference', type=Path, required=True)
    p.add_argument('--runtime-cache', type=Path, required=True)
    p.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('requires wenjie')
    if args.output.suffix != '.gz':
        p.error('bounded receipt requires gzip JSON')
    import importlib.metadata as packages
    import pandas as pd
    import pyarrow as pa
    from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE
    registered = json.loads(args.runtime_cache.read_text())
    wanted = {v['package']: v['version'] for v in registered['packages']}
    versions = {n: packages.version(n) for n in ('numpy', 'pandas', 'pyarrow', 'numba', 'llvmlite')}
    if not NUMBA_EVENT_PRESTATE_AVAILABLE or any(wanted[n] != v for n,v in versions.items()):
        raise ValueError('requires certified compiled runtime')
    sample = json.loads(gzip.decompress(args.sample.read_bytes()))
    if sample['status'] != 'passed' or sample['complete_stock_days'] != 50:
        raise ValueError('requires certified 50-stock G0 sample')
    codes = [r['code'] for r in sample['records']]
    ref = json.loads(args.price_reference.read_text())
    source = ref['reference']
    if ref['status'] != 'passed' or ref['date'] != DAY or sha(source['path']) != source['sha256']:
        raise ValueError('price reference identity differs')
    METADATA = pd.read_parquet(source['path']).set_index('code').to_dict('index')
    pa.set_cpu_count(1)
    start = time.perf_counter()
    sources = {}
    for table in ('order', 'trade', 'cancel'):
        manifest = OLD / 'szse-input' / f'{table}-complete.json'
        sources[table] = dict(path=str(manifest), sha256=sha(manifest))
        if sha(manifest) != sample['sources'][table]['sha256']:
            raise ValueError('certified input manifest differs')
        TABLES[table] = load_raw(manifest.parent, table, codes=codes)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    read_seconds = time.perf_counter()-start
    compute_start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    seconds = time.perf_counter()-compute_start
    counts, checks, conflicts = Counter(), Counter(), Counter()
    for r in records:
        counts.update(r['counts']); checks.update(r['checks']); conflicts.update(r['conflicts'])
    result = dict(schema='visible-g1-rule-truth-preflight-v1', date=DAY,
        status='stopped_truth_conflict' if conflicts else 'passed', scope='rule and Boolean primitives; not member-factor acceptance',
        code_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        script_sha256=sha(__file__), rules=rule_identity(ROOT/'docs/sse-original-order-v2/rules-2023.json'),
        predicate_sha256=sha(ROOT/'因子/algobench/src/algobench/visible_order_predicates.py'),
        sample=dict(path=str(args.sample), sha256=sha(args.sample)), sources=sources,
        price_reference=dict(path=str(args.price_reference),sha256=sha(args.price_reference)),
        runtime=dict(path=str(args.runtime_cache),sha256=sha(args.runtime_cache),packages=versions),
        new_queries=0, stock_days=len(codes), counts=dict(counts), checks=dict(checks), conflicts=dict(conflicts),
        records=records, read_seconds=read_seconds, compute_seconds=seconds,
        cpu_seconds=sum(r['cpu_seconds'] for r in records), workers=args.workers,
        average_compute_cores=sum(r['cpu_seconds'] for r in records)/seconds,
        throughput=len(codes)/seconds, wall_seconds=time.perf_counter()-start)
    save_receipt(args.output, result)
    print(json.dumps({k: result[k] for k in ('status', 'counts', 'conflicts', 'stock_days', 'compute_seconds')}), flush=True)
    return 2 if conflicts else 0


if __name__ == '__main__':
    raise SystemExit(main())
