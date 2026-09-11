"""测量规模索引，并逐数组核对时间窗口全扫描的结果。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / '因子/algobench/src'))
import numpy as np
from algobench.c33_continuous_stream import continuous_scale_layout, continuous_stock_stream, continuous_totals


def compare_complete_runs(roots):
    """Compare complete v2 business tables; retain failed candidates in the inventory."""
    import pandas as pd
    runs, reference, reference_root = [], None, None
    reference_names = None
    for root in map(Path, roots):
        result = json.loads((root / 'RESULT.json').read_text(encoding='utf-8'))
        manifest = json.loads((root / 'run_manifest.json').read_text(encoding='utf-8'))
        record = dict(root=str(root), result=result, runtime_config=manifest.get('runtime_config'),
                      runtime_config_hash=manifest.get('runtime_config_hash'), revision=manifest.get('revision'),
                      resource_snapshot=manifest.get('resource_snapshot'), cache_policy=manifest.get('initialization'),
                      logically_equal=None)
        admission_path = root / 'performance/admission.json'
        if admission_path.exists():
            admission = json.loads(admission_path.read_text(encoding='utf-8'))
            record['actual_admission'] = {stage: dict(requested=sorted({e['requested'] for e in events}),
                admitted=sorted({e['admitted'] for e in events}), observations=len(events)) for stage, events in admission.items()}
        guard_path = root / 'guard_manifest.json'
        if guard_path.exists():
            guard = json.loads(Path(guard_path.read_text(encoding='utf-8').strip()).read_text(encoding='utf-8'))
            record['guard_resources'] = dict(usage=guard.get('resource_usage'), memory_peak_bytes=guard.get('scope_memory_peak_bytes'),
                cpu_quota=guard.get('cpu_quota'), memory_max=guard.get('memory_max'), terminal_exit_code=guard.get('exit_code'))
        runs.append(record)
        if not all(result.get(key) is True for key in ('complete_business_run', 'correctness_passed', 'relation_coverage_passed', 'resource_limits_passed')):
            continue
        if result.get('timing_complete') is not True or not isinstance(result.get('business_wall_seconds'), (int, float)):
            continue
        identity = {key: manifest[key] for key in ('schema', 'contract_hash', 'date', 'universe_hash', 'input_hash')}
        if identity['schema'] != 'c33-full-market-summary-v2':
            raise ValueError('configuration comparison requires v2')
        business = json.loads((root / 'business_result.json').read_text(encoding='utf-8'))
        names = set(business['tables'])
        if reference is None:
            reference, reference_names, reference_root = identity, names, root
        elif identity != reference or names != reference_names:
            raise ValueError('candidate research or table scope differs')
        for name in sorted(names):
            excluded = ['business_revision']
            if name == 'input_quality':
                excluded += ['worker_wall_seconds', 'worker_cpu_seconds']
            table = pd.read_parquet(root / 'tables' / f'{name}.parquet')
            table = table.drop(columns=excluded, errors='ignore')
            columns = table.columns.tolist()
            table = table.sort_values(columns, na_position='first').reset_index(drop=True)
            expected = table if root == reference_root else pd.read_parquet(reference_root / 'tables' / f'{name}.parquet').drop(columns=excluded, errors='ignore')
            if set(expected.columns) != set(columns):
                raise ValueError(f'candidate table columns differ: {name}')
            expected = expected.sort_values(columns, na_position='first').reset_index(drop=True)
            for column in table:
                floating = table[column].dtype.kind == 'f'
                pd.testing.assert_series_equal(expected[column], table[column], check_exact=not floating, rtol=1e-12, atol=1e-9)
            del expected, table
        record['logically_equal'] = True
    accepted = [r for r in runs if r['logically_equal']]
    selected = min(accepted, key=lambda row: row['result']['business_wall_seconds']) if accepted else None
    return dict(schema='c33-runtime-comparison-v2', candidates=runs, selected_root=selected['root'] if selected else None,
                performance_target_seconds=60., complete_candidates=len(accepted),
                acceptance_ready=bool(selected and selected['result'].get('performance_passed')),
                controlled_comparison=False,
                unmeasured_space='candidate inventory only; no claim of global optimum')


def write_selection(comparison, reuse_inventory):
    from run_c33_prescreen import write_json
    if not comparison.get('acceptance_ready'):
        raise ValueError('selection requires complete performance-passed comparison')
    selected = next(row for row in comparison['candidates'] if row['root'] == comparison['selected_root'])
    root = Path(selected['root'])
    if (root / 'SEALED.json').exists():
        raise ValueError('sealed selection is immutable')
    directory = root / 'performance'
    directory.mkdir(parents=True, exist_ok=True)
    write_json(directory / 'resource_comparison.json', comparison)
    write_json(directory / 'execution_candidates.json', dict(candidates=[{
        key: row.get(key) for key in ('root', 'revision', 'runtime_config_hash', 'runtime_config', 'actual_admission', 'cache_policy')}
        for row in comparison['candidates']], selected_root=selected['root']))
    write_json(directory / 'runtime_config.json', selected['runtime_config'])
    write_json(directory / 'resource_snapshot.json', dict(start=selected['resource_snapshot'], terminal=selected.get('guard_resources')))
    (directory / 'reuse_inventory.md').write_bytes(Path(reuse_inventory).read_bytes())
    result = json.loads((root / 'RESULT.json').read_text(encoding='utf-8'))
    result['resource_search_complete'] = True
    write_json(root / 'RESULT.json', result)


def benchmark(n=12000):
    rng = np.random.default_rng(20260909)
    times = np.sort(rng.integers(0, 301, n)).astype(np.int32)
    stocks = rng.integers(0, 8, n)
    qty = rng.choice([100, 137, 200], n)
    sides = rng.choice([-1, 1], n)
    x = 10. ** rng.uniform(-5, 5, n)
    bins, amounts = np.zeros((n, 1), dtype=np.int16), np.ones((n, 2))
    order = np.argsort(stocks, kind='stable')
    starts = np.searchsorted(stocks[order], np.arange(9))
    args = (times, stocks, qty, sides, x, bins, amounts, False, order, starts, 0, 1)
    started = time.perf_counter()
    values, ranks = continuous_scale_layout(x, order, starts)
    preparation = time.perf_counter() - started
    # 编译只用于本工程探针预热，不计作业务验收。
    empty_args = tuple(a[:0] if isinstance(a, np.ndarray) else a for a in args)
    list(continuous_stock_stream(*empty_args, continuous_totals(0, 1, 1), values[:0], ranks[:0], 10000000, True))
    results, observations = [], []
    for indexed in (False, True):
        totals = continuous_totals(n, 1, 1)
        started = time.perf_counter()
        blocks = list(continuous_stock_stream(*args, totals, values, ranks, 10000000, indexed))
        elapsed = time.perf_counter() - started
        results.append((totals, blocks))
        observations.append(dict(indexed=indexed, native_seconds=elapsed,
            including_index_seconds=elapsed + (preparation if indexed else 0)))
    for left, right in zip(results[0][0], results[1][0]):
        np.testing.assert_array_equal(left, right)
    assert len(results[0][1]) == len(results[1][1])
    for left, right in zip(results[0][1], results[1][1]):
        for a, b in zip(left, right):
            np.testing.assert_array_equal(a, b)
    return dict(orders=n, index_preparation_seconds=preparation, observations=observations,
        bitwise_equal=True, cumulative_pairs=int(results[0][0][0][:, :, :, 0].sum()),
        participant_bitmap_bytes=results[0][0][2].nbytes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--orders', type=int, default=12000)
    parser.add_argument('--output-json', type=Path)
    parser.add_argument('--compare-runs', nargs='+', type=Path)
    parser.add_argument('--write-selection', action='store_true')
    parser.add_argument('--reuse-inventory', type=Path)
    args = parser.parse_args()
    result = compare_complete_runs(args.compare_runs) if args.compare_runs else benchmark(args.orders)
    if args.write_selection:
        if not args.compare_runs or args.reuse_inventory is None:
            parser.error('write-selection requires compare-runs and reuse-inventory')
        write_selection(result, args.reuse_inventory)
    payload = json.dumps(result, indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(payload + '\n', encoding='utf-8')
    print(payload)
