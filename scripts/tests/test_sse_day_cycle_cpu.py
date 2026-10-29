from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
import benchmark_sse_h2_h3_speed as job


def cycle_cpu_evidence():
    dates=['2024-02-22','2025-02-10','2026-06-10']
    probe=dict(repetitions=3,dates=dates,stages={'kernel':{'cpu_seconds':99.}})
    receipts={(cycle,day):dict(date=day,phase='kernel',identity_sha256='science',
        timing={'day_cpu_seconds':cpu*(cycle+1)})
        for cycle in range(3) for day,cpu in zip(dates,[2.,5.,8.])}
    return probe,receipts


def test_cpu_workload_averages_repeated_dates_and_counts_parent_cpu_by_date(monkeypatch):
    probe,receipts=cycle_cpu_evidence()
    monkeypatch.setattr(job,'read_day_receipt',lambda publication,root,phase,day:
        receipts[int(root.name.removeprefix('cycle-')),day])
    actual=job.project_day_cycle_cpu(None,Path('/probe'),'kernel',probe,'science',20.,full_days=30)
    assert actual['measured_day_cpu_seconds']==90.
    assert actual['measured_parent_cpu_seconds']==9.
    assert actual['parent_forecast_cpu_seconds']==30.
    assert actual['forecast_cpu_seconds']==630.
    assert len(actual['receipts'])==9
    assert len({row['canonical_receipt_sha256'] for row in actual['receipts']})==9


@pytest.mark.parametrize('change',['date','phase','identity','negative','nan','boolean','scope'])
def test_cpu_workload_rejects_mismatched_or_invalid_timing_receipts(monkeypatch,change):
    probe,receipts=cycle_cpu_evidence()
    row=next(iter(receipts.values()))
    if change in ('date','phase'):row[change]='other'
    elif change=='identity':row['identity_sha256']='other'
    elif change=='scope':probe['stages']['kernel']['cpu_seconds']=float('nan')
    else:row['timing']['day_cpu_seconds']={'negative':-1.,'nan':float('nan'),'boolean':True}[change]
    monkeypatch.setattr(job,'read_day_receipt',lambda publication,root,phase,day:
        receipts[int(root.name.removeprefix('cycle-')),day])
    with pytest.raises(ValueError):
        job.project_day_cycle_cpu(None,Path('/probe'),'kernel',probe,'science',20.)


@pytest.mark.parametrize('version,kernel_cpu,kernel_parent',[('v5',60.,0.),('v6',120.,10.)])
def test_projection_keeps_the_larger_source_or_cycle_cpu_and_preserves_legacy_values(tmp_path,monkeypatch,version,kernel_cpu,kernel_parent):
    dates=['2024-02-22','2025-02-10','2026-06-10']
    monkeypatch.setattr(job,'CONTROL',tmp_path)
    monkeypatch.setattr(job,'OUTPUT',Path('/outputs'))
    (tmp_path/'workload.json').write_text(json.dumps(dict(full_proxy_total=12.,days=[dict(date=d,proxy=float(i+1)) for i,d in enumerate(dates)])))
    class Publication:
        def read_json(self,path,**kwargs):
            name=Path(path).name
            if name=='COMPLETE.json':return dict(dates=dates,active_wall_seconds=6.)
            if name=='account_sql.json':return dict(limit=3)
            if name=='run_identity.json':return dict(daily_schedule={'parser_threads':1})
            if name=='sql-grade-cold-3.json':return dict(parser_threads=1,records=[dict(rows=60,seconds=6.)])
            if name.endswith('_phase_timing.json'):
                return dict(cpu_seconds=30.,overlap_days=3,active_wall_seconds=3.)
            if name.endswith('_timing.json'):return dict(seconds=0.,cpu_seconds=0.)
            if 'pipelines' in Path(path).parts:return {}
            raise AssertionError(path)
    monkeypatch.setattr(job,'ObjectPublication',lambda *args,**kwargs:Publication())
    monkeypatch.setattr(job,'read_day_receipt',lambda *args:dict(active_wall_seconds=3.,timing=dict(
        day_cpu_seconds=dict(zip(dates,[5.,10.,15.]))[args[-1]],raw_rows=10,extraction={'elapsed_seconds':1.},clock={'wall_seconds':.5},
        compute={'wall_seconds':1.2},longest_stock_seconds=.2)))
    proof=dict(workload_cpu=dict(kernel=dict(forecast_cpu_seconds=120.,parent_forecast_cpu_seconds=10.),
        structural=dict(forecast_cpu_seconds=30.,parent_forecast_cpu_seconds=5.)))
    monkeypatch.setattr(job,'verified_day_cycles',lambda *args,**kwargs:
        ({phase:dict(effective_cores=8.) for phase in ('kernel','structural')},deepcopy(proof)))
    monkeypatch.setattr(job,'project_complete_boundary',lambda args,publication,root,result,phases,workload,prior:prior)
    outputs=[]
    monkeypatch.setattr(job,'persist',lambda path,value:outputs.append(value))
    job.project(SimpleNamespace(candidate='source',sql_series='cold',projection_version=version))
    phases=outputs[0]['phases']
    assert phases['kernel']['cpu_seconds']==kernel_cpu
    assert phases['kernel']['compute_lower_bound_seconds']==kernel_cpu/16
    assert phases['kernel']['parent_control_cpu_seconds']==kernel_parent
    assert phases['structural']['cpu_seconds']==60.
    assert phases['structural']['parent_control_cpu_seconds']==0.
    if version=='v6':
        assert phases['kernel']['source_forecast_cpu_seconds']==60.
        assert phases['structural']['day_cycle_forecast_cpu_seconds']==30.
