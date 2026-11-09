"""每笔毛收益、日等权累计量和完整 OOF 的双指标停止规则。"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np
import pandas as pd

from .contracts import ContractError
from .open5m_330_evaluation import select_quantile_group
from .szse344_contract import QUANTILES


def accumulator(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    return {'n': int(values.size), 'sum': float(values.sum()), 'sum_sq': float(values @ values)}


def merge_accumulators(rows):
    return {key: sum(row[key] for row in rows) for key in ('n', 'sum', 'sum_sq')}


def metrics(total):
    n, summed, squared = total['n'], total['sum'], total['sum_sq']
    if n < 0 or int(n) != n or not np.isfinite([summed, squared]).all() or squared < 0:
        raise ContractError('累计量无效')
    if n == 0:
        return {'days': 0, 'mean_bp': None, 'sharpe': None, 't': None}
    mean = summed / n
    variance = (squared - summed * summed / n) / (n - 1) if n > 1 else 0
    if variance < -1e-12:
        raise ContractError('累计量平方和不一致')
    std = math.sqrt(max(variance, 0))
    return {'days': n, 'mean_bp': mean * 1e4,
        'sharpe': math.sqrt(252) * mean / std if std > 0 else None,
        't': math.sqrt(n) * mean / std if std > 0 else None}


def _portfolio_day(scores, raw_return, no_long, no_short, *, q, short_scores=None,
                   short_return=None, mid_return=None, security_flags=None,
                   return_basis='excess', benchmark_return=None):
    score, returns = np.asarray(scores, float), np.asarray(raw_return, float)
    long_block, short_block = np.asarray(no_long, bool), np.asarray(no_short, bool)
    other = score if short_scores is None else np.asarray(short_scores, float)
    if score.ndim != 1 or not all(x.shape == score.shape for x in (returns, long_block, short_block, other)):
        raise ContractError('日评价数组未对齐')
    if not np.isfinite(score).all() or not np.isfinite(other).all():
        raise ContractError('候选分数必须为有限值')
    long_group = select_quantile_group(score, quantile=q, tail='top')
    short_group = select_quantile_group(other, quantile=q, tail='bottom' if short_scores is None else 'top')
    quote_labels = short_return is not None or mid_return is not None
    if quote_labels:
        if short_return is None or mid_return is None:
            raise ContractError('对手价评价须同时提供空头和中间价收益')
        short_values, mids = np.asarray(short_return, float), np.asarray(mid_return, float)
        if short_values.shape != score.shape or mids.shape != score.shape:
            raise ContractError('对手价评价数组未对齐')
        benchmark = float(mids[np.isfinite(mids)].mean()) if np.isfinite(mids).any() else math.nan
        if return_basis == 'absolute' and benchmark_return is not None:
            benchmark = float(benchmark_return)
    output = {}
    for side, group, blocked, sign in (('L', long_group, long_block, 1), ('S', short_group, short_block, -1)):
        admitted = group.members & ~blocked
        values = short_values if quote_labels and side == 'S' else returns
        priced = admitted & np.isfinite(values)
        # 无头寸沿旧合同记零；有头寸但完全缺估值时保留缺失，不制造零收益。
        output[side] = (float(values[priced].mean()) * (1 if quote_labels else sign)
                        if priced.any() else (0. if not admitted.any() else math.nan))
        if quote_labels:
            output['raw_'+side] = output[side]
            if return_basis == 'excess':
                output[side] += -benchmark if side == 'L' else benchmark
        if quote_labels and side == 'L':
            mid_priced = admitted & np.isfinite(mids)
            adjustment = benchmark if return_basis == 'excess' else 0.
            output['mid_L'] = (float(mids[mid_priced].mean()) - adjustment if mid_priced.any()
                               else (-adjustment if not admitted.any() else math.nan))
            output['benchmark'] = benchmark
            if return_basis == 'absolute':
                output['excess_L'] = output['L'] - benchmark
        output.update({f'{side}_selected': int(group.members.sum()), f'{side}_trades': int(priced.sum()),
            f'{side}_missing_exit': int((admitted & ~priced).sum()), f'{side}_ties': group.tie_inclusions})
        if security_flags is not None:
            output[f'{side}_s7'] = dict(selected=output[f'{side}_selected'], **{
                name: int(np.count_nonzero(flags & group.members))
                for name, flags in security_flags.items()})
    output['A'] = (output['L'] + output['S']) / 2
    if security_flags is not None:
        output['A_s7'] = {key: output['L_s7'][key] + output['S_s7'][key] for key in output['L_s7']}
    return output


def portfolio_day(scores, raw_return, no_long, no_short, *, q, short_scores=None,
                  short_return=None, mid_return=None, security_flags=None,
                  return_basis='absolute', benchmark_return=None, a_allocation='d20'):
    """D20 对手价绝对收益；excess 完整保留历史选股及累计量口径。"""
    if return_basis not in ('absolute', 'excess'):
        raise ContractError('未知收益口径')
    if a_allocation not in ('d20', 'd23') or (
            a_allocation == 'd23' and (return_basis != 'absolute' or short_return is None)):
        raise ContractError('D23 需要绝对对手价两腿')
    args = dict(short_scores=short_scores, short_return=short_return, mid_return=mid_return,
                security_flags=security_flags, return_basis=return_basis,
                benchmark_return=benchmark_return)
    result = _portfolio_day(scores, raw_return, no_long, no_short, q=q, **args)
    if return_basis == 'excess' or short_return is None:
        return result
    half = _portfolio_day(scores, raw_return, no_long, no_short, q=q/2, **args)
    result.update(A_L=half['L'], A_S=half['S'], A_L_trades=half['L_trades'],
                  A_S_trades=half['S_trades'], A_missing_exit=half['L_missing_exit']+half['S_missing_exit'])
    result['A_pending'] = a_allocation == 'd20' and half['L_trades'] != half['S_trades']
    result['A'] = math.nan if result['A_pending'] else (half['L'] + half['S'])/2
    if security_flags is not None:
        result['A_s7'] = half['A_s7']
    return result


def strategy_specs(candidate, *, pair=False):
    if candidate['family'] == 'regression':
        return [(side, q) for q in QUANTILES for side in ('L', 'S', 'A')]
    if pair:
        return [('L', .1), ('S', .1), ('A', .1)]
    return [('L' if candidate['side'] == 'long' else 'S', float(candidate['quantile']))]


def evaluate_checkpoint(candidate, day_scores, blocks, *, paired_scores=None, subsets=None,
                        return_basis='absolute', benchmark_returns=None, a_allocation='d20'):
    """每折每检查点的策略及两条腿；子集独立选股且只供报告。"""
    if len(day_scores) != len(blocks) or (paired_scores is not None and len(paired_scores) != len(blocks)):
        raise ContractError('检查点预测日期未对齐')
    names = ['all', *(subsets or {})]
    specs = strategy_specs(candidate, pair=paired_scores is not None)
    report_s7 = len(blocks) > 0 and getattr(blocks[0], 'security_flags', None) is not None
    daily = []
    for i, (scores, block) in enumerate(zip(day_scores, blocks, strict=True)):
        absolute = return_basis == 'absolute' and getattr(block, 'short_return', None) is not None
        if absolute:
            mids = np.asarray(block.mid_return, float)
            benchmark = (benchmark_returns[i] if benchmark_returns is not None else
                         float(mids[np.isfinite(mids)].mean()) if np.isfinite(mids).any() else math.nan)
        for subset in names:
            mask = np.ones(block.size, bool) if subset == 'all' else np.isin(block.stock_codes, list(subsets[subset][str(block.trade_date)]))
            if not mask.any():
                continue
            first = np.asarray(scores)[mask]
            second = np.asarray(paired_scores[i])[mask] if paired_scores is not None else None
            # Short 单模型也选择其最高分股票。
            if candidate['family'] == 'ranking' and candidate['side'] == 'short' and second is None:
                second = first
            by_q = {}
            flags = getattr(block, 'security_flags', None)
            flags = {name: values[mask] for name, values in flags.items()} if flags is not None else None
            for side, q in specs:
                if q not in by_q:
                    quote_args = {}
                    if getattr(block, 'short_return', None) is not None:
                        quote_args = dict(short_return=block.short_return[mask], mid_return=block.mid_return[mask])
                    by_q[q] = portfolio_day(first, block.raw_return[mask], block.no_long[mask], block.no_short[mask],
                                             q=q, short_scores=second, security_flags=flags,
                                             return_basis=return_basis,
                                             a_allocation=a_allocation,
                                             benchmark_return=benchmark if absolute else None, **quote_args)
                result = by_q[q]
                a = absolute and side == 'A'
                extra = (dict(return_basis='absolute', excess_L=result['excess_L'],
                    L_trades=result['A_L_trades'] if a else result['L_trades'],
                    S_trades=result['A_S_trades'] if a else result['S_trades'],
                    A_pending=result['A_pending'] if a else False) if absolute else {})
                daily.append(dict(date=str(block.trade_date), subset=subset, strategy=side, q=q,
                    value=result[side], L=result['A_L'] if a else result['L'], S=result['A_S'] if a else result['S'],
                    missing_exit=result['A_missing_exit'] if a else result['L_missing_exit'] + result['S_missing_exit'],
                    **extra,
                    **({'s7': result[f'{side}_s7']} if flags is not None else {}),
                    **({k: result[k] for k in ('mid_L', 'benchmark')} if 'mid_L' in result else {})))
    records = []
    for subset in names:
        for side, q in specs:
            values = [r for r in daily if r['subset'] == subset and r['strategy'] == side and r['q'] == q]
            absolute = bool(values and 'return_basis' in values[0])
            pending = absolute and any(r['A_pending'] for r in values)
            records.append(dict(subset=subset, strategy=side, q=q,
                total=accumulator([] if pending else [r['value'] for r in values]),
                long=accumulator([r['L'] for r in values]), short=accumulator([r['S'] for r in values]),
                expected_days=len(blocks), missing_days=len(blocks)-sum(bool(np.isfinite(r['value'])) for r in values),
                long_missing_days=len(blocks)-sum(bool(np.isfinite(r['L'])) for r in values),
                short_missing_days=len(blocks)-sum(bool(np.isfinite(r['S'])) for r in values),
                missing_exit=sum(r['missing_exit'] for r in values),
                **({'mid_long': accumulator([r['mid_L'] for r in values])} if values and 'mid_L' in values[0] else {}),
                **(dict(return_basis='absolute', A_pending=pending,
                    unequal_days=sum(r['L_trades'] != r['S_trades'] for r in values),
                    benchmark=accumulator([r['benchmark'] for r in values]),
                    excess_long=accumulator([r['excess_L'] for r in values])) if absolute else {}),
                **({'s7': sum_s7(values)} if report_s7 else {})))
    return records, daily


def tracked_lanes(candidate, *, pair=False):
    if pair:
        return (('A', .1),)
    if candidate['family'] == 'regression':
        return tuple((side, q) for q in (.05, .20) for side in ('L', 'A'))
    return (('L' if candidate['side'] == 'long' else 'S', float(candidate['quantile'])),)


def evaluate_excess_checkpoint(*args, **kwargs):
    """历史训练、停止和报告使用其原始超额口径。"""
    return evaluate_checkpoint(*args, **kwargs, return_basis='excess')


@dataclass
class CohortStopper:
    learning_rate: float
    lanes: tuple
    best: dict = field(default_factory=dict)
    improved_at: dict = field(default_factory=dict)
    previous: int = 0

    def update(self, iteration, scores):
        if iteration <= self.previous or not math.isfinite(self.learning_rate) or self.learning_rate <= 0:
            raise ContractError('检查点必须递增且学习率必须为正')
        if set(scores) != set(self.lanes):
            raise ContractError('停止指标必须完整覆盖已登记策略')
        for lane in self.lanes:
            for metric, delta in (('mean_bp', .1), ('sharpe', .01)):
                value = scores[lane][metric]
                key = (lane, metric)
                if value is not None and np.isfinite(value) and value > self.best.get(key, -math.inf) + delta:
                    self.best[key] = value
                    self.improved_at[lane] = iteration
        self.previous = iteration
        patience = math.ceil(20 / self.learning_rate)
        return iteration >= patience and all(iteration - self.improved_at.get(lane, 0) >= patience for lane in self.lanes)


def checkpoint_summary(records):
    groups = {}
    for row in records:
        key = (row['subset'], row['strategy'], row['q'])
        groups.setdefault(key, []).append(row)
    result = [{**dict(zip(('subset', 'strategy', 'q'), key)),
        **metrics(merge_accumulators([r['total'] for r in rows])),
        'total': merge_accumulators([r['total'] for r in rows]),
        'long': merge_accumulators([r['long'] for r in rows]),
        'short': merge_accumulators([r['short'] for r in rows]),
        'expected_days': sum(r['expected_days'] for r in rows),
        'missing_days': sum(r['missing_days'] for r in rows),
        'missing_exit': sum(r['missing_exit'] for r in rows),
        **({'s7': sum_s7(rows)} if 's7' in rows[0] else {}),
        **(dict(return_basis='absolute', A_pending=any(r['A_pending'] for r in rows),
            unequal_days=sum(r['unequal_days'] for r in rows),
            benchmark=merge_accumulators([r['benchmark'] for r in rows]),
            excess_long=merge_accumulators([r['excess_long'] for r in rows]))
           if 'return_basis' in rows[0] else {}),
        **({'mid_long': merge_accumulators([r['mid_long'] for r in rows])} if 'mid_long' in rows[0] else {})}
        for key, rows in groups.items()]
    for row in result:
        if row.get('A_pending'):
            row['total'] = accumulator([])
            row.update(metrics(row['total']))
    return result


def sum_s7(rows):
    return {key: sum(row['s7'][key] for row in rows)
            for key in ('selected', 'new_listing', 'delisting')}


def split_test_report(daily, *, end):
    if end < '2025-10-09' or daily.empty:
        raise ContractError('test 范围无效')
    work = daily.copy()
    work['date'] = pd.to_datetime(work['date']).dt.strftime('%Y-%m-%d')
    if not work['date'].between('2025-10-09', end).all():
        raise ContractError('test 日收益超出已冻结截止日')
    result = []
    for segment, lower, upper in (('seen', '2025-10-09', min(end, '2026-06-30')), ('unseen', '2026-07-01', end)):
        block = work.loc[work['date'].between(lower, upper)]
        for keys, rows in block.groupby(['subset', 'strategy', 'q'], sort=True):
            result.append(dict(segment=segment, start=lower, end=upper,
                **dict(zip(('subset', 'strategy', 'q'), keys)), **metrics(accumulator(rows['value']))))
    return result
