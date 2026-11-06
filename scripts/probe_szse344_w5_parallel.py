"""在 wangly 核对 W5 并行路径的逐位等价、有效核和 15 折驻留。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import ModuleType
from unittest.mock import patch

import _bootstrap
import lightgbm as lgb
import pyarrow as pa

from algobench.durable_control import durable_json
from algobench.ml import cohort_scheduler, szse344_runtime
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_evaluation import select_quantile_group
from algobench.ml.szse344_dataset_cache import DatasetCache
from algobench.ml.szse344_runtime import sha256
from measure_szse344_search_design import restore_current_weights
import run_szse344_w5 as w

BASELINE = '43497e80e645f37747b89173fc523927d191d240'
SERIAL = dict(cohort_window=1, bin_slots=1, fold_parallel=False)


def reference_runtime():
    relative = '因子/algobench/src/algobench/ml/szse344_runtime.py'
    source = subprocess.check_output(['git', 'show', f'{BASELINE}:{relative}'])
    module = ModuleType('algobench.ml._w5_reference')
    module.__package__ = 'algobench.ml'
    module.__file__ = str(w.first.REPO / relative)
    exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module


def evaluate_mode(name, config, jobs, contract, hot, monitor, *, reference=None, separate=False,
                  hash_paths=True, overlap=False):
    observations = {}
    runner = reference or szse344_runtime
    ledger = w.first.CpuLedger({j['unit']['candidates'][0]['candidate_id']: j['id'] for j in jobs},
                              monitor.check, resident_limit=15*config['cohort_window'])
    barrier = threading.Barrier(config['cohort_window'], timeout=210) if overlap else None
    initialized = {j['id']:0 for j in jobs}

    def event(kind, **fields):
        if barrier is not None and kind == 'model_initialized':
            initialized[fields['id']] += 1
        if barrier is not None and kind == 'initialization_released' and initialized[fields['id']] == 15:
            # 初始化锁已经释放。只停在协调线程，原生池和CPU槽仍可供下一单元完成初始化。
            barrier.wait()
        ledger.event(kind, **fields)
    if reference is None:
        base = ledger.path_factory()
    else:
        base = runner.NativePath

    class Captured(base):
        def __init__(self, contract, candidate, train, validation, **kwargs):
            self.identity = (candidate['candidate_id'], tuple(str(b.trade_date) for b in validation))
            super().__init__(contract, candidate, train, validation, **kwargs)

        def advance(self, iteration):
            scores = super().advance(iteration)
            if hash_paths:
                masks = (select_quantile_group(a, quantile=q, tail=tail).members.tobytes().hex()
                         for a in scores for q in (.01,.05,.10,.20) for tail in ('top','bottom'))
                observations[(*self.identity, iteration)] = [
                    hashlib.sha256(self.booster.model_to_string(num_iteration=-1).encode()).hexdigest(),
                    logical_hash([hashlib.sha256(a.tobytes()).hexdigest() for a in scores]),
                    logical_hash(list(masks))]
            return scores

    start, cpu = time.monotonic(), monitor.read_cpu()
    results, caches = [], []
    for batch in ([j] for j in jobs) if separate else (jobs,):
        with TemporaryDirectory(prefix=name+'-', dir=hot) as temp:
            cache = DatasetCache(Path(temp)/'bins', w.v4.COLLECTION_SHA, budget_bytes=4 << 30,
                                 bin_threads=config['bin_slots'], temporary_root=temp, temporary_budget=8 << 30)
            cache.check_fields = restore_current_weights
            try:
                with patch.object(cohort_scheduler, 'run_cohort', runner.run_cohort):
                    results.extend(cohort_scheduler.run_cohort_queue(contract, batch,
                        **config, workers=16, evaluation_workers=8, dataset_cache=cache,
                        deadline=lambda: (monitor.check(), False)[1], path_factory=Captured, event=event))
                caches.append(cache.summary())
            finally:
                cache.close()
    metrics = {r['unit_id']:logical_hash(w.first.payload(r)) for r in results}
    native = sorted(observations.items())
    digests = {label: logical_hash([[list(k), v[i]] for k,v in native])
               for i,label in enumerate(('model_text','prediction_bytes','selection_masks'))}
    wall = time.monotonic()-start
    used = monitor.read_cpu()-cpu
    return dict(metrics=metrics, **digests, comparisons=len(native),
                cache_hits=sum(c['hits'] for c in caches), cache_misses=sum(c['misses'] for c in caches),
                cpu_seconds=used, wall_seconds=wall, effective_cores=used/wall, peak_models=ledger.peak_models)


def reuse_comparisons(control):
    path = Path((control/'parallel-guard.pointer').read_text().strip())
    publication = w.ObjectPublication.for_path(path)
    guard, digest = publication.read_json(path, with_sha256=True)
    log = control/'parallel.log'
    original = 'dbbe4caf6904cef7fbe0e1d4883c33ab25cc5919'
    files = subprocess.check_output(['git','diff','--name-only',original,'HEAD','--',
                                     'scripts','因子/algobench/src'], text=True).splitlines()
    if (guard['git_revision'] != original or guard['exit_code'] != 1 or guard['killed_by_guard']
            or set(files) - {'scripts/probe_szse344_w5_parallel.py','scripts/run_szse344_w5.py'}):
        raise ContractError('原逐位对照的执行身份不同')
    rows = {r.pop('mode'):r for r in (json.loads(s) for s in log.read_text().splitlines()
            if s.startswith('{"event": "parallel_comparison"'))}
    if set(rows) != {'reuse','resident','bins','folds','combined'} or not all(r['equal'] for r in rows.values()):
        raise ContractError('原逐位对照的覆盖不同')
    return rows, dict(revision=original, guard_path=str(path), guard_sha256=digest, log_sha256=sha256(log))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--memory-only', action='store_true')
    args = parser.parse_args()
    if (os.getuid() != 1007 or os.environ.get('MALLOC_ARENA_MAX') != '2'
            or sha256(lgb.basic._LIB._name) != w.v4.LIBRARY_SHA
            or subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip() != args.revision):
        raise ContractError('并行探针身份不同')
    # 分箱实现与基准完全相同，探针只改变复用、并发和分箱槽。
    if subprocess.check_output(['git','diff','--name-only',BASELINE,'HEAD','--',
            '因子/algobench/src/algobench/ml/szse344_dataset_cache.py'], text=True).strip():
        raise ContractError('分箱实现与原生基准不同')
    control = w.CONTROL.with_name(w.RESUME_TASK)
    hot = w.HOT.with_name('wangly-'+w.RESUME_TASK+'-probe')
    for p in (control, hot):
        if p.resolve() != p or p.exists() and p.stat().st_uid != os.getuid():
            raise ContractError('并行探针目录边界不同')
        p.mkdir(mode=0o700, exist_ok=True)
    (hot/'reads').mkdir(exist_ok=True)
    w.queue.CONTROL = control
    w.v4.sources.HOT = hot
    w.first.admission(task=w.RESUME_TASK)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    monitor = w.queue.Monitor()
    monitor.sample()
    monitor.thread.start()
    contract = w.load_contract(w.V2_CONFIG)
    try:
        data, folds, _ = w.v4.prepare(contract, full_development=True)
        subsets, _ = w.v4.prepare_subsets(folds)
        plan = w.build_plan(contract, {'manifests':dict.fromkeys(w.HORIZONS, 'probe')}, args.revision, {})
        manifest = plan['manifests']['close']
        close = data['close']
        clean = lambda day: replace(close[str(day)], security_flags=None)
        catalog = w.ordered_jobs(w.jobs_for(manifest, folds, close, subsets))
        max_bin = catalog[-1]['unit']['candidates'][0]['max_bin']
        group = [j for j in catalog if j['unit']['candidates'][0]['max_bin'] == max_bin]
        group.sort(key=lambda j: j['unit']['candidates'][0]['num_leaves'], reverse=True)
        pair = group[:2]
        if len(pair) != 2:
            raise ContractError('探针缺少同周期同分箱参数的两套冻结树')
        small = [dict(j, folds=[folds[0], folds[-1]], through=20, block_for=clean) for j in pair]
        if args.memory_only:
            comparisons, baseline = reuse_comparisons(control)
        else:
            baseline = evaluate_mode('baseline', SERIAL, small, contract, hot, monitor,
                                     reference=reference_runtime(), separate=True)
            comparisons = {}
        variants = {
            'reuse': SERIAL,
            'resident': dict(SERIAL, cohort_window=2),
            'bins': dict(SERIAL, bin_slots=8),
            'folds': dict(SERIAL, fold_parallel=True),
        }

        def measure(name, config):
            r = evaluate_mode(name, config, small, contract, hot, monitor)
            r['bitwise'] = {k:r[k] == baseline[k] for k in (
                'metrics','model_text','prediction_bytes','selection_masks','comparisons')}
            r['equal'] = all(r['bitwise'].values())
            comparisons[name] = r
            print(json.dumps(dict(event='parallel_comparison', mode=name, **r)), flush=True)
            return r

        if not args.memory_only:
            for name, config in variants.items():
                measure(name, config)
        reuse = comparisons['reuse']
        if not reuse['equal'] or reuse['cache_hits'] < len(small[0]['folds']):
            raise ContractError('同周期同折的分箱复用未通过原库核对')
        enabled = ['reuse']
        settings = dict(SERIAL)
        for name, key in [('resident','cohort_window'),('bins','bin_slots'),('folds','fold_parallel')]:
            if comparisons[name]['equal'] and (name != 'bins' or comparisons[name]['wall_seconds'] < reuse['wall_seconds']):
                settings[key] = variants[name][key]
                enabled.append(name)
        combined = comparisons['combined'] if args.memory_only else measure('combined', settings)
        if not combined['equal']:
            raise ContractError('并行组合与原库基准不同')
        enabled.append('combined')
        actual = [dict(j, through=50) for j in pair]
        memory = evaluate_mode('full-folds', settings, actual, contract, hot, monitor,
                               hash_paths=False, overlap=True)
        monitor.check()
        sample = monitor.sample()
        if (memory['peak_models'] != 15*settings['cohort_window'] or sample['memory_peak_bytes'] >= 80 << 30
                or any(sample['memory_events'].get(k, 0) for k in ('max','oom','oom_kill'))):
            raise ContractError(f'15 折组合未通过准入：驻留 {memory["peak_models"]}，峰值 {sample["memory_peak_bytes"]}')
        durable_json(control/'parallel-proof.json', dict(revision=args.revision,
            contract_hash=contract.contract_hash(), baseline_revision=BASELINE, baseline=baseline,
            settings=settings, enabled_checks=enabled, comparisons=comparisons,
            guard_pointer='parallel-memory-guard.pointer' if args.memory_only else 'parallel-guard.pointer',
            resident_peak=memory['peak_models'], memory=memory, scope=sample,
            probes=[j['unit']['tree_id'] for j in pair], tested_folds=[folds[0].fold_id,folds[-1].fold_id],
            input_hash=w.v4.COLLECTION_SHA))
        print(json.dumps(dict(event='parallel_probe_passed', settings=settings, memory=memory)), flush=True)
    finally:
        monitor.stop.set()
        monitor.thread.join(10)
        monitor.sample(final=True)


if __name__ == '__main__':
    main()
