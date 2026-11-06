"""深市 344 B6 第二段与只评价的 10 分钟补算。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time
import traceback
import uuid

import _bootstrap
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import build_formal_candidates
from algobench.ml.szse344_b6 import HORIZONS, build_design, m10_jobs, run_m10_supplement
from algobench.ml.szse344_contract import V2_CONFIG, immutable_json, load_contract
from algobench.ml.szse344_dataset_cache import DatasetCache
from algobench.ml.szse344_runtime import sha256
from algobench.ml.szse344_search import training_units
from algobench.ml.szse344_stage1 import rank_regression_lanes, verify_unit
from algobench.ml.szse344_stopping import standard_errors, summarize_audits
from sirui_trading_window import ActiveTimer, event_log_paths, pause_intervals

import measure_szse344_cohort_queue as queue
import measure_szse344_learning_rates as v4
import project_szse344_b6 as costs
import run_szse344_stage1 as first
from measure_szse344_search_design import restore_current_weights


TASK = 'szse344-b6-w5-20261106'
CONTROL = first.CONTROL.with_name(TASK)
HOT = first.HOT.with_name('wangly-' + TASK)
OUTPUT = first.OUTPUT.with_name(TASK)
METHOD = 'R1-a0-full_no_decay'
PLAN_REVISION = '6fe4606f183103b281c0857ae016c4fc39487aae'
ROUNDS = (50, 100, 150, 200)
LANES = (('L', .05), ('A', .05), ('L', .2), ('A', .2))
LIMIT, GATE, RESERVE = 15179.373, 4.2 * 3600, 3600.
SAMPLE = 7
RESUME_REVISION = '82e90c2bde2782dd890f2b42b62310837964b036'
RESUME_TASK = 'szse344-b6-w5-resume-20261106'
RESUME_LIMIT = 13432.757
SECOND_RESUME_REVISION = 'a9c1b46c4955bafe8791f1929e76c1f56548774a'
SECOND_RESUME_TASK = 'szse344-b6-w5-resume2-20261106'
SECOND_RESUME_LIMIT = 6 * 3600
PARALLEL_REFERENCE = 'ddf66766db866e23c95b7600f49d389983de1334'
MEMORY_LINE = 80 << 30
MEMORY_MARGIN = 12 << 30


class W5TimeLimit(Exception):
    """The active W5 clock reached its limit."""


def bind_stage1():
    base = costs.REPORTS / '2026-11-05-model-szse344-b6-stage1-evidence'
    signed = costs.read_json(base / 'stage1-complete-source.json')
    source = signed['summary_source']
    root = Path(source['path']).parent
    pub = ObjectPublication.for_path(root)
    summary = v4.read_json(Path(source['path']), source['sha256'])
    plan = pub.read_json(root / 'plan.json')
    manifests = {m['horizon']: m for m in plan['manifests']}
    if (summary['status'] != 'await_stage2_approval' or summary['input_hash'] != v4.COLLECTION_SHA
            or logical_hash(plan) != summary['plan_hash']
            or {h: logical_hash(m) for h, m in manifests.items()} != signed['manifest_hashes']):
        raise ContractError('第一段签收清单身份不一致')
    ids = {u['unit_id']: logical_hash(m) for m in manifests.values() for u in training_units(m)}
    if len(ids) != 182 or set(ids) != set(summary['unit_costs']):
        raise ContractError('第一段收据覆盖不完整')
    with ThreadPoolExecutor(max_workers=4) as workers:
        receipts = list(workers.map(
            lambda uid: pub.read_json(root / 'receipts' / (uid + '.json')), sorted(ids)))
    if (logical_hash(receipts) != signed['receipt_logical_hash']
            or any(ids.get(row['id']) != row['manifest_hash'] for row in receipts)):
        raise ContractError('第一段收据已变化')
    return dict(summary=source, plan_hash=logical_hash(plan), receipt_hash=signed['receipt_logical_hash'],
                receipt_count=len(receipts), manifests=signed['manifest_hashes'])


def build_plan(contract, source, revision, approval):
    design = build_design(contract)
    trees = design['second_stage_trees']
    methods = list(contract.science.methods.method_candidates())
    candidates = [c for c in build_formal_candidates(contract.science, trees, methods)
                  if c['method_id'] == METHOD]
    if (len(candidates) != 31 or len({c['tree_id'] for c in candidates}) != 31
            or any(c['learning_rate'] != .10 for c in candidates)
            or tuple(design['halving_rounds']) != ROUNDS
            or design['second_stage_fold_indices'] != list(range(15))
            or design['halving_tree_counts'] != [31, 16, 8, 4, 2]):
        raise ContractError('W5 冻结树、折数或减半轮次不同')
    manifests = {}
    for horizon in HORIZONS:
        rows = [dict(c, horizon=horizon, candidate_id='b6-w5-' + logical_hash([horizon, c])[:24])
                for c in candidates]
        manifests[horizon] = dict(horizon=horizon, stage=2, contract_hash=contract.contract_hash(),
            input_hash=v4.COLLECTION_SHA, parent_hash=source['manifests'][horizon], stopping_rule='D8',
            candidates=rows, fold_indices=list(range(15)), halving_rounds=list(ROUNDS), report_s7=True)
    return dict(schema='szse344-b6-w5-v1', revision=revision, plan_revision=PLAN_REVISION,
        stage1=source, manifests=manifests, design_hash=design['draft_hash'], authorization=approval,
        replay='deterministic_native_rounds', limit_seconds=LIMIT, speed_gate_seconds=GATE,
        reserve_seconds=RESERVE, cpu_slots=16, resident_models=15, cohort_window=1)


def halving(results, through):
    rows = []
    for uid, result in results.items():
        stopped = result['stopped_iteration']
        if stopped > through or stopped < through and result['stop_reason'] != 'complete_oof_patience':
            raise ContractError('候选尚未到同一减半轮次或D8停止点')
        # 活动候选沿用S5的历史最佳，提前停止者使用停止点的同口径收益。
        curve = result['checkpoint_curve'][-1:] if stopped < through else result['checkpoint_curve']
        lanes = {}
        for side, q in LANES:
            values = [r['mean_bp'] for p in curve for r in p['metrics']
                      if (r['subset'], r['strategy'], r['q']) == ('all', side, q)
                      and r['mean_bp'] is not None and math.isfinite(r['mean_bp'])]
            if not values:
                raise ContractError('S5 减半缺少全市场收益')
            lanes[f'{side}:{q:g}'] = dict(mean_bp=max(values))
        rows.append(dict(unit_id=uid, lanes=lanes, stopped_iteration=stopped))
    rank_regression_lanes(rows)
    rows.sort(key=lambda row: (row['s5_score'], row['unit_id']))
    return dict(iteration=through, ranks=rows,
                survivors=[r['unit_id'] for r in rows[:math.ceil(len(rows)/2)]])


def protection(result):
    audit = result['protection_a']
    row = next(r for r in audit['lanes'] if (r['strategy'], r['q'], r['metric']) == ('L', .2, 'mean_bp'))
    anchor, best = row['last_anchor_iteration'], row['true_best_iteration']
    point = next(p for p in result['checkpoint_curve'] if p['iteration'] == anchor)
    score = next(r for r in point['metrics'] if (r['subset'], r['strategy'], r['q']) == ('all', 'L', .2))
    error = standard_errors(score)['mean_bp']
    gap = row['true_best_value'] - score['mean_bp']
    return dict(**audit, unit_id=result['unit_id'], status=result['status'], stop_reason=result['stop_reason'],
                anchor_se_bp=error, best_minus_anchor_se=gap / error if error else None, round_gap=best-anchor)


def proxy_profiles(manifests):
    model = costs.CostModel(costs.read_json(costs.SOURCES['b5']),
        pd.read_csv(costs.SOURCES['labels'], dtype={'date': str}), costs.read_json(costs.SOURCES['v4']),
        costs.read_json(costs.SOURCES['v5']))
    profiles = {}
    for horizon, manifest in manifests.items():
        for unit in training_units(manifest):
            c = unit['candidates'][0]
            tree = model.trees[c['tree_id']]
            profile = model.profile(model.methods[METHOD], horizon, tree, tuple(range(15)), 'v5_transfer')
            donor = model.scaled(model.nearest(tree), METHOD, horizon, tuple(range(15)))
            profile['native_share'] = donor['native_cpu_per_progress']/donor['cpu_per_progress']
            profiles[horizon, c['tree_id']] = profile
    for tree in model.design['second_stage_trees']:
        profiles['m10', tree['tree_id']] = model.profile(model.methods[METHOD], 'm10', tree,
                                                        tuple(range(15)), 'v5_transfer')
    return profiles


def phase_cpu(profile, before, through):
    stop = max(before, min(profile['stop_progress'], through))
    return profile['fixed_cpu'] + profile['cpu_per_progress'] * (
        stop - before + before * profile.get('native_share', 0.))


def remaining_cpu(profiles, completed=()):
    first_rung = {key: phase_cpu(p, 0, 5) for key, p in profiles.items() if key[0] in HORIZONS}
    by_phase = {'r50_remaining': sum(v for k, v in first_rung.items() if k not in completed)}
    for label, before, through, n in [('r100', 5, 10, 16), ('r150', 10, 15, 8),
                                     ('r200', 15, 20, 4), ('d8_tail', 20, 100, 2)]:
        by_phase[label] = sum(n * statistics.mean(phase_cpu(p, before, through)
                              for k, p in profiles.items() if k[0] == h) for h in HORIZONS)
    by_phase['m10'] = 4 * statistics.mean(phase_cpu(p, 0, 100) for k, p in profiles.items() if k[0] == 'm10')
    return by_phase


def replay_projection(profiles, completed, elapsed, phase_cpu_observed, phase_wall, *,
                      inherited=(), limit=GATE):
    expected = math.ceil((62-len(inherited))*.1) if inherited else SAMPLE
    if (len(set(completed)) != expected or not set(completed) <= set(profiles)
            or len(set(inherited)) != len(inherited) or not set(inherited) <= set(profiles)
            or set(inherited) & set(completed)
            or any(h not in HORIZONS for h, _ in completed) or min(phase_cpu_observed, phase_wall) <= 0):
        raise ContractError('W5 速度门缺少前7个同身份单元')
    ratio = phase_cpu_observed / sum(phase_cpu(profiles[key], 0, 5) for key in completed)
    cores = min(16., phase_cpu_observed / phase_wall)
    by_phase = remaining_cpu(profiles, [*completed, *inherited])
    estimate = elapsed + ratio * sum(by_phase.values()) / cores + RESERVE
    return dict(admitted=estimate <= limit, projected_seconds=estimate, limit_seconds=limit,
        elapsed_seconds=elapsed, reserve_seconds=RESERVE, sampled_units=len(completed),
        measured_scope_cpu_seconds=phase_cpu_observed, measured_phase_wall_seconds=phase_wall,
        effective_cores=cores, cpu_proxy_multiplier=ratio, remaining_proxy_cpu_seconds=by_phase,
        remaining_seconds=ratio * sum(by_phase.values()) / cores, continuation='native_replay')


def ordered_jobs(jobs):
    """把同一周期中可能命中同一组分箱的树排在一起，命中仍由缓存键决定。"""
    return sorted(jobs, key=lambda j: (j['unit']['candidates'][0]['max_bin'], j['id']))


def inherited_source():
    path = costs.REPORTS/'2026-11-06-model-szse344-b6-w5-speed-gate-evidence.json'
    source = costs.read_json(path)
    old_root = Path(source['retention']['root'])
    if old_root != OUTPUT or source['revision'] != '43497e80e645f37747b89173fc523927d191d240':
        raise ContractError('W5 原停止凭证身份不同')
    old = v4.read_json(old_root/'plan.json', source['plan_sha256'])
    gate = v4.read_json(old_root/'speed-gate.json', source['gate_sha256'])
    if logical_hash(old) != source['plan_hash'] or gate['admitted'] or gate['plan_hash'] != source['plan_hash']:
        raise ContractError('W5 原速度门或清单身份不同')
    rows = source['samples']
    if (len({row['unit_id'] for row in rows}) != 7 or len(rows) != 7
            or [sum(r['horizon'] == h for r in rows) for h in HORIZONS] != [3, 4]):
        raise ContractError('W5 继承收据覆盖不同')
    return old, rows, dict(plan_sha256=source['plan_sha256'], gate_sha256=source['gate_sha256'],
                           evidence_sha256=sha256(path), sample_count=7)


def second_inherited_source():
    path = costs.REPORTS/'2026-11-06-model-szse344-b6-w5-resume-evidence.json'
    evidence = costs.read_json(path)
    root = OUTPUT.with_name(RESUME_TASK)
    if Path(evidence['retention']['root']) != root or evidence['revision'] != PARALLEL_REFERENCE:
        raise ContractError('W5 第一次续跑签收来源不同')
    prior = v4.read_json(root/'plan.json', evidence['plan_sha256'])
    gate = v4.read_json(root/'speed-gate.json', evidence['gate_sha256'])
    old, older, old_binding = inherited_source()
    if (logical_hash(prior) != evidence['plan_hash'] or gate['plan_hash'] != evidence['plan_hash']
            or gate['admitted'] or prior['previous'] != old_binding):
        raise ContractError('W5 第一次续跑清单或速度门身份不同')
    recent = []
    for row in evidence['samples']:
        uid, horizon = row['unit_id'], row['horizon']
        receipt = root/'phases'/f'{horizon}-50-sample'/(uid+'.json')
        if str(receipt) != row['receipt'] or horizon not in HORIZONS:
            raise ContractError('W5 第一次续跑收据路径不同')
        recent.append(dict(row, receipt_path=str(receipt), payload=str(receipt.with_suffix('.json.gz'))))
    if (len(recent) != 6 or len({r['unit_id'] for r in [*older,*recent]}) != 13
            or [sum(r['horizon'] == h for r in recent) for h in HORIZONS] != [3, 3]):
        raise ContractError('W5 第二次续跑缺少十三份独立签收')
    for h in HORIZONS:
        if prior['manifests'][h]['legacy_s7_prefix'] != {
                r['unit_id']:50 for r in older if r['horizon'] == h}:
            raise ContractError('W5 S7 历史缺口来源不同')
    binding = dict(first=old_binding, plan_sha256=evidence['plan_sha256'],
        gate_sha256=evidence['gate_sha256'], evidence_sha256=sha256(path), sample_count=13)
    return [(old, older), (prior, recent)], binding, evidence


def resident_admission(observed_peak, reference_window, current):
    """Scale the whole measured scope peak, then leave room for later phases."""
    if observed_peak <= 0 or reference_window < 1 or current < 0:
        raise ContractError('缺少已验收驻留基线')
    estimates = {str(n): max(current, math.ceil(observed_peak*n/reference_window))+MEMORY_MARGIN
                 for n in (2,3,4)}
    admitted = [n for n in (2,3,4) if estimates[str(n)] < MEMORY_LINE]
    if not admitted:
        raise ContractError('W5 驻留与内存余量不通过')
    return dict(cohort_window=max(admitted), observed_peak_bytes=observed_peak,
        reference_window=reference_window, startup_current_bytes=current, margin_bytes=MEMORY_MARGIN,
        active_limit_bytes=MEMORY_LINE, projected_peak_bytes=estimates)


def inherit_checkpoints(plan, old, sources, run):
    inherited = {h: {} for h in HORIZONS}
    for h in HORIZONS:
        before, after = old['manifests'][h], plan['manifests'][h]
        fields = ('horizon','stage','input_hash','parent_hash','stopping_rule',
                  'candidates','fold_indices','halving_rounds')
        if any(before[k] != after[k] for k in fields):
            raise ContractError('W5 继承的科学身份不同')
        units = {u['unit_id']: u for u in training_units(before)}
        for row in (r for r in sources if r['horizon'] == h):
            uid = row['unit_id']
            receipt = v4.read_json(Path(row['receipt_path']), row['receipt_sha256'])
            if (receipt['manifest_hash'] != logical_hash(before) or receipt['through'] != 50
                    or receipt['path'] != row['payload'] or receipt['sha256'] != row['payload_sha256']):
                raise ContractError('W5 继承收据身份不同')
            value = v4.read_json(Path(receipt['path']), receipt['sha256'])
            verify_unit(before, units[uid], value, run.expected, through=50)
            rebound = dict(value, manifest_hash=logical_hash(after))
            verify_unit(after, units[uid], rebound, run.expected, through=50)
            inherited[h][uid] = rebound
            run.store.put(f'phases/carried-50/{uid}.json', dict(**receipt,
                source_receipt=row['receipt_path'], source_receipt_sha256=row['receipt_sha256'],
                rebound_manifest_hash=rebound['manifest_hash'], rebound_payload_hash=logical_hash(rebound),
                legacy_s7_through=after.get('legacy_s7_prefix', {}).get(uid, 0)))
    return inherited


def native_evidence(revision, contract):
    def guard(pointer):
        path = Path((CONTROL / pointer).read_text().strip())
        value, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
        if value['exit_code'] != 0 or value['killed_by_guard']:
            raise ContractError('W5 探针 guard 未正常退出')
        return value, dict(path=str(path), sha256=digest)

    resume_guard, resume_ref = guard('resume-r03-guard.pointer')
    memory_guard, memory_ref = guard('probe-guard.pointer')
    native_log = CONTROL / 'resume-r03.log'
    equivalence = next(json.loads(row) for row in native_log.read_text().splitlines()
                       if row.startswith('{"lightgbm"'))
    proof = costs.read_json(CONTROL / 'probe-measurement.json')
    usage = memory_guard['resource_usage']
    if (proof['revision'] != revision or memory_guard['git_revision'] != revision
            or proof['contract_hash'] != contract.contract_hash()
            or proof['peak_models'] != 15 or proof['remaining_models'] != 0
            or usage['memory_peak_bytes'] >= 80 << 30 or usage['swap_peak_bytes'] != 0
            or resume_guard['resource_usage']['wall_seconds'] + usage['wall_seconds'] >= 1800
            or equivalence['resumed']['text'] is not False
            or not all(equivalence['replayed'][k] for k in ('text', 'predictions', 'selection'))):
        raise ContractError('W5 正式运行前探针尚未签收')
    return dict(memory=proof, memory_guard=memory_ref, resume_guard=resume_ref, equivalence=equivalence,
                equivalence_log_sha256=sha256(native_log), peak_memory_bytes=usage['memory_peak_bytes'])


def parallel_evidence(control, revision, contract):
    proof = costs.read_json(control/'parallel-proof.json')
    pointer = proof.get('guard_pointer', 'parallel-guard.pointer')
    if pointer not in ('parallel-guard.pointer', 'parallel-memory-guard.pointer'):
        raise ContractError('W5 并行 guard 路径不符')
    path = Path((control/pointer).read_text().strip())
    guard, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    usage = guard['resource_usage']
    settings = proof['settings']
    if (proof['revision'] != revision or guard['git_revision'] != revision
            or proof['contract_hash'] != contract.contract_hash() or guard['exit_code'] != 0
            or guard['killed_by_guard'] or usage['memory_peak_bytes'] >= 80 << 30
            or usage['swap_peak_bytes'] or usage['wall_seconds'] >= 1800
            or set(settings) != {'cohort_window','bin_slots','fold_parallel'}
            or settings['cohort_window'] not in (1,2) or settings['bin_slots'] not in (1,8)
            or not {'reuse','combined'} <= set(proof['enabled_checks'])
            or proof['resident_peak'] != 15*settings['cohort_window']
            or not all(proof['comparisons'][name]['equal'] for name in proof['enabled_checks'])):
        raise ContractError('W5 续跑并行探针未通过准入')
    return dict(**proof, guard_path=str(path), guard_sha256=digest, guard_usage=usage)


class Run:
    def __init__(self, contract, monitor, ledger, cache, expired, elapsed, folds, store=None, *,
                 control=CONTROL, hot=HOT, settings=None, capacity_check=None):
        self.contract, self.monitor, self.ledger = contract, monitor, ledger
        self.cache, self.expired, self.store = cache, expired, store
        self.elapsed = elapsed
        self.expected = {f.fold_id: len(f.validation_dates) for f in folds}
        self.control, self.hot = control, hot
        self.settings = settings or dict(cohort_window=1, bin_slots=1, fold_parallel=False)
        self.phase_meters = {}
        self.capacity_check = capacity_check

    def check_time(self):
        if self.expired():
            raise W5TimeLimit()

    def phase(self, name, manifest, jobs, through, *, supplement=False, measure=False):
        self.check_time()
        results, measured, timings = {}, {}, {}
        prefix = Path('phases') / name
        meter_key = Path('meters') / (name+'.json')
        lock = threading.Lock()
        for job in jobs:
            self.check_time()
            path = prefix / (job['id'] + '.json')
            if self.store is None or self.store.absent(self.store.root / path):
                continue
            receipt = self.store.read(path)
            blob = self.store.root / prefix / (job['id'] + '.json.gz')
            if (receipt['manifest_hash'] != job['manifest_hash']
                    or receipt['prefix_hash'] != logical_hash(job.get('prefix'))
                    or receipt['path'] != str(blob) or receipt['through'] != through):
                raise ContractError('W5 恢复身份与减半点不符')
            results[job['id']] = v4.read_json(blob, receipt['sha256'])
            verify_unit(manifest, job['unit'], results[job['id']], self.expected, through=through)
            measured[job['id']] = receipt['cost']

        def complete(job, result, states):
            if result['censored']:
                return
            uid = job['id']
            science = first.payload(result)
            verify_unit(manifest, job['unit'], science, self.expected, through=through)
            cost = self.ledger.completed(uid, result)
            # 同一单元跨多个减半点时，各次记录只计入该次派发。
            with self.ledger.lock:
                self.ledger.values.pop(uid, None)
            if self.store is not None:
                blob = prefix / (uid + '.json.gz')
                local = self.hot / (uid+'.json.gz')
                local.write_bytes(gzip.compress(first.encoded(science), compresslevel=1, mtime=0))
                bound = self.store.publish(local, self.store.root / blob)
                local.unlink()
            begin_cpu, begin_wall = timings[uid]
            cost['active_phase_seconds'] = self.elapsed()-begin_wall
            if self.settings['cohort_window'] == 1:
                cost['scope_cpu_seconds'] = self.monitor.read_cpu()-begin_cpu
            if self.store is not None:
                self.store.put(prefix / (uid + '.json'), dict(**bound, cost=cost, through=through,
                    manifest_hash=job['manifest_hash'], prefix_hash=logical_hash(job.get('prefix'))))
            with lock:
                results[uid], measured[uid] = science, cost
                self.monitor.completed += 1
                durable_json(self.control / 'progress.json', dict(phase=name, completed=len(results),
                    expected=len(jobs), iteration=through, last=uid, peak_models=self.ledger.peak_models))
            print(json.dumps(dict(event='w5_unit', phase=name, unit=uid, iteration=result['stopped_iteration'],
                                  status=result['status'], cost=cost), ensure_ascii=False), flush=True)

        def event(kind, **fields):
            if kind == 'cohort_start':
                timings[fields['id']] = self.monitor.read_cpu(), self.elapsed()
            self.ledger.event(kind, **fields)

        pending = [j for j in jobs if j['id'] not in results]
        if measure and pending and len(pending) != len(jobs):
            raise ContractError('速度门样本存在缺口且无完整同批墙钟')
        if pending:
            if self.capacity_check is not None:
                self.capacity_check()
            options = dict(workers=16, evaluation_workers=8, **self.settings,
                path_factory=self.ledger.path_factory(), dataset_cache=self.cache, deadline=self.expired,
                on_complete=complete, event=event)
            start_cpu, start_wall = self.monitor.read_cpu(), self.elapsed()
            if supplement:
                run_m10_supplement(pending, self.contract, **options)
            else:
                run_cohort_queue(self.contract, pending, **options)
            if measure and len(results) == len(jobs):
                meter = dict(ids=sorted(results), cpu=self.monitor.read_cpu()-start_cpu,
                             wall=self.elapsed()-start_wall, manifest_hash=logical_hash(manifest))
                self.store.put(meter_key, meter)
        if measure and len(results) == len(jobs):
            meter = self.store.read(meter_key)
            if meter['ids'] != sorted(results) or meter['manifest_hash'] != logical_hash(manifest):
                raise ContractError('速度门同批墙钟与签收覆盖不同')
            self.phase_meters[name] = meter
        self.check_time()
        if len(results) != len(jobs):
            raise ContractError('W5 有未签收单元，保留已完成的检查点')
        return results, measured


def jobs_for(manifest, folds, data, subsets):
    return [dict(id=u['unit_id'], unit=u, folds=folds, block_for=first.block_lookup(data),
                 subsets=subsets, manifest_hash=logical_hash(manifest), stopping_rule='D8')
            for u in training_units(manifest)]


def speed_gate(plan, run, jobs, pools, carry, elapsed, *, continuing):
    manifests, store = plan['manifests'], run.store
    profiles = proxy_profiles(manifests)
    # 每个周期分层抽样，已签收单元不参与新测速。
    sample = {}
    for h, n in zip(HORIZONS, (3, 3) if continuing else (3, 4), strict=True):
        ordered = sorted((j for j in jobs[h] if j['id'] not in carry[h]),
                         key=lambda j: phase_cpu(profiles[h, j['unit']['tree_id']], 0, 5))
        sample[h] = [ordered[round(i * (len(ordered)-1) / (n-1))] for i in range(n)]
        if continuing:
            sample[h] = ordered_jobs(sample[h])
    gate_path = run.control / 'speed-gate.json'
    gate = costs.read_json(gate_path) if gate_path.exists() else None
    if gate is not None and gate['plan_hash'] != logical_hash(plan):
        raise ContractError('速度门所属清单不同')
    if gate is not None and not gate['admitted']:
        return gate, {}, {}
    current, last_phase, measurements = {}, {}, {}
    for h in HORIZONS:
        current[h], measurements[h] = run.phase(f'{h}-50-sample', manifests[h],
                                  [dict(j, through=50) for j in sample[h]], 50, measure=continuing)
        current[h].update(carry[h])
        last_phase[h] = {**dict.fromkeys(carry[h], 'carried-50'),
                         **{j['id']: f'{h}-50-sample' for j in sample[h]}}
    if gate is None:
        if continuing:
            cpu = sum(r['cpu'] for r in run.phase_meters.values())
            wall = sum(r['wall'] for r in run.phase_meters.values())
        else:
            meters = [row for horizon in measurements.values() for row in horizon.values()]
            cpu = sum(r['scope_cpu_seconds'] for r in meters)
            wall = sum(r['active_phase_seconds'] for r in meters)
        projection = replay_projection(profiles,
            [(h, j['unit']['tree_id']) for h in HORIZONS for j in sample[h]],
            elapsed(), cpu, wall,
            inherited=[(h, pools[h][uid]['unit']['tree_id']) for h in HORIZONS for uid in carry[h]],
            limit=plan['speed_gate_seconds'])
        gate = dict(**projection, plan_hash=logical_hash(plan))
        durable_json(gate_path, gate)
    if gate['plan_hash'] != logical_hash(plan):
        raise ContractError('速度门所属清单不同')
    store.put('speed-gate.json', gate)
    print(json.dumps(dict(event='w5_speed_gate', **gate)), flush=True)
    if not gate['admitted']:
        durable_json(run.control / 'stopped.json', dict(status='speed_gate_stop', **gate))
    return gate, current, last_phase


def business(plan, run, data, folds, subsets, elapsed, *, inherited=None):
    manifests, store = plan['manifests'], run.store
    jobs = {h: jobs_for(manifests[h], folds, data[h], subsets) for h in HORIZONS}
    pools = {h: {j['id']: j for j in jobs[h]} for h in HORIZONS}
    for j in (j for rows in jobs.values() for j in rows):
        run.ledger.candidates[j['unit']['candidates'][0]['candidate_id']] = j['id']

    carry = inherited or {h: {} for h in HORIZONS}
    gate = None
    if plan['speed_gate_seconds'] is None:
        current = {h:dict(carry[h]) for h in HORIZONS}
        last_phase = {h:dict.fromkeys(carry[h], 'carried-50') for h in HORIZONS}
    else:
        gate, current, last_phase = speed_gate(plan, run, jobs, pools, carry, elapsed,
                                              continuing=bool(inherited))
        if not gate['admitted']:
            return 'speed_gate_stop'

    survivors, final_audits, final_sources = {}, {}, {}
    for h in HORIZONS:
        active = list(pools[h])
        rows, last = current[h], last_phase[h]
        for round_number in (*ROUNDS, None):
            pending = []
            for uid in active:
                prior = rows.get(uid)
                if prior and (prior['status'] == 'development_complete' or prior['stopped_iteration'] == round_number):
                    continue
                job = dict(pools[h][uid], through=round_number)
                if prior:
                    job['prefix'] = prior
                pending.append(job)
            name = f'{h}-{round_number or "tail"}'
            if inherited:
                pending = ordered_jobs(pending)
            fresh, _ = run.phase(name, manifests[h], pending, round_number)
            rows.update(fresh)
            last.update({uid: name for uid in fresh})
            if round_number is not None:
                state = halving({uid: rows[uid] for uid in active}, round_number)
                active = state['survivors']
                store.put(f'{h}/halving-{round_number}.json', dict(**state,
                    plan_hash=logical_hash(plan), checkpoint_phases={uid: last[uid] for uid in active}))
        survivors[h] = [pools[h][uid]['unit']['candidates'][0] for uid in active]
        final_audits[h] = [protection(row) for row in rows.values()]
        final_sources[h] = {uid: f'phases/{phase}/{uid}.json' for uid, phase in last.items()}
    run.check_time()
    store.put('frozen-survivors.json', dict(plan_hash=logical_hash(plan), candidates=survivors))
    m10 = m10_jobs(survivors, folds=folds, block_for=first.block_lookup(data['m10']),
                   manifest_hash=v4.COLLECTION_SHA, subsets=subsets)
    supplement = dict(horizon='m10', stage=2, stopping_rule='D8', purpose='evaluation_only', report_s7=True,
        contract_hash=run.contract.contract_hash(), input_hash=v4.COLLECTION_SHA,
        candidates=[j['unit']['candidates'][0] for j in m10], survivor_hash=logical_hash(survivors))
    store.put('m10/manifest.json', supplement)
    for j in m10:
        j['manifest_hash'] = logical_hash(supplement)
        run.ledger.candidates[j['unit']['candidates'][0]['candidate_id']] = j['id']
    run.phase('m10', supplement, m10, None, supplement=True)
    run.check_time()
    store.put('result.json', dict(status='await_sharpe_threshold', plan_hash=logical_hash(plan),
        metrics_receipts={**final_sources, 'm10': {j['id']: f"phases/m10/{j['id']}.json" for j in m10}},
        survivors=survivors, protection_a=final_audits, protection_a_summary={
            h: summarize_audits(rows) for h, rows in final_audits.items()}, speed_gate=gate,
        selection_started=False, refit_started=False, test_payloads_read=0))
    return 'await_sharpe_threshold'


def launch(args):
    import lightgbm as lgb

    second = args.phase == 'resume2'
    resume = args.phase in ('resume', 'resume2')
    task, limit, plan_revision = {
        'resume2': (SECOND_RESUME_TASK, SECOND_RESUME_LIMIT, SECOND_RESUME_REVISION),
        'resume': (RESUME_TASK, RESUME_LIMIT, RESUME_REVISION),
    }.get(args.phase, (TASK, LIMIT, PLAN_REVISION))
    control, hot, output = (CONTROL.with_name(task), HOT.with_name('wangly-'+task), OUTPUT.with_name(task))
    if (os.getuid() != 1007 or Path.home() != Path('/home/wangly')
            or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip()
            or subprocess.run(['git', 'merge-base', '--is-ancestor', plan_revision, args.revision]).returncode):
        raise ContractError('W5 必须在 wangly 已发布且清洁的正式检出运行')
    for path in (control, hot):
        if any(p.is_symlink() for p in (path, *path.parents)) or path.exists() and path.stat().st_uid != os.getuid():
            raise ContractError('W5 任务目录边界不同')
        path.mkdir(mode=0o700, exist_ok=True)
    if os.environ.get('MALLOC_ARENA_MAX') != '2' or sha256(lgb.basic._LIB._name) != v4.LIBRARY_SHA:
        raise ContractError('实际分配器或 LightGBM 原库身份不同')
    group = queue.scope_path()
    quota, period = map(int, (group / 'cpu.max').read_text().split())
    if quota != 16*period or int((group/'memory.max').read_text()) != 100 << 30 or int((group/'memory.swap.max').read_text()):
        raise ContractError('W5 实际 guard 未绑定16核、100GiB、swap0')
    started = time.time()
    contract = load_contract(V2_CONFIG)
    queue.CONTROL = control
    capacity = first.admission(task=task)
    # 同一公共 guard 持有账户计算锁，程序内不再重复取锁。
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    (hot / 'reads').mkdir(exist_ok=True)
    v4.sources.HOT = hot
    monitor = queue.Monitor()
    monitor.sample()
    monitor.thread.start()
    expired = threading.Event()
    clock = None
    timer = None
    store = None
    cache = None
    plan = None
    run_id = uuid.uuid4().hex[:12]
    status = 'failed'
    error = None

    def elapsed():
        if clock is None:
            return time.time() - started
        end = time.time()
        origin = clock['started_epoch']
        paused = sum(max(0., b-max(origin, a)) for a, b in
                     pause_intervals(logs, end=end, start_event='frozen'))
        return max(0., end-origin-paused)

    def check():
        monitor.check()
        if resume and (control/'coordination-stop.json').exists():
            raise ContractError('因子候选线已进入 running，W5 停止')
        return expired.is_set()

    settings = None
    carry_batches = []
    ledger = first.CpuLedger({}, monitor.check, resident_limit=15)
    try:
        if args.phase != 'probe':
            if second:
                proof = parallel_evidence(CONTROL.with_name(RESUME_TASK), PARALLEL_REFERENCE, contract)
            elif resume:
                proof = parallel_evidence(control, args.revision, contract)
            else:
                proof = native_evidence(args.revision, contract)
            plan = build_plan(contract, bind_stage1(), args.revision, dict(user_confirmed=True,
                reference=(f'PLAN W5 {args.phase} {plan_revision[:8]}' if second
                           else 'PLAN W5 续跑 82e90c2b' if resume
                           else 'PLAN W1.6–7 / W5 及会话 01a1aed7-46e3-7612-8e01-aa1e91d04dfd'),
                phases=['development-stage2', 'm10-evaluation-only'], native_acceptance=proof))
            if resume:
                settings = dict(proof['settings'])
                if second:
                    carry_batches, binding, evidence = second_inherited_source()
                    formal = evidence['formal_guard']
                    guard = v4.read_json(Path(formal['path']), formal['sha256'])
                    if (guard['git_revision'] != PARALLEL_REFERENCE or guard['killed_by_guard']
                            or guard['exit_code'] != 3 or guard['resource_usage'] != formal['resource_usage']
                            or guard['resource_usage']['swap_peak_bytes'] != 0):
                        raise ContractError('W5 第一次续跑内存凭证不同')
                    admission = resident_admission(guard['resource_usage']['memory_peak_bytes'],
                        settings['cohort_window'], int((group/'memory.current').read_text()))
                    memory_path = control/'resident-admission.json'
                    if memory_path.exists():
                        initial = costs.read_json(memory_path)
                        if admission['cohort_window'] < initial['cohort_window']:
                            raise ContractError('W5 恢复时驻留内存准入不足')
                        admission = initial
                    immutable_json(memory_path, admission)
                    settings['cohort_window'] = admission['cohort_window']
                    plan['resident_admission'] = admission
                else:
                    previous, sources, binding = inherited_source()
                    carry_batches = [(previous, sources)]
                ledger = first.CpuLedger({}, monitor.check, resident_limit=15*settings['cohort_window'])
                plan.update(schema=f'szse344-b6-w5-{args.phase}-v1', plan_revision=plan_revision,
                    previous=binding, limit_seconds=limit, speed_gate_seconds=None if second else limit,
                    resident_models=15*settings['cohort_window'], **settings)
                for h, m in plan['manifests'].items():
                    m['legacy_s7_prefix'] = {r['unit_id']:50 for r in carry_batches[0][1] if r['horizon'] == h}
            clock_path = control / 'clock.json'
            if not clock_path.exists():
                immutable_json(clock_path, dict(plan_hash=logical_hash(plan), started_epoch=started))
            clock = costs.read_json(clock_path)
            if clock['plan_hash'] != logical_hash(plan):
                raise ContractError('W5 时钟所属清单不同')
            log_path = control / 'trading-logs.json'
            logs = sorted(set((costs.read_json(log_path) if log_path.exists() else []) + event_log_paths()))
            durable_json(log_path, logs)
            if elapsed() >= limit:
                raise W5TimeLimit()
            timer = ActiveTimer(limit-elapsed(), expired.set)
            timer.start()
            store = first.Store(root=output, control=control/'published', hot=hot)
            key_prefix = output.relative_to('/home/wangly/hdd-store').as_posix() + '/'
            page = store.objects.page(key_prefix, limit=1000)
            if not page['complete']:
                raise ContractError('W5 已有对象超出计划数量')
            store.published_bytes = sum(row['bytes'] for row in page['rows'])
            store.put('plan.json', plan)
        data, folds, source = v4.prepare(contract, full_development=True)
        subsets, constituent = v4.prepare_subsets(folds)
        if len(folds) != 15 or sum(len(f.validation_dates) for f in folds) != 308:
            raise ContractError('W5 折或OOF日期数不同')
        cache = DatasetCache(hot/'bins', v4.COLLECTION_SHA, budget_bytes=4 << 30,
                             bin_threads=settings['bin_slots'] if settings else 1,
                             temporary_root=hot, temporary_budget=8 << 30)
        cache.check_fields = restore_current_weights
        run = Run(contract, monitor, ledger, cache, check, elapsed, folds, store,
                  control=control, hot=hot, settings=settings,
                  capacity_check=(lambda: first.admission(task=task)) if second else None)
        if args.phase == 'probe':
            probe_plan = build_plan(contract, {'manifests': {h: 'bounded-probe' for h in HORIZONS}},
                                    args.revision, {})
            h = 'close'
            manifest = probe_plan['manifests'][h]
            job = max(jobs_for(manifest, folds, data[h], subsets),
                      key=lambda j: (j['unit']['candidates'][0]['max_bin'],
                                     j['unit']['candidates'][0]['num_leaves'],
                                     -j['unit']['candidates'][0]['min_data_in_leaf']))
            ledger.candidates[job['unit']['candidates'][0]['candidate_id']] = job['id']
            prefix, _ = run.phase('probe-50', manifest, [dict(job, through=50)], 50)
            run.phase('probe-100', manifest, [dict(job, through=100, prefix=prefix[job['id']])], 100)
            status = 'probe_passed'
        else:
            run.check_time()
            store.put('input-receipt.json', dict(source=source, constituents=constituent))
            carry = {h: {} for h in HORIZONS} if resume else None
            for previous, sources in carry_batches:
                recovered = inherit_checkpoints(plan, previous, sources, run)
                for h in HORIZONS:
                    carry[h].update(recovered[h])
            status = business(plan, run, data, folds, subsets, elapsed, inherited=carry)
    except W5TimeLimit:
        status = 'time_limit_stop'
    except BaseException:
        error = traceback.format_exc()
        durable_json(control / f'error-{run_id}.json', dict(status='failed', traceback=error))
        raise
    finally:
        if timer is not None:
            timer.cancel()
            timer.join(2)
        if cache is not None:
            cache.close()
        monitor.stop.set()
        monitor.thread.join(10)
        resource = monitor.sample(final=True)
        outcome = dict(status=status, revision=args.revision, contract_hash=contract.contract_hash(),
            elapsed_seconds=elapsed(), resources=resource, peak_models=ledger.peak_models,
            remaining_models=ledger.current_models, capacity=capacity, error=error,
            executable=sys.executable, library_sha256=v4.LIBRARY_SHA)
        if second:
            outcome['limit_seconds'] = limit
        durable_json(control/f'{args.phase}-{run_id}.json', outcome)
        if store is not None:
            store.put(f'rounds/{run_id}.json', outcome)
        if status == 'probe_passed' and not monitor.error:
            # 正式运行必须另外绑定 guard 退出状态和续训等价探针。
            durable_json(control/'probe-measurement.json', outcome)
        if status == 'await_sharpe_threshold' and not monitor.error:
            durable_json(control/'complete.json', outcome)
        elif status == 'time_limit_stop':
            durable_json(control/'stopped.json', outcome)
    monitor.check()
    print(json.dumps(dict(event='w5_exit', status=status), ensure_ascii=False), flush=True)
    return {'speed_gate_stop': 3, 'time_limit_stop': 5}.get(status, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('probe', 'run', 'resume', 'resume2'))
    parser.add_argument('--revision', required=True)
    raise SystemExit(launch(parser.parse_args()))


if __name__ == '__main__':
    main()
