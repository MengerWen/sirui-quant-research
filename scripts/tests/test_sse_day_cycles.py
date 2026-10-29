from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

import benchmark_sse_day_cycles as probe
from benchmark_sse_h2_h3_speed import complete_dispatch_cycles,verified_day_cycles


def sampled(concurrency=3):
    jobs=[dict(compute_started_active_seconds=2.+2*i,ended_active_seconds=6.+2*i)
        for i in range(3*concurrency)]
    samples=[dict(active_seconds=float(t),cpu_seconds=8.*t) for t in range(6*concurrency+7)]
    return samples,jobs


@pytest.mark.parametrize('concurrency',[3,4,6])
def test_middle_dispatch_cycles_exclude_full_fill_and_drain_waves(concurrency):
    samples,jobs=sampled(concurrency)
    result=complete_dispatch_cycles(samples,jobs,inflight=concurrency)
    assert len(result['cycles'])==concurrency
    assert result['seconds']==2*concurrency and result['effective_cores']==8.
    assert result['cycles'][0]['start_active_seconds']==2.+2*concurrency
    assert result['cycles'][-1]['end_active_seconds']==2.+4*concurrency
    assert result['excluded_fill_jobs']==result['excluded_drain_jobs']==concurrency


def test_complete_cycle_includes_idle_handoff_and_ignores_late_individual_completions():
    samples,jobs=sampled()
    for row in samples:row['cpu_seconds']-=8*min(2.,max(0.,row['active_seconds']-10.))
    baseline=complete_dispatch_cycles(samples,jobs,inflight=3)
    assert baseline['effective_cores']==pytest.approx(32/6)
    jobs[5]['ended_active_seconds']=21.
    assert complete_dispatch_cycles(samples,jobs,inflight=3)==baseline


@pytest.mark.parametrize('change',['short','duplicate','cpu','coverage','unfinished'])
def test_dispatch_cycles_require_complete_monotone_bounded_evidence(change):
    samples,jobs=sampled()
    if change=='short':jobs.pop()
    elif change=='duplicate':jobs[4]['compute_started_active_seconds']=jobs[3]['compute_started_active_seconds']
    elif change=='cpu':samples[10]['cpu_seconds']=-1.
    elif change=='coverage':samples=samples[:-6]
    else:jobs[-1]['ended_active_seconds']=float('nan')
    with pytest.raises(ValueError):complete_dispatch_cycles(samples,jobs,inflight=3)


@pytest.mark.parametrize('failed',[False,True])
def test_cycle_worker_preserves_formal_collection_and_restores_context(monkeypatch,failed):
    settings=SimpleNamespace(output=Path('/output'),control=Path('/control'),hot=Path('/hot'),workers=16)
    context=dict(args=settings,ledger_path='/shared-ledger')
    monkeypatch.setattr(probe.job,'DAY_CONTEXT',context,raising=False)
    observed=[]
    def collect(task):
        observed.append((task,deepcopy(context['args']),context['ledger_path']))
        if failed:raise RuntimeError('collection failed')
        return 'receipt'
    monkeypatch.setattr(probe.job,'collect_day_process',collect)
    task=(2,'structural','2026-06-10',['600000'])
    if failed:
        with pytest.raises(RuntimeError,match='collection failed'):probe.cycle_day(task)
    else:assert probe.cycle_day(task)=='receipt'
    assert context['args'] is settings
    args,actual,ledger=observed[0]
    assert args==task[1:] and ledger=='/shared-ledger' and actual.workers==16
    assert (actual.output,actual.control,actual.hot)==tuple(path/'cycle-2' for path in
        (settings.output,settings.control,settings.hot))


def test_cycle_root_publishes_the_canonical_identity_for_daily_receipt_readers(monkeypatch):
    settings=SimpleNamespace(output=Path('/output'),control=Path('/control'),hot=Path('/hot'))
    identity=dict(daily_control_codec='gzip-v1',content_sha256='source-identity')
    written=[]
    class Campaign:
        def __init__(self,args):self.a=args
        def publish(self,path,value):written.append((self.a.output/path,value))
    monkeypatch.setattr(probe.job,'Calibration',Campaign)
    child=probe.cycle_campaign(settings,identity,2)
    assert written==[(settings.output/'cycle-2/run_identity.json',identity)]
    assert child.identity is identity and child.a.control==settings.control/'cycle-2'
    assert settings.hot==Path('/hot')


@pytest.mark.parametrize('concurrency',[3,4,6])
@pytest.mark.parametrize('change',[None,'comparison','revision','native','guard','source','window','buffer','parser','selective','selective_mismatch','object','object_mismatch','event_order','event_order_mismatch'])
def test_projection_binds_actual_day_cycle_guard_and_all_scientific_checks(change,concurrency):
    dates=['2024-02-22','2025-02-10','2026-06-10']
    samples,jobs=sampled(concurrency)
    stages={phase:dict(samples=samples,jobs={str(i//3)+'/'+dates[i%3]:row for i,row in enumerate(jobs)})
        for phase in ('kernel','structural')}
    result=dict(revision='revision',dates=dates,content_sha256='complete')
    value=dict(revision='revision',dates=dates,source_root=str(Path('/out/source')),source_complete_sha256='complete',
        repetitions=concurrency,day_concurrency=concurrency,pair_native_enabled=False,raw_data_persisted=False,
        formal_601_days_started=False,passed=True,stages=stages,
        checks=[dict(phase=phase,cycle=cycle,date=day,passed=True)
            for phase in stages for cycle in range(concurrency) for day in dates])
    guard=dict(exit_code=0,git_revision='revision',cpu_quota='1600%',memory_max='100G',
        business_command_timing=dict(command=['python','scripts/benchmark_sse_day_cycles.py',
            '--source','source','--label','probe']))
    if change=='comparison':value['checks'][0]=value['checks'][1]
    elif change=='revision':value['revision']='other'
    elif change=='native':value['pair_native_enabled']=True
    elif change=='guard':guard['exit_code']=1
    elif change=='source':value['source_complete_sha256']='other'
    elif change=='buffer':value['completed_day_buffer']=1
    elif change=='parser':value['parser_threads']=1
    args=SimpleNamespace(day_cycle_probe=Path('/out/probe/result.json'),day_cycle_guard=Path('/guard.json'))
    identity=dict(daily_schedule=dict(overlap_days=concurrency if change!='window' else 1))
    if change in ('selective','selective_mismatch'):
        identity['pair_dispatch']=dict(policy_sha256='policy',library_sha256='library')
        value.update(pair_native_enabled=True,pair_dispatch=identity['pair_dispatch'])
        if change=='selective_mismatch':value['pair_dispatch']=dict(policy_sha256='other',library_sha256='library')
    if change in ('object','object_mismatch'):
        identity['exact_object_native']=dict(library_sha256='object-library')
        value['exact_object_native']=identity['exact_object_native']
        if change=='object_mismatch':value['exact_object_native']=dict(library_sha256='other-library')
    if change in ('event_order','event_order_mismatch'):
        identity['event_order_native']=dict(library_sha256='sort-library')
        value['event_order_native']=identity['event_order_native']
        if change=='event_order_mismatch':value['event_order_native']=dict(library_sha256='other-library')
    class Publication:
        def read_json(self,path,**kwargs):
            if Path(path).name=='run_identity.json':
                return probe.job.signed(identity)
            return (guard,'guard-sha') if kwargs else probe.job.signed(value)
    if change and change not in ('selective','object','event_order'):
        with pytest.raises(ValueError):verified_day_cycles(args,Publication(),Path('/out/source'),result)
    else:
        steady,proof=verified_day_cycles(args,Publication(),Path('/out/source'),result)
        assert all(row['effective_cores']==8. for row in steady.values())
        assert proof['guard_sha256']=='guard-sha'
        assert proof['repetitions']==proof['day_concurrency']==concurrency
