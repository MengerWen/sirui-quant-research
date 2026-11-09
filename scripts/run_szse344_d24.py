"""Replay and train the signed D24 Development comparison on wangly."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import faulthandler
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import perf_counter

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

import prepare_szse344_d24 as preparation
import recompute_szse344_absolute_returns as d20
import report_szse344_d19 as report
from algobench.durable_control import durable_json
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import evaluate_checkpoint
from algobench.ml.szse344_runtime import sha256
from sirui_trading_window import ActiveTimer, active_monotonic
from szse344_d24_bins import IsolatedBins
from verify_szse344_d24_baseline import equal_scores
from verify_szse344_d24_development import d19, emit, registered_inputs, w5


TASK = 'szse344-d24-p1'
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui/szse344-d24-p1-20261109')
WORK = Path('/tmp/wangly-szse344-d24-p1-01a1bfbb')
DECISION = 'decisions/2026-11-09-szse344-factor-comparison.md'
AUTHORIZATION = 'a4f1bd001b23fa764cd1d61baa51fe4ab499682a'
LIMIT = 80 << 30
GROUPS = ('G1', 'G2', 'G3', 'G4', 'G5', 'G6')
PAUSE = WORK/'pause-dispatch'
RESUME_AUDIT = (
    'joint--close-t330-8f0ac4eb66eaa045-20260919',
    'G1--morning-t330-5173e747443d3aa7-20260918',
    'G4--morning-t330-f3f937c924b1bf58-20260918',
)


def absolute_checkpoint(candidate, scores, blocks, **kwargs):
    return evaluate_checkpoint(candidate, scores, blocks, a_allocation='d23', **kwargs)


def fixed_comparison(*args, **kwargs):
    return d19.fixed_cohort(*args, pipeline_folds=True, checkpoint_evaluator=evaluate_checkpoint, **kwargs)


def scheme_jobs(members, data, folds, source, schemes):
    positions = {name: i for i, name in enumerate(source['columns'])}
    selections = {name: [*range(344), *(positions[row['variant_id']] for row in scheme['columns'])]
                  for name, scheme in schemes.items()}
    if selections['joint'] != list(range(len(source['columns']))):
        raise ContractError('Joint scheme does not match the full frozen feature order')

    @lru_cache(maxsize=2*len(data['morning']))
    def project(name, day):
        return np.ascontiguousarray(data['morning'][day].features[:, selections[name]])

    class SchemeBlocks:
        def __init__(self, name, horizon):
            self.name, self.blocks = name, data[horizon]

        def __getitem__(self, day):
            block = self.blocks[day]
            return block if self.name == 'joint' else replace(block, features=project(self.name, day))

    jobs = []
    for name in ('joint', *GROUPS):
        scheme = schemes[name]
        view = {horizon: SchemeBlocks(name, horizon) for horizon in w5.HORIZONS}
        comparison = {key: scheme[key] for key in ('scheme', 'input_hash', 'categorical_indices')}
        for job in d19.member_jobs(members, view, folds, None, comparison=comparison):
            uid = f'{name}--{job["id"]}'
            candidate, = job['unit']['candidates']
            candidate.update(candidate_id=uid, comparison_columns=tuple(selections[name]))
            job.update(id=uid, unit=dict(unit_id=uid, candidates=[candidate]))
            jobs.append(job)
    return sorted(jobs, key=lambda job: (
        0 if job['comparison']['scheme'] == 'joint' else 1 if job['seed'] in d19.SEEDS[:2] else 2,
        job['comparison']['scheme'], job['seed'], job['horizon'], job['member']['tree_id']))


class SeedDecision:
    def __init__(self):
        self.decision = None
        self.local_path = WORK/'seed-limit.json'
        self.checked_at = 0.

    def read_remote(self):
        subprocess.run(['git', 'fetch', 'origin', 'main'], check=True, timeout=120)
        revision = subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip()
        base = subprocess.check_output(['git', 'show', f'{AUTHORIZATION}:{DECISION}']).decode('utf-8')
        current = subprocess.check_output(['git', 'show', f'{revision}:{DECISION}']).decode('utf-8')
        original = set(base.split('## 12.', 1)[1].splitlines())
        added = [line for line in current.split('## 12.', 1)[1].splitlines() if line not in original]
        choices = []
        for line in added:
            match = re.search(
                r'单组.{0,16}?(?:只跑|定为|采用|使用|保留|跑满|确定为)\s*(?:前\s*)?(两个|五个|[25])\s*(?:个)?\s*种子',
                line)
            if match:
                choices.append(2 if match[1] in ('两个', '2') else 5)
        if len(set(choices)) > 1:
            raise ContractError('D24 contains conflicting single-group seed decisions')
        return dict(seeds=choices[-1] if choices else 5, origin_main=revision,
                    source='D24' if choices else 'registered default')

    def value(self):
        if self.local_path.is_file():
            choice = json.loads(self.local_path.read_text(encoding='utf-8'))
            if choice['seeds'] not in (2, 5) or not choice.get('source'):
                raise ContractError('Invalid user seed decision receipt')
            if choice != self.decision:
                emit('seed_decision', **choice)
                self.decision = choice
            return self.decision
        if self.decision is None or perf_counter()-self.checked_at >= 600:
            decision = self.read_remote()
            self.checked_at = perf_counter()
            if decision != self.decision:
                emit('seed_decision', **decision)
                self.decision = decision
        return self.decision

    def admit(self, job):
        if PAUSE.is_file():
            return False
        return (job['comparison']['scheme'] == 'joint' or job['seed'] in d19.SEEDS[:2]
                or self.value()['seeds'] == 5)


def dispatch(contract, jobs, cache, timer, on_complete, *, admit=None):
    if not jobs:
        return []
    halt = Event()
    def check():
        return timer.is_set() or halt.is_set()
    def require_budget():
        if check():
            raise w5.W5TimeLimit()
    ledger = w5.first.CpuLedger({job['id']: job['id'] for job in jobs}, require_budget, resident_limit=40)
    started, before = active_monotonic(), d20.scope_sample()
    phases, lock = {}, Lock()

    def observe(uid, index, phase, seconds):
        with lock:
            by_phase = phases.setdefault(uid, {})
            by_phase[phase] = by_phase.get(phase, 0.) + seconds

    def event(kind, **fields):
        ledger.event(kind, **fields)
        if kind in ('cohort_start', 'cohort_complete', 'cohort_skipped'):
            emit(kind, **fields)

    done = Event()
    def sample():
        while not done.wait(5):
            wall = active_monotonic()-started
            usage = d20.scope_sample()
            if usage['memory_current_bytes'] >= LIMIT:
                emit('admission_exceeded', active_seconds=wall, **usage)
                halt.set()
            if wall >= sample.next_log:
                emit('training_sample', active_seconds=wall, **usage,
                     effective_cores=(usage['cpu_seconds']-before['cpu_seconds'])/wall,
                     resident_models=ledger.current_models, peak_models=ledger.peak_models)
                sample.next_log += 60
    sample.next_log = 60
    monitor = Thread(target=sample, name='d24-admission', daemon=True)
    monitor.start()

    def complete(job, result, states):
        if not result['censored']:
            measures = ledger.completed(job['id'], result)
            with lock:
                measures['phase_wall_seconds'] = phases.pop(job['id'], {})
            measures['scope'] = d20.scope_sample()
            on_complete(job, result, states, measures)

    try:
        return run_cohort_queue(
            contract, jobs, workers=16, cohort_window=6, evaluation_workers=8, bin_slots=4,
            path_factory=ledger.path_factory(), dataset_cache=cache, deadline=check,
            runner=fixed_comparison, evaluation_function=absolute_checkpoint, event=event,
            observer=observe, admit_job=admit, on_complete=complete, initialization_slots=3)
    finally:
        done.set()
        monitor.join()
        emit('queue_resources', peak_models=ledger.peak_models, cache=cache.summary(),
             expired=timer.is_set(), memory_pause=halt.is_set())


def compare_prediction(hot, job, result, states, measures, reference, revision):
    observed = d19.prediction_table(states, result['predictions'])
    keys = report.keys_for_blocks([block for _, blocks, _ in states for block in blocks])
    if any(not np.array_equal(observed[key].to_numpy(), keys[key].to_numpy()) for key in ('date', 'code')):
        raise d19.ReplayMismatch(f'{job["id"]}: scheduled prediction keys differ')
    expected = report.read_oof(reference, keys)
    equal_scores(observed['score'].to_numpy(), expected, keys)
    target = hot/f'replayed-{job["id"]}.parquet'
    pq.write_table(observed, target, compression='zstd')
    digest = sha256(target)
    if digest != reference['prediction']['sha256']:
        raise d19.ReplayMismatch(f'{job["id"]}: scheduled Parquet bytes differ')
    return dict(status='pass', revision=revision, job=job['id'], folds=len(states),
                prediction_rows=len(keys), prediction_sha256=digest, measured=measures)


def replay(hot, timer, *, revision):
    _, members, signed, contract, _, _ = registered_inputs()
    w5.v4.sources.HOT = hot
    (hot/'reads').mkdir()
    data, folds, _ = w5.v4.prepare(contract, full_development=True, horizons=('morning',), workers=8)
    job = next(d19.member_jobs(members, data, folds, None, horizons=('morning',)))
    reference = next(row for row in signed if row['id'] == job['id'])

    def compare(job, result, states, measures):
        proof = compare_prediction(hot, job, result, states, measures, reference, revision)
        durable_json(WORK/'baseline-replay.json', proof)
        emit('baseline_replay', **proof)

    cache = IsolatedBins(data, hot)
    try:
        result, = dispatch(contract, [job], cache, timer, compare)
        if result['censored'] and not timer.is_set():
            raise ContractError('Scheduled replay paused before signing')
    finally:
        cache.close()


def read_frozen(frozen_sha):
    frozen_path = WORK/'frozen-dedup.json'
    if sha256(frozen_path) != frozen_sha:
        raise ContractError('Frozen P1 dedup file differs')
    return json.loads(frozen_path.read_text(encoding='utf-8'))


def audit(hot, timer, *, revision, frozen_sha):
    frozen = read_frozen(frozen_sha)
    _, members, _, contract, _, _ = registered_inputs()
    data, folds, source, schemes, _ = preparation.prepare(WORK/'input', hot, w5.queue.scope_path(),
                                                           frozen_contract=frozen)
    jobs = [job for job in scheme_jobs(members, data, folds, source, schemes) if job['id'] in RESUME_AUDIT]
    if {job['id'] for job in jobs} != set(RESUME_AUDIT):
        raise ContractError('Prior-member audit coverage differs')
    store = w5.first.Store(root=OUTPUT, control=WORK/'receipts', hot=hot)
    references = {job['id']: d19.recover(store, job, 'oof', {'prediction': '.parquet'}) for job in jobs}
    if not all(references.values()):
        raise ContractError('Signed prior-member audit object is unavailable')
    proofs, lock = {}, Lock()

    def compare(job, result, states, measures):
        uid = job['id']
        proof = compare_prediction(hot, job, result, states, measures, references[uid], revision)
        with lock:
            proofs[uid] = proof
            emit('prior_member_replay', **proof)

    cache = IsolatedBins(data, hot)
    try:
        dispatch(contract, jobs, cache, timer, compare)
    finally:
        cache.close()
    if set(proofs) != set(RESUME_AUDIT):
        raise ContractError('Prior-member audit did not complete')
    durable_json(WORK/'audited-members.json', dict(revision=revision, members=proofs))


def train(hot, timer, *, revision, frozen_sha):
    frozen = read_frozen(frozen_sha)
    replay_receipt = json.loads((WORK/'baseline-replay.json').read_text(encoding='utf-8'))
    if replay_receipt['status'] != 'pass' or replay_receipt['revision'] != revision or replay_receipt['folds'] != 15:
        raise ContractError('Formal queue requires its signed 15-fold replay')
    audit_receipt = json.loads((WORK/'audited-members.json').read_text(encoding='utf-8'))
    if (audit_receipt['revision'] != revision or set(audit_receipt['members']) != set(RESUME_AUDIT)
            or any(row['status'] != 'pass' for row in audit_receipt['members'].values())):
        raise ContractError('Formal resume requires the signed prior-member replay')
    baseline, members, _, contract, _, days = registered_inputs()
    phases = []
    with d20.phase('prepare', phases):
        data, folds, source, schemes, _ = preparation.prepare(WORK/'input', hot, w5.queue.scope_path(),
                                                               frozen_contract=frozen)
        jobs = scheme_jobs(members, data, folds, source, schemes)
        if len(jobs) != 350 or source['validation_dates'] != days:
            raise ContractError('Formal jobs differ from frozen coverage')
    store = w5.first.Store(root=OUTPUT, control=WORK/'receipts', hot=hot)
    store.put('frozen-dedup.json', frozen)
    store.put(f'baseline-replay-{revision[:12]}.json', replay_receipt)
    store.put(f'prior-member-audit-{revision[:12]}.json', audit_receipt)
    receipts, lock = {}, Lock()
    choice = SeedDecision()
    expected_rows = sum(data['morning'][day].size for day in days)
    def recover(job):
        name = Path('oof')/f'{job["id"]}.json'
        local = store.control/name
        if local.is_file() and store.absent(store.root/name):
            pending = json.loads(local.read_text(encoding='utf-8'))
            record = pending['prediction']
            if w5.ObjectPublication.for_path(record['path']).readback_sha256(record['path']) != record['sha256']:
                raise ContractError('Pending P1 prediction identity differs')
            store.put(name, pending)
        receipt = d19.recover(store, job, 'oof', {'prediction': '.parquet'})
        if receipt and receipt['prediction_rows'] != expected_rows:
            raise ContractError('P1 recovery coverage differs')
        return receipt
    with d20.phase('recovery', phases):
        with ThreadPoolExecutor(max_workers=8) as pool:
            pending = []
            for job, row in zip(jobs, pool.map(recover, jobs), strict=True):
                if row is None:
                    pending.append(job)
                else:
                    receipts[job['id']] = row
        emit('recovered', signed=len(receipts), remaining=len(pending))

    joint_expected = {job['id'] for job in jobs if job['comparison']['scheme'] == 'joint'}
    def publish(job, result, states, measures):
        table = d19.prediction_table(states, result['predictions'])
        if table.num_rows != expected_rows:
            raise ContractError('P1 OOF row count differs')
        uid = job['id']
        local = hot/f'{uid}.parquet'
        pq.write_table(table, local, compression='zstd')
        target = OUTPUT/'oof'/local.name
        prediction = store.publish(local, target)
        receipt = dict(id=uid, member_hash=job['manifest_hash'], iteration=job['fixed_rounds'],
                       seed=job['seed'], horizon=job['horizon'], tree_id=job['member']['tree_id'],
                       comparison=job['comparison'], prediction_rows=table.num_rows, prediction=prediction,
                       measured=measures, code_revision=revision)
        store.put(Path('oof')/f'{uid}.json', receipt)
        local.unlink()
        with lock:
            receipts[uid] = receipt
            durable_json(WORK/'training-progress.json', dict(signed=len(receipts), expected=len(jobs), last=uid))
            emit('oof_signed', id=uid, completed=len(receipts), **measures)
            if uid in joint_expected and joint_expected <= receipts.keys():
                emit('joint_signed', members=[dict(id=k, **receipts[k]['measured']) for k in sorted(joint_expected)])

    cache = IsolatedBins(data, hot)
    try:
        with d20.phase('training', phases):
            dispatch(contract, pending, cache, timer, publish, admit=choice.admit)
    finally:
        cache.close()
    if timer.is_set():
        emit('wall_limit', signed=len(receipts))
        return 4
    if PAUSE.is_file():
        emit('dispatch_paused', signed=len(receipts))
        return 5
    seed_choice = choice.value()
    expected = {job['id'] for job in jobs if job['comparison']['scheme'] == 'joint'
                or job['seed'] in d19.SEEDS[:seed_choice['seeds']]}
    if not expected <= receipts.keys():
        raise ContractError(f'Unsigned P1 members: {sorted(expected-receipts.keys())}')
    store.put('oof.json', dict(status='complete', input_hash=baseline['identity']['input_hash'],
                             seed_choice=seed_choice, main_members=sorted(expected),
                             receipts=[receipts[key] for key in sorted(receipts)]))
    emit('complete', signed=len(receipts), main_members=len(expected), seed_choice=seed_choice)
    return 0


def main():
    import lightgbm as lgb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('replay', 'audit', 'train'))
    parser.add_argument('--revision', required=True)
    parser.add_argument('--remaining-seconds', type=float, required=True)
    parser.add_argument('--frozen-sha')
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1007 or revision != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all']).strip()
            or os.environ.get('MALLOC_ARENA_MAX') != '2'
            or sha256(lgb.basic._LIB._name) != w5.v4.LIBRARY_SHA):
        raise ContractError('P1 runtime identity differs')
    scope = w5.queue.scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if (quota != 16*period or int((scope/'memory.max').read_text()) != 100 << 30
            or int((scope/'memory.swap.max').read_text())):
        raise ContractError('P1 requires the 16-core, 100-GiB and zero-swap scope')
    if args.phase != 'replay' and not args.frozen_sha:
        parser.error('frozen comparisons require --frozen-sha')
    if not 0 < args.remaining_seconds <= 30*3600:
        parser.error('active P1 budget must be positive and at most 30 hours')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    lgb.basic._safe_call(lgb.basic._LIB.LGBM_SetMaxThreads(1))
    expired = Event()
    timer = ActiveTimer(args.remaining_seconds, expired.set)
    timer.start()
    emit('admission', **w5.first.admission(task=TASK))
    try:
        with (WORK/f'{args.phase}-stacks.log').open('a') as stacks, TemporaryDirectory(
                dir=WORK, prefix=f'{args.phase}-') as directory:
            faulthandler.register(signal.SIGUSR1, file=stacks, all_threads=True)
            faulthandler.enable(file=stacks, all_threads=True)
            hot = Path(directory)
            if args.phase == 'replay':
                replay(hot, expired, revision=revision)
                return 4 if expired.is_set() else 0
            if args.phase == 'audit':
                audit(hot, expired, revision=revision, frozen_sha=args.frozen_sha)
                return 4 if expired.is_set() else 0
            return train(hot, expired, revision=revision, frozen_sha=args.frozen_sha)
    finally:
        faulthandler.unregister(signal.SIGUSR1)
        faulthandler.disable()
        timer.cancel()


if __name__ == '__main__':
    raise SystemExit(main())
