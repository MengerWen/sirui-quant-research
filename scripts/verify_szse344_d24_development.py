"""Verify all registered D24 Development returns and measure seed-only noise."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import combinations
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd
import pyarrow as pa

import complete_szse344_d23 as d23
import recompute_szse344_absolute_returns as d20
import report_szse344_d19 as report
from algobench.ml.cohort_scheduler import EvaluationWorkers
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_comparison_metrics import paired_hac
from algobench.ml.szse344_evaluation import evaluate_checkpoint
from verify_szse344_d24_baseline import REPORTS, STEM, d19, w5


TASK = 'szse344-d24-p1-gate'
SERIES = ['date', 'strategy', 'q']


def registered_inputs():
    baseline = json.loads((REPORTS / (STEM + 'baseline-registration.json')).read_text(encoding='utf-8'))
    provenance = baseline['provenance']
    identity = baseline['identity']
    docs = {Path(row['path']).name: row for row in provenance['source_documents']}
    members, oof = (w5.v4.read_json(Path(docs[name]['path']), docs[name]['sha256'])
                    for name in ('members.json', 'oof.json'))
    expected = {row['id']: row for row in baseline['objects'] if row['kind'] == 'oof_prediction'}
    keys = ('id', 'horizon', 'tree_id', 'iteration', 'seed', 'path', 'sha256', 'bytes')
    actual = {
        row['id']: tuple((row['prediction'] if key in ('path', 'sha256', 'bytes') else row)[key]
                         for key in keys)
        for row in oof['receipts']
    }
    if (len(expected) != 50 or len(oof['receipts']) != 50
            or actual != {uid: tuple(row[key] for key in keys) for uid, row in expected.items()}
            or oof['members_hash'] != identity['members_logical_hash']
            or logical_hash(members) != identity['members_logical_hash']
            or members['contract_hash'] != identity['contract_hash']
            or members['input_hash'] != identity['input_hash']
            or w5.v4.COLLECTION_SHA != identity['input_hash']):
        raise ContractError('Registered OOF and member identities differ')
    contract = d19.load_contract(d19.V2_CONFIG)
    legacy = d19.V2_CONFIG.parent / contract.config['legacy_config']
    if subprocess.run(['git', 'diff', '--quiet', baseline['code_revisions']['T2_oof'], '--',
                       str(d19.V2_CONFIG), str(legacy)]).returncode:
        raise ContractError('Frozen training configuration differs')
    collection = w5.v4.read_json(w5.v4.V3/'collection.json', identity['input_hash'])
    folds = contract.folds(collection['development'])
    days = [str(day) for fold in folds for day in fold.validation_dates]
    if (len(folds) != 15 or len(days) != 308 or len(set(days)) != 308
            or days != sorted(days) or days[-1] > '2025-09-30'):
        raise ContractError('Frozen Development OOF calendar differs')
    return baseline, members, oof['receipts'], contract, collection, days


def references(baseline, horizon):
    provenance = baseline['provenance']['d23']
    evidence = json.loads((REPORTS / provenance['evidence']).read_text(encoding='utf-8'))
    if (evidence['result_receipt'] != provenance['summary']
            or evidence['result']['daily'] != provenance['daily']):
        raise ContractError('D23 publication identity differs')
    signed = next(row for row in evidence['result']['groups']
                  if row['stage'] == 'development' and row['horizon'] == horizon)
    source = json.loads((REPORTS / (STEM + 'absolute-returns-evidence.json')).read_text(encoding='utf-8'))
    group = next(row for row in source['evaluation']
                 if row['stage'] == 'development' and row['horizon'] == horizon)
    expected = {row['path']: {key: row[key] for key in ('path', 'sha256', 'bytes')}
                for row in baseline['objects'] if row['kind'] == 'd20_daily'
                and Path(row['path']).name == f'development-{horizon}.parquet'}
    if expected != {group['daily']['path']: group['daily']} or signed['source'] != group['daily']:
        raise ContractError('D20 Development daily source identity differs')

    # D23 signed daily storage combines Development and test. Rebuild its Development
    # partition with the exact published reducer and check the signed partition receipt.
    rebuilt, allocation = d23.reduce_group(group, baseline['coverage']['oof'])
    if logical_hash(rebuilt) != logical_hash(signed):
        raise d19.ReplayMismatch(f'{horizon}: reconstructed D23 partition differs from its signed summary')
    absolute = w5.v4.sources.read_frame(group['daily'], columns=d23.COLUMNS)
    long = absolute.loc[absolute.strategy.eq('L') & absolute.subset.eq('all') & ~absolute.neutralized]
    both = allocation.loc[allocation.subset.eq('all') & ~allocation.neutralized].assign(strategy='A')
    return pd.concat([long, both.rename(columns={'A': 'value'})], ignore_index=True)[
        ['model', *SERIES, 'value']], dict(source=group['daily'], d23=provenance,
        d23_partition_logical_hash=logical_hash(signed), d23_direct_daily_read=False)


def compare_daily(observed, expected):
    values = observed.set_index(SERIES)['value'].sort_index()
    reference = expected.set_index(SERIES)['value'].sort_index()
    rows = {}
    for side in ('L', 'A'):
        left = values.xs(side, level='strategy')
        right = reference.xs(side, level='strategy')
        if not left.index.is_unique or not left.index.equals(right.index):
            rows[side] = dict(rows=len(right), matching=0, identity_mismatch=True)
            continue
        l, r = (series.to_numpy(dtype=np.float64) for series in (left, right))
        differs = (l.view(np.uint64) != r.view(np.uint64)) & ~(np.isnan(l) & np.isnan(r))
        count = int(differs.sum())
        rows[side] = dict(rows=len(r), matching=len(r)-count)
        if count:
            indices = np.flatnonzero(differs)
            rows[side]['samples'] = [
                dict(date=left.index[i][0], q=float(left.index[i][1]),
                     actual=float(l[i]) if np.isfinite(l[i]) else None,
                     expected=float(r[i]) if np.isfinite(r[i]) else None)
                for i in indices[:5]
            ]
            finite = differs & np.isfinite(l) & np.isfinite(r)
            rows[side]['max_finite_difference'] = float(np.abs(l[finite]-r[finite]).max()) if finite.any() else None
    return rows


def seed_groups(seeds, k):
    groups = list(combinations(seeds, k))
    pairs = [(left, right) for left, right in combinations(groups, 2) if set(left).isdisjoint(right)]
    return groups, pairs


def seed_noise(series, seeds):
    results = {}
    for side in ('L', 'A'):
        counts, dispersion = {}, {}
        for k in (1, 2):
            _, pairs = seed_groups(seeds, k)
            rows = []
            for left, right in pairs:
                statistics = paired_hac(series[left][side], series[right][side], lags=(5,))
                rows.append(dict(old=left, new=right, n=statistics['n'],
                                 mean_bp=statistics['mean']*1e4, hac_se_bp=statistics['lags']['5']['se']*1e4))
            deltas = np.array([row['mean_bp'] for row in rows])
            dispersion[k] = float(deltas.std(ddof=1))
            counts[str(k)] = dict(pairs=rows, median_abs_bp=float(np.median(np.abs(deltas))),
                                  max_abs_bp=float(np.max(np.abs(deltas))), sd_bp=dispersion[k])
        full = series['ensemble'][side]
        results[side] = dict(groups=counts, full_mean_bp=float(np.nanmean(full)*1e4),
            full_days=int(np.isfinite(full).sum()),
            variance_ratio_2_to_1=(dispersion[2]/dispersion[1])**2 if dispersion[1] else None,
            projected_sd_k5_bp={str(k): dispersion[k]*np.sqrt(k/5) for k in (1, 2)})
    return results


def evaluate_tasks(blocks, items, workers, *, core_only=False):
    def one(item):
        name, scores = item
        _, daily = evaluator.evaluate({'family': 'regression'}, report.split_scores(scores, blocks),
                                      blocks, a_allocation='d23')
        rows = pd.DataFrame(daily)
        if core_only:
            core = rows.loc[rows.q.eq(.05)].pivot(index='date', columns='strategy', values='value')
            return name, {side: core[side].to_numpy() for side in ('L', 'A')}
        return name, rows[['date', 'strategy', 'q', 'value']]
    with EvaluationWorkers(workers, 16, evaluator=evaluate_checkpoint) as evaluator:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return dict(pool.map(one, items))


def gate(hot):
    baseline, members, receipts, _, collection, days = registered_inputs()
    labels = {row['date']: row for row in collection['days'] if row['date'] in days}
    seeds = tuple(members['seeds'])
    if seeds != tuple(d19.SEEDS):
        raise ContractError('Frozen seeds differ')
    w5.v4.sources.HOT = hot
    (hot/'reads').mkdir()
    matched, noise, frozen = {}, {}, {}
    for horizon in w5.HORIZONS:
        started = perf_counter()
        selected = [row for row in receipts if row['horizon'] == horizon]
        if len(selected) != 25 or any(len({r['tree_id'] for r in selected if r['seed'] == seed}) != 5
                                     for seed in seeds):
            raise ContractError('Frozen OOF member coverage differs')
        first = w5.v4.sources.read_frame(selected[0]['prediction'], columns=['date', 'code'])
        blocks = d20.load_blocks(first, days, horizon, labels)
        keys = report.keys_for_blocks(blocks)
        with ThreadPoolExecutor(max_workers=8) as pool:
            predictions = list(pool.map(partial(report.read_oof, expected=keys), selected))
        full = np.mean(predictions, axis=0, dtype=np.float64)
        vectors = [(r['id'], values) for r, values in zip(selected, predictions, strict=True)]
        expected, reference = references(baseline, horizon)
        daily = evaluate_tasks(blocks, [*vectors, ('ensemble', full)], 16)
        if set(expected.model) != daily.keys() or len(expected) != len(days)*26*8:
            raise ContractError('Signed Development daily coverage differs')
        results = {name: compare_daily(rows, expected.loc[expected.model.eq(name)])
                   for name, rows in daily.items()}
        matched[horizon] = dict(days=len(days), members=len(selected), prediction_rows=len(keys),
            comparison=results, reference=reference, seconds=perf_counter()-started)
        emit('gate_horizon', horizon=horizon, **matched[horizon])
        frozen[horizon] = (blocks, selected, predictions, full)
    passed = all(check['matching'] == check['rows'] for part in matched.values()
                 for group in part['comparison'].values() for check in group.values())
    emit('gate_complete', passed=passed)
    if not passed:
        return False
    for horizon, (blocks, selected, predictions, full) in frozen.items():
        started = perf_counter()
        vectors = [('ensemble', full)]
        for k in (1, 2):
            groups, _ = seed_groups(seeds, k)
            for group in groups:
                subset = [score for row, score in zip(selected, predictions, strict=True) if row['seed'] in group]
                if len(subset) != k*5:
                    raise ContractError('Seed subensemble member coverage differs')
                vectors.append((group, np.mean(subset, axis=0, dtype=np.float64)))
        series = evaluate_tasks(blocks, vectors, 16, core_only=True)
        noise[horizon] = seed_noise(series, seeds)
        emit('seed_noise_horizon', horizon=horizon, result=noise[horizon], seconds=perf_counter()-started)
    emit('complete', gate=matched, noise=noise, historical=baseline['seed_variation'],
         sql_queries=0, test_payloads_read=0, training_calls=0)
    return True


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), ensure_ascii=False, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1007 or revision != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all']).strip()):
        raise ContractError('D24 gate requires the published clean wangly revision')
    scope = w5.queue.scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if (quota != 16*period or int((scope/'memory.max').read_text()) > 100 << 30
            or int((scope/'memory.swap.max').read_text())):
        raise ContractError('D24 gate requires 16 cores, at most 100 GiB and zero swap')
    if w5.v4.other_computations(task=TASK) or shutil.disk_usage('/tmp').free < 8 << 30:
        raise ContractError('wangly is occupied or lacks hot capacity')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    with TemporaryDirectory(prefix='wangly-'+TASK+'-') as temp:
        return 0 if gate(Path(temp)) else 3


if __name__ == '__main__':
    raise SystemExit(main())
