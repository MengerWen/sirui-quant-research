from copy import deepcopy
import pytest
import calibrate_open5m_f40_stages as stages
import benchmark_sse_h2_h3_speed as speed
from run_sse_public340_calibration import signed

@pytest.mark.parametrize('change',[None,'facts','parameters','consumer','schedule','comparison','coordinator','native','assignment','dates'])
def test_f40_cycle_reuse_binds_consumers_derived_bytes_parameters_and_complete_checks(monkeypatch,change):
    roots=[speed.OUTPUT/'old',speed.OUTPUT/'new'];dates=['2024-02-22','2025-02-10','2026-06-10']
    complete=signed(dict(revision='old',dates=dates,timing_only=True,formal_601_days_started=False))
    result=signed(dict(revision='new',dates=dates))
    probe=dict(source_root=str(roots[0]),revision='old',source_complete_sha256=complete['content_sha256'],dates=dates)
    files={'lv2_snapshot_workspace/src/snapshot/day_pipeline.py':'old','f40_consumer.py':'same'}
    old=dict(scientific_code=dict(files=files),f40_date_schedule=dict(days=6,anchor_days=6,borrow_sides=True),pair_native_execution=None)
    new=deepcopy(old);new['scientific_code']['files']['lv2_snapshot_workspace/src/snapshot/day_pipeline.py']='new'
    parameters=dict(parameters=dict(threshold=1.),theta40_L=2.,stages=[dict(stage='anchor',quantiles=[1.],daily_receipt_hashes=['old'])])
    target=deepcopy(parameters);target['stages'][0]['daily_receipt_hashes']=['new']
    comparisons=[dict(passed=True,checks=[dict(passed=True) for _ in range(18)]) for _ in roots]
    sources=[{day:(folder/day,dict(business_revision=revision,date=day,sources=[dict(code='600000',sha256='data',bytes=12)]))
        for day in dates} for folder,revision in zip(roots,['old','new'])]
    if change=='facts':sources[1][dates[0]][1]['sources'][0]['sha256']='changed'
    elif change=='parameters':target['parameters']['threshold']=2.
    elif change=='consumer':new['scientific_code']['files']['f40_consumer.py']='changed'
    elif change=='schedule':new['f40_date_schedule']['anchor_days']=3
    elif change=='comparison':comparisons[1]['checks'].pop()
    elif change=='native':new['pair_native_execution']={'enabled':True}
    elif change=='assignment':new['f40_assignment_native']={'library_sha256':'different'}
    elif change=='dates':probe['dates']=['other',*dates[1:]]
    payload={roots[0]/'COMPLETE.json':complete}
    for root,identity,parameter,comparison in zip(roots,[old,new],[parameters,target],comparisons):
        payload[root/'run_identity.json']=signed(identity)
        payload[root/'f40/f40_stages.json']=signed(parameter)
        payload[root.parent/(root.name+'-comparison.json')]=comparison
    class Publication:
        def read_json(self,path):return payload[path]
    monkeypatch.setattr(stages,'_load_sources',lambda root,days,revision:sources[roots.index(root)])
    monkeypatch.setattr(speed,'f40_coordinator_run_identity',lambda revision:revision if change=='coordinator' else 'same-run')
    if change:
        with pytest.raises(ValueError):speed.f40_cycle_reuse_proof(Publication(),roots[1],result,probe)
    else:
        proof=speed.f40_cycle_reuse_proof(Publication(),roots[1],result,probe)
        assert proof['source_revision']=='old' and proof['target_revision']=='new'
        assert len(proof['identical_derived_manifests'])==3
        assert proof['changed_upstream_files']==['lv2_snapshot_workspace/src/snapshot/day_pipeline.py']
