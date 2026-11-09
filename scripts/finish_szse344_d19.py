"""Complete D19 Development reporting, final refits and the frozen test."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

import report_szse344_d19 as report
import run_szse344_d19 as run
from run_szse344_d19 import CONTROL, HOT, OUTPUT, SEEDS, w5
from algobench.durable_control import durable_json
from algobench.ml.cohort_scheduler import EvaluationWorkers, run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_data import common_test_end, day_block, index_members
from algobench.ml.szse344_evaluation import checkpoint_summary
from cleanup_wangly_s3 import StorageError
from sirui_trading_window import active_monotonic


INPUTS_SHA = '58d62d684e50c19cef59b1a6bb043905b081196842b56f075fefdcc1ca0a0b2c'
SEGMENTS = (('seen', '2025-10-09', '2026-06-30'), ('unseen', '2026-07-01', None))


class TestCoverageError(ContractError):
    """The signed test input cannot cover the specified common session range."""


def optional(store, name):
    if store.absent(OUTPUT/name):
        return None
    return store.read(name)


def final_jobs(members, data, dates):
    for horizon in w5.HORIZONS:
        for member in members['members'][horizon]:
            uid = f'{horizon}-{member["tree_id"]}'
            candidate = dict(member['candidate'], candidate_id=uid)
            yield dict(id=uid, horizon=horizon, member=member, unit=dict(unit_id=uid, candidates=[candidate]),
                folds=[SimpleNamespace(fold_id=seed, train_dates=dates, validation_dates=[]) for seed in SEEDS],
                block_for=w5.first.block_lookup(data[horizon]), fixed_rounds=member['iteration'],
                seed={seed: seed for seed in SEEDS}, manifest_hash=logical_hash(members))


def final_refits(contract, members, store, cache, monitor, check, data, dates, revision):
    if len(dates) != 425 or dates != sorted(set(dates)):
        raise ContractError('最终重训必须完整使用 425 天 Development')
    previous = optional(store, 'frozen.json')
    if previous is None and optional(store, 'test-inputs.json') is not None:
        raise ContractError('test 已开始但缺少冻结清单，拒绝重新训练')
    jobs = list(final_jobs(members, data, dates))
    receipts = {}
    stage = 'models'
    pending = []
    for job in jobs:
        report.check_time(check)
        remaining = []
        for fold in job['folds']:
            individual = dict(job, id=f'{job["id"]}-{fold.fold_id}', seed=fold.fold_id)
            receipt = run.recover(store, individual, stage, {'model': '.txt'})
            if receipt is None:
                remaining.append(fold)
            else:
                receipts[individual['id']] = receipt
        if remaining:
            pending.append(dict(job, folds=remaining))
    if previous is not None and pending:
        raise ContractError('冻结后缺少模型，拒绝重新训练')
    progress_lock = threading.Lock()
    ledger = w5.first.CpuLedger({j['id']: j['id'] for j in jobs}, check, resident_limit=15)

    def complete(job, result, states):
        if result['censored']:
            return
        for fold, _, (path,) in states:
            report.check_time(check)
            seed = fold.fold_id
            uid = f'{job["id"]}-{seed}'
            local = HOT/(uid+'.txt')
            info = path.save(local)
            model = store.publish(local, OUTPUT/stage/local.name)
            local.unlink()
            receipt = dict(id=uid, member_hash=job['manifest_hash'], iteration=job['fixed_rounds'], seed=seed,
                horizon=job['horizon'], tree_id=job['member']['tree_id'], model=model,
                fit_revision=revision, training_rows=path.training_rows, **info)
            store.put(Path(stage)/(uid+'.json'), receipt)
            with progress_lock:
                receipts[uid] = receipt
                monitor.completed += 1
                durable_json(CONTROL/'progress-models.json', dict(
                    completed=len(receipts), expected=len(jobs)*len(SEEDS), last=uid))
        with progress_lock:
            monitor.rounds += result['model_rounds']

    if pending:
        run_cohort_queue(contract, pending, workers=16, evaluation_workers=8, cohort_window=3, bin_slots=8,
            fold_parallel=True, path_factory=ledger.path_factory(), dataset_cache=cache,
            deadline=check, on_complete=complete, event=ledger.event, runner=run.fixed_cohort)
    expected = [f'{job["id"]}-{seed}' for job in jobs for seed in SEEDS]
    if set(expected) != set(receipts):
        raise w5.W5TimeLimit()
    frozen = dict(status='frozen', member_hash=logical_hash(members), days=dates,
        models=[receipts[uid] for uid in expected], library_sha256=w5.v4.LIBRARY_SHA)
    if previous is not None and previous != frozen:
        raise ContractError('已冻结模型身份不同')
    store.put('frozen.json', frozen)
    return frozen


def test_inventory():
    v4 = w5.v4
    collection = v4.read_json(v4.V3/'collection.json', v4.COLLECTION_SHA)
    source = collection['feature_source']
    feature = v4.read_json(Path(source['path']), source['sha256'])
    old = v4.read_json(v4.sources.OUTPUT/'inputs.json', INPUTS_SHA)
    by_factor = {r['date']: r for r in feature['days']}
    by_label = {r['date']: r for r in collection['days']}
    calendar = old['calendar']
    if (not collection['complete'] or calendar != sorted(set(calendar))
            or len(by_factor) != len(feature['days']) or len(by_label) != len(collection['days'])):
        raise TestCoverageError('test 输入签收清单未完成或日期重复')
    try:
        end = common_test_end(by_factor, by_label, calendar, completed_through=calendar[-1])
    except ContractError as error:
        raise TestCoverageError(str(error)) from error
    days = [d for d in calendar if '2025-10-09' <= d <= end]
    if end < '2026-07-01' or not days or any(
            not {'morning', 'close'} <= by_label[d]['artifacts'].keys() for d in days):
        raise TestCoverageError('test 两段或两个周期标签覆盖不足')
    return end, days, by_factor, by_label, feature['columns'], old['constituents']


def prepare_test(days, by_factor, by_label, columns, check):
    def load(day):
        report.check_time(check)
        read = w5.v4.sources.read_frame
        def read_signed(record):
            try:
                return read(record)
            except FileNotFoundError as error:
                raise TestCoverageError(f'{day} 签收载荷缺失：{record["path"]}') from error
            except StorageError as error:
                if error.status != 404:
                    raise
                raise TestCoverageError(f'{day} 签收载荷缺失：{record["path"]}') from error

        feature = by_factor[day]['artifacts']['features']
        panel = read_signed(dict(feature, path=feature.get('persistent_path', feature['path'])))
        blocks = {}
        for horizon in w5.HORIZONS:
            labels = read_signed(by_label[day]['artifacts'][horizon])
            if not labels.date.eq(day).all() or not labels.horizon.eq(horizon).all() or not panel.date.eq(day).all():
                raise TestCoverageError(f'{day} {horizon} 特征或标签日期身份不同')
            try:
                blocks[horizon] = day_block(panel, labels, columns)
            except ContractError as error:
                raise TestCoverageError(f'{day} {horizon} {error}') from error
        return blocks
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(load, days))


def test_predictions(models, blocks, check):
    import lightgbm as lgb

    matrix = np.ascontiguousarray(np.concatenate([b.features for b in blocks]))
    def predict(receipt):
        report.check_time(check)
        with TemporaryDirectory(dir=HOT/'reads', prefix='frozen-') as temp:
            local = Path(temp)/'model.txt'
            report.stage_object(receipt['model'], local)
            model = lgb.Booster(model_file=str(local))
            if model.current_iteration() != receipt['actual_trees']:
                raise ContractError('冻结模型轮数回读不同')
            scores = model.predict(matrix, num_threads=1)
            if scores.shape != (matrix.shape[0],) or not np.isfinite(scores).all():
                raise ContractError('test 预测行数或数值异常')
            return scores
    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(predict, models))


def test_segment(store, check, frozen_hash, horizon, segment, blocks, models, subsets, controls):
    name = Path('test')/f'{horizon}-{segment}.json'
    previous = optional(store, name)
    target = OUTPUT/'test'/f'{horizon}-{segment}.parquet'
    if previous is not None:
        if (previous['frozen_hash'] != frozen_hash or previous['prediction']['path'] != str(target)
                or w5.ObjectPublication.for_path(target).readback_sha256(target) != previous['prediction']['sha256']):
            raise ContractError('test 已签收预测或冻结清单身份不同')
        return previous
    scores = test_predictions(models, blocks, check)
    scaled = [np.asarray(row, dtype=np.float32) for row in scores]
    ensemble = np.mean(scaled, axis=0, dtype=np.float64)
    keys = report.keys_for_blocks(blocks)
    table = keys.append_column('ensemble', pa.array(ensemble, type=pa.float64()))
    for receipt, values in zip(models, scaled, strict=True):
        table = table.append_column(receipt['id'], pa.array(values, type=pa.float32()))
    report.check_time(check)
    local = HOT/target.name
    pq.write_table(table, local, compression='zstd')
    prediction = store.publish(local, target)
    local.unlink()
    candidate = {'family': 'regression'}

    def one(pair):
        report.check_time(check)
        receipt, predictions = pair
        totals, _ = evaluator.evaluate(candidate, report.split_scores(predictions, blocks), blocks, subsets=subsets)
        return dict(id=receipt['id'], tree_id=receipt['tree_id'], seed=receipt['seed'],
            iteration=receipt['iteration'], metrics=checkpoint_summary(totals))

    with EvaluationWorkers(8, 16) as evaluator, ThreadPoolExecutor(max_workers=8) as pool:
        individual = list(pool.map(one, zip(models, scores, strict=True)))
    row = dict(horizon=horizon, segment=segment, frozen_hash=frozen_hash,
        start=str(blocks[0].trade_date), end=str(blocks[-1].trade_date), days=len(blocks),
        models=individual, prediction=prediction, prediction_rows=table.num_rows,
        ensemble=report.score_report(blocks, report.split_scores(ensemble, blocks), subsets, controls=controls))
    report.check_time(check)
    store.put(name, row)
    durable_json(CONTROL/'progress-test.json', dict(horizon=horizon, segment=segment, days=len(blocks)))
    return row


def run_test(store, frozen, check):
    end, days, factor, label, columns, constituent = test_inventory()
    snapshots = w5.v4.sources.read_frame(dict(constituent, path=constituent.get('persistent_path', constituent['path'])))
    subsets = {name: {day: index_members(snapshots, day, code) for day in days}
               for name, code in (('zz500', '000905.XSHG'), ('zz1000', '000852.XSHG'))}
    frozen_hash = logical_hash(frozen)
    store.put('test-inputs.json', dict(end=end, days=days, constituent=constituent,
        input_hash=w5.v4.COLLECTION_SHA, calendar_binding=INPUTS_SHA, frozen_hash=frozen_hash))
    controls = report.industry_and_size(days)
    rows = []
    for segment, start, stop in SEGMENTS:
        report.check_time(check)
        selected = [d for d in days if start <= d <= (stop or end)]
        data = prepare_test(selected, factor, label, columns, check)
        for horizon in w5.HORIZONS:
            report.check_time(check)
            models = [r for r in frozen['models'] if r['horizon'] == horizon]
            if len(models) != 25:
                raise ContractError('每周期必须使用 25 个冻结模型')
            rows.append(test_segment(store, check, frozen_hash, horizon, segment,
                [blocks[horizon] for blocks in data], models, subsets, controls))
    return dict(status='complete', end=end, days=len(days), frozen_hash=frozen_hash,
                controls=controls[2], rows=rows, training_calls=0)


@contextmanager
def meter(phase, monitor):
    before_wall, before_cpu = active_monotonic(), monitor.read_cpu()
    try:
        yield
    finally:
        wall = active_monotonic()-before_wall
        cpu = monitor.read_cpu()-before_cpu
        print(json.dumps(dict(event='d19_phase_resources', phase=phase, active_seconds=wall,
                              cpu_seconds=cpu, effective_cores=cpu/wall if wall > 0 else None)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--members-hash', required=True)
    parser.add_argument('--prior-seconds', type=float, required=True)
    args = parser.parse_args()
    with run.execution(args, phase='finish') as (contract, members, store, cache, monitor, check):
        with meter('development_inputs', monitor):
            data, folds, source = w5.v4.prepare(contract, full_development=True)
        with meter('T3', monitor):
            development = optional(store, 'development.json')
            if development is None:
                subsets, _ = w5.v4.prepare_subsets(folds)
                development = report.development_report(store, members, data, folds, subsets, check)
                store.put('development.json', development)
            if development['members_hash'] != args.members_hash or development['status'] != 'complete':
                raise ContractError('Development 结果与冻结成员不符')
        with meter('T4', monitor):
            frozen = final_refits(contract, members, store, cache, monitor, check, data,
                                  source['development_dates'], args.revision)
        del data
        report.check_time(check)
        with meter('T5', monitor):
            previous = optional(store, 'test.json')
            if previous is None:
                try:
                    result = run_test(store, frozen, check)
                except TestCoverageError as error:
                    durable_json(CONTROL/'test-coverage-stop.json', dict(status='test_input_coverage', reason=str(error)))
                    raise
                store.put('test.json', result)
            elif previous['frozen_hash'] != logical_hash(frozen):
                raise ContractError('已完成 test 与冻结清单不符')



if __name__ == '__main__':
    main()
