"""沪市 H5–H9 的结果消费；训练、累计量和停止原语复用深市实现。"""
from __future__ import annotations

from collections import defaultdict
import math

import _bootstrap
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_b6 import build_design, FIVE, HORIZONS
from algobench.ml.szse344_evaluation import checkpoint_summary, evaluate_checkpoint, tracked_lanes
from algobench.ml.szse344_search import training_units
from algobench.ml.szse344_stopping import standard_errors


class StoppingDecisionRequired(ContractError):
    """D8 的已登记序列没有经审定的数值，不能自行替换停止规则。"""


def prepared_design(contract, feature_sha, label_sha, *, executable=False):
    """沿用 B6 树和方法生成器，绑定市场、来源和执行合同。"""
    design = build_design(contract)
    manifests = []
    binding = logical_hash(dict(market='XSHG', features=feature_sha, labels=label_sha))
    for source in design['first_stage']:
        candidates = []
        for candidate in source['candidates']:
            value = {k: v for k, v in candidate.items() if k != 'candidate_id'}
            candidates.append(dict(value, candidate_id='sse340-'+logical_hash(dict(
                binding=binding, candidate=value))[:24]))
        manifests.append(dict(schema='sse340-search-v1' if executable else 'sse340-search-preparation-v1',
            published=executable, executable=executable, market='XSHG', feature_count=340,
            horizon=source['horizon'], stage=1, input_hash=binding, candidates=candidates,
            fold_indices=list(FIVE), stopping_rule='D8', contract_hash=contract.contract_hash()))
    return dict(schema='sse340-search-v1' if executable else 'sse340-search-preparation-v1',
        executable=executable,
        feature_sha256=feature_sha, label_sha256=label_sha,
        base_contract_hash=contract.contract_hash(), manifests=manifests,
        methods=design['methods'], first_stage_trees=design['first_stage_trees'],
        second_stage_trees=design['second_stage_trees'], coverage=design['coverage'],
        halving_rounds=design['halving_rounds'], halving_tree_counts=design['halving_tree_counts'],
        **({'return_policy': 'D20/D23/H12'} if executable else
           {'unresolved': ['D8 tracked A under D20 pending unequal legs']}))


def fullmarket_l5(candidate, scores, blocks):
    """每个方法各自的分数头部 5%；配对模型的两个分数头分别评价。"""
    view = dict(candidate, family='regression')
    rows, daily = evaluate_checkpoint(view, scores, blocks, return_basis='absolute')
    keep = lambda row: (row['subset'], row['strategy'], row['q']) == ('all', 'L', .05)
    return [r for r in rows if keep(r)], [r for r in daily if keep(r)]


def l5_points(records):
    grouped = defaultdict(list)
    for row in records:
        if (row['subset'], row['strategy'], row['q']) != ('all', 'L', .05):
            continue
        if row.get('return_basis') != 'absolute':
            raise ContractError('H5–H9 只接受绝对 L5 累计量')
        grouped[row['iteration']].append(row)
    points = []
    for iteration, rows in sorted(grouped.items()):
        if len({r['fold_id'] for r in rows}) != len(rows):
            raise ContractError('L5 同一检查点重复折')
        score, = checkpoint_summary(rows)
        if score['days'] != score['expected_days'] or score['missing_days']:
            raise ContractError('L5 检查点没有覆盖全部预期 OOF 日')
        if score['mean_bp'] is None or not math.isfinite(score['mean_bp']):
            raise ContractError('L5 检查点均值不可用')
        points.append(dict(iteration=iteration, **score))
    if not points:
        raise ContractError('没有绝对 L5 检查点')
    return points


def rank_methods(manifest, candidate_results):
    """H5/H6：所有树和检查点取最高 L5；并列按冻结训练单元 ID。"""
    expected = {c['candidate_id']: c for c in manifest['candidates']}
    if len(expected) != len(manifest['candidates']) or set(candidate_results) != set(expected):
        raise ContractError('第一段结果必须完整覆盖冻结候选')
    units = {c['candidate_id']: u['unit_id'] for u in training_units(manifest) for c in u['candidates']}
    by_method = defaultdict(list)
    for cid, value in candidate_results.items():
        c = expected[cid]
        if value['unit_id'] != units[cid]:
            raise ContractError('候选结果的训练单元身份不同')
        for point in l5_points(value['records']):
            by_method[c['method_id']].append(dict(candidate_id=cid, unit_id=units[cid],
                method_id=c['method_id'], family=c['family'], target_id=c['target_id'],
                history_id=c['history_id'], tree_id=c['tree_id'], **point))
    best = [min(rows, key=lambda r: (-r['mean_bp'], r['unit_id'], r['iteration'], r['candidate_id']))
            for rows in by_method.values()]
    best.sort(key=lambda r: (-r['mean_bp'], r['unit_id'], r['method_id']))
    return [dict(row, rank=i+1, horizon=manifest['horizon']) for i, row in enumerate(best)]


def select_method(ranking):
    if not ranking or len({r['method_id'] for r in ranking}) != len(ranking):
        raise ContractError('H6 需要完整且唯一的方法排名')
    return min(ranking, key=lambda r: (-r['mean_bp'], r['unit_id'], r['method_id']))


def halve_l5(results, through):
    """H7 使用减半点；提前 D8 停止的树使用其停止点。"""
    rows = []
    for uid, value in results.items():
        stopped = value['stopped_iteration']
        if stopped > through or stopped < through and value['stop_reason'] != 'complete_oof_patience':
            raise ContractError('H7 缺少合法的减半点或 D8 停止点')
        point = next((r for r in l5_points(value['records']) if r['iteration'] == stopped), None)
        if point is None:
            raise ContractError('H7 缺停止点的绝对 L5')
        rows.append(dict(unit_id=uid, **point))
    if not rows:
        raise ContractError('H7 无候选')
    rows.sort(key=lambda r: (-r['mean_bp'], r['unit_id']))
    return dict(through=through, ranking=rows, survivors=[r['unit_id'] for r in rows[:math.ceil(len(rows)/2)]])


def select_members(results):
    """H9 复用深市同点 Sharpe 门槛和最少轮数并列规则。"""
    from select_szse344_d19 import best_checkpoint
    ranked = []
    for uid, value in results.items():
        l5_points(value['records'])
        point = best_checkpoint(value['records'])
        if point is not None:
            ranked.append(dict(unit_id=uid, tree_id=value['tree_id'], **point))
    ranked.sort(key=lambda r: (-r['mean_bp'], r['tree_id']))
    return dict(eligible=len(ranked), members=ranked[:5] if len(ranked) >= 5 else [],
                status='frozen' if len(ranked) >= 5 else 'insufficient_qualified_trees')


def validate_stopping_scores(candidate, records, *, pair=False):
    scores = {(r['strategy'], r['q']): r for r in checkpoint_summary(records) if r['subset'] == 'all'}
    for lane in tracked_lanes(candidate, pair=pair):
        score = scores.get(lane)
        if score is None or score.get('A_pending') or score['days'] < 2:
            raise StoppingDecisionRequired('D8 跟踪序列不可用：'+str(lane))
        standard_errors(score)
    return scores
