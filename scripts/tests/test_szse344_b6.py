"""B6 规模、预算停止和补算用途的确定性边界。"""
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_b6 import (build_design, allocate_stage2, method_split,
    halving_counts, m10_jobs, run_m10_supplement, FAST)
from algobench.ml.szse344_contract import load_contract
from test_measure_szse344_cohort_queue import jobs, PathProbe


@pytest.fixture(scope='module')
def draft():
    return build_design(load_contract())


def test_first_stage_has_two_horizons_35_by_two_28_by_one_and_five_folds(draft):
    assert draft['horizons'] == ['morning', 'close']
    assert not draft['approved'] and not draft['published'] and not draft['user_confirmed']
    assert draft['proposed_version'] == 'szse344_multih_v2'
    for stage in draft['first_stage']:
        assert stage['fold_months'] == ['2024-09','2024-12','2025-03','2025-06','2025-09']
        rows = stage['candidates']
        assert len(rows) == 98 and stage['fold_model_count'] == 490
        assert len({r['method_id'] for r in rows if r['family'] == 'regression'}) == 35
        assert len([r for r in rows if r['family'] == 'regression']) == 70
        assert len([r for r in rows if r['family'] == 'ranking']) == 28
        assert all(r['tree_id'] == FAST for r in rows if r['family'] == 'ranking')
        assert all(r['date_weight_alpha'] == 0 and r['learning_rate'] == .1 for r in rows)


def test_deep_tree_parameter_rule_and_complete_fixed_rate_pairwise_coverage(draft):
    deep = draft['first_stage_trees'][1]
    assert (deep['num_leaves'], deep['min_data_in_leaf'], deep['lambda_l1'], deep['lambda_l2']) == (63,100,0,0)
    assert deep['max_depth'] == -1 and deep['max_bin'] == 255
    assert len(draft['second_stage_trees']) == 31
    assert draft['coverage']['pair_coverage_complete'] and not draft['coverage']['uncovered_pairs']
    assert draft['coverage']['single_value_coverage_complete']
    assert all(t['learning_rate'] == .1 and t['max_boost_round'] == 1000 for t in draft['second_stage_trees'])
    assert draft['halving_progress'] == [5,10,15,20]
    assert draft['halving_rounds'] == [50,100,150,200]
    assert draft['halving_tree_counts'] == halving_counts(31) == [31,16,8,4,2]


def quota_inputs():
    cpu = {h:dict(regression=100., ranking=200.) for h in ('morning','close')}
    factor = {h:{f:dict(stage2=3.,m10=1.) for f in ('regression','ranking')}
              for h in cpu}
    return cpu, factor


def test_quota_uses_equal_period_budgets_fold_tree_conversion_and_35_to_28_ratio():
    cpu, factor = quota_inputs()
    result = allocate_stage2(200., cpu, 16., factor)
    assert result['admitted']
    for p in result['periods'].values():
        assert p['budget_seconds'] == 100.
        assert p['methods'] == 3 and (p['regression'],p['ranking']) == (2,1)
        assert p['estimated_seconds'] == 100.
        assert p['inputs']['ranking']['m10_cpu_seconds'] == 200.
    assert result['minimum_remaining_for_three_seconds'] == 200.
    assert method_split(63) == dict(regression=35,ranking=28)


def test_less_than_three_in_either_period_stops_without_changing_design():
    cpu, factor = quota_inputs()
    result = allocate_stage2(199.9, cpu, 16., factor)
    assert not result['admitted'] and result['status'] == 'stop_insufficient_methods'
    assert all(p['methods'] == 2 for p in result['periods'].values())
    cpu['morning']['ranking'] = 1000.
    result = allocate_stage2(300., cpu, 16., factor)
    assert not result['admitted'] and result['periods']['close']['methods'] >= 3
    assert result['periods']['morning']['deficit_to_three_seconds'] > 0
    assert allocate_stage2(0., cpu, 16., factor)['periods']['close']['methods'] == 0
    with pytest.raises(ContractError):
        allocate_stage2(300., cpu, 17., factor)


def test_m10_uses_frozen_survivors_d8_same_deadline_and_no_screening(draft):
    contract = load_contract()
    toy = jobs(contract,1)[0]
    rows = [dict(draft['first_stage'][0]['candidates'][0], max_boost_round=30)]
    selected = dict(morning=rows, close=rows)
    work = m10_jobs(selected, folds=toy['folds'], block_for=toy['block_for'], manifest_hash='source')
    assert len(work) == 1
    assert work[0]['unit']['candidates'][0]['horizon'] == 'm10'
    assert work[0]['stopping_rule'] == 'D8' and not work[0]['participates_in_selection']
    result = run_m10_supplement(work, contract, deadline=time.monotonic()+30,
        workers=2, path_factory=PathProbe)
    assert result[0]['stopping_rule'] == 'D8' and result[0]['stopped_iteration'] == 30
    with pytest.raises(ContractError):
        run_m10_supplement(work, contract, deadline=None)
    work[0]['participates_in_screening'] = True
    with pytest.raises(ContractError):
        run_m10_supplement(work, contract, deadline=time.monotonic()+30)


def test_m10_pairing_rejects_a_single_long10_leg(draft):
    row = next(r for r in draft['first_stage'][0]['candidates'] if r['target_id'] == 'LONG10')
    with pytest.raises(ContractError, match='缺少方向'):
        m10_jobs(dict(morning=[row], close=[]), folds=[], block_for=None, manifest_hash='source')
