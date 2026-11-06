import hashlib
import io
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import project_factor_candidates_batch1b as p


def source():
    frame=pd.DataFrame({'date':['2024-01-02','2024-01-02'],'code':['000001','000002'],
                        **{name:[1.,float('nan')] for name in p.FACTORS},'unused':[4.,5.]})
    stream=io.BytesIO();frame.to_parquet(stream,index=False)
    return frame,stream.getvalue(),{name:name for name in p.FACTORS}


def test_complete_source_hash_precedes_column_projection():
    frame,raw,mapping=source()
    expected=hashlib.sha256(raw).hexdigest()
    result=p.checked_projection(raw,expected,mapping)
    pd.testing.assert_frame_equal(result,frame[['date','code',*p.FACTORS]])
    with pytest.raises(ValueError,match='full source checksum'):
        p.checked_projection(raw[:-1]+bytes([raw[-1]^1]),expected,mapping)


def test_receipt_mapping_and_duplicate_keys_fail_closed():
    frame,raw,mapping=source()
    renamed=frame.rename(columns={name:'old__'+name for name in p.FACTORS})
    result=p.project_frame(renamed,{'old__'+name:name for name in p.FACTORS})
    pd.testing.assert_frame_equal(result,frame[['date','code',*p.FACTORS]])
    with pytest.raises(ValueError,match='unique'):
        p.project_frame(pd.concat([frame,frame.iloc[:1]]),mapping)
    with pytest.raises(ValueError,match='required projection'):
        p.project_frame(frame.drop(columns=[p.FACTORS[0]]),mapping)


def test_resume_checks_saved_bytes_and_source_identity(tmp_path):
    frame,raw,mapping=source()
    row=p.write_projected(p.project_frame(frame,mapping),tmp_path/'out.parquet')
    row.update(source_sha256=hashlib.sha256(raw).hexdigest(),request_sha256='a'*64)
    assert p.recover_record(row,source_sha256=row['source_sha256'],request_sha256='a'*64)==row
    with pytest.raises(ValueError,match='input identity'):
        p.recover_record(row,source_sha256='b'*64,request_sha256='a'*64)
    Path(row['path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='completed projection'):
        p.recover_record(row,source_sha256=row['source_sha256'],request_sha256='a'*64)


def test_window_needs_both_scope_exit_and_stage1_completion(tmp_path,monkeypatch):
    import json
    control=tmp_path/'control';control.mkdir()
    cgroup=tmp_path/'cgroup';cgroup.mkdir()
    monkeypatch.setattr(p,'CONTROL',control);monkeypatch.setattr(p,'CGROUP',cgroup)
    (control/'progress.json').write_text(json.dumps(dict(completed=8,expected=182)))
    with pytest.raises(ValueError,match='did not complete'):
        p.stage1_finished()
    (control/'complete.json').write_text(json.dumps(dict(status='await_stage2_approval')))
    p.stage1_finished()
    (control/'progress.json').unlink()
    p.stage1_finished()
    (cgroup/p.STAGE1_SCOPE).mkdir()
    with pytest.raises(ValueError,match='scope still exists'):
        p.stage1_finished()


@pytest.mark.parametrize('scope_name',['guard-sz344-b6-stage2-example.scope','guard-szse344-stage2-example.scope','guard-szse344-w5-example.scope'])
def test_projection_stops_for_stage2_or_deadline(tmp_path,monkeypatch,scope_name):
    import time
    monkeypatch.setattr(p,'CGROUP',tmp_path);monkeypatch.setattr(p,'_STOP',False)
    assert not p.stop_requested(time.monotonic()+10)
    assert p.stop_requested(time.monotonic()-1)
    scope=tmp_path/scope_name;scope.mkdir()
    (scope/'cgroup.procs').write_text('123\n')
    assert p.stop_requested(time.monotonic()+10)


def test_window_rejects_a_resumed_model_scope(tmp_path,monkeypatch):
    import json
    monkeypatch.setattr(p,'CONTROL',tmp_path);monkeypatch.setattr(p,'CGROUP',tmp_path)
    (tmp_path/'progress.json').write_text(json.dumps(dict(completed=182,expected=182)))
    scope=tmp_path/'guard-sz344-b6-stage1-r04-other.scope';scope.mkdir()
    with pytest.raises(ValueError,match='another B6 scope'):
        p.stage1_finished()


def test_physical_inventory_binds_actual_object_and_receipt(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import time
    day='2024-01-02';artifact=dict(role='panel',path=str(tmp_path/'factors.parquet'),bytes=123,sha256='d'*64)
    receipt=dict(status='accepted',business_correctness_passed=True,resource_passed=True,date=day,
                 source='old',run_identity_sha256='i',stock_keys_sha256='k',artifacts=[artifact],columns=list(p.FACTORS))
    publisher=SimpleNamespace(read_json=lambda *_args,**_kw:(receipt,'r'),object_size=lambda _path:123)
    store=SimpleNamespace(root=tmp_path,identity_hash='i',identity={'stock_keys_sha256':{day:'k'}},
        manifest={'features':[dict(model_column='old__'+x,original_column=x) for x in p.FACTORS]},
        publisher=publisher,_base=lambda d,s:Path(d)/s,
        read_json=lambda _path:dict(receipt_sha256='r',run_identity_sha256='i'))
    collection=SimpleNamespace(dates=[day],exchange='XSHE',store_for=lambda _day:store)
    request={'source_receipts':[dict(date=day,path=str(tmp_path/day/'old/receipt.json'),bank_identity_sha256='i')]}
    monkeypatch.setattr(p,'CGROUP',tmp_path);monkeypatch.setattr(p,'_STOP',False)
    rows=p.physical_inventory(collection,request,time.monotonic()+60)
    assert rows[0]['physical_bytes']==123 and rows[0]['artifact']['sha256']=='d'*64
    assert list(rows[0]['original_to_output'].values())==list(p.FACTORS)
    publisher.object_size=lambda _path:124
    with pytest.raises(ValueError,match='physical source size'):
        p.physical_inventory(collection,request,time.monotonic()+60)


def test_unprojected_inputs_require_full_hash_and_resume_before_projection(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import time
    raw=b'accepted complete bytes';digest=hashlib.sha256(raw).hexdigest();calls=[]
    def stage(source,target,*,expected_sha256,maximum_bytes):
        calls.append(source)
        assert expected_sha256==digest and maximum_bytes==len(raw)
        target.write_bytes(raw)
    monkeypatch.setattr(p.ObjectPublication,'for_path',lambda _path:SimpleNamespace(stage_verified=stage))
    monkeypatch.setattr(p,'CGROUP',tmp_path);monkeypatch.setattr(p,'_STOP',False)
    items=[dict(path='/signed/one.parquet',sha256=digest,bytes=len(raw),kind='signed_comparison')]
    state={'records':[]};completed={}
    assert p.prepare_copies(items,tmp_path,state,completed,'a'*64,0,time.monotonic()+60)
    assert len(completed)==1 and len(calls)==1
    assert p.prepare_copies(items,tmp_path,state,completed,'a'*64,0,time.monotonic()+60)
    assert len(calls)==1
    Path(state['records'][0]['path']).write_bytes(b'damaged')
    with pytest.raises(ValueError,match='completed projection'):
        p.prepare_copies(items,tmp_path,state,completed,'a'*64,0,time.monotonic()+60)


def test_identical_copies_check_each_source_without_colliding(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import time
    raw=b'identical immutable bytes';digest=hashlib.sha256(raw).hexdigest();reads=[]
    def stage(source,target,**kwargs):reads.append(source);target.write_bytes(raw)
    def readback(source):reads.append(source);return digest
    monkeypatch.setattr(p.ObjectPublication,'for_path',lambda _path:SimpleNamespace(stage_verified=stage,readback_sha256=readback))
    monkeypatch.setattr(p,'CGROUP',tmp_path);monkeypatch.setattr(p,'_STOP',False)
    items=[dict(path='/signed/'+name+'/same.parquet',sha256=digest,bytes=len(raw),kind='signed_comparison') for name in ['one','two']]
    state={'records':[]};completed={}
    assert p.prepare_copies(items,tmp_path,state,completed,'a'*64,0,time.monotonic()+60)
    assert reads==[r['path'] for r in items] and len(completed)==2
    assert state['records'][0]['path']==state['records'][1]['path']


def test_rebuild_uses_only_dates_missing_from_r2_relay(tmp_path, monkeypatch):
    report = tmp_path/'r2.json'
    records = [dict(id=str(i), kind='factor_projection') for i in range(683)]
    manifest = dict(complete=True, request_sha256='request', records=records)
    report.write_text(json.dumps(dict(projection=dict(manifest=manifest),
                                      transport=dict(local_relay=records[:29]))))
    monkeypatch.setattr(p, 'R2_REPORT', report)
    plan = dict(report_sha256=p.sha(report.read_bytes()), days=[r['id'] for r in records[29:]])
    assert set(p.rebuild_baseline(json.dumps(plan).encode(), 'request')) == set(plan['days'])
    plan['days'][0] = records[0]['id']
    with pytest.raises(ValueError, match='missing projection set'):
        p.rebuild_baseline(json.dumps(plan).encode(), 'request')


def test_rebuild_recovers_a_complete_orphan_only_after_exact_value_check(tmp_path):
    frame, _, mapping = source()
    projected = p.project_frame(frame, mapping)
    output = tmp_path/'2024-01-02.parquet'
    expected = p.write_projected(projected, output, attempt='r01')
    assert p.write_projected(projected, output, attempt='r02') == expected
    changed = projected.copy()
    changed.loc[0, p.FACTORS[0]] += 1
    with pytest.raises(AssertionError):
        p.write_projected(changed, output, attempt='r03')
    assert p.sha(output.read_bytes()) == expected['sha256']
