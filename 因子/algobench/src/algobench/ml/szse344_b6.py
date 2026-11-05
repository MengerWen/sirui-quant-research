"""B6 的未发布清单、预算名额和10分钟评价任务。"""
from __future__ import annotations

from dataclasses import replace
import math

from .contracts import ContractError, logical_hash
from .open5m_330_candidates import (AXIS_ORDER, _register, build_coverage_receipt,
    build_formal_candidates, generate_pairwise_rows)
from .szse344_contract import checkpoints
from .szse344_search import tree_catalog, training_units

HORIZONS = ('morning', 'close')
FIVE = (2, 5, 8, 11, 14)
FOLD_MONTHS = ('2024-09', '2024-12', '2025-03', '2025-06', '2025-09')
FAST = 't330-a128af1774384992'
HALVING_PROGRESS = (5, 10, 15, 20)
DEEP_RULE = ('max(num_leaves), min(min_data_in_leaf), min(lambda_l2), min(lambda_l1), '
             'unlimited max_depth, max(max_bin), max(feature_fraction), max(bagging_fraction); '
             'learning_rate=0.10; legal axis values only; no outcome input')


def _tree(science, row, role):
    ordered = []
    _register(ordered, {}, science.tree_axes, science.tree_constraints, science, row, role, None)
    return ordered[0]


def build_design(contract):
    science = replace(contract.science, tree_axes=replace(contract.science.tree_axes, learning_rate=(.1,)))
    axes = science.tree_axes.as_mapping()
    deep_params = {name: (min(axes[name]) if name in {'min_data_in_leaf', 'lambda_l1', 'lambda_l2'}
                          else max(axes[name])) for name in AXIS_ORDER}
    deep_params['max_depth'] = -1
    deep = _tree(science, deep_params, 'b6_deep')
    shallow = next(t for t in tree_catalog(contract) if t['tree_id'] == FAST)
    generated = generate_pairwise_rows(science.tree_axes, science.tree_constraints)
    trees = [_tree(science, row, 'pairwise_generated') for row in generated]
    coverage = build_coverage_receipt(science, generated, trees)
    # 第二段只用生成行；旧锚点和基准树不额外加入。
    coverage.update(added_named_row_count=0, deduplicated_row_count=0)
    if not coverage['pair_coverage_complete'] or not coverage['single_value_coverage_complete']:
        raise ContractError('B6 fixed-rate pairwise coverage is incomplete')
    methods = [m for m in science.methods.method_candidates() if m['date_weight_alpha'] == 0]
    if (sum(m['family'] == 'regression' for m in methods), sum(m['family'] == 'ranking' for m in methods)) != (35, 28):
        raise ContractError('B6 requires 35 regression and 28 ranking methods')
    all_methods = list(science.methods.method_candidates())
    formal = build_formal_candidates(science, [shallow, deep], all_methods)
    chosen = {m['method_id'] for m in methods}
    first = []
    for horizon in HORIZONS:
        candidates = []
        for row in formal:
            if row['method_id'] not in chosen or row['family'] == 'ranking' and row['tree_id'] != FAST:
                continue
            identity = dict(horizon=horizon, stage=1, candidate=row)
            candidates.append(dict(row, horizon=horizon, candidate_id='b6-draft-' + logical_hash(identity)[:24]))
        first.append(dict(schema='szse344-b6-stage-draft-v1', approved=False, published=False,
            horizon=horizon, stage=1, input_hash='unbound-draft',
            stopping_rule='D8', candidates=candidates, fold_indices=list(FIVE), fold_months=list(FOLD_MONTHS),
            candidate_count=len(candidates), training_unit_count=len(training_units(dict(
                horizon=horizon, stage=1, input_hash='unbound-draft', candidates=candidates))),
            fold_model_count=len(candidates) * len(FIVE)))
    rounds = [math.ceil(v / .1) for v in HALVING_PROGRESS]
    if not all(set(rounds) <= set(checkpoints(t['learning_rate'], t['max_boost_round'])) for t in trees):
        raise ContractError('B6 halving rounds must be original checkpoints')
    draft = dict(schema='szse344-b6-contract-draft-v1', proposed_version='szse344_multih_v2',
        status='await_w4_approval', approved=False, published=False, user_confirmed=False,
        base_config=contract.config, base_contract_hash=contract.contract_hash(),
        horizons=list(HORIZONS), label_version='v2', date_weight_alpha=0, learning_rate=.1,
        stopping_rule='D8', fallback_rule='R0', threshold_k=.5,
        methods=methods, first_stage=first, first_stage_trees=[shallow, deep], deep_selection_rule=DEEP_RULE,
        second_stage_trees=trees, coverage=coverage, second_stage_fold_indices=list(range(15)),
        halving_progress=list(HALVING_PROGRESS), halving_rounds=rounds,
        halving_tree_counts=halving_counts(len(trees)), budget_seconds=43200, reserve_seconds=3600,
        m10=dict(timing='after_second_stage', purpose='evaluation_only', stopping_rule='D8',
                 participates_in_screening=False, participates_in_selection=False, charged_to_budget=True),
        next_phase_after_development='await_sharpe_threshold')
    draft['draft_hash'] = logical_hash(draft)
    return draft


def halving_counts(count):
    if type(count) is not int or count < 1:
        raise ContractError('Halving requires a positive candidate count')
    rows = [count]
    for _ in HALVING_PROGRESS:
        count = math.ceil(count / 2)
        rows.append(count)
    return rows


def method_split(count):
    if type(count) is not int or not 0 <= count <= 63:
        raise ContractError('Method quota must be between zero and 63')
    regression = min(35, (count * 35 + 31) // 63)
    ranking = count - regression
    if ranking > 28:
        ranking, regression = 28, count - 28
    return dict(regression=regression, ranking=ranking)


def allocate_stage2(remaining_wall_seconds, first_stage_cpu, effective_cores, conversion):
    """两周期等分预算；CPU均值及换算显式输入，名额包括10分钟补算。"""
    if (not math.isfinite(remaining_wall_seconds) or remaining_wall_seconds < 0
            or not math.isfinite(effective_cores) or not 0 < effective_cores <= 16):
        raise ContractError('Invalid remaining budget or effective cores')
    period_budget = remaining_wall_seconds / 2
    periods = {}
    for horizon in HORIZONS:
        costs, inputs = {}, {}
        for family in ('regression', 'ranking'):
            cpu = first_stage_cpu[horizon][family]
            factors = conversion[horizon][family]
            if not math.isfinite(cpu) or cpu <= 0 or set(factors) != {'stage2', 'm10'} or any(
                    not math.isfinite(v) or v < 0 for v in factors.values()) or factors['stage2'] <= 0:
                raise ContractError('Quota requires measured positive CPU and fold/tree conversion factors')
            costs[family] = cpu * sum(factors.values()) / effective_cores
            inputs[family] = dict(first_stage_cpu_seconds=cpu, conversion=factors,
                second_stage_cpu_seconds=cpu * factors['stage2'], m10_cpu_seconds=cpu * factors['m10'])
        def cost(n):
            return sum(method_split(n)[f] * costs[f] for f in costs)
        count = max(n for n in range(64) if cost(n) <= period_budget + 1e-9)
        minimum = cost(3)
        periods[horizon] = dict(methods=count, **method_split(count), budget_seconds=period_budget,
            estimated_seconds=cost(count), inputs=inputs, per_method_wall_seconds=costs,
            minimum_three_method_seconds=minimum, deficit_to_three_seconds=max(0., minimum-period_budget))
    admitted = all(p['methods'] >= 3 for p in periods.values())
    return dict(status='quota_ready' if admitted else 'stop_insufficient_methods', admitted=admitted,
        remaining_wall_seconds=remaining_wall_seconds, effective_cores=effective_cores,
        ratio=[35, 28], rounding='nearest integer regression quota; ranking receives remainder',
        periods=periods, minimum_remaining_for_three_seconds=2 * max(
            p['minimum_three_method_seconds'] for p in periods.values()))


def m10_jobs(survivors, *, folds, block_for, manifest_hash, subsets=None):
    """只消费来源周期已冻结的幸存配置；不读取任何10分钟筛选指标。"""
    candidates, seen = [], {}
    for horizon in HORIZONS:
        for row in survivors[horizon]:
            key = (row['method_id'], row['tree_id'])
            scientific = {k: v for k, v in row.items() if k not in {'candidate_id', 'horizon'}}
            if key in seen:
                if seen[key] != scientific:
                    raise ContractError('Duplicate M10 method/tree has conflicting scientific parameters')
                continue
            seen[key] = scientific
            candidates.append(dict(row, horizon='m10', candidate_id='b6-m10-' + logical_hash(key)[:24]))
    if not candidates:
        raise ContractError('M10 supplement requires frozen second-stage survivors')
    manifest = dict(horizon='m10', stage=2, input_hash=manifest_hash, candidates=candidates)
    return [dict(id=u['unit_id'], unit=u, folds=folds, block_for=block_for, manifest_hash=manifest_hash,
        subsets=subsets, stopping_rule='D8', purpose='evaluation_only',
        participates_in_screening=False, participates_in_selection=False) for u in training_units(manifest)]


def run_m10_supplement(jobs, contract, *, deadline, **queue_options):
    from .cohort_scheduler import run_cohort_queue
    if deadline is None or not jobs or any(j.get('purpose') != 'evaluation_only' or
            j.get('participates_in_screening') is not False or j.get('participates_in_selection') is not False
            or j['stopping_rule'] != 'D8' for j in jobs):
        raise ContractError('M10 supplement must use the shared budget and evaluation-only D8 jobs')
    return run_cohort_queue(contract, jobs, deadline=deadline, **queue_options)
