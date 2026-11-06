"""用户批准的两段清单、完整检查点审计和独立选优。"""
from __future__ import annotations

from collections import defaultdict
import math

from .contracts import ContractError, logical_hash
from .open5m_330_candidates import AXIS_ORDER, build_tree_candidates, build_formal_candidates
from .open5m_330_contract import max_boost_round_for_learning_rate
from .szse344_contract import HORIZONS, checkpoints, require_authorization
from .szse344_evaluation import checkpoint_summary, strategy_specs, CohortStopper, tracked_lanes
from .szse344_stopping import make_stopper, primary_lane, summarize_audits

PROBES = (
    dict(num_leaves=3, max_depth=-1, min_data_in_leaf=3000, lambda_l2=100, learning_rate=.05),
    dict(num_leaves=7, max_depth=-1, min_data_in_leaf=10000, lambda_l2=1000, learning_rate=.05),
    dict(num_leaves=31, max_depth=-1, min_data_in_leaf=10000, lambda_l2=100, learning_rate=.05),
)


def tree_catalog(contract):
    science = contract.science
    rows = list(build_tree_candidates(science))
    for probe in PROBES:
        params = {**science.tree_generation.naive_baseline, **probe}
        rows.append(dict(**params, tree_id='probe-' + logical_hash(params)[:20], roles=['regularization_probe'],
            bagging_freq=science.tree_constraints.bagging_freq(params['bagging_fraction']),
            max_boost_round=max_boost_round_for_learning_rate(params['learning_rate'], science.rounds)))
    unique = {}
    for row in rows:
        effective = {key: row[key] for key in AXIS_ORDER}
        if effective['max_depth'] >= effective['num_leaves'] - 1:
            effective['max_depth'] = -1
        signature = logical_hash(effective)
        if signature in unique:
            unique[signature]['roles'] = sorted(set(unique[signature]['roles']) | set(row['roles']))
        else:
            unique[signature] = dict(row)
    return list(unique.values())


def build_stage_manifest(contract, *, stage, horizon, tree_ids, method_ids, approval, input_hash, parent=None):
    if stage not in (1, 2) or horizon not in HORIZONS:
        raise ContractError('未知搜索阶段或周期')
    require_authorization(approval, phase=f'search-stage-{stage}', contract_hash=contract.contract_hash(), input_hash=input_hash)
    trees = tree_catalog(contract)
    methods = list(contract.science.methods.method_candidates())
    all_methods = {r['method_id'] for r in methods}
    all_trees = {r['tree_id'] for r in trees}
    if len(tree_ids) != len(set(tree_ids)) or len(method_ids) != len(set(method_ids)):
        raise ContractError('搜索清单含重复身份')
    if not tree_ids or not method_ids or not set(tree_ids) <= all_trees or not set(method_ids) <= all_methods:
        raise ContractError('搜索清单含未知树或方法')
    if stage == 1 and set(method_ids) != all_methods:
        raise ContractError('第一段必须覆盖全部133方法')
    if stage == 2:
        if not parent or parent.get('stage') != 1 or parent.get('horizon') != horizon or parent.get('input_hash') != input_hash:
            raise ContractError('第二段必须绑定同周期同输入的第一段不可变清单')
        if set(tree_ids) != all_trees:
            raise ContractError('第二段必须覆盖完整树集合')
    if approval.get('tree_ids') != list(tree_ids) or approval.get('method_ids') != list(method_ids) or not approval.get('screening_rule'):
        raise ContractError('用户确认记录必须给出树、方法清单和筛选规则')
    chosen_methods = [r for r in methods if r['method_id'] in method_ids]
    for row in chosen_methods:
        if row['target_id'] in {'LONG10', 'SHORT10'}:
            opposite = 'SHORT10' if row['target_id'] == 'LONG10' else 'LONG10'
            if not any(r['target_id'] == opposite and r['history_id'] == row['history_id'] for r in chosen_methods):
                raise ContractError('Long10/Short10必须成对保留')
    selected_trees = [r for r in trees if r['tree_id'] in tree_ids]
    formal = build_formal_candidates(contract.science, selected_trees, methods)
    candidates = []
    for row in formal:
        if row['method_id'] not in method_ids:
            continue
        identity = dict(study=contract.study_id, horizon=horizon, stage=stage, input_hash=input_hash, candidate=row)
        candidates.append({**row, 'candidate_id': 'sz344-' + logical_hash(identity)[:24], 'horizon': horizon})
    manifest = dict(schema='szse344-stage-v1', study_id=contract.study_id, stage=stage, horizon=horizon,
        input_hash=input_hash, contract_hash=contract.contract_hash(), approval=approval,
        parent_hash=logical_hash(parent) if parent else None, tree_ids=list(tree_ids), method_ids=list(method_ids), candidates=candidates)
    return manifest


def training_units(manifest):
    grouped = defaultdict(list)
    for row in manifest['candidates']:
        method = 'PAIR10-' + row['history_id'] if row['target_id'] in {'LONG10', 'SHORT10'} else row['method_id']
        grouped[(row['tree_id'], method)].append(row)
    units = []
    for key, rows in grouped.items():
        rows = sorted(rows, key=lambda r: r.get('side') or '')
        if key[1].startswith('PAIR10-') and [r['side'] for r in rows] != ['long', 'short']:
            raise ContractError('配对方法缺少方向')
        unit_key = (manifest['horizon'], manifest['stage'], manifest['input_hash'], key)
        units.append(dict(unit_id=logical_hash(unit_key)[:24], method_id=key[1], tree_id=key[0], candidates=rows))
    return units


def validate_stage_manifest(contract, manifest):
    if manifest.get('schema') == 'szse344-stage-v2':
        from .szse344_stage1 import validate_stage1
        return validate_stage1(contract,manifest)
    if manifest.get('contract_hash') != contract.contract_hash() or manifest.get('study_id') != contract.study_id:
        raise ContractError('搜索清单合同与当前业务实现不同')
    approval = manifest['approval']
    stage, horizon = manifest['stage'], manifest['horizon']
    require_authorization(approval, phase=f'search-stage-{stage}', contract_hash=contract.contract_hash(), input_hash=manifest['input_hash'])
    trees = tree_catalog(contract)
    methods = list(contract.science.methods.method_candidates())
    ids, method_ids = set(manifest['tree_ids']), set(manifest['method_ids'])
    if (stage not in (1,2) or horizon not in HORIZONS or len(ids) != len(manifest['tree_ids'])
            or len(method_ids) != len(manifest['method_ids']) or not ids or not method_ids
            or not ids <= {r['tree_id'] for r in trees} or not method_ids <= {r['method_id'] for r in methods}
            or stage == 1 and method_ids != {r['method_id'] for r in methods}
            or stage == 2 and (ids != {r['tree_id'] for r in trees} or not manifest.get('parent_hash'))
            or approval.get('tree_ids') != manifest['tree_ids'] or approval.get('method_ids') != manifest['method_ids']
            or not approval.get('screening_rule')):
        raise ContractError('搜索范围或用户批准记录不完整')
    expected = []
    for row in build_formal_candidates(contract.science, [r for r in trees if r['tree_id'] in ids], methods):
        if row['method_id'] in method_ids:
            identity = dict(study=contract.study_id, horizon=horizon, stage=stage, input_hash=manifest['input_hash'], candidate=row)
            expected.append({**row,'candidate_id':'sz344-'+logical_hash(identity)[:24], 'horizon':horizon})
    if manifest['candidates'] != expected:
        raise ContractError('候选参数、周期身份或覆盖被修改')
    training_units(manifest)
    return manifest


def summarize_development(manifest, unit_results, *, expected_folds, through=None):
    if not isinstance(expected_folds, dict) or not expected_folds or any(n < 1 for n in expected_folds.values()):
        raise ContractError('检查点验收需要独立的每折预期日期数')
    units = training_units(manifest)
    if set(unit_results) != {u['unit_id'] for u in units}:
        raise ContractError('Development 未完成清单中的全部训练单元')
    output, audits = [], []
    for unit in units:
        result = unit_results[unit['unit_id']]
        partial = result['status'] == 'development_checkpoint'
        if (result['manifest_hash'] != logical_hash(manifest)
                or not (result['status'] == 'development_complete' or partial and through is not None)):
            raise ContractError('Development 结果来自不同清单或未完成')
        by_checkpoint = defaultdict(list)
        for row in result['records']:
            by_checkpoint[row['iteration']].append(row)
        if not by_checkpoint:
            raise ContractError('Development 没有检查点')
        lead = unit['candidates'][0]
        pair = len(unit['candidates']) == 2
        grid = checkpoints(lead['learning_rate'], lead['max_boost_round'])
        stopped = result['stopped_iteration']
        if through is not None and stopped > through:
            raise ContractError('累计量超出本轮减半点')
        if sorted(by_checkpoint) != [i for i in grid if i <= stopped] or stopped not in grid:
            raise ContractError('共同检查点有缺口或包含清单以外的轮数')
        if partial and (stopped != through or result['stop_reason'] != 'halving_checkpoint'):
            raise ContractError('本轮未到指定减半点')
        if not partial and stopped != grid[-1] and result['stop_reason'] != 'complete_oof_patience':
            raise ContractError('轮数未达到上限且没有合法共同停止结果')
        required_lanes = set(strategy_specs(lead, pair=pair))
        rule = manifest.get('stopping_rule', 'R0')
        stopper = make_stopper(lead['learning_rate'], tracked_lanes(lead, pair=pair), rule)
        stop_seen = False
        for iteration, records in sorted(by_checkpoint.items()):
            if stop_seen:
                raise ContractError('共同停止后仍有检查点')
            by_lane = defaultdict(list)
            for row in records:
                n = expected_folds.get(row['fold_id'])
                if row['expected_days'] != n:
                    raise ContractError('每折预期日期数不一致')
                s7_prefix = manifest.get('legacy_s7_prefix', {}).get(unit['unit_id'], 0)
                if manifest.get('report_s7') and iteration > s7_prefix:
                    counts = row.get('s7', {})
                    if (set(counts) != {'selected', 'new_listing', 'delisting'}
                            or any(type(v) is not int or v < 0 or v > counts['selected'] for v in counts.values())):
                        raise ContractError('W5 检查点缺少有效的 S7 入选统计')
                for field, missing in (('total','missing_days'),('long','long_missing_days'),('short','short_missing_days')):
                    if row[field]['n'] + row[missing] != n or row[missing] < 0:
                        raise ContractError('累计有效日期数与缺失日期证据不一致')
                by_lane[(row['subset'], row['strategy'], row['q'])].append(row)
            if {(s, q) for subset, s, q in by_lane if subset == 'all'} != required_lanes:
                raise ContractError('检查点未保存全部已登记策略和选股比例')
            for lane_rows in by_lane.values():
                fold_ids = [r['fold_id'] for r in lane_rows]
                if len(fold_ids) != len(set(fold_ids)) or set(fold_ids) != set(expected_folds):
                    raise ContractError('检查点缺折或重复折')
            summaries = checkpoint_summary(records)
            tracked = {(r['strategy'], r['q']): r for r in summaries if r['subset'] == 'all' and (r['strategy'], r['q']) in stopper.lanes}
            stop_seen = stopper.update(iteration, tracked)
            for row in summaries:
                output.append(dict(**row, iteration=iteration, unit_id=unit['unit_id'], method_id=unit['method_id'],
                    tree_id=unit['tree_id'], horizon=manifest['horizon'], stage=manifest['stage']))
        if (result['stop_reason'] == 'complete_oof_patience') != stop_seen:
            raise ContractError('停止原因与完整累计量不一致')
        if rule == 'D8':
            audit = stopper.audit(stopped, lead['max_boost_round'], primary_lane=primary_lane(lead, pair=pair))
            if result.get('protection_a') != audit or result.get('stopping_rule') != rule:
                raise ContractError('保护A记录与完整检查点累计量不同')
            audits.append(dict(unit_id=unit['unit_id'], **audit))
    result = dict(schema='szse344-development-v1', status='development_complete' if through is None else 'development_checkpoint',
        contract_hash=manifest['contract_hash'], input_hash=manifest['input_hash'], manifest_hash=logical_hash(manifest),
        horizon=manifest['horizon'], stage=manifest['stage'],
        next_phase='await_sharpe_threshold' if through is None else 'halving_checkpoint', rows=output)
    if audits:
        result.update(protection_a=summarize_audits(audits), stopping_audits=audits)
    return result


def select_results(summary, threshold=None):
    if summary.get('status') != 'development_complete':
        raise ContractError('选优需要完整 Development 工件')
    if threshold is None:
        return dict(status='metrics_only', selected=[], rows=summary['rows'], source_hash=logical_hash(summary))
    if not math.isfinite(threshold):
        raise ContractError('Sharpe 门槛必须有限')
    grouped = defaultdict(list)
    for row in summary['rows']:
        if row['subset'] != 'all':
            continue
        if row['mean_bp'] is not None and row['sharpe'] is not None and row['sharpe'] >= threshold:
            grouped[(row['horizon'], row['method_id'], row['strategy'], row['q'])].append(row)
    selected = [row for _, rows in sorted(grouped.items()) for row in rows
        if row['mean_bp'] == max(r['mean_bp'] for r in rows)]
    return dict(status='selected' if selected else 'no_eligible_results', sharpe_threshold=threshold, selected=selected,
        source_hash=logical_hash(summary), contract_hash=summary['contract_hash'], input_hash=summary['input_hash'],
        manifest_hash=summary['manifest_hash'], horizon=summary['horizon'], stage=summary['stage'])
