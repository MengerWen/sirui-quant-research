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
        original=list(pool.map(pilot.worker,codes))
        shards=list(pool.map(pilot.resident_structural_worker,[('structure',scales)]*3))
    rows=[r for shard in shards for r in shard['rows']]
    assert sorted(r['code'] for r in rows)==sorted(codes)
    owners={r['code']:r['pid'] for r in original}
    assert len({shard['code'] for shard in shards})==3
    assert all(row['pid']==owners[row['code']] and row['value_retained'] and row['scales']==scales
        for row in rows)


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
