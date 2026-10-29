from copy import deepcopy

import pytest

from benchmark_sse_h2_h3_speed import project_f40_cycles


STAGES=('episode','anchor','cost','match_1')


def evidence():
    dates=['2024-02-22','2025-02-10','2026-06-10']
    samples=[dict(active_seconds=float(t),cpu_seconds=8.*t) for t in range(25)]
    jobs={str(i//3)+'/'+dates[i%3]:dict(compute_started_active_seconds=2.+2*i,
        ended_active_seconds=6.+2*i) for i in range(9)}
    stages={stage:dict(jobs=deepcopy(jobs),samples=deepcopy(samples),wall_seconds=24.,cpu_seconds=192.,
        startup=dict(startup_wall_seconds=1.,startup_cpu_seconds=8.)) for stage in STAGES}
    probe=dict(dates=dates,repetitions=3,input_cache_bytes=0,pair_native_enabled=False,day_concurrency=3,
        component_workers=1,borrow_sides=True,passed=True,stages=stages,
        checks=[dict(stage=stage,job=job,passed=True) for stage in STAGES for job in jobs])
    timing=dict(seconds=50.,cpu_seconds=400.,scope_samples=samples,
        stages={stage:dict(wall_seconds=12.,cpu_seconds=96.,startup_wall_seconds=1.,startup_cpu_seconds=8.,
            days={day:dict(compute_started_active_seconds=2.+2*i,ended_active_seconds=6.+2*i)
                for i,day in enumerate(dates)}) for stage in STAGES})
    return probe,timing


def test_complete_central_cycles_count_global_reduction_and_all_metadata_cpu():
    probe,timing=evidence()
    result=project_f40_cycles(probe,timing,full_days=30)
    stage=result['stages']['match_1']
    assert stage['steady']['seconds']==8.
    assert stage['steady']['effective_cores']==8.
    assert len(stage['steady']['cycles'])==3
    assert stage['full_period_work_cpu_seconds']==640.
    assert result['forecast_wall_seconds']==492.
    assert result['forecast_cpu_seconds']==3808.
    doubled=project_f40_cycles(probe,timing,full_days=60)
    assert doubled['forecast_wall_seconds']==2*(492.-32.)+32.


def test_handoff_idle_inside_a_complete_cycle_reduces_effective_cores():
    probe,timing=evidence()
    for stage in probe['stages'].values():
        for sample in stage['samples']:
            sample['cpu_seconds']-=8*min(2.,max(0.,sample['active_seconds']-11.))
        stage['cpu_seconds']-=16.
    result=project_f40_cycles(probe,timing,full_days=30)
    assert result['stages']['match_1']['steady']['effective_cores']==6.
    assert result['forecast_wall_seconds']>492.


def test_anchor_period_uses_its_actual_date_slots_and_all_complete_interior_cycles():
    probe,timing=evidence()
    probe['stage_day_concurrency']=dict.fromkeys(STAGES,3)
    probe['stage_day_concurrency']['anchor']=1
    probe['stages']['anchor']['day_concurrency']=1
    result=project_f40_cycles(probe,timing,full_days=30,dispatch_cycles=True)
    anchor=result['stages']['anchor']['steady']
    assert anchor['configured_inflight_days']==1
    assert anchor['excluded_fill_jobs']==anchor['excluded_drain_jobs']==1
    assert len(anchor['cycles'])==7 and anchor['effective_cores']==8.
    assert result['stages']['match_1']['steady']['configured_inflight_days']==3
    assert result['stages']['anchor']['full_period_work_cpu_seconds']==640.
    probe['stages']['anchor']['day_concurrency']=3
    with pytest.raises(ValueError,match='measured concurrency'):project_f40_cycles(probe,timing)


def test_anchor_only_component_cannot_release_the_full_period_speed_gate():
    probe,timing=evidence()
    probe['component_only']=True
    with pytest.raises(ValueError,match='complete cold-cache'):project_f40_cycles(probe,timing)


def test_six_inflight_uses_six_complete_central_cycles_and_eighteen_cold_jobs():
    probe,timing=evidence()
    probe.update(day_concurrency=6,repetitions=6)
    samples=[dict(active_seconds=float(t),cpu_seconds=8.*t) for t in range(43)]
    jobs={str(i//3)+'/'+probe['dates'][i%3]:dict(compute_started_active_seconds=2.+2*i,
        ended_active_seconds=6.+2*i) for i in range(18)}
    for stage in probe['stages'].values():
        stage.update(jobs=deepcopy(jobs),samples=deepcopy(samples),wall_seconds=42.,cpu_seconds=336.)
    probe['checks']=[dict(stage=stage,job=job,passed=True) for stage in STAGES for job in jobs]
    result=project_f40_cycles(probe,timing,full_days=30)
    steady=result['stages']['match_1']['steady']
    assert len(steady['cycles'])==6
    assert steady['cycles'][0]['start_active_seconds']==14.
    assert steady['cycles'][-1]['end_active_seconds']==28.
    assert steady['configured_inflight_days']==6 and steady['effective_cores']==8.
    assert result['stages']['match_1']['full_period_work_cpu_seconds']==640.


@pytest.mark.parametrize('change',['cache','coverage','comparison','failed','native'])
def test_projection_rejects_cache_bias_or_incomplete_scientific_evidence(change):
    probe,timing=evidence()
    if change=='cache':probe['input_cache_bytes']=1
    elif change=='coverage':del probe['stages']['match_1']['jobs']['1/'+probe['dates'][0]]
    elif change=='comparison':probe['checks'][0]=deepcopy(probe['checks'][1])
    elif change=='failed':probe['checks'][0]['passed']=False
    else:probe['pair_native_enabled']=True
    with pytest.raises(ValueError):project_f40_cycles(probe,timing)
