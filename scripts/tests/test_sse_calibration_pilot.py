import sys
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('resource')

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_sse_calibration_pilot as pilot


def _resident_fixture_worker(code):
    if pilot.PHASE=='kernel':
        pilot.INPUT_CACHE[code]=dict(value=object(),native_events=int(code))
        return dict(code=code,status='passed',pid=os.getpid())
    cached=pilot.INPUT_CACHE[code]
    return dict(code=code,status='passed',pid=os.getpid(),scales=pilot.SCALES,
        value_retained='value' in cached)


def test_resident_phase_uses_every_original_owner_after_global_binding(monkeypatch):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    context=multiprocessing.get_context('fork')
    monkeypatch.setattr(pilot,'PHASE','kernel')
    monkeypatch.setattr(pilot,'INPUT_CACHE',{})
    monkeypatch.setattr(pilot,'RESIDENT_BARRIER',context.Barrier(3))
    monkeypatch.setattr(pilot,'worker',_resident_fixture_worker)
    monkeypatch.setattr(pilot.a,'reclaim_worker_memory',lambda:None)
    codes=[str(i) for i in range(1,31)]
    scales={'theta_wall_seconds':1.234}
    with ProcessPoolExecutor(max_workers=3,mp_context=context) as pool:
        balanced,_=pilot.balanced_resident_shards(codes,{code:(float(code),31.-float(code)) for code in codes},3)
        original=[row for part in pool.map(pilot.resident_kernel_worker,balanced) for row in part['rows']]
        shards=list(pool.map(pilot.resident_structural_worker,[('structure',scales)]*3))
    rows=[r for shard in shards for r in shard['rows']]
    assert sorted(r['code'] for r in rows)==sorted(codes)
    owners={r['code']:r['pid'] for r in original}
    assert len({shard['code'] for shard in shards})==3
    assert all(row['pid']==owners[row['code']] and row['value_retained'] and row['scales']==scales
        for row in rows)


def test_structural_stock_releases_consumed_owner_after_complete_collection(monkeypatch,tmp_path):
    value=SimpleNamespace(lifecycle=[1,2])
    closed=[]
    replay=SimpleNamespace(close=lambda:closed.append(True))
    monkeypatch.setattr(pilot,'PHASE','structure')
    monkeypatch.setattr(pilot,'PHASES',{'600000':SimpleNamespace(excluded=False)})
    monkeypatch.setattr(pilot,'INPUT_CACHE',{'600000':dict(value=value,native_events=3,candidate_replay=replay),
        '600001':dict(value=object())})
    monkeypatch.setattr(pilot,'HOT',tmp_path)
    monkeypatch.setattr(pilot,'resolve_quote_tick_metadata',lambda **kwargs:object())
    def collect(actual,**kwargs):
        assert actual is value and kwargs['candidate_replay'] is replay
        assert '600000' not in pilot.INPUT_CACHE and '600001' in pilot.INPUT_CACHE
        return SimpleNamespace(supports={},telemetry=SimpleNamespace(collector_seconds={})),{}, {},{}
    monkeypatch.setattr(pilot,'collect_structural',collect)
    row=pilot.collect_stock('600000')
    assert row['status']=='passed' and row['events']==3 and row['orders']==2
    assert row['input_cache_hit'] and closed==[True]
    assert set(pilot.INPUT_CACHE)=={'600001'}


def test_resident_schedule_balances_both_phase_costs_independently_of_input_order():
    import numpy as np
    costs={str(i):(10.,1.) if i%2 else (1.,10.) for i in range(36)}
    first,evidence=pilot.balanced_resident_shards(list(costs),costs,3)
    reverse,other=pilot.balanced_resident_shards(list(reversed(costs)),costs,3)
    assert first==reverse and evidence==other
    assert sorted(code for shard in first for code in shard)==sorted(costs)
    assert np.max(evidence['normalized_phase_loads'])<1.2


@pytest.mark.parametrize('weights',[{'1':(0.,1.)},{'1':(float('nan'),1.)},{'2':(1.,1.)}])
def test_resident_schedule_rejects_invalid_phase_costs_and_coverage(weights):
    with pytest.raises(ValueError,match='resident scheduling'):
        pilot.balanced_resident_shards(['1'],weights,1)


@pytest.mark.parametrize('status,output,error',[(0,b'',None),(0,b'{"key":"summary.json"}',ValueError),
    (1,b'',RuntimeError)])
def test_result_prefix_checks_object_namespace_before_writing(monkeypatch,status,output,error):
    calls=[]
    def run(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=status,stdout=output)
    monkeypatch.setattr(pilot.subprocess,'run',run)
    publication=SimpleNamespace(executable='mc',target=lambda root:'quota/wenjie/outputs/pilot')
    if error:
        with pytest.raises(error):
            pilot.require_empty_result_prefix(Path('/not-mounted/pilot'),publication)
    else:
        pilot.require_empty_result_prefix(Path('/not-mounted/pilot'),publication)
    assert calls==[['mc','ls','--json','--recursive','quota/wenjie/outputs/pilot/']]


def test_retired_pilot_is_detected_from_object_record_before_payload_read(monkeypatch):
    reads=[]
    class Publication:
        def read_json(self,path,**kwargs):
            reads.append((path,kwargs))
            assert path.name=='retirement.json' and kwargs=={'optional':True}
            return dict(schema_version='sse-p75-performance-retirement-v1',state='retired')
    monkeypatch.setattr(pilot,'ObjectPublication',lambda *args:Publication())
    with pytest.raises(RuntimeError,match='STOP_MATERIALS_RETIRED'):
        pilot.verify_closeout(Path('/not-mounted/p75'),Path('/not-used'))
    assert len(reads)==1


def test_f40_worker_applies_registered_memory_budget_without_leaking_context(monkeypatch):
    from algobench.formal_f40_execution import current_f40_execution
    original=current_f40_execution()
    monkeypatch.setattr(pilot,'F40_CANDIDATE_MEMORY_BYTES',1024**3)
    monkeypatch.setattr(pilot,'F40_SOURCES',{'600000':{'sha256':'receipt'}})
    monkeypatch.setattr(pilot,'HOT',Path('/tmp/test-f40-context'))
    def collect(task):
        assert current_f40_execution().candidate_memory_bytes==1024**3
        assert task[1]=={'sha256':'receipt'} and task[2]=='match'
        return 'day','600000',{'support':'value'},{'matches':3}
    monkeypatch.setattr(pilot,'collect_f40_stage',collect)
    row=pilot.f40_worker(('600000','match_1',{}))
    assert row.pop('worker_seconds')>=0 and row.pop('cpu_seconds')>=0
    assert row==dict(code='600000',status='passed',supports={'support':'value'},telemetry={'matches':3})
    assert current_f40_execution()==original


@pytest.mark.parametrize('length,completed',[(1.,512),(2.,600)])
def test_f40_length_stage_stops_only_with_a_population_quantile_proof(monkeypatch,length,completed):
    import numpy as np
    from algobench.formal_calibration_quantiles import reduce_stock_day
    tasks=[(str(i),'match_1',{}) for i in range(600)]
    sources={task[0]:{'orders':1} for task in tasks}
    calls=[]
    def checked(function,batch,**kwargs):
        calls.extend(task[0] for task in batch)
        return [dict(code=task[0],status='passed',telemetry={'path_count':1,'single_edge_paths':int(length==1.)},
            supports={'theta40_L':reduce_stock_day(np.asarray([length]))}) for task in batch],{}
    monkeypatch.setattr(pilot,'checked_pool',checked)
    samples=iter([dict(wall=1.,cpu_seconds=2.,memory_peak_bytes=10),
        dict(wall=2.,cpu_seconds=4.,memory_peak_bytes=20)])
    monkeypatch.setattr(pilot.a,'scope_sample',lambda:next(samples))
    rows,timing,proof=pilot.certified_f40_length_stage(tasks,executor=object(),workers=16,sources=sources)
    assert len(calls)==len(rows)==timing['completed_tasks']==completed
    assert timing['tasks']==600 and timing['certified_remaining_tasks']==600-completed
    assert timing['budget_incomplete']==0 and timing['average_effective_cores']==2.
    if length==1.:
        assert proof['value']==1. and len(proof['stock_counts'])==completed
    else:
        assert proof is None


@pytest.mark.parametrize('failure',[None,'corrupt_archive','support_failure'])
def test_bundle_streams_archive_once_and_checks_persistent_bytes(monkeypatch,tmp_path,failure):
    import hashlib
    import numpy as np
    from algobench.formal_calibration_quantiles import reduce_stock_day
    hot,root=tmp_path/'hot',tmp_path/'result'
    hot.mkdir();root.mkdir()
    monkeypatch.setattr(pilot,'HOT',hot)
    monkeypatch.setattr(pilot,'ROOT',root)
    monkeypatch.setattr(pilot,'F40_SOURCES',{'600000':{'bytes':10}})
    calls=[]
    class Publication:
        def object_size(self,path):
            return path.stat().st_size
        def readback_sha256(self,path):
            calls.append('archive_readback')
            return '0'*64 if failure=='corrupt_archive' else hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(pilot,'ObjectPublication',lambda *args:Publication())
    class Archive:
        telemetry={'f40_stream_upload_finished_seconds':.1}
        def __init__(self,source,path,*,publication,target):
            calls.append('archive_started')
            self.path=path
            path.write_bytes(b'complete archive')
            target.write_bytes(path.read_bytes())
        def finish(self,sources):
            calls.append('archive_finished')
            if failure!='support_failure':
                assert 'support_published' in calls
            return dict(file=self.path.name,bytes=self.path.stat().st_size,
                sha256=hashlib.sha256(self.path.read_bytes()).hexdigest(),compression='zstd')
    monkeypatch.setattr(pilot,'StreamingF40Archive',Archive)
    def publish(source,target,**kwargs):
        assert calls[0]=='archive_started' and source.name=='supports.npz'
        if failure=='support_failure':
            raise IOError('support publication failed')
        calls.append('support_published')
        target.write_bytes(source.read_bytes())
        return hashlib.sha256(target.read_bytes()).hexdigest()
    monkeypatch.setattr(pilot,'publish_file',publish)
    received=[]
    connection=SimpleNamespace(send=received.append,close=lambda:calls.append('connection_closed'))
    run=reduce_stock_day(np.asarray([1.,2.,2.]))
    rows=[dict(code='600000',supports={'support':run},variant_supports={'px':run,'act':run})]
    if failure:
        with pytest.raises((ValueError,IOError)):
            pilot.publish_bundle(rows,100,connection)
        assert 'error' in received[0]
    else:
        pilot.publish_bundle(rows,100,connection)
        assert received[0]['archive_publication_mode']=='encode_and_upload_once'
        assert calls.count('support_published')==calls.count('archive_readback')==1
    assert calls.count('archive_finished')==1 and calls[-1]=='connection_closed'
    assert (hot/'supports.npz').is_file()
