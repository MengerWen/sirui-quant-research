"""离线CPU外推的来源身份、成对成本和15折不确定性。"""
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import project_szse344_b6 as projection
from algobench.ml.contracts import ContractError


@pytest.fixture(scope='module')
def model():
    return projection.CostModel(projection.read_json(projection.SOURCES['b5']),
        pd.read_csv(projection.SOURCES['labels'],dtype={'date':str}),
        projection.read_json(projection.SOURCES['v4']),projection.read_json(projection.SOURCES['v5']))


def test_scaling_reuses_sample_cpu_with_small_label_v2_row_change(model):
    name = 'reg-five-close'
    record = model.records[name]
    profile = model.scaled(name,'R1-a0-full_no_decay','close',projection.FIVE)
    cpu = projection.b5.profile_cpu(profile,model.profiles[name]['observed_progress'])
    assert .95 < cpu/record['cpu_seconds'] < 1.05
    expanded = model.scaled(name,'R1-a0-full_no_decay','close',tuple(range(15)))
    assert expanded['native_cpu_per_progress'] > profile['native_cpu_per_progress']
    assert expanded['evaluation_cpu_per_progress'] > profile['evaluation_cpu_per_progress']
    assert expanded['input_cpu'] == profile['input_cpu']


def test_pair10_cost_is_per_method_and_not_charged_as_two_pairs(model):
    name = 'rank-five-pair10'
    record = model.records[name]
    mid = record['case']['method_ids'][0]
    profile = model.scaled(name,mid,record['case']['horizon'],tuple(record['case']['fold_indices']))
    cpu = projection.b5.profile_cpu(profile,model.profiles[name]['observed_progress'])
    assert .95 < cpu/(record['cpu_seconds']/2) < 1.05


def test_r0_and_full_ceiling_keep_the_same_cost_profile_without_d8_discount(model):
    method = model.methods['R1-a0-full_no_decay']
    for tree in model.design['first_stage_trees']:
        rows = [model.profile(method,'morning',tree,projection.FIVE,s)
                for s in ('v5_transfer','r0_15fold','ceiling')]
        assert rows[0]['fixed_cpu'] == rows[1]['fixed_cpu'] == rows[2]['fixed_cpu']
        assert rows[0]['cpu_per_progress'] == rows[1]['cpu_per_progress'] == rows[2]['cpu_per_progress']
        assert rows[0]['stop_progress'] <= rows[1]['stop_progress'] <= rows[2]['stop_progress'] == 100.


def test_projection_records_budget_failure_and_all126_method_period_costs(model):
    cores = projection.read_json(projection.SOURCES['u7'])['resources']['effective_cores']
    result = projection.project(model,cores,'v5_transfer')
    assert len(result['method_costs']) == 126
    assert not result['approved'] and not result['quota']['admitted']
    assert result['quota']['status'] == 'stop_insufficient_methods'
    assert result['quota']['minimum_remaining_for_three_seconds'] > result['quota']['remaining_wall_seconds']
    assert result['total_hours'] < 12
    # 总额小于12小时也不能覆盖“每周期至少3种”的独立门槛。
    assert any(p['methods'] < 3 for p in result['quota']['periods'].values())


def test_invalid_signed_cost_is_rejected_before_extrapolation():
    baseline = projection.read_json(projection.SOURCES['b5'])
    baseline['measurements'][0]['valid_cost_sample'] = False
    with pytest.raises(ContractError,match='identity or validity'):
        projection.CostModel(baseline,pd.read_csv(projection.SOURCES['labels'],dtype={'date':str}),
            projection.read_json(projection.SOURCES['v4']),projection.read_json(projection.SOURCES['v5']))
