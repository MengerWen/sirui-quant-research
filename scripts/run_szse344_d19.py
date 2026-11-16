"""Run the frozen D19 seeds in the W5 execution envelope."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
import uuid

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

import run_szse344_w5 as w5
from select_szse344_d19 import SEEDS, SOURCE_EVIDENCE, source_payload
from algobench.durable_control import durable_json
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import V2_CONFIG, immutable_json, load_contract
from algobench.ml.szse344_evaluation import checkpoint_summary, evaluate_excess_checkpoint as evaluate_checkpoint
from algobench.ml.szse344_runtime import check_memory, sha256
from algobench.ml.szse344_search import checkpoints
from sirui_trading_window import ActiveTimer, active_monotonic


TASK = 'szse344-selection-test-20261107'
CONTROL = w5.CONTROL.with_name(TASK)
HOT = w5.HOT.with_name('wangly-' + TASK)
OUTPUT = w5.OUTPUT.with_name(TASK)
LIMIT = 5 * 3600


class ReplayMismatch(ContractError):
    """The original seed has different signed accumulators."""


def accumulation_rows(records, iteration):
    result = {}
    for row in records:
        if row['iteration'] != iteration:
            continue
        key = (row['fold_id'], row['subset'], row['strategy'], row['q'])
        if key in result:
            raise ContractError('折累计量键重复')
        result[key] = row
    return result


def verify_replay(reference, observed, iteration):
    left = accumulation_rows(reference, iteration)
    right = accumulation_rows(observed, iteration)
    if not left or left.keys() != right.keys():
        raise ReplayMismatch('原种子的折或指标覆盖不同')
    for key, expected in left.items():
        actual = right[key]
        # 早期 W5 签收未包含 S7。原始字段全部按 IEEE 754 可逆编码核对。
        if any(field not in actual or w5.first.encoded(value) != w5.first.encoded(actual[field])
               for field, value in expected.items()):
            fields = [f for f, v in expected.items()
                      if f not in actual or w5.first.encoded(v) != w5.first.encoded(actual[f])]
            raise ReplayMismatch(f'{key} 轮次 {iteration} 累计量不同：{fields}')
    return len(left)


def fixed_cohort(contract, unit, folds, block_for, *, manifest_hash, threads, workers,
                 path_factory, subsets, dataset_cache, fixed_rounds, seed, fold_parallel=False,
                 checkpoint_evaluator=..., pipeline_folds=False):
    candidate, = unit['candidates']
    if fixed_rounds not in checkpoints(candidate['learning_rate'], candidate['max_boost_round']):
        raise ContractError('固定轮数须来自冻结检查点')
    if checkpoint_evaluator is ...:
        checkpoint_evaluator = evaluate_checkpoint
    def initialize(fold):
        train = [block_for(d) for d in fold.train_dates]
        valid = [block_for(d) for d in fold.validation_dates]
        fold_seed = seed[fold.fold_id] if isinstance(seed, dict) else seed
        path = path_factory(contract, candidate, train, valid, threads=threads,
                            dataset_cache=dataset_cache, seed=fold_seed)
        check_memory(w5.MEMORY_LINE)
        return fold, valid, [path]

    def evaluate(state):
        fold, valid, (path,) = state
        try:
            scores = path.advance(fixed_rounds)
        finally:
            if pipeline_folds:
                path.close()
        if not valid or checkpoint_evaluator is None:
            return fold.fold_id, scores, []
        rows, _ = checkpoint_evaluator(candidate, scores, valid, subsets=subsets)
        return fold.fold_id, scores, [dict(**r, fold_id=fold.fold_id, iteration=fixed_rounds) for r in rows]

    if pipeline_folds:
        states, pending = [], []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='fixed-fold') as pool:
            for fold in folds:
                states.append(initialize(fold))
                pending.append(pool.submit(evaluate, states[-1]))
            batches = [task.result() for task in pending]
    elif fold_parallel:
        states = [initialize(fold) for fold in folds]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            batches = list(pool.map(evaluate, states))
    else:
        states = [initialize(fold) for fold in folds]
        batches = [evaluate(state) for state in states]
    records = [r for _, _, rows in batches for r in rows]
    return dict(status='development_complete', unit_id=unit['unit_id'], manifest_hash=manifest_hash,
        stopped_iteration=fixed_rounds, stop_reason='fixed_rounds', records=records,
        checkpoint_curve=[dict(iteration=fixed_rounds, metrics=checkpoint_summary(records))],
        predictions={fold_id: [scores] for fold_id, scores, _ in batches}), states


def prediction_cohort(*args, **kwargs):
    return fixed_cohort(*args, checkpoint_evaluator=None, pipeline_folds=True, **kwargs)


def member_jobs(members, data, folds, subsets, *, comparison=None, horizons=w5.HORIZONS):
    manifest_hash = logical_hash(members)
    if comparison is not None:
        manifest_hash = logical_hash(dict(members=manifest_hash, comparison=comparison))
    for horizon in horizons:
        for member in members['members'][horizon]:
            for seed in SEEDS:
                candidate = dict(member['candidate'])
                if comparison is not None:
                    candidate['categorical_indices'] = comparison['categorical_indices']
                job_id = f'{horizon}-{member["tree_id"]}-{seed}'
                candidate['candidate_id'] = job_id
                unit = dict(unit_id=job_id, candidates=[candidate])
                yield dict(id=job_id, unit=unit, horizon=horizon, member=member,
                    seed=seed, fixed_rounds=member['iteration'], folds=folds,
                    block_for=w5.first.block_lookup(data[horizon]), subsets=subsets,
                    manifest_hash=manifest_hash,
                    **({'comparison': comparison} if comparison is not None else {}))


def prediction_table(states, scores):
    columns = {'date': [], 'code': [], 'score': []}
    for fold, blocks, _ in states:
        (days,) = scores[fold.fold_id]
        for block, predictions in zip(blocks, days, strict=True):
            if len(predictions) != block.size or not np.isfinite(predictions).all():
                raise ContractError('OOF 预测覆盖或数值不同')
            columns['date'].extend([str(block.trade_date)] * block.size)
            columns['code'].extend(map(str, block.stock_codes))
            columns['score'].append(np.asarray(predictions, dtype=np.float32))
    return pa.table(dict(date=pa.array(columns['date']).dictionary_encode(),
        code=pa.array(columns['code']).dictionary_encode(),
        score=pa.array(np.concatenate(columns['score']), type=pa.float32())))


def load_members(expected_hash):
    members = w5.costs.read_json(CONTROL/'members.json')
    if (logical_hash(members) != expected_hash or members['schema'] != 'szse344-d19-members-v1'
            or members['input_hash'] != w5.v4.COLLECTION_SHA or tuple(members['seeds']) != SEEDS
            or set(members['members']) != set(w5.HORIZONS)
            or any(len(rows) != 5 for rows in members['members'].values())):
        raise ContractError('D19 冻结成员清单身份不同')
    return members


def recover(store, job, stage, artifacts):
    name = Path(stage)/f'{job["id"]}.json'
    if store.absent(store.root/name):
        return None
    receipt = store.read(name)
    if (receipt['id'] != job['id'] or receipt['member_hash'] != job['manifest_hash']
            or receipt['iteration'] != job['fixed_rounds'] or receipt['seed'] != job['seed']
            or receipt.get('comparison') != job.get('comparison')):
        raise ContractError(f'{stage} 收据身份不同')
    for key, suffix in artifacts.items():
        target = store.root/stage/(job['id']+suffix)
        record = receipt[key]
        if (record['path'] != str(target)
                or w5.ObjectPublication.for_path(target).readback_sha256(target) != record['sha256']):
            raise ContractError(f'{stage} 已签收载荷身份不同')
    return receipt


def train_oof(contract, members, store, cache, monitor, check, *,
              expected_replay_rows=None, report_totals=None, prepared=None, comparison=None):
    if comparison is None:
        if prepared is not None:
            raise ContractError('自定义输入需要方案身份')
        data, folds, source = w5.v4.prepare(contract, full_development=True)
    else:
        if (prepared is None or store.root == OUTPUT or comparison['input_hash'] == members['input_hash']
                or cache.input_hash != comparison['input_hash']):
            raise ContractError('新特征方案需要独立的输入、缓存和结果身份')
        data, folds, source = prepared
    subsets, constituent = w5.v4.prepare_subsets(folds)
    if len(folds) != 15 or len(source['validation_dates']) != 308:
        raise ContractError('D19 OOF 需要 15 折和 308 天')
    store.put('development-inputs.json', dict(source=source, constituents=constituent))
    jobs = list(member_jobs(members, data, folds, subsets, comparison=comparison))
    runner = fixed_cohort if comparison is None else prediction_cohort
    receipts, lock = {}, threading.Lock()
    ledger = w5.first.CpuLedger({job['id']: job['id'] for job in jobs}, check, resident_limit=45)
    stage = 'oof'

    def complete(job, result, states):
        if result['censored']:
            return
        uid, rounds = job['id'], job['fixed_rounds']
        scores = result.pop('predictions')
        replay_rows = None
        if comparison is None and job['seed'] == SEEDS[0]:
            reference = source_payload(job['member']['source'])
            try:
                replay_rows = verify_replay(reference['records'], result['records'], rounds)
            except ReplayMismatch as error:
                durable_json(CONTROL/'replay-mismatch.json', dict(
                    id=uid, iteration=rounds, source=job['member']['source'], detail=str(error)))
                raise
        reporting = report_totals(job, states, scores) if report_totals is not None else result['records']
        table = prediction_table(states, scores)
        with lock:
            local = store.hot/(uid+'.parquet')
            pq.write_table(table, local, compression='zstd')
            prediction = store.publish(local, store.root/stage/local.name)
            local.unlink()
            local = store.hot/(uid+'.json.gz')
            local.write_bytes(gzip.compress(w5.first.encoded(reporting), compresslevel=1, mtime=0))
            totals = store.publish(local, store.root/stage/local.name)
            local.unlink()
            receipt = dict(id=uid, member_hash=job['manifest_hash'], iteration=rounds, seed=job['seed'],
                horizon=job['horizon'], tree_id=job['member']['tree_id'], replay_rows=replay_rows,
                prediction_rows=table.num_rows, prediction=prediction, totals=totals,
                model_rounds=result['model_rounds'],
                **({'comparison': comparison} if comparison is not None else {}))
            store.put(Path(stage)/f'{uid}.json', receipt)
            receipts[uid] = receipt
            monitor.completed += 1
            monitor.rounds += result['model_rounds']
            progress = CONTROL if comparison is None else store.control
            durable_json(progress/'progress-oof.json', dict(completed=len(receipts), expected=len(jobs),
                original_seed_verified=sum(r['replay_rows'] is not None for r in receipts.values()), last=uid))
            print(json.dumps(dict(event='oof_signed', **receipt)), flush=True)

    for batch in ([j for j in jobs if j['seed'] == SEEDS[0]],
                  [j for j in jobs if j['seed'] != SEEDS[0]]):
        if check():
            raise w5.W5TimeLimit()
        with ThreadPoolExecutor(max_workers=4) as pool:
            old = pool.map(lambda j: recover(store, j, stage, {'prediction': '.parquet', 'totals': '.json.gz'}), batch)
            pending = []
            for job, receipt in zip(batch, old, strict=True):
                if receipt is None:
                    pending.append(job)
                else:
                    receipts[job['id']] = receipt
        if pending:
            run_cohort_queue(contract, pending, workers=16, evaluation_workers=8, cohort_window=3,
                bin_slots=8, fold_parallel=True, path_factory=ledger.path_factory(), dataset_cache=cache,
                deadline=check, on_complete=complete, event=ledger.event, runner=runner)
        if any(job['id'] not in receipts for job in batch):
            raise w5.W5TimeLimit()
        expected_rows = expected_replay_rows or (lambda job: 15*36)
        if comparison is None and batch[0]['seed'] == SEEDS[0] and any(
                receipts[j['id']]['replay_rows'] != expected_rows(j) for j in batch):
            raise ReplayMismatch('原种子的逐折逐指标核对未全部通过')
    store.put('oof.json', dict(status='complete', members_hash=logical_hash(members),
        **({'comparison': comparison} if comparison is not None else {}),
        peak_models=ledger.peak_models, receipts=[receipts[j['id']] for j in jobs]))


@contextmanager
def execution(args, *, phase):
    import lightgbm as lgb

    if (os.getuid() != 1007 or Path.home() != Path('/home/wangly')
            or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip()
            or subprocess.run(['git', 'merge-base', '--is-ancestor', 'd46178d0', args.revision]).returncode):
        raise ContractError('必须使用 wangly 已发布的清洁检出')
    if os.environ.get('MALLOC_ARENA_MAX') != '2' or sha256(lgb.basic._LIB._name) != w5.v4.LIBRARY_SHA:
        raise ContractError('分配器或 W5 原生库身份不同')
    for path in (CONTROL, HOT):
        if any(p.is_symlink() for p in (path, *path.parents)) or path.exists() and path.stat().st_uid != os.getuid():
            raise ContractError('任务目录边界不同')
        path.mkdir(mode=0o700, exist_ok=True)
    group = w5.queue.scope_path()
    quota, period = map(int, (group/'cpu.max').read_text().split())
    if quota != 16*period or int((group/'memory.max').read_text()) != 100 << 30 or int((group/'memory.swap.max').read_text()):
        raise ContractError('实际 guard 未绑定16核、100GiB、swap0')
    prior = args.prior_seconds
    if not 0 <= prior < LIMIT:
        raise w5.W5TimeLimit()
    start = active_monotonic()
    expired = threading.Event()
    timer = ActiveTimer(LIMIT-prior, expired.set)
    timer.start()
    w5.queue.CONTROL = CONTROL
    monitor = w5.queue.Monitor()
    monitor.sample()
    monitor.thread.start()
    cache = None
    status, error = 'failed', None
    elapsed = lambda: active_monotonic()-start

    def check():
        monitor.check()
        return expired.is_set()

    try:
        contract = load_contract(V2_CONFIG)
        members = load_members(args.members_hash)
        if members['contract_hash'] != contract.contract_hash():
            raise ContractError('冻结成员训练合同不同')
        evidence = w5.costs.read_json(SOURCE_EVIDENCE)
        capacity = w5.first.admission(task=TASK)
        baseline = evidence['resident_admission']
        admission = w5.resident_admission(baseline['observed_peak_bytes'], baseline['reference_window'],
            int((group/'memory.current').read_text()))
        if admission['cohort_window'] != 3:
            raise ContractError('三组同时驻留的 80 GiB 准入不同')
        immutable_json(CONTROL/f'{phase}-admission-{uuid.uuid4().hex[:12]}.json', dict(capacity=capacity, resident=admission,
            prior_seconds=prior, revision=args.revision, members_hash=args.members_hash, executable=sys.executable,
            library_sha256=w5.v4.LIBRARY_SHA, argv=sys.argv, cpu=16, memory_limit_gib=100, swap=0))
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        store = w5.first.Store(root=OUTPUT, control=CONTROL/'published', hot=HOT)
        page = store.objects.page(OUTPUT.relative_to('/home/wangly/hdd-store').as_posix()+'/', limit=1000)
        if not page['complete']:
            raise ContractError('任务对象数量超出预期')
        store.published_bytes = sum(row['bytes'] for row in page['rows'])
        store.put('members.json', members)
        w5.v4.sources.HOT = HOT
        cache = w5.DatasetCache(HOT/'bins', members['input_hash'], budget_bytes=4 << 30,
            bin_threads=8, temporary_root=HOT, temporary_budget=8 << 30)
        cache.check_fields = w5.restore_current_weights
        yield contract, members, store, cache, monitor, check
        if check():
            raise w5.W5TimeLimit()
        status = 'complete'
    except w5.W5TimeLimit:
        status = 'time_limit_stop'
        raise
    except ReplayMismatch:
        status = 'replay_mismatch'
        error = traceback.format_exc()
        raise
    except BaseException:
        error = traceback.format_exc()
        raise
    finally:
        timer.cancel()
        timer.join(2)
        if cache is not None:
            cache.close()
        monitor.stop.set()
        monitor.thread.join(10)
        wall = elapsed()
        resource = monitor.sample(final=True)
        durable_json(CONTROL/f'{phase}-outcome.json', dict(status=status, revision=args.revision,
            members_hash=args.members_hash, elapsed_seconds=wall, cumulative_seconds=prior+wall,
            resources=resource, error=error))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--members-hash', required=True)
    parser.add_argument('--prior-seconds', type=float, required=True)
    args = parser.parse_args()
    with execution(args, phase='oof') as resources:
        train_oof(*resources)


if __name__ == '__main__':
    main()
