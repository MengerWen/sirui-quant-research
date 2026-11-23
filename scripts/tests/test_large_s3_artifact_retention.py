import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import retire_large_s3_artifacts as operation
from algobench import formal_large_artifact_retention as policy
from algobench.formal_artifact_retirement import HistoricalArtifactRetiredError


class FakeObjects:
    def __init__(self,body,account='wenjie'):
        self.body=dict(body);self.account_name=account;self.deleted=[];self.fail_prepared=False
    def head(self,key):
        if key not in self.body:
            raise operation.storage.StorageError(404,'NoSuchKey')
        raw=self.body[key]
        return dict(key=key,bytes=len(raw),etag='"'+hashlib.sha256(raw).hexdigest()+'"',modified='fixed',
            uid=str(policy.UIDS[self.account_name]),mode='33152')
    def absent(self,key):return key not in self.body
    def hash(self,identity):
        assert self.head(identity['key'])==identity
        return hashlib.sha256(self.body[identity['key']]).hexdigest()
    def delete(self,identity):
        assert self.head(identity['key'])==identity
        self.deleted.append(identity['key']);del self.body[identity['key']]
    def account(self):return dict(details=dict(versioning=False,versioningSuspended=False))
    def request(self,method,path,*,headers=None,data=None,**kwargs):
        key=path.removeprefix('/'+self.account_name+'/')
        if method=='GET':return io.BytesIO(self.body[key])
        if method=='PUT':
            if self.fail_prepared and key.endswith('-prepared.json'):raise OSError('receipt unavailable')
            self.body[key]=data;return io.BytesIO(b'')
        raise AssertionError(method)


@pytest.fixture
def registry(tmp_path,monkeypatch):
    monkeypatch.setenv('SIRUI_LARGE_ARTIFACT_REGISTRY',str(tmp_path/'registry'))
    monkeypatch.setenv('SIRUI_F40_TEMP_ROOT',str(tmp_path))
    monkeypatch.setattr(operation.os,'getgid',lambda:1005,raising=False)
    return tmp_path/'registry'


def certificate(key,status,raw,objects,*,replacement=None,account='wenjie'):
    value=dict(schema=policy.SCHEMA,account=account,key=key,category=policy.category(account,key),status=status,
        original_sha256=hashlib.sha256(raw).hexdigest(),original_bytes=len(raw),plan_sha256='a'*64)
    if replacement:
        value['replacement']=dict(identity=objects.head(replacement),sha256=hashlib.sha256(objects.body[replacement]).hexdigest())
    return value


def test_fixed_ranges_protect_frozen_parameters_other_tasks_and_accounts():
    assert policy.category('wenjie',policy.SSE+'f40/f40_stages/cost/date=2024-01-02/supports.npz')=='supports'
    assert policy.category('wangly',policy.F40+'f40_stages/match_1/date=2024-01-02/stock_audit.jsonl')=='audit'
    for account,key in [('wenjie',policy.SSE+'runtime_parameters.json'),('wangly',policy.SSE+'f40/f40_stages/cost/date=2024-01-02/supports.npz'),
        ('wenjie',policy.SSE+'f40/f40_stages/anchor/date=2024-01-02/supports.npz'),('wenjie',policy.LEGACY+'models/model.json'),
        ('wenjie',policy.LEGACY+'raw/../models/model.json')]:
        with pytest.raises(ValueError):policy.category(account,key)


def test_numeric_retirement_and_unapproved_replacement_are_rejected(registry):
    key=policy.SSE+'f40/f40_stages/cost/date=2024-01-02/supports.npz'
    with pytest.raises(ValueError,match='处置状态'):
        policy.publish_record(certificate(key,'retired',b'numeric',FakeObjects({})))
    with pytest.raises(ValueError):
        operation.put(FakeObjects({}),'wenjie','outputs/sirui/other/supports.npz.gz',b'body')


def production_log(registry):
    key=policy.PRODUCTION+'cancel-buy24/days/2024-01-02/production-r01/telemetry.json'
    raw=json.dumps({'values':[0,1]*4096}).encode()
    objects=FakeObjects({key:raw,key+'.gz':gzip.compress(raw,mtime=0)},account='wangly')
    value=certificate(key,'compressed',raw,objects,replacement=key+'.gz',account='wangly')
    value['original_identity']=objects.head(key)
    return key,raw,objects,value


def test_production_log_boundaries_and_original_native_identity(registry):
    key,raw,objects,value=production_log(registry)
    policy.publish_record(value)
    path='/home/wangly/hdd-store/'+key
    assert policy.archived_record(path,objects=objects) is None
    objects.body[key]=raw+b' '
    with pytest.raises(ValueError,match='原件仍存在'):
        policy.archived_record(path,objects=objects)
    for unapproved in [key.replace('20261029T160636Z','20261101T023232Z'),
            key.replace('telemetry.json','runtime_parameters.json'),key.replace('/days/','/../days/')]:
        with pytest.raises(ValueError):policy.category('wangly',unapproved)
    with pytest.raises(ValueError):policy.category('wenjie',key)
    for status in ['summarized','retired']:
        other={**value,'status':status}
        with pytest.raises(ValueError):policy.publish_record(other)


def test_original_publication_bytes_sha_and_inventory_survive_lossless_migration(registry,monkeypatch,tmp_path):
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_object_inventory import measure_registered_artifacts
    import cleanup_s3_retired_trials
    key,raw,objects,value=production_log(registry)
    checked=policy.publish_record(value)
    path='/home/wangly/hdd-store/'+key
    del objects.body[key]
    monkeypatch.setattr(cleanup_s3_retired_trials,'client',lambda account:objects)
    publication=ObjectPublication(str(tmp_path),'sirui-wangly/wangly')
    monkeypatch.setattr(ObjectPublication,'target',lambda self,p: key if str(p)==path else (_ for _ in ()).throw(ValueError('scope')))
    assert publication.readback_sha256(path)==value['original_sha256']
    assert publication.object_size(path)==len(raw)
    assert publication.read_json(path,with_sha256=True)==(json.loads(raw),value['original_sha256'])
    local=tmp_path/'restored.json'
    assert publication.stage_verified(path,local,expected_sha256=value['original_sha256'],maximum_bytes=len(raw))==len(raw)
    assert local.read_bytes()==raw
    with pytest.raises(ValueError):
        publication.stage_verified(path,tmp_path/'bad.json',expected_sha256='b'*64,maximum_bytes=len(raw))
    assert not (tmp_path/'bad.json').exists()
    assert objects.head(key+'.gz')['bytes']<len(raw)
    with pytest.raises(operation.storage.StorageError):objects.head(key)
    # Signed inventory preserves the accepted source identity; native storage still reports the gzip key.
    monkeypatch.setattr(policy,'record',lambda p:checked if str(p).endswith('telemetry.json') else None)
    mount=Path('/home/wangly/hdd-store');root=mount/policy.PRODUCTION
    rows=measure_registered_artifacts(objects,root,{mount/key},set(),{mount/key:len(raw)},
        mount=mount,uid=1007,read=lambda f,*a:f(*a),include_identity=True)
    assert rows==[value['original_identity']]
    from release_model328_order_audits import CleanupPublication,retained_hash
    legacy=object.__new__(CleanupPublication)
    ObjectPublication.__init__(legacy,str(tmp_path),'sirui-wangly/wangly')
    object.__setattr__(legacy,'reader',objects)
    assert legacy.readback_sha256(path)==value['original_sha256']
    assert legacy.read_json(path)==json.loads(raw)
    assert retained_hash(objects,path)==value['original_sha256']
    objects.body[key+'.gz']+=b'changed'
    with pytest.raises(ValueError):publication.readback_sha256(path)


def test_production_retirement_preserves_explicit_full_read_rejection(registry):
    key=policy.R05+'model328/shards/date=2024-01-02.parquet'
    raw=b'panel';objects=FakeObjects({key:raw},account='wangly')
    value=certificate(key,'retired',raw,objects,account='wangly')
    value['original_identity']=objects.head(key)
    with pytest.raises(ValueError,match='Z5'):
        policy.publish_record(value)
    value['z5_gate']=dict(passed=True,dates=323,sha256='a'*64,
        key='outputs/sirui/storage-cleanup/2026-11-03-production-storage/z5/COMPLETE.json')
    policy.publish_record(value)
    with pytest.raises(HistoricalArtifactRetiredError):policy.require_full('/home/wangly/hdd-store/'+key)
    with pytest.raises(ValueError):policy.category('wangly',key.replace('date=2024-01-02.parquet','runtime_parameters.json'))


def test_summary_nonfinite_diagnostics_keep_explicit_meaning():
    value=operation.compact(dict(value=float('inf'),series=[float('nan')]+list(range(20))))
    assert value['value']=={'nonfinite_float':'+inf'}
    assert value['series']['expanded_detail_summary']['nonfinite_count']==1
    operation.raw_json(value)


@pytest.mark.parametrize('tamper',['payload','source_identity','record','size','none'])
def test_numeric_original_bytes_and_array_bits_restore_with_tamper_rejection(registry,monkeypatch,tamper):
    key=policy.SSE+'f40/f40_stages/cost/date=2024-01-02/supports.npz'
    original=io.BytesIO();np.savez(original,values=np.tile(np.array([0.,-0.,np.nan,1.25]),1000),weights=np.ones(4000))
    raw=original.getvalue();encoded=gzip.compress(raw,mtime=0);objects=FakeObjects({key+'.gz':encoded})
    value=certificate(key,'compressed',raw,objects,replacement=key+'.gz')
    policy.publish_record(value)
    if tamper=='payload':
        objects.request=lambda *a,**kw:io.BytesIO(encoded[:-1]+bytes([encoded[-1]^1]))
    elif tamper=='source_identity':objects.body[key+'.gz']=b'changed'
    elif tamper=='record':
        p=policy.control_path(operation.full_path('wenjie',key));d=json.loads(p.read_bytes());d['original_sha256']='c'*64;p.write_text(json.dumps(d))
    elif tamper=='size':
        value['original_bytes']-=1;value['content_sha256']=policy.content_hash(value)
    path=operation.full_path('wenjie',key)
    if tamper!='none':
        with pytest.raises((ValueError,EOFError,gzip.BadGzipFile)):
            with policy.original_stream(path,objects=objects,record_value=value if tamper=='size' else None) as source:source.read()
    else:
        with policy.original_stream(path,objects=objects) as source:
            assert source.read()==raw
            source.seek(0)
            with np.load(source,allow_pickle=False) as restored,np.load(io.BytesIO(raw),allow_pickle=False) as expected:
                assert restored.files==expected.files
                for name in restored.files:
                    assert restored[name].dtype==expected[name].dtype
                    assert restored[name].tobytes()==expected[name].tobytes()


def test_retired_missing_is_explicit_and_unknown_missing_is_not_accepted(registry,monkeypatch):
    from algobench.artifact_io import ObjectPublication
    import calibrate_open5m_f40_stages as stages
    key=policy.SSE+'daily_supports/date=2024-01-02/f40-facts.tar.zst'
    policy.publish_record(certificate(key,'retired',b'archive',FakeObjects({})))
    path=operation.full_path('wenjie',key)
    with pytest.raises(HistoricalArtifactRetiredError):stages._artifact_exists(Path(path))
    if os.name == 'posix':
        with pytest.raises(HistoricalArtifactRetiredError):ObjectPublication.for_path(path).readback_sha256(path)
    assert policy.record(operation.full_path('wenjie',key.replace('2024-01-02','2024-01-03'))) is None
    assert policy.audit_matches(path,'b'*64) is False


def test_summary_preserves_scientific_scalars_exception_and_binds_receipt(registry,monkeypatch):
    key=policy.SSE+'f40/f40_stages/match_1/date=2025-07-16/stock_audit.jsonl'
    rows=[dict(date='2025-07-16',code='600001',episodes=4,candidates=5,matches=2,nonzero_orders=1,simple_path_edges=2,
        matching_sha256='a'*64,degree=list(range(10000))),dict(date='2025-07-16',code='600930',episodes=1,candidates=7,
        matches=1,nonzero_orders=2,simple_path_edges=3,degree=list(range(50)))]
    raw=b''.join(operation.raw_json(row) for row in rows);sha=hashlib.sha256(raw).hexdigest()
    receipt=dict(audit_sha256=sha,completed_stocks=2,counts=dict(episodes=5,candidates=12,matches=3,nonzero_orders=3,simple_path_edges=5))
    objects=FakeObjects({key:raw,key.rsplit('/',1)[0]+'/receipt.json':operation.raw_json(receipt)})
    payload=operation.audit_summary(objects,'wenjie',objects.head(key),sha)
    value=json.loads(gzip.decompress(payload))
    assert value['rows'][1]==rows[1]
    assert value['rows'][0]['matching_sha256']=='a'*64
    assert value['rows'][0]['degree']['expanded_detail_summary']['count']==10000
    assert value['scalar_totals']==receipt['counts']
    replacement=policy.CERTIFICATE+'summaries/'+hashlib.sha256(key.encode()).hexdigest()+'.json.gz'
    objects.body[replacement]=payload
    policy.publish_record(certificate(key,'summarized',raw,objects,replacement=replacement),payload=payload)
    assert policy.audit_matches(operation.full_path('wenjie',key),sha)
    assert not policy.audit_matches(operation.full_path('wenjie',key),'c'*64)
    policy.control_path(operation.full_path('wenjie',key)).with_suffix('.payload').write_bytes(payload+b'x')
    with pytest.raises(ValueError):policy.audit_matches(operation.full_path('wenjie',key),sha)


def test_stage_reuses_compressed_support_and_bound_audit_without_raw_replay(registry,monkeypatch):
    import calibrate_open5m_f40_stages as stages
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    import cleanup_s3_retired_trials
    day='2024-01-02';prefix=policy.SSE+'f40/f40_stages/cost/date='+day+'/'
    key=prefix+'supports.npz';output=io.BytesIO();np.savez(output,lambda40_values=np.arange(2000,dtype=float),lambda40_weights=np.full(2000,.0005))
    raw=output.getvalue();encoded=gzip.compress(raw,mtime=0)
    audit=prefix+'stock_audit.jsonl';old_audit=b'audit original'*1000
    summary=gzip.compress(operation.raw_json(dict(schema=policy.SCHEMA,original_sha256=hashlib.sha256(old_audit).hexdigest())))
    rep=policy.CERTIFICATE+'summaries/'+hashlib.sha256(audit.encode()).hexdigest()+'.json.gz'
    objects=FakeObjects({key+'.gz':encoded,rep:summary})
    policy.publish_record(certificate(key,'compressed',raw,objects,replacement=key+'.gz'))
    policy.publish_record(certificate(audit,'summarized',old_audit,objects,replacement=rep),payload=summary)
    source=dict(date=day,universe_hash='universe',sources=[],no_evidence_codes=[])
    parameters=StructuralCalibrationParameters();deps=stages.stage_parameters('cost',parameters)
    identity=dict(schema_version=stages.STAGE_SCHEMA,stage='cost',facts_sha256=hashlib.sha256(stages._canonical(source)).hexdigest(),parameters=deps)
    receipt=dict(identity_sha256=hashlib.sha256(stages._canonical(identity)).hexdigest(),support_sha256=hashlib.sha256(raw).hexdigest(),
        audit_sha256=hashlib.sha256(old_audit).hexdigest(),eligible=dict(lambda40=2000))
    monkeypatch.setattr(cleanup_s3_retired_trials,'client',lambda account:objects)
    monkeypatch.setattr(stages,'_read_stage_record',lambda *a,**kw:receipt)
    root=Path('/home/wenjie/hdd-store')/(policy.SSE+'f40')
    result,actual=stages._day_stage(root=root,day=day,source_path=Path('/unused'),source=source,stage='cost',parameters=parameters,
        theta_length=1.,pool=None,progress_path=Path('/unused-progress'))
    assert actual==receipt and result['lambda40'].values.tobytes()==np.arange(2000,dtype=float).tobytes()


def deletion_plan(tmp_path,objects):
    key=policy.SSE+'daily_supports/date=2024-01-02/f40-facts.tar.zst';objects.body[key]=b'archive'
    keep=policy.SSE+'runtime_parameters.json';objects.body[keep]=b'parameters'
    plan=dict(schema='wangly-s3-cleanup-v1',bucket='wenjie',batch='sources',retention_schema=policy.SCHEMA,
        allowed_prefixes=[policy.SSE+'daily_supports/'],protected_prefixes=[],max_delete_bytes=7,execution_revision='revision',skipped=[],
        retained=[dict(identity=objects.head(keep),sha256=objects.hash(objects.head(keep)))],
        entries=[dict(target=objects.head(key),sha256=objects.hash(objects.head(key)),classification='obsolete',reason='用途结束',
            proof=dict(category='facts',status='retired'))])
    operation.durable_json(tmp_path/'plan.json',plan)
    return plan,operation.digest(tmp_path/'plan.json')


def test_persistent_prepared_receipt_failure_keeps_original(registry,tmp_path,monkeypatch):
    objects=FakeObjects({});plan,sha=deletion_plan(tmp_path,objects);objects.fail_prepared=True
    monkeypatch.setattr(operation,'no_references',lambda *a,**kw:None)
    monkeypatch.setattr(operation,'filesystem_check',lambda *a:None)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie');monkeypatch.setattr(operation.storage,'MOUNT','/home/wenjie/hdd-store/')
    with pytest.raises(OSError,match='receipt unavailable'):operation.apply(objects,tmp_path,sha)
    assert objects.deleted==[] and plan['entries'][0]['target']['key'] in objects.body


def test_resume_after_delete_before_local_commit_uses_prepared_identity(registry,tmp_path,monkeypatch):
    objects=FakeObjects({});plan,sha=deletion_plan(tmp_path,objects)
    monkeypatch.setattr(operation,'no_references',lambda *a,**kw:None)
    monkeypatch.setattr(operation,'filesystem_check',lambda *a:None)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie');monkeypatch.setattr(operation.storage,'MOUNT','/home/wenjie/hdd-store/')
    original=operation.durable_json
    def write(path,value):
        if Path(path).name=='receipt.json' and value.get('removed') and not value.get('prepared'):
            raise OSError('crash after delete')
        original(path,value)
    monkeypatch.setattr(operation,'durable_json',write)
    with pytest.raises(OSError,match='crash after delete'):operation.apply(objects,tmp_path,sha)
    assert len(objects.deleted)==1
    monkeypatch.setattr(operation,'durable_json',original)
    result=operation.apply(objects,tmp_path,sha)
    assert result['complete'] and result['removed_bytes']==7 and len(objects.deleted)==1
    assert operation.apply(objects,tmp_path,sha)==result
    verified=operation.verify(objects,tmp_path,sha)
    assert verified['passed'] and verified['categories']=={'facts':1}


def test_only_read_requests_use_bounded_retry(monkeypatch):
    import _storage_reads
    monkeypatch.setattr(_storage_reads.time,'sleep',lambda seconds:None)
    class Source:
        attempts=0
        writes=0
        def head(self,key):
            self.attempts+=1
            if self.attempts<3:raise operation.storage.StorageError(0,'TimeoutError')
            return {'key':key}
        def request(self,method,*args,**kwargs):
            self.writes+=1
            raise OSError('write failure')
    source=Source();wrapped=operation.BoundedReads(source)
    assert wrapped.head('key')=={'key':'key'} and source.attempts==3
    with pytest.raises(OSError):wrapped.request('PUT','/path',data=b'')
    assert source.writes==1


def test_changed_retained_source_and_foreign_account_stop_before_delete(registry,tmp_path,monkeypatch):
    objects=FakeObjects({});plan,sha=deletion_plan(tmp_path,objects)
    monkeypatch.setattr(operation.storage,'BUCKET','wangly')
    with pytest.raises(ValueError,match='账户'):operation.apply(objects,tmp_path,sha)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie')
    objects.body[plan['retained'][0]['identity']['key']]=b'changed'
    with pytest.raises(ValueError,match='保留来源'):operation.apply(objects,tmp_path,sha)
    assert objects.deleted==[]


def test_duplicate_cleanup_hashes_retained_source_without_consuming_next_target(registry,tmp_path,monkeypatch):
    objects=FakeObjects({});plan,sha=deletion_plan(tmp_path,objects)
    target='outputs/sirui/sse-calibration-speed-20261025/p75-r20/supports.npz'
    retained=target.replace('p75-r20','p75-r19');objects.body[target]=objects.body[retained]=b'duplicate payload'
    plan.update(batch='small-s3',allowed_prefixes=['outputs/sirui/sse-calibration-speed-20261025/p75-r20/'])
    plan['entries']=[dict(target=objects.head(target),sha256=objects.hash(objects.head(target)),classification='duplicate',reason='完整SHA相同',
        retained_source=objects.head(retained),proof=dict(category='duplicate',status='retired'))]
    plan['max_delete_bytes']=len(objects.body[target]);operation.durable_json(tmp_path/'plan.json',plan);sha=operation.digest(tmp_path/'plan.json')
    monkeypatch.setattr(operation,'no_references',lambda *a,**kw:None);monkeypatch.setattr(operation,'filesystem_check',lambda *a:None)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie');monkeypatch.setattr(operation.storage,'MOUNT','/home/wenjie/hdd-store/')
    result=operation.apply(objects,tmp_path,sha)
    assert result['complete'] and target not in objects.body and objects.body[retained]==b'duplicate payload'


def test_legacy_retirement_keeps_metadata_and_stops_recollection_before_budget(registry,monkeypatch,tmp_path):
    import sse_original_v2_inputs as inputs
    from algobench.audits import server_inputs
    policy.end_legacy_scope(plan_sha256='a'*64,revision='revision')
    def forbidden(*args,**kwargs):raise AssertionError('不应初始化预算或取数')
    monkeypatch.setattr(server_inputs.Budget,'__init__',forbidden)
    with pytest.raises(HistoricalArtifactRetiredError):inputs.ResearchBudget(inputs.ROOT)
    with pytest.raises(HistoricalArtifactRetiredError):inputs.collect_day('2024-01-02','XSHG',tmp_path/'new',{},[],inputs.ROOT)
    assert not (tmp_path/'new').exists()
    assert policy.record(operation.full_path('wenjie',policy.LEGACY+'v2/XSHG/2024-01-02/receipt.json')) is None


def test_legacy_reader_rejects_retired_source_even_with_hot_copy(registry,tmp_path):
    import sse_original_v2_models as models
    from sse_original_v2_cancel_ids import verified_first_stage
    from algobench.audits.server_inputs import sha
    key=policy.LEGACY+'orders/XSHG/2024-01-02/orders-0000.parquet';raw=b'old page'
    policy.publish_record(certificate(key,'retired',raw,FakeObjects({})))
    source=operation.full_path('wenjie',key);local=tmp_path/'XSHG/2024-01-02/orders-0000.parquet'
    local.parent.mkdir(parents=True);local.write_bytes(raw)
    item=dict(path=source,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(HistoricalArtifactRetiredError):models.source_order_page(dict(market='XSHG',date='2024-01-02'),item,tmp_path)
    with pytest.raises(HistoricalArtifactRetiredError):verified_first_stage(source,item,local,tmp_path/'restore')
    with pytest.raises(HistoricalArtifactRetiredError):sha(source)


@pytest.mark.parametrize('live,matched,passes',[(False,False,True),(True,False,False),(False,True,False)])
def test_apply_rechecks_only_exited_unreadable_processes(registry,tmp_path,monkeypatch,live,matched,passes):
    from cleanup_calibration_storage import UnverifiedProcessReferences
    objects=FakeObjects({});plan,sha=deletion_plan(tmp_path,objects);calls=[]
    def references(paths,**kwargs):
        calls.append(list(paths))
        if len(calls)==1 or not passes:
            raise UnverifiedProcessReferences(matches=['42'] if matched else [],unreadable=[] if matched else ['42'])
    monkeypatch.setattr(operation,'no_references',references)
    monkeypatch.setattr(operation,'_process_present',lambda pid:live,raising=False)
    monkeypatch.setattr(operation,'filesystem_check',lambda *a:None)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie');monkeypatch.setattr(operation.storage,'MOUNT','/home/wenjie/hdd-store/')
    if passes:
        assert operation.apply(objects,tmp_path,sha)['complete']
        assert len(objects.deleted)==1 and len(calls)>1
    else:
        with pytest.raises(UnverifiedProcessReferences):operation.apply(objects,tmp_path,sha)
        assert not objects.deleted and len(calls)==1


def test_registration_verifies_independent_replacements_concurrently_and_reuses_bound_records(registry,tmp_path,monkeypatch):
    import threading
    objects=FakeObjects({});plan,_=deletion_plan(tmp_path,objects)
    plan.update(batch='audits',allowed_prefixes=[policy.SSE+'f40/f40_stages/anchor/'],entries=[])
    replacements=set()
    for day in range(1,5):
        key=policy.SSE+f'f40/f40_stages/anchor/date=2024-01-0{day}/stock_audit.jsonl'
        objects.body[key]=b'audit'*1600
        replacement=policy.CERTIFICATE+'summaries/'+hashlib.sha256(key.encode()).hexdigest()+'.json.gz'
        objects.body[replacement]=gzip.compress(b'{}',mtime=0);replacements.add(replacement)
        plan['entries'].append(dict(target=objects.head(key),sha256=objects.hash(objects.head(key)),classification='obsolete',reason='摘要签收',
            proof=dict(category='audit',status='summarized',replacement=dict(identity=objects.head(replacement),sha256=objects.hash(objects.head(replacement))))))
    plan['max_delete_bytes']=sum(r['target']['bytes'] for r in plan['entries'])
    operation.durable_json(tmp_path/'plan.json',plan);sha=operation.digest(tmp_path/'plan.json')
    barrier=threading.Barrier(4);lock=threading.Lock();seen=set();counts=[];original_hash=objects.hash
    def hashed(identity):
        key=identity['key']
        if key in replacements:
            with lock:
                first=key not in seen;seen.add(key);counts.append(key)
            if first:barrier.wait(timeout=2)
        return original_hash(identity)
    objects.hash=hashed
    original_delete=objects.delete
    def delete(identity):
        assert sum(k.startswith(policy.CERTIFICATE+'records/wenjie/') for k in objects.body)==4
        original_delete(identity)
    objects.delete=delete
    monkeypatch.setattr(operation,'no_references',lambda *a,**kw:None);monkeypatch.setattr(operation,'filesystem_check',lambda *a:None)
    monkeypatch.setattr(operation.storage,'BUCKET','wenjie');monkeypatch.setattr(operation.storage,'MOUNT','/home/wenjie/hdd-store/')
    assert operation.apply(objects,tmp_path,sha,workers=4)['complete']
    assert len(objects.deleted)==4
    before=len(counts)
    assert operation.apply(objects,tmp_path,sha,workers=4)['complete']
    assert len(counts)==before and len(objects.deleted)==4


@pytest.mark.parametrize('account,alias',[('wenjie','usage'),('wangly','sirui-wangly')])
def test_reference_check_includes_current_account_native_alias(monkeypatch,account,alias):
    observed=[]
    monkeypatch.setattr(operation,'no_references',lambda paths,**kwargs:observed.extend(paths))
    operation.checked_references([f'/home/{account}/hdd-store/outputs/sirui/task/'],account=account)
    assert alias+'/'+account+'/outputs/sirui/task/' in observed


def test_exited_process_churn_has_a_bounded_full_recheck(monkeypatch):
    from cleanup_calibration_storage import UnverifiedProcessReferences
    calls=[]
    def references(*args,**kwargs):
        calls.append(1)
        raise UnverifiedProcessReferences(matches=[],unreadable=['42'])
    monkeypatch.setattr(operation,'no_references',references)
    monkeypatch.setattr(operation,'_process_present',lambda pid:False)
    with pytest.raises(UnverifiedProcessReferences):operation.checked_references(['/approved'],account='wenjie')
    assert len(calls)==3


def test_process_disappearance_probe_does_not_treat_permission_denial_as_exit(monkeypatch):
    def denied(*args,**kwargs):raise PermissionError('process inaccessible')
    monkeypatch.setattr(Path,'stat',denied)
    with pytest.raises(PermissionError):operation._process_present('42')



def test_n02_relocation_preserves_accepted_reads(registry, monkeypatch, tmp_path):
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_object_inventory import measure_registered_artifacts
    import cleanup_s3_retired_trials

    day = '2026-03-19'
    run = 'native-panel-n02-arrow-quotes-p75-r01'
    suffix = f'model328/shards/date={day}.parquet'
    key = f'{policy.N02}{run}/{suffix}'
    retained = f'{policy.N02}{policy.N02_RETAINED_RUN[day]}/{suffix}'
    raw = b'accepted N02 panel bytes'
    objects = FakeObjects({key: raw, retained: raw}, account='wangly')
    value = certificate(key, 'relocated', raw, objects, replacement=retained, account='wangly')
    value['original_identity'] = objects.head(key)
    wrong_day = f'{policy.N02}{policy.N02_RETAINED_RUN["2024-12-30"]}/model328/shards/date=2024-12-30.parquet'
    objects.body[wrong_day] = raw
    other = {**value, 'replacement': {**value['replacement'], 'identity': objects.head(wrong_day)}}
    with pytest.raises(ValueError, match='替代来源'):
        policy.publish_record(other)

    policy.publish_record(value)
    mount = Path('/home/wangly/hdd-store')
    path = mount / key
    assert policy.archived_record(path, objects=objects) is None
    objects.delete(value['original_identity'])
    monkeypatch.setattr(cleanup_s3_retired_trials, 'client', lambda account: objects)
    publication = ObjectPublication(str(tmp_path), 'sirui-wangly/wangly')
    monkeypatch.setattr(ObjectPublication, 'target', lambda self, candidate: key if candidate == path else None)
    assert publication.readback_sha256(path) == value['original_sha256']
    assert publication.object_size(path) == len(raw)
    destination = tmp_path / 'panel.parquet'
    assert publication.stage_verified(path, destination, expected_sha256=value['original_sha256'],
                                      maximum_bytes=len(raw)) == len(raw)
    assert destination.read_bytes() == raw
    portable_path = tmp_path / key
    record = policy.record
    monkeypatch.setattr(policy, 'record', lambda candidate: record(path if candidate == portable_path else candidate))
    assert measure_registered_artifacts(
        objects, tmp_path / policy.N02 / run, [portable_path], set(), {portable_path: len(raw)}, mount=tmp_path,
        uid=1007, read=lambda f, *args: f(*args), include_identity=True,
    ) == [value['original_identity']]
    objects.body[retained] = raw + b'changed'
    with pytest.raises(ValueError, match='替代来源身份改变'):
        publication.readback_sha256(path)
