"""Verify the frozen D24 comparator on the first Development fold."""
from __future__ import annotations

import argparse
from functools import partial
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

import numpy as np
import pandas as pd
import pyarrow as pa

import report_szse344_d19 as report
import run_szse344_d19 as d19
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_evaluation import evaluate_checkpoint
from algobench.ml.szse344_runtime import NativePath
from complete_szse344_d23 import daily_a


TASK = 'szse344-d24-p0'
REPORTS = Path(__file__).resolve().parents[1] / 'reports/2026-11'
STEM = '2026-11-08-model-szse344-'
w5 = d19.w5


def verify_objects(records):
    for record in records:
        path = Path(record['path'])
        store = w5.ObjectPublication.for_path(path)
        if (store.object_size(path) != record['bytes']
                or store.readback_sha256(path) != record['sha256']):
            raise ContractError(f'已登记的基准对象身份不同：{path}')
    return dict(objects=len(records), bytes=sum(r['bytes'] for r in records))


def equal_scores(observed, expected, keys):
    if observed.dtype != np.float32 or expected.dtype != np.float32 or observed.shape != expected.shape:
        raise ContractError('基准保存精度或维度不同')
    different = observed.view(np.uint32) != expected.view(np.uint32)
    if different.any():
        delta = np.abs(observed.astype(float) - expected)
        first = int(np.flatnonzero(different)[0])
        identity = {column: keys[column][first].as_py() for column in ('date', 'code')}
        raise d19.ReplayMismatch(
            f'基准 float32 不同：{int(different.sum())}/{len(different)}，'
            f'最大绝对差 {delta.max():.17g}，首个 {identity}，'
            f'原 {expected[first]:.9g}，复现 {observed[first]:.9g}')


def verify_daily(scores, blocks, d20, d23, model):
    _, daily = evaluate_checkpoint(
        {'family': 'regression'}, report.split_scores(scores, blocks), blocks, a_allocation='d23')
    actual = pd.DataFrame(daily).set_index(['date', 'strategy', 'q']).sort_index()
    old = d20.loc[d20.model.eq(model)].set_index(['date', 'strategy', 'q']).sort_index()
    new = d23.loc[d23.model.eq(model)].assign(strategy='A').set_index(['date', 'strategy', 'q']).sort_index()
    checks = []
    for strategy, expected in [('L', old['value']), ('A', new['A'])]:
        mask = actual.index.get_level_values('strategy') == strategy
        obtained = actual.loc[mask, 'value']
        target = expected.loc[expected.index.get_level_values('strategy') == strategy]
        if not obtained.index.equals(target.index):
            raise ContractError(f'{model} {strategy} 签收逐日键不同')
        left, right = obtained.to_numpy(dtype=float), target.to_numpy(dtype=float)
        different = (left.view(np.uint64) != right.view(np.uint64)) & ~(np.isnan(left) & np.isnan(right))
        if different.any():
            first = int(np.flatnonzero(different)[0])
            raise d19.ReplayMismatch(
                f'{model} {strategy} 不同：{int(different.sum())}/{len(different)}，'
                f'首个 {obtained.index[first]}，原 {right[first]:.17g}，复现 {left[first]:.17g}')
        checks.append(dict(model=model, strategy=strategy, matched_days_by_quantile=len(left)))
    return checks


def verify(temp):
    started = perf_counter()
    baseline = json.loads((REPORTS / (STEM + 'baseline-registration.json')).read_text(encoding='utf-8'))
    evidence = json.loads((REPORTS / (STEM + 'absolute-returns-evidence.json')).read_text(encoding='utf-8'))
    provenance = baseline['provenance']
    predictions = [r for r in baseline['objects'] if r['kind'] == 'oof_prediction']
    d20_objects = [r for r in baseline['objects'] if r['kind'] == 'd20_daily'
                   and Path(r['path']).name.startswith('development-')]
    registered = [*predictions, *d20_objects, provenance['d20_result'],
                  provenance['d23']['summary'], provenance['d23']['daily']]
    readback = verify_objects(registered)
    print(json.dumps(dict(event='readback', **readback, seconds=perf_counter()-started)), flush=True)

    documents = {Path(r['path']).name: r for r in provenance['source_documents']}
    members_object = documents['members.json']
    oof_object = documents['oof.json']
    members = w5.v4.read_json(Path(members_object['path']), members_object['sha256'])
    oof = w5.v4.read_json(Path(oof_object['path']), oof_object['sha256'])
    identity = baseline['identity']
    contract = d19.load_contract(d19.V2_CONFIG)
    current_contract_hash = contract.contract_hash()
    registered_t2 = baseline['code_revisions']['T2_oof']
    repo = REPORTS.parents[1]
    # The registered hash includes the historical evaluation source bytes.
    # The D24 entry point has its own execution identity even for the same fit.
    config_dir = d19.V2_CONFIG.parent
    config_paths = [d19.V2_CONFIG.relative_to(repo), (config_dir / contract.config['legacy_config']).relative_to(repo)]
    if (logical_hash(members) != identity['members_logical_hash']
            or oof['members_hash'] != identity['members_logical_hash']
            or members['contract_hash'] != identity['contract_hash']
            or members['input_hash'] != identity['input_hash']
            or w5.v4.COLLECTION_SHA != identity['input_hash']
            or subprocess.run(['git', 'diff', '--quiet', registered_t2, '--', *map(str, config_paths)]).returncode):
        raise ContractError('基准成员、预测或输入合同身份不同')
    member_parameters = [
        dict(horizon=h, tree_id=m['tree_id'], rounds=m['iteration'],
             **{key: m['candidate'][key] for key in
                ('feature_fraction', 'bagging_fraction', 'bagging_freq', 'bagging_by_query')})
        for h, group in members['members'].items() for m in group
    ]
    contract_hashes = dict(signed=identity['contract_hash'], execution=current_contract_hash)
    print(json.dumps(dict(event='members', parameters=member_parameters, contract_hashes=contract_hashes)), flush=True)

    collection = w5.v4.read_json(w5.v4.V3/'collection.json', identity['input_hash'])
    folds = contract.folds(collection['development'])
    first_fold = folds[0]
    horizon = 'morning'
    member = members['members'][horizon][0]
    seed = d19.SEEDS[0]
    job_id = f'{horizon}-{member["tree_id"]}-{seed}'
    selected = [r for r in oof['receipts'] if r['horizon'] == horizon]
    registered_by_id = {r['id']: r for r in predictions}
    if len(selected) != 25 or any(
            any(r['prediction'][k] != registered_by_id[r['id']][k] for k in ('path', 'sha256', 'bytes'))
            for r in selected):
        raise ContractError('OOF 收据与登记对象不同')

    w5.v4.sources.HOT = temp
    (temp / 'reads').mkdir()
    t0 = perf_counter()
    data, folds, source = w5.v4.prepare(
        contract, full_development=True, fold_ids=(first_fold.fold_id,), horizons=(horizon,), workers=4)
    fold, = folds
    subsets, _ = w5.v4.prepare_subsets(folds)
    valid = [data[horizon][str(day)] for day in fold.validation_dates]
    keys = report.keys_for_blocks(valid)
    days = [str(day) for day in fold.validation_dates]
    print(json.dumps(dict(event='inputs', fold=fold.fold_id, train_days=len(fold.train_dates),
        validation_days=len(days), validation_rows=len(keys), feature_bytes=source['feature_bytes'],
        seconds=perf_counter()-t0)), flush=True)

    # Verify each source before using only the selected fold from its saved vector.
    keys_frame = keys.to_pandas()
    saved = {}
    for row in selected:
        frame = w5.v4.sources.read_frame(row['prediction'])
        bounded = frame.loc[frame.date.isin(days)].reset_index(drop=True)
        if (len(frame) != row['prediction_rows'] or bounded.score.dtype != np.float32
                or not np.isfinite(bounded.score).all()
                or any(not np.array_equal(bounded[k], keys_frame[k]) for k in ('date', 'code'))):
            raise ContractError(f'{row["id"]} 的预测键或精度不同')
        saved[row['id']] = bounded.score.to_numpy()

    started_fit, started_cpu = perf_counter(), process_time()
    candidate = dict(member['candidate'], candidate_id=job_id)
    unit = dict(unit_id=job_id, candidates=[candidate])
    cache = w5.DatasetCache(temp/'bins', members['input_hash'], bin_threads=8, temporary_root=temp)
    cache.check_fields = w5.restore_current_weights
    try:
        result, states = d19.fixed_cohort(contract, unit, folds, w5.first.block_lookup(data[horizon]),
            manifest_hash=identity['members_logical_hash'], threads=1, workers=1,
            path_factory=partial(NativePath, memory_limit=15 << 30), subsets=subsets,
            dataset_cache=cache, fixed_rounds=member['iteration'], seed=seed)
        observed = d19.prediction_table(states, result['predictions'])
        for _, _, paths in states:
            for path in paths:
                path.close()
        fit = dict(wall_seconds=perf_counter()-started_fit, cpu_seconds=process_time()-started_cpu,
                   rounds=member['iteration'], cache=cache.summary())
    finally:
        cache.close()
    print(json.dumps(dict(event='bounded_fit', **fit)), flush=True)

    if any(not np.array_equal(observed[k].to_numpy(), keys[k].to_numpy()) for k in ('date', 'code')):
        raise ContractError('复现预测键不同')
    equal_scores(observed['score'].to_numpy(), saved[job_id], keys)
    reference = d19.source_payload(member['source'])
    rows = d19.verify_replay([r for r in reference['records'] if r['fold_id'] == fold.fold_id],
                            result['records'], member['iteration'])

    group = next(g for g in evidence['evaluation'] if g['stage'] == 'development' and g['horizon'] == horizon)
    daily20 = w5.v4.sources.read_frame(group['daily'])
    daily20 = daily20.loc[daily20.date.isin(days) & daily20.subset.eq('all') & ~daily20.neutralized]
    daily23 = w5.v4.sources.read_frame(provenance['d23']['daily'])
    daily23 = daily23.loc[daily23.stage.eq('development') & daily23.horizon.eq(horizon)
                         & daily23.date.isin(days) & daily23.subset.eq('all') & ~daily23.neutralized]
    # Independently verify that the saved D23 series comes from the signed D20 half legs.
    left = daily20.loc[daily20.strategy.eq('A')].sort_values(['date', 'model', 'q'])
    right = daily23.sort_values(['date', 'model', 'q'])
    np.testing.assert_array_equal(left[['date', 'model', 'q']], right[['date', 'model', 'q']])
    np.testing.assert_array_equal(daily_a(left)[0], right.A)
    ensemble = np.mean(list(saved.values()), axis=0, dtype=np.float64)
    daily = verify_daily(observed['score'].to_numpy(), valid, daily20, daily23, job_id)
    daily += verify_daily(ensemble, valid, daily20, daily23, 'ensemble')
    return dict(status='pass', id=job_id, fold=fold.fold_id, days=days, float32_rows=len(keys),
                native_replay_rows=rows, daily=daily, seconds=perf_counter()-started,
                fit=fit, signed_objects=readback, parameters=member_parameters, contract_hashes=contract_hashes,
                sql_queries=0, test_payloads_read=0, result_root_writes=0)


def main():
    import lightgbm as lgb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1007 or revision != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all']).strip()
            or os.environ.get('MALLOC_ARENA_MAX') != '2'
            or w5.sha256(lgb.basic._LIB._name) != w5.v4.LIBRARY_SHA):
        raise ContractError('有界复现的账户、代码或原生库身份不同')
    scope = w5.queue.scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if quota > 4*period or int((scope/'memory.max').read_text()) > 16 << 30 or int((scope/'memory.swap.max').read_text()):
        raise ContractError('有界复现超过 4 核、16 GiB、swap 0')
    if w5.v4.other_computations(task=TASK) or shutil.disk_usage('/tmp').free < 8 << 30:
        raise ContractError('wangly 有活动计算或有界复现热空间不足')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    with TemporaryDirectory(prefix='wangly-'+TASK+'-') as temp:
        outcome = verify(Path(temp))
    print(json.dumps(dict(event='complete', revision=revision, **outcome)), flush=True)


if __name__ == '__main__':
    main()
