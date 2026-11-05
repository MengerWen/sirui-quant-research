"""D8 的锚点停止、真实最好点及保护 A；R0 继续由原停止器提供。"""
from __future__ import annotations

import math

from .contracts import ContractError

FIELDS = ('mean_bp', 'sharpe')
OLD_DELTAS = {'mean_bp': .1, 'sharpe': .01}


def standard_errors(score):
    """优先使用样本累计量；曲线仅有统计量时沿 V5 还原标准误。"""
    n = score['days']
    if type(n) not in (int, float) or not math.isfinite(n) or n < 2 or int(n) != n:
        raise ContractError('Standard errors require at least two actual OOF days')
    total = score.get('total')
    if total is not None:
        if total['n'] != n or not all(math.isfinite(total[k]) for k in ('sum', 'sum_sq')):
            raise ContractError('OOF metric and accumulator identities differ')
        variance = (total['sum_sq'] - total['sum'] ** 2 / n) / (n - 1)
        if variance < -1e-12:
            raise ContractError('OOF sample variance is negative')
        mean_error = math.sqrt(max(0., variance)) * 1e4 / math.sqrt(n)
    else:
        mean, t = score['mean_bp'], score.get('t')
        if (mean is None or t is None or not math.isfinite(mean) or not math.isfinite(t)
                or mean == 0 or t == 0 or mean / t <= 0):
            raise ContractError('Daily variance is not identifiable from this checkpoint')
        mean_error = abs(mean / t)
    sharpe = score['sharpe']
    return dict(mean_bp=mean_error, sharpe=None if sharpe is None else
                math.sqrt((252 + sharpe * sharpe / 2) / n))


class StandardErrorStopper:
    def __init__(self, learning_rate, lanes, k=.5):
        if (not math.isfinite(learning_rate) or learning_rate <= 0
                or not math.isfinite(k) or k <= 0 or not lanes
                or len(set(lanes)) != len(lanes)):
            raise ContractError('Invalid standard-error stopping settings')
        self.patience, self.lanes, self.k = math.ceil(20 / learning_rate), tuple(lanes), k
        self.best, self.errors, self.improved_at = {}, {}, {}
        self.anchor_at, self.true_best, self.true_best_at = {}, {}, {}
        self.old_best, self.small_improvements = {}, {}
        self.previous = 0

    score_errors = staticmethod(standard_errors)

    def update(self, iteration, scores):
        if iteration <= self.previous or set(scores) != set(self.lanes):
            raise ContractError('Replay checkpoints must increase with complete tracked lanes')
        for lane in self.lanes:
            errors = self.score_errors(scores[lane])
            for field in FIELDS:
                key, value = (lane, field), scores[lane][field]
                if value is None or not math.isfinite(value):
                    continue
                if errors[field] is None or not math.isfinite(errors[field]):
                    raise ContractError('Finite stopping metric requires a finite standard error')
                if value > self.true_best.get(key, -math.inf):
                    self.true_best[key], self.true_best_at[key] = value, iteration
                if key not in self.best or value > self.best[key] + self.k * self.errors[key]:
                    self.best[key], self.errors[key] = value, errors[field]
                    self.anchor_at[key] = iteration
                    self.improved_at[lane] = iteration
                    self.old_best[key], self.small_improvements[key] = value, 0
                elif value > self.old_best[key] + OLD_DELTAS[field]:
                    self.old_best[key] = value
                    self.small_improvements[key] += 1
        self.previous = iteration
        return iteration >= self.patience and all(
            iteration - self.improved_at.get(lane, 0) >= self.patience for lane in self.lanes)

    def audit(self, stopped_iteration, ceiling, *, primary_lane):
        if stopped_iteration != self.previous or stopped_iteration > ceiling or primary_lane not in self.lanes:
            raise ContractError('Stopping audit must bind the last observed checkpoint and primary lane')
        rows = []
        for lane in self.lanes:
            for field in FIELDS:
                key = (lane, field)
                anchor, best = self.anchor_at.get(key), self.true_best_at.get(key)
                rows.append(dict(strategy=lane[0], q=lane[1], metric=field,
                    last_anchor_iteration=anchor, true_best_iteration=best,
                    true_best_value=self.true_best.get(key), stopped_iteration=stopped_iteration,
                    small_improvements_after_anchor=self.small_improvements.get(key, 0),
                    still_climbing=anchor is not None and best is not None and best > anchor))
        primary = self.true_best_at.get((primary_lane, 'mean_bp'))
        return dict(rule='D8', k=self.k, stopped_iteration=stopped_iteration, ceiling=ceiling,
            still_climbing=any(r['still_climbing'] for r in rows),
            primary_lane=dict(strategy=primary_lane[0], q=primary_lane[1]),
            primary_best_iteration=primary, primary_best_after_90pct=primary is not None and primary > .9 * ceiling,
            lanes=rows)


def primary_lane(candidate, *, pair=False):
    from .szse344_evaluation import tracked_lanes
    return ('L', .2) if candidate['family'] == 'regression' else tracked_lanes(candidate, pair=pair)[0]


def make_stopper(rate, lanes, rule):
    if rule == 'R0':
        from .szse344_evaluation import CohortStopper
        return CohortStopper(rate, lanes)
    if rule == 'D8':
        return StandardErrorStopper(rate, lanes, .5)
    raise ContractError('Unknown stopping rule')


def summarize_audits(audits):
    if not audits:
        raise ContractError('Protection A requires completed candidates')
    n = len(audits)
    climbing = sum(r['still_climbing'] for r in audits)
    near_cap = sum(r['primary_best_after_90pct'] for r in audits)
    return dict(candidates=n, still_climbing=climbing, still_climbing_fraction=climbing / n,
        primary_best_after_90pct=near_cap, primary_best_after_90pct_fraction=near_cap / n)
