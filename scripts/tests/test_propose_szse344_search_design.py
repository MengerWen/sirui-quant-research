"""成本删失、减半计数与压力情景的纯函数边界。"""
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from propose_szse344_search_design import progress_profile,profile_cpu,scale_profile,halving_work,ContractError


def test_censored_measurement_uses_round_ceiling_without_claiming_m10_stop():
    record=dict(cpu_seconds=100.,path_timings=[dict(rounds=100,assemble=10.,binning=5.)],
        status='completed',result=dict(stopped_iteration=100))
    tree=dict(learning_rate=.1,max_boost_round=1000)
    completed=progress_profile(record,tree)
    assert profile_cpu(completed,completed['stop_progress'])==pytest.approx(100)
    record['status']='time_limit';record.pop('result')
    censored=progress_profile(record,tree)
    assert censored['censored'] and censored['stop_progress']==100
    assert profile_cpu(censored,censored['stop_progress'])==pytest.approx(865)
    record['path_timings'][0]['rounds']=0
    with pytest.raises(ContractError,match='训练轨迹'):progress_profile(record,tree)


def test_io_wait_in_initialization_cannot_erase_measured_training_cpu():
    record=dict(cpu_seconds=100.,path_timings=[dict(rounds=100,assemble=120.,binning=10.)],
        path_checkpoints=[[dict(iteration=100,cpu_seconds=50.)]],status='time_limit')
    profile=progress_profile(record,dict(learning_rate=.1,max_boost_round=1000))
    assert profile['fixed_cpu']==50
    assert profile_cpu(profile,profile['stop_progress'])==550


def test_naturally_terminal_tree_uses_logical_cohort_stopping_progress():
    record=dict(cpu_seconds=100.,path_timings=[dict(rounds=3,assemble=10.,binning=5.)],
        path_checkpoints=[[dict(iteration=210,cpu_seconds=2.)]],
        status='completed',result=dict(stopped_iteration=210))
    tree=dict(learning_rate=.1,max_boost_round=1000)
    profile=progress_profile(record,tree)
    assert profile['observed_progress']==21 and profile_cpu(profile,profile['stop_progress'])==100
    record['status']='time_limit';record.pop('result')
    profile=progress_profile(record,tree)
    assert profile['observed_progress']==21
    assert profile_cpu(profile,profile['stop_progress'])==pytest.approx(15+85*100/21)


def test_training_window_scaling_keeps_input_and_evaluation_cost_separate():
    record=dict(cpu_seconds=100.,setup_cpu_seconds=20.,fit_cpu_seconds=95.,
        path_timings=[dict(rounds=100,initialization_cpu_seconds=15.)],
        path_checkpoints=[[dict(iteration=100,cpu_seconds=50.)]],status='completed',result=dict(stopped_iteration=100))
    profile=progress_profile(record,dict(learning_rate=.1,max_boost_round=1000))
    assert profile_cpu(profile,10)==100
    scaled=scale_profile(profile,training=2.,validation=1.,folds=1.)
    assert scaled['input_cpu']==5 and scaled['evaluation_cpu_per_progress']==2.5
    assert profile_cpu(scaled,10)==165


def test_halving_keeps_ceiling_half_and_charges_initialization_for_every_tree():
    profiles=[dict(fixed_cpu=1.,cpu_per_progress=1.,stop_progress=40.,ceiling_progress=100.) for _ in range(4)]
    actual=halving_work(profiles)
    assert [r['tree_count'] for r in actual['stages']]==[4,2,1,1]
    assert actual['cpu_seconds']==64
    twelve=halving_work(profiles*3)
    assert [r['tree_count'] for r in twelve['stages']]==[12,6,3,2]


def test_slow_survivors_and_round_ceiling_do_not_understate_point_cost():
    profiles=[dict(fixed_cpu=1.,cpu_per_progress=float(i),stop_progress=30.,ceiling_progress=100.) for i in range(1,13)]
    point=halving_work(profiles)
    slow=halving_work(profiles,slow_survivors=True)
    stress=halving_work(profiles,slow_survivors=True,ceiling=True)
    assert point['cpu_seconds']<=slow['cpu_seconds']<=stress['cpu_seconds']


def test_halving_aligns_each_tree_to_its_existing_m10_checkpoints():
    profile=dict(fixed_cpu=0.,cpu_per_progress=1.,stop_progress=100.,ceiling_progress=100.,
        checkpoint_progress_step=1.02)
    result=halving_work([profile]*4,checkpoints=(3.,6.,12.,20.))
    assert result['stages'][0]['cpu_seconds']==pytest.approx(4*3.06)
    assert result['cpu_seconds']==pytest.approx(112.24)


def test_proposal_routes_all_registered_cases_without_approving_or_choosing_methods(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    import pandas as pd
    import propose_szse344_search_design as proposal
    from measure_szse344_search_design import cases
    contract=proposal.load_contract();days=(date(2024,1,2),date(2024,1,3))
    fake=SimpleNamespace(science=contract.science,folds=lambda dates:[SimpleNamespace(train_dates=days,validation_dates=days)]*15)
    monkeypatch.setattr(proposal,'load_contract',lambda:fake)
    registered=cases(contract)
    measurements=[dict(case=c,status='completed',cpu_seconds=100.,wall_seconds=30.,
        input_hash='input',contract_hash='native',valid_cost_sample=True,
        path_timings=[dict(rounds=100,assemble=2.,binning=3.)]*len(c['fold_indices']),
        result=dict(stopped_iteration=100),m10_supplement=dict(wall_seconds=1.,model_load_wall_seconds=.1,
            prediction_wall_seconds=.1,source_actual_trees=[100])) for c in registered]
    audit=pd.DataFrame([dict(date=str(d),horizon=h,valid=1000) for d in days for h in ('m10','morning','close')])
    summary=dict(measurements=measurements,input_hash='input',contract_hash='native')
    result=proposal.run(summary,audit)
    measured=proposal.run(summary,audit,stop_fraction=.5,effective_cores=12.)
    ceiling=proposal.run(summary,audit,stop_fraction=1.,effective_cores=12.)
    ceiling_by_id={o['id']:o for o in ceiling['options']}
    by_id={o['id']:o for o in measured['options']}
    assert measured['effective_cores_input']==12 and measured['stop_fraction_input']==.5
    for original in result['options']:
        changed=by_id[original['id']]
        assert changed['first_stage_cpu_seconds']<ceiling_by_id[original['id']]['first_stage_cpu_seconds']
        assert changed['total_wall_hours']<ceiling_by_id[original['id']]['total_wall_hours']
        assert changed['halving_rounds']==original['halving_rounds']
        assert changed['reserve_hours']==original['reserve_hours']==1.
        assert changed['first_stage_wall_hours']==pytest.approx(changed['first_stage_cpu_seconds']/12/3600)
        slots=changed['max_regression_slots_per_horizon_in_twelve_hours']
        per_slot=(changed['second_stage_wall_hours']+changed['m10_supplement_wall_hours'])/changed['second_stage_regression_slots_per_horizon']
        base=changed['first_stage_wall_hours']+1
        if base<=12:assert base+slots*per_slot<=12+1e-12
        if slots<105:assert base+(slots+1)*per_slot>12
    options={r['id']:r for r in result['options']}
    m10_first_stage=result['counterfactuals']['m10_first_stage']
    assert not result['approved'] and not result['censored_cases']
    assert all(r['first_stage_methods']==105 and not r['approved'] for r in options.values())
    assert len(options)==3
    assert options['B']['first_stage_wall_hours']<m10_first_stage['first_stage_wall_hours']
    assert options['B']['m10_supplement_wall_hours']>0 and m10_first_stage['m10_supplement_wall_hours']==0
    assert options['B']['m10_refit_cpu_seconds']>0 and m10_first_stage['m10_refit_cpu_seconds']==0
    assert options['B']['m10_policy']=='refit_selected_method_tree_on_m10_with_original_m10_stopping'
    assert options['A']['halving_tree_counts']==[12,6,3,2,1]
    assert options['B']['halving_tree_counts']==[12,6,3,2,1]
    assert m10_first_stage['halving_tree_counts']==options['C']['halving_tree_counts']
    assert all(r['second_stage_ranking_slots_per_horizon']==0 for r in options.values())
    measurements[0]['valid_cost_sample']=False
    with pytest.raises(ContractError,match='有效性'):proposal.run(summary,audit)
