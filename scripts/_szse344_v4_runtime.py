"""V4 的分层 CPU 代理、连续派发计量和可恢复工期预算。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import time

import numpy as np

from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import immutable_json
from sirui_trading_window import event_log_paths, pause_intervals


LIMIT = 36000
AUTHORIZED_ROUND = 'rerun-20261104'


def predict_cpu(row, measured):
    """周期之间合并样本；学习率代理及树比例都只使用已签收 CPU。"""
    exact = [r for r in measured if (r['target'], r['tree'], r['rate']) ==
             (row['target'], row['tree'], row['rate'])]
    same = [r for r in measured if (r['target'], r['tree']) == (row['target'], row['tree'])]
    ratio, ratio_source = 1., None
    donors = same
    if not donors:
        donors = [r for r in measured if r['target'] == row['target']]
        regression = [r for r in measured if r['target'] != 'LONG20']
        paired = []
        for target in sorted({r['target'] for r in regression}):
            costs = {tree: [r['cpu_seconds'] * r['rate'] for r in regression
                            if r['target'] == target and r['tree'] == tree] for tree in ('S', 'D')}
            if all(costs.values()):
                paired.append(float(np.mean(costs['D']) / np.mean(costs['S'])))
        if paired:
            deep_shallow, ratio_source = float(np.mean(paired)), 'paired_regression_targets'
        else:
            costs = {tree: [r['cpu_seconds'] * r['rate'] for r in regression
                            if r['tree'] == tree] for tree in ('S', 'D')}
            if not all(costs.values()):
                return None
            deep_shallow = float(np.mean(costs['D']) / np.mean(costs['S']))
            ratio_source = 'pooled_regression_targets'
        if not donors:
            return None
        ratio = deep_shallow if row['tree'] == 'D' else 1. / deep_shallow
    estimate = float(np.mean([r['cpu_seconds'] for r in exact])) if exact else float(
        np.mean([r['cpu_seconds'] * r['rate'] for r in donors]) * ratio / row['rate'])
    ceiling = row['unit']['candidates'][0]['max_boost_round']
    full_ceiling = estimate if exact else max(estimate, float(max(
        r['cpu_seconds'] / r['stopped_iteration'] for r in donors) * ratio * ceiling))
    return dict(cpu_seconds=estimate, ceiling_cpu_seconds=full_ceiling,
                source='measured_stratum' if exact else 'inverse_learning_rate' if same else 'tree_ratio',
                donors=[r['id'] for r in (exact or donors)], tree_ratio=ratio,
                tree_ratio_source=ratio_source, ceiling_rounds=ceiling)


def projection(plan, measured, elapsed, effective_cores):
    if not 0 < effective_cores <= 16.05 or elapsed < 0:
        raise ContractError('V4速度门缺少有效的连续派发核数或本轮时钟')
    accepted = {r['id'] for r in measured}
    pending = []
    for row in plan:
        if row['id'] in accepted:
            continue
        estimate = predict_cpu(row, measured)
        if estimate is None:
            raise ContractError('V4分层代理缺少目标或树成本样本：' + row['id'])
        pending.append(dict(id=row['id'], **estimate))
    cpu = sum(r['cpu_seconds'] for r in pending)
    ceiling_cpu = sum(r['ceiling_cpu_seconds'] for r in pending)
    tail = max((r['wall_seconds'] for r in measured), default=0.) if pending else 0.
    validation = []
    for row in measured:
        registered = next(r for r in plan if r['id'] == row['id'])
        estimate = predict_cpu(registered, [r for r in measured if r['id'] != row['id']])
        validation.append(dict(id=row['id'], actual_cpu_seconds=row['cpu_seconds'], prediction=estimate,
            relative_error=None if estimate is None else estimate['cpu_seconds']/row['cpu_seconds']-1))
    errors = [r['relative_error'] for r in validation if r['relative_error'] is not None]
    total = elapsed + cpu / effective_cores + tail
    return dict(completed_units=len(measured), remaining_units=len(pending), pending=pending,
        round_elapsed_seconds=elapsed, effective_cores=effective_cores,
        remaining_cpu_seconds=cpu, remaining_compute_seconds=cpu/effective_cores,
        longest_unit_tail_seconds=tail, projected_wall_seconds=total,
        full_ceiling_projected_wall_seconds=elapsed+ceiling_cpu/effective_cores+tail,
        full_ceiling_remaining_cpu_seconds=ceiling_cpu, limit_seconds=LIMIT, admitted=total <= LIMIT,
        leave_one_out=validation, leave_one_out_predictable=len(errors),
        leave_one_out_mape=None if not errors else float(np.mean(np.abs(errors))),
        leave_one_out_max_absolute_relative_error=None if not errors else float(max(np.abs(errors))),
        boundary='round elapsed + pending whole-unit CPU proxy / steady dispatch cores + longest accepted unit wall tail',
        ceiling_boundary='unmeasured strata run to round ceiling at maximum observed donor CPU/round; modeled bound')


class RoundBudget:
    def __init__(self, root, study, release_notice_at, *, started_epoch=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        released = datetime.fromisoformat(release_notice_at).timestamp()
        now = time.time()
        if released > now or released < datetime.fromisoformat('2026-11-04T23:02:22+08:00').timestamp():
            raise ContractError('V4需要本次安排之后的真实F释放通知')
        path = self.root/'clock.json'
        if not path.exists():
            start = now if started_epoch is None else started_epoch
            if not released <= start <= now:
                raise ContractError('V4本轮启动时间早于释放通知或晚于当前时刻')
            immutable_json(path, dict(study_hash=study, started_epoch=start,
                release_notice_at=release_notice_at, limit_seconds=LIMIT))
        self.clock = json.loads(path.read_text())
        if self.clock['study_hash'] != study or self.clock['release_notice_at'] != release_notice_at:
            raise ContractError('V4本轮时钟恢复身份不同')
        logs_path = self.root/'trading-logs.json'
        self.logs = sorted(set((json.loads(logs_path.read_text()) if logs_path.exists() else []) + event_log_paths()))
        durable_json(logs_path, self.logs)
        self.check()

    def elapsed(self):
        now = time.time()
        start = self.clock['started_epoch']
        paused = sum(max(0., stop-max(start, begin)) for begin, stop in
                     pause_intervals(self.logs, end=now, start_event='frozen'))
        return max(0., now-start-paused)

    def check(self):
        if (self.root/'stop.json').exists():
            raise ContractError('V4本轮已有停止凭证，不启动恢复轮')
        if self.elapsed() >= LIMIT:
            raise ContractError('V4本轮已达到10小时硬上限，不启动恢复轮')


class DispatchMeter:
    """用填充结束后的连续补位派发边界计量，保留边界间全部空档。"""
    def __init__(self, initial_ids, budget, read_cpu):
        self.initial = set(initial_ids)
        self.initialized = set()
        self.budget, self.read_cpu = budget, read_cpu
        self.cycles = []

    def event(self, kind, **fields):
        if kind == 'initialization_released':
            self.initialized.add(fields['id'])
        if kind == 'cohort_start' and fields['id'] not in self.initial and self.initial <= self.initialized:
            self.cycles.append(dict(id=fields['id'], elapsed=self.budget.elapsed(), cpu=self.read_cpu()))

    def measurement(self):
        if len(self.cycles) < 2:
            raise ContractError('V4尚无填充后两个连续补位派发边界')
        first, last = self.cycles[0], self.cycles[-1]
        wall, cpu = last['elapsed']-first['elapsed'], last['cpu']-first['cpu']
        if wall <= 0 or cpu <= 0:
            raise ContractError('V4连续派发周期计量无效')
        return dict(wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu/wall,
                    boundaries=list(self.cycles), cycles=len(self.cycles)-1)
